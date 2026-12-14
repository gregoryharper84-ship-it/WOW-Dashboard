from __future__ import annotations

import json
import pathlib
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from v17.nba_chunk2.chronological_validator import (
    CAN_EXECUTE,
    PROBABILITY_PUBLISHABLE,
    TERMINAL_AUTHORITY,
    ChronologicalValidationError,
    assert_settlement_available,
    assert_unique_event_ids,
    compare_binary_calibrator_challengers_nested,
    evaluate_holdout_predictions,
    fit_platt_calibrator,
    parse_utc,
    partition_rows_by_settlement_final_as_of,
    select_platt_calibrator_nested_chronological,
    settlement_final_available_at,
)

ALL_13_SPORTS: Tuple[str, ...] = (
    "NFL", "NBA", "NHL", "NCAAF", "NCAAB", "MLB", "WNBA",
    "SOCCER", "TENNIS", "MMA", "BOXING", "GOLF", "CRICKET",
)


def _extract_chronological_replay_rows(payload: Any) -> List[Dict[str, Any]]:
    """Extract sorted settled unique-event rows from real holdout replays.

    Every retained row must carry settlement identity (`official_event_id` + binary
    HOME/AWAY outcome). Duplicate event identities fail closed. Rows missing
    probability structure are skipped; settlement/identity defects raise.
    """
    raw_rows = payload if isinstance(payload, list) else payload.get("rows") or []
    parsed: List[Dict[str, Any]] = []
    event_ids: List[str] = []
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        probs = r.get("probabilities")
        ts = r.get("event_start_time_utc")
        if not isinstance(probs, dict) or not ts:
            continue
        if "HOME" not in probs or "AWAY" not in probs:
            continue
        outcome = assert_settlement_available(r)
        event_id = str(r.get("official_event_id") or "").strip()
        event_ids.append(event_id)
        p_home = float(probs["HOME"])
        p_away = float(probs["AWAY"])
        selected_side = "HOME" if p_home >= p_away else "AWAY"
        p_selected = p_home if selected_side == "HOME" else p_away
        final_at = settlement_final_available_at(r)
        parsed.append(
            {
                "official_event_id": event_id,
                "event_dt": parse_utc(ts),
                "settlement_final_available_at_utc": final_at.isoformat() if final_at is not None else None,
                "p_home": p_home,
                "y_home": 1.0 if outcome == "HOME" else 0.0,
                "p_selected": p_selected,
                "y_selected": 1.0 if outcome == selected_side else 0.0,
            }
        )
    assert_unique_event_ids(event_ids)
    parsed.sort(key=lambda item: item["event_dt"])
    return parsed


