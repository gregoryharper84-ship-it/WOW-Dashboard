"""WOW V17 Package C — NCAAF Prospective Validation Contract & Readiness Receipt (Chunk 2, P0).

Freezes the NCAAF challenger (NCAAF_CHA_fd6d1c07ff3e2eb2) and calibrator
(NCAAF_CAL_a2cdbc92395c5e01), enforces immutable artifact & corpus binding,
predeclares prospective acceptance thresholds before observing prospective results,
and strictly rejects historical replay masquerading as prospective shadow validation.

Research-only. Does NOT activate production shadow configuration or promote any model.
can_execute=False. probability_publishable=False. automatic_promotion=False.
promotion_authorized=False. DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=True.
terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite, log
from typing import Any

import numpy as np

from research.wow_rvi_001.rvi_package_b_benchmark import _core_metrics

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
PROMOTION_AUTHORIZED = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_C_PROSPECTIVE_VALIDATION_V1"

NCAAF_FROZEN_CHALLENGER_SPEC: dict[str, Any] = {
    "sport": "NCAAF",
    "market_family": "OUTRIGHT_WINNER",
    "model_family": "NCAAF_RESULT_FORM_LOGIT_V1_OPP_CHALLENGER",
    "challenger_artifact_id": "NCAAF_CHA_fd6d1c07ff3e2eb2",
    "calibrator_id": "NCAAF_CAL_a2cdbc92395c5e01",
    "calibrator_method": "IDENTITY_RAW_PROBABILITY_V1",
    "deployed_incumbent_version": "NCAAF_RESULT_FORM_LOGIT_V1_60df3006e7113030_95b9969e143c",
    "historical_corpus_sha256": "e829d4ca633293af00a39ed6d68fac37d8911c0285ee23e4e884a32da08d4c23",
    "historical_partition_digests": {
        "train_sha256": "5fc56d3187aca5754b045ad1695afa9d155dcedef528bb585b183020eb75ed6b",
        "calibration_sha256": "967a1a923b8bff368b4abd83f80ccb0cf8f11ba81eb0a2d7cc54049de4aa5184",
        "holdout_sha256": "c2488c2b6aff736d63110a0b5bcb3fc57d2460945c2d882128d4e73221ecf5b2",
    },
    "historical_metrics_not_prospective": {
        "incumbent_brier": 0.21255,
        "challenger_brier": 0.18702,
        "incumbent_log_loss": 0.60868,
        "challenger_log_loss": 0.55038,
        "incumbent_ece": 0.03163,
        "challenger_ece": 0.03220,
    },
    "prospective_capture_pathway": "public.wow_v17_forward_evidence_captures",
    "prospective_settlement_pathway": "public.wow_v17_forward_evidence_settlements",
    "predeclared_protocol": {
        "min_prospective_events": 50,
        "evaluation_window_days": 45,
        "max_brier_ci_upper": 0.0,
        "max_log_loss_ci_upper": 0.0,
        "max_ece_deterioration": 0.015,
        "max_abs_calibration_bias": 0.065,
        "max_feature_missing_rate": 0.02,
        "bootstrap_resamples": 500,
    },
    "production_shadow_activated": False,
    "promotion_authorized": False,
    "can_execute": False,
    "probability_publishable": False,
}


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


def verify_frozen_artifact_binding(
    *,
    artifact_bytes: bytes,
    expected_artifact_sha256: str,
    calibrator_bytes: bytes,
    expected_calibrator_sha256: str,
    corpus_sha256: str,
    expected_corpus_sha256: str,
) -> dict[str, Any]:
    """Verify immutable artifact bytes, calibrator bytes, and corpus SHA-256 binding."""
    blockers: list[str] = []
    if not isinstance(artifact_bytes, (bytes, bytearray)) or len(artifact_bytes) == 0:
        blockers.append("ARTIFACT_BYTES_MISSING")
        actual_art_sha = ""
    else:
        actual_art_sha = sha256(bytes(artifact_bytes)).hexdigest()
        if actual_art_sha != expected_artifact_sha256:
            blockers.append("ARTIFACT_SHA256_MISMATCH")

    if not isinstance(calibrator_bytes, (bytes, bytearray)) or len(calibrator_bytes) == 0:
        blockers.append("CALIBRATOR_BYTES_MISSING")
        actual_cal_sha = ""
    else:
        actual_cal_sha = sha256(bytes(calibrator_bytes)).hexdigest()
        if actual_cal_sha != expected_calibrator_sha256:
            blockers.append("CALIBRATOR_SHA256_MISMATCH")

    if not corpus_sha256 or corpus_sha256 != expected_corpus_sha256:
        blockers.append("CORPUS_BINDING_MISMATCH")

    out = {
        "schema_version": SCHEMA_VERSION,
        "binding_verified": not blockers,
        "artifact_sha256": actual_art_sha or None,
        "calibrator_sha256": actual_cal_sha or None,
        "corpus_sha256": corpus_sha256 or None,
        "blockers": sorted(set(blockers)),
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["binding_receipt_sha256"] = _digest(out)
    return out


def evaluate_prospective_paired_shadow(
    paired_records: Sequence[Mapping[str, Any]],
    *,
    spec: Mapping[str, Any] = NCAAF_FROZEN_CHALLENGER_SPEC,
    seed: int = 17,
) -> dict[str, Any]:
    """Evaluate authentic prospective paired incumbent/challenger shadow records.

    Fail-closed invariants:
    - Rejects any record whose ``evidence_origin != 'AUTHENTIC_PROSPECTIVE_CAPTURE'``
      (never treats historical reconstruction/replay as prospective shadow).
    - Requires identical ``event_id`` and ``information_cutoff_utc`` for incumbent & challenger.
    - Enforces ``captured_at_utc < information_cutoff_utc <= event_start_time_utc``.
    - Evaluates calibration ECE deterioration alongside Brier & log-loss 95% event-cluster CIs.
    - Monitors feature availability rate against predeclared ``max_feature_missing_rate``.
    """
    protocol = dict(spec.get("predeclared_protocol") or {})
    min_events = int(protocol.get("min_prospective_events", 50))
    max_ece_det = float(protocol.get("max_ece_deterioration", 0.015))
    max_abs_bias = float(protocol.get("max_abs_calibration_bias", 0.065))
    max_missing_rate = float(protocol.get("max_feature_missing_rate", 0.02))
    resamples = int(protocol.get("bootstrap_resamples", 500))

    blockers: list[str] = []
    rejected_historical = 0
    cutoff_mismatches = 0
    post_cutoff_leaks = 0
    missing_feature_rows = 0
    valid_rows: list[dict[str, Any]] = []

    for rec in paired_records:
        if not isinstance(rec, Mapping):
            blockers.append("PROSPECTIVE_RECORD_SHAPE_INVALID")
            continue
        origin = str(rec.get("evidence_origin") or "").strip().upper()
        if origin != "AUTHENTIC_PROSPECTIVE_CAPTURE":
            rejected_historical += 1
            continue
        if rec.get("incumbent_cutoff_utc") != rec.get("challenger_cutoff_utc"):
            cutoff_mismatches += 1
            continue
        cap = _parse_utc(rec.get("captured_at_utc"))
        cutoff = _parse_utc(rec.get("incumbent_cutoff_utc"))
        ev_start = _parse_utc(rec.get("event_start_time_utc"))
        if cap is None or cutoff is None or ev_start is None or cap >= cutoff or cutoff > ev_start:
            post_cutoff_leaks += 1
            continue
        if rec.get("features_complete") is False:
            missing_feature_rows += 1
            continue
        pi, pc, y = rec.get("incumbent_probability"), rec.get("challenger_probability"), rec.get("target")
        if (
            isinstance(y, bool) or y not in (0, 1)
            or isinstance(pi, bool) or isinstance(pc, bool)
            or not isinstance(pi, (int, float)) or not isinstance(pc, (int, float))
            or not (0.0 < float(pi) < 1.0) or not (0.0 < float(pc) < 1.0)
            or not isfinite(float(pi)) or not isfinite(float(pc))
        ):
            blockers.append("PROSPECTIVE_PROBABILITY_OR_TARGET_INVALID")
            continue
        eid = str(rec.get("event_id") or "").strip()
        if not eid:
            blockers.append("PROSPECTIVE_EVENT_ID_MISSING")
            continue
        valid_rows.append({"event_id": eid, "pi": float(pi), "pc": float(pc), "y": int(y)})

    if rejected_historical > 0:
        blockers.append("HISTORICAL_REPLAY_REJECTED_AS_PROSPECTIVE")
    if cutoff_mismatches > 0:
        blockers.append("INCUMBENT_CHALLENGER_CUTOFF_MISMATCH")
    if post_cutoff_leaks > 0:
        blockers.append("PROSPECTIVE_POST_CUTOFF_LEAKAGE")

    total_checked = len(valid_rows) + missing_feature_rows
    missing_rate = (missing_feature_rows / total_checked) if total_checked > 0 else 0.0
    if total_checked > 0 and missing_rate > max_missing_rate:
        blockers.append("PROSPECTIVE_FEATURE_AVAILABILITY_BELOW_THRESHOLD")

    distinct_events = sorted({r["event_id"] for r in valid_rows})
    if len(distinct_events) < min_events:
        blockers.append("PROSPECTIVE_EVENT_FLOOR_NOT_MET")
        out = {
            "schema_version": SCHEMA_VERSION,
            "milestone": "PACKAGE_C_NCAAF_PROSPECTIVE_VALIDATION",
            "sport": spec.get("sport"),
            "challenger_artifact_id": spec.get("challenger_artifact_id"),
            "calibrator_id": spec.get("calibrator_id"),
            "deployed_incumbent_version": spec.get("deployed_incumbent_version"),
            "disposition": "PROSPECTIVE_SHADOW_PENDING_EVENTS" if not [b for b in blockers if b != "PROSPECTIVE_EVENT_FLOOR_NOT_MET"] else "PROSPECTIVE_HOLD_VIOLATION",
            "distinct_prospective_events": len(distinct_events),
            "min_prospective_events": min_events,
            "rejected_historical_records": rejected_historical,
            "feature_missing_rate": missing_rate,
            "blockers": sorted(set(blockers)),
            "production_shadow_activated": False,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        out["prospective_receipt_sha256"] = _digest(out)
        return out

    inc_m = _core_metrics([r["pi"] for r in valid_rows], [r["y"] for r in valid_rows])
    cha_m = _core_metrics([r["pc"] for r in valid_rows], [r["y"] for r in valid_rows])
    ece_deterioration = cha_m["ece"] - inc_m["ece"]

    by_ev: dict[str, list[tuple[float, float, int]]] = {}
    for r in valid_rows:
        by_ev.setdefault(r["event_id"], []).append((r["pi"], r["pc"], r["y"]))
    rng = np.random.default_rng(seed)
    n_ev = len(distinct_events)
    db = np.empty(resamples, dtype=float)
    dll = np.empty(resamples, dtype=float)
    for b in range(resamples):
        idxs = rng.integers(0, n_ev, size=n_ev)
        sbi = sbc = slli = sllc = 0.0
        cnt = 0
        for idx in idxs:
            for pi, pc, y in by_ev[distinct_events[int(idx)]]:
                sbi += (pi - y) ** 2
                sbc += (pc - y) ** 2
                slli += -(y * log(pi) + (1 - y) * log(1.0 - pi))
                sllc += -(y * log(pc) + (1 - y) * log(1.0 - pc))
                cnt += 1
        db[b] = (sbc - sbi) / cnt
        dll[b] = (sllc - slli) / cnt

    b_ci = [float(np.quantile(db, 0.025)), float(np.quantile(db, 0.975))]
    l_ci = [float(np.quantile(dll, 0.025)), float(np.quantile(dll, 0.975))]

    if b_ci[1] >= float(protocol.get("max_brier_ci_upper", 0.0)):
        blockers.append("PROSPECTIVE_BRIER_CI_NOT_IMPROVED")
    if l_ci[1] >= float(protocol.get("max_log_loss_ci_upper", 0.0)):
        blockers.append("PROSPECTIVE_LOG_LOSS_CI_NOT_IMPROVED")
    if ece_deterioration > max_ece_det:
        blockers.append("PROSPECTIVE_CALIBRATION_ECE_DETERIORATION_EXCEEDED")
    if abs(cha_m["calibration_bias"]) > max_abs_bias:
        blockers.append("PROSPECTIVE_CALIBRATION_BIAS_EXCEEDED")

    blockers = sorted(set(blockers))
    disposition = "PROSPECTIVE_ACCEPTED_FOR_OWNER_REVIEW" if not blockers else "PROSPECTIVE_HOLD_OR_REJECT"
    out = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "PACKAGE_C_NCAAF_PROSPECTIVE_VALIDATION",
        "sport": spec.get("sport"),
        "challenger_artifact_id": spec.get("challenger_artifact_id"),
        "calibrator_id": spec.get("calibrator_id"),
        "deployed_incumbent_version": spec.get("deployed_incumbent_version"),
        "disposition": disposition,
        "distinct_prospective_events": len(distinct_events),
        "min_prospective_events": min_events,
        "incumbent_metrics": inc_m,
        "challenger_metrics": cha_m,
        "delta_brier": cha_m["brier"] - inc_m["brier"],
        "delta_brier_ci_95": b_ci,
        "delta_log_loss": cha_m["log_loss"] - inc_m["log_loss"],
        "delta_log_loss_ci_95": l_ci,
        "ece_deterioration": ece_deterioration,
        "feature_missing_rate": missing_rate,
        "rejected_historical_records": rejected_historical,
        "blockers": blockers,
        "production_shadow_activated": False,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["prospective_receipt_sha256"] = _digest(out)
    return out


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS",
    "NCAAF_FROZEN_CHALLENGER_SPEC",
    "PROBABILITY_PUBLISHABLE",
    "PROMOTION_AUTHORIZED",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "evaluate_prospective_paired_shadow",
    "verify_frozen_artifact_binding",
]
