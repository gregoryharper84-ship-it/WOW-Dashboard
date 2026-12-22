"""Fail-closed Full Model card promotion gate for Daily NFL rows.

The existing official publication guard decides whether a scored team-event
package is officially publishable. This gate adds only the NFL-specific checks
needed before a Daily row may appear on the Full Model card:

- the NFL specialist's game-specific scoring receipt identity;
- a fresh, complete feature-consumption receipt bound to that prediction;
- a fresh exact-line no-vig market comparison with a positive edge at the
  calibrated lower bound.

Independent model and market values are never read as substitutes for the
specialist's calibrated fields. This module never scores or executes anything.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from v17.team_event_official_publication_guard import (
    evaluate_team_event_official_publication,
)

SCHEMA_VERSION = "wow.full-model-card-promotion.v1"
PROMOTED_STATUS = "FULL_MODEL_CARD_PROMOTED"
HELD_STATUS = "FULL_MODEL_CARD_HOLD"
V17_TERMINAL_REDUCER = "V17_TERMINAL_REDUCER"
CAN_EXECUTE = False
NFL_PROVIDER_IDENTITY = "WOW_NFL_EVENT_FITTED_MODEL_V1"
NFL_CONTROLLING_SPECIALIST = "wow.nfl-game-win-probability-expert"
CERTIFIED_SPORTS = frozenset({"NFL"})
MODEL_EVIDENCE_MAX_AGE = timedelta(hours=24)
MARKET_EVIDENCE_MAX_AGE = timedelta(hours=6)
_ID = re.compile(r"^[A-Za-z0-9_.:@-]{1,256}$")
_INDEPENDENT_FIELDS = (
    "independent_home_probability",
    "independent_away_probability",
    "independent_probability",
    "independent_model_probability",
)


def _probability(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed <= 0.0 or parsed >= 1.0:
        return None
    return parsed


def _parse_instant(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _text_id(value: Any) -> str:
    text = str(value or "").strip()
    return text if _ID.match(text) else ""


def _blockers(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def evaluate_full_model_card_promotion(
    *,
    row: Mapping[str, Any] | None = None,
    result: Mapping[str, Any] | None = None,
    sport: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return the deterministic Full Model card promotion decision for one row."""
    row_map = row if isinstance(row, Mapping) else {}
    row_result = row_map.get("result")
    if isinstance(result, Mapping):
        result_map: dict[str, Any] = dict(result)
    elif isinstance(row_result, Mapping):
        result_map = dict(row_result)
    else:
        result_map = {}
    identity = row_map.get("identity") if isinstance(row_map.get("identity"), Mapping) else {}
    sport_value = str(
        sport or identity.get("sport") or result_map.get("sport") or ""
    ).strip().upper()
    now_dt = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    model_blockers: list[str] = []
    market_blockers: list[str] = []

    # Reuse the official publication guard for all publication/calibration checks.
    try:
        guard = evaluate_team_event_official_publication(result_map)
    except Exception as exc:  # noqa: BLE001 - the gate must hold, not crash Daily
        guard = {
            "official_publication_allowed": False,
            "blockers": [f"OFFICIAL_PUBLICATION_GUARD_FAILED:{type(exc).__name__}"],
        }
    if guard.get("official_publication_allowed") is not True:
        guard_blockers = [
            str(value) for value in (guard.get("blockers") or []) if value
        ]
        model_blockers.extend(guard_blockers or ["OFFICIAL_PUBLICATION_NOT_ALLOWED"])

    provider = str(
        result_map.get("model_provider_identity")
        or result_map.get("model_label")
        or ""
    ).strip()
    model_version = str(
        result_map.get("model_version")
        or result_map.get("model_artifact_version")
        or ""
    ).strip()
    calibration_version = str(result_map.get("calibration_version") or "").strip()
    event_prediction_id = str(
        result_map.get("event_prediction_id") or result_map.get("prediction_id") or ""
    ).strip()
    score_snapshot_id = str(
        result_map.get("score_snapshot_id")
        or result_map.get("base_score_snapshot_id")
        or ""
    ).strip()

    if sport_value not in CERTIFIED_SPORTS:
        model_blockers.append("FULL_MODEL_CARD_NFL_ONLY")
    if sport_value == "NFL" and provider != NFL_PROVIDER_IDENTITY:
        model_blockers.append("NFL_SPECIALIST_SCORING_RECEIPT_UNPROVEN")
    if not model_version:
        model_blockers.append("MODEL_VERSION_MISSING")
    if not _text_id(event_prediction_id):
        model_blockers.append("GAME_SPECIFIC_SCORING_RECEIPT_MISSING")
    if not _text_id(score_snapshot_id):
        model_blockers.append("SCORE_SNAPSHOT_ID_MISSING")

    identity_event_id = str(
        identity.get("official_event_id") or identity.get("event_id") or ""
    ).strip()
    result_event_id = str(
        result_map.get("official_event_id")
        or result_map.get("canonical_event_id")
        or result_map.get("canonical_game_id")
        or ""
    ).strip()
    event_id = result_event_id or identity_event_id
    if not event_id or not identity_event_id:
        model_blockers.append("EVENT_IDENTITY_MISSING")
    event_start = _parse_instant(
        identity.get("commence_time_utc")
        or identity.get("event_start_time")
        or identity.get("event_start_time_utc")
        or result_map.get("event_start_time_utc")
        or result_map.get("event_start_time")
    )
    if event_start is None or event_start <= now_dt:
        model_blockers.append("EVENT_NOT_FRESH_PREGAME")

    home_team = str(
        identity.get("home_team")
        or result_map.get("home_team")
        or result_map.get("canonical_home_team")
        or ""
    ).strip()
    away_team = str(
        identity.get("away_team")
        or result_map.get("away_team")
        or result_map.get("canonical_away_team")
        or ""
    ).strip()
    selected_participant = str(result_map.get("selected_participant") or "").strip()
    selected_side: str | None = None
    if selected_participant and _norm(selected_participant) == _norm(home_team):
        selected_side = "HOME"
    elif selected_participant and _norm(selected_participant) == _norm(away_team):
        selected_side = "AWAY"
    if selected_side is None:
        model_blockers.append("SELECTED_SIDE_UNRESOLVED")

    # Use the guard's already-selected calibrated values. Never use independent
    # percentages as a fallback when the calibrated package is absent.
    calibrated_point = _probability(guard.get("selected_calibrated_probability"))
    calibrated_lower = _probability(guard.get("selected_calibrated_lower_bound"))
    independent_present = any(
        result_map.get(field) is not None for field in _INDEPENDENT_FIELDS
    )
    if independent_present and (calibrated_point is None or calibrated_lower is None):
        model_blockers.append("INDEPENDENT_MODEL_PROBABILITY_FORBIDDEN")

    # Fresh, complete, identity-bound feature-consumption receipt.
    receipt = result_map.get("feature_consumption_receipt")
    receipt_id = str(result_map.get("feature_consumption_receipt_id") or "").strip()
    if not isinstance(receipt, Mapping):
        model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_MISSING")
        receipt_map: Mapping[str, Any] = {}
    else:
        receipt_map = receipt
        if (
            receipt_map.get("receipt_complete") is not True
            or receipt_map.get("consumption_verification_status") != "VERIFIED"
            or receipt_map.get("numerical_consumption_proven") is not True
            or receipt_map.get("can_execute") is not False
        ):
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_INCOMPLETE")
        receipt_timestamp = _parse_instant(receipt_map.get("model_timestamp"))
        if (
            receipt_map.get("features_stale") != 0
            or receipt_map.get("model_context_not_current_feature_ids")
            or receipt_timestamp is None
            or receipt_timestamp > now_dt
            or now_dt - receipt_timestamp > MODEL_EVIDENCE_MAX_AGE
            or (event_start is not None and receipt_timestamp >= event_start)
        ):
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_STALE")
        if str(receipt_map.get("sport") or "").strip().upper() != sport_value:
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_SPORT_MISMATCH")
        if str(receipt_map.get("controlling_specialist") or "").strip() != NFL_CONTROLLING_SPECIALIST:
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_SPECIALIST_MISMATCH")
        embedded_id = str(receipt_map.get("feature_consumption_receipt_id") or "").strip()
        receipt_id = receipt_id or embedded_id
        if not embedded_id or (receipt_id and embedded_id != receipt_id):
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_ID_UNPROVEN")
        receipt_prediction_id = str(receipt_map.get("prediction_id") or "").strip()
        if not receipt_prediction_id or (
            event_prediction_id and receipt_prediction_id != event_prediction_id
        ):
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_PREDICTION_MISMATCH")
        receipt_event_id = str(receipt_map.get("event_id") or "").strip()
        if not receipt_event_id or (event_id and receipt_event_id != event_id):
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_EVENT_MISMATCH")
        receipt_model_version = str(receipt_map.get("model_artifact_version") or "").strip()
        if not receipt_model_version or (model_version and receipt_model_version != model_version):
            model_blockers.append("FEATURE_CONSUMPTION_RECEIPT_MODEL_MISMATCH")

    # Post-score exact-line no-vig market comparison. Market data is evidence
    # only and never substitutes for the calibrated specialist probability.
    evidence = result_map.get("llp_rundown_market_evidence")
    market_home: float | None = None
    market_away: float | None = None
    market_probability: float | None = None
    market_timestamp: datetime | None = None
    market_source: str | None = None
    market_snapshot_id: str | None = None
    market_quality: str | None = None
    if not isinstance(evidence, Mapping):
        market_blockers.append("MARKET_COMPARISON_UNAVAILABLE")
    else:
        market_status = str(evidence.get("status") or "UNKNOWN").strip()
        market_source = str(evidence.get("source") or evidence.get("provider") or "").strip() or None
        market_snapshot_id = str(evidence.get("snapshot_id") or "").strip() or None
        market_quality = str(evidence.get("quality") or "").strip() or None
        if market_status != "EXACT_LINE":
            market_blockers.append("MARKET_COMPARISON_NOT_EXACT_LINE")
        if (
            evidence.get("market_role_evidence_only") is not True
            or evidence.get("prediction_authority") is not False
            or evidence.get("can_execute") is not False
            or evidence.get("probability_mutated_by_bridge") is not False
        ):
            market_blockers.append("MARKET_EVIDENCE_AUTHORITY_NOT_BOUNDED")
        if not _text_id(market_snapshot_id or ""):
            market_blockers.append("MARKET_SNAPSHOT_ID_MISSING")
        market_home = _probability(evidence.get("home_probability"))
        market_away = _probability(evidence.get("away_probability"))
        if (
            market_home is None
            or market_away is None
            or abs(market_home + market_away - 1.0) > 1e-6
        ):
            market_blockers.append("MARKET_NO_VIG_PROBABILITY_INVALID")
        elif selected_side == "HOME":
            market_probability = market_home
        elif selected_side == "AWAY":
            market_probability = market_away
        market_timestamp = _parse_instant(evidence.get("timestamp"))
        if market_timestamp is None or market_timestamp > now_dt:
            market_blockers.append("MARKET_TIMESTAMP_UNPROVEN")
        else:
            if now_dt - market_timestamp > MARKET_EVIDENCE_MAX_AGE:
                market_blockers.append("MARKET_EVIDENCE_STALE")
            if event_start is not None and market_timestamp >= event_start:
                market_blockers.append("MARKET_EVIDENCE_AFTER_EVENT_START")
        if evidence.get("favorite_status_conflict") is True:
            market_blockers.append("MARKET_FAVORITE_STATUS_CONFLICT")
        favorite = str(evidence.get("favorite") or "").strip()
        if (
            favorite
            and market_home is not None
            and market_away is not None
            and market_home != market_away
        ):
            expected_favorite = home_team if market_home > market_away else away_team
            if _norm(favorite) != _norm(expected_favorite):
                market_blockers.append("MARKET_FAVORITE_INCONSISTENT_WITH_NO_VIG")

    calibrated_edge: float | None = None
    calibrated_lower_bound_edge: float | None = None
    if calibrated_point is not None and market_probability is not None:
        calibrated_edge = round(calibrated_point - market_probability, 6)
    if calibrated_lower is not None and market_probability is not None:
        calibrated_lower_bound_edge = round(calibrated_lower - market_probability, 6)
        if calibrated_lower_bound_edge <= 0:
            market_blockers.append("CALIBRATED_LOWER_BOUND_EDGE_NOT_POSITIVE")

    comparison_status = (
        "COMPARED"
        if not market_blockers
        and market_probability is not None
        and calibrated_lower_bound_edge is not None
        else "BLOCKED"
    )
    market_comparison = {
        "status": comparison_status,
        "method": "CALIBRATED_LOWER_BOUND_VS_EXACT_LINE_NO_VIG",
        "selected_side": selected_side,
        "model_calibrated_probability": calibrated_point,
        "model_calibrated_lower_bound": calibrated_lower,
        "market_no_vig_probability": market_probability,
        "market_source": market_source,
        "market_quality": market_quality,
        "market_snapshot_id": market_snapshot_id,
        "market_timestamp": market_timestamp.isoformat() if market_timestamp else None,
        "calibrated_edge": calibrated_edge,
        "calibrated_lower_bound_edge": calibrated_lower_bound_edge,
        "model_preferred_vs_market": bool(
            calibrated_lower_bound_edge is not None and calibrated_lower_bound_edge > 0
        ),
        "market_probability_used_for_model": False,
        "can_execute": False,
    }

    blockers = _blockers([*model_blockers, *market_blockers])
    model_certified = not model_blockers
    promoted = not blockers
    return {
        "schema_version": SCHEMA_VERSION,
        "status": PROMOTED_STATUS if promoted else HELD_STATUS,
        "promoted": promoted,
        "full_model_certified": model_certified,
        "sport": sport_value or None,
        "event_id": event_id or None,
        "identity_event_id": identity_event_id or None,
        "selected_participant": selected_participant or None,
        "selected_side": selected_side,
        "scoring_receipt": {
            "model_provider_identity": provider or None,
            "model_version": model_version or None,
            "calibration_version": calibration_version or None,
            "event_prediction_id": event_prediction_id or None,
            "score_snapshot_id": score_snapshot_id or None,
        },
        "calibrated_probability": calibrated_point,
        "calibrated_lower_bound": calibrated_lower,
        "feature_consumption_receipt_id": receipt_id or None,
        "feature_consumption_verification_status": receipt_map.get("consumption_verification_status"),
        "market_comparison": market_comparison,
        "independent_probability_used": False,
        "blockers": blockers,
        "terminal_authority": V17_TERMINAL_REDUCER,
        "can_execute": False,
    }


def attach_full_model_card_promotion(
    row: dict[str, Any], *, now: datetime | None = None
) -> dict[str, Any]:
    """Attach the non-mutating promotion decision to one Daily terminal row."""
    if not isinstance(row, dict):
        return row
    payload = row.get("result") if isinstance(row.get("result"), dict) else {}
    promotion = evaluate_full_model_card_promotion(row=row, result=payload, now=now)
    row["full_model_card_promotion"] = promotion
    row["market_card_eligible"] = promotion["promoted"] is True
    return row


__all__ = [
    "CAN_EXECUTE",
    "HELD_STATUS",
    "MARKET_EVIDENCE_MAX_AGE",
    "MODEL_EVIDENCE_MAX_AGE",
    "NFL_PROVIDER_IDENTITY",
    "PROMOTED_STATUS",
    "SCHEMA_VERSION",
    "attach_full_model_card_promotion",
    "evaluate_full_model_card_promotion",
]
