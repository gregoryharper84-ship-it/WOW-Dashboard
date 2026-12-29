"""Champion/challenger validation gate (WOW-V17-ARCH-001-J chunk 1).

Evidence only. Builds on ``challenger_evaluator`` (paired Brier/log-loss/bias/
lower-bound/harm) and adds the checks it does not make:

- exact official event matching between incumbent and challenger forecasts,
- immutable model + calibrator identity (sha256 digests, no mutation allowed),
- chronological train < calibration < evaluation isolation,
- minimum evaluation sample and an uncertainty requirement (CI excludes zero),
- binary and multiclass outcomes (multiclass Brier / log loss, same pairing),
- explicit ``REJECTED`` with reasons whenever improvement is not established.

The best possible verdict is ``ELIGIBLE_FOR_INDEPENDENT_REVIEW``. Nothing here
promotes, publishes or fits anything. can_execute is always false.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Mapping, Sequence

import numpy as np

from . import challenger_evaluator as ce

GATE_VERSION = "V17_CHAMPION_CHALLENGER_GATE_V1"
REJECTED = "REJECTED"
ELIGIBLE = "ELIGIBLE_FOR_INDEPENDENT_REVIEW"
MIN_EVAL_SAMPLE = 200
MAX_HARM_RATE: float | None = None  # optional cap; an approved policy may set one
_SHA = re.compile(r"^[0-9a-f]{64}$")
_INERT = {
    "can_execute": False,
    "probability_publishable": False,
    "automatic_promotion": False,
    "promotion_attempted": False,
}


def _ts(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def check_identity(identity: Mapping[str, Any] | None) -> list[str]:
    """Model and calibrator must be pinned by immutable content digests."""
    problems: list[str] = []
    ident = identity or {}
    for side in ("incumbent", "challenger"):
        entry = ident.get(side) or {}
        for key in ("model_id", "model_sha256", "calibrator_id", "calibrator_sha256"):
            if not entry.get(key):
                problems.append(f"IDENTITY_MISSING:{side}.{key}")
        for key in ("model_sha256", "calibrator_sha256"):
            if entry.get(key) and not _SHA.match(str(entry[key])):
                problems.append(f"IDENTITY_NOT_SHA256:{side}.{key}")
    inc, ch = ident.get("incumbent") or {}, ident.get("challenger") or {}
    if inc.get("model_sha256") and inc.get("model_sha256") == ch.get("model_sha256") and inc.get(
        "calibrator_sha256"
    ) == ch.get("calibrator_sha256"):
        problems.append("IDENTITY_CHALLENGER_IDENTICAL_TO_INCUMBENT")
    return problems


def check_chronology(split: Mapping[str, Any] | None, eval_forecast_times: Sequence[str]) -> list[str]:
    """train_end < calibration_end < evaluation_start <= every evaluation forecast."""
    problems: list[str] = []
    s = split or {}
    t = {k: _ts(s.get(k)) for k in ("train_end", "calibration_end", "evaluation_start")}
    for k, v in t.items():
        if v is None:
            problems.append(f"CHRONOLOGY_MISSING_OR_NAIVE:{k}")
    if problems:
        return problems
    if not t["train_end"] < t["calibration_end"]:
        problems.append("CHRONOLOGY_CALIBRATION_NOT_AFTER_TRAINING")
    if not t["calibration_end"] < t["evaluation_start"]:
        problems.append("CHRONOLOGY_EVALUATION_NOT_AFTER_CALIBRATION")
    for ft in eval_forecast_times:
        parsed = _ts(ft)
        if parsed is None or parsed < t["evaluation_start"]:
            problems.append("CHRONOLOGY_EVALUATION_ROW_BEFORE_EVALUATION_START")
            break
    return problems


def check_event_matching(
    incumbent: Sequence[Mapping[str, Any]], challenger: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Exact official event ids, one forecast per event per side, identical sets."""
    problems: list[str] = []
    sets: dict[str, set[str]] = {}
    for side, rows in (("incumbent", incumbent), ("challenger", challenger)):
        ids = [str(r.get("official_event_id") or "").strip() for r in rows]
        if any(not i for i in ids):
            problems.append(f"EVENT_ID_MISSING:{side}")
        if len(ids) != len(set(ids)):
            problems.append(f"EVENT_ID_DUPLICATED:{side}")
        sets[side] = set(ids)
    if sets["incumbent"] != sets["challenger"]:
        problems.append("EVENT_SETS_NOT_IDENTICAL")
    return problems


def _normalise_multiclass(p: Sequence[float], k: int) -> np.ndarray:
    arr = np.asarray(p, dtype=float)
    if arr.shape != (k,) or not np.all(np.isfinite(arr)) or np.any(arr <= 0) or np.any(arr >= 1):
        raise ce.EvaluatorInputError("multiclass probabilities must be strictly inside (0,1)")
    if abs(arr.sum() - 1.0) > 1e-6:
        raise ce.EvaluatorInputError("multiclass probabilities must sum to 1")
    return arr