def _evaluate_replay_stratum(
    stratum_prefix: str,
    rows: List[Dict[str, Any]],
    prob_key: str,
    label_key: str,
    embargo_hours: int = 12,
) -> Dict[str, Any]:
    split = len(rows) // 2
    cal_rows = rows[:split]
    cutoff: datetime = cal_rows[-1]["event_dt"] + timedelta(hours=embargo_hours)
    ho_rows = [r for r in rows[split:] if r["event_dt"] >= cutoff]
    embargo_dropped = len(rows[split:]) - len(ho_rows)

    # Fold as-of for fitting is the holdout embargo boundary. Tip/start time alone
    # never proves the official final was known before this as-of.
    as_of = cutoff
    finals = [settlement_final_available_at(r) for r in cal_rows]
    missing_final_ts = sum(1 for t in finals if t is None)
    chronological_acceptance_eligible = False
    settlement_final_provenance = "SETTLEMENT_FINAL_TIMESTAMP_MISSING"
    held_late_finals: List[Dict[str, Any]] = []
    fit_rows = list(cal_rows)

    if missing_final_ts == len(cal_rows):
        # Existing diagnostic corpora lack authoritative finals; keep metrics
        # diagnostic-only and refuse chronological acceptance claims.
        settlement_final_provenance = "SETTLEMENT_FINAL_TIMESTAMP_MISSING_DIAGNOSTIC_ONLY"
        chronological_acceptance_eligible = False
    elif missing_final_ts > 0:
        raise ChronologicalValidationError(
            "SETTLEMENT_FINAL_TIMESTAMP_MISSING",
            f"{missing_final_ts} calibration rows lack settlement_final_available_at_utc in {stratum_prefix}",
        )
    else:
        fit_rows, held_late_finals = partition_rows_by_settlement_final_as_of(cal_rows, as_of)
        settlement_final_provenance = "SETTLEMENT_FINAL_BOUND_TO_FOLD_AS_OF"
        chronological_acceptance_eligible = len(held_late_finals) == 0 and len(fit_rows) == len(cal_rows)
        if len(fit_rows) < 20:
            raise ChronologicalValidationError(
                "INSUFFICIENT_SETTLEMENT_AS_OF_ROWS",
                f"Only {len(fit_rows)} as-of-eligible calibration rows remain in {stratum_prefix}",
            )

    cal_times = [r["event_dt"] for r in fit_rows]
    cal_p = [float(r[prob_key]) for r in fit_rows]
    cal_y = [float(r[label_key]) for r in fit_rows]
    cal_finals = ([settlement_final_available_at(r) for r in fit_rows] if missing_final_ts == 0 else None)

    platt = fit_platt_calibrator(stratum_prefix, cal_p, cal_y)
    nested_platt, nested_receipt = select_platt_calibrator_nested_chronological(
        f"{stratum_prefix}_NESTED",
        cal_times,
        cal_p,
        cal_y,
        embargo_hours=embargo_hours,
        settlement_times=cal_finals,
    )

    raw_eval = [
        {
            "calibrated_probability": float(r[prob_key]),
            "calibrated_lower_bound": max(0.0, float(r[prob_key]) - 0.05),
            "outcome": float(r[label_key]),
            "is_push": False,
        }
        for r in ho_rows
    ]
    cal_eval = []
    nested_eval = []
    for r in ho_rows:
        cp, lb, _ = platt.calibrate(float(r[prob_key]))
        cal_eval.append(
            {
                "calibrated_probability": cp,
                "calibrated_lower_bound": lb,
                "outcome": float(r[label_key]),
                "is_push": False,
            }
        )
        ncp, nlb, _ = nested_platt.calibrate(float(r[prob_key]))
        nested_eval.append(
            {
                "calibrated_probability": ncp,
                "calibrated_lower_bound": nlb,
                "outcome": float(r[label_key]),
                "is_push": False,
            }
        )

    raw_m = evaluate_holdout_predictions(f"{stratum_prefix}_IDENTITY_RAW", raw_eval)
    cal_m = evaluate_holdout_predictions(f"{stratum_prefix}_PLATT_CHALLENGER", cal_eval)
    nested_m = evaluate_holdout_predictions(f"{stratum_prefix}_PLATT_NESTED_L2", nested_eval)
    if (
        not raw_m.metrics_valid
        or not cal_m.metrics_valid
        or not nested_m.metrics_valid
        or raw_m.brier_score is None
        or cal_m.brier_score is None
        or nested_m.brier_score is None
        or raw_m.log_loss is None
        or cal_m.log_loss is None
        or nested_m.log_loss is None
        or raw_m.calibration_error_ece is None
        or cal_m.calibration_error_ece is None
        or nested_m.calibration_error_ece is None
    ):
        raise ChronologicalValidationError("EMPTY_HOLDOUT_EVIDENCE", f"No valid holdout rows for {stratum_prefix}")

    return {
        "calibration_rows": len(cal_rows),
        "calibration_rows_fit": len(fit_rows),
        "embargo_dropped_rows": embargo_dropped,
        "holdout_rows": len(ho_rows),
        "fold_as_of_utc": as_of.isoformat(),
        "settlement_final_provenance": settlement_final_provenance,
        "chronological_acceptance_eligible": chronological_acceptance_eligible,
        "held_late_final_rows": held_late_finals,
        "holdout_previously_evaluated": True,
        "fresh_holdout_required_for_promotion": True,
        "probability_publishable": False,
        "calibrator_id": platt.calibrator_id,
        "platt_slope": platt.slope,
        "platt_intercept": platt.intercept,
        "identity_raw_metrics": asdict(raw_m),
        "platt_challenger_metrics": asdict(cal_m),
        "brier_delta": round(cal_m.brier_score - raw_m.brier_score, 6),
        "log_loss_delta": round(cal_m.log_loss - raw_m.log_loss, 6),
        "ece_delta": round(cal_m.calibration_error_ece - raw_m.calibration_error_ece, 6),
        "nested_l2_diagnostic": {
            "provenance_warning": "PREVIOUSLY_EVALUATED_DIAGNOSTIC_ONLY_REQUIRES_FRESH_HOLDOUT",
            "calibrator_id": nested_platt.calibrator_id,
            "slope": nested_platt.slope,
            "intercept": nested_platt.intercept,
            "selection_receipt": nested_receipt,
            "metrics": asdict(nested_m),
            "brier_delta_vs_identity": round(nested_m.brier_score - raw_m.brier_score, 6),
            "log_loss_delta_vs_identity": round(nested_m.log_loss - raw_m.log_loss, 6),
            "ece_delta_vs_identity": round(nested_m.calibration_error_ece - raw_m.calibration_error_ece, 6),
        },
        "challenger_method_compare_inner_val_only": compare_binary_calibrator_challengers_nested(
            f"{stratum_prefix}_CHALLENGERS",
            cal_times,
            cal_p,
            cal_y,
            embargo_hours=embargo_hours,
            holdout_previously_evaluated=True,
            settlement_times=cal_finals,
        ),
    }


