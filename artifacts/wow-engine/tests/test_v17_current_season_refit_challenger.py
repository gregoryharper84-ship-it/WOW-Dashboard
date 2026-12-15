from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from v17.binary_candidate_lifecycle import BinaryTrainingRow, train_binary_candidate
from v17.experiments import current_season_refit_challenger as exp

NAMES = ("a", "b")


def _rows(n=900, start="2024-10-01T20:00:00+00:00", step_hours=20, seed=3):
    rng = np.random.default_rng(seed)
    t0 = datetime.fromisoformat(start)
    rows, seasons = [], []
    for i in range(n):
        t = t0 + timedelta(hours=step_hours * i)
        a, b = rng.normal(size=2)
        win = rng.random() < 1 / (1 + np.exp(-(0.8 * a - 0.4 * b)))
        rows.append(BinaryTrainingRow(f"g{i}", t.isoformat(), (t - timedelta(seconds=1)).isoformat(),
                                      bool(win), {"a": float(a), "b": float(b)}, "0" * 64))
        seasons.append(t.year + (t.month >= 8))
    return rows, seasons


def test_estimator_is_exactly_the_incumbents():
    rows, _ = _rows()
    candidate = train_binary_candidate(rows, model_family="X", feature_names=NAMES)
    ours = exp.fit_artifact(rows[: candidate.metrics.train_n], NAMES)
    for key in ("scaler_mean", "scaler_scale", "intercept", "coefficients"):
        assert ours[key] == candidate.artifact_payload[key]


def test_no_prediction_sees_its_own_week_or_an_unsettled_game(monkeypatch):
    rows, seasons = _rows()
    mask = [i >= 600 for i in range(len(rows))]
    seen = []
    real_fit, real_score = exp.fit_artifact, exp.score
    monkeypatch.setattr(exp, "fit_artifact", lambda r, n: (seen.append(max(x.event_start_time for x in r)), real_fit(r, n))[1])
    checked = []

    def scoring(artifact, block):
        first = min(datetime.fromisoformat(x.event_start_time) for x in block)
        monday = exp._week_start(first)
        assert datetime.fromisoformat(seen[-1]) <= monday - timedelta(hours=6)
        assert all(exp._week_start(datetime.fromisoformat(x.event_start_time)) == monday for x in block)
        checked.append(len(block))
        return real_score(artifact, block)

    monkeypatch.setattr(exp, "score", scoring)
    out = exp.walk_forward(rows, seasons, mask, NAMES, in_season=True)
    assert sum(checked) == sum(mask)
    assert np.isnan(out[:600]).all() and not np.isnan(out[600:]).any()


def test_changing_future_results_cannot_change_an_earlier_prediction():
    rows, seasons = _rows()
    mask = [i >= 600 for i in range(len(rows))]
    before = exp.walk_forward(rows, seasons, mask, NAMES, in_season=True)
    flipped = [r if i < 700 else BinaryTrainingRow(r.event_id, r.event_start_time, r.feature_as_of,
               not r.positive_outcome, r.features, r.source_manifest_sha256) for i, r in enumerate(rows)]
    after = exp.walk_forward(flipped, seasons, mask, NAMES, in_season=True)
    assert np.array_equal(before[600:700], after[600:700])
    assert not np.array_equal(before[720:], after[720:])


def test_ablation_never_uses_the_evaluated_season(monkeypatch):
    rows, seasons = _rows()
    target = max(seasons)
    owner = {r.event_id: s for r, s in zip(rows, seasons)}
    real = exp.fit_artifact
    monkeypatch.setattr(exp, "fit_artifact",
                        lambda r, n: (pytest.fail("leak") if any(owner[x.event_id] >= target for x in r) else real(r, n)))
    exp.walk_forward(rows, seasons, [s == target for s in seasons], NAMES, in_season=False)


def test_paired_sign_and_interval():
    y = np.tile([1.0, 0.0], 200)
    dates = [f"2026-01-{1 + i // 20:02d}" for i in range(400)]
    good, bad = np.where(y == 1, 0.7, 0.3), np.full(400, 0.5)
    result = exp.paired(good, bad, y, dates)
    assert result["brier_difference"] == pytest.approx(0.09 - 0.25)
    assert result["brier_difference_95"][1] < 0
    same = exp.paired(bad, bad, y, dates)
    assert same["brier_difference"] == 0 and same["brier_difference_95"] == [0, 0]


@pytest.mark.parametrize("change", [
    {"brier_difference_95": [-0.01, 0.0001]}, {"log_loss_difference": 0.001}, {"ece_difference": 0.011},
])
def test_every_rule_is_required(change):
    good = {"brier_difference": -0.004, "brier_difference_95": [-0.006, -0.002],
            "log_loss_difference": -0.01, "ece_difference": 0.0}
    assert exp.decide(good, good)["verdict"] == "SUPPORTED"
    assert exp.decide(good, good)["meets_governed_review_minimum"] is False
    assert exp.decide({**good, **change}, good)["verdict"] == "NOT_SUPPORTED"
    assert exp.decide(good, {**good, "brier_difference": 0.001})["verdict"] == "NOT_SUPPORTED"


def test_evaluation_may_not_overlap_the_incumbents_fit():
    rows, seasons = _rows()
    incumbent = exp.fit_artifact(rows[:650], NAMES)
    with pytest.raises(ValueError, match="overlap"):
        exp.run(rows, seasons, incumbent, evaluate_from=rows[600].event_start_time, current_season=max(seasons))


def test_report_is_inert():
    rows, seasons = _rows()
    incumbent = exp.fit_artifact(rows[:500], NAMES)
    report = exp.run(rows, seasons, incumbent, evaluate_from=rows[520].event_start_time, current_season=max(seasons))
    assert report["can_execute"] is False and report["probability_publishable"] is False
    assert report["decision"]["automatic_promotion"] is False
    assert report["challenger_artifact"]["training_rows"] == len(rows)


def test_committed_report_follows_the_committed_protocol():
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "data/wow_current_season_refit_replay_report_v1.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    for sport in ("NHL", "NCAAB"):
        result = report[sport]
        main = result["challenger_vs_incumbent"]
        assert result["protocol"] == exp.PROTOCOL
        assert result["decision"] == exp.decide(main["pooled"], main["current_2026_27"])
        assert result["decision"]["verdict"] == "NOT_SUPPORTED"
        assert result["incumbent"]["registered_parameter_max_difference"] <= 1e-12
        assert main["pooled"]["n"] == main["replay_2025_26"]["n"] + main["current_2026_27"]["n"]
    assert report["can_execute"] is False and report["probability_publishable"] is False
