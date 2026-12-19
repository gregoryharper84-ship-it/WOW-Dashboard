"""Deterministic, read-only reconciler for NFL prop background predictions vs certification cohort.

Assigns every background prediction row exactly one typed disposition so that
``rows_in == sum(dispositions.values())`` holds both per prop and overall.
Reuses the canonical predicates from ``v17.prop_priority_lifecycle_runtime`` rather
than duplicating eligibility or thesis-identity logic.

This module is strictly read-only evidence/observability (Class B): it never
writes to the database, never alters certification counting, never publishes
probabilities, and never enables execution (``can_execute=False``).
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
from typing import Any, Iterable, Mapping, Sequence

from v17.prop_priority_lifecycle_runtime import (
    FORWARD_EVIDENCE_KIND,
    OUTCOME_CHUNK_SIZE,
    PROVIDER,
    _aware,
    _paginate,
    _thesis_key,
)

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
NFL_SPORT = "NFL"
NFL_CORE_PROP_STATS: tuple[str, ...] = (
    "ANYTIME_TD",
    "PASSING_YARDS",
    "RECEIVING_YARDS",
    "RUSHING_YARDS",
)

# Typed mutually exclusive dispositions.
IN_CERTIFICATION_COHORT_SETTLED = "IN_CERTIFICATION_COHORT_SETTLED"
IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE = "IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE"
IN_CERTIFICATION_COHORT_UNSETTLED = "IN_CERTIFICATION_COHORT_UNSETTLED"
EXCLUDED_PMF_RECORD = "EXCLUDED_PMF_RECORD"
EXCLUDED_WRONG_PROVIDER = "EXCLUDED_WRONG_PROVIDER"
EXCLUDED_MISSING_IDENTITY_OR_SNAPSHOT = "EXCLUDED_MISSING_IDENTITY_OR_SNAPSHOT"
EXCLUDED_MISSING_TIMESTAMPS = "EXCLUDED_MISSING_TIMESTAMPS"
EXCLUDED_SCORED_AFTER_START = "EXCLUDED_SCORED_AFTER_START"
EXCLUDED_NOT_IMMUTABLE_PREGAME = "EXCLUDED_NOT_IMMUTABLE_PREGAME"
EXCLUDED_UNKNOWN_SOURCE_KIND = "EXCLUDED_UNKNOWN_SOURCE_KIND"
EXCLUDED_DIRECTION_TWIN = "EXCLUDED_DIRECTION_TWIN"
EXCLUDED_DUPLICATE_IDENTITY = "EXCLUDED_DUPLICATE_IDENTITY"
UNRECONCILED = "UNRECONCILED"

ALL_DISPOSITIONS: tuple[str, ...] = (
    IN_CERTIFICATION_COHORT_SETTLED,
    IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE,
    IN_CERTIFICATION_COHORT_UNSETTLED,
    EXCLUDED_PMF_RECORD,
    EXCLUDED_WRONG_PROVIDER,
    EXCLUDED_MISSING_IDENTITY_OR_SNAPSHOT,
    EXCLUDED_MISSING_TIMESTAMPS,
    EXCLUDED_SCORED_AFTER_START,
    EXCLUDED_NOT_IMMUTABLE_PREGAME,
    EXCLUDED_UNKNOWN_SOURCE_KIND,
    EXCLUDED_DIRECTION_TWIN,
    EXCLUDED_DUPLICATE_IDENTITY,
    UNRECONCILED,
)

PREDICTION_SELECT_FIELDS = (
    "prediction_id,event_id,event_start_time,model_timestamp,locked_at,player,"
    "sport,stat_type,line,direction,source_snapshot_id,evidence_source_kind,"
    "model_provider_identity,feature_schema_version,model_family,"
    "model_artifact_version,model_artifact_checksum,calibration_version"
)

OUTCOME_SELECT_FIELDS = "prediction_id,actual_stat,settlement_timestamp,void,push,hit"


def _is_pmf_record(row: Mapping[str, Any]) -> bool:
    if row.get("is_pmf") is True:
        return True
    direction = str(row.get("direction") or "").strip().upper()
    record_kind = str(row.get("record_kind") or "").strip().upper()
    stat_type = str(row.get("stat_type") or "").strip().upper()
    return direction == "PMF" or record_kind == "PMF" or stat_type.endswith("_PMF")


def _is_outcome_settled(outcome: Mapping[str, Any] | None) -> bool:
    if not outcome:
        return False
    return (
        outcome.get("actual_stat") is not None
        and outcome.get("settlement_timestamp") is not None
        and outcome.get("void") is not True
    )


def _is_outcome_certification_eligible(outcome: Mapping[str, Any] | None) -> bool:
    """Mirror build_independent_observations: exclude push=True, hit=None, void=True."""
    if not _is_outcome_settled(outcome):
        return False
    assert outcome is not None
    return outcome.get("push") is not True and outcome.get("hit") is not None


def _select_canonical_row(members: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Select one canonical row per thesis, matching prop_certification_runtime.

    MORE is the canonical side when both directions exist; within a direction
    the latest immutable pregame snapshot (by model_timestamp, prediction_id)
    is retained.
    """
    more = [r for r in members if str(r.get("direction") or "").strip().upper() == "MORE"]
    less = [r for r in members if str(r.get("direction") or "").strip().upper() == "LESS"]
    pool = more or less or list(members)
    return sorted(
        pool,
        key=lambda r: (str(r.get("model_timestamp") or ""), str(r.get("prediction_id") or "")),
    )[-1]


