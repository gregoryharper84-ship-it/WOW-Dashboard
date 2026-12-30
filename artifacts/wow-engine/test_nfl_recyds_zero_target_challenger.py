"""Research-only NFL receiving-yards challenger (#1939): cohort, rules, evidence, isolation."""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ENGINE = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE / "scripts"))

import nfl_recyds_zero_target_challenger as Z  # noqa: E402
import prop_calibration_adapters  # noqa: E402,F401
from nfl_prop_line_platt_calibration_adapter import (  # noqa: E402
    RECYDS_CALIBRATOR_VERSION,
    RECYDS_EVIDENCE_PATH,
    _probability_more,
    load_line_replay_calibrator,
    nfl_prop_line_platt_replay_adapter,
)

INCUMBENT_SHA256 = "2f0180244e00925c470b021ab91ea1c01504ada2bd461e4d0dc998dba816e35b"
RECORD = json.loads(Z.CHALLENGER_PATH.read_text())
REPORT = json.loads(Z.REPORT_PATH.read_text())
SETTLED = json.loads(Z.SETTLEMENT_PATH.read_text())
PAYLOAD = next(a for a in json.loads((Z.DATA / "wow_nfl_prop_artifacts_v1.json").read_text())
               if a["stat_type"] == "RECEIVING_YARDS")["artifact_payload"]
PAIRS = tuple(zip([85, 102, 64, 120, 77, 93, 58, 110, 88, 97], [9, 11, 7, 12, 8, 10, 6, 11, 9, 10]))


def test_incumbent_evidence_is_untouched_and_challenger_is_not_wired():
    assert hashlib.sha256(RECYDS_EVIDENCE_PATH.read_bytes()).hexdigest() == INCUMBENT_SHA256
    assert Z.CHALLENGER_VERSION != RECYDS_CALIBRATOR_VERSION
    users = [p.name for p in ENGINE.rglob("*.py") if Z.CHALLENGER_VERSION in p.read_text(encoding="utf-8", errors="ignore")]
    assert users == ["nfl_recyds_zero_target_challenger.py"]
    assert Z.CHALLENGER_VERSION not in (Z.DATA / "wow_nfl_prop_artifacts_v1.json").read_text()


def test_outputs_are_research_only():
    for record in (RECORD, REPORT, SETTLED):
        assert record["can_execute"] is False
    assert RECORD["probability_publishable"] is REPORT["probability_publishable"] is False
    assert RECORD["lifecycle_state"] == "RESEARCH_CHALLENGER_NOT_PROMOTED"
    assert REPORT["sportsbook_lines_used"] is False
    assert REPORT["evaluation_seasons_inspected_before"] is True
    assert SETTLED["written_to_production"] is False


def test_bundle_passes_the_production_verifier_and_is_fitted_on_2024_only():
    cal = load_line_replay_calibrator(str(Z.CHALLENGER_PATH), Z.CHALLENGER_VERSION)
    assert cal.artifact_checksum == Z.B.ARTIFACT_CHECKSUM
    assert RECORD["calibration_season"] == Z.FIT_SEASON == 2024
    assert sum(b.training_n for b in cal.buckets) == REPORT["fit"]["player_games"]
    assert {r.timestamp[:4] for b in cal.buckets for r in b.rows} <= {"2024", "2025"}  # week 18 ends in January 2025
    assert max(max(b["rows"]["week"]) for b in RECORD["buckets"]) <= 18


