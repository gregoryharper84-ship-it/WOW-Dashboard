"""Governed learning decision pipeline (WOW-V17-ARCH-001-J chunk 3).

Extends ``si_learning_levels`` (L0-L4 vocabulary, duplicate observation keys)
with an evidence-gated advancement function. A hypothesis only moves up when
measurable evidence supports it; the ceiling is L4 = eligible for independent
review. This module never promotes, never touches a probability and never
applies a manual penalty. can_execute is always false.

L0 preserve, L1 log, L2 watch, L3 patch hypothesis, L4 eligible for review.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .si_learning_levels import LEVEL_MEANINGS, classify_learning

GOVERNANCE_VERSION = "V17_LEARNING_GOVERNANCE_V1"
LEVELS = ("L0", "L1", "L2", "L3", "L4")
MIN_INDEPENDENT_OBSERVATIONS_L2 = 3
MIN_INDEPENDENT_OBSERVATIONS_L3 = 10
_INERT = {"can_execute": False, "automatic_promotion": False, "probability_overwritten": False}


def independent_observations(observations: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Repeated slip/archive copies of one observation count once."""
    seen: set[str] = set()
    unique = []
    for obs in observations:
        key = str(obs.get("observation_key") or "").strip()
        if not key:
            continue
        if classify_learning(level="L1", observation_key=key, seen_observation_keys=seen).duplicate_of:
            continue
        seen.add(key)
        unique.append(obs)
    return unique


def decide_level(hypothesis: Mapping[str, Any]) -> dict[str, Any]:
    """Return the highest level the supplied evidence supports, with blocking reasons.

    hypothesis keys: observations[], challenger_evidence{verdict, metrics{brier_diff_ci_high,
    log_loss_diff_ci_high, accuracy_improved}, incumbent_regression}, source_verified,
    proposes_manual_probability_penalty.
    """
    blockers: list[str] = []
    obs = independent_observations(hypothesis.get("observations") or [])
    n = len(obs)
    level = "L1" if n else "L0"

    if hypothesis.get("proposes_manual_probability_penalty"):
        blockers.append("MANUAL_PROBABILITY_PENALTY_FORBIDDEN")
    # Unverified source evidence may be logged but never fitted/advanced.
    unverified = [o for o in obs if not o.get("source_verified")]
    if unverified:
        blockers.append("UNVERIFIED_SOURCE_EVIDENCE_EXCLUDED_FROM_FITTING")
    verified = [o for o in obs if o.get("source_verified")]
    nv = len(verified)

    if nv >= MIN_INDEPENDENT_OBSERVATIONS_L2 and len({o.get("event_id") for o in verified}) >= MIN_INDEPENDENT_OBSERVATIONS_L2:
        level = "L2"
    elif n and nv < MIN_INDEPENDENT_OBSERVATIONS_L2:
        blockers.append(f"INSUFFICIENT_INDEPENDENT_VERIFIED_OBSERVATIONS:{nv}<{MIN_INDEPENDENT_OBSERVATIONS_L2}")
    if level == "L2" and nv >= MIN_INDEPENDENT_OBSERVATIONS_L3 and hypothesis.get("patch_hypothesis"):
        level = "L3"
    elif level == "L2" and hypothesis.get("patch_hypothesis"):
        blockers.append(f"INSUFFICIENT_INDEPENDENT_VERIFIED_OBSERVATIONS_FOR_L3:{nv}<{MIN_INDEPENDENT_OBSERVATIONS_L3}")

    if level == "L3":
        ev = hypothesis.get("challenger_evidence") or {}
        m = ev.get("metrics") or {}
        if ev.get("verdict") != "ELIGIBLE_FOR_INDEPENDENT_REVIEW":
            blockers.append("CHALLENGER_VALIDATION_NOT_PASSED")
        if ev.get("incumbent_regression"):
            blockers.append("REGRESSION_AGAINST_INCUMBENT")
        if not (m.get("brier_diff_ci_high", 1) < 0 and m.get("log_loss_diff_ci_high", 1) < 0):
            # Winner accuracy alone is never enough.
            blockers.append("PROPER_SCORING_IMPROVEMENT_NOT_ESTABLISHED")
        if not blockers or all(b.startswith("UNVERIFIED") for b in blockers):
            if ev.get("verdict") == "ELIGIBLE_FOR_INDEPENDENT_REVIEW":
                level = "L4"

    # Any hard blocker caps at L3 (L4 requires none); unverified exclusion alone is non-fatal.
    hard = [b for b in blockers if not b.startswith("UNVERIFIED") and not b.startswith("INSUFFICIENT")]
    if hard and level == "L4":
        level = "L3"
    return {
        "governance_version": GOVERNANCE_VERSION,
        "level": level,
        "meaning": LEVEL_MEANINGS[level],
        "independent_observations": n,
        "verified_independent_observations": nv,
        "blockers": sorted(set(blockers)),
        "eligible_for_independent_review": level == "L4",
        **_INERT,
    }


def request_promotion(hypothesis: Mapping[str, Any], *, authorization: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Promotion is never performed here; the call is always refused and recorded."""
    reasons = ["PROMOTION_NOT_PERFORMED_BY_ENGINEERING_TOOLING"]
    if not authorization or not authorization.get("independent_review_receipt"):
        reasons.append("INDEPENDENT_REVIEW_RECEIPT_MISSING")
    decision = decide_level(hypothesis)
    if decision["level"] != "L4":
        reasons.append(f"LEVEL_{decision['level']}_NOT_ELIGIBLE")
    return {"promoted": False, "refused": True, "reasons": sorted(set(reasons)), "decision": decision, **_INERT}
