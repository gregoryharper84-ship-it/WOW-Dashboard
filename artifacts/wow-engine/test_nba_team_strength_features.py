"""Point-in-time and parity checks for the NBA team-strength families (#1950)."""
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
import random

import numpy as np
import pytest

from basketball_team_event_specialist import FEATURE_NAMES, TrainingGame
import nba_season_isolated_features as frozen_design
import nba_team_strength_features as strength
from nba_season_isolated_features import build_season_isolated_features
from nba_team_strength_features import (
    FAMILIES, RecencyRule, build_strength_rows, can_execute, feature_names, possessions, ridge_ratings,
)

RULE = RecencyRule("ew", 10)


def _games(seed=7, teams=8, days=40):
    rng, out = random.Random(seed), []
    for season in (2025, 2026):
        for d in range(days):
            order = [str(t) for t in range(teams)]
            rng.shuffle(order)
            for k in range(0, teams - 2 * (d % 2), 2):
                hs = 100 + rng.randint(0, 25)
                out.append(TrainingGame(f"{season}-{d:03d}-{k}", "NBA", season,
                                        date(season - 1, 10, 20) + timedelta(days=d), order[k], order[k + 1],
                                        hs, hs + rng.choice([-9, -4, -1, 2, 5, 12])))
    return out


def _box(games):
    side = {"fga": 85.0, "fta": 20.0, "oreb": 10.0, "tov": 13.0}
    return {g.game_id: (side, side) for g in games}


def test_base_is_exactly_the_frozen_season_isolated_design():
    games = _games()
    mine = {r.game_id: r for r in build_strength_rows(games, RULE, _box(games))}
    frozen = build_season_isolated_features(games)
    assert len(frozen) == len(mine) > 100
    for row in frozen:
        assert mine[row.game_id].base == pytest.approx(row.values, abs=1e-12)
        assert mine[row.game_id].outcome == row.outcome


def test_no_result_from_the_same_day_or_later_enters_a_row():
    games = _games()
    target = [g for g in games if g.season == 2026][60]
    changed = [replace(g, home_score=150, away_score=80) if g.game_date >= target.game_date else g for g in games]
    pick = lambda gs: {r.game_id: r for r in build_strength_rows(gs, RULE, _box(gs))}[target.game_id]  # noqa: E731
    before, after = pick(games), pick(changed)
    assert before.base == after.base and before.families == after.families
    earlier = [replace(g, home_score=150, away_score=80) if g.game_date < target.game_date else g for g in games]
    assert pick(earlier).families != before.families


def test_opponent_adjustment_rewards_the_harder_schedule():
    # Teams 0 and 1 both win by 5; 0 beat the strong team 2, 1 beat the weak team 3.
    games = [(2, 3, 20.0), (0, 2, 5.0), (1, 3, 5.0)]
    r = ridge_ratings(games, 4, np.zeros(4), 0.0, 1.0)
    assert r[0] > r[1]
    assert r.sum() == pytest.approx(0.0, abs=1e-9)


def test_ridge_returns_the_prior_before_any_game():
    prior = np.array([3.0, -1.0, -2.0])
    assert ridge_ratings([], 3, prior, 2.0, 10.0) == pytest.approx(prior)


def test_elo_family_matches_the_existing_elo_challenger():
    from v17.nba_team_event_elo_challenger import EloGame, score_elo_sequence
    games = _games()
    ref = {f.game_id: (f.home_elo_pre - f.away_elo_pre) / 100.0 for f in score_elo_sequence(
        [EloGame(g.game_id, g.game_date, g.home_team_id, g.away_team_id, bool(g.home_win)) for g in games])}
    for row in build_strength_rows(games, RULE, _box(games)):
        assert row.families["ELO"][0] == pytest.approx(ref[row.game_id], abs=1e-9)


def test_recency_weights():
    assert RecencyRule("ew", 2).weights(5)[-1] == 1.0
    assert RecencyRule("ew", 2).weights(5)[-3] == pytest.approx(0.5)
    assert RecencyRule("roll", 2).weights(5).tolist() == [0, 0, 0, 1, 1]
    with pytest.raises(ValueError):
        RecencyRule("other", 2).weights(3)


def test_vector_shapes_names_and_exclusive_margin_replacement():
    games = _games()
    row = build_strength_rows(games, RULE, _box(games))[-1]
    assert feature_names(()) == tuple(FEATURE_NAMES)
    for f in FAMILIES:
        assert len(row.values((f,))) == len(feature_names((f,)))
        assert all(np.isfinite(row.values((f,))))
    assert row.values(("OPP",))[2:4] == row.families["OPP"]
    with pytest.raises(ValueError):
        feature_names(("OPP", "EFF"))


def test_missing_box_score_is_an_error_not_an_imputation():
    games = _games()
    box = _box(games)
    del box[games[0].game_id]
    with pytest.raises(KeyError):
        build_strength_rows(games, RULE, box)
    assert possessions({"fga": 85, "fta": 20, "oreb": 10, "tov": 13}) == pytest.approx(96.8)
    assert can_execute is False


def test_constants_match_the_frozen_challenger():
    assert strength.K_SHRINK == frozen_design.K_SHRINK
    assert strength.REST_CAP_DAYS == frozen_design.REST_CAP_DAYS


def test_only_the_offline_replay_imports_this_module():
    root = Path(strength.__file__).resolve().parent
    importers = {
        p.relative_to(root).as_posix() for p in root.rglob("*.py")
        if not p.name.startswith("test_") and p.name != "nba_team_strength_features.py"
        and "nba_team_strength_features" in p.read_text(encoding="utf-8", errors="ignore")
    }
    assert importers == {"scripts/nba_team_strength_ablation_replay.py"}
