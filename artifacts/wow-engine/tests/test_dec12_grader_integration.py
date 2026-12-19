"""Run on Engineering's checkout after applying the proposed grader patch.
Synthetic data only; verifies no original probability backfill and exact market.
"""
import unittest
import pandas as pd
from v17.experiments.wow_postslate_grader import grade_original_vs_rescored

class GraderIntegration(unittest.TestCase):
    def fixture(self):
        base=dict(Player='Synthetic',Matchup='A at B',Orig_Top10_Rank=1,
                  Rescored_Top10_Rank=1,New_Status='QUALIFIED_WATCH',Uncapped_Rank=1,
                  Orig_Side='MORE',New_Side='MORE',Best_Sim_Side='MORE',
                  Sim_Mean=31.,Sim_SD=5.,P_More=.75,P_Push=.05,P_Less=.2,
                  Epistemic_Lower_Bound=.6)
        f=pd.DataFrame([dict(base,Market='PRA',Uploaded_Line=28.5),dict(base,Market='AST',Uploaded_Line=3.5)])
        a=pd.DataFrame([dict(Player='Synthetic',Matchup='A at B',Market='PRA',Actual_Value=30.),dict(Player='Synthetic',Matchup='A at B',Market='AST',Actual_Value=4.)])
        return f,a
    def test_market_and_original_attribution(self):
        f,a=self.fixture();g,s=grade_original_vs_rescored(f,a)
        self.assertEqual(s['descriptive_join_audit']['matched_forecast_rows'],2)
        self.assertEqual(s['original_top10']['wins'],2)
        self.assertEqual(s['original_top10']['n_probability_scored'],0)
        self.assertIsNone(s['original_top10']['brier']);self.assertIsNone(s['original_top10']['log_loss'])
        self.assertIsNone(s['original_top10']['mean_crps']);self.assertIsNone(s['original_top10']['fragile_wins'])
        self.assertEqual(s['rescored_top10']['n_probability_scored'],2)
        self.assertFalse(s['model_attribution_verified']);self.assertFalse(s['can_execute'])
    def test_wrong_market_is_unmatched(self):
        f,a=self.fixture();g,s=grade_original_vs_rescored(f,a.iloc[:1]);self.assertEqual(s['descriptive_join_audit']['unmatched_forecast_rows'],1);self.assertEqual(s['original_top10']['wins'],1)
    def test_empty_actuals_are_conserved(self):
        f,a=self.fixture();g,s=grade_original_vs_rescored(f,a.iloc[:0]);self.assertTrue(g.empty);self.assertEqual(s['descriptive_join_audit']['unmatched_forecast_rows'],2)
    def test_conflicting_duplicate_components_are_not_first_wins(self):
        f,a=self.fixture();a['Actual_Minutes']=[30,25];bad=a.iloc[:1].assign(Actual_Minutes=35);g,s=grade_original_vs_rescored(f,pd.concat([a,bad]));self.assertEqual(s['descriptive_join_audit']['unmatched_forecast_rows'],1)

    def test_contract_only_loader_does_not_require_grading_helper(self):
        # The workflow imports a copied grader by file path solely to read
        # ESPN_SPORT_PATHS. Simulate that layout in an isolated subprocess.
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from shutil import copy2
        from v17.experiments import wow_postslate_grader

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "wow_postslate_grader.py"
            copy2(wow_postslate_grader.__file__, path)
            code = (
                "import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('grader_contract', sys.argv[1])\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "assert mod.ESPN_SPORT_PATHS['NBA'] == 'basketball/nba'\n"
                "assert 'postslate_attribution_guards' not in sys.modules\n"
            )
            result = subprocess.run([sys.executable, "-I", "-c", code, str(path)],
                                    cwd=d, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
