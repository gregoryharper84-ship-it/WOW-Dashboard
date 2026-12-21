"""Backend-only WOW model slip proposals from immutable scored candidates.

The builder never scores, calibrates, fabricates joint probabilities, or executes.
It reuses the canonical V17 portfolio optimizer and keeps candidates disjoint
across proposed cards so session-level duplicate controls remain meaningful.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Any, Iterable, Mapping

from .slip_portfolio_optimizer import optimize_portfolio
from .candidate_intelligence_v2 import validate_joint_scenario_receipt

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
MIN_CARD_LEGS = 2
MAX_CARD_LEGS = 6
MAX_CARDS = 3


def _valid_probability(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < float(value) < 1


def _stable_id(prefix: str, run_id: str, candidate_ids: list[str]) -> str:
    payload = json.dumps([run_id, candidate_ids], separators=(",", ":"), ensure_ascii=True)
    return prefix + "-" + sha256(payload.encode()).hexdigest()[:20]


def _candidate_leg(row: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    reasons: list[str] = []
    for field in ("candidate_id", "receipt_id", "event_id", "player", "sport", "market", "direction"):
        if not str(row.get(field) or "").strip():
            reasons.append(f"{field.upper()}_MISSING")
    if not isinstance(row.get("line"), (int, float)) or isinstance(row.get("line"), bool):
        reasons.append("EXACT_LINE_INVALID")
    probability = row.get("calibrated_probability", row.get("probability"))
    lower = row.get("calibrated_lower_bound")
    if not _valid_probability(probability):
        reasons.append("CALIBRATED_PROBABILITY_MISSING")
    if not _valid_probability(lower):
        reasons.append("CALIBRATED_LOWER_BOUND_MISSING")
    if _valid_probability(probability) and _valid_probability(lower) and float(lower) > float(probability):
        reasons.append("LOWER_BOUND_EXCEEDS_PROBABILITY")
    if row.get("immutable_pregame_receipt") is not True:
        reasons.append("IMMUTABLE_PREGAME_RECEIPT_UNVERIFIED")
    if row.get("model_certified") is not True:
        reasons.append("MODEL_CERTIFICATION_UNVERIFIED")
    if row.get("model_provider_identity") != "WOW_PROP_FITTED_MODEL_V1":
        reasons.append("MODEL_PROVIDER_IDENTITY_UNVERIFIED")
    for field in ("model_artifact_checksum", "model_bundle_fingerprint", "training_dataset_hash", "feature_snapshot_hash"):
        value = row.get(field)
        if not isinstance(value, str) or len(value) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in value):
            reasons.append(f"{field.upper()}_INVALID")
    code_sha = row.get("training_code_sha")
    if not isinstance(code_sha, str) or len(code_sha) != 40 or any(ch not in "0123456789abcdefABCDEF" for ch in code_sha):
        reasons.append("TRAINING_CODE_SHA_INVALID")
    for field in ("feature_schema_version", "feature_transform_version", "specialist_version", "certification_id", "model_artifact_version"):
        if not str(row.get(field) or "").strip():
            reasons.append(f"{field.upper()}_MISSING")
    if row.get("model_artifact_lifecycle_state") not in {"PROSPECTIVE_CERTIFIED", "CERTIFIED"}:
        reasons.append("MODEL_ARTIFACT_NOT_CERTIFIED")
    event_start = row.get("event_start_time")
    try:
        event_start_at = datetime.fromisoformat(str(event_start).replace("Z", "+00:00"))
        if event_start_at.tzinfo is None or event_start_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            reasons.append("EVENT_NOT_PREGAME")
    except (TypeError, ValueError):
        reasons.append("EVENT_START_TIME_INVALID")
    if row.get("propsmadness_supported") is not True:
        reasons.append("PROPSMADNESS_UNSUPPORTED_SPORT")
    if row.get("rank_eligible") is not True or row.get("display_authorized") is not True:
        reasons.append("MODEL_RANK_OR_DISPLAY_NOT_AUTHORIZED")
    if row.get("can_execute") is not False:
        reasons.append("GOVERNANCE_MISSING")
    if str(row.get("direction") or "").upper() not in {"MORE", "LESS"}:
        reasons.append("DIRECTION_INVALID")
    if reasons:
        return None, reasons
    # Preserve original model fields exactly. The optimizer only reads these.
    leg = {
        "row_id": str(row["candidate_id"]),
        "candidate_id": str(row["candidate_id"]),
        "receipt_id": str(row["receipt_id"]),
        "event_id": str(row["event_id"]),
        "sport": str(row["sport"]).upper(),
        "player": str(row["player"]),
        "prop_type": str(row["market"]).upper(),
        "period": str(row.get("period") or "FULL_GAME").upper(),
        "line": row["line"],
        "direction": str(row["direction"]).upper(),
        "platform": "WOW_MODEL_PROPOSAL",
        "model_probability": row.get("model_probability", probability),
        "calibrated_probability": probability,
        "calibrated_lower_bound": lower,
        "model_timestamp": row.get("model_timestamp"),
        "model_artifact_version": row.get("model_artifact_version"),
        "model_artifact_checksum": row.get("model_artifact_checksum"),
        "model_bundle_fingerprint": row.get("model_bundle_fingerprint"),
        "training_dataset_hash": row.get("training_dataset_hash"),
        "training_code_sha": row.get("training_code_sha"),
        "feature_schema_version": row.get("feature_schema_version"),
        "feature_transform_version": row.get("feature_transform_version"),
        "specialist_version": row.get("specialist_version"),
        "model_provider_identity": row.get("model_provider_identity"),
        "feature_snapshot_hash": row.get("feature_snapshot_hash"),
        "certification_id": row.get("certification_id"),
        "can_execute": False,
    }
    return leg, []


def _validated_joint_receipt_for_legs(
    legs: list[dict[str, Any]],
    receipts: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    candidate_ids = sorted(str(leg.get("candidate_id") or leg.get("row_id") or "") for leg in legs)
    event_ids = sorted({str(leg.get("event_id") or leg.get("event_key") or "") for leg in legs})
    if not all(candidate_ids) or not all(event_ids):
        return None
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            continue
        validated = validate_joint_scenario_receipt(
            candidate_ids=candidate_ids, event_ids=event_ids, receipt=receipt,
        )
        if validated.get("state") == "JOINT_MODEL_PASS":
            return validated
    return None


def _joint_selection_for_remaining(
    remaining: list[dict[str, Any]],
    receipts: Iterable[Mapping[str, Any]],
    *,
    max_legs: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    by_id = {str(leg["candidate_id"]): leg for leg in remaining}
    viable: list[tuple[float, tuple[str, ...], list[dict[str, Any]], dict[str, Any]]] = []
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            continue
        raw_ids = receipt.get("candidate_ids")
        if not isinstance(raw_ids, (list, tuple)):
            continue
        candidate_ids = tuple(sorted(str(value) for value in raw_ids))
        if len(candidate_ids) < MIN_CARD_LEGS or len(candidate_ids) > max_legs or len(set(candidate_ids)) != len(candidate_ids):
            continue
        if any(candidate_id not in by_id for candidate_id in candidate_ids):
            continue
        legs = sorted(
            (by_id[candidate_id] for candidate_id in candidate_ids),
            key=lambda row: (-float(row["calibrated_lower_bound"]), row["candidate_id"]),
        )
        validated = _validated_joint_receipt_for_legs(legs, [receipt])
        if validated is not None:
            quality = sum(float(leg["calibrated_lower_bound"]) for leg in legs)
            viable.append((quality, candidate_ids, legs, validated))
    if not viable:
        return None
    _, _, legs, validated = max(viable, key=lambda item: (item[0], item[1]))
    return legs, validated


def build_model_slip_proposals(
    candidates: Iterable[Mapping[str, Any]],
    *,
    run_id: str,
    max_cards: int = MAX_CARDS,
    max_legs: int = MAX_CARD_LEGS,
    joint_scenario_receipts: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build deterministic, optimizer-qualified, disjoint model card proposals."""
    if not str(run_id or "").strip():
        return {"status": "HELD", "slips": [], "held": [{"reason": "RUN_ID_MISSING"}], "can_execute": False}
    if not 1 <= int(max_cards) <= MAX_CARDS or not MIN_CARD_LEGS <= int(max_legs) <= MAX_CARD_LEGS:
        raise ValueError("SLIP_PROPOSAL_BOUNDS_INVALID")

    held: list[dict[str, Any]] = []
    valid: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for source in candidates:
        if not isinstance(source, Mapping):
            held.append({"candidate_id": None, "reasons": ["CANDIDATE_ROW_INVALID"]})
            continue
        raw_candidate_id = str(source.get("candidate_id") or "").strip()
        if raw_candidate_id and raw_candidate_id in seen_ids:
            held.append({"candidate_id": raw_candidate_id, "reasons": ["DUPLICATE_CANDIDATE_ID"]})
            continue
        if raw_candidate_id:
            # Reserve identity before validating the row so a malformed duplicate
            # cannot evade duplicate suppression by failing another field first.
            seen_ids.add(raw_candidate_id)
        leg, reasons = _candidate_leg(source)
        if leg is None:
            held.append({"candidate_id": raw_candidate_id or source.get("candidate_id"), "reasons": reasons})
            continue
        valid.append(leg)

    # Best governed lower bound first; stable ID tie-break avoids run-to-run drift.
    valid.sort(key=lambda row: (-float(row["calibrated_lower_bound"]), row["candidate_id"]))
    # Allocate candidates once, across disjoint cards. Within a card, at most one
    # leg per event; this avoids silently assuming same-event independence.
    remaining = list(valid)
    joint_receipts = list(joint_scenario_receipts or [])
    proposed: list[dict[str, Any]] = []
    for card_index in range(int(max_cards)):
        joint_selection = _joint_selection_for_remaining(remaining, joint_receipts, max_legs=int(max_legs))
        if joint_selection is not None:
            chosen, joint_receipt = joint_selection
            chosen_ids = {leg["candidate_id"] for leg in chosen}
            remaining = [leg for leg in remaining if leg["candidate_id"] not in chosen_ids]
        else:
            joint_receipt = None
            # Same-event combinations remain blocked unless a certified joint
            # scenario receipt exactly covers the complete proposed card.
            chosen = []
            used_events: set[str] = set()
            next_remaining: list[dict[str, Any]] = []
            for leg in remaining:
                event = leg["event_id"]
                if len(chosen) < int(max_legs) and event not in used_events:
                    chosen.append(deepcopy(leg))
                    used_events.add(event)
                else:
                    next_remaining.append(leg)
            remaining = next_remaining
        if len(chosen) < MIN_CARD_LEGS:
            held.extend({"candidate_id": row["candidate_id"], "reasons": ["INSUFFICIENT_INDEPENDENT_CARD_CANDIDATES"]} for row in chosen)
            break
        ids = [row["candidate_id"] for row in chosen]
        proposed.append({
            "card_id": _stable_id("wow-card", run_id, ids),
            "slip_id": _stable_id("wow-slip", run_id, ids),
            "structure": "FLEX",
            "requested_structure": "FLEX",
            "run_id": run_id,
            "joint_probability_status": "PASS" if joint_receipt is not None else "NOT_COMPUTED",
            "correlation_treatment_status": "PASS" if joint_receipt is not None else "UNRESOLVED",
            "joint_probability": joint_receipt.get("joint_probability") if joint_receipt is not None else None,
            "joint_probability_receipt": joint_receipt if joint_receipt is not None else None,
            "legs": chosen,
            "can_execute": False,
        })
        if not remaining:
            break

    # Anything outside the bounded card budget remains explicitly accounted.
    held.extend({"candidate_id": row["candidate_id"], "reasons": ["NOT_SELECTED_WITHIN_BOUNDED_CARD_BUDGET"]} for row in remaining)

    # Preserve probability values byte-for-byte across optimizer construction.
    before = {
        (card["card_id"], leg["candidate_id"]): (
            leg["model_probability"], leg["calibrated_probability"], leg["calibrated_lower_bound"]
        )
        for card in proposed for leg in card["legs"]
    }
    optimized = optimize_portfolio(proposed, alternatives=[])
    # Optimizers may shrink/replace a card. A joint receipt for the original
    # candidate set cannot be reused for a different final card.
    for card in optimized.cards:
        final_legs = list(card.get("legs") or [])
        validated_joint = _validated_joint_receipt_for_legs(final_legs, joint_receipts)
        governance = card.setdefault("portfolio_governance", {})
        if validated_joint is not None:
            card["joint_probability_status"] = "PASS"
            card["correlation_treatment_status"] = "PASS"
            card["joint_probability"] = validated_joint["joint_probability"]
            card["joint_probability_receipt"] = validated_joint
        else:
            card["joint_probability_status"] = "NOT_COMPUTED"
            card["correlation_treatment_status"] = "UNRESOLVED"
            card["joint_probability"] = None
            card["joint_probability_receipt"] = None
            events = [str(leg.get("event_id") or "") for leg in final_legs]
            if len(events) != len(set(events)):
                blockers = list(governance.get("blockers") or [])
                if "FINAL_CARD_JOINT_RECEIPT_MISSING" not in blockers:
                    blockers.append("FINAL_CARD_JOINT_RECEIPT_MISSING")
                governance.update({
                    "portfolio_qualified": False,
                    "portfolio_status": "HELD",
                    "blockers": blockers,
                    "can_execute": False,
                })
    after = {
        (card["card_id"], leg["candidate_id"]): (
            leg.get("model_probability"), leg.get("calibrated_probability"), leg.get("calibrated_lower_bound")
        )
        for card in optimized.cards for leg in card.get("legs", [])
    }
    # Optimizers may legitimately remove exposure-conflicting legs. Compare every
    # surviving leg against its original tuple; removal is not probability mutation.
    probability_unchanged = (
        optimized.probability_fields_mutated is False
        and set(after).issubset(before)
        and all(before[key] == value for key, value in after.items())
    )

    slips: list[dict[str, Any]] = []
    for card in optimized.cards:
        governance = card.get("portfolio_governance") or {}
        legs = []
        for leg in card.get("legs") or []:
            legs.append({
                "candidate_id": leg["candidate_id"],
                "receipt_id": leg["receipt_id"],
                "sport": leg["sport"],
                "player": leg["player"],
                "event_id": leg["event_id"],
                "market": leg["prop_type"],
                "period": leg["period"],
                "line": leg["line"],
                "direction": leg["direction"],
                "model_probability": leg["model_probability"],
                "calibrated_probability": leg["calibrated_probability"],
                "calibrated_lower_bound": leg["calibrated_lower_bound"],
            })
        blockers = list(governance.get("blockers") or [])
        qualified = governance.get("portfolio_qualified") is True and len(legs) >= MIN_CARD_LEGS and probability_unchanged
        if not probability_unchanged:
            blockers.append("MODEL_PROBABILITY_MUTATION_DETECTED")
        slips.append({
            "slip_id": card["slip_id"],
            "card_id": card["card_id"],
            "rank": len(slips) + 1,
            "candidate_ids": [leg["candidate_id"] for leg in legs],
            "rank_eligible": qualified,
            "display_authorized": qualified,
            "structure": card["structure"],
            "legs": legs,
            "portfolio_qualified": qualified,
            "status": "MODEL_PROPOSED_PM_PENDING" if qualified else "HELD",
            "market_verification_status": "PENDING",
            "publication_status": "HELD_UNTIL_EVERY_LEG_PM_VERIFIED",
            "joint_probability_status": governance.get("joint_probability_status") or card.get("joint_probability_status") or "NOT_COMPUTED",
            "joint_probability": card.get("joint_probability") if card.get("joint_probability_status") == "PASS" else None,
            "correlation_treatment_status": card.get("correlation_treatment_status") or "UNRESOLVED",
            "joint_probability_receipt": card.get("joint_probability_receipt"),
            "optimizer_removals": [item for item in optimized.removals if item.get("card_id") == card["card_id"]],
            "optimizer_replacements": [item for item in optimized.replacements if item.get("card_id") == card["card_id"]],
            "blockers": blockers,
            "probability_fields_unchanged": probability_unchanged,
            "can_execute": False,
        })

    return {
        "status": "COMPLETE" if any(slip["status"] == "MODEL_PROPOSED_PM_PENDING" for slip in slips) and probability_unchanged else "HELD",
        "run_id": run_id,
        "slips": slips,
        "held": held,
        "candidate_count": len(valid),
        "proposed_slip_count": len(slips),
        "qualified_slip_count": sum(1 for slip in slips if slip["status"] == "MODEL_PROPOSED_PM_PENDING"),
        "optimizer_probability_fields_mutated": optimized.probability_fields_mutated,
        "probability_fields_unchanged": probability_unchanged,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