def _pre_eligibility_disposition(row: Mapping[str, Any]) -> str | None:
    """Return an exclusion disposition if row fails pre-cohort gates, else None."""
    if _is_pmf_record(row):
        return EXCLUDED_PMF_RECORD

    provider = row.get("model_provider_identity")
    if provider is not None and str(provider).strip() != PROVIDER:
        return EXCLUDED_WRONG_PROVIDER

    if not row.get("prediction_id") or not row.get("source_snapshot_id") or _thesis_key(row) is None:
        return EXCLUDED_MISSING_IDENTITY_OR_SNAPSHOT

    start = _aware(row.get("event_start_time"))
    model_ts = _aware(row.get("model_timestamp"))
    locked = _aware(row.get("locked_at"))
    if start is None or model_ts is None or locked is None:
        return EXCLUDED_MISSING_TIMESTAMPS
    if model_ts >= start or locked >= start:
        return EXCLUDED_SCORED_AFTER_START

    source_kind = row.get("evidence_source_kind")
    if source_kind is None or str(source_kind).strip() == "":
        return EXCLUDED_NOT_IMMUTABLE_PREGAME
    if str(source_kind).strip() != FORWARD_EVIDENCE_KIND:
        return EXCLUDED_UNKNOWN_SOURCE_KIND

    return None


def _summarize_counts(rows_in: int, counts: Mapping[str, int]) -> dict[str, Any]:
    ordered = {name: int(counts.get(name, 0)) for name in ALL_DISPOSITIONS if counts.get(name, 0) > 0}
    total = sum(ordered.values())
    settled = int(counts.get(IN_CERTIFICATION_COHORT_SETTLED, 0))
    settled_non_certifiable = int(counts.get(IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE, 0))
    unsettled = int(counts.get(IN_CERTIFICATION_COHORT_UNSETTLED, 0))
    return {
        "rows_in": rows_in,
        "rows_reconciled": total,
        "balanced": rows_in == total,
        "cohort_total_n": settled + settled_non_certifiable + unsettled,
        "cohort_settled_n": settled,
        "cohort_settled_non_certifiable_n": settled_non_certifiable,
        "cohort_forward_settled_n": settled + settled_non_certifiable,
        "cohort_unsettled_n": unsettled,
        "dispositions": ordered,
    }


