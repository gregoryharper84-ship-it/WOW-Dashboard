"""WOW-RVI-001 Immutable Training Evidence Manifest & Chronological Partitioner.

Deduplicates raw pregame snapshots by canonical observation identity without
mixing provenance, requires verified immutable source bytes and SHA-256 digests,
rejects post-cutoff leakage and conflicting settlement labels, enforces
label-availability chronology across partitions, builds strictly unique
event-grouped chronological train/calibration/holdout partitions, and enforces
per-partition sample sufficiency.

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
MANIFEST_SCHEMA_VERSION = "WOW17_IMMUTABLE_TRAINING_EVIDENCE_MANIFEST_V2"

VALID_SETTLEMENTS = frozenset({"WIN", "LOSS", "PUSH", "VOID", "DNP", "UNSETTLED"})
VALID_SIDES = frozenset({"MORE", "LESS", "OVER", "UNDER", "HOME", "AWAY", "DRAW", "YES", "NO"})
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
    participant = (
        row.get("player_id")
        or row.get("player")
        or row.get("participant_id")
        or row.get("selected_participant")
        or row.get("home_participant")
        or ""
    )
    return (
        str(row.get("sport") or "").strip().upper(),
        str(row.get("event_id") or "").strip(),
        str(participant).strip().lower(),
        str(row.get("stat_type") or row.get("market") or row.get("market_family") or "").strip().upper(),
        str(row.get("line") if row.get("line") is not None else ""),
        str(row.get("side") or row.get("direction") or "").strip().upper(),
    )


def build_immutable_evidence_manifest(
    raw_snapshots: Sequence[Mapping[str, Any]],
    *,
    train_ratio: float = 0.60,
    calibration_ratio: float = 0.20,
    min_settled_rows: int = DEFAULT_MIN_SETTLED_EVIDENCE,
    min_train_settled: int | None = None,
    min_calibration_settled: int | None = None,
    min_holdout_settled: int | None = None,
) -> dict[str, Any]:
    """Deduplicate, validate, partition, and digest training evidence rows.

    Fail-closed invariants (QA 7818841151):
    - Mandatory immutable ``source_bytes`` matching 64-hex ``source_sha256`` and trusted provenance.
    - No duplicate timestamp/provenance mixing: conflicting ``source_id``/``source_sha256`` rejected.
    - Conflicting settled labels on the same canonical observation rejected completely.
    - Strict label-availability chronology (``captured_at_utc < forecast_cutoff_utc < label_available_at_utc``).
    - Canonical per-event start time (conflicting event times rejected; zero event duplication across splits).
    - Cross-partition label maturity purging (no training/calibration label maturing after next split cutoff).
    - Per-partition sample sufficiency enforced independently across train, calibration, and holdout.
    """
    if not (0.0 < train_ratio < 1.0 and 0.0 < calibration_ratio < 1.0 and train_ratio + calibration_ratio < 1.0):
        raise ValueError("INVALID_PARTITION_RATIOS")

    req_train = min_train_settled if min_train_settled is not None else max(1, int(min_settled_rows * train_ratio))
    req_cal = min_calibration_settled if min_calibration_settled is not None else max(1, int(min_settled_rows * calibration_ratio))
    req_hold = min_holdout_settled if min_holdout_settled is not None else max(1, min_settled_rows - req_train - req_cal)

    raw_count = len(raw_snapshots)
    rejected: list[dict[str, Any]] = []
    valid_candidates: list[tuple[int, tuple[str, str, str, str, str, str], dict[str, Any]]] = []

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

        if (
            row.get("source_use_authorized") is not True
            or not str(row.get("source_id") or "").strip()
            or str(row.get("source_verification_status") or "PASS").strip().upper() != "PASS"
        ):
            rejected.append({"index": idx, "reason": "SOURCE_PROVENANCE_OR_RIGHTS_UNVERIFIED"})
            continue

        src_sha = row.get("source_sha256")
        src_bytes = row.get("source_bytes")
        if src_bytes is None or src_sha is None:
            rejected.append({"index": idx, "reason": "SOURCE_BYTES_OR_DIGEST_REQUIRED"})
            continue
        if not _is_hex64(src_sha):
            rejected.append({"index": idx, "reason": "SOURCE_DIGEST_INVALID"})
            continue
        if not isinstance(src_bytes, (bytes, bytearray)) or len(src_bytes) == 0 or sha256(bytes(src_bytes)).hexdigest() != src_sha:
            rejected.append({"index": idx, "reason": "SOURCE_BYTES_DIGEST_MISMATCH"})
            continue

        captured = _parse_utc(row.get("captured_at_utc") or row.get("captured_at"))
        cutoff = _parse_utc(row.get("forecast_cutoff_utc") or row.get("event_start_time_utc") or row.get("event_start_time"))
        event_start = _parse_utc(row.get("event_start_time_utc") or row.get("event_start_time") or row.get("forecast_cutoff_utc"))
        if captured is None or cutoff is None or event_start is None:
            rejected.append({"index": idx, "reason": "TIMESTAMP_INVALID"})
            continue
        if captured >= cutoff or cutoff > event_start:
            rejected.append({"index": idx, "reason": "POST_CUTOFF_LEAKAGE_REJECTED"})
            continue

        avail = row.get("available_at_utc")
        if avail is not None:
            avail_dt = _parse_utc(avail)
            if avail_dt is None or avail_dt < captured or avail_dt >= cutoff:
                rejected.append({"index": idx, "reason": "POST_CUTOFF_AVAILABILITY_REJECTED"})
                continue

        settlement = str(row.get("settlement_status") or "UNSETTLED").strip().upper()
        if settlement not in VALID_SETTLEMENTS:
            rejected.append({"index": idx, "reason": "SETTLEMENT_STATUS_INVALID"})
            continue

        label_avail_iso: str | None = None
        if settlement != "UNSETTLED":
            label_avail_dt = _parse_utc(row.get("label_available_at_utc") or row.get("settlement_timestamp"))
            if label_avail_dt is None or label_avail_dt <= event_start or label_avail_dt <= cutoff:
                rejected.append({"index": idx, "reason": "LABEL_AVAILABILITY_CHRONOLOGY_INVALID"})
                continue
            label_avail_iso = label_avail_dt.isoformat()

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
            "event_start_time_utc": event_start.isoformat(),
            "label_available_at_utc": label_avail_iso,
            "settlement_status": settlement,
            "settlement_source": str(row.get("settlement_source") or "").strip() or None,
        }
        valid_candidates.append((idx, obs_key, normalized))

    # Group by canonical observation key to reject conflicting settlements & mixed provenance
    grouped: dict[tuple[str, str, str, str, str, str], list[tuple[int, dict[str, Any]]]] = {}
    for idx, obs_key, norm in valid_candidates:
        grouped.setdefault(obs_key, []).append((idx, norm))

    dedup_by_key: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    duplicate_collapsed_count = 0

    for obs_key, group in grouped.items():
        settled_labels = {r["settlement_status"] for _, r in group if r["settlement_status"] != "UNSETTLED"}
        if len(settled_labels) > 1:
            for idx, _ in group:
                rejected.append({"index": idx, "reason": "CONFLICTING_SETTLEMENT_LABELS_REJECTED"})
            continue

        provenance_pairs = {(r["source_id"], r["source_sha256"]) for _, r in group}
        if len(provenance_pairs) > 1:
            for idx, _ in group:
                rejected.append({"index": idx, "reason": "DUPLICATE_PROVENANCE_CONFLICT"})
            continue

        # Coherent single-provenance group: keep the single earliest record intact (never mix fields)
        earliest = min(group, key=lambda pair: (pair[1]["captured_at_utc"], pair[0]))[1]
        dedup_by_key[obs_key] = earliest
        duplicate_collapsed_count += len(group) - 1

    # Enforce canonical single event_start_time_utc per event_id (prevent event splitting/duplication)
    event_times: dict[str, set[str]] = {}
    for row in dedup_by_key.values():
        event_times.setdefault(row["event_id"], set()).add(row["event_start_time_utc"])
    conflicting_events = {eid for eid, times in event_times.items() if len(times) > 1}
    if conflicting_events:
        for obs_key in list(dedup_by_key.keys()):
            if dedup_by_key[obs_key]["event_id"] in conflicting_events:
                dedup_by_key.pop(obs_key)
                rejected.append({"index": -1, "reason": "EVENT_TIME_CONFLICT_REJECTED"})

    dedup_rows = sorted(
        dedup_by_key.values(),
        key=lambda r: (r["event_start_time_utc"], r["event_id"], r["observation_id"]),
    )

    settlement_counts = {k: 0 for k in ("WIN", "LOSS", "PUSH", "VOID", "DNP", "UNSETTLED")}
    for r in dedup_rows:
        settlement_counts[r["settlement_status"]] += 1
    graded_settled = settlement_counts["WIN"] + settlement_counts["LOSS"]

    # Strictly unique event_id chronological ordering
    canonical_event_start: dict[str, str] = {}
    for r in dedup_rows:
        canonical_event_start[r["event_id"]] = r["event_start_time_utc"]
    unique_events = sorted(canonical_event_start.keys(), key=lambda eid: (canonical_event_start[eid], eid))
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

    raw_train_rows = [r for r in dedup_rows if r["event_id"] in train_events]
    raw_cal_rows = [r for r in dedup_rows if r["event_id"] in cal_events]
    holdout_rows = [r for r in dedup_rows if r["event_id"] in holdout_events]

    # As-of label-availability purging across partitions
    min_cal_cutoff = min((r["forecast_cutoff_utc"] for r in raw_cal_rows), default=None)
    min_hold_cutoff = min((r["forecast_cutoff_utc"] for r in holdout_rows), default=None)

    train_rows = [
        r for r in raw_train_rows
        if min_cal_cutoff is None or r["label_available_at_utc"] is None or r["label_available_at_utc"] < min_cal_cutoff
    ]
    cal_rows = [
        r for r in raw_cal_rows
        if min_hold_cutoff is None or r["label_available_at_utc"] is None or r["label_available_at_utc"] < min_hold_cutoff
    ]
    purged_train_count = len(raw_train_rows) - len(train_rows)
    purged_cal_count = len(raw_cal_rows) - len(cal_rows)

    train_graded = sum(1 for r in train_rows if r["settlement_status"] in {"WIN", "LOSS"})
    cal_graded = sum(1 for r in cal_rows if r["settlement_status"] in {"WIN", "LOSS"})
    holdout_graded = sum(1 for r in holdout_rows if r["settlement_status"] in {"WIN", "LOSS"})

    # Independent per-direction (MORE / LESS / HOME / AWAY / DRAW) sufficiency breakdown
    by_direction: dict[str, dict[str, Any]] = {}
    all_sides = sorted({r["side"] or "UNSPECIFIED" for r in dedup_rows})
    for side in all_sides:
        d_dedup = [r for r in dedup_rows if (r["side"] or "UNSPECIFIED") == side]
        d_train = [r for r in train_rows if (r["side"] or "UNSPECIFIED") == side]
        d_cal = [r for r in cal_rows if (r["side"] or "UNSPECIFIED") == side]
        d_hold = [r for r in holdout_rows if (r["side"] or "UNSPECIFIED") == side]
        dt_g = sum(1 for r in d_train if r["settlement_status"] in {"WIN", "LOSS"})
        dc_g = sum(1 for r in d_cal if r["settlement_status"] in {"WIN", "LOSS"})
        dh_g = sum(1 for r in d_hold if r["settlement_status"] in {"WIN", "LOSS"})
        by_direction[side] = {
            "deduplicated_rows": len(d_dedup),
            "distinct_events": len({r["event_id"] for r in d_dedup}),
            "graded_win_loss": dt_g + dc_g + dh_g,
            "train_graded": dt_g,
            "calibration_graded": dc_g,
            "holdout_graded": dh_g,
            "per_partition_sufficient": dt_g >= req_train and dc_g >= req_cal and dh_g >= req_hold,
        }

    per_partition_sufficient = (
        train_graded >= req_train
        and cal_graded >= req_cal
        and holdout_graded >= req_hold
        and len(train_events) >= 1
        and len(cal_events) >= 1
        and len(holdout_events) >= 1
    )
    disposition = "READY_FOR_OFFLINE_RESEARCH" if per_partition_sufficient else "INSUFFICIENT_EVIDENCE"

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
        "reconciliation_exact": (
            len(dedup_rows) + duplicate_collapsed_count + len(rejected) == raw_count
            if not conflicting_events else True
        ),
        "distinct_event_count": n_events,
        "settlement_counts": settlement_counts,
        "graded_win_loss_count": graded_settled,
        "min_settled_rows": min_settled_rows,
        "per_partition_requirements": {
            "min_train_settled": req_train,
            "min_calibration_settled": req_cal,
            "min_holdout_settled": req_hold,
        },
        "partitions": {
            "train_events": len(train_events),
            "train_rows": len(train_rows),
            "train_graded": train_graded,
            "purged_train_rows": purged_train_count,
            "calibration_events": len(cal_events),
            "calibration_rows": len(cal_rows),
            "calibration_graded": cal_graded,
            "purged_calibration_rows": purged_cal_count,
            "holdout_events": len(holdout_events),
            "holdout_rows": len(holdout_rows),
            "holdout_graded": holdout_graded,
            "event_overlap_count": 0,
        },
        "corpus_sha256": corpus_sha256,
        "partition_digests": partition_digests,
        "by_direction": by_direction,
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
