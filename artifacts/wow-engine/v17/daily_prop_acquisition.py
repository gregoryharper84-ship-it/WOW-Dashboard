"""Server-owned V17 Daily prop acquisition for certified MLB pitcher routes.

Daily must not treat an empty canonical prop snapshot table as proof that the
slate has no prop candidates. The backend already has an official probable-
pitcher schedule source plus governed hydration for the certified pitcher
strikeout/workload routes. This module seeds exact immutable candidate snapshots
before Daily selects rows.

Every attempted candidate receives a deterministic acquisition receipt. Snapshot
write success/failure is therefore observable and reconcilable by Daily; a
persisted count can never silently disappear before canonical readback.

No sportsbook line is invented. When no exact external line feed is available,
we derive only half-point candidate lines from the player's prior-ten official
stat median for forward calibration/discovery. Those rows are explicitly
source_type=AUTONOMOUS_DISCOVERY and remain non-executable. User-supplied
screenshot/PDF rows continue to use /score-pick-request with their exact visible
line and are never replaced by these autonomous candidates.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import re
from statistics import median
from typing import Any, Callable
from zoneinfo import ZoneInfo

import httpx

from pick_request_runtime import PickRequestRow, RawPropEvidence, _snapshot_payload, _validate_evidence
from prop_auto_hydration import MLB_STATS_API_BASE, PropAutoHydrationError
from prop_auto_hydration_router import auto_hydrate_prop_evidence

SPORT = "MLB"
# Retain the historical primary constant for downstream compatibility while the
# acquisition producer now covers every already-certified pitcher workload lane.
STAT_TYPE = "PITCHER_STRIKEOUTS"
STAT_TYPES = (
    "PITCHER_STRIKEOUTS",
    "PITCHING_OUTS",
    "STRIKES_THROWN",
    "BALLS_THROWN",
)
SOURCE_TYPE = "AUTONOMOUS_DISCOVERY"
PLATFORM = "MLB_STATS_API_OFFICIAL_V1"
NBA_DAILY_STAT_TYPES = (
    "POINTS",
    "REBOUNDS",
    "ASSISTS",
    "PRA",
    "POINTS_REBOUNDS",
    "POINTS_ASSISTS",
    "REBOUNDS_ASSISTS",
)
NBA_DAILY_CANONICAL_READBACK_CHUNK_SIZE = 50


def _aware(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _request_schedule(slate_date: str, *, http_get: Any = httpx.get) -> dict[str, Any]:
    response = http_get(
        f"{MLB_STATS_API_BASE}/schedule",
        params={"sportId": "1", "date": slate_date, "hydrate": "probablePitcher,team,venue"},
        timeout=8.0,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise TypeError("MLB schedule response was not an object")
    return payload


def _schedule_pitchers(payload: dict[str, Any], *, requested_date: str, requested_timezone: str, now: datetime) -> list[dict[str, Any]]:
    try:
        zone = ZoneInfo(requested_timezone)
        date.fromisoformat(requested_date)
    except Exception:
        return []
    candidates: list[dict[str, Any]] = []
    for block in payload.get("dates") or []:
        if not isinstance(block, dict):
            continue
        for game in block.get("games") or []:
            if not isinstance(game, dict):
                continue
            event_start = _aware(game.get("gameDate"))
            if event_start is None or event_start <= now or event_start.astimezone(zone).date().isoformat() != requested_date:
                continue
            game_pk = str(game.get("gamePk") or "").strip()
            teams = game.get("teams") if isinstance(game.get("teams"), dict) else {}
            if not game_pk:
                continue
            for side in ("home", "away"):
                side_node = teams.get(side) if isinstance(teams.get(side), dict) else {}
                probable = side_node.get("probablePitcher") if isinstance(side_node.get("probablePitcher"), dict) else {}
                player = " ".join(str(probable.get("fullName") or "").split())
                if not player:
                    continue
                other = "away" if side == "home" else "home"
                opponent_node = teams.get(other) if isinstance(teams.get(other), dict) else {}
                opponent_team = opponent_node.get("team") if isinstance(opponent_node.get("team"), dict) else {}
                opponent = str(opponent_team.get("abbreviation") or opponent_team.get("name") or "").strip() or None
                candidates.append({
                    "event_id": f"MLB:{game_pk}",
                    "event_start_time": event_start.isoformat(),
                    "player": player,
                    "opponent": opponent,
                })
    return candidates


def _candidate_line(game_log: list[float]) -> float:
    """Return a deterministic half-point discovery line; never a market line."""
    center = float(median([float(value) for value in game_log]))
    return float(int(center) + 0.5)


def _base_receipt(candidate: dict[str, Any], stat_type: str = STAT_TYPE) -> dict[str, Any]:
    return {
        "event_id": candidate.get("event_id"),
        "event_start_time": candidate.get("event_start_time"),
        "sport": SPORT,
        "player": candidate.get("player"),
        "opponent": candidate.get("opponent"),
        "stat_type": stat_type,
        "line": None,
        "side": "MORE",
        "source_type": SOURCE_TYPE,
        "platform": PLATFORM,
        "source_snapshot_id": None,
        "write_status": "PREWRITE_PENDING",
        "terminal_reason": None,
        "can_execute": False,
    }


def _acquire_mlb_daily_prop_snapshots(
    *,
    db: Any,
    requested_date: str,
    requested_timezone: str,
    max_candidates: int,
    now: datetime | None = None,
    http_get: Any = httpx.get,
) -> dict[str, Any]:
    """Persist a bounded set of certified MLB pitcher-route discovery snapshots.

    ``max_candidates`` remains a hard row-attempt ceiling. Expanding the producer
    from one route to four therefore cannot multiply an existing Daily or
    scheduler budget unexpectedly.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    result: dict[str, Any] = {
        "status": "COMPLETED",
        "attempted": 0,
        "hydrated": 0,
        "persisted": 0,
        "held": 0,
        "snapshot_write_succeeded": 0,
        "snapshot_write_failed": 0,
        "explicit_prewrite_exclusions": 0,
        "receipts": [],
        "blockers": [],
        "candidate_source": "MLB_OFFICIAL_PROBABLE_PITCHERS",
        "line_source": "PRIOR10_MEDIAN_HALF_POINT_DISCOVERY_ONLY",
        "stat_types": list(STAT_TYPES),
        "can_execute": False,
    }
    if max_candidates <= 0:
        return result
    try:
        schedule = _request_schedule(requested_date, http_get=http_get)
    except Exception as exc:
        result["status"] = "DATA_UNOBTAINABLE"
        result["blockers"] = [f"MLB_PROP_SCHEDULE_ACQUISITION_FAILED:{type(exc).__name__}"]
        return result

    candidates = _schedule_pitchers(schedule, requested_date=requested_date, requested_timezone=requested_timezone, now=now)
    stop = False
    for candidate in candidates:
        for stat_type in STAT_TYPES:
            if result["attempted"] >= max_candidates:
                stop = True
                break
            result["attempted"] += 1
            receipt = _base_receipt(candidate, stat_type)
            result["receipts"].append(receipt)
            try:
                raw = auto_hydrate_prop_evidence(
                    sport=SPORT,
                    player=candidate["player"],
                    stat_type=stat_type,
                    event_start_time=candidate["event_start_time"],
                    http_get=http_get,
                    now=now,
                    source_capture_timestamp=now.isoformat(),
                    source_label="V17_DAILY_AUTONOMOUS_DISCOVERY",
                    opponent=candidate.get("opponent"),
                    canonical_event_id=candidate["event_id"],
                )
                evidence = RawPropEvidence.model_validate(raw)
                evidence.source_timestamps = {
                    **evidence.source_timestamps,
                    "WOW_AUTONOMOUS_DISCOVERY_LINE": now.isoformat(),
                }
                line = _candidate_line(evidence.game_log)
                row = PickRequestRow(
                    row_key=f"daily:{candidate['event_id']}:{candidate['player']}:{stat_type}:{line}",
                    event_id=candidate["event_id"],
                    event_start_time=candidate["event_start_time"],
                    sport=SPORT,
                    player=candidate["player"],
                    stat_type=stat_type,
                    line=line,
                    direction="MORE",
                    evidence=evidence,
                    source_type=SOURCE_TYPE,
                    platform=PLATFORM,
                    opponent=candidate.get("opponent"),
                    source_capture_timestamp=now.isoformat(),
                )
                normalized = _validate_evidence(row, stat_type)
                snapshot_id, _fingerprint, snapshot = _snapshot_payload(row, normalized)
                snapshot["source_snapshot_id"] = snapshot_id
                result["hydrated"] += 1
                receipt.update({
                    "line": line,
                    "source_snapshot_id": snapshot_id,
                    "write_status": "SNAPSHOT_WRITE_PENDING",
                })
                try:
                    db.table("wow_prop_evidence_snapshots").upsert(snapshot, on_conflict="source_snapshot_id").execute()
                except Exception as exc:
                    result["snapshot_write_failed"] += 1
                    result["held"] += 1
                    receipt["write_status"] = "SNAPSHOT_WRITE_FAILED"
                    receipt["terminal_reason"] = f"PROP_SNAPSHOT_WRITE_FAILED:{type(exc).__name__}"
                    result["blockers"].append(f"{candidate['player']}:{stat_type}:{receipt['terminal_reason']}")
                    continue
                result["snapshot_write_succeeded"] += 1
                result["persisted"] += 1
                receipt["write_status"] = "SNAPSHOT_WRITE_SUCCEEDED"
                receipt["terminal_reason"] = "PERSISTED_AWAITING_CANONICAL_READBACK"
            except PropAutoHydrationError as exc:
                result["explicit_prewrite_exclusions"] += 1
                result["held"] += 1
                receipt["write_status"] = "PREWRITE_EXCLUDED"
                receipt["terminal_reason"] = exc.code
                result["blockers"].append(f"{candidate['player']}:{stat_type}:{exc.code}")
            except Exception as exc:
                result["explicit_prewrite_exclusions"] += 1
                result["held"] += 1
                receipt["write_status"] = "PREWRITE_EXCLUDED"
                receipt["terminal_reason"] = f"PROP_DAILY_ACQUISITION_ERROR:{type(exc).__name__}"
                result["blockers"].append(f"{candidate['player']}:{stat_type}:{receipt['terminal_reason']}")
        if stop:
            break

    result["blockers"] = list(dict.fromkeys(result["blockers"]))
    if result["snapshot_write_failed"] > 0 and result["snapshot_write_succeeded"] == 0:
        result["status"] = "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"
    elif result["persisted"] == 0 and result["attempted"] > 0:
        result["status"] = "COMPLETED_WITH_ROW_BLOCKERS"
    elif result["held"] > 0:
        result["status"] = "COMPLETED_WITH_ROW_BLOCKERS"
    return result