def reconcile_nfl_prop_cohort(
    predictions: Iterable[Mapping[str, Any]],
    *,
    outcomes_by_prediction_id: Mapping[str, Mapping[str, Any]] | None = None,
    settled_prediction_ids: Iterable[str] | None = None,
    include_row_dispositions: bool = False,
) -> dict[str, Any]:
    """Assign every background prediction row exactly one typed disposition.

    Conservation invariant: ``rows_in == sum(dispositions.values())`` holds both
    per prop (``by_stat_type``) and overall (``overall``).
    """
    rows = [dict(row) for row in predictions]
    cert_settled_ids: set[str] = {str(pid) for pid in (settled_prediction_ids or ())}
    forward_settled_ids: set[str] = set(cert_settled_ids)
    if outcomes_by_prediction_id:
        for pid, outcome in outcomes_by_prediction_id.items():
            if _is_outcome_certification_eligible(outcome):
                cert_settled_ids.add(str(pid))
                forward_settled_ids.add(str(pid))
            elif _is_outcome_settled(outcome):
                forward_settled_ids.add(str(pid))

    row_dispositions: list[dict[str, Any]] = [{} for _ in rows]
    eligible_by_thesis: dict[tuple[str, str, str, str], list[tuple[int, dict[str, Any]]]] = defaultdict(list)

    for idx, row in enumerate(rows):
        excl = _pre_eligibility_disposition(row)
        if excl is not None:
            row_dispositions[idx] = {
                "prediction_id": row.get("prediction_id"),
                "stat_type": str(row.get("stat_type") or "UNKNOWN").strip().upper() or "UNKNOWN",
                "direction": row.get("direction"),
                "disposition": excl,
            }
            continue
        thesis = _thesis_key(row)
        if thesis is None:
            row_dispositions[idx] = {
                "prediction_id": row.get("prediction_id"),
                "stat_type": str(row.get("stat_type") or "UNKNOWN").strip().upper() or "UNKNOWN",
                "direction": row.get("direction"),
                "disposition": UNRECONCILED,
            }
            continue
        eligible_by_thesis[thesis].append((idx, row))

    for _thesis, indexed_members in eligible_by_thesis.items():
        members = [row for _, row in indexed_members]
        canonical = _select_canonical_row(members)
        canonical_idx = next(
            idx for idx, row in indexed_members
            if row is canonical
        )
        canonical_dir = str(canonical.get("direction") or "").strip().upper()
        thesis_cert_settled = any(
            str(row.get("prediction_id") or "") in cert_settled_ids for row in members
        )
        thesis_forward_settled = any(
            str(row.get("prediction_id") or "") in forward_settled_ids for row in members
        )

        for idx, row in indexed_members:
            stat_type = str(row.get("stat_type") or "UNKNOWN").strip().upper() or "UNKNOWN"
            if idx == canonical_idx:
                if thesis_cert_settled:
                    disposition = IN_CERTIFICATION_COHORT_SETTLED
                elif thesis_forward_settled:
                    disposition = IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE
                else:
                    disposition = IN_CERTIFICATION_COHORT_UNSETTLED
            else:
                row_dir = str(row.get("direction") or "").strip().upper()
                if canonical_dir and row_dir and row_dir != canonical_dir:
                    disposition = EXCLUDED_DIRECTION_TWIN
                else:
                    disposition = EXCLUDED_DUPLICATE_IDENTITY
            row_dispositions[idx] = {
                "prediction_id": row.get("prediction_id"),
                "stat_type": stat_type,
                "direction": row.get("direction"),
                "disposition": disposition,
            }

    # Safety net: guarantee every input row has a typed disposition.
    for idx, entry in enumerate(row_dispositions):
        if not entry or not entry.get("disposition"):
            row = rows[idx]
            row_dispositions[idx] = {
                "prediction_id": row.get("prediction_id"),
                "stat_type": str(row.get("stat_type") or "UNKNOWN").strip().upper() or "UNKNOWN",
                "direction": row.get("direction"),
                "disposition": UNRECONCILED,
            }

    overall_counts: Counter[str] = Counter()
    per_stat_counts: dict[str, Counter[str]] = defaultdict(Counter)
    per_stat_rows_in: Counter[str] = Counter()
    for entry in row_dispositions:
        stat = entry["stat_type"]
        disp = entry["disposition"]
        overall_counts[disp] += 1
        per_stat_counts[stat][disp] += 1
        per_stat_rows_in[stat] += 1

    by_stat_type = {
        stat: _summarize_counts(per_stat_rows_in[stat], per_stat_counts[stat])
        for stat in sorted(per_stat_rows_in)
    }
    overall = _summarize_counts(len(rows), overall_counts)
    all_balanced = overall["balanced"] and all(v["balanced"] for v in by_stat_type.values())

    result: dict[str, Any] = {
        "sport": NFL_SPORT,
        "provider": PROVIDER,
        "forward_evidence_kind": FORWARD_EVIDENCE_KIND,
        "overall": overall,
        "by_stat_type": by_stat_type,
        "conservation_balanced": all_balanced,
        "read_only": True,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "can_execute": CAN_EXECUTE,
    }
    if include_row_dispositions:
        result["row_dispositions"] = row_dispositions
    return result


