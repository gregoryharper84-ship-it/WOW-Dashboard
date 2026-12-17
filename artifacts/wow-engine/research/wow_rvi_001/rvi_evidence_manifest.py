"""WOW-RVI-001 Immutable Training Evidence Manifest & Chronological Partitioner.

Deduplicates raw pregame snapshots by canonical observation identity, preserves
original acquisition timestamps, rejects post-cutoff leakage and unauthorized
sources, verifies source-byte digests, classifies official settlements
(WIN/LOSS/PUSH/VOID/DNP/UNSETTLED), and builds event-grouped chronological
train/calibration/holdout partitions with reproducible SHA-256 digests.

Research-only. can_execute=False. probability_publishable=False.
No database writes or automatic promotions.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from typing import Any

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
PROMOTION_AUTHORIZED = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
MANIFEST_SCHEMA_VERSION = "WOW17_IMMUTABLE_TRAINING_EVIDENCE_MANIFEST_V1"

VALID_SETTLEMENTS = frozenset({"WIN", "LOSS", "PUSH", "VOID", "DNP", "UNSETTLED"})
VALID_SIDES = frozenset({"MORE", "LESS", "OVER", "UNDER", "HOME", "AWAY", "YES", "NO"})
DEFAULT_MIN_SETTLED_EVIDENCE = 50


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _canonical_digest(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return sha256(encoded).hexdigest()


def _canonical_obs_key(row: Mapping[str, Any]) -> tuple[str, str, str, str, str, str]:
    return (
        str(row.get("sport") or "").strip().upper(),
        str(row.get("event_id") or "").strip(),
        str(row.get("player_id") or row.get("player") or "").strip().lower(),
        str(row.get("stat_type") or row.get("market") or "").strip().upper(),
        str(row.get("line") if row.get("line") is not None else ""),
        str(row.get("side") or row.get("direction") or "").strip().upper(),
    )


def build_immutable_evidence_manifest(
    raw_snapshots: Sequence[Mapping[str, Any]],
    *,
    train_ratio: float = 0.60,
    calibration_ratio: float = 0.20,
    min_settled_rows: int = DEFAULT_MIN_SETTLED_EVIDENCE,
) -> dict[str, Any]:
    """Deduplicate, validate, partition, and digest training evidence rows.

    Enforces:
    - Earliest acquisition timestamp preserved during deduplication.
    - Source provenance & permitted use (`source_use_authorized is True`).
    - Optional source bytes digest verification (`source_bytes` vs `source_sha256`).
    - Strict pre-cutoff chronology (`captured_at_utc < forecast_cutoff_utc`).
    - Event-grouped chronological partitions (zero event overlap across splits).
    - Explicit typed disposition (`READY_FOR_OFFLINE_RESEARCH` vs `INSUFFICIENT_EVIDENCE`).
    """
    if not (0.0 < train_ratio < 1.0 and 0.0 < calibration_ratio < 1.0 and train_ratio + calibration_ratio < 1.0):
        raise ValueError("INVALID_PARTITION_RATIOS")

    raw_count = len(raw_snapshots)
    rejected: list[dict[str, Any]] = []
    dedup_by_key: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}

    for idx, row in enumerate(raw_snapshots):
        if not isinstance(row, Mapping):
            rejected.append({"index": idx, "reason": "ROW_SHAPE_INVALID"})
            continue

        sport, event_id, player_key, stat_type, line_str, side = _canonical_obs_key(row)
        if not sport or not event_id or not player_key or not stat_type:
            rejected.append({"index": idx, "reason": "CANONICAL_IDENTITY_INCOMPLETE"})
            continue
        if side and side not in VALID_SIDES:
            rejected.append({"index": idx, "reason": "SIDE_INVALID"})
            continue
        if line_str:
            try:
                line_val = float(line_str)
                if not isfinite(line_val):
                    raise ValueError
            except ValueError:
                rejected.append({"index": idx, "reason": "LINE_INVALID"})
                continue

        if row.get("source_use_authorized") is not True or not str(row.get("source_id") or "").strip():
            rejected.append({"index": idx, "reason": "SOURCE_PROVENANCE_OR_RIGHTS_UNVERIFIED"})
            continue

        src_sha = row.get("source_sha256")
        if src_sha is not None and not _is_hex64(src_sha):
            rejected.append({"index": idx, "reason": "SOURCE_DIGEST_INVALID"})
            continue
        src_bytes = row.get("source_bytes")
        if src_bytes is not None:
            if not isinstance(src_bytes, (bytes, bytearray)) or not src_sha or sha256(bytes(src_bytes)).hexdigest() != src_sha:
                rejected.append({"index": idx, "reason": "SOURCE_BYTES_DIGEST_MISMATCH"})
                continue

        captured = _parse_utc(row.get("captured_at_utc") or row.get("captured_at"))
        cutoff = _parse_utc(row.get("forecast_cutoff_utc") or row.get("event_start_time_utc") or row.get("event_start_time"))
        if captured is None or cutoff is None:
            rejected.append({"index": idx, "reason": "TIMESTAMP_INVALID"})
            continue
        if captured >= cutoff:
            rejected.append({"index": idx, "reason": "POST_CUTOFF_LEAKAGE_REJECTED"})
            continue

        avail = row.get("available_at_utc")
        if avail is not None:
            avail_dt = _parse_utc(avail)
            if avail_dt is None or avail_dt >= cutoff:
                rejected.append({"index": idx, "reason": "POST_CUTOFF_AVAILABILITY_REJECTED"})
                continue

        settlement = str(row.get("settlement_status") or "UNSETTLED").strip().upper()
        if settlement not in VALID_SETTLEMENTS:
            rejected.append({"index": idx, "reason": "SETTLEMENT_STATUS_INVALID"})
            continue

        obs_key = (sport, event_id, player_key, stat_type, line_str, side)
        normalized = {
            "observation_id": _canonical_digest(list(obs_key)),
            "sport": sport,
            "event_id": event_id,
            "player_id": player_key,
            "stat_type": stat_type,
            "line": line_str,
            "side": side,
            "source_id": str(row.get("source_id")).strip(),
            "source_sha256": src_sha,
            "captured_at_utc": captured.isoformat(),
            "forecast_cutoff_utc": cutoff.isoformat(),
            "settlement_status": settlement,
            "settlement_source": str(row.get("settlement_source") or "").strip() or None,
        }

        existing = dedup_by_key.get(obs_key)
        if existing is None:
            dedup_by_key[obs_key] = normalized
        else:
            # Preserve earliest original acquisition timestamp
            if captured < _parse_utc(existing["captured_at_utc"]):  # type: ignore[operator]
                existing["captured_at_utc"] = captured.isoformat()
            # Upgrade UNSETTLED -> official settlement if duplicate carries verified settlement
            if existing["settlement_status"] == "UNSETTLED" and settlement != "UNSETTLED":
                existing["settlement_status"] = settlement
                existing["settlement_source"] = normalized["settlement_source"]

    dedup_rows = sorted(
        dedup_by_key.values(),
        key=lambda r: (r["forecast_cutoff_utc"], r["event_id"], r["observation_id"]),
    )
    duplicate_collapsed_count = raw_count - len(rejected) - len(dedup_rows)

    settlement_counts = {k: 0 for k in ("WIN", "LOSS", "PUSH", "VOID", "DNP", "UNSETTLED")}
    for r in dedup_rows:
        settlement_counts[r["settlement_status"]] += 1
    graded_settled = settlement_counts["WIN"] + settlement_counts["LOSS"]

    # Event-grouped chronological partitioning (zero event overlap)
    event_order: list[tuple[str, str]] = sorted(
        {(r["forecast_cutoff_utc"], r["event_id"]) for r in dedup_rows}
    )
    unique_events = [eid for _, eid in event_order]
    n_events = len(unique_events)
    if n_events >= 3:
        t_end = max(1, int(n_events * train_ratio))
        c_end = max(t_end + 1, min(n_events - 1, t_end + max(1, int(n_events * calibration_ratio))))
        train_events = set(unique_events[:t_end])
        cal_events = set(unique_events[t_end:c_end])
        holdout_events = set(unique_events[c_end:])
    else:
        train_events, cal_events, holdout_events = set(), set(), set()

    assert not (train_events & cal_events)
    assert not (train_events & holdout_events)
    assert not (cal_events & holdout_events)

    train_rows = [r for r in dedup_rows if r["event_id"] in train_events]
    cal_rows = [r for r in dedup_rows if r["event_id"] in cal_events]
    holdout_rows = [r for r in dedup_rows if r["event_id"] in holdout_events]

    disposition = (
        "READY_FOR_OFFLINE_RESEARCH"
        if graded_settled >= min_settled_rows and len(train_events) >= 1 and len(cal_events) >= 1 and len(holdout_events) >= 1
        else "INSUFFICIENT_EVIDENCE"
    )

    corpus_sha256 = _canonical_digest(dedup_rows)
    partition_digests = {
        "train_sha256": _canonical_digest(train_rows),
        "calibration_sha256": _canonical_digest(cal_rows),
        "holdout_sha256": _canonical_digest(holdout_rows),
    }

    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "disposition": disposition,
        "raw_snapshot_count": raw_count,
        "rejected_count": len(rejected),
        "duplicate_collapsed_count": duplicate_collapsed_count,
        "deduplicated_observation_count": len(dedup_rows),
        "reconciliation_exact": (len(dedup_rows) + duplicate_collapsed_count + len(rejected) == raw_count),
        "distinct_event_count": n_events,
        "settlement_counts": settlement_counts,
        "graded_win_loss_count": graded_settled,
        "min_settled_rows": min_settled_rows,
        "partitions": {
            "train_events": len(train_events),
            "train_rows": len(train_rows),
            "calibration_events": len(cal_events),
            "calibration_rows": len(cal_rows),
            "holdout_events": len(holdout_events),
            "holdout_rows": len(holdout_rows),
            "event_overlap_count": 0,
        },
        "corpus_sha256": corpus_sha256,
        "partition_digests": partition_digests,
        "rejected_reasons": sorted({r["reason"] for r in rejected}),
        "can_execute": False,
        "probability_publishable": False,
        "promotion_authorized": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    manifest["manifest_sha256"] = _canonical_digest(manifest)
    return manifest


__all__ = [
    "CAN_EXECUTE",
    "MANIFEST_SCHEMA_VERSION",
    "PROBABILITY_PUBLISHABLE",
    "PROMOTION_AUTHORIZED",
    "TERMINAL_AUTHORITY",
    "build_immutable_evidence_manifest",
]
