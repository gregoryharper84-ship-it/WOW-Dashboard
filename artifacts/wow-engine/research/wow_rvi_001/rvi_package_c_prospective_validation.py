"""WOW V17 Package C/D — NCAAF Prospective Validation Contract & Trusted Ledger Adapter (Chunk 2, P0).

Freezes the NCAAF challenger (NCAAF_CHA_fd6d1c07ff3e2eb2) and calibrator
(NCAAF_CAL_a2cdbc92395c5e01), enforces immutable artifact, calibrator & corpus
byte binding against the frozen spec, pairs captures and official settlements
through a trusted ledger adapter, enforces post-freeze start and 45-day
evaluation window, strict boolean feature completeness, event deduplication and
conflict rejection, and strictly rejects historical replay masquerading as
prospective shadow validation.

Research-only. Does NOT activate production shadow configuration or promote any model.
can_execute=False. probability_publishable=False. automatic_promotion=False.
promotion_authorized=False. DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=True.
terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
from math import isfinite, log
import secrets
from types import MappingProxyType
from typing import Any

import numpy as np

from research.wow_rvi_001.rvi_package_b_benchmark import _core_metrics

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
PROMOTION_AUTHORIZED = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_C_PROSPECTIVE_VALIDATION_V3"

TRUSTED_CAPTURE_PATHWAY = "public.wow_v17_forward_evidence_captures"
TRUSTED_SETTLEMENT_PATHWAY = "public.wow_v17_forward_evidence_settlements"

# Process-local HMAC key preventing callers from forging binding receipts or
# authenticated ledger bundles by recomputing unkeyed SHA-256 digests on raw dicts.
_ATTESTATION_HMAC_KEY = secrets.token_bytes(32)


def _freeze_mapping(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return MappingProxyType({k: _freeze_mapping(v) for k, v in obj.items()})
    if isinstance(obj, list):
        return tuple(_freeze_mapping(v) for v in obj)
    return obj


def _hmac_sig(domain: str, payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hmac.new(_ATTESTATION_HMAC_KEY, domain.encode("utf-8") + b":" + canonical, sha256).hexdigest()


@dataclass(frozen=True)
class TrustedLedgerReader:
    """Authenticated read-only boundary over immutable forward-evidence tables."""

    capture_pathway: str
    settlement_pathway: str
    read_incumbent_captures: Callable[[], Sequence[Mapping[str, Any]]]
    read_challenger_captures: Callable[[], Sequence[Mapping[str, Any]]]
    read_official_settlements: Callable[[], Sequence[Mapping[str, Any]]]
    reader_authority: str = "SUPABASE_READ_ONLY_LEDGER"


NCAAF_FROZEN_CHALLENGER_SPEC: Mapping[str, Any] = _freeze_mapping({
    "sport": "NCAAF",
    "market_family": "OUTRIGHT_WINNER",
    "model_family": "NCAAF_RESULT_FORM_LOGIT_V1_OPP_CHALLENGER",
    "challenger_artifact_id": "NCAAF_CHA_fd6d1c07ff3e2eb2",
    "challenger_artifact_sha256": "41fb97771809a90d03dac44792bddae503c82c71940c502ea5cc94c85f1a7d5f",
    "calibrator_id": "NCAAF_CAL_a2cdbc92395c5e01",
    "calibrator_sha256": "a2cdbc92395c5e01a5740a5af937a1e36453125e56f3a49c697c1894f6356631",
    "calibrator_method": "IDENTITY_RAW_PROBABILITY_V1",
    "deployed_incumbent_version": "NCAAF_RESULT_FORM_LOGIT_V1_60df3006e7113030_95b9969e143c",
    "deployed_incumbent_checksum": "2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b",
    "freeze_timestamp_utc": "2026-12-17T00:00:00+00:00",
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
    "prospective_capture_pathway": TRUSTED_CAPTURE_PATHWAY,
    "prospective_settlement_pathway": TRUSTED_SETTLEMENT_PATHWAY,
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
})


def _to_plain(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, tuple):
        return [_to_plain(v) for v in obj]
    return obj


def _spec_digest(spec: Mapping[str, Any]) -> str:
    return _digest(_to_plain(spec))


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _is_sha256_hex(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    token = value.strip().lower()
    return len(token) == 64 and all(ch in "0123456789abcdef" for ch in token)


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
    corpus_bytes: bytes | None = None,
    corpus_sha256: str | None = None,
    expected_corpus_sha256: str | None = None,
    spec: Mapping[str, Any] = NCAAF_FROZEN_CHALLENGER_SPEC,
) -> dict[str, Any]:
    """Verify immutable artifact bytes, calibrator bytes, and corpus bytes against frozen spec.

    Fail-closed invariants:
    - Frozen ``spec`` MUST declare valid 64-hex ``challenger_artifact_sha256``,
      ``calibrator_sha256``, and ``historical_corpus_sha256`` (mandatory digests).
    - Recomputes SHA-256 over actual artifact_bytes, calibrator_bytes, and corpus_bytes.
    - Signs the binding receipt with a keyed attestation MAC bound to the frozen spec digest
      so callers cannot forge or override receipts by recomputing unkeyed SHA-256.
    """
    blockers: list[str] = []

    if not _is_sha256_hex(expected_artifact_sha256):
        blockers.append("EXPECTED_ARTIFACT_SHA256_INVALID")
    if not _is_sha256_hex(expected_calibrator_sha256):
        blockers.append("EXPECTED_CALIBRATOR_SHA256_INVALID")

    spec_art_sha = spec.get("challenger_artifact_sha256")
    if not _is_sha256_hex(spec_art_sha):
        blockers.append("SPEC_CHALLENGER_DIGEST_MISSING")
    elif str(expected_artifact_sha256).strip().lower() != str(spec_art_sha).strip().lower():
        blockers.append("ARTIFACT_SPEC_SHA256_MISMATCH")

    spec_cal_sha = spec.get("calibrator_sha256")
    if not _is_sha256_hex(spec_cal_sha):
        blockers.append("SPEC_CALIBRATOR_DIGEST_MISSING")
    elif str(expected_calibrator_sha256).strip().lower() != str(spec_cal_sha).strip().lower():
        blockers.append("CALIBRATOR_SPEC_SHA256_MISMATCH")

    if not isinstance(artifact_bytes, (bytes, bytearray)) or len(artifact_bytes) == 0:
        blockers.append("ARTIFACT_BYTES_MISSING")
        actual_art_sha = ""
    else:
        actual_art_sha = sha256(bytes(artifact_bytes)).hexdigest()
        if actual_art_sha != str(expected_artifact_sha256 or "").strip().lower():
            blockers.append("ARTIFACT_SHA256_MISMATCH")
        if _is_sha256_hex(spec_art_sha) and actual_art_sha != str(spec_art_sha).strip().lower():
            blockers.append("ARTIFACT_SPEC_SHA256_MISMATCH")

    if not isinstance(calibrator_bytes, (bytes, bytearray)) or len(calibrator_bytes) == 0:
        blockers.append("CALIBRATOR_BYTES_MISSING")
        actual_cal_sha = ""
    else:
        actual_cal_sha = sha256(bytes(calibrator_bytes)).hexdigest()
        if actual_cal_sha != str(expected_calibrator_sha256 or "").strip().lower():
            blockers.append("CALIBRATOR_SHA256_MISMATCH")
        if _is_sha256_hex(spec_cal_sha) and actual_cal_sha != str(spec_cal_sha).strip().lower():
            blockers.append("CALIBRATOR_SPEC_SHA256_MISMATCH")

    spec_corpus_sha = str(spec.get("historical_corpus_sha256") or "").strip().lower()
    if not _is_sha256_hex(spec_corpus_sha):
        blockers.append("SPEC_CORPUS_DIGEST_MISSING")
    target_corpus_sha = str(expected_corpus_sha256 or spec_corpus_sha).strip().lower()
    if not _is_sha256_hex(target_corpus_sha):
        blockers.append("EXPECTED_CORPUS_SHA256_INVALID")
    if spec_corpus_sha and target_corpus_sha != spec_corpus_sha:
        blockers.append("CORPUS_SPEC_MISMATCH")

    if not isinstance(corpus_bytes, (bytes, bytearray)) or len(corpus_bytes) == 0:
        blockers.append("CORPUS_BYTES_MISSING")
        actual_corpus_sha = ""
    else:
        actual_corpus_sha = sha256(bytes(corpus_bytes)).hexdigest()
        if actual_corpus_sha != target_corpus_sha:
            blockers.append("CORPUS_BINDING_MISMATCH")
        if corpus_sha256 is not None and actual_corpus_sha != str(corpus_sha256).strip().lower():
            blockers.append("CORPUS_BINDING_MISMATCH")

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "binding_verified": not blockers,
        "spec_sha256": _spec_digest(spec),
        "challenger_artifact_id": spec.get("challenger_artifact_id"),
        "calibrator_id": spec.get("calibrator_id"),
        "deployed_incumbent_version": spec.get("deployed_incumbent_version"),
        "deployed_incumbent_checksum": spec.get("deployed_incumbent_checksum"),
        "artifact_sha256": actual_art_sha or None,
        "calibrator_sha256": actual_cal_sha or None,
        "corpus_sha256": actual_corpus_sha or None,
        "spec_historical_corpus_sha256": spec_corpus_sha or None,
        "blockers": sorted(set(blockers)),
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["binding_receipt_sha256"] = _digest(out)
    out["binding_attestation_hmac"] = _hmac_sig("BINDING_RECEIPT", out)
    return out


def _verify_binding_receipt(
    binding_receipt: Mapping[str, Any] | None,
    spec: Mapping[str, Any],
) -> list[str]:
    if not isinstance(binding_receipt, Mapping):
        return ["VERIFIED_ARTIFACT_BINDING_REQUIRED"]
    blockers: list[str] = []
    if binding_receipt.get("binding_verified") is not True:
        blockers.append("VERIFIED_ARTIFACT_BINDING_REQUIRED")
    claimed_mac = binding_receipt.get("binding_attestation_hmac")
    without_mac = {k: v for k, v in binding_receipt.items() if k != "binding_attestation_hmac"}
    if not _is_sha256_hex(claimed_mac) or not hmac.compare_digest(
        _hmac_sig("BINDING_RECEIPT", without_mac), str(claimed_mac).strip().lower()
    ):
        blockers.append("BINDING_RECEIPT_ATTESTATION_INVALID")
    claimed_sig = without_mac.get("binding_receipt_sha256")
    unsigned = {k: v for k, v in without_mac.items() if k != "binding_receipt_sha256"}
    if not _is_sha256_hex(claimed_sig) or _digest(unsigned) != str(claimed_sig).strip().lower():
        blockers.append("BINDING_RECEIPT_TAMPERED")
    if binding_receipt.get("spec_sha256") != _spec_digest(spec):
        blockers.append("BINDING_RECEIPT_SPEC_MISMATCH")
    if binding_receipt.get("challenger_artifact_id") != spec.get("challenger_artifact_id"):
        blockers.append("BINDING_RECEIPT_SPEC_MISMATCH")
    if binding_receipt.get("calibrator_id") != spec.get("calibrator_id"):
        blockers.append("BINDING_RECEIPT_SPEC_MISMATCH")
    if binding_receipt.get("deployed_incumbent_version") != spec.get("deployed_incumbent_version"):
        blockers.append("BINDING_RECEIPT_SPEC_MISMATCH")
    spec_art = str(spec.get("challenger_artifact_sha256") or "").strip().lower()
    spec_cal = str(spec.get("calibrator_sha256") or "").strip().lower()
    if not _is_sha256_hex(spec_art) or str(binding_receipt.get("artifact_sha256") or "").strip().lower() != spec_art:
        blockers.append("BINDING_RECEIPT_CHALLENGER_DIGEST_MISMATCH")
    if not _is_sha256_hex(spec_cal) or str(binding_receipt.get("calibrator_sha256") or "").strip().lower() != spec_cal:
        blockers.append("BINDING_RECEIPT_CALIBRATOR_DIGEST_MISMATCH")
    spec_corpus = str(spec.get("historical_corpus_sha256") or "").strip().lower()
    if not _is_sha256_hex(spec_corpus) or str(binding_receipt.get("corpus_sha256") or "").strip().lower() != spec_corpus:
        blockers.append("BINDING_RECEIPT_CORPUS_MISMATCH")
    return sorted(set(blockers))


def read_prospective_paired_records_from_trusted_ledger(
    reader: TrustedLedgerReader,
    *,
    binding_receipt: Mapping[str, Any],
    spec: Mapping[str, Any] = NCAAF_FROZEN_CHALLENGER_SPEC,
) -> dict[str, Any]:
    """Authenticate and read prospective captures/settlements from a TrustedLedgerReader boundary."""
    if not isinstance(reader, TrustedLedgerReader):
        out = {
            "schema_version": SCHEMA_VERSION,
            "adapter_status": "ADAPTER_HOLD",
            "paired_count": 0,
            "paired_records": [],
            "blockers": ["TRUSTED_LEDGER_READER_REQUIRED"],
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        out["adapter_receipt_sha256"] = _digest({k: v for k, v in out.items() if k != "paired_records"})
        return out

    expected_capture_pathway = str(spec.get("prospective_capture_pathway") or TRUSTED_CAPTURE_PATHWAY)
    expected_settlement_pathway = str(spec.get("prospective_settlement_pathway") or TRUSTED_SETTLEMENT_PATHWAY)
    pathway_blockers: list[str] = []
    if reader.capture_pathway != expected_capture_pathway:
        pathway_blockers.append("UNTRUSTED_LEDGER_READER_CAPTURE_PATHWAY")
    if reader.settlement_pathway != expected_settlement_pathway:
        pathway_blockers.append("UNTRUSTED_LEDGER_READER_SETTLEMENT_PATHWAY")
    if pathway_blockers:
        out = {
            "schema_version": SCHEMA_VERSION,
            "adapter_status": "ADAPTER_HOLD",
            "paired_count": 0,
            "paired_records": [],
            "blockers": sorted(set(pathway_blockers)),
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        out["adapter_receipt_sha256"] = _digest({k: v for k, v in out.items() if k != "paired_records"})
        return out

    return _build_authenticated_paired_records(
        incumbent_captures=reader.read_incumbent_captures(),
        challenger_captures=reader.read_challenger_captures(),
        official_settlements=reader.read_official_settlements(),
        binding_receipt=binding_receipt,
        spec=spec,
        reader_authority=reader.reader_authority,
    )


def build_prospective_paired_records_from_ledger(
    *,
    incumbent_captures: Sequence[Mapping[str, Any]],
    challenger_captures: Sequence[Mapping[str, Any]],
    official_settlements: Sequence[Mapping[str, Any]],
    binding_receipt: Mapping[str, Any],
    spec: Mapping[str, Any] = NCAAF_FROZEN_CHALLENGER_SPEC,
) -> dict[str, Any]:
    """Fail-closed compatibility entry point: raw caller-asserted mappings cannot mint ledger attestation."""
    out = {
        "schema_version": SCHEMA_VERSION,
        "adapter_status": "ADAPTER_HOLD",
        "paired_count": 0,
        "paired_records": [],
        "blockers": ["TRUSTED_LEDGER_READER_REQUIRED"],
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["adapter_receipt_sha256"] = _digest({k: v for k, v in out.items() if k != "paired_records"})
    return out


def _build_authenticated_paired_records(
    *,
    incumbent_captures: Sequence[Mapping[str, Any]],
    challenger_captures: Sequence[Mapping[str, Any]],
    official_settlements: Sequence[Mapping[str, Any]],
    binding_receipt: Mapping[str, Any],
    spec: Mapping[str, Any],
    reader_authority: str,
) -> dict[str, Any]:
    blockers = _verify_binding_receipt(binding_receipt, spec)
    expected_capture_pathway = str(spec.get("prospective_capture_pathway") or TRUSTED_CAPTURE_PATHWAY)
    expected_settlement_pathway = str(spec.get("prospective_settlement_pathway") or TRUSTED_SETTLEMENT_PATHWAY)

    inc_by_event: dict[str, Mapping[str, Any]] = {}
    cha_by_event: dict[str, Mapping[str, Any]] = {}
    set_by_event: dict[str, Mapping[str, Any]] = {}

    for row in incumbent_captures:
        if str(row.get("source_pathway") or "") != expected_capture_pathway:
            blockers.append("UNTRUSTED_INCUMBENT_CAPTURE_PATHWAY")
            continue
        if row.get("historical_reconstruction") is True:
            blockers.append("HISTORICAL_REPLAY_REJECTED_AS_PROSPECTIVE")
            continue
        eid = str(row.get("event_id") or "").strip()
        if not eid:
            blockers.append("PROSPECTIVE_EVENT_ID_MISSING")
            continue
        if eid in inc_by_event:
            blockers.append("DUPLICATE_INCUMBENT_CAPTURE_FOR_EVENT")
            continue
        inc_by_event[eid] = row

    for row in challenger_captures:
        if str(row.get("source_pathway") or "") != expected_capture_pathway:
            blockers.append("UNTRUSTED_CHALLENGER_CAPTURE_PATHWAY")
            continue
        if row.get("historical_reconstruction") is True:
            blockers.append("HISTORICAL_REPLAY_REJECTED_AS_PROSPECTIVE")
            continue
        eid = str(row.get("event_id") or "").strip()
        if not eid:
            blockers.append("PROSPECTIVE_EVENT_ID_MISSING")
            continue
        if eid in cha_by_event:
            blockers.append("DUPLICATE_CHALLENGER_CAPTURE_FOR_EVENT")
            continue
        cha_by_event[eid] = row

    for row in official_settlements:
        if str(row.get("source_pathway") or "") != expected_settlement_pathway:
            blockers.append("UNTRUSTED_SETTLEMENT_PATHWAY")
            continue
        eid = str(row.get("event_id") or "").strip()
        if not eid:
            blockers.append("PROSPECTIVE_EVENT_ID_MISSING")
            continue
        if eid in set_by_event:
            blockers.append("DUPLICATE_SETTLEMENT_FOR_EVENT")
            continue
        set_by_event[eid] = row

    paired_records: list[dict[str, Any]] = []
    for eid in sorted(set(inc_by_event) & set(cha_by_event) & set(set_by_event)):
        inc = inc_by_event[eid]
        cha = cha_by_event[eid]
        stl = set_by_event[eid]
        rec = {
            "event_id": eid,
            "incumbent_event_id": str(inc.get("event_id") or "").strip(),
            "challenger_event_id": str(cha.get("event_id") or "").strip(),
            "settlement_event_id": str(stl.get("event_id") or "").strip(),
            "incumbent_capture_id": str(inc.get("capture_id") or "").strip(),
            "challenger_capture_id": str(cha.get("capture_id") or "").strip(),
            "incumbent_artifact_version": str(inc.get("artifact_version") or "").strip(),
            "incumbent_artifact_digest": str(inc.get("artifact_digest") or "").strip().lower(),
            "challenger_artifact_id": str(cha.get("artifact_id") or "").strip(),
            "challenger_artifact_digest": str(cha.get("artifact_digest") or "").strip().lower(),
            "official_settlement_id": str(stl.get("settlement_id") or "").strip(),
            "official_settled_at_utc": stl.get("settled_at_utc"),
            "evidence_origin": "AUTHENTIC_PROSPECTIVE_CAPTURE",
            "ledger_source_attested": True,
            "reader_authority": reader_authority,
            "captured_at_utc": inc.get("captured_at_utc") if inc.get("captured_at_utc") == cha.get("captured_at_utc") else cha.get("captured_at_utc"),
            "incumbent_captured_at_utc": inc.get("captured_at_utc"),
            "challenger_captured_at_utc": cha.get("captured_at_utc"),
            "incumbent_cutoff_utc": inc.get("information_cutoff_utc"),
            "challenger_cutoff_utc": cha.get("information_cutoff_utc"),
            "event_start_time_utc": stl.get("event_start_time_utc") or inc.get("event_start_time_utc"),
            "incumbent_probability": inc.get("probability"),
            "challenger_probability": cha.get("probability"),
            "target": stl.get("target"),
            "features_complete": cha.get("features_complete"),
        }
        rec["ledger_record_attestation_hmac"] = _hmac_sig("LEDGER_PAIRED_RECORD", rec)
        paired_records.append(rec)

    out = {
        "schema_version": SCHEMA_VERSION,
        "adapter_status": "PAIRED_READY" if not blockers else "ADAPTER_HOLD",
        "reader_authority": reader_authority,
        "paired_count": len(paired_records),
        "paired_records": paired_records,
        "blockers": sorted(set(blockers)),
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["adapter_receipt_sha256"] = _digest({k: v for k, v in out.items() if k != "paired_records"})
    return out


def evaluate_prospective_paired_shadow(
    paired_records: Sequence[Mapping[str, Any]],
    *,
    binding_receipt: Mapping[str, Any] | None = None,
    spec: Mapping[str, Any] = NCAAF_FROZEN_CHALLENGER_SPEC,
    seed: int = 17,
) -> dict[str, Any]:
    """Evaluate authentic prospective paired incumbent/challenger shadow records.

    Fail-closed invariants:
    - Uses immutable frozen ``spec`` protocol without acceptance-time protocol/freeze overrides.
    - Requires a keyed, untampered ``binding_receipt`` bound to ``spec`` (including mandatory
      challenger_artifact_sha256, calibrator_sha256, and historical_corpus_sha256).
    - Requires every paired record to carry a valid keyed ``ledger_record_attestation_hmac``
      minted by ``read_prospective_paired_records_from_trusted_ledger`` (caller-asserted
      ``ledger_source_attested=True`` on raw mappings is rejected).
    """
    protocol = dict(spec.get("predeclared_protocol") or {})
    min_events = int(protocol.get("min_prospective_events", 50))
    eval_window_days = int(protocol.get("evaluation_window_days", 45))
    max_ece_det = float(protocol.get("max_ece_deterioration", 0.015))
    max_abs_bias = float(protocol.get("max_abs_calibration_bias", 0.065))
    max_missing_rate = float(protocol.get("max_feature_missing_rate", 0.02))
    resamples = int(protocol.get("bootstrap_resamples", 500))

    blockers: list[str] = _verify_binding_receipt(binding_receipt, spec)
    freeze_dt = _parse_utc(spec.get("freeze_timestamp_utc"))
    if freeze_dt is None:
        blockers.append("FREEZE_TIMESTAMP_INVALID_OR_MISSING")
    window_end_dt = (freeze_dt + timedelta(days=eval_window_days)) if freeze_dt is not None else None

    expected_cha_digest = str((binding_receipt or {}).get("artifact_sha256") or "").strip().lower()
    expected_inc_digest = str(spec.get("deployed_incumbent_checksum") or "").strip().lower()

    rejected_historical = 0
    cutoff_mismatches = 0
    post_cutoff_leaks = 0
    pre_freeze_rejected = 0
    window_exceeded = 0
    missing_feature_rows = 0
    duplicate_event_rows_deduped = 0
    conflicting_event_rows = 0
    seen_by_event: dict[str, dict[str, Any]] = {}
    valid_rows: list[dict[str, Any]] = []

    for rec in paired_records:
        if not isinstance(rec, Mapping):
            blockers.append("PROSPECTIVE_RECORD_SHAPE_INVALID")
            continue
        origin = str(rec.get("evidence_origin") or "").strip().upper()
        if origin != "AUTHENTIC_PROSPECTIVE_CAPTURE":
            rejected_historical += 1
            continue
        claimed_rec_mac = rec.get("ledger_record_attestation_hmac")
        rec_without_mac = {k: v for k, v in rec.items() if k != "ledger_record_attestation_hmac"}
        if (
            rec.get("ledger_source_attested") is not True
            or not _is_sha256_hex(claimed_rec_mac)
            or not hmac.compare_digest(
                _hmac_sig("LEDGER_PAIRED_RECORD", rec_without_mac),
                str(claimed_rec_mac).strip().lower(),
            )
        ):
            blockers.append("UNATTESTED_PROSPECTIVE_SOURCE")
            continue

        eid = str(rec.get("event_id") or "").strip()
        inc_eid = str(rec.get("incumbent_event_id") or "").strip()
        cha_eid = str(rec.get("challenger_event_id") or "").strip()
        stl_eid = str(rec.get("settlement_event_id") or "").strip()
        if not eid or not inc_eid or not cha_eid or not stl_eid:
            blockers.append("PROSPECTIVE_EVENT_ID_MISSING")
            continue
        if not (eid == inc_eid == cha_eid == stl_eid):
            blockers.append("PROSPECTIVE_CROSS_EVENT_IDENTITY_MISMATCH")
            continue

        inc_cap_id = str(rec.get("incumbent_capture_id") or "").strip()
        cha_cap_id = str(rec.get("challenger_capture_id") or "").strip()
        if not inc_cap_id or not cha_cap_id or inc_cap_id == cha_cap_id:
            blockers.append("PROSPECTIVE_CAPTURE_ID_BINDING_INVALID")
            continue

        inc_dig = str(rec.get("incumbent_artifact_digest") or "").strip().lower()
        cha_dig = str(rec.get("challenger_artifact_digest") or "").strip().lower()
        if not _is_sha256_hex(inc_dig) or not _is_sha256_hex(cha_dig):
            blockers.append("PROSPECTIVE_ARTIFACT_DIGEST_MISSING")
            continue
        if expected_cha_digest and cha_dig != expected_cha_digest:
            blockers.append("PROSPECTIVE_CHALLENGER_DIGEST_MISMATCH")
            continue
        if expected_inc_digest and inc_dig != expected_inc_digest:
            blockers.append("PROSPECTIVE_INCUMBENT_DIGEST_MISMATCH")
            continue

        stl_id = str(rec.get("official_settlement_id") or "").strip()
        stl_at = _parse_utc(rec.get("official_settled_at_utc"))
        if not stl_id or stl_at is None:
            blockers.append("PROSPECTIVE_OFFICIAL_SETTLEMENT_UNBOUND")
            continue

        if rec.get("incumbent_cutoff_utc") != rec.get("challenger_cutoff_utc"):
            cutoff_mismatches += 1
            continue
        cap = _parse_utc(rec.get("captured_at_utc"))
        inc_cap_dt = _parse_utc(rec.get("incumbent_captured_at_utc") or rec.get("captured_at_utc"))
        cha_cap_dt = _parse_utc(rec.get("challenger_captured_at_utc") or rec.get("captured_at_utc"))
        cutoff = _parse_utc(rec.get("incumbent_cutoff_utc"))
        ev_start = _parse_utc(rec.get("event_start_time_utc"))
        if (
            cap is None
            or inc_cap_dt is None
            or cha_cap_dt is None
            or cutoff is None
            or ev_start is None
            or cap >= cutoff
            or inc_cap_dt >= cutoff
            or cha_cap_dt >= cutoff
            or cutoff > ev_start
        ):
            post_cutoff_leaks += 1
            continue
        if stl_at <= ev_start:
            blockers.append("PROSPECTIVE_SETTLEMENT_BEFORE_EVENT_START")
            continue

        if freeze_dt is not None:
            if cap < freeze_dt or inc_cap_dt < freeze_dt or cha_cap_dt < freeze_dt or ev_start < freeze_dt:
                pre_freeze_rejected += 1
                continue
        if window_end_dt is not None and ev_start > window_end_dt:
            window_exceeded += 1
            continue

        fc = rec.get("features_complete")
        if not isinstance(fc, bool):
            blockers.append("PROSPECTIVE_FEATURES_COMPLETE_NOT_STRICT_BOOL")
            continue
        if fc is False:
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

        row_obj = {
            "event_id": eid,
            "incumbent_capture_id": inc_cap_id,
            "challenger_capture_id": cha_cap_id,
            "official_settlement_id": stl_id,
            "pi": float(pi),
            "pc": float(pc),
            "y": int(y),
        }
        if eid in seen_by_event:
            if seen_by_event[eid] == row_obj:
                duplicate_event_rows_deduped += 1
                continue
            conflicting_event_rows += 1
            blockers.append("PROSPECTIVE_DUPLICATE_EVENT_CONFLICT")
            continue
        seen_by_event[eid] = row_obj
        valid_rows.append(row_obj)

    if rejected_historical > 0:
        blockers.append("HISTORICAL_REPLAY_REJECTED_AS_PROSPECTIVE")
    if cutoff_mismatches > 0:
        blockers.append("INCUMBENT_CHALLENGER_CUTOFF_MISMATCH")
    if post_cutoff_leaks > 0:
        blockers.append("PROSPECTIVE_POST_CUTOFF_LEAKAGE")
    if pre_freeze_rejected > 0:
        blockers.append("PRE_FREEZE_RECORD_REJECTED")
    if window_exceeded > 0:
        blockers.append("EVALUATION_WINDOW_EXCEEDED")

    total_checked = len(valid_rows) + missing_feature_rows
    missing_rate = (missing_feature_rows / total_checked) if total_checked > 0 else 0.0
    if total_checked > 0 and missing_rate > max_missing_rate:
        blockers.append("PROSPECTIVE_FEATURE_AVAILABILITY_BELOW_THRESHOLD")

    distinct_events = sorted({r["event_id"] for r in valid_rows})
    if len(distinct_events) < min_events:
        blockers.append("PROSPECTIVE_EVENT_FLOOR_NOT_MET")
        non_floor = [b for b in blockers if b != "PROSPECTIVE_EVENT_FLOOR_NOT_MET"]
        out = {
            "schema_version": SCHEMA_VERSION,
            "milestone": "PACKAGE_C_NCAAF_PROSPECTIVE_VALIDATION",
            "sport": spec.get("sport"),
            "challenger_artifact_id": spec.get("challenger_artifact_id"),
            "calibrator_id": spec.get("calibrator_id"),
            "deployed_incumbent_version": spec.get("deployed_incumbent_version"),
            "disposition": "PROSPECTIVE_SHADOW_PENDING_EVENTS" if not non_floor else "PROSPECTIVE_HOLD_VIOLATION",
            "distinct_prospective_events": len(distinct_events),
            "min_prospective_events": min_events,
            "rejected_historical_records": rejected_historical,
            "pre_freeze_rejected": pre_freeze_rejected,
            "window_exceeded": window_exceeded,
            "duplicate_event_rows_deduped": duplicate_event_rows_deduped,
            "conflicting_event_rows": conflicting_event_rows,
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
        "binding_receipt_sha256": (binding_receipt or {}).get("binding_receipt_sha256"),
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
        "pre_freeze_rejected": pre_freeze_rejected,
        "window_exceeded": window_exceeded,
        "duplicate_event_rows_deduped": duplicate_event_rows_deduped,
        "conflicting_event_rows": conflicting_event_rows,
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
    "TRUSTED_CAPTURE_PATHWAY",
    "TRUSTED_SETTLEMENT_PATHWAY",
    "TrustedLedgerReader",
    "build_prospective_paired_records_from_ledger",
    "evaluate_prospective_paired_shadow",
    "read_prospective_paired_records_from_trusted_ledger",
    "verify_frozen_artifact_binding",
]