def _nba_daily_route_counts(
    receipts: list[dict[str, Any]],
    stat_types: tuple[str, ...],
    *,
    verified_ids_by_route: dict[str, set[str]] | None = None,
) -> dict[str, dict[str, int]]:
    """Count attempted/written rows per route and verified canonical IDs."""
    counts = {
        stat_type: {"attempted": 0, "persisted": 0, "readback_verified": 0}
        for stat_type in stat_types
    }
    for receipt in receipts:
        if not isinstance(receipt, dict) or receipt.get("sport") != "NBA":
            continue
        stat_type = str(receipt.get("stat_type") or "").strip()
        if stat_type not in counts:
            continue
        counts[stat_type]["attempted"] += 1
        snapshot_id = str(receipt.get("source_snapshot_id") or "").strip()
        if receipt.get("write_status") == "SNAPSHOT_WRITE_SUCCEEDED" and snapshot_id:
            counts[stat_type]["persisted"] += 1
    for stat_type, snapshot_ids in (verified_ids_by_route or {}).items():
        if stat_type in counts:
            counts[stat_type]["readback_verified"] = len(snapshot_ids)
    return counts


def _nba_daily_readback_summary(
    *,
    stat_types: tuple[str, ...],
    route_counts: dict[str, dict[str, int]],
    status: str,
    expected_ids: list[str],
    verified_ids: set[str],
    duplicate_receipt_count: int = 0,
) -> dict[str, Any]:
    """Build the bounded canonical readback proof for one NBA pass."""
    missing_ids = sorted(set(expected_ids) - verified_ids)
    routes_persisted = sum(
        1 for counts in route_counts.values() if counts["persisted"] > 0
    )
    routes_readback_verified = sum(
        1
        for counts in route_counts.values()
        if counts["persisted"] > 0
        and counts["readback_verified"] == counts["persisted"]
    )
    balanced = status in {"PASS", "NO_PERSISTED_ROWS"} and duplicate_receipt_count == 0
    return {
        "status": status,
        "scope": "RECEIPT_SNAPSHOT_IDS_ONLY",
        "expected_rows": len(expected_ids),
        "verified_rows": len(set(expected_ids) & verified_ids),
        "duplicate_receipt_count": duplicate_receipt_count,
        "missing_count": len(missing_ids),
        "missing_snapshot_ids": missing_ids,
        "routes_expected": len(stat_types),
        "routes_persisted": routes_persisted,
        "routes_readback_verified": routes_readback_verified,
        "all_seven_routes_persisted": bool(
            balanced
            and len(stat_types) == 7
            and routes_persisted == len(stat_types)
            and routes_readback_verified == len(stat_types)
        ),
        "balanced": balanced,
        "can_execute": False,
    }