def audit_real_holdout_replays(engine_root: pathlib.Path) -> Dict[str, Any]:
    """Evaluate real on-disk NCAAF and NHL holdout replays comparing IDENTITY raw vs chronological Platt calibration."""
    out: Dict[str, Any] = {}
    for sport, rel in (
        ("NCAAF", "data/forward_holdout_replays/ncaaf_holdout_replay_v1.json"),
        ("NHL", "data/forward_holdout_replays/nhl_holdout_replay_v1.json"),
    ):
        p = engine_root / rel
        if not p.exists():
            out[sport] = {"status": "FILE_MISSING"}
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        rows = _extract_chronological_replay_rows(raw)
        if len(rows) < 20:
            out[sport] = {"status": "INSUFFICIENT_EXTRACTED_PAIRS", "pair_count": len(rows)}
            continue
        try:
            home_win_audit = _evaluate_replay_stratum(f"{sport}_HOME_WIN", rows, "p_home", "y_home")
            selected_side_audit = _evaluate_replay_stratum(f"{sport}_SELECTED_SIDE", rows, "p_selected", "y_selected")
        except ChronologicalValidationError as exc:
            if exc.code not in {
                "INSUFFICIENT_SETTLEMENT_AS_OF_ROWS",
                "INSUFFICIENT_NESTED_CALIBRATION_ROWS",
                "INSUFFICIENT_INNER_SETTLEMENT_ROWS",
                "INSUFFICIENT_CHALLENGER_ROWS",
                "INSUFFICIENT_INNER_VAL_ROWS",
                "EMPTY_HOLDOUT_EVIDENCE",
            }:
                raise
            out[sport] = {
                "status": "INSUFFICIENT_REPLAY_EVIDENCE",
                "reason_code": exc.code,
                "source_file": rel,
                "total_replay_rows": len(rows),
            }
            continue
        out[sport] = {
            "status": "REAL_HOLDOUT_REPLAY_AUDITED",
            "data_provenance_tag": "REAL_REPO_HOLDOUT_REPLAY_NON_SERVING",
            "source_file": rel,
            "existing_calibrator_method": raw.get("binding", {}).get("candidate_calibrator_method"),
            "existing_artifact_version": raw.get("binding", {}).get("model_artifact_version"),
            "total_replay_rows": len(rows),
            "home_win_audit": home_win_audit,
            "selected_side_audit": selected_side_audit,
        }
    return out


