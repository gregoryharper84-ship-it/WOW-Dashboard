"""NBA POINTS opportunity-first challenger: as-of inputs, typed holds, wired nowhere (#1988)."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import pytest

from v17 import nba_opportunity_points_challenger as model

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "nba_opportunity_points"
ARTIFACT = json.loads((DATA / "artifact.json").read_text())
TYPICAL = {"min3": 31, "min10": 31, "min_ewm": 31, "min_season": 31, "min_start": 31, "min_sd10": 5, "foul_rate": .077,
           "r_fg2": .24, "r_fg3": .15, "r_ft": .10, "s_fg2": .24, "s_fg3": .15, "s_ft": .10, "start10": 1, "vac_min": 0,
           "vac_att": 0, "vac_pos_min": 0, "costar_att": 1.95, "missed_prev_min": 0, "p_fg2": .547, "p_fg3": .361, "p_ft": .783,
           "opp_fg2": 0, "opp_fg3": 0, "opp_ft": 0, "opp_p2": .543, "opp_p3": .36, "exp_margin": 0, "abs_margin": 6,
           "exp_total": 228, "rest": 2, "b2b": 0, "home": .5}


def score(line=16.5, artifact=ARTIFACT, **change):
    return model.exact_line_probability(artifact, features={**TYPICAL, **change}, line=line, event_id="E1", player_id="P1")


def mean(**change):
    return float(model.expected(ARTIFACT, model.vector({**TYPICAL, **change}))["mean"])


def test_artifact_and_benchmark_are_the_frozen_ones():
    fit = json.loads((DATA / "fit_report.json").read_text())
    assert sha256((DATA / "artifact.json").read_bytes()).hexdigest() == fit["artifact_sha256"]
    assert tuple(ARTIFACT["features"]) == model.FEATURES and ARTIFACT["seed"] == model.SEED
    bench = json.loads((DATA / "benchmark_3423_points.json").read_text())
    assert bench["source_pr"] == 3423 and bench["role"] == "RESEARCH_BENCHMARK_UNCHANGED"


def test_same_row_gives_the_same_draws_and_another_row_does_not():
    x = model.vector(TYPICAL)
    a = model.simulate(ARTIFACT, x, event_id="E1", player_id="P1")
    assert (a == model.simulate(ARTIFACT, x, event_id="E1", player_id="P1")).all()
    assert (a != model.simulate(ARTIFACT, x, event_id="E2", player_id="P1")).any()


def test_probabilities_normalize_and_fall_as_the_line_rises():
    outs = [score(line) for line in (9.5, 14.5, 15, 16.5, 24.5)]
    for out in outs:
        assert out["P(MORE)"] + out["P(LESS)"] + out["P(PUSH)"] == pytest.approx(1)
        assert out["can_execute"] is out["probability_publishable"] is out["rank_eligible"] is False
        assert out["calibrated_probability"] is out["calibrated_lower_bound"] is None
    more = [out["P(MORE)"] for out in outs]
    assert more == sorted(more, reverse=True) and outs[2]["P(PUSH)"] > 0 and outs[3]["P(PUSH)"] == 0


@pytest.mark.parametrize("change", [
    {"min3": 36, "min10": 36, "min_ewm": 36, "min_season": 36, "min_start": 36},   # dynamic minutes
    {"r_fg2": .32, "s_fg2": .32}, {"r_fg3": .22, "s_fg3": .22}, {"r_ft": .17, "s_ft": .17},   # opportunity
    {"vac_min": 34, "vac_att": 20},                                                  # role: a usual starter is out
    {"p_fg2": .62, "p_fg3": .40, "p_ft": .88},                                       # conversion
    {"opp_p2": .57, "opp_p3": .38, "opp_fg2": .08},                                  # matchup
    {"exp_total": 238},                                                              # game script
])
def test_each_input_group_moves_the_mean_the_right_way(change):
    assert mean(**change) > mean() + 0.02


@pytest.mark.parametrize("name", model.FEATURES)
@pytest.mark.parametrize("bad", [None, float("nan"), True])
def test_a_missing_input_holds_with_a_typed_reason(name, bad):
    with pytest.raises(model.OpportunityInputError, match=name) as held:
        score(**{name: bad})
    assert held.value.code == "MODEL_INPUTS_INSUFFICIENT"


def test_authority_flags_and_schema_are_checked():
    for key, value in (("can_execute", True), ("features", ["min3"]), ("model_family", "X")):
        bad = deepcopy(ARTIFACT); bad[key] = value
        with pytest.raises(ValueError, match="ARTIFACT_INVALID"):
            score(artifact=bad)


def _season(n_days=16):
    pd = pytest.importorskip("pandas")
    rng, rows = np.random.default_rng(1), []
    for i in range(n_days):
        day = f"2026-11-{i + 1:02d}"
        for team, opp in ((1, 2), (2, 1)):
            for slot in range(8):
                a3, a2, ft = rng.integers(1, 9), rng.integers(2, 12), rng.integers(0, 8)
                m3, m2, mf = rng.binomial(a3, .36), rng.binomial(a2, .54), rng.binomial(ft, .78)
                rows.append(dict(game_id=100 + i, season=2027, game_date=day, season_type=2, athlete_id=team * 10 + slot,
                    athlete_display_name=f"P{team}{slot}", team_id=team, opponent_team_id=opp, home_away="home" if team == 1 else "away",
                    team_score=110 + team, opponent_team_score=113 - team, minutes=float(rng.integers(12, 38)), fouls=2.0,
                    points=float(2 * m2 + 3 * m3 + mf), starter=slot < 5, day=day, pos="GFC"[slot % 3], fg3a=float(a3), fg3m=float(m3),
                    fg2a=float(a2), fg2m=float(m2), fta=float(ft), ftm=float(mf)))
    return pd.DataFrame(rows)


def _features(frame):
    sys.path.insert(0, str(ROOT / "scripts"))
    from nba_opportunity_points_features import build
    r = build(frame)
    return r[r.day == "2026-11-13"].set_index("athlete_id")[list(model.FEATURES)]


def test_same_day_and_later_results_cannot_change_a_pregame_feature():
    frame = _season(); before = _features(frame)
    late = frame.day >= "2026-11-13"
    for col in ("minutes", "points", "fg2a", "fg2m", "fg3a", "fg3m", "fta", "ftm", "fouls", "team_score", "opponent_team_score"):
        frame.loc[late, col] = frame.loc[late, col] * 3 + 7
    after = frame.day > "2026-11-13"
    frame.loc[after, "starter"] = frame.loc[after, "athlete_id"] % 10 >= 3   # a different five on every later day
    assert len(before) == 10 and (_features(frame) == before).all().all()


def test_earlier_results_and_tonights_lineup_do_change_features():
    frame = _season(); before = _features(frame)
    changed = frame.copy(); changed.loc[changed.day == "2026-11-12", "minutes"] += 6
    assert (_features(changed).min3 > before.min3).all()
    swap = frame.copy(); tonight = (swap.day == "2026-11-13") & (swap.team_id == 1)
    swap.loc[tonight & (swap.athlete_id == 10), "starter"] = False
    swap.loc[tonight & (swap.athlete_id == 15), "starter"] = True
    assert (before.vac_min == 0).all() and _features(swap).loc[11, "vac_min"] > 0


def test_no_runtime_module_imports_the_challenger():
    users = {p.name for p in ROOT.rglob("*.py") if "nba_opportunity_points" in p.read_text(errors="ignore")} - {
        "nba_opportunity_points_v2_refit.py", "test_nba_opportunity_points_v2.py", "nba_opportunity_points_v2.py"}
    assert users == {"nba_opportunity_points_refit.py", "nba_opportunity_points_offers.py", "test_nba_opportunity_points_challenger.py"}


def test_the_failed_rule_and_the_verdict_are_recorded():
    report = json.loads((DATA / "holdout_report.json").read_text())
    assert report["verdict"] == "NOT_SUPPORTED" and report["can_execute"] is False
    assert [name for name, ok in report["rules"].items() if not ok] == ["H5_calibration_slope_0.8_to_1.2"]
    assert json.loads((DATA / "used_offers_summary.json").read_text())["status"] == "USED_OFFERS_DESCRIPTIVE_ONLY"
