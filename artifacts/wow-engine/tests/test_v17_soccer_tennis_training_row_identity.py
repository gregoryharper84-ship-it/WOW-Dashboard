"""Reproduce soccer/tennis training-row rematerialization on source-hash churn.

The immutable ledger unique key includes source_manifest_sha256. Daily source
file hashes change even when the reconstructed match identity is unchanged, so
upsert(ignore_duplicates=True) appends another copy of the same event.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from v17 import soccer_openfootball_candidate as soccer
from v17 import tennis_valuebet_candidate as tennis
from v17.binary_candidate_lifecycle import BinaryTrainingRow
from v17.multiclass_candidate_lifecycle import MulticlassTrainingRow


class _LedgerTable:
    def __init__(self, store):
        self.store = store
        self._pending = None
        self._filters = {}
        self._limit = None
        self._desc = False

    def upsert(self, payload, *, on_conflict, ignore_duplicates=False):
        self._pending = (payload if isinstance(payload, list) else [payload], on_conflict, ignore_duplicates)
        return self

    def select(self, *_columns):
        self._pending = None
        self._filters = {}
        self._limit = None
        return self

    def eq(self, key, value):
        self._filters[key] = value
        return self

    def order(self, _key, desc=False):
        self._desc = desc
        return self

    def limit(self, value):
        self._limit = value
        return self

    def execute(self):
        if self._pending is None:
            rows = [
                row for row in self.store
                if all(row.get(key) == value for key, value in self._filters.items())
            ]
            if self._desc:
                rows = list(reversed(rows))
            if self._limit is not None:
                rows = rows[: self._limit]
            return SimpleNamespace(data=rows)
        rows, on_conflict, ignore = self._pending
        keys = on_conflict.split(",")
        existing = {tuple(row[key] for key in keys) for row in self.store}
        for row in rows:
            key = tuple(row[name] for name in keys)
            if key in existing:
                if not ignore:
                    raise RuntimeError("immutable ledger row cannot be updated or deleted")
                continue
            stored = dict(row)
            stored["created_at"] = f"2026-12-21T00:00:{len(self.store):02d}+00:00"
            self.store.append(stored)
            existing.add(key)
        return SimpleNamespace(data=[])


class _LedgerDB:
    def __init__(self):
        self.rows = []

    def table(self, name):
        assert name == "wow_d1_training_rows"
        return _LedgerTable(self.rows)


def _soccer_row(*, manifest_sha: str, home_points: float = 1.5, outcome: str = "HOME") -> tuple[MulticlassTrainingRow, dict]:
    row = MulticlassTrainingRow(
        event_id="LALIGA:fixture-event",
        event_start_time="2026-04-01T15:00:00+00:00",
        feature_as_of="2026-04-01T14:59:59+00:00",
        outcome=outcome,
        features={name: home_points for name in soccer.FEATURE_NAMES},
        source_manifest_sha256=manifest_sha,
    )
    return row, {"source_manifest": {"source_sha256": manifest_sha, "competition": "LALIGA"}}


def _tennis_row(*, manifest_sha: str, win_rate: float = 0.6, player1_win: bool = True) -> tuple[BinaryTrainingRow, dict]:
    row = BinaryTrainingRow(
        event_id="TENNIS:ATP:950555",
        event_start_time="2026-06-09T12:05:00+00:00",
        feature_as_of="2026-06-09T12:04:59+00:00",
        positive_outcome=player1_win,
        features={name: win_rate for name in tennis.FEATURE_NAMES},
        source_manifest_sha256=manifest_sha,
    )
    return row, {"source_manifest": {"source_sha256": manifest_sha, "surface": "GAZON", "tour": "ATP"}}


def test_soccer_identical_refresh_does_not_append_when_only_source_hash_changes():
    db = _LedgerDB()
    first, first_meta = _soccer_row(manifest_sha="a" * 64)
    soccer._persist_rows(db, "LALIGA", [first], [first_meta])
    second, second_meta = _soccer_row(manifest_sha="b" * 64)
    soccer._persist_rows(db, "LALIGA", [second], [second_meta])
    assert len(db.rows) == 1
    assert db.rows[0]["can_execute"] is False
    assert db.rows[0]["outcome_json"] == {"outcome": "HOME"}


def test_tennis_identical_refresh_does_not_append_when_only_source_hash_changes():
    db = _LedgerDB()
    family = "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP"
    first, first_meta = _tennis_row(manifest_sha="c" * 64)
    tennis._persist_rows(db, "ATP", family, [first], [first_meta])
    second, second_meta = _tennis_row(manifest_sha="d" * 64)
    tennis._persist_rows(db, "ATP", family, [second], [second_meta])
    assert len(db.rows) == 1
    assert db.rows[0]["can_execute"] is False
    assert db.rows[0]["outcome_json"] == {"player1_win": True}
    assert db.rows[0]["official_event_id"] == "TENNIS:ATP:950555"


def test_soccer_outcome_conflict_fails_closed_without_append():
    db = _LedgerDB()
    first, first_meta = _soccer_row(manifest_sha="a" * 64, outcome="HOME")
    soccer._persist_rows(db, "LALIGA", [first], [first_meta])
    second, second_meta = _soccer_row(manifest_sha="b" * 64, outcome="AWAY")
    with pytest.raises(soccer.SoccerCandidateUnavailable) as exc:
        soccer._persist_rows(db, "LALIGA", [second], [second_meta])
    assert exc.value.code == "SOCCER_TRAINING_ROW_OUTCOME_CONFLICT"
    assert len(db.rows) == 1
    assert db.rows[0]["outcome_json"] == {"outcome": "HOME"}


def test_tennis_outcome_conflict_fails_closed_without_append():
    db = _LedgerDB()
    family = "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP"
    first, first_meta = _tennis_row(manifest_sha="c" * 64, player1_win=True)
    tennis._persist_rows(db, "ATP", family, [first], [first_meta])
    second, second_meta = _tennis_row(manifest_sha="d" * 64, player1_win=False)
    with pytest.raises(tennis.TennisCandidateUnavailable) as exc:
        tennis._persist_rows(db, "ATP", family, [second], [second_meta])
    assert exc.value.code == "TENNIS_TRAINING_ROW_OUTCOME_CONFLICT"
    assert len(db.rows) == 1
    assert db.rows[0]["outcome_json"] == {"player1_win": True}


def test_soccer_feature_change_still_appends_reconstruction():
    db = _LedgerDB()
    first, first_meta = _soccer_row(manifest_sha="a" * 64, home_points=1.5)
    soccer._persist_rows(db, "LALIGA", [first], [first_meta])
    second, second_meta = _soccer_row(manifest_sha="b" * 64, home_points=1.6)
    soccer._persist_rows(db, "LALIGA", [second], [second_meta])
    assert len(db.rows) == 2
    assert db.rows[0]["features"]["home_recent_points_per_game"] == 1.5
    assert db.rows[1]["features"]["home_recent_points_per_game"] == 1.6
    assert all(row["can_execute"] is False for row in db.rows)


def test_identical_refresh_matches_database_timestamp_spacing():
    db = _LedgerDB()
    first, first_meta = _soccer_row(manifest_sha="a" * 64)
    soccer._persist_rows(db, "LALIGA", [first], [first_meta])
    db.rows[0]["event_start_time"] = "2026-04-01 15:00:00+00:00"
    db.rows[0]["feature_as_of"] = "2026-04-01 14:59:59+00"
    second, second_meta = _soccer_row(manifest_sha="b" * 64)
    soccer._persist_rows(db, "LALIGA", [second], [second_meta])
    assert len(db.rows) == 1
