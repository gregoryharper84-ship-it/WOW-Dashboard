"""Focused tests for the read-only NFL prop cohort reconciler."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from v17.nfl_prop_cohort_reconciliation import (
    CAN_EXECUTE,
    EXCLUDED_DIRECTION_TWIN,
    EXCLUDED_DUPLICATE_IDENTITY,
    EXCLUDED_MISSING_IDENTITY_OR_SNAPSHOT,
    EXCLUDED_MISSING_TIMESTAMPS,
    EXCLUDED_NOT_IMMUTABLE_PREGAME,
    EXCLUDED_PMF_RECORD,
    EXCLUDED_SCORED_AFTER_START,
    EXCLUDED_UNKNOWN_SOURCE_KIND,
    EXCLUDED_WRONG_PROVIDER,
    IN_CERTIFICATION_COHORT_SETTLED,
    IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE,
    IN_CERTIFICATION_COHORT_UNSETTLED,
    PROBABILITY_PUBLISHABLE,
    reconcile_nfl_prop_cohort,
    run_nfl_prop_cohort_reconciliation,
)
from v17.prop_priority_lifecycle_runtime import FORWARD_EVIDENCE_KIND, PROVIDER

START = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)


def _row(
    prediction_id: str,
    *,
    stat_type: str = "RECEIVING_YARDS",
    player: str = "Ja'Marr Chase",
    event_id: str = "NFL:401671701",
    line: float = 84.5,
    direction: str = "MORE",
    evidence_source_kind: str | None = FORWARD_EVIDENCE_KIND,
    source_snapshot_id: str | None = "snap-001",
    model_timestamp: str | None = None,
    locked_at: str | None = None,
    event_start_time: str | None = None,
    model_provider_identity: str | None = PROVIDER,
    **extra: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "prediction_id": prediction_id,
        "sport": "NFL",
        "stat_type": stat_type,
        "player": player,
        "event_id": event_id,
        "line": line,
        "direction": direction,
        "evidence_source_kind": evidence_source_kind,
        "source_snapshot_id": source_snapshot_id,
        "model_timestamp": model_timestamp if model_timestamp is not None else (START - timedelta(hours=2)).isoformat(),
        "locked_at": locked_at if locked_at is not None else (START - timedelta(hours=2)).isoformat(),
        "event_start_time": event_start_time if event_start_time is not None else START.isoformat(),
        "model_provider_identity": model_provider_identity,
    }
    row.update(extra)
    return row


def _settled_outcome(
    prediction_id: str,
    *,
    void: bool = False,
    push: bool = False,
    hit: bool | None = True,
) -> dict[str, Any]:
    return {
        "prediction_id": prediction_id,
        "actual_stat": 95.0,
        "settlement_timestamp": (START + timedelta(hours=4)).isoformat(),
        "void": void,
        "push": push,
        "hit": hit,
    }


def test_direction_twins_and_settlement_reconcile_with_conservation():
    rows = [
        _row("p1", stat_type="ANYTIME_TD", direction="MORE", line=0.5),
        _row("p2", stat_type="ANYTIME_TD", direction="LESS", line=0.5),
        _row("p3", stat_type="RECEIVING_YARDS", direction="MORE", line=65.5),
        _row("p4", stat_type="RECEIVING_YARDS", direction="LESS", line=65.5),
    ]
    outcomes = {"p1": _settled_outcome("p1")}
    report = reconcile_nfl_prop_cohort(
        rows,
        outcomes_by_prediction_id=outcomes,
        include_row_dispositions=True,
    )

    assert report["can_execute"] is False
    assert report["probability_publishable"] is False
    assert report["read_only"] is True
    assert report["conservation_balanced"] is True
    assert report["overall"]["rows_in"] == 4
    assert report["overall"]["rows_reconciled"] == 4
    assert report["overall"]["cohort_total_n"] == 2
    assert report["overall"]["cohort_settled_n"] == 1
    assert report["overall"]["cohort_unsettled_n"] == 1
    assert report["overall"]["dispositions"] == {
        IN_CERTIFICATION_COHORT_SETTLED: 1,
        IN_CERTIFICATION_COHORT_UNSETTLED: 1,
        EXCLUDED_DIRECTION_TWIN: 2,
    }
    assert report["by_stat_type"]["ANYTIME_TD"]["balanced"] is True
    assert report["by_stat_type"]["RECEIVING_YARDS"]["balanced"] is True
    by_id = {r["prediction_id"]: r["disposition"] for r in report["row_dispositions"]}
    assert by_id == {
        "p1": IN_CERTIFICATION_COHORT_SETTLED,
        "p2": EXCLUDED_DIRECTION_TWIN,
        "p3": IN_CERTIFICATION_COHORT_UNSETTLED,
        "p4": EXCLUDED_DIRECTION_TWIN,
    }


def test_adversarial_duplicates_and_refreshed_snapshots_never_drop_rows():
    t1 = (START - timedelta(hours=3)).isoformat()
    t2 = (START - timedelta(hours=1)).isoformat()
    rows = [
        _row("p-old", direction="MORE", model_timestamp=t1, locked_at=t1),
        _row("p-new", direction="MORE", model_timestamp=t2, locked_at=t2),
        # Exact duplicate prediction_id row in input
        _row("p-new", direction="MORE", model_timestamp=t2, locked_at=t2),
        _row("p-less", direction="LESS", model_timestamp=t2, locked_at=t2),
    ]
    report = reconcile_nfl_prop_cohort(rows, include_row_dispositions=True)

    assert report["conservation_balanced"] is True
    assert report["overall"]["rows_in"] == 4
    assert report["overall"]["rows_reconciled"] == 4
    assert report["overall"]["cohort_total_n"] == 1
    assert report["overall"]["dispositions"] == {
        IN_CERTIFICATION_COHORT_UNSETTLED: 1,
        EXCLUDED_DIRECTION_TWIN: 1,
        EXCLUDED_DUPLICATE_IDENTITY: 2,
    }


def test_post_kickoff_and_timestamp_exclusions():
    after = (START + timedelta(minutes=1)).isoformat()
    at_start = START.isoformat()
    naive = "2026-12-01T16:00:00"
    rows = [
        _row("p-model-after", model_timestamp=after),
        _row("p-locked-at-start", locked_at=at_start),
        _row("p-naive-ts", model_timestamp=naive),
        _row("p-missing-locked", locked_at=""),
    ]
    report = reconcile_nfl_prop_cohort(rows, include_row_dispositions=True)

    assert report["conservation_balanced"] is True
    assert report["overall"]["cohort_total_n"] == 0
    assert report["overall"]["dispositions"] == {
        EXCLUDED_SCORED_AFTER_START: 2,
        EXCLUDED_MISSING_TIMESTAMPS: 2,
    }


def test_source_kind_pmf_provider_and_identity_exclusions():
    rows = [
        _row("p-null-source", evidence_source_kind=None),
        _row("p-empty-source", evidence_source_kind=""),
        _row("p-unknown-source", evidence_source_kind="RETROACTIVE_BACKFILL_V0"),
        _row("p-pmf-dir", direction="PMF"),
        _row("p-pmf-flag", is_pmf=True),
        _row("p-wrong-provider", model_provider_identity="LEGACY_PROVIDER"),
        _row("p-no-snapshot", source_snapshot_id=None),
        _row("p-voided", direction="MORE"),
    ]
    outcomes = {"p-voided": _settled_outcome("p-voided", void=True)}
    report = reconcile_nfl_prop_cohort(
        rows,
        outcomes_by_prediction_id=outcomes,
        include_row_dispositions=True,
    )

    assert report["conservation_balanced"] is True
    assert report["overall"]["rows_in"] == 8
    assert report["overall"]["rows_reconciled"] == 8
    assert report["overall"]["dispositions"] == {
        IN_CERTIFICATION_COHORT_UNSETTLED: 1,
        EXCLUDED_PMF_RECORD: 2,
        EXCLUDED_WRONG_PROVIDER: 1,
        EXCLUDED_MISSING_IDENTITY_OR_SNAPSHOT: 1,
        EXCLUDED_NOT_IMMUTABLE_PREGAME: 2,
        EXCLUDED_UNKNOWN_SOURCE_KIND: 1,
    }


class _ReadOnlyQuery:
    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = list(rows)
        self._start = 0
        self._end: int | None = None

    def select(self, _fields: str) -> _ReadOnlyQuery:
        return self

    def eq(self, col: str, val: Any) -> _ReadOnlyQuery:
        self._rows = [r for r in self._rows if r.get(col) == val]
        return self

    def gte(self, col: str, val: Any) -> _ReadOnlyQuery:
        self._rows = [r for r in self._rows if str(r.get(col) or "") >= str(val)]
        return self

    def in_(self, col: str, vals: list[Any]) -> _ReadOnlyQuery:
        allowed = set(vals)
        self._rows = [r for r in self._rows if r.get(col) in allowed]
        return self

    def range(self, start: int, end: int) -> _ReadOnlyQuery:
        self._start = start
        self._end = end
        return self

    def execute(self) -> Any:
        sliced = self._rows[self._start:(self._end + 1 if self._end is not None else None)]
        return type("Res", (), {"data": sliced})()

    def insert(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Reconciler must never write to the database")

    def upsert(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Reconciler must never write to the database")

    def update(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Reconciler must never write to the database")

    def delete(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Reconciler must never write to the database")


class _ReadOnlyDb:
    def __init__(self, tables: dict[str, list[dict[str, Any]]]):
        self.tables = tables

    def table(self, name: str) -> _ReadOnlyQuery:
        return _ReadOnlyQuery(self.tables.get(name, []))


def test_readonly_db_loader_filters_window_and_never_writes():
    old_ts = (START - timedelta(days=14)).isoformat()
    recent_ts = (START - timedelta(hours=2)).isoformat()
    db = _ReadOnlyDb({
        "wow_predictions": [
            _row("p-old", stat_type="PASSING_YARDS", model_timestamp=old_ts, locked_at=old_ts),
            _row("p-rec-more", stat_type="PASSING_YARDS", direction="MORE", model_timestamp=recent_ts, locked_at=recent_ts),
            _row("p-rec-less", stat_type="PASSING_YARDS", direction="LESS", model_timestamp=recent_ts, locked_at=recent_ts),
            _row("p-null", stat_type="RUSHING_YARDS", evidence_source_kind=None, model_timestamp=recent_ts, locked_at=recent_ts),
        ],
        "wow_outcomes": [
            _settled_outcome("p-rec-more"),
        ],
    })

    report = run_nfl_prop_cohort_reconciliation(
        db,
        stat_types=("PASSING_YARDS", "RUSHING_YARDS"),
        since_utc=START - timedelta(days=7),
    )

    assert CAN_EXECUTE is False
    assert PROBABILITY_PUBLISHABLE is False
    assert report["can_execute"] is False
    assert report["probability_publishable"] is False
    assert report["conservation_balanced"] is True
    assert report["overall"]["rows_in"] == 3
    assert report["overall"]["cohort_settled_n"] == 1
    assert report["overall"]["cohort_unsettled_n"] == 0
    assert report["overall"]["dispositions"] == {
        IN_CERTIFICATION_COHORT_SETTLED: 1,
        EXCLUDED_DIRECTION_TWIN: 1,
        EXCLUDED_NOT_IMMUTABLE_PREGAME: 1,
    }


def test_pushed_and_null_hit_outcomes_excluded_from_settled_certification_count():
    rows = [
        _row("p-cert", stat_type="PASSING_YARDS", player="Joe Burrow", line=265.5),
        _row("p-push", stat_type="PASSING_YARDS", player="Josh Allen", line=250.0),
        _row("p-null-hit", stat_type="RECEIVING_YARDS", player="CeeDee Lamb", line=80.0),
    ]
    outcomes = {
        "p-cert": _settled_outcome("p-cert", push=False, hit=True),
        "p-push": _settled_outcome("p-push", push=True, hit=None),
        "p-null-hit": _settled_outcome("p-null-hit", push=False, hit=None),
    }
    report = reconcile_nfl_prop_cohort(
        rows,
        outcomes_by_prediction_id=outcomes,
        include_row_dispositions=True,
    )

    assert report["conservation_balanced"] is True
    assert report["overall"]["rows_in"] == 3
    assert report["overall"]["rows_reconciled"] == 3
    assert report["overall"]["cohort_total_n"] == 3
    assert report["overall"]["cohort_settled_n"] == 1
    assert report["overall"]["cohort_settled_non_certifiable_n"] == 2
    assert report["overall"]["cohort_forward_settled_n"] == 3
    assert report["overall"]["cohort_unsettled_n"] == 0
    assert report["overall"]["dispositions"] == {
        IN_CERTIFICATION_COHORT_SETTLED: 1,
        IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE: 2,
    }
    by_id = {r["prediction_id"]: r["disposition"] for r in report["row_dispositions"]}
    assert by_id == {
        "p-cert": IN_CERTIFICATION_COHORT_SETTLED,
        "p-push": IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE,
        "p-null-hit": IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE,
    }


def test_readonly_db_loader_excludes_pushed_outcomes_from_certification_count():
    recent_ts = (START - timedelta(hours=2)).isoformat()
    db = _ReadOnlyDb({
        "wow_predictions": [
            _row("p-cert", stat_type="RUSHING_YARDS", player="Saquon Barkley", line=85.5, model_timestamp=recent_ts, locked_at=recent_ts),
            _row("p-push", stat_type="RUSHING_YARDS", player="Derrick Henry", line=90.0, model_timestamp=recent_ts, locked_at=recent_ts),
        ],
        "wow_outcomes": [
            _settled_outcome("p-cert", push=False, hit=False),
            _settled_outcome("p-push", push=True, hit=None),
        ],
    })

    report = run_nfl_prop_cohort_reconciliation(
        db,
        stat_types=("RUSHING_YARDS",),
        since_utc=START - timedelta(days=7),
        include_row_dispositions=True,
    )

    assert report["conservation_balanced"] is True
    assert report["overall"]["rows_in"] == 2
    assert report["overall"]["cohort_settled_n"] == 1
    assert report["overall"]["cohort_settled_non_certifiable_n"] == 1
    assert report["overall"]["cohort_forward_settled_n"] == 2
    assert report["overall"]["dispositions"] == {
        IN_CERTIFICATION_COHORT_SETTLED: 1,
        IN_CERTIFICATION_COHORT_SETTLED_NON_CERTIFIABLE: 1,
    }
