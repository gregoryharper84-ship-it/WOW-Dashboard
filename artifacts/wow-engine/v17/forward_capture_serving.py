"""Serve the frozen candidate's own pregame forecast as a held research row.

Incidents #1644 (NCAAB) and #1951 (NCAAF). ``v17.forward_evidence`` already
scores every upcoming D1 game with the registered frozen candidate and stores
the probability plus its frozen selected-side lower bound immutably. The
team-event bridges never read those rows, so a game whose forecast already
existed still ended as ``MODEL_INPUTS_INSUFFICIENT`` / ``MODEL_UNAVAILABLE``.

This module only reads. It computes no probability, fits nothing and changes no
threshold. An NCAAB row carries the interval of ``v17.ncaab_served_interval``; an
NCAAF row carries its stored lower bound. It returns the stored forecast when event, ordered teams, start time,
artifact, chronology, history freshness and lower bound all check out, and a
typed ``ForwardCaptureUnavailable`` otherwise. ``probability_publishable``,
``rank_eligible`` and ``can_execute`` stay false on every returned row, including
an NCAAB row whose certificate ``v17.ncaab_certificate_reader`` has verified.
"""
from __future__ import annotations

import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from v17.forward_evidence import (
    BOUND_CALIBRATOR_TABLE,  # noqa: F401 - the table resolve_bound_calibrator reads
    CAPTURE_TABLE,
    REGISTRATION_TABLE,
    ForwardEvidenceBlocked,
    bound_lower_bound,
    resolve_bound_calibrator,
    validate_probabilities,
)
from v17.forward_evidence_adapters import NCAABResultFormAdapter, NCAAFResultFormAdapter
from v17.ncaab_served_interval import INTERVAL_RULE_ID, served_interval

CAN_EXECUTE = False
HOLD_CODE = "MODEL_RESEARCH_ONLY_HOLD"
OUTCOME_SPACE = "BINARY_HOME_AWAY"
MARKET_FAMILY = "OUTRIGHT_WINNER"
START_TOLERANCE = timedelta(minutes=30)
_BOUND_TOLERANCE = 1e-9
_CACHE_TTL_SECONDS = 300.0
_ADAPTERS = {"NCAAB": NCAABResultFormAdapter, "NCAAF": NCAAFResultFormAdapter}
_MODEL_FAMILIES = {"NCAAB": "NCAAB_RESULT_FORM_LOGIT_V1", "NCAAF": "NCAAF_RESULT_FORM_LOGIT_V1"}
_SPECIALISTS = {
    "NCAAB": "NCAAB_GAME_WIN_PROBABILITY_EXPERT_V1",
    "NCAAF": "NCAAF_GAME_WIN_PROBABILITY_EXPERT_V1",
}
_CAPTURE_COLUMNS = (
    "capture_id,registration_id,created_at,sport,league,official_event_id,event_start_time_utc,"
    "home_participant,away_participant,identity_provider,model_artifact_version,artifact_checksum,"
    "probabilities,feature_payload_sha256,source_history_digest,probability_publishable,"
    "rank_eligible,can_execute,bound_calibrator_id,selected_outcome,calibrated_lower_bound"
)
_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, Mapping[str, Any], Sequence[Mapping[str, Any]]]] = {}


class ForwardCaptureUnavailable(RuntimeError):
    """A typed reason the stored forecast may not be shown. Safe to log."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def reset_cache() -> None:
    from v17 import ncaab_certificate_reader

    with _LOCK:
        _CACHE.clear()
    ncaab_certificate_reader.reset_cache()


def _aware(value: Any) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(
        str(value or "").replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("naive timestamp")
    return parsed.astimezone(timezone.utc)


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in text if ch.isalnum() and not unicodedata.combining(ch))


def _rows(query: Any) -> list[Mapping[str, Any]]:
    """Execute one read. Any transport or shape fault is one typed stop."""
    try:
        data = query().execute().data
    except Exception as exc:  # noqa: BLE001 - never surface driver text
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_STORE_UNAVAILABLE") from exc
    if not isinstance(data, list) or not all(isinstance(row, Mapping) for row in data):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_STORE_UNAVAILABLE")
    return data


def _frozen_identity(db: Any, sport: str) -> tuple[Mapping[str, Any], Sequence[Mapping[str, Any]]]:
    """The one frozen registration and its reviewed bound bins (both immutable)."""
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(sport)
    if cached is not None and now - cached[0] <= _CACHE_TTL_SECONDS:
        return cached[1], cached[2]
    rows = _rows(lambda: db.table(REGISTRATION_TABLE).select("*")
                 .eq("sport", sport).eq("league", sport)
                 .eq("market_family", MARKET_FAMILY).eq("cohort_role", "EVALUATION").limit(2))
    if (len(rows) != 1 or rows[0].get("model_family") != _MODEL_FAMILIES[sport]
            or rows[0].get("outcome_space") != OUTCOME_SPACE):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_REGISTRATION_UNAVAILABLE")
    bound = resolve_bound_calibrator(db, _ADAPTERS[sport], rows[0])
    if bound.get("status") != "ACTIVE":
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_BOUND_UNAVAILABLE")
    with _LOCK:
        _CACHE[sport] = (now, rows[0], bound["_bins"])
    return rows[0], bound["_bins"]


def _ncaab_schedule(start: datetime) -> Sequence[Mapping[str, Any]]:
    """The cached schedule the captures and Daily's canonical ids both come from."""
    from v17 import ncaab_event_identity as ident

    return ident._schedule_rows(ident.schedule_season_year(start))


