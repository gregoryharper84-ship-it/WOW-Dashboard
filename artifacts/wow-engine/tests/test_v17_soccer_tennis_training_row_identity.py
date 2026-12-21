"""Reproduce soccer/tennis training-row rematerialization on source-hash churn.

The immutable ledger unique key includes source_manifest_sha256. Daily source
file hashes change even when the reconstructed match identity is unchanged, so
upsert(ignore_duplicates=True) appends another copy of the same event.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_v17_soccer_openfootball_row_order import _season_matches
from v17 import soccer_openfootball_candidate as soccer
from v17 import tennis_valuebet_candidate as tennis
from v17.binary_candidate_lifecycle import BinaryTrainingRow, _dataset_hash as binary_dataset_hash
from v17.multiclass_candidate_lifecycle import MulticlassTrainingRow, _dataset_hash as multiclass_dataset_hash


def _latest_versions(rows):
    """Model wow_d1_training_rows_latest: every row at an event's newest created_at."""
    key = lambda row: tuple(row[name] for name in ("sport", "model_family", "feature_schema_version", "official_event_id"))  # noqa: E731
    newest = {}
    for row in rows:
        newest[key(row)] = max(newest.get(key(row), ""), row["created_at"])
    return [row for row in rows if row["created_at"] == newest[key(row)]]


class _LedgerTable:
    def __init__(self, store):
        self.store = store
        self._pending = None
        self._filters = {}
        self._limit = None
        self._orders = []

    def upsert(self, payload, *, on_conflict, ignore_duplicates=False):
        self._pending = (payload if isinstance(payload, list) else [payload], on_conflict, ignore_duplicates)
        return self

    def select(self, *_columns):
        self._pending = None
        self._filters = {}
        self._limit = None
        self._range = None
        self._after = None
        self._orders = []
        return self

    def eq(self, key, value):
        self._filters[key] = value
        return self

    def gt(self, key, value):
        self._after = (key, value)
        return self

    def order(self, key, desc=False):
        self._orders.append((key, desc))
        return self

    def limit(self, value):
        self._limit = value
        return self

    def range(self, start, end):
        self._range = (start, end)
        return self

    def execute(self):
        if self._pending is None:
            rows = [
                row for row in self.store
                if all(row.get(key) == value for key, value in self._filters.items())
                and (self._after is None or row[self._after[0]] > self._after[1])
            ]
            for key, desc in reversed(self._orders):
                rows = sorted(rows, key=lambda row, key=key: str(row.get(key) or ""), reverse=desc)
            if self._range is not None:
                start, end = self._range
                rows = rows[start:end + 1]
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
            stored["training_row_id"] = f"{len(self.store):08d}"
            self.store.append(stored)
            existing.add(key)
        return SimpleNamespace(data=[])


class _LedgerDB:
    def __init__(self):
        self.rows = []

    def table(self, name):
        if name == "wow_d1_training_rows_latest":
            return _LedgerTable(_latest_versions(self.rows))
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


class _TrainTable:
    def __init__(self, store, name):
        self.store, self.name = store, name
        self._pending = None
        self._filters = {}
        self._limit = None
        self._orders = []

    def upsert(self, payload, *, on_conflict, ignore_duplicates=False):
        self._pending = (payload if isinstance(payload, list) else [payload], on_conflict, ignore_duplicates)
        return self

    def select(self, *_columns):
        self._pending = None
        self._filters = {}
        self._limit = None
        self._range = None
        self._after = None
        self._orders = []
        return self

    def eq(self, key, value):
        self._filters[key] = value
        return self

    def gt(self, key, value):
        self._after = (key, value)
        return self

    def order(self, key, desc=False):
        self._orders.append((key, desc))
        return self

    def limit(self, value):
        self._limit = value
        return self

    def range(self, start, end):
        self._range = (start, end)
        return self

    def execute(self):
        rows = self.store.setdefault(self.name, [])
        if self._pending is None:
            matched = [
                row for row in rows
                if all(row.get(key) == value for key, value in self._filters.items())
                and (self._after is None or row[self._after[0]] > self._after[1])
            ]
            for key, desc in reversed(self._orders):
                matched = sorted(matched, key=lambda row, key=key: str(row.get(key) or ""), reverse=desc)
            if self._range is not None:
                start, end = self._range
                matched = matched[start:end + 1]
            if self._limit is not None:
                matched = matched[: self._limit]
            return SimpleNamespace(data=matched)
        payload, on_conflict, ignore = self._pending
        keys = on_conflict.split(",")
        existing = {tuple(row[key] for key in keys) for row in rows}
        for row in payload:
            key = tuple(row[name] for name in keys)
            if key in existing:
                if not ignore:
                    raise RuntimeError("immutable ledger row cannot be updated or deleted")
                continue
            stored = dict(row)
            stored["created_at"] = f"2026-12-21T00:00:{len(rows):02d}+00:00"
            stored["training_row_id"] = f"{len(rows):08d}"
            rows.append(stored)
            existing.add(key)
        return SimpleNamespace(data=[])


