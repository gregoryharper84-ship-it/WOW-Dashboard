"""Connect universal trainer receipts to #2164 continuous-learning infrastructure.

Wires immutable forecast-grading hooks through:
- ``learning_capture_guard.capture_eligibility`` (pregame timing fail-closed)
- ``postmortem_learning_ledger.build_postmortem_outcome`` (immutable grades)
- ``si_learning_levels.classify_learning`` (L0–L4, no probability overwrite)
- ``continuous_intelligence_cycle`` stage contracts (advisory only)

Never auto-adopts parameters, never mutates fitted artifacts, never sets
can_execute=true. Research/learning receipts ≠ certification eligibility.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Mapping, Sequence

from v17.learning_capture_guard import capture_eligibility
from v17.postmortem_learning_ledger import build_postmortem_outcome
from v17.si_learning_levels import LearningLevel, classify_learning

CAN_EXECUTE = False
BRIDGE_VERSION = "V17_MTCE_CONTINUOUS_LEARNING_BRIDGE_V1"
ISSUE_REF = "#2164"
AUTO_PARAMETER_ADOPTION = False


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def grade_trainer_forecast(
    *,
    prediction: Mapping[str, Any],
    settlement: Mapping[str, Any],
    kind: str = "EVENT",
    learning_level: LearningLevel = "L1",
    seen_observation_keys: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Immutable grade for one trainer forecast. Never adopts parameters."""
    blocker = capture_eligibility(prediction, settlement, kind=kind)
    observation_key = str(
        prediction.get("prediction_id")
        or prediction.get("event_prediction_id")
        or prediction.get("row_id")
        or ""
    ).strip()
    classification = classify_learning(
        level=learning_level,
        observation_key=observation_key or "UNRESOLVED_OBSERVATION",
        seen_observation_keys=seen_observation_keys,
    )

    if blocker is not None:
        return {
            "status": "GRADE_BLOCKED",
            "capture_blocker": blocker,
            "learning": classification.as_dict(),
            "auto_parameter_adoption": False,
            "probability_overwrite_forbidden": True,
            "can_execute": False,
        }

    # Postmortem ledger keys on prediction_id; map event lane identity when needed.
    prediction_for_ledger = dict(prediction)
    if not str(prediction_for_ledger.get("prediction_id") or "").strip():
        alt = str(prediction_for_ledger.get("event_prediction_id") or observation_key or "").strip()
        if alt:
            prediction_for_ledger["prediction_id"] = alt

    try:
        outcome = build_postmortem_outcome(
            prediction_for_ledger,
            official_result=str(settlement.get("official_result") or ""),
            settlement_source=str(settlement.get("settlement_source") or ""),
            settlement_timestamp=str(settlement.get("settlement_timestamp") or ""),
            actual_value=settlement.get("actual_stat") if kind == "PROP" else None,
            close_miss_tolerance=None,
        )
    except ValueError as exc:
        return {
            "status": "GRADE_BLOCKED",
            "capture_blocker": f"POSTMORTEM_LEDGER_{type(exc).__name__}",
            "learning": classification.as_dict(),
            "auto_parameter_adoption": False,
            "probability_overwrite_forbidden": True,
            "can_execute": False,
        }
    return {
        "status": "GRADE_RECORDED",
        "capture_blocker": None,
        "outcome": outcome.as_dict() if hasattr(outcome, "as_dict") else dict(outcome),
        "learning": classification.as_dict(),
        "auto_parameter_adoption": False,
        "probability_overwrite_forbidden": True,
        "can_execute": False,
    }


def connect_universal_trainer_learning(
    *,
    training_receipt: Mapping[str, Any],
    settled_forecasts: Sequence[Mapping[str, Any]] | None = None,
    source_head_sha: str,
) -> dict[str, Any]:
    """Attach continuous-learning hooks to a universal trainer research receipt.

    ``settled_forecasts`` entries are ``{prediction, settlement, kind?, level?}``.
    Empty settled set → wiring receipt only (infrastructure connected, no grades).
    """
    route = training_receipt.get("route") if isinstance(training_receipt.get("route"), Mapping) else {}
    artifact = training_receipt.get("artifact") if isinstance(training_receipt.get("artifact"), Mapping) else {}
    grades: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in settled_forecasts or ():
        if not isinstance(item, Mapping):
            continue
        prediction = dict(item.get("prediction") or {})
        settlement = dict(item.get("settlement") or {})
        kind = str(item.get("kind") or "EVENT").upper()
        level = str(item.get("level") or "L1")
        if level not in {"L0", "L1", "L2", "L3", "L4"}:
            level = "L1"
        grade = grade_trainer_forecast(
            prediction=prediction,
            settlement=settlement,
            kind=kind,
            learning_level=level,  # type: ignore[arg-type]
            seen_observation_keys=seen,
        )
        key = str(grade.get("learning", {}).get("observation_key") or "")
        if key:
            seen.add(key)
        grades.append(grade)

    levels_seen = sorted(
        {
            str(g.get("learning", {}).get("level"))
            for g in grades
            if isinstance(g.get("learning"), Mapping)
        }
    )
    recorded = sum(1 for g in grades if g.get("status") == "GRADE_RECORDED")
    blocked = sum(1 for g in grades if g.get("status") == "GRADE_BLOCKED")

    body = {
        "bridge_version": BRIDGE_VERSION,
        "issue_ref": ISSUE_REF,
        "source_head_sha": source_head_sha,
        "invoked_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "CONTINUOUS_LEARNING_WIRING_RECORDED",
        "trainer_receipt_sha256": training_receipt.get("receipt_sha256"),
        "trainer_status": training_receipt.get("status"),
        "route": dict(route),
        "candidate_model_artifact_version": artifact.get("model_artifact_version"),
        "infrastructure": {
            "learning_capture_guard": "v17.learning_capture_guard.capture_eligibility",
            "postmortem_learning_ledger": "v17.postmortem_learning_ledger.build_postmortem_outcome",
            "si_learning_levels": "v17.si_learning_levels.classify_learning",
            "continuous_intelligence_cycle": "v17.continuous_intelligence_cycle.run_continuous_intelligence_cycle",
            "levels_preserved": ["L0", "L1", "L2", "L3", "L4"],
        },
        "grades": {
            "attempted": len(grades),
            "recorded": recorded,
            "blocked": blocked,
            "levels_observed": levels_seen,
            "samples": grades[:20],
        },
        "auto_parameter_adoption": AUTO_PARAMETER_ADOPTION,
        "parameter_adoption_attempted": False,
        "probability_overwrite_forbidden": True,
        "research_learning_is_not_certification": True,
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
        "note": (
            "Immutable forecast grading hooks connected to #2164 infrastructure; "
            "no automatic parameter adoption; L0–L4 classifications preserved"
        ),
    }
    body["receipt_sha256"] = _sha256(body)
    return body


__all__ = [
    "AUTO_PARAMETER_ADOPTION",
    "BRIDGE_VERSION",
    "CAN_EXECUTE",
    "connect_universal_trainer_learning",
    "grade_trainer_forecast",
]