def build_13_sport_inventory(engine_root: pathlib.Path) -> Dict[str, Any]:
    reg = json.loads((engine_root / "data/wow_production_registry_snapshot_2026-12-10.json").read_text(encoding="utf-8"))
    prop_rows = reg.get("prop_registry", {}).get("rows", [])
    by_sport: Dict[str, List[Dict[str, Any]]] = {s: [] for s in ALL_13_SPORTS}
    for row in prop_rows:
        sp = str(row.get("sport", "")).upper()
        if sp in by_sport:
            by_sport[sp].append(row)

    known_blockers: Dict[str, List[str]] = {
        "NFL": ["PROP_CALIBRATION_EVIDENCE_REQUIRED", "FANTASY_SCORE_CANDIDATE_UNPROMOTED", "NFL_G7_REGISTRY_METADATA_SYNC"],
        "NBA": ["NBA_SCALAR_EXACT_LINE_CALIBRATION_MISSING", "NBA_3PM_NOT_IN_REGISTRY", "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING", "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE"],
        "NHL": ["NHL_PROP_MODELS_NOT_REGISTERED", "NHL_COMMERCIAL_SOURCE_RIGHTS_REQUIRED", "NHL_TIMELINE_MIGRATIONS_PENDING", "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE"],
        "NCAAF": ["NCAAF_PROP_MODELS_NOT_REGISTERED", "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE", "SIRT_CORPUS_ACCEPTANCE_PENDING_1563"],
        "NCAAB": ["NCAAB_PROP_MODELS_NOT_REGISTERED", "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE", "SIRT_CORPUS_ACCEPTANCE_PENDING_1563"],
        "MLB": ["PROP_CALIBRATION_EVIDENCE_REQUIRED", "OFFSEASON_FORWARD_COHORT_PAUSED"],
        "WNBA": ["PROP_CALIBRATION_EVIDENCE_REQUIRED", "WNBA_COMPOSITE_CANDIDATES_UNPROMOTED", "OFFSEASON_FORWARD_COHORT_PAUSED"],
        "SOCCER": ["SOCCER_MULTICLASS_SPECIALIST_UNCERTIFIED", "SOCCER_DEFENSIVE_PROP_LANES_UNREGISTERED"],
        "TENNIS": ["TENNIS_VALUEBET_CANDIDATE_UNCERTIFIED", "TENNIS_COMMERCIAL_SOURCE_RIGHTS_PENDING"],
        "MMA": ["MMA_FITTED_SPECIALIST_MISSING", "UFCSTATS_SOURCE_RIGHTS_UNVERIFIED"],
        "BOXING": ["BOXING_FITTED_SPECIALIST_MISSING", "BOXREC_SOURCE_RIGHTS_UNVERIFIED"],
        "GOLF": ["GOLF_FITTED_SPECIALIST_MISSING", "DATAGOLF_PAID_SOURCE_UNAUTHORIZED"],
        "CRICKET": ["CRICKET_SPECIALIST_UNREGISTERED", "SIRT_CRICSHEET_ACCEPTANCE_PENDING_1563"],
    }

    sports_report: Dict[str, Any] = {}
    for sp in ALL_13_SPORTS:
        rows = by_sport[sp]
        sports_report[sp] = {
            "registered_prop_routes": len(rows),
            "active_prop_routes": sum(1 for r in rows if r.get("active")),
            "publishable_prop_routes": sum(1 for r in rows if r.get("probability_publishable")),
            "stat_types_in_registry": sorted(str(r.get("stat_type")) for r in rows),
            "native_typed_blockers": known_blockers[sp],
        }

    return {
        "inventory_version": "WOW_V17_CHUNK2_13SPORT_INVENTORY_V1",
        "can_execute": CAN_EXECUTE,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
        "registry_snapshot_as_of": reg.get("as_of"),
        "team_event_certification_rows": reg.get("team_event_certification", {}).get("row_count", 0),
        "total_registered_sports": len(ALL_13_SPORTS),
        "sports": sports_report,
        "real_holdout_replay_audits": audit_real_holdout_replays(engine_root),
    }