def evaluate_multiclass(
    pairs: Sequence[Mapping[str, Any]], *, n_classes: int
) -> dict[str, Any]:
    """Paired multiclass Brier / log loss. Rows: incumbent_p[], challenger_p[], outcome_index."""
    if not pairs:
        raise ce.EvaluatorInputError("no rows")
    bi, bc, li, lc, harmed, inc_correct = [], [], [], [], 0, 0
    for r in pairs:
        y = r.get("outcome_index")
        if isinstance(y, bool) or not isinstance(y, int) or not 0 <= y < n_classes:
            raise ce.EvaluatorInputError("outcome_index must be a settled class index")
        pi = _normalise_multiclass(r["incumbent_p"], n_classes)
        pc = _normalise_multiclass(r["challenger_p"], n_classes)
        onehot = np.eye(n_classes)[y]
        bi.append(float(((pi - onehot) ** 2).sum()))
        bc.append(float(((pc - onehot) ** 2).sum()))
        li.append(-math.log(pi[y]))
        lc.append(-math.log(pc[y]))
        if int(pi.argmax()) == y:
            inc_correct += 1
            if int(pc.argmax()) != y:
                harmed += 1
    return {
        "n": len(pairs),
        "brier": {"incumbent": float(np.mean(bi)), "challenger": float(np.mean(bc)),
                  "paired_diff": ce._paired(np.array(bc) - np.array(bi))},
        "log_loss": {"incumbent": float(np.mean(li)), "challenger": float(np.mean(lc)),
                     "paired_diff": ce._paired(np.array(lc) - np.array(li))},
        "harm": {"incumbent_correct_rows": inc_correct, "flipped_to_wrong": harmed,
                 "flipped_to_wrong_rate": harmed / inc_correct if inc_correct else 0.0},
    }


def _improvement_reasons(metrics: Mapping[str, Any], *, require_calibration: bool) -> list[str]:
    reasons: list[str] = []
    for name in ("brier", "log_loss"):
        diff = metrics[name]["paired_diff"]
        # Negative diff = challenger better. Require the whole CI below zero.
        if not diff["ci_high"] < 0:
            reasons.append(f"IMPROVEMENT_NOT_ESTABLISHED:{name}")
    harm = metrics["harm"]
    if harm["flipped_to_wrong"] > harm["wrong_rows_fixed"] or (
        MAX_HARM_RATE is not None and harm["flipped_to_wrong_rate"] > MAX_HARM_RATE
    ):
        reasons.append("INCUMBENT_CORRECT_PREDICTIONS_HARMED")
    if require_calibration:
        cal = metrics["calibration"]
        if abs(cal["challenger"]["bias"]) > abs(cal["incumbent"]["bias"]) + 0.01:
            reasons.append("CALIBRATION_BIAS_WORSE")
        lb = metrics["lower_bound"]
        # Reliability = realised hit rate minus mean lower bound (must not be negative).
        inc_margin = (lb["incumbent"] or {}).get("margin")
        ch_margin = (lb["challenger"] or {}).get("margin")
        if ch_margin is None:
            reasons.append("LOWER_BOUND_EVIDENCE_MISSING:challenger")
        elif ch_margin < 0 or (inc_margin is not None and ch_margin < inc_margin - 0.01):
            reasons.append("LOWER_BOUND_RELIABILITY_WORSE")
    return reasons


def validate_challenger(
    *,
    identity: Mapping[str, Any] | None,
    split: Mapping[str, Any] | None,
    rows: Sequence[Mapping[str, Any]],
    min_sample: int = MIN_EVAL_SAMPLE,
) -> dict[str, Any]:
    """Binary champion/challenger decision on prospective-holdout rows.

    ``rows`` follow ``challenger_evaluator.validate_rows`` plus ``official_event_id``.
    Any structural problem yields REJECTED; so does unproven improvement.
    """
    reasons: list[str] = list(check_identity(identity))
    eval_rows = [r for r in rows if r.get("cohort") == ce.PROSPECTIVE]
    reasons += check_chronology(split, [str(r.get("forecast_at")) for r in eval_rows])
    ids = [str(r.get("official_event_id") or "").strip() for r in eval_rows]
    if any(not i for i in ids):
        reasons.append("EVENT_ID_MISSING:rows")
    if len(ids) != len(set(ids)):
        reasons.append("EVENT_ID_DUPLICATED:rows")  # duplicates would inflate the sample
    if len(eval_rows) < min_sample:
        reasons.append(f"INSUFFICIENT_EVALUATION_SAMPLE:{len(eval_rows)}<{min_sample}")
    packet: dict[str, Any] | None = None
    try:
        packet = ce.evaluate(rows)
    except ce.EvaluatorInputError as exc:
        reasons.append(f"EVALUATOR_INPUT_INVALID:{exc}")
    if packet is not None and len(eval_rows) >= min_sample:
        pro = packet["cohorts"][ce.PROSPECTIVE]
        if pro.get("n"):
            reasons += _improvement_reasons(pro, require_calibration=True)
    verdict = ELIGIBLE if not reasons else REJECTED
    return {
        "gate_version": GATE_VERSION,
        "verdict": verdict,
        "reasons": sorted(set(reasons)),
        "evaluation_n": len(eval_rows),
        "identity": identity,
        "split": split,
        "packet": packet,
        **_INERT,
    }
