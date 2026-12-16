import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent / "v17" / "experiments"):
    if _cand.exists() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from wow_multisport_prop_rescorer import (
    parse_spread_and_total,
    rescore_prop_board,
    sanitize_public_quotes,
    settle_exact_line,
)


def _base_row(**overrides):
    row = {
        "Top 10 rank": np.nan,
        "League": "CBB",
        "Tip CT": "2026-12-11 07:30 PM",
        "Matchup": "Team A at Team B",
        "Board team": "TMA",
        "Board opponent": "TMB",
        "Player": "Test Player",
        "Market": "PRA",
        "Uploaded line": 24.5,
        "Recommended side": "MORE",
        "Review status": "WATCH",
        "Review and conditions": "Clean pregame status.",
        "Last 10 sample size": 10,
        "Last 10 starts": 10,
        "Last 5 avg minutes": 32.0,
        "Last 10 avg minutes": 32.0,
        "Last 10 mean PRA": 29.0,
        "Last 10 median PRA": 29.0,
        "Last 10 mean points": 18.0,
        "Last 10 mean rebounds": 7.0,
        "Last 10 mean assists": 4.0,
        "Last 10 PRA, newest first": "30 / 28 / 31 / 27 / 29 / 32 / 26 / 29 / 30 / 28",
        "Study baseline PRA": 29.0,
        "Opponent historical points allowed per game (unadjusted)": 75.0,
        "DraftKings game spread via ESPN": "TMA -3.5",
        "DraftKings game total via ESPN": 152.5,
        "Public mirror PrizePicks PRA": 24.5,
        "Other public PRA quotes": "BetOnline.ag 24.5 MORE -110 LESS -110",
        "Exact-line sportsbook no-vig comparison, when two-sided": "BetOnline.ag MORE 50.0%",
    }
    row.update(overrides)
    return row


