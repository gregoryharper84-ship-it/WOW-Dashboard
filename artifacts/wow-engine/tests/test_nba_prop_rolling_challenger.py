"""NBA rolling prop challenger: uses the snapshot, fails closed, is wired nowhere (#1988)."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from v17 import nba_prop_rolling_challenger as challenger

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "nba_prop_rolling_refit"
ARTIFACT = json.loads((DATA / "artifact.json").read_text())


def log(points=20, minutes=34, n=10):
    return [{"date": f"2026-12-{20 - i:02d}", "game_id": f"G{i}", "minutes": str(minutes),
             "components": {"PTS": points + i % 3, "REB": 5, "AST": 4}} for i in range(n)]


def score(box, stat="PRA", line=29.5):
    return challenger.exact_line_probability(ARTIFACT, box_score_log=box, stat_type=stat, line=line)


def test_the_recent_games_change_the_probability():
    # The served candidate returns one number for a player and line whatever the history is.
    cold, hot = score(log(points=12)), score(log(points=30))
    assert hot["P(MORE)"] > cold["P(MORE)"] + 0.3


@pytest.mark.parametrize("stat", sorted(ARTIFACT["models"]))
def test_probabilities_are_normalized_and_monotone(stat):
    outs = [score(log(), stat, line) for line in (4, 4.5, 5.5, 6.5)]
    for out in outs:
        assert out["P(MORE)"] + out["P(LESS)"] + out["P(PUSH)"] == pytest.approx(1)
        assert out["can_execute"] is out["probability_publishable"] is out["rank_eligible"] is False
        assert out["calibrated_probability"] is out["calibrated_lower_bound"] is None
    more = [out["P(MORE)"] for out in outs]
    assert more == sorted(more, reverse=True) and outs[1]["P(PUSH)"] == 0


def test_game_order_does_not_matter_but_recency_does():
    box = log()
    assert score(box) == score(list(reversed(box)))


def _bad(change):
    box = log(); change(box); return box


@pytest.mark.parametrize("box,reason", [
    (log(n=9), "TEN_PRIOR_GAMES_REQUIRED"), (None, "TEN_PRIOR_GAMES_REQUIRED"),
    (_bad(lambda b: b[0]["components"].pop("REB")), "STAT_COMPONENT_MISSING"),
    (_bad(lambda b: b[0].update(minutes="0")), "HISTORY_VALUE_INVALID"),
    (_bad(lambda b: b[0].update(minutes=None)), "HISTORY_VALUE_INVALID"),
    (_bad(lambda b: b[0]["components"].update(PTS="nan")), "HISTORY_VALUE_INVALID"),
    (_bad(lambda b: b[0].update(date="soon")), "HISTORY_DATE_INVALID"),
    (_bad(lambda b: b[0].update(game_id="G1")), "HISTORY_GAME_NOT_UNIQUE"),
])
def test_missing_history_holds_and_never_uses_a_league_mean(box, reason):
    with pytest.raises(challenger.RollingInputError, match=reason) as held:
        score(box)
    assert held.value.code == "MODEL_INPUTS_INSUFFICIENT"


def test_points_needs_only_points():
    box = log()
    for game in box:
        game["components"] = {"PTS": game["components"]["PTS"]}
    assert 0 < score(box, "POINTS", 20.5)["P(MORE)"] < 1


def test_authority_flags_are_checked():
    bad = deepcopy(ARTIFACT); bad["can_execute"] = True
    with pytest.raises(ValueError, match="ARTIFACT_INVALID"):
        challenger.exact_line_probability(bad, box_score_log=log(), stat_type="PRA", line=29.5)


def test_artifact_is_the_frozen_one_and_the_verdict_is_recorded():
    fit = json.loads((DATA / "fit_report.json").read_text())
    graded = json.loads((DATA / "graded_report.json").read_text())
    assert sha256((DATA / "artifact.json").read_bytes()).hexdigest() == fit["artifact_sha256"]
    assert graded["verdict"] == "NOT_SUPPORTED" and graded["rules"]["below_coin_flip"] is False


def test_no_runtime_module_imports_the_challenger():
    users = [p.name for p in ROOT.rglob("*.py") if "nba_prop_rolling_challenger" in p.read_text(errors="ignore")]
    assert sorted(users) == ["nba_prop_rolling_refit.py", "test_nba_prop_rolling_challenger.py"]
