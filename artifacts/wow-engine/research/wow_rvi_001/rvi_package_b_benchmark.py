"""WOW V17 Package B Research Evaluation Harness (M7, M8, M9).

- M7: Frozen incumbent benchmark on untouched event-grouped holdout.
- M8: Individual opportunity feature ablation on identical frozen splits.
- M9: Event-cluster paired predictive acceptance with bootstrap CIs,
      calibration/lower-bound coverage, and correct-picks-harmed accounting.

Research-only. can_execute=False. probability_publishable=False.
automatic_promotion=False. terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from hashlib import sha256
import json
from math import isfinite, log
from typing import Any

import numpy as np

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_B_BENCHMARK_V1"


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _clip_prob(p: float) -> float:
    return max(1e-12, min(1.0 - 1e-12, float(p)))


def _core_metrics(probs: Sequence[float], targets: Sequence[int], n_bins: int = 10) -> dict[str, float]:
    n = len(targets)
    if n == 0:
        raise ValueError("EMPTY_EVALUATION_SET")
    p_arr = np.asarray([_clip_prob(p) for p in probs], dtype=float)
    y_arr = np.asarray(targets, dtype=float)
    brier = float(np.mean((p_arr - y_arr) ** 2))
    log_loss = float(-np.mean(y_arr * np.log(p_arr) + (1.0 - y_arr) * np.log(1.0 - p_arr)))
    mean_p = float(np.mean(p_arr))
    obs_rate = float(np.mean(y_arr))
    cal_bias = obs_rate - mean_p

    # Equal-width Expected Calibration Error (ECE)
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (p_arr >= lo) & (p_arr <= hi if i == n_bins - 1 else p_arr < hi)
        if np.any(mask):
            ece += float(np.mean(mask)) * abs(float(np.mean(y_arr[mask])) - float(np.mean(p_arr[mask])))
    return {
        "n": n,
        "brier": brier,
        "log_loss": log_loss,
        "ece": float(ece),
        "mean_probability": mean_p,
        "observed_rate": obs_rate,
        "calibration_bias": cal_bias,
    }


def _validate_eval_rows(rows: Sequence[Mapping[str, Any]], prob_key: str) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        eid = str(r.get("event_id") or "").strip()
        if not eid:
            raise ValueError("EVENT_ID_REQUIRED")
        y = r.get("target")
        if isinstance(y, bool) or y not in (0, 1):
            raise ValueError("BINARY_TARGET_REQUIRED")
        p = r.get(prob_key)
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not isfinite(float(p)) or not 0.0 < float(p) < 1.0:
            raise ValueError(f"INVALID_PROBABILITY:{prob_key}")
        out.append({
            "event_id": eid,
            "direction": str(r.get("direction") or "UNSPECIFIED").strip().upper(),
            "prob": float(p),
            "target": int(y),
            "lower_bound": r.get("calibrated_lower_bound"),
        })
    return out


def evaluate_frozen_incumbent_benchmark(
    holdout_rows: Sequence[Mapping[str, Any]],
    *,
    incumbent_artifact_id: str,
    corpus_sha256: str,
) -> dict[str, Any]:
    """M7: Frozen incumbent benchmark on an untouched event-grouped holdout."""
    if not str(incumbent_artifact_id or "").strip():
        raise ValueError("INCUMBENT_ARTIFACT_ID_REQUIRED")
    if not isinstance(corpus_sha256, str) or len(corpus_sha256) != 64:
        raise ValueError("CORPUS_SHA256_REQUIRED")
    clean = _validate_eval_rows(holdout_rows, "incumbent_probability")
    overall = _core_metrics([r["prob"] for r in clean], [r["target"] for r in clean])
    by_direction: dict[str, dict[str, float]] = {}
    for direction in sorted({r["direction"] for r in clean}):
        sub = [r for r in clean if r["direction"] == direction]
        by_direction[direction] = _core_metrics([r["prob"] for r in sub], [r["target"] for r in sub])
    result = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "M7_FROZEN_INCUMBENT_BENCHMARK",
        "incumbent_artifact_id": incumbent_artifact_id,
        "corpus_sha256": corpus_sha256,
        "distinct_events": len({r["event_id"] for r in clean}),
        "overall": overall,
        "by_direction": by_direction,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    result["benchmark_sha256"] = _digest(result)
    return result


def run_opportunity_feature_ablation(
    holdout_rows: Sequence[Mapping[str, Any]],
    *,
    feature_probability_keys: Mapping[str, str],
    corpus_sha256: str,
) -> dict[str, Any]:
    """M8: Evaluate individual opportunity feature ablations on identical frozen holdout rows."""
    base_clean = _validate_eval_rows(holdout_rows, "incumbent_probability")
    base_metrics = _core_metrics([r["prob"] for r in base_clean], [r["target"] for r in base_clean])
    ablations: dict[str, dict[str, Any]] = {}
    for feature_name, prob_key in sorted(feature_probability_keys.items()):
        feat_clean = _validate_eval_rows(holdout_rows, prob_key)
        feat_metrics = _core_metrics([r["prob"] for r in feat_clean], [r["target"] for r in feat_clean])
        ablations[feature_name] = {
            "metrics": feat_metrics,
            "delta_brier": feat_metrics["brier"] - base_metrics["brier"],
            "delta_log_loss": feat_metrics["log_loss"] - base_metrics["log_loss"],
            "delta_ece": feat_metrics["ece"] - base_metrics["ece"],
            "delta_abs_calibration_bias": abs(feat_metrics["calibration_bias"]) - abs(base_metrics["calibration_bias"]),
            "improved_brier_and_log_loss": (
                feat_metrics["brier"] < base_metrics["brier"]
                and feat_metrics["log_loss"] < base_metrics["log_loss"]
            ),
        }
    result = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "M8_INDIVIDUAL_OPPORTUNITY_FEATURE_ABLATION",
        "corpus_sha256": corpus_sha256,
        "distinct_events": len({r["event_id"] for r in base_clean}),
        "incumbent_baseline": base_metrics,
        "feature_ablations": ablations,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    result["ablation_sha256"] = _digest(result)
    return result


def evaluate_paired_predictive_acceptance(
    holdout_rows: Sequence[Mapping[str, Any]],
    *,
    challenger_artifact_id: str,
    incumbent_artifact_id: str,
    corpus_sha256: str,
    min_events: int = 20,
    min_rows: int = 50,
    bootstrap_resamples: int = 500,
    seed: int = 17,
) -> dict[str, Any]:
    """M9: Event-cluster paired bootstrap acceptance of challenger vs frozen incumbent."""
    inc = _validate_eval_rows(holdout_rows, "incumbent_probability")
    cha = _validate_eval_rows(holdout_rows, "challenger_probability")

    events = sorted({r["event_id"] for r in inc})
    if len(events) < min_events or len(inc) < min_rows:
        out = {
            "schema_version": SCHEMA_VERSION,
            "milestone": "M9_PAIRED_PREDICTIVE_ACCEPTANCE",
            "disposition": "INSUFFICIENT_SAMPLE",
            "incumbent_artifact_id": incumbent_artifact_id,
            "challenger_artifact_id": challenger_artifact_id,
            "corpus_sha256": corpus_sha256,
            "distinct_events": len(events),
            "row_count": len(inc),
            "min_events": min_events,
            "min_rows": min_rows,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        out["acceptance_sha256"] = _digest(out)
        return out

    inc_m = _core_metrics([r["prob"] for r in inc], [r["target"] for r in inc])
    cha_m = _core_metrics([r["prob"] for r in cha], [r["target"] for r in cha])

    # Event-cluster paired bootstrap for delta_brier and delta_log_loss (challenger - incumbent; negative = improvement)
    by_event: dict[str, list[tuple[float, float, int]]] = {}
    correct_picks_harmed = 0
    lb_checked = 0
    lb_covered = 0
    for r_i, r_c in zip(inc, cha):
        by_event.setdefault(r_i["event_id"], []).append((r_i["prob"], r_c["prob"], r_i["target"]))
        if r_i["target"] == 1 and r_i["prob"] >= 0.5 and r_c["prob"] < 0.5:
            correct_picks_harmed += 1
        elif r_i["target"] == 0 and r_i["prob"] < 0.5 and r_c["prob"] >= 0.5:
            correct_picks_harmed += 1
        if isinstance(r_c["lower_bound"], (int, float)) and not isinstance(r_c["lower_bound"], bool):
            lb_checked += 1
            if r_c["target"] == 1:
                lb_covered += 1

    rng = np.random.default_rng(seed)
    delta_briers = np.empty(bootstrap_resamples, dtype=float)
    delta_lls = np.empty(bootstrap_resamples, dtype=float)
    n_ev = len(events)
    for b in range(bootstrap_resamples):
        sampled_idx = rng.integers(0, n_ev, size=n_ev)
        sb_i, sb_c, sll_i, sll_c, cnt = 0.0, 0.0, 0.0, 0.0, 0
        for idx in sampled_idx:
            for pi, pc, y in by_event[events[int(idx)]]:
                pi_c, pc_c = _clip_prob(pi), _clip_prob(pc)
                sb_i += (pi_c - y) ** 2
                sb_c += (pc_c - y) ** 2
                sll_i += -(y * log(pi_c) + (1 - y) * log(1.0 - pi_c))
                sll_c += -(y * log(pc_c) + (1 - y) * log(1.0 - pc_c))
                cnt += 1
        delta_briers[b] = (sb_c - sb_i) / cnt
        delta_lls[b] = (sll_c - sll_i) / cnt

    brier_ci = (float(np.quantile(delta_briers, 0.025)), float(np.quantile(delta_briers, 0.975)))
    ll_ci = (float(np.quantile(delta_lls, 0.025)), float(np.quantile(delta_lls, 0.975)))

    # Lower-bound empirical reliability gap (observed hit rate >= mean claimed lower bound)
    lb_gap: float | None = None
    lb_ok = True
    if lb_checked > 0:
        mean_lb = float(np.mean([
            float(r["lower_bound"]) for r in cha
            if isinstance(r["lower_bound"], (int, float)) and not isinstance(r["lower_bound"], bool)
        ]))
        emp_rate = lb_covered / lb_checked
        lb_gap = emp_rate - mean_lb
        lb_ok = lb_gap >= 0.0

    accepted = (brier_ci[1] < 0.0) and (ll_ci[1] < 0.0) and (cha_m["ece"] <= inc_m["ece"] + 0.02) and lb_ok
    disposition = "CHALLENGER_ACCEPTED_FOR_REVIEW" if accepted else "CHALLENGER_DISPROVED_REJECT"

    result = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "M9_PAIRED_PREDICTIVE_ACCEPTANCE",
        "disposition": disposition,
        "incumbent_artifact_id": incumbent_artifact_id,
        "challenger_artifact_id": challenger_artifact_id,
        "corpus_sha256": corpus_sha256,
        "distinct_events": len(events),
        "row_count": len(inc),
        "incumbent_metrics": inc_m,
        "challenger_metrics": cha_m,
        "delta_brier": cha_m["brier"] - inc_m["brier"],
        "delta_brier_ci_95": list(brier_ci),
        "delta_log_loss": cha_m["log_loss"] - inc_m["log_loss"],
        "delta_log_loss_ci_95": list(ll_ci),
        "lower_bound_empirical_gap": lb_gap,
        "correct_picks_harmed": correct_picks_harmed,
        "bootstrap_resamples": bootstrap_resamples,
        "seed": seed,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    result["acceptance_sha256"] = _digest(result)
    return result


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "PROBABILITY_PUBLISHABLE",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "evaluate_frozen_incumbent_benchmark",
    "evaluate_paired_predictive_acceptance",
    "run_opportunity_feature_ablation",
]
