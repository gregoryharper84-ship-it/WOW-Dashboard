"""
WOW V17 Pipe 1 Live Pregame Fetcher: NBA 15-Min PDF + ESPN Multi-Sport + NHL Web API
====================================================================================
Destination in repo:
    artifacts/wow-engine/v17/evidence/pregame_evidence_fetcher.py

Fetches live pregame injury, lineup, schedule, weather, and goalie context from
strictly allowlisted public feeds and routes it through `gemini_evidence_pipe.py`
into `wow_multisport_prop_rescorer.py`:
  1. Official NBA 15-Minute Injury Report PDF (`ak-static.cms.nba.com`)
     - Post-Dec-2025 15-min ET cadence (`Injury-Report_YYYY-MM-DD_HH_MM{AM|PM}.pdf`)
     - Explicit `NOT YET SUBMITTED` detection per team (`pdfplumber` / `pypdf`)
  2. ESPN Multi-Sport Summary & Scoreboard (`site.api.espn.com`) — NBA, NCAAB, NFL, NHL
     - Event start UTC, team injury feeds, explicit confirmed starters
     - NFL indoor/outdoor venue, temperature, wind/precipitation flags, QB & OL injury checks
     - NHL probable vs. confirmed starting goalies (`scoreboard?dates=YYYYMMDD`)
     - Schedule-driven upcoming slate finder (prevents empty two-day window traps)
  3. Official NHL Web API (`api-web.nhle.com`)
     - `/v1/schedule/{YYYY-MM-DD}` and `/v1/gamecenter/{gameId}/landing`
     - Strictly separates `CONFIRMED` starting goalies from `PROBABLE` / `UNCONFIRMED`

Supports TWO execution modes:
  - `gemini`: Routes fetched text through `gemini_evidence_pipe.py` (Pydantic v2 + HTTP 402 breaker)
  - `deterministic_only` ($0 / zero-credit): Maps parsed feeds directly into `EvidenceExtractionResult`

GOVERNANCE INVARIANTS (WOW V17):
- custom_gpt_identity = WOW_BETTING_ENGINE
- runtime_generation = V17_ACTIVE
- terminal_authority = V17_TERMINAL_REDUCER
- can_execute = False
- DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
- EVIDENCE ONLY: Never generates or substitutes sporting probabilities.
- STRICT SEPARATION: Injury reports != confirmed starters; probable goalie != confirmed goalie.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Literal, Optional, Protocol, Sequence, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent / "experiments"):
    if _cand.exists() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from gemini_evidence_pipe import (  # noqa: E402
    DEFAULT_EVIDENCE_MODEL,
    EvidenceExtractionResult,
    EvidenceTransport,
    GeminiCircuitBreaker,
    GoogleGenAITransport,
    PregameRoleEvidence,
    apply_evidence_to_prop_board,
    extract_pregame_evidence_guarded,
)

ET_TZ = ZoneInfo("America/New_York")
CT_TZ = ZoneInfo("America/Chicago")

ALLOWED_FETCH_HOSTS = frozenset({
    "ak-static.cms.nba.com",
    "site.api.espn.com",
    "api-web.nhle.com",
})

ESPN_SPORT_PATHS: Dict[str, str] = {
    "NBA": "basketball/nba",
    "NCAAB": "basketball/mens-college-basketball",
    "CBB": "basketball/mens-college-basketball",
    "NFL": "football/nfl",
    "NHL": "hockey/nhl",
}

NBA_TEAM_NAME_TO_CODE: Dict[str, str] = {
    "atlanta hawks": "ATL",
    "boston celtics": "BOS",
    "brooklyn nets": "BKN",
    "charlotte hornets": "CHA",
    "chicago bulls": "CHI",
    "cleveland cavaliers": "CLE",
    "dallas mavericks": "DAL",
    "denver nuggets": "DEN",
    "detroit pistons": "DET",
    "golden state warriors": "GSW",
    "houston rockets": "HOU",
    "indiana pacers": "IND",
    "la clippers": "LAC",
    "los angeles clippers": "LAC",
    "los angeles lakers": "LAL",
    "la lakers": "LAL",
    "memphis grizzlies": "MEM",
    "miami heat": "MIA",
    "milwaukee bucks": "MIL",
    "minnesota timberwolves": "MIN",
    "new orleans pelicans": "NOP",
    "new york knicks": "NYK",
    "oklahoma city thunder": "OKC",
    "orlando magic": "ORL",
    "philadelphia 76ers": "PHI",
    "phoenix suns": "PHX",
    "portland trail blazers": "POR",
    "sacramento kings": "SAC",
    "san antonio spurs": "SAS",
    "toronto raptors": "TOR",
    "utah jazz": "UTA",
    "washington wizards": "WAS",
}

NBA_TEAM_CODE_ALIASES: Dict[str, str] = {
    "SA": "SAS",
    "GS": "GSW",
    "NO": "NOP",
    "NY": "NYK",
    "UTAH": "UTA",
    "WSH": "WAS",
    "PHO": "PHX",
}

OL_POSITIONS = frozenset({"OT", "OG", "C", "OL", "T", "G", "LT", "RT", "LG", "RG"})
PRECIP_WEATHER_RE = re.compile(r"\b(?:rain|snow|sleet|storm|shower|blizzard|thunder|drizzle|freezing)\b", re.IGNORECASE)
WIND_MPH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mph", re.IGNORECASE)
NOT_YET_SUBMITTED_RE = re.compile(r"not\s+yet\s+submitted", re.IGNORECASE)
NBA_STATUS_LINE_RE = re.compile(
    r"([A-Za-z'\.\-]+,\s*[A-Za-z'\.\-\s]+?)\s+(Out|Doubtful|Questionable|Probable|Available)\b(.*)$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# 1. Safe HTTP Client Protocol (SSRF-Hardened Host Allowlist)
# ---------------------------------------------------------------------------

class HttpClient(Protocol):
    def get_bytes(self, url: str, timeout: float = 15.0) -> Tuple[int, bytes]:
        ...


def validate_allowed_https_url(url: str) -> str:
    """Reject non-HTTPS schemes and hosts outside the strict official allowlist."""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        raise ValueError(f"UNTRUSTED_SCHEME_BLOCKED: {parsed.scheme!r} in {url!r}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_FETCH_HOSTS:
        raise ValueError(f"UNTRUSTED_HOST_BLOCKED: {host!r} not in {sorted(ALLOWED_FETCH_HOSTS)}")
    return url.strip()


class StdlibHttpClient:
    """Zero-dependency HTTPS fetcher restricted strictly to ALLOWED_FETCH_HOSTS."""

    def __init__(self, user_agent: str = "WOW-V17-PregameEvidenceFetcher/1.1") -> None:
        self._ua = user_agent

    def get_bytes(self, url: str, timeout: float = 15.0) -> Tuple[int, bytes]:
        safe_url = validate_allowed_https_url(url)
        req = urllib.request.Request(
            safe_url,
            headers={"User-Agent": self._ua, "Accept": "*/*"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(resp.status), resp.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), b""
        except urllib.error.URLError:
            return 0, b""


# ---------------------------------------------------------------------------
# 2. Official NBA 15-Minute Injury Report PDF Fetcher & Parser
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NbaPdfPlayerStatus:
    team_code: str
    player_name: str
    status: Literal["OUT", "DOUBTFUL", "QUESTIONABLE", "PROBABLE", "AVAILABLE"]
    reason: str


@dataclass(frozen=True)
class NbaOfficialPdfSnapshot:
    ok: bool
    source_url: str
    report_timestamp_et: str
    captured_at_utc: datetime
    raw_pdf_sha256: str
    raw_text: str
    teams_submitted: Tuple[str, ...]
    teams_not_yet_submitted: Tuple[str, ...]
    player_statuses: Tuple[NbaPdfPlayerStatus, ...]
    failure_code: str = "OK"


def build_nba_15min_pdf_candidates(
    reference_utc: datetime,
    max_lookback_slots: int = 8,
) -> List[Tuple[str, datetime]]:
    """
    Generate newest-first 15-minute official NBA injury PDF candidate URLs in ET:
      https://ak-static.cms.nba.com/referee/injury/Injury-Report_YYYY-MM-DD_HH_MM{AM|PM}.pdf
    """
    ref_et = reference_utc.astimezone(ET_TZ)
    floored_min = (ref_et.minute // 15) * 15
    slot_et = ref_et.replace(minute=floored_min, second=0, microsecond=0)

    candidates: List[Tuple[str, datetime]] = []
    for step in range(max_lookback_slots):
        t_et = slot_et - timedelta(minutes=15 * step)
        date_part = t_et.strftime("%Y-%m-%d")
        time_part = t_et.strftime("%I_%M%p")
        url = f"https://ak-static.cms.nba.com/referee/injury/Injury-Report_{date_part}_{time_part}.pdf"
        candidates.append((url, t_et.astimezone(timezone.utc)))
    return candidates


def _extract_pdf_text_stdlib_fallback(pdf_bytes: bytes) -> str:
    """Zero-dependency fallback for uncompressed or FlateDecode PDF text streams."""
    streams = re.findall(rb"stream\r?\n(.*?)\r?\nendstream", pdf_bytes, flags=re.DOTALL)
    out_lines: List[str] = []
    for raw_stream in streams:
        decoded = raw_stream
        try:
            decoded = zlib.decompress(raw_stream)
        except zlib.error:
            pass
        text = decoded.decode("latin-1", errors="ignore")
        for m in re.finditer(r"\((?:\\.|[^\\()])*\)", text):
            s = m.group(0)[1:-1]
            s = s.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
            if s.strip():
                out_lines.append(s.strip())
    return "\n".join(out_lines).strip()


def extract_text_from_pdf_bytes(pdf_bytes: bytes) -> str:
    """Extract layout-preserving text using pdfplumber -> pypdf -> stdlib fallback."""
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("INVALID_PDF_BYTES")

    try:
        import pdfplumber  # type: ignore

        lines: List[str] = []
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                txt = page.extract_text(layout=True) or page.extract_text() or ""
                if txt:
                    lines.append(txt)
        joined = "\n".join(lines).strip()
        if joined:
            return joined
    except ImportError:
        pass

    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages_txt = [(p.extract_text() or "") for p in reader.pages]
        joined = "\n".join(pages_txt).strip()
        if joined:
            return joined
    except ImportError:
        pass

    return _extract_pdf_text_stdlib_fallback(pdf_bytes)


def _normalize_nba_player_last_first(raw_name: str) -> str:
    parts = [p.strip() for p in raw_name.split(",", 1)]
    if len(parts) == 2 and parts[0] and parts[1]:
        return f"{parts[1]} {parts[0]}".strip()
    return raw_name.strip()


def _detect_nba_team_in_line(line: str) -> Optional[str]:
    low = line.lower()
    for full_name, code in NBA_TEAM_NAME_TO_CODE.items():
        if full_name in low:
            return code
    return None


def parse_nba_official_injury_text(raw_text: str) -> Tuple[List[str], List[str], List[NbaPdfPlayerStatus]]:
    teams_seen: Dict[str, bool] = {}
    not_submitted: set[str] = set()
    statuses: List[NbaPdfPlayerStatus] = []
    current_team: Optional[str] = None

    for raw_line in raw_text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue

        detected_team = _detect_nba_team_in_line(line)
        if detected_team:
            current_team = detected_team
            teams_seen.setdefault(current_team, True)

        if current_team and NOT_YET_SUBMITTED_RE.search(line):
            not_submitted.add(current_team)
            continue

        if current_team:
            m = NBA_STATUS_LINE_RE.search(line)
            if m:
                raw_name, raw_status, raw_reason = m.group(1), m.group(2), m.group(3)
                cleaned_name = raw_name
                for full_name in NBA_TEAM_NAME_TO_CODE:
                    idx = cleaned_name.lower().find(full_name)
                    if idx != -1:
                        cleaned_name = cleaned_name[idx + len(full_name) :].strip()
                        break
                player_norm = _normalize_nba_player_last_first(cleaned_name)
                statuses.append(
                    NbaPdfPlayerStatus(
                        team_code=current_team,
                        player_name=player_norm,
                        status=raw_status.strip().upper(),  # type: ignore[arg-type]
                        reason=raw_reason.strip(" -"),
                    )
                )

    submitted = sorted(t for t in teams_seen if t not in not_submitted)
    return submitted, sorted(not_submitted), statuses


def fetch_latest_nba_official_pdf(
    *,
    http_client: HttpClient,
    reference_utc: Optional[datetime] = None,
    max_lookback_slots: int = 8,
    explicit_url: Optional[str] = None,
) -> NbaOfficialPdfSnapshot:
    now = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if explicit_url:
        candidates = [(validate_allowed_https_url(explicit_url), now)]
    else:
        candidates = build_nba_15min_pdf_candidates(now, max_lookback_slots=max_lookback_slots)

    for url, slot_utc in candidates:
        status_code, body = http_client.get_bytes(url)
        if status_code == 200 and body.startswith(b"%PDF"):
            raw_sha = hashlib.sha256(body).hexdigest()
            try:
                raw_text = extract_text_from_pdf_bytes(body)
            except Exception as exc:
                return NbaOfficialPdfSnapshot(
                    ok=False,
                    source_url=url,
                    report_timestamp_et=slot_utc.astimezone(ET_TZ).isoformat(),
                    captured_at_utc=now,
                    raw_pdf_sha256=raw_sha,
                    raw_text="",
                    teams_submitted=(),
                    teams_not_yet_submitted=(),
                    player_statuses=(),
                    failure_code=f"NBA_PDF_PARSE_FAILED:{type(exc).__name__}",
                )
            submitted, not_sub, p_statuses = parse_nba_official_injury_text(raw_text)
            return NbaOfficialPdfSnapshot(
                ok=True,
                source_url=url,
                report_timestamp_et=slot_utc.astimezone(ET_TZ).isoformat(),
                captured_at_utc=now,
                raw_pdf_sha256=raw_sha,
                raw_text=raw_text,
                teams_submitted=tuple(submitted),
                teams_not_yet_submitted=tuple(not_sub),
                player_statuses=tuple(p_statuses),
                failure_code="OK",
            )

    return NbaOfficialPdfSnapshot(
        ok=False,
        source_url=candidates[0][0] if candidates else "",
        report_timestamp_et="",
        captured_at_utc=now,
        raw_pdf_sha256="",
        raw_text="",
        teams_submitted=(),
        teams_not_yet_submitted=(),
        player_statuses=(),
        failure_code="NBA_OFFICIAL_PDF_UNAVAILABLE",
    )


# ---------------------------------------------------------------------------
# 3. ESPN Multi-Sport Summary, Weather (NFL), QB/OL Status & Schedule Finder
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EspnPregameSummarySnapshot:
    ok: bool
    sport: str
    event_id: str
    source_url: str
    captured_at_utc: datetime
    event_start_utc: Optional[datetime]
    raw_json_sha256: str
    injuries_by_team: Dict[str, List[Dict[str, str]]]
    confirmed_starters_by_team: Dict[str, List[str]]
    injury_report_verified: bool
    confirmed_starters_verified: bool
    failure_code: str = "OK"
    # NFL / outdoor venue weather & critical position context
    venue_indoor: Optional[bool] = None
    weather_temp_f: Optional[float] = None
    weather_wind_mph: Optional[float] = None
    weather_condition: str = ""
    high_wind_or_precip_flag: bool = False
    qb_unresolved_teams: Tuple[str, ...] = ()
    ol_out_count_by_team: Dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class UpcomingSlateEvent:
    sport: str
    event_id: str
    matchup: str
    away_team: str
    home_team: str
    event_start_utc: datetime
    source_url: str


def build_espn_summary_url(sport: str, event_id: str) -> str:
    sp = sport.strip().upper()
    if sp not in ESPN_SPORT_PATHS:
        raise ValueError(f"UNSUPPORTED_ESPN_SPORT: {sport!r}")
    ev = str(event_id).strip()
    if not re.match(r"^[0-9]{5,15}$", ev):
        raise ValueError(f"INVALID_ESPN_EVENT_ID: {event_id!r}")
    return f"https://site.api.espn.com/apis/site/v2/sports/{ESPN_SPORT_PATHS[sp]}/summary?event={ev}"


def build_espn_scoreboard_url(sport: str, date_yyyymmdd: str) -> str:
    sp = sport.strip().upper()
    if sp not in ESPN_SPORT_PATHS:
        raise ValueError(f"UNSUPPORTED_ESPN_SPORT: {sport!r}")
    if not re.match(r"^[0-9]{8}$", date_yyyymmdd):
        raise ValueError(f"INVALID_DATE_YYYYMMDD: {date_yyyymmdd!r}")
    return f"https://site.api.espn.com/apis/site/v2/sports/{ESPN_SPORT_PATHS[sp]}/scoreboard?dates={date_yyyymmdd}"


def _norm_team_code(code: str, sport: str) -> str:
    c = str(code or "").strip().upper()
    if sport.upper() == "NBA":
        return NBA_TEAM_CODE_ALIASES.get(c, c)
    return c


def fetch_espn_upcoming_slate(
    *,
    sport: str,
    http_client: HttpClient,
    reference_utc: Optional[datetime] = None,
    lookahead_days: int = 7,
) -> List[UpcomingSlateEvent]:
    """
    Schedule-driven upcoming game discovery across `lookahead_days`.
    Fixes the empty two-day search window trap (NFL Mon-Wed gaps) by advancing
    across dates until real upcoming pregame events (`start_utc > now`) are found.
    """
    now = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sp = "NCAAB" if sport.strip().upper() == "CBB" else sport.strip().upper()
    ref_et = now.astimezone(ET_TZ)
    found: List[UpcomingSlateEvent] = []
    seen_ids: set[str] = set()

    for offset in range(max(1, lookahead_days)):
        day_str = (ref_et + timedelta(days=offset)).strftime("%Y%m%d")
        url = build_espn_scoreboard_url(sp, day_str)
        status, body = http_client.get_bytes(url)
        if status != 200 or not body:
            continue
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            continue

        for ev in data.get("events", []):
            ev_id = str(ev.get("id", "")).strip()
            if not ev_id or ev_id in seen_ids:
                continue
            raw_date = ev.get("date", "")
            try:
                start_utc = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00")).astimezone(timezone.utc)
            except ValueError:
                continue
            if start_utc <= now:
                continue

            comps = ev.get("competitions", [])
            away_code, home_code = "", ""
            if isinstance(comps, list) and comps:
                for comp in comps[0].get("competitors", []):
                    abbr = _norm_team_code(comp.get("team", {}).get("abbreviation", ""), sp)
                    if comp.get("homeAway") == "away":
                        away_code = abbr
                    elif comp.get("homeAway") == "home":
                        home_code = abbr

            matchup = str(ev.get("name") or f"{away_code} at {home_code}").strip()
            seen_ids.add(ev_id)
            found.append(
                UpcomingSlateEvent(
                    sport=sp,
                    event_id=ev_id,
                    matchup=matchup,
                    away_team=away_code,
                    home_team=home_code,
                    event_start_utc=start_utc,
                    source_url=url,
                )
            )
    return found


def _extract_nfl_weather(payload: dict) -> Tuple[Optional[bool], Optional[float], Optional[float], str, bool]:
    """Parse ESPN `gameInfo.venue.indoor` and `gameInfo.weather` cleanly."""
    game_info = payload.get("gameInfo", {})
    if not isinstance(game_info, dict):
        return None, None, None, "", False

    venue = game_info.get("venue", {})
    indoor: Optional[bool] = None
    if isinstance(venue, dict) and "indoor" in venue:
        indoor = bool(venue["indoor"])

    weather = game_info.get("weather", {})
    temp_f: Optional[float] = None
    wind_mph: Optional[float] = None
    cond = ""
    if isinstance(weather, dict):
        if weather.get("temperature") is not None:
            try:
                temp_f = float(weather["temperature"])
            except (TypeError, ValueError):
                temp_f = None
        cond = str(weather.get("displayValue") or weather.get("conditionId") or "").strip()
        for wkey in ("gust", "windSpeed"):
            if weather.get(wkey) is not None:
                try:
                    wind_mph = max(wind_mph or 0.0, float(weather[wkey]))
                except (TypeError, ValueError):
                    pass
        if wind_mph is None and cond:
            m = WIND_MPH_RE.search(cond)
            if m:
                wind_mph = float(m.group(1))

    high_risk = False
    if indoor is not True:
        if (wind_mph is not None and wind_mph >= 15.0) or bool(PRECIP_WEATHER_RE.search(cond)):
            high_risk = True

    return indoor, temp_f, wind_mph, cond, high_risk


def fetch_espn_pregame_summary(
    *,
    sport: str,
    event_id: str,
    http_client: HttpClient,
    explicit_url: Optional[str] = None,
    reference_utc: Optional[datetime] = None,
) -> EspnPregameSummarySnapshot:
    now = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sp = sport.strip().upper()
    if sp == "CBB":
        sp = "NCAAB"

    try:
        url = validate_allowed_https_url(explicit_url) if explicit_url else build_espn_summary_url(sp, event_id)
    except ValueError as exc:
        return EspnPregameSummarySnapshot(
            ok=False, sport=sp, event_id=str(event_id), source_url=str(explicit_url or ""),
            captured_at_utc=now, event_start_utc=None, raw_json_sha256="",
            injuries_by_team={}, confirmed_starters_by_team={},
            injury_report_verified=False, confirmed_starters_verified=False,
            failure_code=str(exc).split(":")[0],
        )

    status_code, body = http_client.get_bytes(url)
    if status_code != 200 or not body:
        return EspnPregameSummarySnapshot(
            ok=False, sport=sp, event_id=str(event_id), source_url=url,
            captured_at_utc=now, event_start_utc=None, raw_json_sha256="",
            injuries_by_team={}, confirmed_starters_by_team={},
            injury_report_verified=False, confirmed_starters_verified=False,
            failure_code=f"ESPN_HTTP_{status_code}_ERROR",
        )

    raw_sha = hashlib.sha256(body).hexdigest()
    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception:
        return EspnPregameSummarySnapshot(
            ok=False, sport=sp, event_id=str(event_id), source_url=url,
            captured_at_utc=now, event_start_utc=None, raw_json_sha256=raw_sha,
            injuries_by_team={}, confirmed_starters_by_team={},
            injury_report_verified=False, confirmed_starters_verified=False,
            failure_code="ESPN_INVALID_JSON",
        )

    event_start_utc: Optional[datetime] = None
    header = payload.get("header", {})
    comps = header.get("competitions", [])
    if isinstance(comps, list) and comps:
        raw_date = comps[0].get("date")
        if isinstance(raw_date, str) and raw_date:
            try:
                event_start_utc = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).astimezone(timezone.utc)
            except ValueError:
                event_start_utc = None

    injuries_by_team: Dict[str, List[Dict[str, str]]] = {}
    qb_unresolved: set[str] = set()
    ol_out_counts: Dict[str, int] = {}

    raw_injuries = payload.get("injuries", [])
    if isinstance(raw_injuries, list):
        for team_block in raw_injuries:
            t_info = team_block.get("team", {})
            t_code = _norm_team_code(t_info.get("abbreviation", ""), sp)
            if not t_code:
                continue
            entries: List[Dict[str, str]] = []
            for inj in team_block.get("injuries", []):
                ath = inj.get("athlete", {})
                name = str(ath.get("displayName", "")).strip()
                pos = str((ath.get("position") or {}).get("abbreviation", "")).strip().upper()
                st = str(inj.get("status", "UNKNOWN")).strip().upper()
                detail = str(inj.get("shortComment") or inj.get("longComment") or "").strip()
                if name:
                    entries.append({"player": name, "position": pos, "status": st, "detail": detail})
                if sp == "NFL":
                    if pos == "QB" and st in ("QUESTIONABLE", "DOUBTFUL", "OUT", "UNKNOWN"):
                        qb_unresolved.add(t_code)
                    if pos in OL_POSITIONS and st in ("OUT", "DOUBTFUL", "INJURED RESERVE"):
                        ol_out_counts[t_code] = ol_out_counts.get(t_code, 0) + 1
            injuries_by_team[t_code] = entries

    confirmed_starters_by_team: Dict[str, List[str]] = {}
    rosters = payload.get("rosters", [])
    if isinstance(rosters, list):
        for team_roster in rosters:
            t_info = team_roster.get("team", {})
            t_code = _norm_team_code(t_info.get("abbreviation", ""), sp)
            if not t_code:
                continue
            starters: List[str] = []
            for entry in team_roster.get("roster", []):
                if entry.get("starter") is True and entry.get("confirmed", True) is True:
                    ath = entry.get("athlete", {})
                    name = str(ath.get("displayName", "")).strip()
                    if name:
                        starters.append(name)
            if len(starters) >= 5:
                confirmed_starters_by_team[t_code] = starters

    indoor, temp_f, wind_mph, cond, high_risk = _extract_nfl_weather(payload)

    if event_start_utc is not None and now >= event_start_utc:
        return EspnPregameSummarySnapshot(
            ok=False, sport=sp, event_id=str(event_id), source_url=url,
            captured_at_utc=now, event_start_utc=event_start_utc, raw_json_sha256=raw_sha,
            injuries_by_team=injuries_by_team, confirmed_starters_by_team=confirmed_starters_by_team,
            injury_report_verified=False, confirmed_starters_verified=False,
            failure_code="EVIDENCE_POST_START_LEAKAGE",
            venue_indoor=indoor, weather_temp_f=temp_f, weather_wind_mph=wind_mph,
            weather_condition=cond, high_wind_or_precip_flag=high_risk,
            qb_unresolved_teams=tuple(sorted(qb_unresolved)), ol_out_count_by_team=ol_out_counts,
        )

    return EspnPregameSummarySnapshot(
        ok=True,
        sport=sp,
        event_id=str(event_id),
        source_url=url,
        captured_at_utc=now,
        event_start_utc=event_start_utc,
        raw_json_sha256=raw_sha,
        injuries_by_team=injuries_by_team,
        confirmed_starters_by_team=confirmed_starters_by_team,
        injury_report_verified=isinstance(raw_injuries, list),
        confirmed_starters_verified=bool(confirmed_starters_by_team),
        failure_code="OK",
        venue_indoor=indoor,
        weather_temp_f=temp_f,
        weather_wind_mph=wind_mph,
        weather_condition=cond,
        high_wind_or_precip_flag=high_risk,
        qb_unresolved_teams=tuple(sorted(qb_unresolved)),
        ol_out_count_by_team=ol_out_counts,
    )


# ---------------------------------------------------------------------------
# 4. NHL Official Web API (`api-web.nhle.com`) & ESPN Goalie Confirmation Hook
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NhlTeamGoalieStatus:
    team_code: str
    goalie_name: str
    confirmation_state: Literal["CONFIRMED", "PROBABLE", "UNCONFIRMED"]
    source_url: str


@dataclass(frozen=True)
class NhlPregameGoalieSnapshot:
    ok: bool
    source_url: str
    captured_at_utc: datetime
    raw_json_sha256: str
    goalies_by_team: Dict[str, NhlTeamGoalieStatus]
    failure_code: str = "OK"


def build_nhl_landing_url(nhl_game_id: str) -> str:
    gid = str(nhl_game_id).strip()
    if not re.match(r"^[0-9]{8,12}$", gid):
        raise ValueError(f"INVALID_NHL_GAME_ID: {nhl_game_id!r}")
    return f"https://api-web.nhle.com/v1/gamecenter/{gid}/landing"


def fetch_nhl_pregame_goalies_from_nhl_api(
    *,
    nhl_game_id: str,
    http_client: HttpClient,
    reference_utc: Optional[datetime] = None,
) -> NhlPregameGoalieSnapshot:
    """
    Query Official NHL Web API `/v1/gamecenter/{gameId}/landing`.
    Only marks `CONFIRMED` when the official roster/goalie comparison explicitly
    flags a confirmed starter; probable/unlisted goalies NEVER upgrade to CONFIRMED.
    """
    now = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        url = build_nhl_landing_url(nhl_game_id)
    except ValueError as exc:
        return NhlPregameGoalieSnapshot(
            ok=False, source_url="", captured_at_utc=now, raw_json_sha256="",
            goalies_by_team={}, failure_code=str(exc).split(":")[0],
        )

    status, body = http_client.get_bytes(url)
    if status != 200 or not body:
        return NhlPregameGoalieSnapshot(
            ok=False, source_url=url, captured_at_utc=now, raw_json_sha256="",
            goalies_by_team={}, failure_code=f"NHL_API_HTTP_{status}_ERROR",
        )

    raw_sha = hashlib.sha256(body).hexdigest()
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return NhlPregameGoalieSnapshot(
            ok=False, source_url=url, captured_at_utc=now, raw_json_sha256=raw_sha,
            goalies_by_team={}, failure_code="NHL_API_INVALID_JSON",
        )

    # Anti-leakage check against official startTimeUTC
    raw_start = data.get("startTimeUTC")
    if isinstance(raw_start, str) and raw_start:
        try:
            start_utc = datetime.fromisoformat(raw_start.replace("Z", "+00:00")).astimezone(timezone.utc)
            if now >= start_utc:
                return NhlPregameGoalieSnapshot(
                    ok=False, source_url=url, captured_at_utc=now, raw_json_sha256=raw_sha,
                    goalies_by_team={}, failure_code="EVIDENCE_POST_START_LEAKAGE",
                )
        except ValueError:
            pass

    goalies: Dict[str, NhlTeamGoalieStatus] = {}
    matchup = data.get("matchup", {})
    gc = matchup.get("goalieComparison", {}) if isinstance(matchup, dict) else {}

    for side_key, team_key in (("awayTeam", "awayTeam"), ("homeTeam", "homeTeam")):
        t_obj = data.get(team_key, {})
        t_code = str(t_obj.get("abbrev", "")).strip().upper()
        if not t_code:
            continue
        side_gc = gc.get(side_key, {}) if isinstance(gc, dict) else {}
        leaders = side_gc.get("leaders", []) if isinstance(side_gc, dict) else []
        confirmed_entry = next(
            (g for g in leaders if isinstance(g, dict) and g.get("confirmedStarter") is True),
            None,
        )
        if confirmed_entry:
            g_name = str(
                (confirmed_entry.get("name") or {}).get("default")
                if isinstance(confirmed_entry.get("name"), dict)
                else confirmed_entry.get("name", "")
            ).strip()
            goalies[t_code] = NhlTeamGoalieStatus(
                team_code=t_code, goalie_name=g_name or "CONFIRMED_STARTER",
                confirmation_state="CONFIRMED", source_url=url,
            )
        elif leaders and isinstance(leaders[0], dict):
            g_name = str(
                (leaders[0].get("name") or {}).get("default")
                if isinstance(leaders[0].get("name"), dict)
                else leaders[0].get("name", "")
            ).strip()
            goalies[t_code] = NhlTeamGoalieStatus(
                team_code=t_code, goalie_name=g_name or "UNKNOWN",
                confirmation_state="PROBABLE", source_url=url,
            )
        else:
            goalies[t_code] = NhlTeamGoalieStatus(
                team_code=t_code, goalie_name="UNKNOWN",
                confirmation_state="UNCONFIRMED", source_url=url,
            )

    return NhlPregameGoalieSnapshot(
        ok=True, source_url=url, captured_at_utc=now, raw_json_sha256=raw_sha,
        goalies_by_team=goalies, failure_code="OK",
    )


def fetch_nhl_pregame_goalies_from_espn_scoreboard(
    *,
    date_yyyymmdd: str,
    http_client: HttpClient,
    reference_utc: Optional[datetime] = None,
) -> NhlPregameGoalieSnapshot:
    """
    Parse ESPN NHL Scoreboard `probables` (marks CONFIRMED only when ESPN status
    explicitly says confirmed; probable/expected goalies remain PROBABLE -> HOLD).
    """
    now = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    url = build_espn_scoreboard_url("NHL", date_yyyymmdd)
    status, body = http_client.get_bytes(url)
    if status != 200 or not body:
        return NhlPregameGoalieSnapshot(
            ok=False, source_url=url, captured_at_utc=now, raw_json_sha256="",
            goalies_by_team={}, failure_code=f"ESPN_NHL_HTTP_{status}_ERROR",
        )

    raw_sha = hashlib.sha256(body).hexdigest()
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return NhlPregameGoalieSnapshot(
            ok=False, source_url=url, captured_at_utc=now, raw_json_sha256=raw_sha,
            goalies_by_team={}, failure_code="ESPN_NHL_INVALID_JSON",
        )

    goalies: Dict[str, NhlTeamGoalieStatus] = {}
    for ev in data.get("events", []):
        for comp in ev.get("competitions", []):
            for team_entry in comp.get("competitors", []):
                t_code = str((team_entry.get("team") or {}).get("abbreviation", "")).strip().upper()
                if not t_code:
                    continue
                probs = team_entry.get("probables", [])
                if not probs:
                    goalies[t_code] = NhlTeamGoalieStatus(
                        team_code=t_code, goalie_name="UNKNOWN",
                        confirmation_state="UNCONFIRMED", source_url=url,
                    )
                    continue
                p0 = probs[0]
                g_name = str((p0.get("athlete") or {}).get("displayName", "UNKNOWN")).strip()
                st_text = str((p0.get("status") or {}).get("name") or p0.get("status") or "").strip().lower()
                is_confirmed = ("confirmed" in st_text) and ("unconfirmed" not in st_text)
                goalies[t_code] = NhlTeamGoalieStatus(
                    team_code=t_code,
                    goalie_name=g_name,
                    confirmation_state="CONFIRMED" if is_confirmed else "PROBABLE",
                    source_url=url,
                )

    return NhlPregameGoalieSnapshot(
        ok=True, source_url=url, captured_at_utc=now, raw_json_sha256=raw_sha,
        goalies_by_team=goalies, failure_code="OK",
    )


# ---------------------------------------------------------------------------
# 5. Evidence Assembly & Autonomous Board Hydration Pipeline
# ---------------------------------------------------------------------------

def _parse_tip_ct_to_utc(tip_ct: object, fallback_utc: datetime) -> datetime:
    if tip_ct is None or (isinstance(tip_ct, float) and pd.isna(tip_ct)):
        return fallback_utc
    s = str(tip_ct).strip()
    for fmt in ("%Y-%m-%d %I:%M %p", "%Y-%m-%d %H:%M"):
        try:
            dt_local = datetime.strptime(s, fmt).replace(tzinfo=CT_TZ)
            return dt_local.astimezone(timezone.utc)
        except ValueError:
            continue
    return fallback_utc


def _compose_team_source_snippet(
    *,
    sport: str,
    team_code: str,
    opponent_code: str,
    player_name: str,
    espn_snap: Optional[EspnPregameSummarySnapshot],
    nba_pdf: Optional[NbaOfficialPdfSnapshot],
    nhl_goalies: Optional[NhlPregameGoalieSnapshot],
) -> Tuple[str, str, bool, Optional[str], List[str], str, Optional[bool]]:
    """
    Combine Official NBA 15-min PDF + ESPN summary (with NFL weather/QB/OL) +
    NHL goalie feeds into a concise, auditable source snippet.
    Returns:
      (raw_snippet, primary_source_url, official_report_filed,
       deterministic_player_status, key_teammates_out, deterministic_role,
       goalie_or_qb_confirmed)
    """
    lines: List[str] = []
    source_url = "https://site.api.espn.com"
    official_filed = True
    player_status: Optional[str] = None
    teammates_out: List[str] = []
    role = "UNKNOWN"
    goalie_or_qb_confirmed: Optional[bool] = None
    p_low = player_name.strip().lower()

    # 1. Official NBA PDF
    if sport == "NBA" and nba_pdf is not None:
        source_url = nba_pdf.source_url or source_url
        if not nba_pdf.ok:
            official_filed = False
            lines.append(f"Official NBA injury PDF unavailable ({nba_pdf.failure_code}).")
        elif team_code in nba_pdf.teams_not_yet_submitted:
            official_filed = False
            lines.append(f"Official NBA Injury Report ({nba_pdf.report_timestamp_et}): {team_code} NOT YET SUBMITTED.")
        else:
            team_rows = [r for r in nba_pdf.player_statuses if r.team_code == team_code]
            lines.append(
                f"Official NBA Injury Report ({nba_pdf.report_timestamp_et}) filed for {team_code} "
                f"({len(team_rows)} listed entries)."
            )
            for r in team_rows:
                lines.append(f"  - {r.player_name}: {r.status} ({r.reason})")
                if r.player_name.strip().lower() == p_low:
                    player_status = r.status
                elif r.status in ("OUT", "DOUBTFUL"):
                    teammates_out.append(r.player_name)
            if player_status is None:
                player_status = "ACTIVE"

    # 2. NHL Mandatory Starting Goalie Confirmation (BOTH teams must be CONFIRMED!)
    if sport == "NHL":
        if nhl_goalies is None or not nhl_goalies.ok:
            goalie_or_qb_confirmed = False
            official_filed = False
            lines.append("NHL starting goalies unconfirmed (goalie feed unavailable).")
        else:
            source_url = nhl_goalies.source_url or source_url
            own_g = nhl_goalies.goalies_by_team.get(team_code)
            opp_g = nhl_goalies.goalies_by_team.get(opponent_code) if opponent_code else None
            own_ok = own_g is not None and own_g.confirmation_state == "CONFIRMED"
            opp_ok = (opp_g is not None and opp_g.confirmation_state == "CONFIRMED") if opponent_code else True
            goalie_or_qb_confirmed = bool(own_ok and opp_ok)
            if not goalie_or_qb_confirmed:
                official_filed = False
                lines.append(
                    f"NHL goalie unconfirmed ({team_code}={own_g.confirmation_state if own_g else 'UNCONFIRMED'}, "
                    f"{opponent_code}={opp_g.confirmation_state if opp_g else 'UNCONFIRMED'})."
                )
            else:
                lines.append(
                    f"NHL confirmed starting goalies: {team_code}={own_g.goalie_name}, "
                    f"{opponent_code}={opp_g.goalie_name if opp_g else 'N/A'}."
                )

    # 3. ESPN Summary (Injuries, Confirmed Starters, NFL Weather/QB/OL)
    if espn_snap is not None and espn_snap.ok:
        if source_url == "https://site.api.espn.com":
            source_url = espn_snap.source_url
        espn_inj = espn_snap.injuries_by_team.get(team_code, [])
        lines.append(f"ESPN game summary ({espn_snap.event_id}) injuries for {team_code}: {len(espn_inj)} entries.")
        for entry in espn_inj:
            lines.append(f"  - {entry['player']} ({entry.get('position', '')}): {entry['status']} ({entry['detail']})")
            if entry["player"].strip().lower() == p_low and player_status is None:
                player_status = entry["status"]
            elif entry["status"] in ("OUT", "DOUBTFUL") and entry["player"] not in teammates_out:
                teammates_out.append(entry["player"])

        if sport == "NFL":
            if team_code in espn_snap.qb_unresolved_teams:
                goalie_or_qb_confirmed = False
                official_filed = False
                lines.append(f"NFL QB status pending/unresolved for {team_code}.")
            else:
                goalie_or_qb_confirmed = True
            ol_out = espn_snap.ol_out_count_by_team.get(team_code, 0)
            if ol_out >= 2:
                lines.append(f"NFL offensive line attrition warning: {ol_out} OL out/doubtful for {team_code}.")
            if espn_snap.venue_indoor is True:
                lines.append("Venue: INDOOR / DOME (weather neutral).")
            elif espn_snap.high_wind_or_precip_flag:
                lines.append(
                    f"NFL OUTDOOR WEATHER ALERT: temp={espn_snap.weather_temp_f}F, "
                    f"wind={espn_snap.weather_wind_mph}mph, cond={espn_snap.weather_condition}."
                )

        if team_code in espn_snap.confirmed_starters_by_team:
            starters = espn_snap.confirmed_starters_by_team[team_code]
            lines.append(f"Official starting lineup announced for {team_code}: {', '.join(starters)}.")
            role = "CONFIRMED_STARTER" if any(s.strip().lower() == p_low for s in starters) else "CONFIRMED_BENCH"
        else:
            lines.append(f"Starting lineup for {team_code} not yet officially announced (projected only).")
    elif espn_snap is not None and not espn_snap.ok:
        lines.append(f"ESPN game summary unavailable ({espn_snap.failure_code}).")

    if player_status is None:
        player_status = "ACTIVE" if official_filed else "UNKNOWN"
    elif player_status in ("PROBABLE", "AVAILABLE"):
        player_status = "ACTIVE"

    return "\n".join(lines), source_url, official_filed, player_status, teammates_out, role, goalie_or_qb_confirmed


def hydrate_board_with_live_pregame_sources(
    df: pd.DataFrame,
    *,
    http_client: Optional[HttpClient] = None,
    mode: Literal["gemini", "deterministic_only"] = "deterministic_only",
    gemini_transport: Optional[EvidenceTransport] = None,
    breaker: Optional[GeminiCircuitBreaker] = None,
    model_name: Optional[str] = None,
    official_nba_pdf_permitted: bool = True,
    explicit_nba_pdf_url: Optional[str] = None,
    nhl_goalie_source: Literal["nhl_api", "espn_scoreboard"] = "espn_scoreboard",
    reference_utc: Optional[datetime] = None,
) -> Tuple[pd.DataFrame, List[EvidenceExtractionResult], Dict[str, object]]:
    """
    Autonomously fetch official NBA 15-min PDF, ESPN pregame summaries (incl. NFL
    weather + QB/OL checks), and NHL starting goalie status, parse through Pipe 1
    (Gemini structured outputs OR $0 deterministic mode), and apply verified evidence
    to the prop board before rescoring.
    """
    now = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    client = http_client or StdlibHttpClient()

    leagues_upper = {str(lg).strip().upper() for lg in df.get("League", [])}
    nba_pdf: Optional[NbaOfficialPdfSnapshot] = None
    if "NBA" in leagues_upper and official_nba_pdf_permitted:
        nba_pdf = fetch_latest_nba_official_pdf(
            http_client=client,
            reference_utc=now,
            explicit_url=explicit_nba_pdf_url,
        )

    # NHL goalie snapshot cache (by date or explicit NHL game ID)
    nhl_goalie_by_game: Dict[str, NhlPregameGoalieSnapshot] = {}
    nhl_scoreboard_snap: Optional[NhlPregameGoalieSnapshot] = None
    if "NHL" in leagues_upper:
        if nhl_goalie_source == "nhl_api" and "NHL game ID" in df.columns:
            for gid in df[df["League"].str.upper() == "NHL"]["NHL game ID"].dropna().unique():
                g_str = str(gid).strip()
                nhl_goalie_by_game[g_str] = fetch_nhl_pregame_goalies_from_nhl_api(
                    nhl_game_id=g_str, http_client=client, reference_utc=now
                )
        else:
            date_et = now.astimezone(ET_TZ).strftime("%Y%m%d")
            nhl_scoreboard_snap = fetch_nhl_pregame_goalies_from_espn_scoreboard(
                date_yyyymmdd=date_et, http_client=client, reference_utc=now
            )

    # ESPN summary cache per unique (sport, event_id)
    espn_cache: Dict[Tuple[str, str], EspnPregameSummarySnapshot] = {}
    if "ESPN target event ID" in df.columns:
        cols_e = ["League", "ESPN target event ID"] + (["ESPN game summary"] if "ESPN game summary" in df.columns else [])
        for _, erow in df[cols_e].drop_duplicates(subset=["League", "ESPN target event ID"]).iterrows():
            lg = str(erow["League"]).strip().upper()
            sp = "NCAAB" if lg == "CBB" else lg
            ev_id = str(erow["ESPN target event ID"]).strip()
            if not ev_id or ev_id.lower() == "nan":
                continue
            exp_url = str(erow["ESPN game summary"]).strip() if "ESPN game summary" in erow and pd.notna(erow["ESPN game summary"]) else None
            espn_cache[(sp, ev_id)] = fetch_espn_pregame_summary(
                sport=sp, event_id=ev_id, http_client=client, explicit_url=exp_url, reference_utc=now
            )

    results: List[EvidenceExtractionResult] = []
    active_breaker = breaker or GeminiCircuitBreaker(max_calls_per_run=50)
    active_transport = gemini_transport
    if mode == "gemini" and active_transport is None:
        active_transport = GoogleGenAITransport()

    for _, row in df.iterrows():
        lg = str(row.get("League", "")).strip().upper()
        sport: Literal["NBA", "NCAAB", "NFL", "NHL"] = "NCAAB" if lg == "CBB" else lg  # type: ignore[assignment]
        matchup = str(row.get("Matchup", "")).strip()
        team_code = _norm_team_code(str(row.get("Board team", "")), sport)
        opp_code = _norm_team_code(str(row.get("Board opponent", "")), sport)
        player_name = str(row.get("Player", "")).strip()
        ev_id = str(row.get("ESPN target event ID", "")).strip()

        espn_snap = espn_cache.get((sport, ev_id))
        event_start_utc = (
            espn_snap.event_start_utc
            if (espn_snap is not None and espn_snap.event_start_utc is not None)
            else _parse_tip_ct_to_utc(row.get("Tip CT"), now + timedelta(hours=2))
        )

        row_nhl_goalies: Optional[NhlPregameGoalieSnapshot] = None
        if sport == "NHL":
            gid = str(row.get("NHL game ID", "")).strip()
            row_nhl_goalies = nhl_goalie_by_game.get(gid) or nhl_scoreboard_snap

        snippet, src_url, official_filed, det_status, det_outs, det_role, gq_ok = _compose_team_source_snippet(
            sport=sport,
            team_code=team_code,
            opponent_code=opp_code,
            player_name=player_name,
            espn_snap=espn_snap,
            nba_pdf=nba_pdf if sport == "NBA" else None,
            nhl_goalies=row_nhl_goalies,
        )

        if mode == "gemini":
            assert active_transport is not None
            res = extract_pregame_evidence_guarded(
                sport=sport,
                matchup=matchup,
                team_code=team_code,
                player_name=player_name,
                raw_report_text=snippet,
                source_url=src_url,
                event_start_utc=event_start_utc,
                breaker=active_breaker,
                transport=active_transport,
                model_name=model_name,
                now_utc=now,
            )
            results.append(res)
        else:
            if now >= event_start_utc:
                results.append(
                    EvidenceExtractionResult(
                        ok=False, sport=sport, matchup=matchup, team_code=team_code,
                        player_name=player_name, evidence=None,
                        failure_code="EVIDENCE_POST_START_LEAKAGE",
                        force_hold=True, team_pending_hold=False,
                        evidence_sha256=hashlib.sha256(snippet.encode("utf-8")).hexdigest(),
                        model_used="DETERMINISTIC_PARSER_V1",
                    )
                )
                continue

            avail: Literal["ACTIVE", "QUESTIONABLE", "DOUBTFUL", "OUT", "UNKNOWN"] = (
                det_status if det_status in ("ACTIVE", "QUESTIONABLE", "DOUBTFUL", "OUT", "UNKNOWN") else "UNKNOWN"  # type: ignore[assignment]
            )
            ev = PregameRoleEvidence(
                sport=sport,
                matchup=matchup,
                team_code=team_code,
                player_name=player_name,
                availability_status=avail,
                confirmed_role=det_role,  # type: ignore[arg-type]
                official_team_report_filed=official_filed,
                key_teammates_out=det_outs,
                goalie_or_qb_confirmed=gq_ok,
                source_url=src_url,
                captured_at_utc=now,
                notes=snippet[:380],
            )
            team_pending = (not official_filed) or (sport in ("NHL", "NFL") and gq_ok is False)
            force_hold = team_pending or (avail in ("OUT", "DOUBTFUL", "QUESTIONABLE", "UNKNOWN"))
            digest = hashlib.sha256(
                json.dumps(ev.model_dump(mode="json"), sort_keys=True).encode("utf-8")
            ).hexdigest()
            results.append(
                EvidenceExtractionResult(
                    ok=True,
                    sport=sport,
                    matchup=matchup,
                    team_code=team_code,
                    player_name=player_name,
                    evidence=ev,
                    failure_code="OK" if not force_hold else (
                        "NHL_GOALIE_UNCONFIRMED" if (sport == "NHL" and gq_ok is False)
                        else "NFL_QB_STATUS_UNRESOLVED" if (sport == "NFL" and gq_ok is False)
                        else "OFFICIAL_TEAM_REPORT_PENDING" if team_pending
                        else f"PLAYER_AVAILABILITY_{avail}"
                    ),
                    force_hold=force_hold,
                    team_pending_hold=team_pending,
                    evidence_sha256=digest,
                    model_used="DETERMINISTIC_PARSER_V1",
                )
            )

    hydrated_df = apply_evidence_to_prop_board(df, results)

    receipt: Dict[str, object] = {
        "captured_at_utc": now.isoformat(),
        "mode": mode,
        "model_used": (model_name or DEFAULT_EVIDENCE_MODEL) if mode == "gemini" else "DETERMINISTIC_PARSER_V1",
        "nba_official_pdf": {
            "fetched": nba_pdf is not None,
            "ok": nba_pdf.ok if nba_pdf else False,
            "source_url": nba_pdf.source_url if nba_pdf else "",
            "report_timestamp_et": nba_pdf.report_timestamp_et if nba_pdf else "",
            "raw_pdf_sha256": nba_pdf.raw_pdf_sha256 if nba_pdf else "",
            "teams_submitted": list(nba_pdf.teams_submitted) if nba_pdf else [],
            "teams_not_yet_submitted": list(nba_pdf.teams_not_yet_submitted) if nba_pdf else [],
            "failure_code": nba_pdf.failure_code if nba_pdf else "NOT_REQUESTED",
        },
        "nhl_goalies_fetched": bool(nhl_goalie_by_game or nhl_scoreboard_snap),
        "espn_events_fetched": len(espn_cache),
        "espn_events_ok": sum(1 for s in espn_cache.values() if s.ok),
        "nfl_high_weather_events": [
            s.event_id for s in espn_cache.values() if s.sport == "NFL" and s.high_wind_or_precip_flag
        ],
        "players_hydrated": len(results),
        "players_forced_hold": sum(1 for r in results if r.force_hold),
        "circuit_breaker_tripped_code": active_breaker.tripped_code,
        "runtime_generation": "V17_ACTIVE",
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "can_execute": False,
    }
    return hydrated_df, results, receipt


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="WOW V17 Pipe 1 Autonomous Pregame Fetcher (NBA/NCAAB/NFL/NHL) + Multi-Sport Rescorer"
    )
    parser.add_argument("--input", required=True, help="Input prop board CSV")
    parser.add_argument("--output", required=True, help="Output rescored CSV")
    parser.add_argument("--receipt", default="pregame_hydration_receipt.json", help="Audit receipt JSON path")
    parser.add_argument("--mode", choices=("deterministic_only", "gemini"), default="deterministic_only")
    parser.add_argument("--nhl-goalie-source", choices=("espn_scoreboard", "nhl_api"), default="espn_scoreboard")
    parser.add_argument("--model", default=None, help=f"Gemini model override (default: {DEFAULT_EVIDENCE_MODEL})")
    parser.add_argument("--breaker-state", default=".wow_gemini_breaker_state.json")
    parser.add_argument("--draws", type=int, default=10_000)
    parser.add_argument("--min-lb", type=float, default=0.56)
    parser.add_argument("--max-per-game", type=int, default=1)
    args = parser.parse_args(argv)

    from wow_multisport_prop_rescorer import rescore_prop_board

    board = pd.read_csv(args.input)
    breaker = GeminiCircuitBreaker(state_path=Path(args.breaker_state), max_calls_per_run=50)
    hydrated, _, receipt = hydrate_board_with_live_pregame_sources(
        board,
        mode=args.mode,
        breaker=breaker,
        model_name=args.model,
        nhl_goalie_source=args.nhl_goalie_source,
    )
    rescored = rescore_prop_board(
        hydrated,
        n_draws=args.draws,
        min_lb_for_watch=args.min_lb,
        max_top10_per_game=args.max_per_game,
    )
    rescored.to_csv(args.output, index=False)
    Path(args.receipt).write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