class _TrainDB:
    def __init__(self):
        self.store = {"wow_d1_training_rows": [], "wow_d1_candidate_artifacts": []}
        self.select_calls = 0

    def table(self, name):
        store = self.store
        if name == "wow_d1_training_rows_latest":
            store = {name: _latest_versions(self.store["wow_d1_training_rows"])}
        table = _TrainTable(store, name)
        original = table.execute

        def execute():
            if table._pending is None:
                self.select_calls += 1
            return original()

        table.execute = execute
        return table


def _latest_training_rows(db, *, sport, league, schema, family):
    latest = {}
    for row in db.store["wow_d1_training_rows"]:
        if (
            row["sport"] == sport
            and row["league"] == league
            and row["feature_schema_version"] == schema
            and row["model_family"] == family
        ):
            latest[row["official_event_id"]] = row
    return list(latest.values())


def _registered_hash(db, *, sport, league, family):
    rows = [
        row for row in db.store["wow_d1_candidate_artifacts"]
        if row["sport"] == sport and row["league"] == league and row["model_family"] == family
    ]
    assert rows
    return rows[-1]["training_dataset_hash"]


def _tennis_corpus(tour: str, manifest_sha: str, *, n: int = 1000) -> tuple[list[BinaryTrainingRow], list[dict]]:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    metadata = []
    for index in range(n):
        event_start = start + timedelta(hours=index)
        rows.append(BinaryTrainingRow(
            event_id=f"TENNIS:{tour}:fixture-{index}",
            event_start_time=event_start.isoformat(),
            feature_as_of=(event_start - timedelta(seconds=1)).isoformat(),
            positive_outcome=index % 2 == 0,
            features={name: float((index + offset) % 7) / 7.0 for offset, name in enumerate(tennis.FEATURE_NAMES)},
            source_manifest_sha256=manifest_sha,
        ))
        metadata.append({"source_manifest": {"source_sha256": manifest_sha, "tour": tour, "surface": "HARD"}})
    return rows, metadata


def test_soccer_hash_only_refresh_fits_persisted_ledger_hash(monkeypatch):
    matches = _season_matches()
    for match in matches:
        match["_source_sha256"] = "a" * 64
    monkeypatch.setattr(soccer, "fetch_competition", lambda code: (matches, [{"url": "fixture"}]))
    db = _TrainDB()
    soccer.train_and_persist_competition(db, competition="EPL", code="en.1", training_code_sha="abcdef123456")
    first_count = len(db.store["wow_d1_training_rows"])
    family = "SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL"
    ledger_rows = [
        MulticlassTrainingRow(
            row["official_event_id"], row["event_start_time"], row["feature_as_of"],
            row["outcome_json"]["outcome"], row["features"], row["source_manifest_sha256"],
        )
        for row in sorted(
            _latest_training_rows(db, sport="SOCCER", league="EPL", schema=soccer.FEATURE_SCHEMA_VERSION, family=family),
            key=lambda row: (row["event_start_time"], row["official_event_id"]),
        )
    ]
    ledger_hash = multiclass_dataset_hash(ledger_rows, soccer.FEATURE_NAMES, family)
    for match in matches:
        match["_source_sha256"] = "b" * 64
    soccer.train_and_persist_competition(db, competition="EPL", code="en.1", training_code_sha="abcdef123456")
    assert len(db.store["wow_d1_training_rows"]) == first_count
    assert _registered_hash(db, sport="SOCCER", league="EPL", family=family) == ledger_hash


