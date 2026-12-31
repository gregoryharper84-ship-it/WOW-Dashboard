"""Exact MORE/LESS/PUSH probabilities from one discrete outcome support.

Research only. A line is used only to read the distribution. Integer line k and
half-point line k+0.5 are the same MORE event when every outcome is an integer.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

CAN_EXECUTE = False


class DiscretePropError(ValueError):
    """Typed hold for an unusable outcome distribution or line."""


def _line(value: Any) -> float:
    if isinstance(value, bool):
        raise DiscretePropError("LINE_INVALID")
    try:
        line = float(value)
    except (TypeError, ValueError):
        raise DiscretePropError("LINE_INVALID") from None
    if not math.isfinite(line) or line < 0:
        raise DiscretePropError("LINE_INVALID")
    return line


def _outcome(value: Any) -> int:
    if isinstance(value, bool):
        raise DiscretePropError("OUTCOME_INVALID")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DiscretePropError("OUTCOME_INVALID") from None
    if not math.isfinite(number) or number < 0 or number != math.floor(number):
        raise DiscretePropError("OUTCOME_INVALID")
    return int(number)


def probabilities_from_outcomes(outcomes: Sequence[Any], line: Any) -> dict[str, float]:
    """Return P(MORE), P(LESS) and P(PUSH) from one outcome support."""
    if not isinstance(outcomes, Sequence) or isinstance(outcomes, (str, bytes)) or not outcomes:
        raise DiscretePropError("OUTCOME_SUPPORT_EMPTY")
    counts = [_outcome(value) for value in outcomes]
    threshold = _line(line)
    n = len(counts)
    more = sum(value > threshold for value in counts)
    less = sum(value < threshold for value in counts)
    push = n - more - less
    return {
        "P(MORE)": more / n,
        "P(LESS)": less / n,
        "P(PUSH)": push / n,
        "support_n": n,
        "more_n": more,
        "less_n": less,
        "push_n": push,
    }


def require_conserved(probabilities: dict[str, float]) -> None:
    total = probabilities["P(MORE)"] + probabilities["P(LESS)"] + probabilities["P(PUSH)"]
    if abs(total - 1.0) > 1e-12:
        raise DiscretePropError("PROBABILITY_NOT_CONSERVED")
    for key in ("P(MORE)", "P(LESS)", "P(PUSH)"):
        value = probabilities[key]
        if not 0.0 <= value <= 1.0:
            raise DiscretePropError("PROBABILITY_OUT_OF_RANGE")


def require_integer_half_identity(outcomes: Iterable[Any], integer_line: int) -> None:
    """Over k and over k+0.5 must match when outcomes are integers."""
    if isinstance(integer_line, bool) or not isinstance(integer_line, int) or integer_line < 0:
        raise DiscretePropError("LINE_INVALID")
    support = list(outcomes)
    whole = probabilities_from_outcomes(support, integer_line)
    half = probabilities_from_outcomes(support, integer_line + 0.5)
    if whole["P(MORE)"] != half["P(MORE)"]:
        raise DiscretePropError("INTEGER_HALF_LINE_IDENTITY_BROKEN")
    if half["P(PUSH)"] != 0.0:
        raise DiscretePropError("HALF_LINE_PUSH_NOT_ZERO")
    if abs(whole["P(LESS)"] + whole["P(PUSH)"] - half["P(LESS)"]) > 1e-12:
        raise DiscretePropError("INTEGER_HALF_LINE_IDENTITY_BROKEN")


def require_monotone_more(outcomes: Sequence[Any], lines: Sequence[Any]) -> None:
    previous = None
    for line in lines:
        current = probabilities_from_outcomes(outcomes, line)["P(MORE)"]
        if previous is not None and current - previous > 1e-12:
            raise DiscretePropError("THRESHOLD_MONOTONICITY_BROKEN")
        previous = current
