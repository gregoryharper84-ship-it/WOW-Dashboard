"""Server-owned ESPN NBA personnel, injury, and pregame lineup capture + replay.

Reuses the exact fail-closed raw-byte capture + cryptographic replay contract of
``v17.nba_scoreboard_capture_loader`` and ``v17.nba_server_hydration``:
- Fetches raw bytes from ESPN NBA event summary and ESPN NBA injuries,
  recording raw sha256, provider HTTP ``Date``, and host UTC capture clock.
- ``replay_personnel`` independently verifies both raw digests, strict JSON
  hygiene (rejecting duplicate keys and NaN/Infinity), pregame chronology and
  clock skew, exact canonical event/team identity, and team injury
  reconciliation.
- ``expected_starters_rotation`` becomes ``CONFIRMED`` ONLY when the verified
  ESPN summary explicitly carries confirmed pregame starters (5 distinct
  starters for home and 5 distinct starters for away, explicitly marked as
  confirmed/starters — never inferred from generic rosters or depth charts).

Evidence only; no probability, calibration, certification, publication, or
execution authority exists here. can_execute=false unconditionally.
"""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import os
import re
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from v17.nba_server_hydration import MAX_CAPTURE_BYTES

CAN_EXECUTE = False
ESPN_BASE = os.environ.get("WOW_SCOUT_ESPN_BASE_URL", "https://site.api.espn.com/apis/site/v2/sports").rstrip("/")
NBA_SUMMARY_URL = f"{ESPN_BASE}/basketball/nba/summary"
NBA_INJURIES_URL = f"{ESPN_BASE}/basketball/nba/injuries"
TIMEOUT_SECONDS = 10.0
MAX_CLOCK_SKEW_SECONDS = 300.0
INJURY_REPORT_SOURCE = "ESPN_NBA_INJURIES_AND_SUMMARY_V1"

_CONFIRMED_STATUS_VALUES = frozenset({"CONFIRMED", "OFFICIAL"})
_UNAVAILABLE_PLAYER_STATUSES = frozenset({"OUT", "INACTIVE", "DOUBTFUL", "SUSPENDED", "DNP"})

Fetch = Callable[[str, float], tuple[int, Mapping[str, str], bytes]]


class NbaPersonnelCaptureError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _utc(value: Any) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise NbaPersonnelCaptureError("NBA_FROZEN_SOURCE_NOT_PREGAME")
    return parsed.astimezone(timezone.utc)


def _id(value: Any) -> str:
    text = str(value or "")
    if not re.fullmatch(r"(?:espn-)?[0-9]+", text):
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")
    return text.removeprefix("espn-")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("NBA_RAW_PERSONNEL_CAPTURE_INVALID")
        out[key] = value
    return out


def _reject_constant(_value: str) -> Any:
    raise ValueError("NBA_RAW_PERSONNEL_CAPTURE_INVALID")


def _http_fetch(url: str, timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "WOW-V17-NBA-Personnel-Capture/1.0"})
    try:
        with urlopen(req, timeout=timeout) as response:
            body = response.read(MAX_CAPTURE_BYTES + 1)
            return int(response.status), dict(response.headers.items()), body
    except HTTPError as exc:
        return int(exc.code), {}, b""
    except (URLError, TimeoutError, OSError) as exc:
        raise NbaPersonnelCaptureError(f"NBA_PERSONNEL_{type(exc).__name__.upper()}") from exc


def _capture_one(
    *,
    url: str,
    label: str,
    tip: datetime,
    fetch: Fetch,
    clock: Callable[[], datetime],
) -> dict[str, Any]:
    status, headers, body = fetch(url, TIMEOUT_SECONDS)
    capture_time = _utc(clock())
    if status != 200:
        raise NbaPersonnelCaptureError(f"NBA_PERSONNEL_{label}_HTTP_{status}")
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_CAPTURE_BYTES:
        raise NbaPersonnelCaptureError("NBA_RAW_PERSONNEL_CAPTURE_INVALID")
    date_header = next((v for k, v in headers.items() if str(k).lower() == "date"), None)
    try:
        source_date = parsedate_to_datetime(str(date_header)) if date_header else None
    except (TypeError, ValueError):
        source_date = None
    if source_date is None or source_date.utcoffset() is None:
        raise NbaPersonnelCaptureError(f"NBA_PERSONNEL_{label}_HTTP_DATE_MISSING")
    if capture_time >= tip:
        raise NbaPersonnelCaptureError("NBA_FROZEN_SOURCE_NOT_PREGAME")
    return {
        "body": body,
        "sha256": sha256(body).hexdigest(),
        "source_http_date": source_date.astimezone(timezone.utc).isoformat(),
        "capture_time": capture_time.isoformat(),
        "source_url": url,
    }