def test_tennis_hash_only_refresh_fits_persisted_ledger_hash(monkeypatch):
    state = {"sha": "c" * 64}

    def fake_build(_matches, *, tour):
        return _tennis_corpus(tour, state["sha"])

    monkeypatch.setattr(tennis, "fetch_matches", lambda: ([], []))
    monkeypatch.setattr(tennis, "build_training_rows", fake_build)
    db = _TrainDB()
    tennis.train_all(db, training_code_sha="abcdef123456")
    first_count = len(db.store["wow_d1_training_rows"])
    family = "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP"
    ledger_rows = [
        BinaryTrainingRow(
            row["official_event_id"], row["event_start_time"], row["feature_as_of"],
            bool(row["outcome_json"]["player1_win"]), row["features"], row["source_manifest_sha256"],
        )
        for row in sorted(
            _latest_training_rows(db, sport="TENNIS", league="ATP", schema=tennis.FEATURE_SCHEMA_VERSION, family=family),
            key=lambda row: row["event_start_time"],
        )
    ]
    ledger_hash = binary_dataset_hash(ledger_rows, tennis.FEATURE_NAMES, family)
    state["sha"] = "d" * 64
    tennis.train_all(db, training_code_sha="abcdef123456")
    assert len(db.store["wow_d1_training_rows"]) == first_count
    assert _registered_hash(db, sport="TENNIS", league="ATP", family=family) == ledger_hash
    # One family scan is paged; it must not issue one lookup per ATP event.
    assert db.select_calls < first_count


def test_soccer_feature_change_fits_new_provenance_and_appends(monkeypatch):
    matches = _season_matches()
    for match in matches:
        match["_source_sha256"] = "a" * 64
    monkeypatch.setattr(soccer, "fetch_competition", lambda code: (matches, [{"url": "fixture"}]))
    db = _TrainDB()
    soccer.train_and_persist_competition(db, competition="EPL", code="en.1", training_code_sha="abcdef123456")
    first_count = len(db.store["wow_d1_training_rows"])
    family = "SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL"
    first_hash = _registered_hash(db, sport="SOCCER", league="EPL", family=family)
    matches[20]["score"] = {"ft": [4, 0]}
    for match in matches:
        match["_source_sha256"] = "b" * 64
    soccer.train_and_persist_competition(db, competition="EPL", code="en.1", training_code_sha="abcdef123456")
    assert len(db.store["wow_d1_training_rows"]) > first_count
    ledger_rows = [
        MulticlassTrainingRow(
            row["official_event_id"], row["event_start_time"], row["feature_as_of"],
            row["outcome_json"]["outcome"], row["features"], row["source_manifest_sha256"],
        )
        for row in sorted(
            _latest_training_rows(db, sport="SOCCER", league="EPL", schema=soccer.FEATURE_SCHEMA_VERSION, family=family),
            key=lambda row: (row["event_start_time"], row["official_event_id"]),
        )
    ]
    ledger_hash = multiclass_dataset_hash(ledger_rows, soccer.FEATURE_NAMES, family)
    assert ledger_hash != first_hash
    assert _registered_hash(db, sport="SOCCER", league="EPL", family=family) == ledger_hash


def test_tennis_feature_change_fits_new_provenance_and_appends(monkeypatch):
    state = {"sha": "c" * 64, "bump": False}

    def fake_build(_matches, *, tour):
        rows, metadata = _tennis_corpus(tour, state["sha"])
        if state["bump"]:
            changed = []
            for row in rows:
                features = dict(row.features)
                features["p1_recent_win_rate"] = 0.99
                changed.append(BinaryTrainingRow(
                    row.event_id, row.event_start_time, row.feature_as_of,
                    row.positive_outcome, features, row.source_manifest_sha256,
                ))
            rows = changed
        return rows, metadata

    monkeypatch.setattr(tennis, "fetch_matches", lambda: ([], []))
    monkeypatch.setattr(tennis, "build_training_rows", fake_build)
    db = _TrainDB()
    tennis.train_all(db, training_code_sha="abcdef123456")
    first_count = len(db.store["wow_d1_training_rows"])
    family = "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP"
    first_hash = _registered_hash(db, sport="TENNIS", league="ATP", family=family)
    state["sha"] = "d" * 64
    state["bump"] = True
    tennis.train_all(db, training_code_sha="abcdef123456")
    assert len(db.store["wow_d1_training_rows"]) > first_count
    ledger_rows = [
        BinaryTrainingRow(
            row["official_event_id"], row["event_start_time"], row["feature_as_of"],
            bool(row["outcome_json"]["player1_win"]), row["features"], row["source_manifest_sha256"],
        )
        for row in sorted(
            _latest_training_rows(db, sport="TENNIS", league="ATP", schema=tennis.FEATURE_SCHEMA_VERSION, family=family),
            key=lambda row: row["event_start_time"],
        )
    ]
    ledger_hash = binary_dataset_hash(ledger_rows, tennis.FEATURE_NAMES, family)
    assert ledger_hash != first_hash
    assert _registered_hash(db, sport="TENNIS", league="ATP", family=family) == ledger_hash


