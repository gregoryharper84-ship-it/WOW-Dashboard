import unittest
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from rvi import audit, paired_report, cusum

def fixture():
    rows=[]
    for i,split in enumerate(['TRAIN','TRAIN','CAL','CAL','TEST','TEST']):
        t=datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(days=i*2)
        rows.append(dict(sport='SYNTHETIC',league='TEST',season='2026',event_id=str(i),contract_id='binary',split=split,
            issued_at=t.isoformat(),event_start_at=(t+timedelta(hours=1)).isoformat(),label_available_at=(t+timedelta(hours=3)).isoformat(),
            features={'sample':dict(role='FEATURE',observed_at=(t-timedelta(hours=1)).isoformat(),available_at=t.isoformat(),sha256='a'*64)},
            actual=i%2,baseline=.5,challenger=.7 if i%2 else .3))
    return rows

class TestRVI(unittest.TestCase):
    def test_valid_inert(self):
        r=paired_report(fixture(),min_events=2); self.assertEqual(r['status'],'STRUCTURAL_PREFLIGHT_ONLY');self.assertFalse(r['can_execute']);self.assertFalse(r['model_certified']);self.assertAlmostEqual(r['delta_brier'],-.16)
    def test_late_feature(self):
        r=fixture();r[5]['features']['sample']['available_at']=r[5]['event_start_at'];self.assertIn('FEATURE_NOT_ASOF',audit(r,min_events=2)['errors'])
    def test_label_as_feature(self):
        r=fixture();r[0]['features']['sample']['role']='SETTLEMENT';self.assertIn('FEATURE_NOT_ASOF',audit(r,min_events=2)['errors'])
    def test_event_overlap(self):
        r=fixture();r[4]['event_id']=r[0]['event_id'];r[4]['contract_id']='other';self.assertIn('DUPLICATE_OR_CROSS_SPLIT_EVENT',audit(r,min_events=1)['errors'])
    def test_duplicate(self):
        r=fixture();r.append(deepcopy(r[-1]));self.assertEqual(audit(r,min_events=1)['status'],'HELD')
    def test_label_delay(self):
        r=fixture();r[1]['label_available_at']=r[2]['issued_at'];self.assertIn('LABEL_OR_EMBARGO_OVERLAP_TRAIN_CAL',audit(r,min_events=2)['errors'])
    def test_gap(self): self.assertEqual(audit(fixture(),min_events=2,gap_hours=48)['status'],'HELD')
    def test_sample(self): self.assertIn('INSUFFICIENT_TEST',audit(fixture(),min_events=3)['errors'])
    def test_nan(self):
        r=fixture();r[5]['challenger']=float('nan');self.assertEqual(paired_report(r,min_events=2)['status'],'HELD')
    def test_no_drift(self): self.assertEqual(cusum([.5]*10,target=.5,allowance=.05,threshold=.4)['alarm_indices'],[])
    def test_drift(self): self.assertEqual(cusum([.5]*5+[.8]*4,target=.5,allowance=.05,threshold=.4)['alarm_indices'],[6,8])
    def test_naive_time(self):
        r=fixture();r[0]['issued_at']='2026-01-01T00:00:00';self.assertEqual(audit(r,min_events=1)['status'],'HELD')
    def test_digest(self):
        r=fixture();r[0]['features']['sample']['sha256']='x';self.assertIn('FEATURE_DIGEST_INVALID',audit(r,min_events=1)['errors'])

if __name__=='__main__': unittest.main()