def load_nba_personnel_capture(
    package: Mapping[str, Any],
    *,
    fetch: Fetch = _http_fetch,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> dict[str, Any]:
    """Capture raw ESPN NBA event summary and injuries bytes pregame."""
    tip = _utc(package["event_start_time_utc"])
    try:
        eid = _id(package["official_event_id"])
    except ValueError as exc:
        raise NbaPersonnelCaptureError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH") from exc
    summary_url = f"{NBA_SUMMARY_URL}?{urlencode({'event': eid})}"
    injuries_url = NBA_INJURIES_URL
    summary = _capture_one(url=summary_url, label="SUMMARY", tip=tip, fetch=fetch, clock=clock)
    injuries = _capture_one(url=injuries_url, label="INJURIES", tip=tip, fetch=fetch, clock=clock)
    return {
        "summary": summary,
        "injuries": injuries,
        "can_execute": False,
    }


def _decode_verified_body(body: Any, expected_sha256: Any) -> tuple[str, Mapping[str, Any]]:
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_CAPTURE_BYTES:
        raise ValueError("NBA_RAW_PERSONNEL_CAPTURE_INVALID")
    digest = sha256(body).hexdigest()
    if not isinstance(expected_sha256, str) or digest != expected_sha256.strip().lower():
        raise ValueError("NBA_PERSONNEL_REPLAY_DIGEST_MISMATCH")
    try:
        parsed = json.loads(body, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("NBA_RAW_PERSONNEL_CAPTURE_INVALID") from exc
    if not isinstance(parsed, Mapping):
        raise ValueError("NBA_RAW_PERSONNEL_CAPTURE_INVALID")
    return digest, parsed


def _verify_chronology(source_http_date: Any, capture_time: Any, freeze_time: datetime, tip: datetime) -> tuple[datetime, datetime]:
    source = _utc(source_http_date)
    capture = _utc(capture_time)
    if not source <= capture <= freeze_time < tip:
        raise ValueError("NBA_FROZEN_SOURCE_NOT_PREGAME")
    if (capture - source).total_seconds() > MAX_CLOCK_SKEW_SECONDS:
        raise ValueError("NBA_SOURCE_CLOCK_SKEW_EXCEEDED")
    return source, capture


def _extract_team_id(node: Mapping[str, Any]) -> str | None:
    team = node.get("team")
    raw_id = team.get("id") if isinstance(team, Mapping) and team.get("id") is not None else node.get("id")
    if raw_id is None:
        return None
    try:
        return _id(raw_id)
    except ValueError:
        return None


def _extract_injury_counts(entries: Any) -> dict[str, int]:
    if not isinstance(entries, list):
        raise ValueError("NBA_PERSONNEL_INJURIES_PAYLOAD_INVALID")
    counts: dict[str, int] = {}
    for item in entries:
        if not isinstance(item, Mapping):
            raise ValueError("NBA_PERSONNEL_INJURIES_PAYLOAD_INVALID")
        team_id = _extract_team_id(item)
        if team_id is None:
            raise ValueError("NBA_PERSONNEL_INJURIES_PAYLOAD_INVALID")
        team_injuries = item.get("injuries")
        if not isinstance(team_injuries, list) or any(not isinstance(inj, Mapping) for inj in team_injuries):
            raise ValueError("NBA_PERSONNEL_INJURIES_PAYLOAD_INVALID")
        if team_id in counts:
            raise ValueError("NBA_PERSONNEL_INJURIES_PAYLOAD_INVALID")
        counts[team_id] = len(team_injuries)
    return counts


def _block_is_confirmed(block: Mapping[str, Any]) -> bool:
    confirmed = block.get("confirmed")
    if confirmed is False:
        return False
    for key in ("lineupStatus", "status", "starterStatus", "confirmationStatus"):
        val = block.get(key)
        if isinstance(val, Mapping):
            val = val.get("name") or val.get("type") or val.get("state") or val.get("description")
        if isinstance(val, str) and val.strip():
            norm = val.strip().upper()
            if norm in _CONFIRMED_STATUS_VALUES:
                return True
            if any(tok in norm for tok in ("PROJECTED", "EXPECTED", "PROBABLE", "UNCONFIRMED", "TENTATIVE")):
                return False
    return confirmed is True


def _entry_is_confirmed_starter(entry: Mapping[str, Any], *, block_confirmed: bool) -> str | None:
    if entry.get("starter") is not True:
        return None
    if entry.get("didNotPlay") is True:
        return None
    status = entry.get("status")
    if isinstance(status, Mapping):
        status = status.get("name") or status.get("type") or status.get("state")
    if isinstance(status, str) and status.strip().upper() in _UNAVAILABLE_PLAYER_STATUSES:
        return None

    # Require explicit confirmation either on the enclosing lineup/roster block
    # or on the starter entry itself. Never infer starters from unconfirmed
    # rosters, generic active lists, or depth charts.
    entry_confirmed_flag = entry.get("confirmed")
    if entry_confirmed_flag is False:
        return None
    entry_confirmed = entry_confirmed_flag is True
    for key in ("lineupStatus", "starterStatus", "confirmationStatus"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            norm = val.strip().upper()
            if norm in _CONFIRMED_STATUS_VALUES:
                entry_confirmed = True
            elif any(tok in norm for tok in ("PROJECTED", "EXPECTED", "PROBABLE", "UNCONFIRMED", "TENTATIVE")):
                return None

    if not (block_confirmed or entry_confirmed):
        return None

    athlete = entry.get("athlete")
    raw_athlete_id = athlete.get("id") if isinstance(athlete, Mapping) else entry.get("athleteId")
    athlete_id = str(raw_athlete_id or "").strip()
    if not athlete_id:
        return None
    return athlete_id


def _starters_from_blocks(
    blocks: Any,
    *,
    home_id: str,
    away_id: str,
    entries_key: str,
) -> tuple[set[str], set[str]] | None:
    if not isinstance(blocks, list) or not blocks:
        return None
    by_team: dict[str, set[str]] = {}
    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        team_id = _extract_team_id(block)
        if team_id not in (home_id, away_id):
            continue
        if team_id in by_team:
            return None
        entries = block.get(entries_key)
        if not isinstance(entries, list):
            continue
        block_confirmed = _block_is_confirmed(block)
        starters: set[str] = set()
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            athlete_id = _entry_is_confirmed_starter(entry, block_confirmed=block_confirmed)
            if athlete_id is not None:
                if athlete_id in starters:
                    return None
                starters.add(athlete_id)
        by_team[team_id] = starters
    if set(by_team.keys()) != {home_id, away_id}:
        return None
    home_starters = by_team[home_id]
    away_starters = by_team[away_id]
    if len(home_starters) != 5 or len(away_starters) != 5:
        return None
    if home_starters & away_starters:
        return None
    return home_starters, away_starters


def _extract_confirmed_starters_rotation(
    summary_data: Mapping[str, Any],
    *,
    home_id: str,
    away_id: str,
) -> str:
    # Check explicit pregame lineup blocks first, then rosters with explicit confirmation.
    header = summary_data.get("header")
    comp = header["competitions"][0] if isinstance(header, Mapping) and isinstance(header.get("competitions"), list) and header["competitions"] else {}
    candidates = [
        (summary_data.get("lineups"), "starters"),
        (summary_data.get("lineups"), "players"),
        (comp.get("lineups") if isinstance(comp, Mapping) else None, "starters"),
        (comp.get("lineups") if isinstance(comp, Mapping) else None, "players"),
        (summary_data.get("rosters"), "roster"),
    ]
    for blocks, entries_key in candidates:
        if _starters_from_blocks(blocks, home_id=home_id, away_id=away_id, entries_key=entries_key) is not None:
            return "CONFIRMED"
    return "UNAVAILABLE"


def replay_personnel(
    summary_body: bytes,
    injuries_body: bytes,
    *,
    expected_summary_sha256: str,
    expected_injuries_sha256: str,
    package: Mapping[str, Any],
    summary_source_http_date: Any,
    summary_capture_time: Any,
    injuries_source_http_date: Any,
    injuries_capture_time: Any,
    freeze_time: Any,
) -> dict[str, Any]:
    """Cryptographically verify ESPN NBA summary + injuries captures and derive lineup_evidence."""
    if package.get("sport") != "NBA" or package.get("status") != "PASS":
        raise ValueError("NBA_FROZEN_FEATURE_PACKAGE_INVALID")

    tip = _utc(package["event_start_time_utc"])
    freeze = _utc(freeze_time)
    eid = _id(package["official_event_id"])
    home_id = _id(package["home_team_id"])
    away_id = _id(package["away_team_id"])
    if home_id == away_id:
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")

    summary_digest, summary_data = _decode_verified_body(summary_body, expected_summary_sha256)
    injuries_digest, injuries_data = _decode_verified_body(injuries_body, expected_injuries_sha256)

    _summary_source, summary_capture = _verify_chronology(
        summary_source_http_date, summary_capture_time, freeze, tip
    )
    _injuries_source, injuries_capture = _verify_chronology(
        injuries_source_http_date, injuries_capture_time, freeze, tip
    )

    header = summary_data.get("header")
    if not isinstance(header, Mapping):
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")
    if str(header.get("id")) != eid:
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")
    competitions = header.get("competitions")
    if not isinstance(competitions, list) or len(competitions) != 1 or not isinstance(competitions[0], Mapping):
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")
    comp = competitions[0]
    if str(comp.get("id")) != eid or _utc(comp.get("date")) != tip:
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")
    status = comp.get("status")
    status_type = status.get("type") if isinstance(status, Mapping) else None
    if (
        not isinstance(status_type, Mapping)
        or status_type.get("state") != "pre"
        or status_type.get("completed") is not False
    ):
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")

    competitors = comp.get("competitors")
    if not isinstance(competitors, list) or len(competitors) != 2:
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")
    roles: dict[str, str] = {}
    for item in competitors:
        if (
            not isinstance(item, Mapping)
            or item.get("homeAway") not in ("home", "away")
            or item["homeAway"] in roles
            or not isinstance(item.get("team"), Mapping)
        ):
            raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")
        roles[item["homeAway"]] = _id(item["team"].get("id"))
    if roles != {"home": home_id, "away": away_id}:
        raise ValueError("NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH")

    league_injuries = _extract_injury_counts(injuries_data.get("injuries"))
    summary_injuries: dict[str, int] = {}
    if "injuries" in summary_data and summary_data.get("injuries") is not None:
        summary_injuries = _extract_injury_counts(summary_data.get("injuries"))

    # Require both home and away teams to be reconciled across the verified
    # injuries feed and/or event summary injuries block.
    home_present = home_id in league_injuries or home_id in summary_injuries
    away_present = away_id in league_injuries or away_id in summary_injuries
    if not (home_present and away_present):
        return {
            "injury_report": {"status": "UNAVAILABLE"},
            "expected_starters_rotation": "UNAVAILABLE",
        }

    home_injuries_count = league_injuries[home_id] if home_id in league_injuries else summary_injuries[home_id]
    away_injuries_count = league_injuries[away_id] if away_id in league_injuries else summary_injuries[away_id]
    latest_capture = max(summary_capture, injuries_capture)

    rotation = _extract_confirmed_starters_rotation(
        summary_data,
        home_id=home_id,
        away_id=away_id,
    )

    return {
        "injury_report": {
            "status": "CURRENT",
            "source": INJURY_REPORT_SOURCE,
            "summary_sha256": summary_digest,
            "injuries_sha256": injuries_digest,
            "captured_at": latest_capture.isoformat(),
            "home_injuries_count": home_injuries_count,
            "away_injuries_count": away_injuries_count,
        },
        "expected_starters_rotation": rotation,
        "latest_material_update_timestamp": latest_capture.isoformat(),
    }


__all__ = [
    "CAN_EXECUTE",
    "ESPN_BASE",
    "INJURY_REPORT_SOURCE",
    "MAX_CLOCK_SKEW_SECONDS",
    "NBA_INJURIES_URL",
    "NBA_SUMMARY_URL",
    "NbaPersonnelCaptureError",
    "TIMEOUT_SECONDS",
    "load_nba_personnel_capture",
    "replay_personnel",
]
