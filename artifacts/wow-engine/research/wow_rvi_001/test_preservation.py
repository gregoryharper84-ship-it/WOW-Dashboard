import unittest
from rvi_preservation import preservation_report

def row(i,b,c,y,**kw):
    return dict(sport="NFL",league="NFL",season="2026",event_id=str(i),
                contract_id=str(i),baseline=b,candidate_score=c,actual=y,**kw)

class PreservationTests(unittest.TestCase):
    def test_conservation_and_harm(self):
        r=preservation_report([row(1,.7,.4,1),row(2,.2,.8,1),
                               row(3,.8,.9,1),row(4,.7,.9,0),row(5,.5,.8,1)])
        self.assertEqual(r["counts"],dict(both_correct=1,both_wrong=1,harmed=1,rescued=1,ties=1))
        self.assertEqual(r["harmed_contracts"],[["NFL","NFL","2026","1","1"]])
        self.assertFalse(r["promotion_authorized"])
    def test_missing_bounds_are_not_invented(self):
        r=preservation_report([row(1,.7,.8,1,baseline_lower_bound=.6)])
        self.assertEqual(r["baseline_bounds"]["scored"],1)
        self.assertEqual(r["candidate_bounds"]["status"],"NOT_EVALUATED")
        self.assertEqual(r["candidate_bounds"]["missing"],1)
    def test_valid_bound_and_invalid_bound(self):
        r=preservation_report([row(1,.7,.8,0,candidate_lower_bound=.6)],
                              candidate_bound_key="candidate_lower_bound")
        self.assertAlmostEqual(r["candidate_bounds"]["bins"][0]["observed_minus_bound"],-.6)
        self.assertFalse(r["candidate_bounds"]["confidence_coverage_verified"])
        with self.assertRaisesRegex(ValueError,"BOUND_EXCEEDS_POINT"):
            preservation_report([row(1,.7,.4,0,candidate_lower_bound=.6)],
                                candidate_bound_key="candidate_lower_bound")
    def test_invalid_label_and_nonfinite(self):
        for bad in (row(1,.7,float("nan"),1),row(1,.7,.8,True)):
            with self.assertRaises(ValueError):
                preservation_report([bad])
    def test_empty(self):
        with self.assertRaisesRegex(ValueError,"EMPTY_PAIRED_COHORT"):
            preservation_report([])
