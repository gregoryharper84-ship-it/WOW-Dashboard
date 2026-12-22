"""Canonical V17 prop terminal reducer.

MODEL_UNAVAILABLE is reserved for an absent controlling fitted capability/artifact.
Input/evidence deficiencies, scorer failures, and malformed model packages retain
separate typed terminals. This reducer never promotes a research row or mutates
sporting probability.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


# What actually produced the terminal. This is reported separately from the
# blocker list because a row can carry an infrastructure blocker while its
# terminal was decided by the model, and counting that row as
# infrastructure-blocked both inflates infrastructure failures and hides a real
# model rejection.
CAUSE_MODEL_JUDGMENT = "MODEL_JUDGMENT"
CAUSE_INFRASTRUCTURE = "INFRASTRUCTURE"
CAUSE_EVENT = "EVENT"
CAUSE_MODEL_SUPPORTED = "MODEL_SUPPORTED"
CAUSE_UNEVALUATED = "UNEVALUATED"


@dataclass(frozen=True)
class PropTerminalDecision:
    terminal_label: str
    verdict_class: str
    model_evaluated: bool
    pick_rejected: bool
    #: True only when infrastructure *caused* this terminal. A model-decided
    #: terminal that merely coexists with an infrastructure blocker is False,
    #: and that blocker is listed in ``concurrent_infrastructure_blockers``.
    infrastructure_blocked: bool
    blockers: tuple[str, ...]
    terminal_cause: str = CAUSE_UNEVALUATED
    concurrent_infrastructure_blockers: tuple[str, ...] = ()


MODEL_CAPABILITY_BLOCKERS = {
    "MODEL_UNAVAILABLE", "CONTROLLING_SPECIALIST_UNAVAILABLE", "EXACT_CERTIFIED_ROUTE_UNAVAILABLE",
    "MODEL_ARTIFACT_NOT_REGISTERED", "MODEL_ARTIFACT_NOT_PROMOTED", "UNSUPPORTED_COMPOSITE_MODEL",
    "MODEL_CALIBRATION_UNAVAILABLE", "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
    "PROP_MODEL_FAMILY_ADAPTER_UNAVAILABLE", "PROP_CALIBRATOR_ADAPTER_UNAVAILABLE",
}

REGISTRY_INFRA_BLOCKERS = {
    "PROP_MODEL_REGISTRY_UNAVAILABLE", "PROP_MODEL_REGISTRY_INVALID_RESPONSE",
}

INPUT_BLOCKERS = {
    "EVIDENCE_INCOMPLETE", "PROP_EVIDENCE_SNAPSHOT_NOT_FOUND", "ROLE_STATUS_UNAVAILABLE",
    "ROLE_OPPORTUNITY_PACKET_INCOMPLETE", "L10_EVIDENCE_INCOMPLETE", "L10_GAME_LOG_INCOMPLETE",
    "L10_BOX_SCORE_LOG_INCOMPLETE", "FAILURE_PATH_CONTRACT_INCOMPLETE", "HYDRATION_INCOMPLETE",
    "RUN_INVALID_ACQUISITION_INCOMPLETE", "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE",
    "PROP_AUTO_HYDRATION_PROVIDER_UNAVAILABLE", "PROP_AUTO_HYDRATION_INTERNAL_ERROR",
    "PROP_EVIDENCE_PERSISTENCE_UNAVAILABLE", "PROP_PLAYER_IDENTITY_UNRESOLVED", "PROP_IDENTITY_UNRESOLVED",
    "PROP_EVENT_IDENTITY_CONFLICT", "MLB_RECENT_STARTS_INSUFFICIENT", "MLB_PITCH_COMPOSITION_INSUFFICIENT",
    "MLB_STARTER_STATUS_UNRESOLVED", "STALE_EVIDENCE",
}

SCORER_FAILURE_BLOCKERS = {"MODEL_SCORER_FAILED", "ROW_SCORING_FAILED", "ROW_SCORING_UNAVAILABLE", "PROP_SCORER_EXCEPTION"}
OUTPUT_INVALID_BLOCKERS = {"MODEL_OUTPUT_INVALID", "CALIBRATED_PROBABILITY_OR_BOUND_MISSING", "PROBABILITY_INVALID", "REJECTION_WITHOUT_MODEL_EVALUATION"}
WOLFRAM_LEDGER_WRITE_UNPROVEN = "WOLFRAM_LEDGER_WRITE_UNPROVEN"
MARKET_IDENTITY_MISMATCH_BLOCKERS = frozenset({
    "EXACT_MARKET_IDENTITY_UNAVAILABLE",
    "WOW_HOLD_MARKET_IDENTITY_MISMATCH",
    "WOW_HOLD_MARKET_SIDE_INVALID",
    "WOW_HOLD_LINE_MISMATCH",
    "LINE_MISMATCH",
})
MARKET_BLOCKERS = {
    "EXACT_MARKET_IDENTITY_UNAVAILABLE",
    "MARKET_DATA_UNAVAILABLE",
    "PAYOUT_UNRESOLVED",
    "SETTLEMENT_RULE_UNRESOLVED",
    "PRICE_STALE",
    WOLFRAM_LEDGER_WRITE_UNPROVEN,
}
# Official participation evidence outranks probabilistic assessment. A player the
# club has ruled out is not a sporting outcome to be modelled: the row is
# invalidated with its own typed terminal and can never surface as
# NO_LOW_PROBABILITY or any other model-judgment label.
PARTICIPATION_BLOCKERS = {"PLAYER_RULED_OUT", "PLAYER_PARTICIPATION_UNAVAILABLE", "PLAYER_AVAILABILITY_NOT_ELIGIBLE"}
# Unverified availability is not a rule-out: the player may well participate. It
# is a Verified-Pool admission block, so it must outrank a model-supported or
# market-blocked label but never overwrite a genuine model rejection or a typed
# capability/input terminal.
PARTICIPATION_UNVERIFIED_BLOCKERS = {
    "PLAYER_AVAILABILITY_UNVERIFIED",
    # A provisional official basis (probable starter) still needs its final
    # recheck; until then it is a Verified-Pool admission block, not a rule-out.
    "PLAYER_AVAILABILITY_RECHECK_REQUIRED",
}
EVENT_BLOCKERS = {"EVENT_NOT_PREGAME", "EVENT_ALREADY_STARTED", "EVENT_STARTED", "EVENT_FINAL", "EVENT_CANCELLED", "EVENT_POSTPONED"}
TRUE_MODEL_REJECTION_LABELS = {"NO_LOW_PROBABILITY", "REJECT_PROBABILITY", "REJECT_FAILURE_PATH", "REJECT_OOD", "REJECT_CALIBRATED_LOWER_BOUND"}
PREMODEL_MODEL_CONTRACT_REJECTION_BLOCKERS = {"MLB_1IP_LINE_OUTSIDE_CERTIFIED_SUPPORT", "LINE_OUTSIDE_CERTIFIED_SUPPORT"}
PREMODEL_ROW_REJECTION_LABELS = {"SLATE_PURGE", "REJECT_DATA_QUALITY"}


def _normalized(blockers: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(b).strip().upper() for b in blockers if str(b).strip()))


def native_market_blocker(market_lane: dict[str, Any] | None) -> tuple[str, list[str]]:
    """Keep gate-native market failures distinct from missing market data.

    Returns the reducer-recognized blocker and the original stage blockers. An
    exact identity/line mismatch is not missing data, and a failed arithmetic
    ledger write is not missing data. Only a lane that failed without a native
    market failure maps to generic MARKET_DATA_UNAVAILABLE.
    """
    lane = market_lane if isinstance(market_lane, dict) else {}
    native: list[str] = []
    for key in (
        "candidate_audit_blocker",
        "arithmetic_audit_blocker",
        "blocker",
        "settlement_blocker",
    ):
        value = lane.get(key)
        if value is not None and str(value).strip():
            native.append(str(value).strip().upper())
    if not native:
        quality = lane.get("quality")
        if quality is not None and str(quality).strip():
            normalized_quality = str(quality).strip().upper()
            if normalized_quality != "EXACT_TWO_WAY_NO_VIG":
                native.append(normalized_quality)
    if any(
        blocker in MARKET_IDENTITY_MISMATCH_BLOCKERS
        or "MARKET_IDENTITY_MISMATCH" in blocker
        for blocker in native
    ):
        reducer_blocker = "EXACT_MARKET_IDENTITY_UNAVAILABLE"
    elif any(
        blocker == WOLFRAM_LEDGER_WRITE_UNPROVEN
        or blocker.endswith("LEDGER_WRITE_UNPROVEN")
        for blocker in native
    ):
        reducer_blocker = WOLFRAM_LEDGER_WRITE_UNPROVEN
    else:
        reducer_blocker = "MARKET_DATA_UNAVAILABLE"
    stage_blockers = list(dict.fromkeys([*native, reducer_blocker]))
    return reducer_blocker, stage_blockers


def reduce_prop_terminal(*, proposed_label: str, blockers: Iterable[str] = (), model_evaluated: bool) -> PropTerminalDecision:
    bs = _normalized(blockers)
    bset = set(bs)
    label = str(proposed_label or "").strip().upper() or "MODEL_UNAVAILABLE"

    concurrent_market = tuple(b for b in bs if b in MARKET_BLOCKERS)

    if bset & PARTICIPATION_BLOCKERS:
        return PropTerminalDecision("PLAYER_RULED_OUT", "PARTICIPATION_INVALIDATED", model_evaluated, True, False, bs, CAUSE_EVENT, concurrent_market)
    if bset & EVENT_BLOCKERS:
        return PropTerminalDecision("NO_PLAY", "EVENT_INVALIDATED", model_evaluated, False, False, bs, CAUSE_EVENT, concurrent_market)
    # A failed registry lookup proves nothing about fitted-capability absence.
    # Apply before the capability set; an outage must not be mislabeled as
    # MODEL_UNAVAILABLE even when a stale capability blocker is also present.
    if bset & REGISTRY_INFRA_BLOCKERS:
        return PropTerminalDecision("REGISTRY_INFRASTRUCTURE_BLOCKED", "REGISTRY_INFRASTRUCTURE_BLOCKED", False, False, True, bs, CAUSE_INFRASTRUCTURE, concurrent_market)
    if bset & MODEL_CAPABILITY_BLOCKERS:
        return PropTerminalDecision("MODEL_UNAVAILABLE", "CAPABILITY_BLOCKED", False, False, True, bs, CAUSE_INFRASTRUCTURE, concurrent_market)
    if (bset & SCORER_FAILURE_BLOCKERS) or label == "MODEL_SCORER_FAILED":
        return PropTerminalDecision("MODEL_SCORER_FAILED", "SCORER_FAILED", False, False, True, bs, CAUSE_INFRASTRUCTURE, concurrent_market)
    if (bset & OUTPUT_INVALID_BLOCKERS) or label == "MODEL_OUTPUT_INVALID":
        return PropTerminalDecision("MODEL_OUTPUT_INVALID", "MODEL_OUTPUT_INVALID", model_evaluated, False, True, bs, CAUSE_INFRASTRUCTURE, concurrent_market)
    if bset & INPUT_BLOCKERS and not model_evaluated:
        return PropTerminalDecision("MODEL_INPUTS_INSUFFICIENT", "ACQUISITION_BLOCKED", False, False, True, bs, CAUSE_INFRASTRUCTURE, concurrent_market)
    if label in PREMODEL_ROW_REJECTION_LABELS:
        return PropTerminalDecision(label, "ROW_INVALIDATED" if label == "SLATE_PURGE" else "DATA_QUALITY_REJECTED", False, True, False, bs, CAUSE_MODEL_JUDGMENT, concurrent_market)
    if label == "REJECT_OOD" and not model_evaluated and bset & PREMODEL_MODEL_CONTRACT_REJECTION_BLOCKERS:
        return PropTerminalDecision("REJECT_OOD", "MODEL_CONTRACT_REJECTED", False, True, False, bs, CAUSE_MODEL_JUDGMENT, concurrent_market)
    if label in TRUE_MODEL_REJECTION_LABELS:
        if not model_evaluated:
            return PropTerminalDecision("MODEL_OUTPUT_INVALID", "MODEL_OUTPUT_INVALID", False, False, True, bs + ("REJECTION_WITHOUT_MODEL_EVALUATION",), CAUSE_INFRASTRUCTURE, concurrent_market)
        # The model evaluated and rejected. A market blocker present alongside
        # that decision did not cause the terminal, so it is reported as
        # concurrent rather than as the cause.
        return PropTerminalDecision(label, "MODEL_REJECTED", True, True, False, bs, CAUSE_MODEL_JUDGMENT, concurrent_market)
    if bset & PARTICIPATION_UNVERIFIED_BLOCKERS:
        return PropTerminalDecision("PLAYER_AVAILABILITY_UNVERIFIED", "PARTICIPATION_UNVERIFIED", model_evaluated, False, False, bs, CAUSE_EVENT, concurrent_market)
    if bset & MARKET_BLOCKERS:
        return PropTerminalDecision(label if model_evaluated else "MODEL_INPUTS_INSUFFICIENT", "MARKET_BLOCKED", model_evaluated, False, True, bs, CAUSE_INFRASTRUCTURE, concurrent_market)
    return PropTerminalDecision(label, "MODEL_SUPPORTED" if model_evaluated else "UNEVALUATED", model_evaluated, False, False, bs, CAUSE_MODEL_SUPPORTED if model_evaluated else CAUSE_UNEVALUATED, concurrent_market)
