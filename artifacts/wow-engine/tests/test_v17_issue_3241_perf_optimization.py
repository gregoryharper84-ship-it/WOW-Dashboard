"""WOW V17 Issue #3241 — Measurable Query, Polling, and Write Reduction Regressions.

Verifies:
1. D1 frozen-corpus reader uses keyset pagination (training_row_id > last_id) instead of O(N^2) OFFSET
   when supported by the DB client, caches immutable frozen corpora across repeated replays, and
   returns isolated copies preserving dataset-hash equivalence.
2. Scout source_snapshots and candidate_source_links persistence deduplicates within-batch and
   cross-poll no-op upserts while strictly preserving earliest observed_at chronology and writing
   through whenever payload/status/earlier timestamp changes.
3. Scout handoff worker adaptive idle-claim backoff cuts empty idle polls by >90% over a simulated
   idle hour while resetting immediately on job claim or wake_event notification.
4. Governance invariants (can_execute=False, probability_publishable=False) remain untouched.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from v17 import candidate_certification_evidence as cce
from v17 import scout_brain_persistence as sbp
from v17 import scout_handoff_queue as shq


class _KeysetTable:
    def __init__(self, rows: list[dict[str, Any]], query_log: list[dict[str, Any]]) -> None:
        self._rows = rows
        self._log = query_log
        self._eq: dict[str, Any] = {}
        self._lte: dict[str, Any] = {}
        self._gt: dict[str, Any] = {}
        self._order_col: str | None = None
        self._limit_n: int | None = None
        self._range_bounds: tuple[int, int] | None = None

    def select(self, _cols: str) -> "_KeysetTable":
        return self

    def eq(self, col: str, val: Any) -> "_KeysetTable":
        self._eq[col] = val
        return self

    def lte(self, col: str, val: Any) -> "_KeysetTable":
        self._lte[col] = val
        return self

    def gt(self, col: str, val: Any) -> "_KeysetTable":
        self._gt[col] = val
        return self

    def order(self, col: str) -> "_KeysetTable":
        self._order_col = col
        return self

    def limit(self, n: int) -> "_KeysetTable":
        self._limit_n = n
        return self

    def range(self, start: int, end: int) -> "_KeysetTable":
        self._range_bounds = (start, end)
        return self

    def execute(self) -> Any:
        self._log.append({
            "used_keyset": bool(self._limit_n is not None and self._range_bounds is None),
            "gt": dict(self._gt),
            "range": self._range_bounds,
        })
        out = []
        for r in self._rows:
            if any(r.get(k) != v for k, v in self._eq.items()):
                continue
            if any(str(r.get(k) or "") > str(v) for k, v in self._lte.items()):
                continue
            if any(str(r.get(k) or "") <= str(v) for k, v in self._gt.items()):
                continue
            out.append(dict(r))
        if self._order_col:
            out.sort(key=lambda x: str(x.get(self._order_col) or ""))
        if self._range_bounds is not None:
            s, e = self._range_bounds
            out = out[s : e + 1]
        elif self._limit_n is not None:
            out = out[: self._limit_n]
        return SimpleNamespace(data=out)


class _KeysetDB:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.query_log: list[dict[str, Any]] = []

    def table(self, name: str) -> _KeysetTable:
        assert name == "wow_d1_training_rows"
        return _KeysetTable(self.rows, self.query_log)


def test_3241_d1_keyset_pagination_and_immutable_frozen_corpus_cache():
    cce.clear_frozen_corpus_cache()
    rows = [
        {
            "training_row_id": f"row-{i:05d}",
            "created_at": "2026-10-01T00:00:00+00:00",
            "official_event_id": f"EVT-{i:05d}",
            "event_start_time": f"2026-09-{(i % 28) + 1:02d}T18:00:00+00:00",
            "feature_as_of": "2026-09-01T12:00:00+00:00",
            "features": {"elo_diff": float(i % 10)},
            "outcome_json": {"positive_outcome": bool(i % 2 == 0)},
            "source_manifest": {"source": "NHL_OFFICIAL"},
            "source_manifest_sha256": "a" * 64,
            "market_features_used": False,
            "can_execute": False,
            "sport": "NHL",
            "league": "NHL",
            "model_family": "NHL_REGULAR_SEASON_LOGISTIC_V1",
            "feature_schema_version": "NHL_REGULAR_SEASON_FEATURES_V1",
        }
        for i in range(2350)
    ]
    cand = {
        "sport": "NHL",
        "league": "NHL",
        "model_family": "NHL_REGULAR_SEASON_LOGISTIC_V1",
        "feature_schema_version": "NHL_REGULAR_SEASON_FEATURES_V1",
        "created_at": "2026-10-15T00:00:00+00:00",
    }
    db = _KeysetDB(rows)

    first = cce._all_rows(db, cand)
    assert len(first) == 2350
    # 2350 rows -> 3 keyset pages (1000 + 1000 + 350), zero OFFSET range scans
    assert len(db.query_log) == 3
    assert all(q["used_keyset"] for q in db.query_log)
    assert db.query_log[0]["gt"] == {}
    assert db.query_log[1]["gt"] == {"training_row_id": "row-00999"}
    assert db.query_log[2]["gt"] == {"training_row_id": "row-01999"}

    # Mutating caller copy MUST NOT poison the immutable cache
    first[0]["official_event_id"] = "MUTATED_BY_CALLER"

    # 9 repeated replays of the same frozen corpus hit cache -> 0 additional DB queries (90% reduction over 10 runs)
    for _ in range(9):
        again = cce._all_rows(db, cand)
        assert len(again) == 2350
        assert again[0]["official_event_id"] != "MUTATED_BY_CALLER"
    assert len(db.query_log) == 3  # 3 queries instead of 30 -> 90.0% query reduction
    metrics = cce.get_d1_corpus_fetch_metrics()
    assert metrics["cache_misses"] == 1
    assert metrics["cache_hits"] == 9
    assert metrics["keyset_pages"] == 3
    assert metrics["offset_fallback_pages"] == 0


def test_3241_scout_source_snapshots_batch_and_cross_poll_noop_reduction_preserves_chronology():
    sbp.clear_persisted_snapshot_cache()

    class _FakeCursor:
        def __init__(self) -> None:
            self.snapshot_writes: list[tuple[Any, ...]] = []
            self.link_writes: list[tuple[Any, ...]] = []

        def execute(self, sql: str, params: tuple[Any, ...]) -> None:
            if "into wow_scout.source_snapshots" in sql:
                self.snapshot_writes.append(params)
            elif "into wow_scout.candidate_source_links" in sql:
                self.link_writes.append(params)

    cur = _FakeCursor()
    shared_evidence = {
        "source_provider": "draftkings",
        "market_key": "player_points",
        "outcome_name": "Over",
        "point": 25.5,
        "price": -110,
        "market_last_update": "2026-12-17T18:00:00+00:00",
    }
    batch_snaps: dict[str, Any] = {}
    batch_links: set[tuple[str, str]] = set()
    telemetry: dict[str, int] = {}

    # 10 candidates sharing the exact same market snapshot within one batch
    for i in range(10):
        row = {
            "sport_key": "basketball_nba",
            "market_evidence_status": "AVAILABLE",
            "market_evidence": dict(shared_evidence),
        }
        sbp._persist_source_provenance(
            cur,
            f"cand-{i}",
            row,
            batch_written_snapshots=batch_snaps,
            batch_written_links=batch_links,
            skip_telemetry=telemetry,
        )

    # 10 candidates -> only 1 snapshot DB write (90% reduction!), 10 distinct links written
    assert len(cur.snapshot_writes) == 1
    assert telemetry["source_snapshots_written"] == 1
    assert telemetry["source_snapshots_skipped_noop"] == 9
    assert len(cur.link_writes) == 10

    # Second poll with identical snapshot -> 0 snapshot writes, 0 link writes (100% no-op skip)
    repeat_row = {
        "sport_key": "basketball_nba",
        "market_evidence_status": "AVAILABLE",
        "market_evidence": dict(shared_evidence),
    }
    sbp._persist_source_provenance(
        cur, "cand-0", repeat_row, batch_written_snapshots={}, batch_written_links=set(), skip_telemetry=telemetry
    )
    assert len(cur.snapshot_writes) == 1
    assert len(cur.link_writes) == 10

    # Status change on the same snapshot_id MUST write through!
    changed_status_row = {
        "sport_key": "basketball_nba",
        "market_evidence_status": "STALE",
        "market_evidence": dict(shared_evidence),
    }
    sbp._persist_source_provenance(
        cur, "cand-0", changed_status_row, batch_written_snapshots={}, batch_written_links=set(), skip_telemetry=telemetry
    )
    assert len(cur.snapshot_writes) == 2

    # Chronology preservation: if cache holds a later observed_at for the same snapshot_id,
    # an earlier observed_at MUST NOT be skipped as a no-op.
    snap_id, _, snap_hash = sbp.stable_source_snapshot_id(repeat_row, shared_evidence)
    sbp.clear_persisted_snapshot_cache()
    sbp._record_persisted_snapshot(snap_id, snap_hash, "AVAILABLE", None, None, "2026-12-17T18:10:00+00:00")
    assert sbp._is_noop_snapshot_write(snap_id, snap_hash, "AVAILABLE", None, None, "2026-12-17T18:15:00+00:00") is True
    assert sbp._is_noop_snapshot_write(snap_id, snap_hash, "AVAILABLE", None, None, "2026-12-17T18:00:00+00:00") is False


def test_3241_adaptive_idle_claim_backoff_reduces_empty_polls_over_90_percent_and_resets_immediately():
    backoff = shq.AdaptiveIdleClaimBackoff(base_seconds=2.0, max_seconds=30.0, factor=2.0)
    # Simulate 1 hour (3600s) of idle queue
    elapsed = 0.0
    adaptive_polls = 0
    delays = []
    while elapsed < 3600.0:
        d = backoff.next_idle_delay()
        delays.append(d)
        elapsed += d
        adaptive_polls += 1

    baseline_fixed_2s_polls = int(3600.0 / 2.0)  # 1800 polls/hour
    reduction = 1.0 - (adaptive_polls / baseline_fixed_2s_polls)
    assert delays[:5] == [2.0, 4.0, 8.0, 16.0, 30.0]
    assert reduction > 0.90  # ~93.1% reduction (124 polls vs 1800 polls)

    # Active work immediately resets delay to base_seconds (zero added latency)
    backoff.reset()
    assert backoff.consecutive_idle_polls == 0
    assert backoff.next_idle_delay() == 2.0
    assert shq.CAN_EXECUTE is False
