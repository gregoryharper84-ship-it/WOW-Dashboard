from __future__ import annotations

import json
import pathlib
from dataclasses import asdict
from typing import Any, Dict, List

import numpy as np

from v17.nba_chunk2.chronological_validator import (
    CAN_EXECUTE,
    PROBABILITY_PUBLISHABLE,
    TERMINAL_AUTHORITY,
    evaluate_holdout_predictions,
    fit_platt_calibrator,
)

ALL_13_SPORTS: Tuple[str, ...] = (
    "NFL", "NBA", "NHL", "NCAAF", "NCAAB", "MLB", "WNBA",
    "SOCCER", "TENNIS", "MMA", "BOXING", "GOLF", "CRICKET",
)


def _extract_replay_pairs(payload: Any) -> List[tuple[float, float]]:
    """Extract (raw_prob, binary_outcome) pairs from real on-disk forward holdout replay files."""
    rows = payload if isinstance(payload, list) else payload.get("rows") or payload.get("records") or payload.get("predictions") or []
    pairs: List[tuple[float, float]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        p = next((r[k] for k in ("selected_probability", "raw_probability", "predicted_probability", "model_probability", "prob_home", "probability") if k in r and r[k] is not None), None)
        y = next((r[k] for k in ("outcome", "selected_won", "hit", "won", "label", "actual_home_win") if k in r and r[k] is not None), None)
        if p is not None and y is not None:
            pairs.append((float(p), float(1.0 if y in (True, 1, "1", "WIN") else 0.0)))
    return pairs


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
        pairs = _extract_replay_pairs(raw)
        if len(pairs) < 20:
            out[sport] = {"status": "INSUFFICIENT_EXTRACTED_PAIRS", "pair_count": len(pairs), "top_keys": list(raw.keys())[:10]}
            continue
        split = len(pairs) // 2
        cal_p, cal_y = [x[0] for x in pairs[:split]], [x[1] for x in pairs[:split]]
        ho_pairs = pairs[split:]
        platt = fit_platt_calibrator(f"{sport}_REAL_REPLAY", cal_p, cal_y)

        raw_rows = [{"calibrated_probability": pr, "calibrated_lower_bound": max(0.0, pr - 0.05), "outcome": y, "is_push": False} for pr, y in ho_pairs]
        cal_rows = []
        for pr, y in ho_pairs:
            cp, lb, _ = platt.calibrate(pr)
            cal_rows.append({"calibrated_probability": cp, "calibrated_lower_bound": lb, "outcome": y, "is_push": False})

        raw_m = evaluate_holdout_predictions(f"{sport}_IDENTITY_RAW", raw_rows)
        cal_m = evaluate_holdout_predictions(f"{sport}_PLATT_CHALLENGER", cal_rows)
        out[sport] = {
            "source_file": rel,
            "existing_calibrator_method": raw.get("binding", {}).get("candidate_calibrator_method"),
            "existing_artifact_version": raw.get("binding", {}).get("model_artifact_version"),
            "total_replay_rows": len(pairs),
            "holdout_rows": len(ho_pairs),
            "challibrator_id": platt.calibrator_id,
            "identity_raw_metrics": asdict(raw_m),
            "platt_challenger_metrics": asdict(cal_m),
            "brier_delta": round(cal_m.brier_score - raw_m.brier_score, 6),
            "log_loss_delta": round(cal_m.log_loss - raw_m.log_loss, 6),
            "ece_delta": round(cal_m.calibration_error_ece - raw_m.calibration_error_ece, 6),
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
