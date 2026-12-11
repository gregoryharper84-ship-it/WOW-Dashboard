import unittest
import tempfile
import json
import hashlib
from pathlib import Path
from copy import deepcopy
from test_rvi import fixture
from rvi_experiments import *

def rows():
    out=fixture()
    for r in out: r.update(market='ML',period='FULL',side='HOME',subgroup='A')
    return out

class TestExperiments(unittest.TestCase):
    def test_calibration_methods(self):
        x=compare_calibrators(rows(),min_events=2,replicates=100)
        self.assertEqual(set(x['methods']),{'raw_candidate','platt','beta','isotonic','partial_pool_platt'})
        self.assertTrue(all('metrics' in y for y in x['methods'].values()))
        self.assertFalse(x['can_execute']); self.assertFalse(x['selection_authorized'])
    def test_test_labels_do_not_change_fit(self):
        r=rows(); a=compare_calibrators(r,min_events=2,replicates=100)
        r[-1]['actual']=1-r[-1]['actual']; b=compare_calibrators(r,min_events=2,replicates=100)
        for k in a['methods']: self.assertEqual(a['methods'][k]['fit_sha256'],b['methods'][k]['fit_sha256'])
    def test_reject_mixed_lane(self):
        r=rows(); r[-1]['market']='OTHER'
        with self.assertRaisesRegex(ValueError,'MIXED_LANES'): compare_calibrators(r,min_events=2,replicates=100)
    def test_one_class_holds(self):
        r=rows(); r[2]['actual']=r[3]['actual']=1
        a=compare_calibrators(r,min_events=2,replicates=100)
        self.assertEqual(a['methods']['platt']['status'],'HELD')
    def test_reject_test_fit(self):
        with self.assertRaisesRegex(ValueError,'CAL_ONLY'): fit_calibrator(rows()[4:],'platt',min_events=2)
    def test_new_group_fallback(self):
        r=rows(); r[-1]['subgroup']='NEW'; a=compare_calibrators(r,min_events=2,replicates=100)
        self.assertIn('metrics',a['methods']['partial_pool_platt'])
    def test_clustered_repeatability(self):
        r=[{**x,'candidate_score':x['challenger']} for x in rows()[4:]]
        self.assertEqual(clustered_delta(r,replicates=100,seed=1),clustered_delta(r,replicates=100,seed=1))
    def test_windows(self):
        r=rows(); b=[(r[2]['issued_at'],r[4]['issued_at'],'2026-02-01T00:00:00Z')]
        x=walk_forward_windows(r,boundaries=b); self.assertEqual([z['split'] for z in x[0]['rows']],['TRAIN','TRAIN','CAL','CAL','TEST','TEST'])
        with self.assertRaisesRegex(ValueError,'OVERLAPPING_TEST_WINDOWS'): walk_forward_windows(r,boundaries=b+b)
    def test_adaptive_no_future_labels(self):
        a=adaptive_platt(rows(),min_events=2)
        self.assertEqual(a['scored'],2)
        self.assertTrue(all(stamp(x['latest_label_available_at'])<stamp(x['issued_at']) for x in a['fit_receipts']))
        self.assertFalse(a['can_execute'])
    def test_mask_repeatable(self):
        r=rows()[4:]; a=mask_plan(r,features_to_mask=['starters'],fraction=.5,seed=3)
        self.assertEqual(a,mask_plan(r,features_to_mask=['starters'],fraction=.5,seed=3)); self.assertEqual(len(a['selected_events']),1)
    def test_ewma(self):
        self.assertEqual(ewma([.5]*10,target=.5,alpha=.5,threshold=.1)['alarm_indices'],[])
        self.assertTrue(ewma([.5]*5+[.9]*5,target=.5,alpha=.5,threshold=.1)['alarm_indices'])
    def test_manifest_and_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); r=rows()
            def entry(name,data):
                (p/name).write_bytes(data); return {'path':name,'sha256':hashlib.sha256(data).hexdigest()}
            m={'schema':'WOW_RVI_OFFLINE_V2','sources':[entry('source',b'fictional fixture')]}
            for k in ('baseline_artifact','candidate_artifact','baseline_calibrator','candidate_calibrator'):
                m[k]=entry(k,k.encode())
                for x in r: x[k+'_sha256']=m[k]['sha256']
            for x in r: x['features']['sample']['sha256']=m['sources'][0]['sha256']
            m['rows']=entry('rows',json.dumps(r).encode()); (p/'manifest').write_text(json.dumps(m))
            result, receipt=load_manifest(p/'manifest');self.assertEqual(result,r);self.assertTrue(receipt['byte_binding_verified']);self.assertFalse(receipt['source_attestation_verified'])
            (p/'source').write_text('tampered')
            with self.assertRaisesRegex(ValueError,'DIGEST_MISMATCH'): load_manifest(p/'manifest')

if __name__=='__main__': unittest.main()
