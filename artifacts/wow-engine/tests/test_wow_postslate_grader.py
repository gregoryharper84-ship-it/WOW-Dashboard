import json
import sys
import unittest
from pathlib import Path
from typing import Dict, Tuple

import numpy as np
import pandas as pd

# Zero-edit path resolution whether run in artifacts/wow-engine/tests/ or flat local dir
_HERE = Path(__file__).resolve().parent
for _cand in (
    _HERE,
    _HERE.parent / "v17" / "experiments",
    _HERE.parent / "v17" / "evidence",
):
    if _cand.exists() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from wow_postslate_grader import (  # noqa: E402
    binary_brier,
    binary_log_loss,
    fetch_espn_final_pra_actuals,
    gaussian_crps,
    grade_original_vs_rescored,
    randomized_discrete_pit,
    settle_prop_outcome,
    validate_actuals_integrity,
)


class _FakeEspnHttp:
    def __init__(self, routes: Dict[str, Tuple[int, bytes]]):
        self.routes = routes

    def get_bytes(self, url: str, timeout: float = 15.0) -> Tuple[int, bytes]:
        return self.routes.get(url, (404, b""))


class TestWowPostSlateGrader(unittest.TestCase):
    def test_exact_three_way_settlement_and_integer_push(self):
        self.assertEqual(settle_prop_outcome("MORE", 29.0, 29.0), ("PUSH", 0.0))
        self.assertEqual(settle_prop_outcome("MORE", 29.0, 34.0), ("WIN", 5.0))
        self.assertEqual(settle_prop_outcome("LESS", 14.5, 14.0), ("WIN", 0.5))
        self.assertEqual(settle_prop_outcome("LESS", 14.5, 15.0), ("LOSS", -0.5))

    def test_proper_scoring_rules_crps_brier_logloss_and_pit_bounds(self):
        # Sharp accurate forecast beats miss on CRPS
        c_good = gaussian_crps(y=34.0, mu=34.0, sigma=5.0)
        c_bad = gaussian_crps(y=20.0, mu=34.0, sigma=5.0)
        self.assertLess(c_good, c_bad)
        self.assertGreater(c_good, 0.0)

        # Brier & Log Loss monotonicity
        self.assertLess(binary_brier(1, 0.80), binary_brier(1, 0.50))
        self.assertLess(binary_log_loss(1, 0.80), binary_log_loss(1, 0.50))

        # Discrete PIT stays inside [0, 1]
        rng = np.random.default_rng(7)
        pit = randomized_discrete_pit(y=30.0, mu=32.0, sigma=5.0, rng=rng)
        self.assertGreaterEqual(pit, 0.0)
        self.assertLessEqual(pit, 1.0)

    def test_patch01_quarantines_contradictory_pra_components_duplicates_and_retroactive_timestamps(self):
        bad_actuals = pd.DataFrame([
            # Valid row
            {
                "Matchup": "Spurs at Celtics", "Player": "Baylor Scheierman", "Market": "PRA",
                "Actual_PTS": 5, "Actual_REB": 3, "Actual_AST": 1, "Actual_Value": 9.0,
                "Recorded_At_UTC": "2026-12-11T22:00:00Z", "Event_Start_UTC": "2026-12-12T01:00:00Z",
            },
            # Contradictory PRA sum (10+5+2 = 17 != 20)
            {
                "Matchup": "Wichita St at Kansas St", "Player": "William Berg", "Market": "PRA",
                "Actual_PTS": 10, "Actual_REB": 5, "Actual_AST": 2, "Actual_Value": 20.0,
                "Recorded_At_UTC": "2026-12-11T22:00:00Z", "Event_Start_UTC": "2026-12-12T01:30:00Z",
            },
            # Retroactive timestamp (recorded after kickoff/tipoff)
            {
                "Matchup": "Butler at Providence", "Player": "Miles Byrd", "Market": "PRA",
                "Actual_PTS": 8, "Actual_REB": 4, "Actual_AST": 2, "Actual_Value": 14.0,
                "Recorded_At_UTC": "2026-12-12T20:00:00Z", "Event_Start_UTC": "2026-12-12T19:00:00Z",
            },
            # Contradictory duplicate actuals (even though both > 17.5!)
            {
                "Matchup": "Miami at Texas", "Player": "Dante Allen", "Market": "PRA",
                "Actual_PTS": 14, "Actual_REB": 5, "Actual_AST": 3, "Actual_Value": 22.0,
                "Recorded_At_UTC": "2026-12-11T22:00:00Z", "Event_Start_UTC": "2026-12-12T22:30:00Z",
            },
            {
                "Matchup": "Miami at Texas", "Player": "Dante Allen", "Market": "PRA",
                "Actual_PTS": 16, "Actual_REB": 5, "Actual_AST": 3, "Actual_Value": 24.0,
                "Recorded_At_UTC": "2026-12-11T22:00:00Z", "Event_Start_UTC": "2026-12-12T22:30:00Z",
            },
        ])

        clean, quarantine = validate_actuals_integrity(bad_actuals)
        self.assertEqual(len(clean), 1)
        self.assertEqual(clean.iloc[0]["Player"], "Baylor Scheierman")
        codes = {q["code"] for q in quarantine}
        self.assertIn("SETTLEMENT_CONTRADICTORY_PRA_COMPONENTS", codes)
        self.assertIn("POST_EVENT_RETROACTIVE_RECORD", codes)
        self.assertIn("SETTLEMENT_CONTRADICTORY_DUPLICATE_STATS", codes)

    def test_head_to_head_original_vs_rescored_benchmark_and_fragile_win_detection(self):
        rescored_path = _HERE / "PrizePicks_PRA_Rescored_2026-12-11_12.csv"
        if not rescored_path.exists():
            self.skipTest("Rescored CSV not present")

        rescored_df = pd.read_csv(rescored_path)
        # Synthetic post-slate settlement covering Original Top 10 & Rescored Top 10
        synthetic_actuals = pd.DataFrame([
            # Survived & Rescored Top 10
            {"Matchup": "Spurs at Celtics", "Player": "Baylor Scheierman", "Market": "PRA", "Actual_Value": 8.0},   # LESS 14.5 -> CLEAN WIN (+6.5)
            {"Matchup": "Miami at Texas", "Player": "Dante Allen", "Market": "PRA", "Actual_Value": 18.0},          # MORE 17.5 -> FRAGILE WIN (+0.5 <= 1.16)
            {"Matchup": "Indiana St at Oregon", "Player": "Fred Payne", "Market": "PRA", "Actual_Value": 16.0},     # LESS 20.5 -> CLEAN WIN (+4.5)
            {"Matchup": "Butler at Providence", "Player": "Miles Byrd", "Market": "PRA", "Actual_Value": 15.0},     # LESS 18.5 -> CLEAN WIN (+3.5)
            {"Matchup": "Wichita St at Kansas St", "Player": "William Berg", "Market": "PRA", "Actual_Value": 29.0},# MORE 29.0 -> EXACT PUSH
            # Original Top-10 cuts (avoided traps!)
            {"Matchup": "Butler at Providence", "Player": "Eduardo Klafke", "Market": "PRA", "Actual_Value": 15.0}, # Orig MORE 18.5 -> LOSS
            {"Matchup": "Indiana St at Oregon", "Player": "Tajh Ariza", "Market": "PRA", "Actual_Value": 17.0},     # Orig LESS 14.5 -> LOSS
            {"Matchup": "UCF at Indiana", "Player": "Dior Johnson", "Market": "PRA", "Actual_Value": 21.0},         # Orig MORE 27.5 -> LOSS
            {"Matchup": "Bucks at Grizzlies", "Player": "Cedric Coward", "Market": "PRA", "Actual_Value": 34.0},    # Orig LESS 31.5 -> LOSS
        ])

        graded_rows, summary = grade_original_vs_rescored(rescored_df, synthetic_actuals, seed=42)
        self.assertEqual(summary["quarantined_settlement_rows"], 0)
        self.assertFalse(summary["can_execute"])
        self.assertEqual(summary["terminal_authority"], "V17_TERMINAL_REDUCER")

        # Rescored Top 10 (5 settled: 4 W, 0 L, 1 P) vs Original Top 10 (7 settled: 2 W, 4 L, 1 P)
        self.assertEqual(summary["rescored_top10"]["wins"], 4)
        self.assertEqual(summary["rescored_top10"]["losses"], 0)
        self.assertEqual(summary["rescored_top10"]["pushes"], 1)
        self.assertEqual(summary["rescored_top10"]["fragile_wins"], 1)  # Dante Allen +0.5 margin
        self.assertIn("MORE", summary["rescored_top10"]["stratified"])
        self.assertIn("LESS", summary["rescored_top10"]["stratified"])

        # All 4 settled avoided cuts were LOSSES in this scenario
        self.assertEqual(summary["avoided_orig_top10_cuts"]["losses"], 4)
        self.assertEqual(summary["avoided_orig_top10_cuts"]["wins"], 0)

        # Verify Dante Allen flagged as fragile win
        da = graded_rows[(graded_rows["Cohort"] == "RESCORED_TOP_10") & (graded_rows["Player"] == "Dante Allen")].iloc[0]
        self.assertTrue(bool(da["Is_Fragile_Win"]))

    def test_fetch_espn_final_pra_actuals_ignores_in_progress_and_parses_completed_boxscore(self):
        raw_board = pd.DataFrame([
            {
                "League": "NBA", "Matchup": "Spurs at Celtics", "ESPN target event ID": "401999111",
                "ESPN game summary": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event=401999111",
            },
            {
                "League": "CBB", "Matchup": "Wichita St at Kansas St", "ESPN target event ID": "401999222",
                "ESPN game summary": "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/summary?event=401999222",
            },
        ])
        completed_payload = {
            "header": {"competitions": [{"date": "2026-12-12T01:00:00Z", "status": {"type": {"completed": True}}}]},
            "boxscore": {
                "players": [{
                    "statistics": [{
                        "labels": ["MIN", "PTS", "REB", "AST"],
                        "athletes": [
                            {"athlete": {"displayName": "Baylor Scheierman"}, "stats": ["16", "5", "2", "1"]},
                        ],
                    }]
                }]
            },
        }
        in_progress_payload = {
            "header": {"competitions": [{"date": "2026-12-12T01:30:00Z", "status": {"type": {"completed": False}}}]},
            "boxscore": {
                "players": [{
                    "statistics": [{
                        "labels": ["MIN", "PTS", "REB", "AST"],
                        "athletes": [
                            {"athlete": {"displayName": "William Berg"}, "stats": ["12", "10", "5", "0"]},
                        ],
                    }]
                }]
            },
        }
        http = _FakeEspnHttp({
            "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event=401999111": (200, json.dumps(completed_payload).encode("utf-8")),
            "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/summary?event=401999222": (200, json.dumps(in_progress_payload).encode("utf-8")),
        })

        df_act = fetch_espn_final_pra_actuals(raw_board, http_client=http)
        self.assertEqual(len(df_act), 1)
        self.assertEqual(df_act.iloc[0]["Player"], "Baylor Scheierman")
        self.assertEqual(float(df_act.iloc[0]["Actual_Value"]), 8.0)
        self.assertEqual(float(df_act.iloc[0]["Actual_Minutes"]), 16.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
