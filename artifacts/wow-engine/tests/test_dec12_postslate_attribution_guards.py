import math
import unittest
import pandas as pd
from v17.experiments.postslate_attribution_guards import merge_research_actuals, research_probability_fields

class GuardTests(unittest.TestCase):
    def setUp(self):
        self.f = pd.DataFrame([dict(Player="Test", Matchup="A at B", Market="PRA"), dict(Player="Test", Matchup="A at B", Market="AST")])
        self.a = pd.DataFrame([dict(Player="Test", Matchup="A at B", Market="PRA", Actual_Value=30), dict(Player="Test", Matchup="A at B", Market="AST", Actual_Value=4)])
        self.p = dict(P_More=.75, P_Push=.05, P_Less=.20, Sim_Mean=31, Sim_SD=5, Epistemic_Lower_Bound=.6, Best_Sim_Side="MORE")
    def test_exact_market_join_not_cartesian(self):
        m, r = merge_research_actuals(self.f,self.a)
        self.assertEqual(m.Actual_Value.tolist(),[30,4]); self.assertEqual(r['matched_forecast_rows'],2)
        self.assertFalse(r['model_attribution_verified'])
    def test_wrong_market_no_match(self):
        m,r=merge_research_actuals(self.f,self.a.iloc[:1]); self.assertEqual(len(m),1); self.assertEqual(r['unmatched_forecast_rows'],1)
    def test_no_player_only_fallback(self):
        m,r=merge_research_actuals(self.f,self.a.drop(columns='Matchup')); self.assertTrue(m.empty); self.assertEqual(r['unmatched_forecast_rows'],2)
    def test_missing_market_not_inferred(self):
        m,r=merge_research_actuals(self.f.drop(columns='Market'),self.a); self.assertTrue(m.empty); self.assertEqual(r['rows'][0]['status'],'missing_explicit_descriptive_identity')
    def test_identical_actuals_do_not_multiply(self):
        m,r=merge_research_actuals(self.f,pd.concat([self.a,self.a])); self.assertEqual(len(m),2); self.assertEqual(r['identical_actual_rows_collapsed'],2)
    def test_conflict_quarantined(self):
        bad=self.a.iloc[:1].assign(Actual_Value=31); m,r=merge_research_actuals(self.f,pd.concat([self.a,bad])); self.assertEqual(m.Actual_Value.tolist(),[4]); self.assertEqual(r['ambiguous_actual_keys'],1)
    def test_empty_actuals_conserved(self):
        m,r=merge_research_actuals(self.f,pd.DataFrame()); self.assertTrue(m.empty); self.assertEqual(r['unmatched_forecast_rows'],2)
    def test_null_keys_not_matched(self):
        f=self.f.assign(Market=None); a=self.a.assign(Market=None); self.assertTrue(merge_research_actuals(f,a)[0].empty)
    def test_forecast_actual_cannot_override(self):
        m,r=merge_research_actuals(self.f.assign(Actual_Value=999),self.a); self.assertEqual(m.Actual_Value.tolist(),[30,4])
    def test_no_mutation(self):
        f=self.f.copy();a=self.a.copy();merge_research_actuals(f,a);pd.testing.assert_frame_equal(f,self.f);pd.testing.assert_frame_equal(a,self.a)
    def test_original_never_borrows_challenger(self):
        self.assertTrue(all(math.isnan(v) for v in research_probability_fields(self.p,'MORE',original=True).values()))
    def test_challenger_valid(self):
        x=research_probability_fields(self.p,'MORE',original=False);self.assertAlmostEqual(x['p'],.75/.95);self.assertEqual(x['lb'],.6)
    def test_missing_push_invalid(self):
        p=dict(self.p);p.pop('P_Push');self.assertTrue(math.isnan(research_probability_fields(p,'MORE',original=False)['p']))
    def test_invalid_masses(self):
        for p in ({**self.p,'P_More':.99},{**self.p,'P_Push':float('nan')},{**self.p,'P_Less':-.1}):
            self.assertTrue(math.isnan(research_probability_fields(p,'MORE',original=False)['p']))
    def test_missing_distribution_no_baseline_fallback(self):
        p=dict(self.p);p.pop('Sim_SD');p['Orig_Baseline']=25;self.assertTrue(math.isnan(research_probability_fields(p,'MORE',original=False)['sd']))
    def test_lower_bound_side_and_range(self):
        self.assertTrue(math.isnan(research_probability_fields(self.p,'LESS',original=False)['lb'])); self.assertTrue(math.isnan(research_probability_fields({**self.p,'Epistemic_Lower_Bound':.99},'MORE',original=False)['lb']))
