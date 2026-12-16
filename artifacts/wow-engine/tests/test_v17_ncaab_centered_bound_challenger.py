from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pytest

from v17 import forward_bound_calibrator as frozen
from v17.experiments import ncaab_centered_bound_challenger as challenger
from v17.forward_evidence import bound_lower_bound

BINS = frozen.load_frozen(frozen.NCAAB_BOUND_CALIBRATOR_ID)["bins"]
GRID = np.linspace(0.5, 0.9999, 2001)


def test_incumbent_arm_is_the_production_mapping():
    for p in GRID:
        assert challenger.incumbent(float(p), BINS)[0] == bound_lower_bound({"HOME": p, "AWAY": 1.0 - p}, BINS)[1]


def test_incumbent_defect_exists_and_challenger_removes_it():
    old = [challenger.incumbent(float(p), BINS) for p in GRID]
    assert any(low > p for (low, _), p in zip(old, GRID)) and any(high < p for (_, high), p in zip(old, GRID))
    for p in GRID:
        low, high = challenger.centered(float(p), BINS)
        assert 0.0 < low <= p <= high <= 1.0


def test_challenger_equals_incumbent_at_a_bin_mean():
    for row in BINS:
        assert challenger.centered(row["raw_mean"], BINS) == pytest.approx((row["wilson_lower"], row["wilson_upper"]))


def test_margin_never_turns_negative_when_a_bin_beats_its_forecast():
    row = {"bin_index": 0, "raw_mean": 0.6, "wilson_lower": 0.65, "wilson_upper": 0.75}
    assert challenger.centered(0.6, [row])[0] == 0.6
    row = {"bin_index": 0, "raw_mean": 0.6, "wilson_lower": 0.45, "wilson_upper": 0.55}
    assert challenger.centered(0.6, [row])[1] == 0.6


def test_selected_side_matches_the_gate_including_ties():
    p, hit = challenger.selected(np.asarray([0.7, 0.2, 0.5]), np.asarray([1, 1, 0]))
    assert p.tolist() == pytest.approx([0.7, 0.8, 0.5]) and hit.tolist() == [1.0, 0.0, 0.0]


def _part(seed: int, shift: float = 0.0):
    rng = np.random.default_rng(seed)
    p = rng.uniform(0.5, 0.999, 3000)
    hit = (rng.uniform(size=3000) < p + shift).astype(float)
    return p, hit, np.asarray([f"2026-01-{1 + i % 28:02d}" for i in range(3000)])


def test_calibrated_forecasts_are_supported_and_never_promoted():
    report = challenger.run({"a": _part(1), "b": _part(2)}, BINS)
    assert report["decision"] == "SUPPORTED_FOR_REVIEW" and report["promotion_authorized"] is False
    assert report["can_execute"] is False and report["probability_publishable"] is False


def test_overconfident_forecasts_are_not_supported():
    report = challenger.run({"a": _part(1), "b": _part(2, shift=-0.1)}, BINS)
    assert report["decision"] == "NOT_SUPPORTED"
    assert report["checks"]["gap_at_least_zero"] is False and report["checks"]["no_band_bound_too_high"] is False


def test_each_check_can_refuse_alone():
    report = challenger.run({"a": _part(1), "b": _part(2)}, BINS)
    breaks = {
        "intervals_contain_their_forecast": lambda s, p: s["a"]["challenger"].update(upper_below_forecast=1),
        "gap_at_least_zero": lambda s, p: s["b"]["challenger"].update(gap=-0.001),
        "gap_ci_above_gate_floor": lambda s, p: s["b"]["challenger"].update(gap_ci95=[-0.031, 0.1]),
        "no_band_bound_too_high": lambda s, p: p["challenger"]["bands"][0].update(bound_too_high=True),
        "top_bin_not_worse": lambda s, p: p["challenger"]["bands"][-1].update(gap=-0.5),
    }
    for name, change in breaks.items():
        slices, pooled = copy.deepcopy(report["slices"]), copy.deepcopy(report["pooled"])
        change(slices, pooled)
        result = challenger.decide(slices, pooled)
        assert [key for key, ok in result["checks"].items() if not ok] == [name]
        assert result["decision"] == "NOT_SUPPORTED"


def test_bands_cover_every_game_once():
    report = challenger.evaluate(*_part(3), BINS)
    assert sum(band["n"] for band in report["challenger"]["bands"]) == 3000
    assert [band["in_top_bin"] for band in report["challenger"]["bands"]][-3:] == [False, True, True]


def test_post_hoc_envelope_is_never_looser_than_the_incumbent():
    for p in GRID:
        (old_low, old_high), (low, high) = challenger.incumbent(float(p), BINS), challenger.envelope(float(p), BINS)
        assert 0.0 < low <= old_low and old_high <= high <= 1.0 and low < p < high


def test_committed_report_keeps_the_pre_registered_decision():
    path = Path(__file__).resolve().parents[1] / "data" / "wow_ncaab_centered_bound_replay_report_v1.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["protocol"] == challenger.PROTOCOL
    assert challenger.decide(report["slices"], report["pooled"])["checks"] == report["checks"]
    assert report["decision"] == "NOT_SUPPORTED" and report["checks"]["top_bin_not_worse"] is False
    assert report["post_hoc"]["status"] == "POST_HOC_NOT_PRE_REGISTERED"
    assert report["reproduced"]["bins_sha256"] == frozen.load_frozen(frozen.NCAAB_BOUND_CALIBRATOR_ID)["bins_sha256"]
