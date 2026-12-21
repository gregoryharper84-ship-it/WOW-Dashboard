"""NHL D1 corpus version inventory: identical-label triples and four-row hash forks.

Read-only reconstruction rules for the frozen 6,128-event / 18,456-row NHL
regular-season corpus. Replay keeps the latest version per official_event_id.
Labels are not rewritten, rows are not dropped silently, and same-instant
source-hash conflicts fail closed. can_execute stays false.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from v17.candidate_certification_evidence import _all_rows
from v17 import nhl_certification_evidence as nhl


# 2026-12-21 read-only inventory of wow_d1_training_rows for
# NHL_REGULAR_SEASON_LOGISTIC_V1. Sampled triples and all 72 four-row events
# kept identical labels; source hashes differed across versions.
OBSERVED_FEATURE_ROWS = 18456
OBSERVED_EVENT_IDS = 6128
OBSERVED_TRIPLE_EVENTS = 6056
OBSERVED_FOUR_ROW_EVENTS = 72

CANDIDATE_CREATED = "2026-11-23T16:10:47.333578+00:00"


class _Query:
    def __init__(self, db, table):
        self.db = db
        self.table = table
        self.filters: dict[str, object] = {}
        self.lte_filters: dict[str, object] = {}
        self.order_key = None
        self.bounds = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def lte(self, key, value):
        self.lte_filters[key] = value
        return self

    def order(self, key, *_args, **_kwargs):
        self.order_key = key
        return self

    def range(self, lo, hi):
        self.bounds = (lo, hi)
        return self

    def execute(self):
        rows = [
            dict(row)
            for row in self.db.tables.get(self.table, [])
            if all(row.get(key) == value for key, value in self.filters.items())
            and all(str(row.get(key) or "") <= str(value) for key, value in self.lte_filters.items())
        ]
        if self.order_key:
            rows.sort(key=lambda row: str(row.get(self.order_key) or ""))
        if self.bounds:
            rows = rows[self.bounds[0] : self.bounds[1] + 1]
        return SimpleNamespace(data=rows)


class _DB:
    def __init__(self, rows):
        self.tables = {"wow_d1_training_rows": list(rows)}

    def table(self, name):
        return _Query(self, name)


def _candidate(**overrides):
    row = {
        "created_at": CANDIDATE_CREATED,
        "sport": "NHL",
        "league": "NHL",
        "model_family": nhl.MODEL_FAMILY,
        "feature_schema_version": nhl.FEATURE_SCHEMA,
    }
    row.update(overrides)
    return row


def _version(
    *,
    event_id: str,
    row_id: str,
    created_at: str,
    source_hash: str,
    positive: bool = True,
    features: dict | None = None,
) -> dict:
    return {
        "training_row_id": row_id,
        "created_at": created_at,
        "sport": "NHL",
        "league": "NHL",
        "model_family": nhl.MODEL_FAMILY,
        "feature_schema_version": nhl.FEATURE_SCHEMA,
        "official_event_id": event_id,
        "event_start_time": "2024-01-02T00:00:00+00:00",
        "feature_as_of": "2024-01-01T23:59:00+00:00",
        "features": features or {"elo_delta": 1.0},
        "outcome_json": {"positive_outcome": positive},
        "source_manifest": {"source": nhl.SOURCE_ID, "policy": nhl.SOURCE_POLICY},
        "source_manifest_sha256": source_hash,
        "market_features_used": False,
        "can_execute": False,
    }


def test_observed_nhl_corpus_multiplicity_identity():
    assert OBSERVED_TRIPLE_EVENTS + OBSERVED_FOUR_ROW_EVENTS == OBSERVED_EVENT_IDS
    assert (
        OBSERVED_TRIPLE_EVENTS * 3 + OBSERVED_FOUR_ROW_EVENTS * 4
        == OBSERVED_FEATURE_ROWS
    )
    assert nhl.REQUIRED_CORPUS_ROWS == OBSERVED_EVENT_IDS


def test_identical_label_triple_collapses_to_latest_version_without_dropping_event():
    event_id = "2021020875"
    rows = [
        _version(
            event_id=event_id,
            row_id="tr-1",
            created_at="2026-09-15T19:51:32.481499+00:00",
            source_hash="a" * 64,
            positive=True,
        ),
        _version(
            event_id=event_id,
            row_id="tr-2",
            created_at="2026-10-01T02:43:34.100087+00:00",
            source_hash="b" * 64,
            positive=True,
        ),
        _version(
            event_id=event_id,
            row_id="tr-3",
            created_at="2026-11-23T16:10:17.402715+00:00",
            source_hash="c" * 64,
            positive=True,
        ),
    ]
    collapsed = _all_rows(_DB(rows), _candidate())
    assert len(rows) == 3
    assert len(collapsed) == 1
    assert collapsed[0]["official_event_id"] == event_id
    assert collapsed[0]["source_manifest_sha256"] == "c" * 64
    assert collapsed[0]["outcome_json"]["positive_outcome"] is True


def test_four_row_event_with_conflicting_hashes_keeps_latest_unique_timestamp():
    event_id = "2025021014"
    hashes = ["1" * 64, "2" * 64, "3" * 64, "4" * 64]
    stamps = [
        "2026-09-15T19:51:43.688929+00:00",
        "2026-10-01T02:43:34.100087+00:00",
        "2026-11-07T13:54:11.994051+00:00",
        "2026-11-23T16:10:45.581338+00:00",
    ]
    rows = [
        _version(
            event_id=event_id,
            row_id=f"tr-{index}",
            created_at=stamp,
            source_hash=digest,
            positive=True,
        )
        for index, (stamp, digest) in enumerate(zip(stamps, hashes), start=1)
    ]
    collapsed = _all_rows(_DB(rows), _candidate())
    assert len({row["source_manifest_sha256"] for row in rows}) == 4
    assert len({row["outcome_json"]["positive_outcome"] for row in rows}) == 1
    assert len(collapsed) == 1
    assert collapsed[0]["source_manifest_sha256"] == hashes[-1]
    assert collapsed[0]["created_at"] == stamps[-1]


def test_same_instant_conflicting_source_hashes_fail_closed():
    event_id = "2025021014"
    stamp = "2026-11-23T16:10:45.581338+00:00"
    rows = [
        _version(
            event_id=event_id,
            row_id="tr-a",
            created_at=stamp,
            source_hash="a" * 64,
        ),
        _version(
            event_id=event_id,
            row_id="tr-b",
            created_at=stamp,
            source_hash="b" * 64,
        ),
    ]
    with pytest.raises(ValueError, match="CANDIDATE_CORPUS_LATEST_VERSION_AMBIGUOUS"):
        _all_rows(_DB(rows), _candidate())


def test_later_append_after_candidate_created_at_is_excluded():
    event_id = "2021020875"
    frozen = _version(
        event_id=event_id,
        row_id="tr-frozen",
        created_at="2026-11-23T16:10:17.402715+00:00",
        source_hash="c" * 64,
    )
    later = _version(
        event_id=event_id,
        row_id="tr-later",
        created_at="2026-11-23T16:11:05.610021+00:00",
        source_hash="d" * 64,
    )
    collapsed = _all_rows(_DB([frozen, later]), _candidate())
    assert len(collapsed) == 1
    assert collapsed[0]["training_row_id"] == "tr-frozen"


def test_corpus_collapse_never_authorizes_execution():
    assert nhl.CAN_EXECUTE is False
    assert nhl.PROBABILITY_PUBLISHABLE is False
