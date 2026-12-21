"""The NBA forward scorecard must not hide model versions in one average (#1950)."""
import pytest

from v17 import nba_candidate_forward_shadow as lane


class _View:
    def __init__(self, rows):
        self.rows, self.columns = rows, ()

    def table(self, name):
        assert name == lane.VERIFIED_VIEW
        return self

    def select(self, columns):
        self.columns = tuple(columns.split(","))
        return self

    def order(self, _):
        return self

    def range(self, start, end):
        self.window = slice(start, end + 1)
        return self

    def execute(self):
        # Like PostgREST, return only the selected columns.
        page = sorted(self.rows, key=lambda r: r["official_event_id"])[self.window]
        self.data = [{k: r[k] for k in self.columns} for r in page]
        return self


def _row(i, version, calibrator, p, outcome):
    return {"official_event_id": f"espn-{i}", "model_artifact_version": version,
            "calibrator_version": calibrator, "home_win_probability": p, "outcome": outcome}


ROWS = [
    _row(1, "M1", "C1", 0.6, 1), _row(2, "M1", "C1", 0.7, 0), _row(3, "M1", "C1", 0.4, 0),
    _row(4, "M1", "C2", 0.9, 1),
    _row(5, "M2", "C3", 0.2, 1),
]


def test_each_model_and_calibrator_pair_is_scored_on_its_own_games():
    out = lane.scorecard(_View(ROWS))
    parts = {(v["model_artifact_version"], v["calibrator_version"]): v for v in out["by_version"]}
    assert {k: v["graded_n"] for k, v in parts.items()} == {("M1", "C1"): 3, ("M1", "C2"): 1, ("M2", "C3"): 1}
    assert parts[("M1", "C1")]["brier"] == pytest.approx((0.16 + 0.49 + 0.16) / 3)
    assert parts[("M2", "C3")]["brier"] == pytest.approx(0.64)
    assert out["by_version"][0]["graded_n"] == 3  # largest cohort first


def test_pooled_figures_are_unchanged_and_the_parts_add_up():
    out = lane.scorecard(_View(ROWS))
    assert out["graded_n"] == 5 == sum(v["graded_n"] for v in out["by_version"])
    assert out["brier"] == pytest.approx((0.16 + 0.49 + 0.16 + 0.01 + 0.64) / 5)
    assert out["brier"] == pytest.approx(sum(v["brier"] * v["graded_n"] for v in out["by_version"]) / 5)
    assert out["mean_home_win_probability"] == pytest.approx(0.56)
    assert out["observed_home_win_rate"] == pytest.approx(0.6)


def test_a_grade_without_its_version_fails_typed():
    rows = [*ROWS, _row(6, "", "C1", 0.5, 1)]
    with pytest.raises(lane.NBACandidateForwardShadowError) as err:
        lane.scorecard(_View(rows))
    assert err.value.code == "NBA_CANDIDATE_GRADE_VERSION_MISSING"
    assert err.value.typed_failure == "MODEL_OUTPUT_INVALID"
