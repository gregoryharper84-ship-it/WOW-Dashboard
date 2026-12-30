"""A rebuild after new games reads only new ledger rows and changes no result (#3402)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import v17.spread_forward_shadow as shadow
from v17.spread_margin_challenger import SpreadChallengerUnavailable
from v17.spread_margin_replay import (
    NCAAF_PERSISTED_FEATURE_MODEL_FAMILY,
    NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION,
    adapt_ncaaf_rows,
)
from v17.team_state_intelligence import FEATURE_FAMILY_VERSION

DAY0 = datetime(2026, 12, 1, 12, 20, tzinfo=timezone.utc)


def _games(count: int) -> list[dict]:
    base = datetime(2024, 8, 24, 18, 0, tzinfo=timezone.utc)
    return [{
        "training_game_id": f"tg-{i}", "official_event_id": f"g{i:02d}", "season": 2024,
        "event_start_time": (base + timedelta(days=7 * i)).isoformat(),
        "home_team": "A" if i % 2 == 0 else "B", "away_team": "B" if i % 2 == 0 else "A",
        "home_points": 24 + i % 6, "away_points": 17 + (i * 3) % 8,
        "result_source": "fixture", "result_source_timestamp": None, "can_execute": False,
    } for i in range(count)]


def _refresh(games: list[dict], day: int) -> list[dict]:
    """Every daily refresh stores every event again, as production does."""
    stamp = (DAY0 + timedelta(days=day)).isoformat()
    return [{
        "training_row_id": f"{(97 - day * 7) % 100:02d}-{row.event_id}",
        "official_event_id": f"NCAAF:{row.event_id}", "event_start_time": row.event_start_time,
        "feature_as_of": row.feature_as_of, "features": dict(row.features),
        "feature_schema_version": NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION,
        "model_family": NCAAF_PERSISTED_FEATURE_MODEL_FAMILY,
        "source_manifest": {"feature_family_version": FEATURE_FAMILY_VERSION, "home_prior_events": 5,
                            "away_prior_events": 5, "source_manifest": {"source_timestamp": stamp}},
        "market_features_used": False, "can_execute": False, "created_at": stamp,
    } for row in adapt_ncaaf_rows(games, min_prior_games=5)]


class _Ledger:
    """The two tables behind the PostgREST calls the loader makes."""

    def __init__(self, features: list[dict], games: list[dict]) -> None:
        self.features, self.games, self.feature_rows_read = features, games, 0

    def table(self, name: str):
        ledger = self

        class Query:
            def __init__(self) -> None:
                self.since, self.cursor, self.offset = None, None, 0

            def select(self, *_):
                return self

            eq = order = limit = select

            def gte(self, column, value):
                if column == "created_at":
                    self.since = value
                return self

            def or_(self, text):
                self.cursor = tuple(part.split('"')[1] for part in text.split("training_row_id.gt.")[0].split(".eq.")[1:]) + (
                    text.split("training_row_id.gt.")[1].split('"')[1],)
                return self

            def range(self, start, _end):
                self.offset = start
                return self

            def execute(self):
                if name == "wow_ncaaf_training_games":
                    return SimpleNamespace(data=ledger.games[self.offset:])
                rows = sorted(ledger.features, key=lambda r: (r["official_event_id"], r["training_row_id"]))
                rows = [r for r in rows if (self.since is None or r["created_at"] >= self.since)
                        and (self.cursor is None or (r["official_event_id"], r["training_row_id"]) > self.cursor)]
                ledger.feature_rows_read += len(rows)
                return SimpleNamespace(data=rows)

        return Query()


@pytest.fixture(autouse=True)
def _fresh():
    shadow._clear_forward_context_cache()
    yield
    shadow._clear_forward_context_cache()


def _history(days: int, games: list[dict]) -> list[dict]:
    return [row for day in range(days) for row in _refresh(games, day)]


def test_rebuild_after_a_new_game_reads_only_the_new_rows_and_matches_a_full_read():
    old, new = _games(12), _games(13)
    ledger = _Ledger(_history(10, old), old)
    shadow.load_ncaaf_forward_context(ledger)
    assert ledger.feature_rows_read == 70

    ledger.features, ledger.games, ledger.feature_rows_read = [*ledger.features, *_refresh(new, 10)], new, 0
    incremental = shadow.load_ncaaf_forward_context(ledger)
    # The new batch (8) and the overlap's last batch (7), not all 78 rows.
    assert ledger.feature_rows_read == 15

    shadow._clear_forward_context_cache()
    assert incremental == shadow.load_ncaaf_forward_context(ledger)
    assert incremental[0][-1].event_id == "g12"


def test_new_row_that_conflicts_with_a_verified_event_still_blocks():
    games = _games(12)
    ledger = _Ledger(_history(3, games), games)
    shadow.load_ncaaf_forward_context(ledger)
    changed = _refresh(games, 3)
    changed[0]["features"][next(iter(changed[0]["features"]))] = 999.0
    ledger.features = [*ledger.features, *changed]
    for _ in range(2):  # a retry must not accept it either
        with pytest.raises(SpreadChallengerUnavailable) as exc:
            shadow.load_ncaaf_forward_context(ledger)
        assert exc.value.code == "SPREAD_REPLAY_PERSISTED_NCAAF_EVENT_DUPLICATE"


def test_row_stored_late_during_the_first_read_is_picked_up():
    games = _games(13)
    rows = _history(3, games)
    late = [r for r in rows if r["official_event_id"] == "NCAAF:g12"]
    ledger = _Ledger([r for r in rows if r not in late], games)
    with pytest.raises(SpreadChallengerUnavailable):
        shadow.load_ncaaf_forward_context(ledger)  # typed stale hold: g12 has no feature row yet
    late[-1]["created_at"] = (DAY0 + timedelta(days=2, minutes=-10)).isoformat()
    ledger.features = [*ledger.features, late[-1]]
    assert shadow.load_ncaaf_forward_context(ledger)[0][-1].event_id == "g12"


def test_rows_without_a_stored_time_force_full_reads():
    games = _games(12)
    rows = _history(2, games)
    for row in rows:
        row["created_at"] = None
    ledger = _Ledger(rows, games)
    for _ in range(2):
        ledger.feature_rows_read = 0
        shadow.load_ncaaf_forward_context(ledger)
        assert ledger.feature_rows_read == 14


def test_read_position_never_moves_back_when_nothing_new_is_returned():
    games = _games(12)
    shadow.load_ncaaf_forward_context(_Ledger(_history(10, games), games))
    before = shadow._VERIFIED_FEATURE_LEDGER.read_through
    shadow.load_ncaaf_forward_context(_Ledger([], games))
    assert shadow._VERIFIED_FEATURE_LEDGER.read_through == before == DAY0 + timedelta(days=9)
