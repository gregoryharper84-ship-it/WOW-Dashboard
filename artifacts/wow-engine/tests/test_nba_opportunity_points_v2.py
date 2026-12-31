"""NBA POINTS opportunity-first version 2: tempered odds, strict lineups, wired nowhere (#1988)."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import pytest

from tests.test_nba_opportunity_points_challenger import ARTIFACT as FIRST, TYPICAL, _season
from v17 import nba_opportunity_points_challenger as v1
from v17 import nba_opportunity_points_v2 as v2

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "nba_opportunity_points_v2"
ARTIFACT = json.loads((DATA / "artifact.json").read_text())


def both(line):
    args = dict(features=TYPICAL, line=line, event_id="E1", player_id="P1")
    return v1.exact_line_probability(FIRST, **args), v2.exact_line_probability(ARTIFACT, **args)


def test_frozen_artifact_differs_from_version_1_only_by_the_temper():
    fit = json.loads((DATA / "fit_report.json").read_text())
    assert sha256((DATA / "artifact.json").read_bytes()).hexdigest() == fit["artifact_sha256"]
    for key in ("minutes", "rate", "conversion", "scale", "minutes_spread", "minutes_residuals", "own_variance", "shared_variance"):
        assert ARTIFACT[key] == FIRST[key]
    assert ARTIFACT["temper"] == .89 == json.loads((DATA / "select_report.json").read_text())["temper"]
    assert ARTIFACT["blocks"]["temper"][1] < "2026-10-01" and ARTIFACT["blocks"]["tune"][1] < "2026-12-01"


@pytest.mark.parametrize("line", [6.5, 12.5, 15, 16.5, 22.5, 30.5])
def test_temper_moves_toward_half_keeps_push_and_normalizes(line):
    first, second = both(line)
    a, b = (o["P(MORE)"] / (o["P(MORE)"] + o["P(LESS)"]) for o in (first, second))
    assert abs(b - .5) < abs(a - .5) and (b - .5) * (a - .5) > 0
    assert second["P(PUSH)"] == pytest.approx(first["P(PUSH)"])
    assert second["P(MORE)"] + second["P(LESS)"] + second["P(PUSH)"] == pytest.approx(1)
    assert second["can_execute"] is second["probability_publishable"] is second["rank_eligible"] is False
    assert second["calibrated_probability"] is second["calibrated_lower_bound"] is None


def test_probability_still_falls_as_the_line_rises():
    more = [both(line)[1]["P(MORE)"] for line in np.arange(5.5, 32, 1)]
    assert more == sorted(more, reverse=True)


@pytest.mark.parametrize("key,value", [("can_execute", True), ("temper", 0), ("temper", 1.2), ("model_family", v1.MODEL_FAMILY)])
def test_a_changed_artifact_is_refused(key, value):
    bad = deepcopy(ARTIFACT); bad[key] = value
    with pytest.raises(ValueError, match="ARTIFACT_INVALID"):
        v2.exact_line_probability(bad, features=TYPICAL, line=16.5, event_id="E1", player_id="P1")


def test_missing_input_holds():
    with pytest.raises(v2.OpportunityInputError) as held:
        v2.exact_line_probability(ARTIFACT, features={**TYPICAL, "vac_min": None}, line=16.5, event_id="E1", player_id="P1")
    assert held.value.code == "MODEL_INPUTS_INSUFFICIENT"


OK = ["confirmed"] * 5


@pytest.mark.parametrize("ids,statuses,reason", [
    ("ABCD", OK[:4], "NOT_FIVE"), ("ABCDEF", ["confirmed"] * 6, "NOT_FIVE"), (None, None, "NOT_FIVE"), ("ABCDE", OK[:4], "NOT_FIVE"),
    ("ABCDE", OK[:4] + ["expected"], "NOT_CONFIRMED"), ("ABCDE", OK[:4] + [None], "NOT_CONFIRMED"), ("ABCDE", OK[:4] + [True], "NOT_CONFIRMED"),
    ("ABCDD", OK, "IDENTITY"), (["A", "B", "C", "D", None], OK, "IDENTITY"), (["A", "B", "C", "D", " "], OK, "IDENTITY"),
])
def test_only_five_distinct_confirmed_starters_pass(ids, statuses, reason):
    assert v2.confirmed_five("ABCDE", OK) == tuple("ABCDE")
    with pytest.raises(v2.OpportunityInputError, match=reason):
        v2.confirmed_five(ids, statuses)


@pytest.mark.parametrize("change,reason", [("null", "NOT_BOOLEAN"), ("text", "NOT_BOOLEAN"), ("four", "NOT_FIVE"), ("six", "NOT_FIVE")])
def test_history_rows_refuse_bad_starter_labels(change, reason):
    sys.path.insert(0, str(ROOT / "scripts"))
    from nba_opportunity_points_features import build
    frame = _season(); frame["starter"] = frame["starter"].astype(object); i = frame.index[0]
    if change in ("null", "text"): frame.at[i, "starter"] = None if change == "null" else "False"
    elif change == "four": frame.at[i, "starter"] = False
    else: frame.at[frame.index[5], "starter"] = True
    with pytest.raises(ValueError, match=reason):
        build(frame)


def test_no_runtime_module_imports_version_2():
    users = {p.name for p in ROOT.rglob("*.py") if "nba_opportunity_points_v2" in p.read_text(errors="ignore")}
    assert users == {"nba_opportunity_points_v2_refit.py", "test_nba_opportunity_points_v2.py", "test_nba_opportunity_points_challenger.py"}
