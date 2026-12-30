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

    # Independent per-direction validation (e.g., MORE and LESS evaluated separately)
    by_direction_acceptance: dict[str, dict[str, Any]] = {}
    directions_present = sorted({r["direction"] for r in inc})
    dir_min_events = max(1, min_events // 2)
    dir_min_rows = max(1, min_rows // 2)
    for direction in directions_present:
        d_inc = [r for r in inc if r["direction"] == direction]
        d_cha = [r for r in cha if r["direction"] == direction]
        d_events = sorted({r["event_id"] for r in d_inc})
        if len(d_events) < dir_min_events or len(d_inc) < dir_min_rows:
            by_direction_acceptance[direction] = {
                "disposition": "INSUFFICIENT_SAMPLE",
                "distinct_events": len(d_events),
                "row_count": len(d_inc),
            }
            continue
        d_inc_m = _core_metrics([r["prob"] for r in d_inc], [r["target"] for r in d_inc])
        d_cha_m = _core_metrics([r["prob"] for r in d_cha], [r["target"] for r in d_cha])
        d_by_ev: dict[str, list[tuple[float, float, int]]] = {}
        d_harmed = 0
        for ri, rc in zip(d_inc, d_cha):
            d_by_ev.setdefault(ri["event_id"], []).append((ri["prob"], rc["prob"], ri["target"]))
            if (ri["target"] == 1 and ri["prob"] >= 0.5 and rc["prob"] < 0.5) or (
                ri["target"] == 0 and ri["prob"] < 0.5 and rc["prob"] >= 0.5
            ):
                d_harmed += 1
        d_rng = np.random.default_rng(seed + sum(ord(ch) for ch in direction))
        d_db = np.empty(bootstrap_resamples, dtype=float)
        d_dll = np.empty(bootstrap_resamples, dtype=float)
        dn_ev = len(d_events)
        for b in range(bootstrap_resamples):
            s_idx = d_rng.integers(0, dn_ev, size=dn_ev)
            sbi, sbc, slli, sllc, cnt = 0.0, 0.0, 0.0, 0.0, 0
            for idx in s_idx:
                for pi, pc, y in d_by_ev[d_events[int(idx)]]:
                    pic, pcc = _clip_prob(pi), _clip_prob(pc)
                    sbi += (pic - y) ** 2
                    sbc += (pcc - y) ** 2
                    slli += -(y * log(pic) + (1 - y) * log(1.0 - pic))
                    sllc += -(y * log(pcc) + (1 - y) * log(1.0 - pcc))
                    cnt += 1
            d_db[b] = (sbc - sbi) / cnt
            d_dll[b] = (sllc - slli) / cnt
        d_b_ci = [float(np.quantile(d_db, 0.025)), float(np.quantile(d_db, 0.975))]
        d_l_ci = [float(np.quantile(d_dll, 0.025)), float(np.quantile(d_dll, 0.975))]
        d_ok = (d_b_ci[1] < 0.0) and (d_l_ci[1] < 0.0) and (d_cha_m["ece"] <= d_inc_m["ece"] + 0.02)
        by_direction_acceptance[direction] = {
            "disposition": "CHALLENGER_ACCEPTED_FOR_REVIEW" if d_ok else "CHALLENGER_DISPROVED_REJECT",
            "distinct_events": len(d_events),
            "row_count": len(d_inc),
            "incumbent_metrics": d_inc_m,
            "challenger_metrics": d_cha_m,
            "delta_brier": d_cha_m["brier"] - d_inc_m["brier"],
            "delta_brier_ci_95": d_b_ci,
            "delta_log_loss": d_cha_m["log_loss"] - d_inc_m["log_loss"],
            "delta_log_loss_ci_95": d_l_ci,
            "correct_picks_harmed": d_harmed,
        }

    both_more_and_less_validated = (
        "MORE" in by_direction_acceptance
        and "LESS" in by_direction_acceptance
        and by_direction_acceptance["MORE"]["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW"
        and by_direction_acceptance["LESS"]["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW"
    )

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
        "by_direction_acceptance": by_direction_acceptance,
        "both_more_and_less_validated": both_more_and_less_validated,
        "bootstrap_resamples": bootstrap_resamples,
        "seed": seed,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    result["acceptance_sha256"] = _digest(result)
    return result


def evaluate_postmortem_learning_efficacy(
    future_rows: Sequence[Mapping[str, Any]],
    *,
    postmortem_cutoff_utc: str,
    handoff_id: str,
    incumbent_artifact_id: str,
    postmortem_challenger_id: str,
    corpus_sha256: str,
    min_events: int = 10,
    min_rows: int = 20,
    bootstrap_resamples: int = 400,
    seed: int = 17,
) -> dict[str, Any]:
    """Measure whether a postmortem-triggered learning update improves strictly future predictions.

    Rejects any row whose ``event_start_time_utc`` is not strictly after ``postmortem_cutoff_utc``
    so retrospective in-sample gains can never masquerade as forward learning.
    """
    from datetime import datetime, timezone

    cutoff_dt = datetime.fromisoformat(postmortem_cutoff_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
    strictly_future: list[Mapping[str, Any]] = []
    rejected_pre_cutoff = 0
    for r in future_rows:
        ts = str(r.get("event_start_time_utc") or "").strip()
        if not ts:
            rejected_pre_cutoff += 1
            continue
        ev_dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)
        if ev_dt <= cutoff_dt:
            rejected_pre_cutoff += 1
            continue
        strictly_future.append(r)

    if not strictly_future:
        out = {
            "schema_version": SCHEMA_VERSION,
            "milestone": "POSTMORTEM_LEARNING_EFFICACY",
            "disposition": "INSUFFICIENT_POSTMORTEM_HOLDOUT",
            "handoff_id": handoff_id,
            "postmortem_cutoff_utc": postmortem_cutoff_utc,
            "rejected_pre_cutoff_rows": rejected_pre_cutoff,
            "future_rows_evaluated": 0,
            "learning_improved_future_predictions": False,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        out["efficacy_sha256"] = _digest(out)
        return out

    paired = evaluate_paired_predictive_acceptance(
        strictly_future,
        challenger_artifact_id=postmortem_challenger_id,
        incumbent_artifact_id=incumbent_artifact_id,
        corpus_sha256=corpus_sha256,
        min_events=min_events,
        min_rows=min_rows,
        bootstrap_resamples=bootstrap_resamples,
        seed=seed,
    )
    if paired["disposition"] == "INSUFFICIENT_SAMPLE":
        disp = "INSUFFICIENT_POSTMORTEM_HOLDOUT"
        improved = False
    elif paired["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW":
        disp = "POSTMORTEM_LEARNING_VERIFIED_IMPROVEMENT"
        improved = True
    else:
        disp = "POSTMORTEM_LEARNING_NO_IMPROVEMENT"
        improved = False

    out = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "POSTMORTEM_LEARNING_EFFICACY",
        "disposition": disp,
        "handoff_id": handoff_id,
        "postmortem_cutoff_utc": postmortem_cutoff_utc,
        "rejected_pre_cutoff_rows": rejected_pre_cutoff,
        "future_rows_evaluated": len(strictly_future),
        "learning_improved_future_predictions": improved,
        "paired_acceptance": paired,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["efficacy_sha256"] = _digest(out)
    return out


def run_multisport_package_b_suite(
    cohorts: Sequence[Mapping[str, Any]],
    *,
    min_events: int = 20,
    min_rows: int = 50,
    bootstrap_resamples: int = 300,
    seed: int = 17,
) -> dict[str, Any]:
    """Run M7/M8/M9 independently across multiple sports/markets.

    When one sport encounters an evidence sufficiency hold, other eligible sports
    continue uninterrupted and receive independent receipts.
    """
    results: dict[str, dict[str, Any]] = {}
    held_cohorts: list[str] = []
    evaluated_cohorts: list[str] = []
    for cohort in cohorts:
        sport = str(cohort.get("sport") or "UNKNOWN").strip().upper()
        market = str(cohort.get("market_family") or "UNKNOWN").strip().upper()
        key = f"{sport}.{market}"
        rows = list(cohort.get("holdout_rows") or [])
        corpus_sha = str(cohort.get("corpus_sha256") or "")
        inc_id = str(cohort.get("incumbent_artifact_id") or "")
        cha_id = str(cohort.get("challenger_artifact_id") or "")
        feat_keys = dict(cohort.get("feature_probability_keys") or {})
        c_min_events = int(cohort.get("min_events", min_events))
        c_min_rows = int(cohort.get("min_rows", min_rows))

        distinct_events = len({str(r.get("event_id") or "").strip() for r in rows if r.get("event_id")})
        if not rows or len(corpus_sha) != 64 or not inc_id or distinct_events < c_min_events or len(rows) < c_min_rows:
            held_cohorts.append(key)
            results[key] = {
                "sport": sport,
                "market_family": market,
                "status": "EVIDENCE_SUFFICIENCY_HOLD",
                "row_count": len(rows),
                "distinct_events": distinct_events,
                "min_events": c_min_events,
                "min_rows": c_min_rows,
                "can_execute": False,
                "probability_publishable": False,
                "automatic_promotion": False,
                "terminal_authority": TERMINAL_AUTHORITY,
            }
            continue

        m7 = evaluate_frozen_incumbent_benchmark(rows, incumbent_artifact_id=inc_id, corpus_sha256=corpus_sha)
        m8 = (
            run_opportunity_feature_ablation(rows, feature_probability_keys=feat_keys, corpus_sha256=corpus_sha)
            if feat_keys else None
        )
        has_cha = bool(cha_id) and all("challenger_probability" in r for r in rows)
        m9 = (
            evaluate_paired_predictive_acceptance(
                rows,
                challenger_artifact_id=cha_id,
                incumbent_artifact_id=inc_id,
                corpus_sha256=corpus_sha,
                min_events=c_min_events,
                min_rows=c_min_rows,
                bootstrap_resamples=bootstrap_resamples,
                seed=seed,
            )
            if has_cha else None
        )
        evaluated_cohorts.append(key)
        results[key] = {
            "sport": sport,
            "market_family": market,
            "status": "EVALUATED",
            "m7_benchmark": m7,
            "m8_ablation": m8,
            "m9_acceptance": m9,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }

    suite = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "MULTISPORT_PACKAGE_B_SUITE",
        "evaluated_cohorts": sorted(evaluated_cohorts),
        "held_cohorts": sorted(held_cohorts),
        "cohorts": results,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    suite["suite_sha256"] = _digest(suite)
    return suite


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "PROBABILITY_PUBLISHABLE",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "evaluate_frozen_incumbent_benchmark",
    "evaluate_paired_predictive_acceptance",
    "evaluate_postmortem_learning_efficacy",
    "run_multisport_package_b_suite",
    "run_opportunity_feature_ablation",
]