def _family_row(*, event_id: str, created_at: str, training_row_id: str, manifest_sha: str, feature: float) -> dict:
    return {
        "training_row_id": training_row_id,
        "created_at": created_at,
        "sport": "SOCCER",
        "league": "EPL",
        "official_event_id": event_id,
        "event_start_time": "2026-04-01T15:00:00+00:00",
        "feature_as_of": "2026-04-01T14:59:59+00:00",
        "feature_schema_version": soccer.FEATURE_SCHEMA_VERSION,
        "model_family": "SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL",
        "features": {name: feature for name in soccer.FEATURE_NAMES},
        "outcome_json": {"outcome": "HOME"},
        "source_manifest": {"source_sha256": manifest_sha},
        "source_manifest_sha256": manifest_sha,
    }


def test_same_created_at_disagreeing_rows_fail_closed_regardless_of_read_order():
    from v17.d1_identical_refresh import IdenticalRefreshError, load_latest_family_rows

    older = _family_row(
        event_id="EPL:tie", created_at="2026-04-01T12:00:00+00:00",
        training_row_id="00000001", manifest_sha="a" * 64, feature=1.0,
    )
    newer_tie = _family_row(
        event_id="EPL:tie", created_at="2026-04-01T12:00:00+00:00",
        training_row_id="00000002", manifest_sha="b" * 64, feature=2.0,
    )
    for rows in ([older, newer_tie], [newer_tie, older]):
        db = _LedgerDB()
        db.rows.extend(rows)
        with pytest.raises(IdenticalRefreshError) as caught:
            load_latest_family_rows(
                db, sport="SOCCER", league="EPL",
                schema=soccer.FEATURE_SCHEMA_VERSION,
                model_family="SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL",
            )
        assert caught.value.code == "D1_TRAINING_ROW_LATEST_VERSION_AMBIGUOUS"


def test_later_created_at_wins_even_when_training_row_id_sorts_first():
    from v17.d1_identical_refresh import load_latest_family_rows

    earlier = _family_row(
        event_id="EPL:later", created_at="2026-04-01T12:00:00+00:00",
        training_row_id="ffffffff", manifest_sha="a" * 64, feature=1.0,
    )
    later = _family_row(
        event_id="EPL:later", created_at="2026-04-01T12:00:01+00:00",
        training_row_id="00000001", manifest_sha="b" * 64, feature=2.0,
    )
    db = _LedgerDB()
    db.rows.extend([later, earlier])
    latest = load_latest_family_rows(
        db, sport="SOCCER", league="EPL",
        schema=soccer.FEATURE_SCHEMA_VERSION,
        model_family="SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL",
    )
    assert latest["EPL:later"]["source_manifest_sha256"] == "b" * 64


def test_family_lookup_pages_are_bounded_by_page_size_not_event_count():
    from v17.d1_identical_refresh import load_latest_family_rows

    db = _LedgerDB()
    db.select_calls = 0
    original_table = db.table

    def table(name):
        handle = original_table(name)
        execute = handle.execute

        def counted():
            db.select_calls += 1
            return execute()

        handle.execute = counted
        return handle

    db.table = table
    for index in range(2500):
        db.rows.append(_family_row(
            event_id=f"EPL:{index}",
            created_at="2026-04-01T12:00:00+00:00",
            training_row_id=f"{index:08d}",
            manifest_sha="a" * 64,
            feature=1.0,
        ))
    latest = load_latest_family_rows(
        db, sport="SOCCER", league="EPL",
        schema=soccer.FEATURE_SCHEMA_VERSION,
        model_family="SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL",
    )
    assert len(latest) == 2500
    assert db.select_calls == 3


def test_identical_refresh_matches_database_timestamp_spacing():
    db = _LedgerDB()
    first, first_meta = _soccer_row(manifest_sha="a" * 64)
    soccer._persist_rows(db, "LALIGA", [first], [first_meta])
    db.rows[0]["event_start_time"] = "2026-04-01 15:00:00+00:00"
    db.rows[0]["feature_as_of"] = "2026-04-01 14:59:59+00"
    second, second_meta = _soccer_row(manifest_sha="b" * 64)
    soccer._persist_rows(db, "LALIGA", [second], [second_meta])
    assert len(db.rows) == 1


class _UnreadLedgerDB(_LedgerDB):
    def table(self, name):
        raise AssertionError("ledger read before input validation")