def _ncaab_tip(row: Mapping[str, Any]) -> datetime | None:
    from v17 import ncaab_event_identity as ident

    return ident._scheduled_tip_utc(row)


def _verify_ncaab(req: Any, capture: Mapping[str, Any], captured_at: datetime, start: datetime) -> None:
    """Prove the caller's ordered team names against the captured ESPN team ids.

    Captures hold ids, requests hold names. The schedule row of the same event
    links them; a mascot alone never counts as an identity.
    """
    try:
        rows = _ncaab_schedule(start)
    except Exception as exc:  # noqa: BLE001
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_IDENTITY_SOURCE_UNAVAILABLE") from exc
    home, away = str(capture.get("home_participant") or ""), str(capture.get("away_participant") or "")
    event_id = str(capture.get("official_event_id") or "")
    matches = [row for row in rows if str(row.get("game_id") or "").strip() == event_id]
    if len(matches) != 1:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH")
    row = matches[0]
    for side, team_id, requested in (("home", home, req.home_team), ("away", away, req.away_team)):
        names = {_norm(row.get(f"{side}_{field}")) for field in ("display_name", "short_display_name", "location")}
        names.discard("")
        if not team_id or str(row.get(f"{side}_id") or "").strip() != team_id or _norm(requested) not in names:
            raise ForwardCaptureUnavailable("FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH")
    tip = _ncaab_tip(row)
    if tip is None or abs(tip - start) > START_TOLERANCE:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_START_MISMATCH")
    teams = {home, away}
    for other in rows:
        if (str(other.get("status_type_completed") or "").strip().lower() != "true"
                or not teams & {str(other.get("home_id") or "").strip(), str(other.get("away_id") or "").strip()}):
            continue
        played = _ncaab_tip(other)
        if played is not None and played > captured_at:
            raise ForwardCaptureUnavailable("FORWARD_CAPTURE_HISTORY_STALE")


def _verify_ncaaf(db: Any, req: Any, capture: Mapping[str, Any], captured_at: datetime, start: datetime) -> None:
    """Captures hold CFBD school names; reuse the governed CFBD name matcher."""
    from v17.ncaaf_event_identity import _name_match

    home, away = capture.get("home_participant"), capture.get("away_participant")
    if not _name_match(req.home_team, home) or not _name_match(req.away_team, away):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH")
    table = NCAAFResultFormAdapter.history_table
    for side in ("home_team", "away_team"):
        if _rows(lambda: db.table(table).select("official_event_id,event_start_time,home_team,away_team")
                 .in_(side, [home, away]).gt("event_start_time", captured_at.isoformat())
                 .lt("event_start_time", start.isoformat()).limit(1)):
            raise ForwardCaptureUnavailable("FORWARD_CAPTURE_HISTORY_STALE")