def _nba_daily_canonical_readback(
    db: Any,
    receipts: list[dict[str, Any]],
    stat_types: tuple[str, ...],
) -> tuple[dict[str, Any], dict[str, dict[str, int]], str | None]:
    """Read back this pass's written receipt IDs in bounded chunks."""
    expected_route_by_id: dict[str, str] = {}
    persisted_receipt_count = 0
    for receipt in receipts:
        if not isinstance(receipt, dict) or receipt.get("sport") != "NBA":
            continue
        if receipt.get("write_status") != "SNAPSHOT_WRITE_SUCCEEDED":
            continue
        stat_type = str(receipt.get("stat_type") or "").strip()
        if stat_type not in stat_types:
            continue
        snapshot_id = str(receipt.get("source_snapshot_id") or "").strip()
        if not snapshot_id:
            continue
        persisted_receipt_count += 1
        expected_route_by_id.setdefault(snapshot_id, stat_type)
    expected_ids = sorted(expected_route_by_id)
    duplicate_receipt_count = max(persisted_receipt_count - len(expected_ids), 0)
    if not expected_ids:
        route_counts = _nba_daily_route_counts(receipts, stat_types)
        return (
            _nba_daily_readback_summary(
                stat_types=stat_types,
                route_counts=route_counts,
                status="NO_PERSISTED_ROWS",
                expected_ids=[],
                verified_ids=set(),
            ),
            route_counts,
            None,
        )
    verified_ids_by_route: dict[str, set[str]] = {}
    try:
        for offset in range(0, len(expected_ids), NBA_DAILY_CANONICAL_READBACK_CHUNK_SIZE):
            chunk = expected_ids[offset:offset + NBA_DAILY_CANONICAL_READBACK_CHUNK_SIZE]
            rows = (
                db.table("wow_prop_evidence_snapshots")
                .select("source_snapshot_id,sport,stat_type")
                .in_("source_snapshot_id", chunk)
                .execute()
                .data
                or []
            )
            for row in rows:
                if not isinstance(row, dict):
                    continue
                snapshot_id = str(row.get("source_snapshot_id") or "").strip()
                expected_route = expected_route_by_id.get(snapshot_id)
                if expected_route is None:
                    continue
                if str(row.get("sport") or "").strip().upper() != "NBA":
                    continue
                canonical_route = str(row.get("stat_type") or "").strip()
                if canonical_route != expected_route:
                    continue
                verified_ids_by_route.setdefault(canonical_route, set()).add(snapshot_id)
    except Exception as exc:
        route_counts = _nba_daily_route_counts(receipts, stat_types)
        return (
            _nba_daily_readback_summary(
                stat_types=stat_types,
                route_counts=route_counts,
                status="READBACK_FAILED",
                expected_ids=expected_ids,
                verified_ids=set(),
                duplicate_receipt_count=duplicate_receipt_count,
            ),
            route_counts,
            f"NBA_DAILY_CANONICAL_READBACK_FAILED:{type(exc).__name__}",
        )
    verified_ids = {
        snapshot_id
        for snapshot_ids in verified_ids_by_route.values()
        for snapshot_id in snapshot_ids
    }
    route_counts = _nba_daily_route_counts(
        receipts, stat_types, verified_ids_by_route=verified_ids_by_route
    )
    missing = set(expected_ids) - verified_ids
    unbalanced = bool(missing) or duplicate_receipt_count > 0
    return (
        _nba_daily_readback_summary(
            stat_types=stat_types,
            route_counts=route_counts,
            status="MISMATCH" if unbalanced else "PASS",
            expected_ids=expected_ids,
            verified_ids=verified_ids,
            duplicate_receipt_count=duplicate_receipt_count,
        ),
        route_counts,
        "NBA_DAILY_CANONICAL_READBACK_MISMATCH" if unbalanced else None,
    )