def _frames():
    base = {"season": 2023, "season_type": "REG"}
    stats = [{**base, "player_id": "A", "week": w, "game_id": f"2023_{w:02d}_X_Y", "receiving_yards": 10.0 * w, "targets": 3.0,
              "event_index": 202300 + w} for w in range(1, 12)]
    stats.append({**base, "season": 2024, "player_id": "A", "week": 2, "game_id": "2024_02_X_Y", "receiving_yards": 999.0,
                  "targets": 5.0, "event_index": 202402})
    # The other team's rows make every game's official stats complete.
    games = {(r["season"], r["week"], r["game_id"]) for r in stats} | {(2024, w, f"2024_0{w}_X_Y") for w in (1, 3)}
    stats = [{**r, "team": "X"} for r in stats]
    stats += [{**base, "season": s, "player_id": f"K{t}", "week": w, "game_id": g, "receiving_yards": 0.0, "targets": 0.0,
               "event_index": s * 100 + w, "team": t} for s, w, g in sorted(games) for t in "XY"]
    snaps = [{"gsis_id": p, "game_id": f"2024_0{w}_X_Y", "season": 2024, "week": w} for p, w in (("A", 1), ("A", 2), ("A", 3), ("B", 1))]
    return pd.DataFrame(stats), pd.DataFrame(snaps)


def test_zero_target_game_counts_as_zero_and_history_stays_strictly_earlier():
    games, _ = Z.player_games(*_frames())
    assert list(games.week) == [1, 2, 3]  # B has no history
    assert list(games.target) == [0.0, 999.0, 0.0] and list(games.targets) == [0.0, 5.0, 0.0]
    assert [y for y, _ in games.pairs[0]] == [10.0 * w for w in range(2, 12)]
    assert 999.0 not in [y for y, _ in games.pairs[1]]
    assert games.pairs[2][-1] == (999.0, 5.0)
    assert Z.add_lines(games, PAYLOAD).y.tolist()[0] == 0


def test_targeted_row_without_a_confirmed_snap_is_dropped_and_counted():
    stats, snaps = _frames()
    games, audit = Z.player_games(stats, snaps[~(snaps.gsis_id.eq("A") & snaps.week.eq(2))])
    assert list(games.week) == [1, 3]  # the player is known, but week 2 has no snap row
    assert audit["targeted_rows_dropped_without_confirmed_offensive_snap"] == 1


def test_absent_stat_row_is_not_zero_when_the_games_stats_are_incomplete():
    stats, snaps = _frames()
    games, audit = Z.player_games(stats[~(stats.game_id.eq("2024_03_X_Y") & stats.team.eq("Y"))], snaps)
    assert list(games.week) == [1, 2]
    assert audit["snap_rows_dropped_game_stats_incomplete"] == 1


@pytest.mark.parametrize("bad", [None, "", "n/a"])
def test_missing_or_unreadable_official_value_stops_the_build(bad):
    with pytest.raises(SystemExit, match="receiving_yards"):
        Z.require_numeric(pd.DataFrame({"receiving_yards": [12, bad]}), ("receiving_yards",), "weekly stats")


@pytest.mark.parametrize("snap,stat,final,status,yards,basis", [
    ({"offense_snaps": 11}, None, True, "GRADED", 0.0, "PLAYED_WITHOUT_STAT_ROW"),
    ({"offense_snaps": 40}, {"receiving_yards": 57}, True, "GRADED", 57.0, "OFFICIAL_STAT_ROW"),
    ({"offense_snaps": 40}, {"receiving_yards": None}, True, "HELD", None, "OFFICIAL_STAT_INVALID"),
    ({"offense_snaps": 0}, None, True, "HELD", None, "NO_OFFENSIVE_SNAP"),
    ({"offense_snaps": None}, None, True, "HELD", None, "PARTICIPATION_UNPROVEN"),
    (None, None, True, "HELD", None, "PARTICIPATION_UNPROVEN"),
    (None, {"receiving_yards": 57}, True, "HELD", None, "PARTICIPATION_UNPROVEN"),
    ({"offense_snaps": 11}, None, False, "HELD", None, "OFFICIAL_STAT_SOURCE_NOT_FINAL"),
])
def test_missing_stat_row_is_zero_only_with_proof_of_play_in_a_final_game(snap, stat, final, status, yards, basis):
    got = Z.settle_receiving_yards(snap, stat, stat_source_final=final)
    assert got == {"status": status, "receiving_yards": yards, "basis": basis}


