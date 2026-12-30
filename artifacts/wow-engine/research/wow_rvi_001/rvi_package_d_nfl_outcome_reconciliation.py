"""WOW V17 Package D — Deterministic NFL Operational Outcome Reconciliation (Chunk 3).

Deterministically reconciles NFL prop and team-event predictions against official
settlement records starting from same-snapshot exact-thesis candidates (e.g. the
1,719 previously identified same-snapshot exact-thesis NFL candidates).

Fail-closed invariants:
- Preserves original settlement references verbatim (``settlement_id``,
  ``settlement_source``, ``settlement_sha256``, ``settled_at_utc``).
- Rejects identity conflicts (mismatched event_id, player_id/team_id, market_family,
  line, direction, or snapshot_sha256).
- Rejects ambiguous provenance (missing/unknown settlement source, missing settlement
  digest, or multiple conflicting settlements for the same thesis key).
- Deduplicates exact duplicate prediction/outcome rows so outcomes are NEVER duplicated.
- NEVER automatically admits operational reconciled records into calibration
  (``admitted_to_calibration=False``, ``can_execute=False``, ``probability_publishable=False``).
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
AUTOMATIC_CALIBRATION_ADMISSION = False
AUTOMATIC_PROMOTION = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_D_NFL_OPERATIONAL_RECONCILIATION_V1"

VALID_OUTCOMES = frozenset({"WIN", "LOSS", "PUSH", "VOID", "DNP"})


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


def _norm(value: Any) -> str:
    return str(value or "").strip().upper()


def _is_sha256_hex(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    token = value.strip().lower()
    return len(token) == 64 and all(ch in "0123456789abcdef" for ch in token)


def _finite_line_str(line_val: Any) -> str:
    if line_val is None:
        return ""
    if isinstance(line_val, bool):
        raise ValueError("LINE_BOOL_INVALID")
    val = float(line_val)
    if not isfinite(val):
        raise ValueError("LINE_NON_FINITE")
    return f"{val:.4f}"


def _thesis_key(row: Mapping[str, Any]) -> tuple[str, str, str, str, str, str]:
    line_str = _finite_line_str(row.get("line"))
    return (
        _norm(row.get("event_id")),
        _norm(row.get("participant_id") or row.get("player_id") or row.get("team_id")),
        _norm(row.get("market_family")),
        _norm(row.get("direction")),
        line_str,
        str(row.get("snapshot_sha256") or "").strip().lower(),
    )


def reconcile_nfl_operational_outcomes(
    candidate_predictions: Sequence[Mapping[str, Any]],
    official_settlements: Sequence[Mapping[str, Any]],
    *,
    trusted_settlement_sources: Sequence[str] = ("NFLVERSE_OFFICIAL", "ESPN_OFFICIAL_BOXSCORE", "SPORTRADAR_OFFICIAL"),
) -> dict[str, Any]:
    """Deterministically reconcile NFL same-snapshot exact-thesis candidates with official settlements.

    Fail-closed invariants:
    - Settlements are indexed WITH mandatory valid 64-hex ``snapshot_sha256`` so cross-snapshot
      matches can never pass.
    - Candidates MUST carry valid 64-hex ``snapshot_sha256`` AND matching ``expected_snapshot_sha256``.
    - Lines must be finite non-boolean numeric values (or None for moneyline/winner markets).
    - Chronology is mandatory: ``event_start_time_utc`` must be valid UTC, ``settled_at_utc > event_start_time_utc``,
      and any ``captured_at_utc`` / ``predicted_at_utc`` must be strictly before ``event_start_time_utc``.
    - Conflicting settlement reference metadata (outcome, settlement_id, settlement_source,
      settlement_sha256, settled_at_utc, snapshot_sha256) is rejected fail-closed.
    """
    trusted_sources = {_norm(s) for s in trusted_settlement_sources if str(s or "").strip()}

    # Index settlements by (event_id, participant_id, market_family, direction, line, snapshot_sha256)
    settlement_index: dict[tuple[str, str, str, str, str, str], list[Mapping[str, Any]]] = {}
    for stl in official_settlements:
        if not isinstance(stl, Mapping):
            continue
        stl_snap = str(stl.get("snapshot_sha256") or "").strip().lower()
        if not _is_sha256_hex(stl_snap):
            continue
        try:
            line_str = _finite_line_str(stl.get("line"))
        except (TypeError, ValueError):
            continue
        skey = (
            _norm(stl.get("event_id")),
            _norm(stl.get("participant_id") or stl.get("player_id") or stl.get("team_id")),
            _norm(stl.get("market_family")),
            _norm(stl.get("direction")),
            line_str,
            stl_snap,
        )
        settlement_index.setdefault(skey, []).append(stl)

    reconciled: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen_reconciliation_keys: dict[str, dict[str, Any]] = {}
    duplicate_suppressed = 0
    identity_conflicts = 0
    ambiguous_provenance = 0
    unmatched = 0

    for idx, pred in enumerate(candidate_predictions):
        if not isinstance(pred, Mapping):
            rejected.append({"index": idx, "reason": "NFL_PREDICTION_SHAPE_INVALID"})
            continue

        sport = _norm(pred.get("sport") or "NFL")
        if sport != "NFL":
            identity_conflicts += 1
            rejected.append({"index": idx, "prediction_id": pred.get("prediction_id"), "reason": "NFL_IDENTITY_CONFLICT_NON_NFL_SPORT"})
            continue

        pred_id = str(pred.get("prediction_id") or "").strip()
        snap_sha = str(pred.get("snapshot_sha256") or "").strip().lower()
        if not pred_id or not _is_sha256_hex(snap_sha):
            ambiguous_provenance += 1
            rejected.append({"index": idx, "prediction_id": pred_id or None, "reason": "NFL_AMBIGUOUS_PROVENANCE_SNAPSHOT_MISSING"})
            continue

        expected_snap = str(pred.get("expected_snapshot_sha256") or "").strip().lower()
        if not _is_sha256_hex(expected_snap):
            ambiguous_provenance += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_AMBIGUOUS_PROVENANCE_EXPECTED_SNAPSHOT_MISSING"})
            continue
        if expected_snap != snap_sha:
            identity_conflicts += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_IDENTITY_CONFLICT_SNAPSHOT_MISMATCH"})
            continue

        ev_start = _parse_utc(pred.get("event_start_time_utc"))
        if ev_start is None:
            ambiguous_provenance += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_CHRONOLOGY_EVENT_START_MISSING"})
            continue
        cap_raw = pred.get("captured_at_utc") or pred.get("predicted_at_utc")
        if cap_raw is not None:
            cap_dt = _parse_utc(cap_raw)
            if cap_dt is None or not (cap_dt < ev_start):
                ambiguous_provenance += 1
                rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_CHRONOLOGY_PREDICTION_NOT_PREGAME"})
                continue

        try:
            tkey = _thesis_key(pred)
        except (TypeError, ValueError):
            identity_conflicts += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_IDENTITY_CONFLICT_INVALID_LINE"})
            continue

        ev_id, part_id, mkt, direction, line_str, _ = tkey
        if not ev_id or not part_id or not mkt or not direction:
            identity_conflicts += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_IDENTITY_CONFLICT_INCOMPLETE_KEY"})
            continue

        skey = (ev_id, part_id, mkt, direction, line_str, snap_sha)
        matches = settlement_index.get(skey, [])
        if not matches:
            unmatched += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_SETTLEMENT_UNMATCHED"})
            continue

        # Validate provenance, chronology, and full settlement reference metadata agreement
        valid_matches: list[Mapping[str, Any]] = []
        provenance_bad = False
        for m in matches:
            src = _norm(m.get("settlement_source"))
            stl_id = str(m.get("settlement_id") or "").strip()
            stl_sha = str(m.get("settlement_sha256") or "").strip().lower()
            stl_snap = str(m.get("snapshot_sha256") or "").strip().lower()
            outcome = _norm(m.get("outcome"))
            settled_dt = _parse_utc(m.get("settled_at_utc"))
            if (
                src not in trusted_sources
                or not stl_id
                or not _is_sha256_hex(stl_sha)
                or stl_snap != snap_sha
                or outcome not in VALID_OUTCOMES
                or settled_dt is None
                or settled_dt <= ev_start
            ):
                provenance_bad = True
                continue
            valid_matches.append(m)

        if provenance_bad and not valid_matches:
            ambiguous_provenance += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_AMBIGUOUS_PROVENANCE"})
            continue

        distinct_metadata = {
            (
                _norm(m.get("outcome")),
                str(m.get("settlement_id") or "").strip(),
                _norm(m.get("settlement_source")),
                str(m.get("settlement_sha256") or "").strip().lower(),
                _parse_utc(m.get("settled_at_utc")),
                str(m.get("snapshot_sha256") or "").strip().lower(),
            )
            for m in valid_matches
        }
        if len(distinct_metadata) > 1 or provenance_bad:
            ambiguous_provenance += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_AMBIGUOUS_CONFLICTING_SETTLEMENTS"})
            continue

        stl = valid_matches[0]
        rec_key = _digest({"thesis_key": tkey, "settlement_id": str(stl["settlement_id"]).strip()})
        record = {
            "reconciliation_key": rec_key,
            "prediction_id": pred_id,
            "sport": "NFL",
            "event_id": ev_id,
            "participant_id": part_id,
            "market_family": mkt,
            "direction": direction,
            "line": pred.get("line"),
            "snapshot_sha256": snap_sha,
            "outcome": _norm(stl["outcome"]),
            "original_settlement_reference": {
                "settlement_id": str(stl["settlement_id"]).strip(),
                "settlement_source": _norm(stl["settlement_source"]),
                "settlement_sha256": str(stl["settlement_sha256"]).strip().lower(),
                "settled_at_utc": str(stl["settled_at_utc"]),
            },
            "operational_reconciliation_only": True,
            "admitted_to_calibration": False,
            "calibration_admission_requires_owner_gate": True,
            "can_execute": False,
            "probability_publishable": False,
        }

        if rec_key in seen_reconciliation_keys:
            if seen_reconciliation_keys[rec_key]["outcome"] == record["outcome"]:
                duplicate_suppressed += 1
                continue
            identity_conflicts += 1
            rejected.append({"index": idx, "prediction_id": pred_id, "reason": "NFL_IDENTITY_CONFLICT_DUPLICATE_OUTCOME_MISMATCH"})
            continue

        seen_reconciliation_keys[rec_key] = record
        reconciled.append(record)

    summary = {
        "schema_version": SCHEMA_VERSION,
        "sport": "NFL",
        "candidates_inspected": len(candidate_predictions),
        "reconciled_count": len(reconciled),
        "rejected_count": len(rejected),
        "duplicate_suppressed_count": duplicate_suppressed,
        "identity_conflict_count": identity_conflicts,
        "ambiguous_provenance_count": ambiguous_provenance,
        "unmatched_count": unmatched,
        "admitted_to_calibration_count": 0,
        "automatic_calibration_admission": False,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "reconciled_records": reconciled,
        "rejected_records": rejected,
    }
    summary["reconciliation_receipt_sha256"] = _digest({
        k: v for k, v in summary.items() if k not in ("reconciled_records", "rejected_records")
    })
    return summary


__all__ = [
    "AUTOMATIC_CALIBRATION_ADMISSION",
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "PROBABILITY_PUBLISHABLE",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "VALID_OUTCOMES",
    "reconcile_nfl_operational_outcomes",
]