def _soccer_payload(row, meta, *, league: str, outcome: str, manifest_sha: str) -> dict:
    return {
        "sport": "SOCCER",
        "league": league,
        "official_event_id": row.event_id,
        "event_start_time": row.event_start_time,
        "feature_as_of": row.feature_as_of,
        "feature_schema_version": soccer.FEATURE_SCHEMA_VERSION,
        "model_family": f"{soccer.MODEL_FAMILY}_{league}",
        "features": dict(row.features),
        "outcome_json": {"outcome": outcome},
        "source_manifest": meta["source_manifest"],
        "source_manifest_sha256": manifest_sha,
        "market_features_used": False,
        "can_execute": False,
    }


def test_canonicalize_rejects_more_rows_than_metadata_before_ledger_read():
    from v17.d1_identical_refresh import IdenticalRefreshError, canonicalize_fit_rows_to_persisted_ledger

    row, meta = _soccer_row(manifest_sha="a" * 64)
    with pytest.raises(IdenticalRefreshError) as caught:
        canonicalize_fit_rows_to_persisted_ledger(
            _UnreadLedgerDB(), [row, row], [meta],
            sport="SOCCER", league="LALIGA",
            schema=soccer.FEATURE_SCHEMA_VERSION,
            model_family=f"{soccer.MODEL_FAMILY}_LALIGA",
            outcome_json_for_row=lambda item: {"outcome": item.outcome},
            outcome_conflict_code="SOCCER_TRAINING_ROW_OUTCOME_CONFLICT",
        )
    assert caught.value.code == "D1_TRAINING_ROW_INPUT_ALIGNMENT_INVALID"


def test_canonicalize_rejects_more_metadata_than_rows_before_ledger_read():
    from v17.d1_identical_refresh import IdenticalRefreshError, canonicalize_fit_rows_to_persisted_ledger

    row, meta = _soccer_row(manifest_sha="a" * 64)
    with pytest.raises(IdenticalRefreshError) as caught:
        canonicalize_fit_rows_to_persisted_ledger(
            _UnreadLedgerDB(), [row], [meta, meta],
            sport="SOCCER", league="LALIGA",
            schema=soccer.FEATURE_SCHEMA_VERSION,
            model_family=f"{soccer.MODEL_FAMILY}_LALIGA",
            outcome_json_for_row=lambda item: {"outcome": item.outcome},
            outcome_conflict_code="SOCCER_TRAINING_ROW_OUTCOME_CONFLICT",
        )
    assert caught.value.code == "D1_TRAINING_ROW_INPUT_ALIGNMENT_INVALID"


def test_soccer_persist_rejects_row_metadata_length_mismatch_without_append():
    row, meta = _soccer_row(manifest_sha="a" * 64)
    for rows, metadata in (([row, row], [meta]), ([row], [meta, meta])):
        db = _UnreadLedgerDB()
        with pytest.raises(soccer.SoccerCandidateUnavailable) as caught:
            soccer._persist_rows(db, "LALIGA", rows, metadata)
        assert caught.value.code == "D1_TRAINING_ROW_INPUT_ALIGNMENT_INVALID"
        assert db.rows == []


def test_tennis_persist_rejects_row_metadata_length_mismatch_without_append():
    row, meta = _tennis_row(manifest_sha="c" * 64)
    family = "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP"
    for rows, metadata in (([row, row], [meta]), ([row], [meta, meta])):
        db = _UnreadLedgerDB()
        with pytest.raises(tennis.TennisCandidateUnavailable) as caught:
            tennis._persist_rows(db, "ATP", family, rows, metadata)
        assert caught.value.code == "D1_TRAINING_ROW_INPUT_ALIGNMENT_INVALID"
        assert db.rows == []


def test_mixed_league_outcome_conflict_is_not_returned_as_pending():
    from dataclasses import replace
    from v17.d1_identical_refresh import IdenticalRefreshError, payloads_excluding_identical_refreshes

    laliga, laliga_meta = _soccer_row(manifest_sha="a" * 64, outcome="HOME")
    epl = replace(
        laliga, event_id="EPL:fixture-event", outcome="AWAY", source_manifest_sha256="b" * 64,
    )
    epl_meta = {"source_manifest": {"source_sha256": "b" * 64, "competition": "EPL"}}
    db = _UnreadLedgerDB()
    with pytest.raises(IdenticalRefreshError) as caught:
        payloads_excluding_identical_refreshes(
            db,
            [
                _soccer_payload(laliga, laliga_meta, league="LALIGA", outcome="HOME", manifest_sha="a" * 64),
                _soccer_payload(epl, epl_meta, league="EPL", outcome="AWAY", manifest_sha="b" * 64),
            ],
            outcome_conflict_code="SOCCER_TRAINING_ROW_OUTCOME_CONFLICT",
        )
    assert caught.value.code == "D1_TRAINING_ROW_BATCH_SCOPE_MISMATCH"
    assert db.rows == []


