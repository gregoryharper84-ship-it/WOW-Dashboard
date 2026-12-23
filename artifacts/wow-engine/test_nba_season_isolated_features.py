"""Point-in-time and dormancy tests for the NBA season-isolated challenger features (#1950)."""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import pytest

import nba_season_isolated_features as M
from basketball_team_event_specialist import FEATURE_NAMES, TrainingGame

D0 = date(2024, 10, 1)


def _g(gid, season, day, home, away, hs, as_):
    return TrainingGame(gid, "NBA", season, D0 + timedelta(days=day), home, away, hs, as_)


def _two_seasons():
    """Season 2025: A beats B 3 times by 10. Season 2026 starts 400 days later."""
    games = [_g(f"p{i}", 2025, 2 * i, "A", "B", 110, 100) for i in range(3)]
    games += [_g("c1", 2026, 400, "A", "B", 100, 90),
              _g("c2", 2026, 402, "B", "A", 120, 100),
              _g("c3", 2026, 405, "A", "B", 99, 101)]
    return games


def _by_id(rows):
    return {r.game_id: r for r in rows}


def test_first_season_skipped_without_previous_final_form():
    rows = _by_id(M.build_season_isolated_features(_two_seasons()))
    assert not any(gid.startswith("p") for gid in rows)
    assert set(rows) == {"c1", "c2", "c3"}


def test_game_skipped_when_either_team_lacks_previous_season():
    games = _two_seasons() + [_g("new_home", 2026, 403, "D", "A", 100, 90),
                              _g("new_away", 2026, 404, "A", "D", 100, 90)]
    rows = _by_id(M.build_season_isolated_features(games))
    assert "new_home" not in rows and "new_away" not in rows
    assert {"c1", "c2", "c3"} <= set(rows)


def test_season_opener_uses_previous_final_form_exactly():
    r = _by_id(M.build_season_isolated_features(_two_seasons()))["c1"]
    assert (r.home_games_prior, r.away_games_prior) == (0, 0)
    assert r.values[:4] == (1.0, 0.0, 10.0, -10.0)
    assert len(r.values) == len(FEATURE_NAMES)


def test_shrinkage_weight_is_n_over_n_plus_k():
    r = _by_id(M.build_season_isolated_features(_two_seasons()))["c2"]  # B home, A away, n=1 each
    w = 1 / (1 + M.K_SHRINK)
    # B: last season 0.0 / -10; this season lost c1 by 10.
    assert r.values[0] == pytest.approx(w * 0.0 + (1 - w) * 0.0)
    assert r.values[2] == pytest.approx(w * -10.0 + (1 - w) * -10.0)
    # A: last season 1.0 / +10; this season won c1 by 10.
    assert r.values[1] == pytest.approx(1.0)
    assert r.outcome == 1
    # c3: A home, this season 1-1 / -5 (n=2); last season 1.0 / +10.
    r3 = _by_id(M.build_season_isolated_features(_two_seasons()))["c3"]
    w3 = 2 / (2 + M.K_SHRINK)
    assert r3.values[0] == pytest.approx(w3 * 0.5 + (1 - w3) * 1.0)
    assert r3.values[2] == pytest.approx(w3 * -5.0 + (1 - w3) * 10.0)


def test_later_results_never_change_earlier_rows():
    base = _by_id(M.build_season_isolated_features(_two_seasons()))
    changed = [g if g.game_id != "c3" else _g("c3", 2026, 405, "A", "B", 150, 80) for g in _two_seasons()]
    changed.append(_g("c4", 2026, 410, "A", "B", 80, 150))
    after = _by_id(M.build_season_isolated_features(changed))
    for gid in ("c1", "c2"):
        assert after[gid].values == base[gid].values
    assert after["c3"].values == base["c3"].values  # its own result is the label, not a feature


def test_same_day_finals_do_not_enter_same_day_features():
    games = _two_seasons() + [_g("c2b", 2026, 402, "A", "C", 100, 90)]
    games += [_g("pc", 2025, 10, "C", "B", 100, 90)]
    rows = _by_id(M.build_season_isolated_features(games))
    assert rows["c2"].away_games_prior == 1 and rows["c2b"].home_games_prior == 1


def test_previous_season_result_changes_current_features():
    base = _by_id(M.build_season_isolated_features(_two_seasons()))["c1"]
    games = [g if g.game_id != "p0" else _g("p0", 2025, 0, "A", "B", 90, 100) for g in _two_seasons()]
    after = _by_id(M.build_season_isolated_features(games))["c1"]
    assert after.values[0] == pytest.approx(2 / 3)


def test_rest_days_cross_season_and_cap():
    r = _by_id(M.build_season_isolated_features(_two_seasons()))
    assert r["c1"].values[4:6] == (float(M.REST_CAP_DAYS),) * 2
    assert r["c2"].values[4:8] == (1.0, 1.0, 0.0, 0.0)


def test_wnba_rejected_and_cannot_execute():
    with pytest.raises(ValueError):
        M.build_season_isolated_features([], "WNBA")
    assert M.can_execute is False
    assert M.FEATURE_SCHEMA_VERSION == "NBA_SEASON_ISOLATED_SHRUNK_FORM_V1"


def _importers(module: str) -> set[str]:
    engine = Path(__file__).resolve().parent
    pattern = re.compile(rf"^\s*(from|import)\s+(v17\.)?{module}\b|^\s*from\s+v17\s+import\s+.*\b{module}\b", re.M)
    return {
        path.relative_to(engine).as_posix() for path in engine.rglob("*.py")
        if not path.name.startswith("test_")
        and pattern.search(path.read_text(encoding="utf-8", errors="ignore"))
    }


def test_season_isolated_features_have_only_the_approved_importers():
    # Exact sets: any new importer needs a deliberate change here.
    assert _importers("nba_season_isolated_features") == {
        "scripts/nba_locked_cohort_challenger_replay.py",
        "scripts/fit_nba_season_isolated_challenger.py",
        "v17/nba_challenger_forward_shadow.py",
        # Daily NBA fits, owner decision 2026-12-21. Their models stay inactive.
        "nba_fit_corpus_window.py",
    }
    # The research lane itself is reached only by the maintenance hook.
    assert _importers("nba_challenger_forward_shadow") == {
        "scripts/fit_nba_season_isolated_challenger.py",
        "v17/basketball_model_maintenance.py",
    }


def _replay_module():
    import importlib.util
    path = Path(__file__).resolve().parent / "scripts" / "nba_locked_cohort_challenger_replay.py"
    spec = importlib.util.spec_from_file_location("nba_locked_cohort_challenger_replay", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_replay_window_defaults_to_last_three_seasons():
    R = _replay_module()
    assert R.DEFAULT_FIRST_SEASON == 2024
    assert R.train_seasons(2024) == frozenset({2025})
    assert R.train_seasons(2020) == frozenset({2021, 2022, 2023, 2024, 2025})
    assert not (R.train_seasons(2024) & (R.CAL | R.LOCK))
    for bad in (2019, 2025):
        with pytest.raises(ValueError):
            R.train_seasons(bad)
    assert R.can_execute is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
