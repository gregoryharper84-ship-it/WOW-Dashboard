import unittest
from rvi import missingness_report
from test_rvi import fixture

def key(r): return tuple(r[k] for k in ('sport','league','season','event_id','contract_id'))

class TestMissingness(unittest.TestCase):
    def test_coverage_and_comparison(self):
        r=fixture()[-2:]; s={key(r[0]):.5,key(r[1]):None};out=missingness_report(r,'provider outage',s)
        self.assertEqual(out['coverage'],.5);self.assertEqual(out['abstained'],1);self.assertAlmostEqual(out['delta_brier'],.16);self.assertFalse(out['can_execute'])
    def test_all_abstain(self):
        r=fixture()[-2:];out=missingness_report(r,'outage',{key(x):None for x in r});self.assertIsNone(out['delta_brier']);self.assertEqual(out['coverage'],0)
    def test_missing_contract(self):
        with self.assertRaisesRegex(ValueError,'SCENARIO_COHORT_MISMATCH'): missingness_report(fixture(),'outage',{})
    def test_invalid_probability(self):
        r=fixture();s={key(x):.5 for x in r};s[key(r[0])]=float('nan')
        with self.assertRaisesRegex(ValueError,'INVALID_SCENARIO_SCORE'): missingness_report(r,'outage',s)
