"""The interval served with a frozen NCAAB forecast (#1391, Class C).

``NCAAB_SELECTED_WILSON_LB_V1`` gives every forecast in a bin the same interval,
so a forecast near a bin edge can fall outside its own interval. The shared
certificate rules then hold the game, even with a certificate.

This rule keeps the frozen bins and takes the wider side of two intervals: the
bin's own, and the bin's margins applied to the forecast itself. The served lower
bound is therefore never above the frozen one, for any forecast. Stored captures,
probabilities, bins and the calibrator id do not change; forward gates keep
measuring the stored bound, which is the stricter test.

What the interval claims: the frozen bin's 95% Wilson interval is about the win rate
of the bin's games as a group, and a wider interval still covers that rate. It is not
a 95% statement about one game, and a lower bound that is lower by construction is
not evidence of a better forecast.

NCAAB only. Evidence: v17/experiments/NCAAB_CENTERED_BOUND_2026-12-16.md.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from v17.forward_evidence import ForwardEvidenceBlocked, bound_lower_bound

CAN_EXECUTE = False
# Part of the certificate's input contract: a changed rule needs a new id, and a
# certificate for the old id then stops matching.
INTERVAL_RULE_ID = "NCAAB_FROZEN_BIN_ENVELOPE_INTERVAL_V1"


def served_interval(probabilities: Mapping[str, Any], bins: Sequence[Mapping[str, Any]]) -> tuple[str, float, float]:
    """(selected outcome, lower, upper), always containing the selected probability."""
    try:
        side, frozen_lower = bound_lower_bound(probabilities, bins)
        p = float(probabilities[side])
        # The bin bound_lower_bound used: nearest raw_mean, ties to the lowest index.
        row = min(bins, key=lambda item: (abs(float(item["raw_mean"]) - p), int(item["bin_index"])))
        mean, frozen_upper = float(row["raw_mean"]), float(row["wilson_upper"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ForwardEvidenceBlocked("NCAAB_SERVED_INTERVAL_BIN_INVALID") from exc
    lower = min(frozen_lower, p - max(0.0, mean - frozen_lower))
    upper = max(frozen_upper, min(1.0, p + max(0.0, frozen_upper - mean)))
    # Written so that a NaN fails too.
    if not (0.0 < mean < 1.0 and frozen_lower <= frozen_upper and 0.0 < lower <= p <= upper <= 1.0):
        raise ForwardEvidenceBlocked("NCAAB_SERVED_INTERVAL_BIN_INVALID")
    return side, lower, upper


__all__ = ["CAN_EXECUTE", "INTERVAL_RULE_ID", "served_interval"]
