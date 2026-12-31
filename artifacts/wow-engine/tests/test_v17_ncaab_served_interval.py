"""The interval served with a frozen NCAAB forecast (#1391, Class C)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

import test_v17_forward_capture_serving as base
import test_v17_ncaab_certificate_reader as certs
from v17 import forward_bound_calibrator as frozen
from v17 import ncaab_certificate_reader as reader
from v17 import ncaab_served_interval as served
from v17.experiments import ncaab_centered_bound_challenger as research
from v17.experiments import ncaab_envelope_fresh_games as fresh
from v17.forward_evidence import ForwardEvidenceBlocked, bound_lower_bound

isolated = base.isolated  # the serving suite's autouse isolation
BINS = frozen.load_frozen(frozen.NCAAB_BOUND_CALIBRATOR_ID)["bins"]
GRID = [float(p) for p in np.linspace(0.5, 0.9999, 2001)]


@pytest.mark.parametrize("home_selected", [True, False])
def test_the_served_rule_is_the_one_that_was_tested(home_selected):
    for p in GRID[1:]:
        side, lower, upper = served.served_interval(
            {"HOME": p, "AWAY": 1.0 - p} if home_selected else {"HOME": 1.0 - p, "AWAY": p}, BINS)
        assert side == ("HOME" if home_selected else "AWAY")
        assert (lower, upper) == pytest.approx(research.envelope(p, BINS), abs=1e-12)


def test_every_forecast_is_inside_and_no_lower_bound_goes_up():
    for p in GRID:
        probabilities = {"HOME": p, "AWAY": 1.0 - p}
        _, lower, upper = served.served_interval(probabilities, BINS)
        assert 0.0 < lower <= p <= upper <= 1.0
        assert lower <= bound_lower_bound(probabilities, BINS)[1]


@pytest.mark.parametrize("change", [
    {"wilson_upper": None}, {"wilson_upper": float("nan")}, {"wilson_upper": 1.2}, {"wilson_upper": 0.6},
    {"raw_mean": float("nan")},
])
def test_an_unusable_bin_fails_closed(change):
    row = {"bin_index": 0, "raw_mean": 0.7, "wilson_lower": 0.65, "wilson_upper": 0.75, **change}
    with pytest.raises(ForwardEvidenceBlocked):
        served.served_interval({"HOME": 0.7, "AWAY": 0.3}, [row])


@pytest.mark.parametrize("field", ["raw_mean", "bin_index", "wilson_lower", "wilson_upper"])
@pytest.mark.parametrize("value", ["missing", None, "x"])
def test_a_malformed_table_is_a_typed_failure(field, value):
    bins = [dict(row) for row in BINS]
    for row in bins:
        row.pop(field)
        if value != "missing":
            row[field] = value
    with pytest.raises(ForwardEvidenceBlocked) as caught:
        served.served_interval({"HOME": 0.69, "AWAY": 0.31}, bins)
    assert caught.value.code == "NCAAB_SERVED_INTERVAL_BIN_INVALID"


def test_bin_edges_ties_and_the_away_side_stay_inside_their_interval():
    points = [0.5]
    for low, high in zip(BINS, BINS[1:]):
        middle = (low["raw_mean"] + high["raw_mean"]) / 2.0
        points += [middle, math.nextafter(middle, 0.0), math.nextafter(middle, 1.0), low["raw_max"], high["raw_min"]]
    for p in points:
        for probabilities in ({"HOME": p, "AWAY": 1.0 - p}, {"HOME": 1.0 - p, "AWAY": p}):
            side, lower, upper = served.served_interval(probabilities, BINS)
            assert lower <= probabilities[side] <= upper
    assert served.served_interval({"HOME": 0.5, "AWAY": 0.5}, BINS)[0] == "HOME"


@pytest.mark.parametrize("p,why", [(0.928, "bound above it"), (0.69, "bin top below it"), (0.64, "already inside")])
def test_served_row_shows_the_rule_and_the_frozen_bound_it_started_from(p, why):
    row, _ = certs._score({"ok": False, "code": certs.NOT_CERTIFIED}, certs._tables(p))
    probabilities = {"HOME": p, "AWAY": 1.0 - p}
    _, lower, _ = served.served_interval(probabilities, BINS)
    assert row["selected_calibrated_probability"] == p
    assert row["selected_calibrated_lower_bound"] == row["calibrated_home_lower_bound"] == lower <= p
    assert row["frozen_bin_wilson_lower"] == bound_lower_bound(probabilities, BINS)[1] >= lower
    assert row["interval_rule"] == served.INTERVAL_RULE_ID
    assert row["lower_bound_status"] == "FROZEN_BIN_ENVELOPE"
    assert "FORWARD_CAPTURE_BOUND_EXCEEDS_PROBABILITY" not in row["blockers"]
    certs._assert_research_hold(row, certs.NOT_CERTIFIED)


@pytest.mark.parametrize("p", [0.928, 0.69, 0.5001])
def test_a_certificate_for_this_rule_covers_games_the_old_range_held(p):
    row, _ = certs._score(certs._certificate(), certs._tables(p))
    assert row["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert row["model_probability_publishable"] is True
    assert (row["selected_calibrated_lower_bound"], row["selected_calibrated_upper_bound"]) == (
        served.served_interval({"HOME": p, "AWAY": 1.0 - p}, BINS)[1:])
    assert row["probability_publishable"] is row["rank_eligible"] is row["can_execute"] is False


def test_a_certificate_for_the_old_input_contract_does_not_cover_the_new_rule():
    row, _ = certs._score(certs._certificate(input_contract_version="NCAAB_IMMUTABLE_FORWARD_CAPTURE_V1"))
    certs._assert_research_hold(row, "NCAAB_CERTIFICATE_IDENTITY_MISMATCH")
    assert row["certificate_mismatched_fields"] == ["input_contract_version"]
    assert served.INTERVAL_RULE_ID in reader.INPUT_CONTRACT_VERSION


def test_the_stored_bound_must_still_match_the_frozen_table():
    tables = certs._tables(0.64)
    probabilities = {"HOME": 0.64, "AWAY": 0.36}
    tables["wow_v17_forward_evidence_captures"][0]["calibrated_lower_bound"] = (
        served.served_interval(probabilities, BINS)[1])  # already widened: not what the capture guard stores
    with pytest.raises(base.HTTPException) as caught:
        certs._score(certs._certificate(), tables)
    assert "FORWARD_CAPTURE_BOUND_MISMATCH" in str(caught.value.detail)


def test_an_unusable_interval_keeps_the_forecast_off_the_board(monkeypatch):
    def broken(*_args):
        raise ForwardEvidenceBlocked("NCAAB_SERVED_INTERVAL_BIN_INVALID")

    monkeypatch.setattr(base.serving, "served_interval", broken)
    with pytest.raises(base.HTTPException) as caught:
        certs._score({"ok": False, "code": certs.NOT_CERTIFIED}, certs._tables(0.69))
    assert "FORWARD_CAPTURE_BOUND_UNAVAILABLE" in str(caught.value.detail)


def test_ncaaf_keeps_its_frozen_bound():
    out = base._score("NCAAF", base._tables("NCAAF"))
    assert out["lower_bound_status"] == "FROZEN_SELECTED_SIDE" and "interval_rule" not in out


def _evidence():
    path = Path(__file__).resolve().parents[1] / "data" / "wow_ncaab_envelope_fresh_games_v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_committed_fresh_games_result_recomputes():
    document = _evidence()
    again = json.loads(json.dumps(fresh.build_report(document["rows"])))
    stored = document["report"]
    assert again["protocol"] == stored["protocol"] and again["checks"] == stored["checks"]
    assert again["decision"] == stored["decision"] == "SUPPORTED_FOR_REVIEW"
    assert stored["promotion_authorized"] is stored["can_execute"] is stored["probability_publishable"] is False
    for part in ("fresh_games", "all_live_games"):
        for arm in ("incumbent", "envelope"):
            assert again[part][arm]["gap"] == pytest.approx(stored[part][arm]["gap"], abs=1e-12)
    assert (stored["fresh_games"]["envelope"]["n"], stored["all_live_games"]["envelope"]["n"]) == (216, 494)


def test_no_live_game_falls_outside_the_served_interval():
    for _, _, p_home, _, stored in _evidence()["rows"]:
        side, lower, upper = served.served_interval({"HOME": p_home, "AWAY": 1.0 - p_home}, BINS)
        assert lower <= max(p_home, 1.0 - p_home) <= upper and lower <= stored + 1e-9


def test_a_row_with_another_stored_bound_is_refused():
    row = list(_evidence()["rows"][0])
    row[4] -= 0.01
    with pytest.raises(RuntimeError, match="NCAAB_FRESH_GAME_ROW_INVALID"):
        fresh.evaluate([row], BINS)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
