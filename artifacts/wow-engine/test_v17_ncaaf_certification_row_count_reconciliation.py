"""Reconcile NCAAF candidate 87f4a425 train-only vs total-split vs stale 6139.

Receipts are immutable evidence. This test does not rewrite them. Replay must
compare the frozen corpus with training+calibration+test, never train-only and
never a later unbounded pool.
"""
from __future__ import annotations

from test_v17_candidate_replay_frozen_corpus import CANDIDATE_CREATED, _DB, _candidate
import v17.candidate_certification_evidence as evidence

TRAIN_ONLY = 1839
CALIBRATION = 613
TEST = 613
TOTAL_SPLIT = TRAIN_ONLY + CALIBRATION + TEST
STALE_UNBOUNDED = 6139


def _unique_row(i: int, created_at: str) -> dict:
    return {
        "training_row_id": i,
        "created_at": created_at,
        "sport": "NCAAF",
        "league": "NCAAF",
        "model_family": "NCAAF_DYNAMIC_TEAM_STATE_LOGIT_V2",
        "feature_schema_version": "S1",
        "official_event_id": f"E{i}",
        "event_start_time": f"2024-09-{1 + i % 28:02d}T20:00:00+00:00",
    }


def test_candidate_split_total_is_3065_not_train_only_or_stale_6139():
    assert TOTAL_SPLIT == 3065
    assert TRAIN_ONLY != TOTAL_SPLIT
    assert STALE_UNBOUNDED != TOTAL_SPLIT
    assert STALE_UNBOUNDED != TRAIN_ONLY


def test_frozen_replay_count_matches_total_split_not_train_only():
    frozen = [_unique_row(i, "2026-09-20T00:00:00+00:00") for i in range(TOTAL_SPLIT)]
    later = [_unique_row(10_000 + i, "2026-10-10T04:00:00+00:00") for i in range(STALE_UNBOUNDED - TOTAL_SPLIT)]
    db = _DB({"wow_d1_training_rows": frozen + later})
    candidate = _candidate(
        training_rows=TRAIN_ONLY,
        calibration_rows=CALIBRATION,
        test_rows=TEST,
        created_at=CANDIDATE_CREATED,
    )
    rows = evidence._all_rows(db, candidate)
    expected_total = sum(int(candidate[k]) for k in ("training_rows", "calibration_rows", "test_rows"))
    assert expected_total == TOTAL_SPLIT
    assert len(rows) == TOTAL_SPLIT
    assert len(rows) != TRAIN_ONLY
    assert len(frozen) + len(later) == STALE_UNBOUNDED
    assert len(rows) != STALE_UNBOUNDED


def test_train_only_comparison_would_false_fail_a_complete_frozen_corpus():
    frozen = [_unique_row(i, "2026-09-20T00:00:00+00:00") for i in range(TOTAL_SPLIT)]
    db = _DB({"wow_d1_training_rows": frozen})
    rows = evidence._all_rows(db, _candidate())
    assert len(rows) == TOTAL_SPLIT
    assert len(rows) != TRAIN_ONLY