def load_frozen_forecast(req: Any, *, sport: str, event_api: Any, now: datetime | None = None) -> dict[str, Any]:
    """Return the stored forecast for this exact game as a held research row.

    Caller evidence is never consulted: only ids, names and start time are read
    from ``req``, and only to select and cross-check the stored row.
    """
    now = now or datetime.now(timezone.utc)
    try:
        start = _aware(getattr(req, "event_start_time_utc", None))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_EVENT_TIME_INVALID") from exc
    if start <= now:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_EVENT_NOT_PREGAME")
    get_client = getattr(event_api, "get_client", None)
    if not callable(get_client):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_STORE_UNAVAILABLE")
    try:
        db = get_client()
    except Exception as exc:  # noqa: BLE001
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_STORE_UNAVAILABLE") from exc
    event_id = str(getattr(req, "official_event_id", "") or "").strip().removeprefix("espn-")
    if not event_id.isdecimal():
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_NOT_FOUND")

    registration, bins = _frozen_identity(db, sport)
    rows = _rows(lambda: db.table(CAPTURE_TABLE).select(_CAPTURE_COLUMNS)
                 .eq("registration_id", registration["registration_id"])
                 .eq("official_event_id", event_id).order("created_at", desc=True).limit(1))
    if not rows:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_NOT_FOUND")
    capture = rows[0]
    if (capture.get("sport") != sport
            or capture.get("artifact_checksum") != registration.get("artifact_checksum")
            or capture.get("model_artifact_version") != registration.get("model_artifact_version")):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_ARTIFACT_MISMATCH")
    if any(capture.get(flag) is not False for flag in ("probability_publishable", "rank_eligible", "can_execute")):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_AUTHORITY_INVALID")
    try:
        captured_at, captured_start = _aware(capture.get("created_at")), _aware(capture.get("event_start_time_utc"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_CHRONOLOGY_INVALID") from exc
    if abs(captured_start - start) > START_TOLERANCE:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_START_MISMATCH")
    if captured_at > now or captured_at >= min(start, captured_start):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_CHRONOLOGY_INVALID")
    try:
        probabilities = validate_probabilities(OUTCOME_SPACE, capture.get("probabilities"))
    except Exception as exc:  # noqa: BLE001
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_PROBABILITIES_INVALID") from exc
    lower = capture.get("calibrated_lower_bound")
    if (capture.get("bound_calibrator_id") != _ADAPTERS[sport].bound_calibrator_id
            or type(lower) not in (int, float)):
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_BOUND_UNAVAILABLE")
    side, expected_lower = bound_lower_bound(probabilities, bins)
    if capture.get("selected_outcome") != side or abs(float(lower) - expected_lower) > _BOUND_TOLERANCE:
        raise ForwardCaptureUnavailable("FORWARD_CAPTURE_BOUND_MISMATCH")

    if sport == "NCAAB":
        _verify_ncaab(req, capture, captured_at, start)
    else:
        _verify_ncaaf(db, req, capture, captured_at, start)

    blockers = [f"{sport}_MODEL_CANDIDATE_UNCERTIFIED", "OFFICIAL_PUBLICATION_NOT_CERTIFIED"]
    # A frozen bin pools many probabilities, so its Wilson lower can exceed the
    # probability of a forecast near the bin's low end. NCAAB has a reviewed rule
    # for that. Any other sport withholds the bound: never cap or recompute it here.
    if sport == "NCAAB":
        try:
            _, served_lower, _ = served_interval(probabilities, bins)
        except ForwardEvidenceBlocked as exc:
            raise ForwardCaptureUnavailable("FORWARD_CAPTURE_BOUND_UNAVAILABLE") from exc
        bound = {
            "selected_calibrated_lower_bound": served_lower,
            f"calibrated_{side.lower()}_lower_bound": served_lower,
            "lower_bound_status": "FROZEN_BIN_ENVELOPE",
            "interval_rule": INTERVAL_RULE_ID,
            "frozen_bin_wilson_lower": float(lower),
        }
    elif float(lower) <= probabilities[side]:
        # The frozen calibrator bounds the selected side only.
        bound = {
            "selected_calibrated_lower_bound": float(lower),
            f"calibrated_{side.lower()}_lower_bound": float(lower),
            "lower_bound_status": "FROZEN_SELECTED_SIDE",
        }
    else:
        bound = {"lower_bound_status": "WITHHELD_EXCEEDS_PROBABILITY"}
        blockers.append("FORWARD_CAPTURE_BOUND_EXCEEDS_PROBABILITY")

    official_event_id = str(getattr(req, "official_event_id", "") or "")
    event_key = str(getattr(req, "event_key", "") or official_event_id)
    forecast = {
        "candidate_id": event_key,
        "sport": sport,
        "league": getattr(req, "league", sport),
        "official_event_id": official_event_id,
        "event_key": event_key,
        "event_start_time_utc": str(getattr(req, "event_start_time_utc", "")),
        "home_team": str(req.home_team),
        "away_team": str(req.away_team),
        "controlling_specialist": _SPECIALISTS[sport],
        "model_family": registration["model_family"],
        "model_version": registration["model_artifact_version"],
        "artifact_checksum": registration["artifact_checksum"],
        # The fitted artifact ran at capture time; nothing is rescored here.
        "model_invoked": True,
        "forecast_source": "IMMUTABLE_FORWARD_CAPTURE",
        "model_timestamp": str(capture["created_at"]),
        "immutable_model_timestamp": str(capture["created_at"]),
        "source_snapshot_id": f"forward-capture:{capture['capture_id']}",
        "calibrated_home_probability": probabilities["HOME"],
        "calibrated_away_probability": probabilities["AWAY"],
        "selected_outcome": side,
        "selected_team": str(req.home_team if side == "HOME" else req.away_team),
        "selected_calibrated_probability": probabilities[side],
        **bound,
        "bound_calibrator_id": capture["bound_calibrator_id"],
        "sporting_probability_completed": True,
        "sporting_probability_status": "COMPLETED_HELD_UNCERTIFIED",
        "probability_fields_withheld": False,
        "code": HOLD_CODE,
        "model_status": HOLD_CODE,
        "terminal_label": HOLD_CODE,
        "blockers": blockers,
        "global_terminal_authority": "V17_TERMINAL_REDUCER",
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    if sport != "NCAAB":  # NCAAF certificates live in their own registry
        return forecast
    from v17.ncaab_certificate_reader import apply_ncaab_certificate

    return apply_ncaab_certificate(
        db, forecast, registration=registration, bins=bins, now=now,
        latest_material_update=getattr(req, "latest_material_update_timestamp", None))


__all__ = ["CAN_EXECUTE", "ForwardCaptureUnavailable", "load_frozen_forecast", "reset_cache"]