def test_payload_batch_rejects_sport_schema_or_family_mismatch_before_ledger_read():
    from v17.d1_identical_refresh import IdenticalRefreshError, payloads_excluding_identical_refreshes

    row, meta = _soccer_row(manifest_sha="a" * 64)
    base = _soccer_payload(row, meta, league="LALIGA", outcome="HOME", manifest_sha="a" * 64)
    for field, value in (
        ("sport", "TENNIS"),
        ("feature_schema_version", "SOCCER_OTHER_SCHEMA"),
        ("model_family", "SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL"),
    ):
        other = dict(base)
        other[field] = value
        other["official_event_id"] = "LALIGA:other-event"
        with pytest.raises(IdenticalRefreshError) as caught:
            payloads_excluding_identical_refreshes(
                _UnreadLedgerDB(), [base, other],
                outcome_conflict_code="SOCCER_TRAINING_ROW_OUTCOME_CONFLICT",
            )
        assert caught.value.code == "D1_TRAINING_ROW_BATCH_SCOPE_MISMATCH"


def test_family_lookup_cost_does_not_grow_with_stored_source_versions():
    """Tennis keeps ~16 source versions per match; only the latest may be read."""
    from v17.d1_identical_refresh import load_latest_family_rows

    db = _LedgerDB()
    names, reads = [], []
    original_table = db.table

    def table(name):
        names.append(name)
        handle = original_table(name)
        execute = handle.execute

        def counted():
            result = execute()
            reads.append(len(result.data))
            return result

        handle.execute = counted
        return handle

    db.table = table
    for version in range(16):
        for index in range(1500):
            db.rows.append(_family_row(
                event_id=f"EPL:{index}", created_at=f"2026-04-{version + 1:02d}T12:00:00+00:00",
                training_row_id=f"{version:04d}-{index:06d}", manifest_sha=f"{version:x}" * 64, feature=float(version),
            ))
    latest = load_latest_family_rows(
        db, sport="SOCCER", league="EPL", schema=soccer.FEATURE_SCHEMA_VERSION,
        model_family="SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL",
    )
    assert set(names) == {"wow_d1_training_rows_latest"}
    assert reads == [1000, 501]
    assert len(latest) == 1500
    assert {row["source_manifest_sha256"] for row in latest.values()} == {"f" * 64}


def test_same_instant_versions_split_across_a_page_still_fail_closed():
    from v17.d1_identical_refresh import IdenticalRefreshError, load_latest_family_rows

    db = _LedgerDB()
    for index in range(999):
        db.rows.append(_family_row(
            event_id=f"EPL:{index:04d}", created_at="2026-04-01T12:00:00+00:00",
            training_row_id=f"{index:08d}", manifest_sha="a" * 64, feature=1.0,
        ))
    for suffix, feature in (("a", 1.0), ("b", 2.0)):
        db.rows.append(_family_row(
            event_id="EPL:9999", created_at="2026-04-01T12:00:00+00:00",
            training_row_id=f"99999999{suffix}", manifest_sha=suffix * 64, feature=feature,
        ))
    with pytest.raises(IdenticalRefreshError) as caught:
        load_latest_family_rows(
            db, sport="SOCCER", league="EPL", schema=soccer.FEATURE_SCHEMA_VERSION,
            model_family="SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL",
        )
    assert caught.value.code == "D1_TRAINING_ROW_LATEST_VERSION_AMBIGUOUS"


def test_latest_version_migration_is_additive_and_service_role_read_only():
    from pathlib import Path

    sql = (Path(__file__).resolve().parents[1] / "migrations" / "20261221_d1_training_rows_latest_version.sql").read_text()
    body = " ".join(line for line in sql.lower().splitlines() if not line.strip().startswith("--"))
    assert "security_invoker = true" in body
    assert "revoke all on public.wow_d1_training_rows_latest from public, anon, authenticated" in body
    assert "grant select on public.wow_d1_training_rows_latest to service_role" in body
    for forbidden in ("drop ", "delete ", "update ", "insert ", "alter table", "truncate "):
        assert forbidden not in body, forbidden