def _nba_slate_counts(
    receipts: list[dict[str, Any]],
    requested_dates: list[str],
    zone: Any,
    missing_snapshot_ids: set[str],
) -> dict[str, dict[str, int]]:
    """Derive per-slate attempted/persisted/readback counts from receipts."""
    slate_counts: dict[str, dict[str, int]] = {
        slate_date: {"attempted": 0, "persisted": 0, "readback_verified": 0}
        for slate_date in requested_dates
    }
    for receipt in receipts:
        if not isinstance(receipt, dict) or receipt.get("sport") != "NBA":
            continue
        event_start = _aware(receipt.get("event_start_time"))
        if event_start is None:
            continue
        slate_date = event_start.astimezone(zone).date().isoformat()
        counts = slate_counts.get(slate_date)
        if counts is None:
            continue
        counts["attempted"] += 1
        snapshot_id = str(receipt.get("source_snapshot_id") or "").strip()
        if receipt.get("write_status") == "SNAPSHOT_WRITE_SUCCEEDED" and snapshot_id:
            counts["persisted"] += 1
            if snapshot_id not in missing_snapshot_ids:
                counts["readback_verified"] += 1
    return slate_counts


def _acquire_nba_daily_prop_snapshots(
    *,
    db: Any,
    requested_date: str,
    requested_timezone: str,
    max_candidates: int,
    now: datetime | None = None,
    http_get: Any = httpx.get,
    should_stop: Callable[[], bool] | None = None,
    secondary_requested_date: str | None = None,
) -> dict[str, Any]:
    """Persist bounded official NBA pregame snapshots for the 7 fitted routes.

    An optional secondary local date (the next slate) shares the same candidate
    budget, deadline callback, schedule fetch and canonical readback proof.
    """
    from v17.nba_prop_auto_hydration import (
        CDN_HEADERS,
        FEATURE_SCHEMA_VERSION,
        INACTIVE_STATUSES,
        NBA_BOXSCORE_URL_TEMPLATE,
        NBA_OFFICIAL_SOURCE_RIGHTS_MISSING,
        NBA_SCHEDULE_URL,
        NBAPropHydrationError,
        NBAPregameSourceTrace,
        PREGAME_BOXSCORE,
        PREGAME_SCHEDULE,
        PROVIDER_ID as NBA_PLATFORM,
        SUPPORTED_STATS as NBA_SUPPORTED_STATS,
        _request_json,
        _require_pregame_boxscore_game,
        _team_full_name,
        require_nba_pregame_snapshot_rights,
        nba_prop_pregame_sources_ready,
    )

    nba_stat_types = NBA_DAILY_STAT_TYPES
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    requested_dates = [requested_date]
    if secondary_requested_date and secondary_requested_date not in requested_dates:
        requested_dates.append(secondary_requested_date)
    result: dict[str, Any] = {
        "status": "COMPLETED",
        "attempted": 0,
        "hydrated": 0,
        "persisted": 0,
        "held": 0,
        "snapshot_write_succeeded": 0,
        "snapshot_write_failed": 0,
        "explicit_prewrite_exclusions": 0,
        "receipts": [],
        "blockers": [],
        "candidate_source": "NBA_OFFICIAL_CDN_PREGAME_BOXSCORE",
        "line_source": "PRIOR10_MEDIAN_HALF_POINT_DISCOVERY_ONLY",
        "stat_types": list(nba_stat_types),
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "slate_dates": list(requested_dates),
        "slate_counts": {
            slate_date: {
                "attempted": 0,
                "persisted": 0,
                "readback_verified": 0,
            }
            for slate_date in requested_dates
        },
        "can_execute": False,
    }
    result["route_counts"] = _nba_daily_route_counts([], nba_stat_types)
    result["canonical_readback"] = _nba_daily_readback_summary(
        stat_types=nba_stat_types,
        route_counts=result["route_counts"],
        status="NO_PERSISTED_ROWS",
        expected_ids=[],
        verified_ids=set(),
    )
    if not nba_prop_pregame_sources_ready():
        result["status"] = "DATA_UNOBTAINABLE"
        result["blockers"] = [NBA_OFFICIAL_SOURCE_RIGHTS_MISSING]
        return result
    if max_candidates <= 0:
        return result
    try:
        zone = ZoneInfo(requested_timezone)
        for slate_date in requested_dates:
            date.fromisoformat(slate_date)
    except Exception:
        return result

    # One bounded pass reuses schedule, boxscore and player game-log responses
    # across the seven routes so a slow source does not multiply the work.
    raw_http_get = http_get
    response_cache: dict[tuple[Any, ...], Any] = {}

    def cached_http_get(url: str, **kwargs: Any) -> Any:
        params = kwargs.get("params")
        headers = kwargs.get("headers")
        key = (
            str(url),
            tuple(sorted((params or {}).items())) if isinstance(params, dict) else (),
            tuple(sorted((headers or {}).items())) if isinstance(headers, dict) else (),
        )
        if key not in response_cache:
            response_cache[key] = raw_http_get(url, **kwargs)
        return response_cache[key]

    try:
        schedule_payload = _request_json(
            NBA_SCHEDULE_URL, purpose=PREGAME_SCHEDULE, http_get=cached_http_get,
            headers=CDN_HEADERS, error_code="NBA_SCHEDULE_UNAVAILABLE",
        )
    except NBAPropHydrationError as exc:
        result["status"] = "DATA_UNOBTAINABLE"
        result["blockers"] = [
            exc.code if exc.code == NBA_OFFICIAL_SOURCE_RIGHTS_MISSING
            else f"NBA_PROP_SCHEDULE_ACQUISITION_FAILED:{exc.detail.get('error_type', 'RuntimeError')}"
        ]
        return result

    def deadline_stop() -> bool:
        if should_stop is None or not should_stop():
            return False
        result["stopped_early"] = True
        result["stop_reason"] = "NBA_DAILY_ACQUISITION_DEADLINE"
        result["blockers"].append("NBA_DAILY_ACQUISITION_DEADLINE")
        return True

    league = schedule_payload.get("leagueSchedule")
    game_dates = league.get("gameDates") if isinstance(league, dict) else []
    requested_date_set = set(requested_dates)
    candidates_by_date: dict[str, list[dict[str, Any]]] = {
        slate_date: [] for slate_date in requested_dates
    }
    discovery_stopped = False
    for block in game_dates or []:
        if not isinstance(block, dict):
            continue
        for game in block.get("games") or []:
            if not isinstance(game, dict):
                continue
            if deadline_stop():
                discovery_stopped = True
                break
            if int(game.get("gameStatus") or 0) != 1:
                continue
            event_start = _aware(game.get("gameDateTimeUTC") or game.get("gameDateUTC"))
            if event_start is None or event_start <= now:
                continue
            local_date = event_start.astimezone(zone).date().isoformat()
            if local_date not in requested_date_set:
                continue
            game_id = game.get("gameId")
            if type(game_id) is not str or not re.fullmatch(r"[0-9]{10}", game_id):
                continue
            try:
                box_payload = _request_json(
                    NBA_BOXSCORE_URL_TEMPLATE.format(game_id=game_id), purpose=PREGAME_BOXSCORE,
                    http_get=cached_http_get, headers=CDN_HEADERS, error_code="NBA_BOXSCORE_UNAVAILABLE",
                )
                box_game = _require_pregame_boxscore_game(box_payload, game_id)
            except NBAPropHydrationError as exc:
                if exc.code == NBA_OFFICIAL_SOURCE_RIGHTS_MISSING:
                    result["status"] = "DATA_UNOBTAINABLE"
                    result["blockers"] = [exc.code]
                    return result
                if exc.code in ("PROP_EVENT_IDENTITY_CONFLICT", "NBA_BOXSCORE_PREGAME_STATUS_UNVERIFIED"):
                    result["blockers"].append(f"{game_id}:{exc.code}")
                continue
            for side in ("home", "away"):
                other = "away" if side == "home" else "home"
                team = box_game.get(f"{side}Team")
                opp = box_game.get(f"{other}Team")
                if not isinstance(team, dict) or not isinstance(opp, dict):
                    continue
                opponent = str(opp.get("teamTricode") or _team_full_name(opp) or "").strip() or None
                for person in team.get("players") or []:
                    if not isinstance(person, dict):
                        continue
                    status = str(person.get("status") or "").strip().upper()
                    if status != "ACTIVE" or status in INACTIVE_STATUSES:
                        continue
                    if str(person.get("notPlayingReason") or "").strip() or str(person.get("notPlayingDescription") or "").strip():
                        continue
                    player = " ".join(
                        str(
                            person.get("name")
                            or f"{person.get('firstName') or ''} {person.get('familyName') or ''}"
                        ).split()
                    )
                    if not player:
                        continue
                    candidates_by_date[local_date].append(
                        {
                            "event_id": f"NBA:{game_id}",
                            "event_start_time": event_start.isoformat(),
                            "player": player,
                            "opponent": opponent,
                        }
                    )
        if discovery_stopped:
            break

    hour_index = int(now.timestamp() // 3600)
    route_rotation = hour_index % len(nba_stat_types)
    rotated_stat_types = nba_stat_types[route_rotation:] + nba_stat_types[:route_rotation]

    def _route_pairs(slate_date: str) -> list[tuple[dict[str, Any], str]]:
        return [
            (candidate, stat_type)
            for candidate in candidates_by_date.get(slate_date, [])
            for stat_type in rotated_stat_types
            if stat_type in NBA_SUPPORTED_STATS
        ]

    def _rotated_pairs(
        pairs: list[tuple[dict[str, Any], str]], limit: int
    ) -> tuple[int, list[tuple[dict[str, Any], str]]]:
        # A deterministic hourly offset advances a slate larger than its budget
        # across successive scheduled passes without mutable state, as NFL
        # discovery does.
        offset = 0
        if pairs and len(pairs) > limit:
            offset = (hour_index * limit) % len(pairs)
        return offset, pairs[offset:] + pairs[:offset]

    primary_pairs = _route_pairs(requested_dates[0])
    if len(requested_dates) == 1:
        rotation_offset, rotated = _rotated_pairs(primary_pairs, max_candidates)
        selected_pairs = rotated[:max_candidates]
        result["candidate_rotation_offset"] = rotation_offset
        result["total_candidate_routes"] = len(primary_pairs)
    else:
        # Reserve about half the shared budget for the next local slate so a
        # larger current slate cannot consume every candidate. Unused primary
        # budget flows to the next slate; the total remains max_candidates.
        primary_budget = max(1, max_candidates - max_candidates // 2)
        rotation_offset, rotated_primary = _rotated_pairs(primary_pairs, primary_budget)
        primary_selected = rotated_primary[:primary_budget]
        secondary_pairs = _route_pairs(requested_dates[1])
        secondary_budget = max_candidates - len(primary_selected)
        secondary_offset = 0
        rotated_secondary: list[tuple[dict[str, Any], str]] = []
        if secondary_budget > 0:
            # Rotate by the actual secondary slot count so successive passes
            # advance across every next-slate candidate, not just every other one.
            secondary_offset, rotated_secondary = _rotated_pairs(
                secondary_pairs, secondary_budget
            )
        selected_pairs = (primary_selected + rotated_secondary)[:max_candidates]
        result["candidate_rotation_offset"] = rotation_offset
        result["secondary_candidate_rotation_offset"] = secondary_offset
        result["primary_candidate_budget"] = primary_budget
        result["secondary_candidate_budget"] = secondary_budget
        result["total_candidate_routes"] = len(primary_pairs) + len(secondary_pairs)
    for candidate, stat_type in selected_pairs:
        if deadline_stop():
            break
        result["attempted"] += 1
        receipt = {
            "event_id": candidate.get("event_id"),
            "event_start_time": candidate.get("event_start_time"),
            "sport": "NBA",
            "player": candidate.get("player"),
            "opponent": candidate.get("opponent"),
            "stat_type": stat_type,
            "line": None,
            "side": "MORE",
            "source_type": SOURCE_TYPE,
            "platform": NBA_PLATFORM,
            "source_snapshot_id": None,
            "write_status": "PREWRITE_PENDING",
            "terminal_reason": None,
            "can_execute": False,
        }
        result["receipts"].append(receipt)
        try:
            nba_sources: list[NBAPregameSourceTrace] = []
            raw = auto_hydrate_prop_evidence(
                sport="NBA",
                player=candidate["player"],
                stat_type=stat_type,
                event_start_time=candidate["event_start_time"],
                http_get=cached_http_get,
                now=now,
                source_capture_timestamp=now.isoformat(),
                source_label="V17_DAILY_AUTONOMOUS_DISCOVERY",
                opponent=candidate.get("opponent"),
                canonical_event_id=candidate["event_id"],
                record_nba_pregame_sources=nba_sources.append,
            )
            evidence = RawPropEvidence.model_validate(raw)
            evidence.source_timestamps = {
                **evidence.source_timestamps,
                "WOW_AUTONOMOUS_DISCOVERY_LINE": now.isoformat(),
            }
            line = _candidate_line(evidence.game_log)
            row = PickRequestRow(
                row_key=f"daily:{candidate['event_id']}:{candidate['player']}:{stat_type}:{line}",
                event_id=candidate["event_id"],
                event_start_time=candidate["event_start_time"],
                sport="NBA",
                player=candidate["player"],
                stat_type=stat_type,
                line=line,
                direction="MORE",
                evidence=evidence,
                source_type=SOURCE_TYPE,
                platform=NBA_PLATFORM,
                opponent=candidate.get("opponent"),
                source_capture_timestamp=now.isoformat(),
            )
            normalized = _validate_evidence(row, stat_type)
            snapshot_id, _fingerprint, snapshot = _snapshot_payload(row, normalized)
            snapshot["source_snapshot_id"] = snapshot_id
            result["hydrated"] += 1
            receipt.update(
                {
                    "line": line,
                    "source_snapshot_id": snapshot_id,
                    "write_status": "SNAPSHOT_WRITE_PENDING",
                }
            )
            try:
                require_nba_pregame_snapshot_rights(nba_sources)
            except NBAPropHydrationError as exc:
                # Treat lost source scope as an explicit prewrite exclusion,
                # never a database failure or a persisted receipt.
                receipt["source_snapshot_id"] = None
                raise PropAutoHydrationError(exc.code, str(exc), detail=exc.detail) from exc
            try:
                db.table("wow_prop_evidence_snapshots").upsert(
                    snapshot, on_conflict="source_snapshot_id"
                ).execute()
            except Exception as exc:
                result["snapshot_write_failed"] += 1
                result["held"] += 1
                receipt["write_status"] = "SNAPSHOT_WRITE_FAILED"
                receipt["terminal_reason"] = f"PROP_SNAPSHOT_WRITE_FAILED:{type(exc).__name__}"
                result["blockers"].append(
                    f"{candidate['player']}:{stat_type}:{receipt['terminal_reason']}"
                )
                continue
            result["snapshot_write_succeeded"] += 1
            result["persisted"] += 1
            receipt["write_status"] = "SNAPSHOT_WRITE_SUCCEEDED"
            receipt["terminal_reason"] = "PERSISTED_AWAITING_CANONICAL_READBACK"
        except PropAutoHydrationError as exc:
            result["explicit_prewrite_exclusions"] += 1
            result["held"] += 1
            receipt["write_status"] = "PREWRITE_EXCLUDED"
            receipt["terminal_reason"] = exc.code
            result["blockers"].append(f"{candidate['player']}:{stat_type}:{exc.code}")
        except Exception as exc:
            result["explicit_prewrite_exclusions"] += 1
            result["held"] += 1
            receipt["write_status"] = "PREWRITE_EXCLUDED"
            receipt["terminal_reason"] = f"PROP_DAILY_ACQUISITION_ERROR:{type(exc).__name__}"
            result["blockers"].append(
                f"{candidate['player']}:{stat_type}:{receipt['terminal_reason']}"
            )

    readback, route_counts, readback_blocker = _nba_daily_canonical_readback(
        db, result["receipts"], nba_stat_types
    )
    result["canonical_readback"] = readback
    result["route_counts"] = route_counts
    missing_snapshot_ids = set(readback.get("missing_snapshot_ids") or [])
    # zone is guaranteed non-None here: an invalid timezone returned early.
    assert zone is not None
    result["slate_counts"] = _nba_slate_counts(
        result["receipts"], requested_dates, zone, missing_snapshot_ids
    )
    if readback_blocker:
        result["blockers"].append(readback_blocker)
    result["blockers"] = list(dict.fromkeys(result["blockers"]))
    if result["snapshot_write_failed"] > 0 and result["snapshot_write_succeeded"] == 0:
        result["status"] = "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"
    elif result["persisted"] == 0 and result["attempted"] > 0:
        result["status"] = "COMPLETED_WITH_ROW_BLOCKERS"
    elif result["held"] > 0:
        result["status"] = "COMPLETED_WITH_ROW_BLOCKERS"
    elif result["blockers"]:
        result["status"] = "COMPLETED_WITH_SOURCE_BLOCKERS" if result["attempted"] else "DATA_UNOBTAINABLE"
    return result


def acquire_daily_prop_snapshots(
    *,
    db: Any,
    requested_date: str,
    requested_timezone: str,
    max_candidates: int,
    now: datetime | None = None,
    http_get: Any = httpx.get,
    include_nfl: bool = False,
    include_nba: bool = False,
    include_mlb: bool = True,
    refresh_targets: list[dict[str, Any]] | None = None,
    nfl_rotation: int | None = None,
    nba_should_stop: Callable[[], bool] | None = None,
    nba_next_slate_date: str | None = None,
) -> dict[str, Any]:
    """Acquire official future NFL, NBA, and MLB evidence with one bounded candidate budget.

    Legacy direct callers retain MLB-only behavior unless `include_nfl` or
    `include_nba` is explicit. Daily and its autonomous scheduler opt in.
    Callers may set `include_mlb=False` for a bounded NBA- or NFL-only pass.
    Discovery-only half-point lines are *not* sportsbook offers.
    """
    if (not include_nfl and not include_nba) or max_candidates <= 0:
        if include_mlb:
            return _acquire_mlb_daily_prop_snapshots(
                db=db, requested_date=requested_date,
                requested_timezone=requested_timezone,
                max_candidates=max_candidates, now=now, http_get=http_get,
            )
        return {
            "status": "COMPLETED",
            "attempted": 0, "hydrated": 0, "persisted": 0, "held": 0,
            "snapshot_write_succeeded": 0, "snapshot_write_failed": 0,
            "explicit_prewrite_exclusions": 0,
            "candidate_source": "NO_PROP_DISCOVERY_SELECTED",
            "line_source": "PRIOR10_MEDIAN_HALF_POINT_DISCOVERY_ONLY",
            "stat_types": [], "source_results": {},
            "receipts": [], "blockers": [], "can_execute": False,
        }

    from v17.nba_prop_auto_hydration import nba_prop_pregame_sources_ready

    nba_budget_eligible = include_nba and nba_prop_pregame_sources_ready()
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    budget = max(1, int(max_candidates))
    nfl_pages: list[dict[str, Any]] = []
    nfl_attempted = 0
    nba_result: dict[str, Any] | None = None
    nba_attempted = 0

    if include_nfl:
        from v17.nfl_prop_evidence_control_plane import (
            NFLForwardEvidenceRequest, acquire_nfl_forward_evidence_batch,
        )

        # Only stale, canonical, pregame identities from the server-owned manifest
        # can influence the order. They never invent a player, event, stat or line.
        priority_targets = tuple(dict.fromkeys(
            (
                str(row.get("event_id") or ""),
                str(row.get("player") or ""),
                str(row.get("stat_type") or ""),
            )
            for row in (refresh_targets or [])
            if str(row.get("sport") or "").upper() == "NFL"
            and row.get("event_id") and row.get("player") and row.get("stat_type")
        ))
        discovery_cache: dict[str, Any] = {}
        # A deterministic one-hour index advances background/empty-manifest
        # discovery over successive invocations without mutable global state,
        # a database cursor, or dependence on successful hydration. Exact selected
        # stale identities always take precedence over rotation.
        if nfl_rotation is not None and (type(nfl_rotation) is not int or nfl_rotation < 0):
            raise ValueError("NFL_PROP_ROTATION_INVALID")
        rotation = None if priority_targets else (
            nfl_rotation if nfl_rotation is not None else int(now.timestamp() // 3600)
        )

        def nfl_page(offset: int, limit: int, *, first_page: bool = False) -> dict[str, Any]:
            return acquire_nfl_forward_evidence_batch(
                NFLForwardEvidenceRequest(
                    requested_date=requested_date, candidate_offset=offset,
                    max_candidates=max(1, min(limit, 64)),
                    candidate_rotation=rotation if first_page else None,
                ),
                db=db, now=now, http_get=http_get,
                priority_targets=priority_targets, _discovery_cache=discovery_cache,
            )

        nfl_initial_budget = min(budget, max(1, (budget + 1) // (3 if nba_budget_eligible else 2)))
        first = nfl_page(0, nfl_initial_budget, first_page=True)
        nfl_pages.append(first)
        nfl_attempted = int(first.get("attempted") or 0)

    if include_nba:
        nba_budget = max(0, budget - nfl_attempted) if nba_budget_eligible else 0
        if include_nfl:
            nba_budget = min(nba_budget, max(1, (budget + 1) // 2))
        nba_result = _acquire_nba_daily_prop_snapshots(
            db=db,
            requested_date=requested_date,
            requested_timezone=requested_timezone,
            max_candidates=nba_budget,
            now=now,
            http_get=http_get,
            should_stop=nba_should_stop,
            secondary_requested_date=nba_next_slate_date,
        )
        nba_attempted = int(nba_result.get("attempted") or 0)

    mlb: dict[str, Any] = {}
    if include_mlb:
        mlb = _acquire_mlb_daily_prop_snapshots(
            db=db, requested_date=requested_date,
            requested_timezone=requested_timezone,
            max_candidates=max(0, budget - nfl_attempted - nba_attempted),
            now=now, http_get=http_get,
        )
    if include_nfl:
        remaining = max(0, budget - nfl_attempted - nba_attempted - int(mlb.get("attempted") or 0))
        next_offset = first.get("next_offset")
        while remaining and next_offset is not None and first.get("status") != "DATA_UNOBTAINABLE":
            page = nfl_page(int(next_offset), remaining)
            nfl_pages.append(page)
            attempted = int(page.get("attempted") or 0)
            remaining -= attempted
            if not attempted or page.get("status") == "DATA_UNOBTAINABLE":
                break
            new_offset = page.get("next_offset")
            if new_offset is not None and int(new_offset) <= int(next_offset):
                break
            next_offset = new_offset

    sources: list[dict[str, Any]] = [*nfl_pages]
    if nba_result is not None:
        sources.append(nba_result)
    if include_mlb:
        sources.append(mlb)
    fields = (
        "attempted", "hydrated", "persisted", "held",
        "snapshot_write_succeeded", "snapshot_write_failed",
        "explicit_prewrite_exclusions",
    )
    combined: dict[str, Any] = {
        key: sum(int(source.get(key) or 0) for source in sources)
        for key in fields
    }
    stat_types = set(STAT_TYPES) if include_mlb else set()
    if include_nfl:
        stat_types |= {"PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "ANYTIME_TD"}
    if include_nba:
        stat_types |= {
            "POINTS", "REBOUNDS", "ASSISTS", "PRA",
            "POINTS_REBOUNDS", "POINTS_ASSISTS", "REBOUNDS_ASSISTS",
        }
    source_results: dict[str, Any] = {}
    if include_nfl:
        source_results["NFL"] = [{
            "status": page.get("status"), "candidate_offset": page.get("candidate_offset"),
            "candidate_rotation": page.get("candidate_rotation"),
            "total_candidates": page.get("total_candidates"),
            "attempted": page.get("attempted"), "persisted": page.get("persisted"),
            "held": page.get("held"),
        } for page in nfl_pages]
    if nba_result is not None:
        source_results["NBA"] = [{
            "status": nba_result.get("status"), "attempted": nba_result.get("attempted"),
            "persisted": nba_result.get("persisted"), "held": nba_result.get("held"),
        }]
    if include_mlb:
        source_results["MLB"] = [{
            "status": mlb.get("status"), "attempted": mlb.get("attempted"),
            "persisted": mlb.get("persisted"), "held": mlb.get("held"),
        }]
    if include_mlb:
        candidate_source = (
            "OFFICIAL_NFL_NBA_AND_MLB_DISCOVERY" if include_nfl and include_nba
            else ("OFFICIAL_NBA_AND_MLB_DISCOVERY" if include_nba else "OFFICIAL_NFL_AND_MLB_DISCOVERY")
        )
    else:
        candidate_source = (
            "OFFICIAL_NFL_AND_NBA_DISCOVERY" if include_nfl and include_nba
            else ("OFFICIAL_NBA_DISCOVERY" if include_nba else "OFFICIAL_NFL_DISCOVERY")
        )
    combined.update({
        "status": "COMPLETED",
        "candidate_source": candidate_source,
        "line_source": "PRIOR10_MEDIAN_HALF_POINT_DISCOVERY_ONLY",
        "stat_types": sorted(stat_types),
        "source_results": source_results,
        "receipts": [
            receipt for source in sources for receipt in (source.get("receipts") or [])
        ],
        "blockers": list(dict.fromkeys(
            blocker for source in sources for blocker in (source.get("blockers") or [])
        )),
        "can_execute": False,
    })
    if nba_result is not None:
        combined["route_counts"] = nba_result.get("route_counts")
        combined["canonical_readback"] = nba_result.get("canonical_readback")
        combined["slate_dates"] = nba_result.get("slate_dates")
        combined["slate_counts"] = nba_result.get("slate_counts")
    stopped_sources = [source for source in sources if source.get("stopped_early")]
    if stopped_sources:
        combined["stopped_early"] = True
        stop_reason = stopped_sources[0].get("stop_reason")
        if stop_reason:
            combined["stop_reason"] = stop_reason
    statuses = {str(source.get("status") or "") for source in sources}
    if combined["snapshot_write_failed"] and not combined["persisted"]:
        combined["status"] = "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"
    elif "DATA_UNOBTAINABLE" in statuses and not combined["attempted"]:
        combined["status"] = "DATA_UNOBTAINABLE"
    elif (
        combined["held"]
        or "DATA_UNOBTAINABLE" in statuses
        or "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE" in statuses
        or "COMPLETED_WITH_SOURCE_BLOCKERS" in statuses
    ):
        combined["status"] = "COMPLETED_WITH_SOURCE_BLOCKERS"
    # No receipt can certify a market, model, calibration, or publication.
    return combined