class TestWowMultisportPropRescorer(unittest.TestCase):
    def test_integer_line_registers_exact_push_mass(self):
        draws = np.array([28, 29, 29, 30, 31], dtype=float)
        s = settle_exact_line(draws, line=29.0, is_discrete=True)
        self.assertAlmostEqual(s["p_more"], 0.4, places=9)
        self.assertAlmostEqual(s["p_push"], 0.4, places=9)
        self.assertAlmostEqual(s["p_less"], 0.2, places=9)
        self.assertAlmostEqual(s["p_more_ex_push"], 2.0 / 3.0, places=9)

    def test_symmetric_team_pending_report_holds_all_teammates(self):
        df = pd.DataFrame([
            _base_row(
                League="NBA", Matchup="Bucks at Grizzlies",
                **{
                    "Board team": "MEM",
                    "Player": "Cedric Coward",
                    "Uploaded line": 31.5,
                    "Review status": "WATCH - MEMPHIS REPORT PENDING",
                    "Review and conditions": "Memphis report pending at 4:00 p.m. CT.",
                }
            ),
            _base_row(
                League="NBA", Matchup="Bucks at Grizzlies",
                **{
                    "Board team": "MEM",
                    "Player": "Teammate Clean Note",
                    "Uploaded line": 15.5,
                    "Review status": "WATCH",
                    "Review and conditions": "Clean note on this row only.",
                }
            ),
            _base_row(
                League="NBA", Matchup="Bucks at Grizzlies",
                **{
                    "Board team": "MIL",
                    "Player": "Opponent Star",
                    "Uploaded line": 20.5,
                    "Review status": "WATCH",
                    "Review and conditions": "Memphis report pending at 4:00 p.m. CT.",
                }
            ),
        ])
        res = rescore_prop_board(df, n_draws=3000, seed=7)
        mem_rows = res[res["Board_Team"] == "MEM"]
        self.assertTrue((mem_rows["New_Status"] == "HOLD").all())
        self.assertTrue(mem_rows["Hold_Reasons"].str.contains("SYMMETRIC_TEAM_INJURY_REPORT_PENDING").all())
        mil_row = res[res["Board_Team"] == "MIL"].iloc[0]
        self.assertNotIn("SYMMETRIC_TEAM_INJURY_REPORT_PENDING", mil_row["Hold_Reasons"])

    def test_stale_uploaded_line_auto_invalidates(self):
        df = pd.DataFrame([
            _base_row(
                Player="Braden Huff",
                **{
                    "Uploaded line": 25.5,
                    "Public mirror PrizePicks PRA": 24.5,
                    "Last 10 mean PRA": 21.0,
                    "Last 10 median PRA": 20.5,
                    "Last 10 PRA, newest first": "22 / 19 / 20 / 21 / 19 / 23 / 20 / 22 / 21 / 23",
                }
            )
        ])
        res = rescore_prop_board(df, n_draws=3000, seed=11)
        self.assertEqual(res.iloc[0]["New_Status"], "HOLD")
        self.assertTrue(bool(res.iloc[0]["Stale_Line_Invalidated"]))
        self.assertIn("STALE_UPLOADED_LINE", res.iloc[0]["Hold_Reasons"])

    def test_market_odds_never_alter_sporting_probability(self):
        df_a = pd.DataFrame([
            _base_row(**{"Exact-line sportsbook no-vig comparison, when two-sided": "DraftKings MORE 65.0%"})
        ])
        df_b = pd.DataFrame([
            _base_row(**{"Exact-line sportsbook no-vig comparison, when two-sided": "DraftKings MORE 35.0%"})
        ])
        res_a = rescore_prop_board(df_a, n_draws=5000, seed=99)
        res_b = rescore_prop_board(df_b, n_draws=5000, seed=99)
        self.assertEqual(res_a.iloc[0]["P_Side_Raw"], res_b.iloc[0]["P_Side_Raw"])
        self.assertEqual(res_a.iloc[0]["Epistemic_Lower_Bound"], res_b.iloc[0]["Epistemic_Lower_Bound"])
        self.assertTrue(bool(res_b.iloc[0]["Market_Counter_Thesis_Flag"]))
        self.assertFalse(bool(res_a.iloc[0]["Market_Counter_Thesis_Flag"]))

    def test_opponent_defense_reduces_cupcake_schedule_over_projection(self):
        df = pd.DataFrame([
            _base_row(
                Player="Soft Opp",
                **{
                    "Opponent historical points allowed per game (unadjusted)": 80.0,
                    "DraftKings game spread via ESPN": "TMA -6.5",
                    "DraftKings game total via ESPN": 158.5,
                }
            ),
            _base_row(
                Player="Elite Def",
                **{
                    "Opponent historical points allowed per game (unadjusted)": 63.0,
                    "DraftKings game spread via ESPN": "TMB -6.5",
                    "DraftKings game total via ESPN": 144.5,
                }
            ),
        ])
        res = rescore_prop_board(df, n_draws=6000, seed=42)
        self.assertGreater(res.iloc[0]["Sim_Mean"], res.iloc[1]["Sim_Mean"] + 2.0)
        self.assertGreater(res.iloc[0]["Env_Adj_Factor"], res.iloc[1]["Env_Adj_Factor"])

    def test_broken_prophetx_quotes_sanitized(self):
        cleaned, dropped = sanitize_public_quotes(
            "BetOnline.ag 25.5 MORE -114 LESS -114 | ProphetX 19.5 MORE -25000 LESS -455"
        )
        self.assertEqual(dropped, 1)
        self.assertNotIn("ProphetX", cleaned)
        self.assertIn("BetOnline.ag", cleaned)

    def test_multi_sport_nfl_and_nhl_scoring_and_governance_invariants(self):
        df = pd.DataFrame([
            {
                "League": "NFL",
                "Tip CT": "2026-12-13 12:00 PM",
                "Matchup": "Chiefs at Bills",
                "Board team": "KC",
                "Board opponent": "BUF",
                "Player": "NFL WR Receptions",
                "Market": "RECEPTIONS",
                "Uploaded line": 5.5,
                "Recommended side": "MORE",
                "Review status": "WATCH",
                "Review and conditions": "Clean pregame status.",
                "Last 10 sample size": 8,
                "Last 10 starts": 8,
                "Last 5 avg minutes": 58.0,
                "Last 10 avg minutes": 56.0,
                "Last 10 mean PRA": 7.4,
                "Last 10 median PRA": 7.5,
                "Last 10 PRA, newest first": "8 / 7 / 9 / 6 / 8 / 7 / 8 / 6",
                "Opponent historical points allowed per game (unadjusted)": 24.5,
                "DraftKings game spread via ESPN": "KC -2.5",
                "DraftKings game total via ESPN": 49.5,
            },
            {
                "League": "NFL",
                "Tip CT": "2026-12-13 12:00 PM",
                "Matchup": "Chiefs at Bills",
                "Board team": "BUF",
                "Board opponent": "KC",
                "Player": "NFL QB Yards",
                "Market": "PASSING_YARDS",
                "Uploaded line": 245.5,
                "Recommended side": "MORE",
                "Review status": "WATCH",
                "Review and conditions": "Clean pregame status.",
                "Last 10 sample size": 8,
                "Last 10 starts": 8,
                "Last 5 avg minutes": 62.0,
                "Last 10 avg minutes": 61.0,
                "Last 10 mean PRA": 278.0,
                "Last 10 median PRA": 280.0,
                "Last 10 PRA, newest first": "295 / 260 / 310 / 245 / 285 / 270 / 290 / 269",
                "Opponent historical points allowed per game (unadjusted)": 23.0,
                "DraftKings game spread via ESPN": "KC -2.5",
                "DraftKings game total via ESPN": 49.5,
            },
            {
                "League": "NHL",
                "Tip CT": "2026-12-12 06:00 PM",
                "Matchup": "Stars at Oilers",
                "Board team": "EDM",
                "Board opponent": "DAL",
                "Player": "NHL Star SOG",
                "Market": "SOG",
                "Uploaded line": 3.5,
                "Recommended side": "MORE",
                "Review status": "WATCH",
                "Review and conditions": "Goalie unconfirmed.",
                "Last 10 sample size": 10,
                "Last 10 starts": 10,
                "Last 5 avg minutes": 21.5,
                "Last 10 avg minutes": 21.0,
                "Last 10 mean PRA": 4.6,
                "Last 10 median PRA": 4.5,
                "Last 10 PRA, newest first": "5 / 4 / 6 / 4 / 5 / 3 / 5 / 6 / 4 / 4",
                "Opponent historical points allowed per game (unadjusted)": 3.2,
                "DraftKings game spread via ESPN": "EDM -1.5",
                "DraftKings game total via ESPN": 6.5,
            },
        ])
        res = rescore_prop_board(df, n_draws=4000, seed=123)
        self.assertEqual(len(res), 3)
        self.assertTrue((res["can_execute"] == False).all())
        self.assertTrue((res["Terminal_Authority"] == "V17_TERMINAL_REDUCER").all())
        self.assertTrue(((res["Epistemic_Lower_Bound"] >= 0.0) & (res["Epistemic_Lower_Bound"] <= res["P_Side_Raw"])).all())
        nhl_row = res[res["Sport"] == "NHL"].iloc[0]
        self.assertEqual(nhl_row["New_Status"], "HOLD")
        self.assertIn("SYMMETRIC_TEAM_INJURY_REPORT_PENDING", nhl_row["Hold_Reasons"])

    def test_spread_alias_parsing(self):
        sp, tot, imp = parse_spread_and_total("IU -13.5", 156.5, "UCF")
        self.assertEqual(sp, 13.5)
        self.assertEqual(tot, 156.5)
        self.assertAlmostEqual(imp, 71.5, places=6)
        sp_fav, _, imp_fav = parse_spread_and_total("IU -13.5", 156.5, "IND")
        self.assertEqual(sp_fav, -13.5)
        self.assertAlmostEqual(imp_fav, 85.0, places=6)


    def test_role_expansion_does_not_double_count_l5_minutes(self):
        df = pd.DataFrame([
            _base_row(
                League="NBA",
                Player="Expanding Role",
                **{
                    "Uploaded line": 12.5,
                    "Last 10 starts": 1,
                    "Last 10 sample size": 10,
                    "Last 5 avg minutes": 23.8,
                    "Last 10 avg minutes": 18.3,
                    "Last 10 mean PRA": 14.0,
                    "Last 10 median PRA": 12.5,
                    "Last 10 PRA, newest first": "6 / 21 / 14 / 31 / 31 / 0 / 15 / 11 / 11 / 0",
                    "Opponent historical points allowed per game (unadjusted)": 113.5,
                    "DraftKings game spread via ESPN": "TMA -2.5",
                    "DraftKings game total via ESPN": 227.0,
                }
            )
        ])
        res = rescore_prop_board(df, n_draws=6000, seed=55)
        # Should stay near ~19 (rate-scaled 18.2 blended with L5 20.6), NOT double-counted above 22+
        self.assertLess(res.iloc[0]["Sim_Mean"], 20.8)
        # High empirical SD (10.6) must NOT be artificially squashed below 8.5
        self.assertGreater(res.iloc[0]["Sim_SD"], 8.5)

if __name__ == "__main__":
    unittest.main(verbosity=2)
