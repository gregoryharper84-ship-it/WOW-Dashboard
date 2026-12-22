"""Fail-closed PropsMadness candidate admission guards.

This is an evidence/identity gate only. It does not infer probabilities, rank picks,
alter fitted features, certify routes, or authorize execution. Missing evidence
returns typed HOLD blockers. V17 remains the only source of governed probabilities.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any, Mapping

CAN_EXECUTE = False
SCHEMA = "WOW_PROPSMADNESS_CANDIDATE_ADMISSION_V1"
DIRECTIONS = {"MORE", "LESS"}
FANTASY_STATS = {"FANTASY_SCORE", "FANTASY_POINTS"}
OPPORTUNITY_FIELDS = {
    "PASSING_YARDS": ("dropbacks", "attempts"),
    "RUSHING_YARDS": ("carries", "rushing_opportunities"),
    "RECEIVING_YARDS": ("routes_run", "targets"),
    "RECEPTIONS": ("routes_run", "targets"),
    "FANTASY_SCORE": ("routes_run", "targets", "carries"),
    "FANTASY_POINTS": ("routes_run", "targets", "carries"),
}


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(float(value)) and value >= 0


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def evaluate_candidate_admission(
    candidate: Mapping[str, Any], *, now_utc: str, max_quote_age_seconds: int = 120
) -> dict[str, Any]:
    """Validate exact offer, role/opportunity, and scoring identity.

    An admitted result means only that the candidate is eligible for a later
    authenticated fitted-model request. It is never a prediction or pick approval.
    """
    blockers: list[str] = []
    if not isinstance(candidate, Mapping):
        candidate = {}
        blockers.append("CANDIDATE_SCHEMA_INVALID")

    event = candidate.get("event") if isinstance(candidate.get("event"), Mapping) else {}
    offer = candidate.get("offer") if isinstance(candidate.get("offer"), Mapping) else {}
    role = candidate.get("role_evidence") if isinstance(candidate.get("role_evidence"), Mapping) else {}
    market = candidate.get("market") if isinstance(candidate.get("market"), Mapping) else {}

    for key in ("sport", "canonical_event_id", "canonical_player_id", "player_name"):
        if not _has_text(event.get(key)):
            blockers.append(f"EVENT_IDENTITY_{key.upper()}_MISSING")
    start = _aware(event.get("event_start_utc"))
    now = _aware(now_utc)
    if start is None or now is None:
        blockers.append("EVENT_CLOCK_INVALID")
    elif start <= now:
        blockers.append("EVENT_ALREADY_STARTED")

    for key in ("platform", "offer_id", "source_url", "captured_at_utc", "settlement_rule"):
        if not _has_text(offer.get(key)):
            blockers.append(f"EXACT_OFFER_{key.upper()}_MISSING")
    quote_time = _aware(offer.get("captured_at_utc"))
    if quote_time is None or now is None:
        blockers.append("EXACT_OFFER_TIMESTAMP_INVALID")
    else:
        age = (now - quote_time).total_seconds()
        if age < 0:
            blockers.append("EXACT_OFFER_CAPTURE_IN_FUTURE")
        elif age > max_quote_age_seconds:
            blockers.append("EXACT_OFFER_STALE")
    if offer.get("available") is not True:
        blockers.append("EXACT_OFFER_NOT_CONFIRMED_AVAILABLE")
    if not _finite_number(offer.get("line")):
        blockers.append("EXACT_OFFER_LINE_INVALID")

    stat = market.get("stat_type")
    direction = market.get("direction")
    if not _has_text(stat) or not _has_text(market.get("period")):
        blockers.append("MARKET_IDENTITY_INCOMPLETE")
    if direction not in DIRECTIONS:
        blockers.append("MARKET_DIRECTION_INVALID")
    if not _has_text(market.get("settlement_rule")):
        blockers.append("MARKET_SETTLEMENT_RULE_MISSING")
    if _has_text(offer.get("settlement_rule")) and _has_text(market.get("settlement_rule")):
        if offer["settlement_rule"] != market["settlement_rule"]:
            blockers.append("OFFER_MARKET_SETTLEMENT_MISMATCH")

    role_status = role.get("status")
    if role_status != "STABLE":
        blockers.append("ROLE_NOT_VERIFIED_STABLE")
    if not _has_text(role.get("window")) or not isinstance(role.get("games"), list) or len(role["games"]) < 3:
        blockers.append("ROLE_STABILITY_SAMPLE_INSUFFICIENT")
    required = OPPORTUNITY_FIELDS.get(str(stat).upper(), ())
    if not required:
        blockers.append("STAT_ROUTE_UNSUPPORTED_BY_ADMISSION_GUARD")
    for field in required:
        if not _finite_number(role.get(field)):
            blockers.append(f"OPPORTUNITY_{field.upper()}_MISSING")

    scoring = candidate.get("scoring") if isinstance(candidate.get("scoring"), Mapping) else {}
    if str(stat).upper() in FANTASY_STATS:
        for key in ("format", "rules_version", "rules_sha256"):
            if not _has_text(scoring.get(key)):
                blockers.append(f"FANTASY_SCORING_{key.upper()}_MISSING")
        if _has_text(scoring.get("rules_sha256")) and not (
            len(scoring["rules_sha256"]) == 64
            and all(c in "0123456789abcdef" for c in scoring["rules_sha256"].lower())
        ):
            blockers.append("FANTASY_SCORING_RULES_HASH_INVALID")
        components = scoring.get("components")
        if not isinstance(components, list) or not components:
            blockers.append("FANTASY_SCORING_COMPONENTS_MISSING")

    blockers = sorted(set(blockers))
    identity = {
        "sport": event.get("sport"),
        "event_id": event.get("canonical_event_id"),
        "player_id": event.get("canonical_player_id"),
        "platform": offer.get("platform"),
        "offer_id": offer.get("offer_id"),
        "stat_type": stat,
        "period": market.get("period"),
        "line": offer.get("line"),
        "direction": direction,
        "settlement_rule": market.get("settlement_rule"),
    }
    fingerprint = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    admitted = not blockers
    return {
        "schema": SCHEMA,
        "status": "ELIGIBLE_FOR_FITTED_SCORING_REQUEST" if admitted else "HELD",
        "blockers": blockers,
        "candidate_identity_sha256": fingerprint,
        "research_evidence_only": True,
        "prediction_authority": False,
        "probability_publishable": False,
        "can_execute": CAN_EXECUTE,
    }


def evaluate_pick_request_admission(row: Any, normalized: Mapping[str, Any], *, now_utc: str) -> dict[str, Any]:
    """Bind PropsMadness intake to the exact canonical scoring request row.

    Role/opportunity values are taken from the request's validated pregame
    evidence object. This gate checks schema and freshness, not provider
    authenticity; the result remains research-only and non-authoritative.
    """
    if str(getattr(row, "source_type", "") or "").strip().upper() != "PROPSMADNESS":
        return {"schema": SCHEMA, "status": "NOT_APPLICABLE",
                "prediction_authority": False, "probability_publishable": False,
                "can_execute": False}
    envelope = getattr(row, "candidate_admission", None)
    if not isinstance(envelope, Mapping):
        raise ValueError("PROPSMADNESS_ADMISSION_REQUIRED")
    evidence = getattr(row, "evidence", None)
    if evidence is None:
        raise ValueError("PROPSMADNESS_PREGAME_EVIDENCE_REQUIRED")
    role = getattr(evidence, "role_status", None)
    opportunity = getattr(evidence, "opportunity_ledger", None)
    games = getattr(evidence, "box_score_log", None)
    if not isinstance(role, Mapping) or not isinstance(opportunity, Mapping) or not isinstance(games, list):
        raise ValueError("PROPSMADNESS_ROLE_EVIDENCE_INVALID")
    event_id = str(normalized.get("event_id") or getattr(row, "event_id", "") or "")
    sport = str(getattr(row, "sport", "") or "").strip().upper()
    stat = str(normalized.get("stat_type") or getattr(row, "stat_type", "") or "").strip().upper()
    player = str(getattr(row, "player", "") or "").strip()
    line = getattr(row, "line", None)
    direction = str(getattr(row, "direction", "") or "").strip().upper()
    platform = str(getattr(row, "platform", "") or "").strip().upper()
    offer = envelope.get("offer") if isinstance(envelope.get("offer"), Mapping) else {}
    market = envelope.get("market") if isinstance(envelope.get("market"), Mapping) else {}
    if offer.get("line") != line:
        raise ValueError("PROPSMADNESS_REQUEST_OFFER_LINE_MISMATCH")
    if str(offer.get("platform") or "").strip().upper() != platform or not platform:
        raise ValueError("PROPSMADNESS_REQUEST_OFFER_PLATFORM_MISMATCH")
    if str(market.get("stat_type") or "").strip().upper() != stat:
        raise ValueError("PROPSMADNESS_REQUEST_MARKET_STAT_MISMATCH")
    if str(market.get("direction") or "").strip().upper() != direction:
        raise ValueError("PROPSMADNESS_REQUEST_MARKET_DIRECTION_MISMATCH")
    if offer.get("captured_at_utc") != getattr(row, "source_capture_timestamp", None):
        raise ValueError("PROPSMADNESS_REQUEST_CAPTURE_TIMESTAMP_MISMATCH")
    role_evidence = dict(role)
    role_evidence.update(dict(opportunity))
    role_evidence["window"] = str(getattr(evidence, "evidence_version", ""))
    role_evidence["games"] = games
    candidate = {
        "event": {
            "sport": sport, "canonical_event_id": event_id,
            "canonical_player_id": role.get("canonical_player_id"),
            "player_name": player,
            "event_start_utc": str(getattr(row, "event_start_time", "") or ""),
        },
        "offer": dict(offer),
        "market": {**dict(market), "stat_type": stat, "direction": direction},
        "role_evidence": role_evidence,
        "scoring": dict(envelope.get("scoring") or {}),
    }
    result = evaluate_candidate_admission(candidate, now_utc=now_utc)
    if result.get("status") != "ELIGIBLE_FOR_FITTED_SCORING_REQUEST":
        raise ValueError("PROPSMADNESS_CANDIDATE_HELD:" + ",".join(result.get("blockers") or []))
    result["source_authentication_independently_attested"] = False
    result["provider_line_verification"] = "CALLER_SUPPLIED_REQUIRES_SOURCE_ATTESTATION"
    result["prediction_authority"] = False
    result["probability_publishable"] = False
    result["can_execute"] = False
    return result
