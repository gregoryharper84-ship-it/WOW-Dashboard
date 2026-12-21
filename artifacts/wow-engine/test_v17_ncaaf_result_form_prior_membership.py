"""Historical NCAAF result-form features use only strictly prior settled games."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from v17.ncaaf_result_form_candidate import (
    NCAAFResultFormUnavailable,
    assert_prior_event_membership,
    build_training_rows,
)


def _game(idx: int, *, home: str, away: str, home_won: bool = True) -> dict:
    start = datetime(2024, 9, 1, 20, tzinfo=timezone.utc) + timedelta(days=idx)
    return {
        "official_event_id": f"evt-{home}-{away}-{idx}",
        "event_start_time": start.isoformat(),
        "home_team": home,
        "away_team": away,
        "home_points": 31 if home_won else 17,
        "away_points": 17 if home_won else 31,
        "home_won": home_won,
        "neutral_site": False,
        "result_source": "CFBD:/games",
        "result_source_timestamp": (start + timedelta(hours=4)).isoformat(),
        "season": 2024,
        "week": (idx // 7) + 1,
    }


def _history_games() -> list[dict]:
    teams = [f"T{i}" for i in range(16)]
    rows = []
    idx = 0
    # Enough settled games for every club to clear the 3-prior minimum and for
    # the reconstruction lane to emit at least 300 eligible training rows.
    for week in range(50):
        for offset in range(0, 16, 2):
            home = teams[(offset + week) % 16]
            away = teams[(offset + week + 1) % 16]
            if home == away:
                away = teams[(offset + week + 2) % 16]
            rows.append(_game(idx, home=home, away=away, home_won=week % 2 == 0))
            idx += 1
    return rows


def test_result_form_prior_lists_are_strictly_before_kickoff_and_exclude_target():
    games = _history_games()
    rows, meta = build_training_rows(games)
    assert len(rows) >= 300
    starts = {game["official_event_id"]: game["event_start_time"] for game in games}
    checked = 0
    for row, info in zip(rows, meta):
        home_ids = info["source_manifest"]["home_prior_event_ids"]
        away_ids = info["source_manifest"]["away_prior_event_ids"]
        assert row.event_id not in home_ids
        assert row.event_id not in away_ids
        assert len(home_ids) >= 3
        assert len(away_ids) >= 3
        for prior_id in (*home_ids, *away_ids):
            assert starts[prior_id] < row.event_start_time
        assert row.feature_as_of < row.event_start_time
        checked += 1
    assert checked == len(rows)


def test_target_event_cannot_appear_in_its_own_prior_list():
    start = datetime(2024, 10, 1, tzinfo=timezone.utc)
    history = [{
        "event_id": "prior-1",
        "event_start": start - timedelta(days=7),
        "won": True,
        "point_diff": 7,
    }]
    with pytest.raises(NCAAFResultFormUnavailable) as caught:
        assert_prior_event_membership(
            event_id="target-1",
            event_start=start,
            prior_event_ids=["prior-1", "target-1"],
            history=history + [{"event_id": "target-1", "event_start": start, "won": True, "point_diff": 3}],
        )
    assert caught.value.code == "NCAAF_RESULT_FORM_PRIOR_EVENT_MEMBERSHIP_INVALID"


def test_later_or_same_kickoff_prior_id_is_rejected():
    start = datetime(2024, 10, 1, tzinfo=timezone.utc)
    history = [{
        "event_id": "late-1",
        "event_start": start,
        "won": False,
        "point_diff": -3,
    }]
    with pytest.raises(NCAAFResultFormUnavailable) as caught:
        assert_prior_event_membership(
            event_id="target-1",
            event_start=start,
            prior_event_ids=["late-1"],
            history=history,
        )
    assert "PRIOR_EVENT_NOT_CHRONOLOGICAL" in str(caught.value)


def test_missing_prior_event_id_is_rejected():
    start = datetime(2024, 10, 1, tzinfo=timezone.utc)
    with pytest.raises(NCAAFResultFormUnavailable) as caught:
        assert_prior_event_membership(
            event_id="target-1",
            event_start=start,
            prior_event_ids=["missing-1"],
            history=[],
        )
    assert caught.value.code == "NCAAF_RESULT_FORM_PRIOR_EVENT_MEMBERSHIP_INVALID"
    assert "PRIOR_EVENT_MISSING" in str(caught.value)