def test_game_resampling_is_wider_when_one_games_rows_move_together():
    rows = pd.DataFrame({"player_id": [f"p{i}" for i in range(200)], "game_id": [f"g{i // 20}" for i in range(200)], "y": 1})
    old = np.full(200, 0.5)
    new = np.where(np.arange(200) // 20 % 2 == 0, 0.7, 0.4)  # whole games better or worse
    ci = Z.paired_change(rows, new, old)["brier"]
    width = {k: v[1] - v[0] for k, v in ci.items() if k != "change"}
    assert width["ci95_by_game"] > 2 * width["ci95_by_player"]
    assert width["ci95_by_crossed"] >= width["ci95_by_game"] * 0.95


def test_recovered_zero_target_props_are_all_less_wins():
    props = SETTLED["props"]
    assert len(props) == len({(p["event_id"], p["gsis_id"], p["line"]) for p in props}) == 38
    for p in props:
        assert p["offense_snaps"] > 0 and p["stat_row_present"] is False
        assert (p["status"], p["receiving_yards"], p["winning_side"]) == ("GRADED", 0.0, "LESS")


def test_high_confidence_more_is_held_and_less_is_not_promoted():
    held = "HOLD_PENDING_PROSPECTIVE_VALIDATION"
    assert Z.research_disposition("MORE", 0.90) == Z.research_disposition("MORE", 0.9373) == held
    assert Z.research_disposition("MORE", 0.8999) == Z.research_disposition("LESS", 0.95) == "RESEARCH_ONLY"
    assert REPORT["prospective_test"]["high_confidence_more"]["until_then"] == "HOLD"


def test_internal_thresholds_are_never_called_sportsbook_lines():
    assert Z.threshold_kind({"WOW_AUTONOMOUS_DISCOVERY_LINE": "t"}) == "INTERNAL_PLAYER_MEDIAN"
    assert Z.threshold_kind({"NFLVERSE_WEEKLY_PLAYER_STATS": "t"}) == "SUPPLIED_LINE_SOURCE_UNVERIFIED"


def test_closed_form_draws_match_the_production_distribution():
    constant = tuple([(40.0, 6.0)] * 10)
    draws = Z.raw_draws(PAYLOAD, constant, 29.5, np.random.default_rng(1))
    assert np.allclose(draws, _probability_more(PAYLOAD, constant, 29.5), atol=1e-9)


@pytest.mark.parametrize("line", [24.5, 64.5, 89.5])
def test_shared_refit_bounds_agree_with_the_production_bounds(line):
    cal = load_line_replay_calibrator(str(Z.CHALLENGER_PATH), Z.CHALLENGER_VERSION)
    raw = _probability_more(PAYLOAD, PAIRS, line)
    rows = pd.DataFrame([{"line": line, "raw": raw, "pairs": PAIRS}])
    fast = Z.predictive_bounds(rows, PAYLOAD, {"c": cal})["c"][0]
    inference, probs = Z.B._inference(PAYLOAD, Z.CHALLENGER_VERSION, "2025-10-01T00:00:00+00:00", line, raw)
    features = {"game_log": [v for v, _ in PAIRS], "box_score_log": [{"opportunity": o} for _, o in PAIRS]}
    out = nfl_prop_line_platt_replay_adapter(inference, raw, probs, features, 11, evidence_path=str(Z.CHALLENGER_PATH),
                                             calibrator_version=Z.CHALLENGER_VERSION)
    assert fast[0] <= out.calibrated_probability <= fast[1]
    assert math.isclose(fast[0], out.lower_bound, abs_tol=0.02)
    assert math.isclose(fast[1], out.upper_bound, abs_tol=0.02)


def test_report_shows_both_sides_and_does_not_claim_blind_evidence():
    for season in map(str, Z.EVALUATION_SEASONS):
        block = REPORT["seasons"][season]
        assert block["zero_target_games"] > 0
        paired = block["paired_challenger_minus_incumbent"]["brier"]
        assert all(paired[f"ci95_by_{k}"][1] < 0 for k in ("player", "game", "crossed"))
        for name in ("incumbent", "challenger"):
            assert set(block[name]["by_side"]) == {"MORE", "LESS"}
            for side in block[name]["by_side"].values():
                assert side["bands"] and side["lower_bound_coverage"]