def load_nfl_prop_reconciliation_inputs(
    db: Any,
    *,
    stat_types: Sequence[str] = NFL_CORE_PROP_STATS,
    since_utc: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Read-only loader for NFL prop predictions and certification-relevant outcome rows."""
    predictions: list[dict[str, Any]] = []
    since_iso = since_utc.astimezone(timezone.utc).isoformat() if since_utc is not None else None
    for stat_type in stat_types:
        stat = str(stat_type).strip().upper()

        def _build(stat: str = stat) -> Any:
            q = (
                db.table("wow_predictions")
                .select(PREDICTION_SELECT_FIELDS)
                .eq("sport", NFL_SPORT)
                .eq("stat_type", stat)
                .eq("model_provider_identity", PROVIDER)
            )
            if since_iso is not None:
                q = q.gte("model_timestamp", since_iso)
            return q

        predictions.extend(_paginate(_build))

    ids = [str(row["prediction_id"]) for row in predictions if row.get("prediction_id")]
    outcomes_by_prediction_id: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(ids), OUTCOME_CHUNK_SIZE):
        chunk = ids[offset:offset + OUTCOME_CHUNK_SIZE]
        rows = _paginate(
            lambda chunk=chunk: db.table("wow_outcomes")
            .select(OUTCOME_SELECT_FIELDS)
            .in_("prediction_id", chunk)
        )
        for row in rows:
            pid = row.get("prediction_id")
            if pid:
                outcomes_by_prediction_id[str(pid)] = dict(row)
    return predictions, outcomes_by_prediction_id


def run_nfl_prop_cohort_reconciliation(
    db: Any,
    *,
    stat_types: Sequence[str] = NFL_CORE_PROP_STATS,
    since_utc: datetime | None = None,
    include_row_dispositions: bool = False,
) -> dict[str, Any]:
    """Load persisted NFL prop rows read-only and return the reconciliation report."""
    predictions, outcomes_by_prediction_id = load_nfl_prop_reconciliation_inputs(
        db,
        stat_types=stat_types,
        since_utc=since_utc,
    )
    report = reconcile_nfl_prop_cohort(
        predictions,
        outcomes_by_prediction_id=outcomes_by_prediction_id,
        include_row_dispositions=include_row_dispositions,
    )
    report["window_since_utc"] = (
        since_utc.astimezone(timezone.utc).isoformat() if since_utc is not None else None
    )
    report["stat_types_queried"] = [str(s).strip().upper() for s in stat_types]
    return report


def _create_readonly_supabase_client() -> Any:
    from supabase import create_client

    url = os.environ["SUPABASE_URL"]
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ["SUPABASE_KEY"]
    return create_client(url, key)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only NFL prop background-vs-certification cohort reconciler.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Lookback window in days (ignored if --all-time is set; default: 7).",
    )
    parser.add_argument(
        "--all-time",
        action="store_true",
        help="Reconcile all persisted rows without a model_timestamp lower bound.",
    )
    parser.add_argument(
        "--stat-types",
        nargs="+",
        default=list(NFL_CORE_PROP_STATS),
        help="NFL prop stat types to reconcile.",
    )
    args = parser.parse_args(argv)
    since_utc = None if args.all_time else datetime.now(timezone.utc) - timedelta(days=args.days)
    db = _create_readonly_supabase_client()
    report = run_nfl_prop_cohort_reconciliation(
        db,
        stat_types=args.stat_types,
        since_utc=since_utc,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


__all__ = [
    "ALL_DISPOSITIONS",
    "CAN_EXECUTE",
    "EXCLUDED_DIRECTION_TWIN",
    "EXCLUDED_DUPLICATE_IDENTITY",
    "EXCLUDED_MISSING_IDENTITY_OR_SNAPSHOT",
    "EXCLUDED_MISSING_TIMESTAMPS",
    "EXCLUDED_NOT_IMMUTABLE_PREGAME",
    "EXCLUDED_PMF_RECORD",
    "EXCLUDED_SCORED_AFTER_START",
    "EXCLUDED_UNKNOWN_SOURCE_KIND",
    "EXCLUDED_WRONG_PROVIDER",
    "IN_CERTIFICATION_COHORT_SETTLED",
    "IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE",
    "IN_CERTIFICATION_COHORT_UNSETTLED",
    "NFL_CORE_PROP_STATS",
    "PROBABILITY_PUBLISHABLE",
    "UNRECONCILED",
    "load_nfl_prop_reconciliation_inputs",
    "main",
    "reconcile_nfl_prop_cohort",
    "run_nfl_prop_cohort_reconciliation",
]


if __name__ == "__main__":
    raise SystemExit(main())
