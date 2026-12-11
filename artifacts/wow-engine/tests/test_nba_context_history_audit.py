import copy
import unittest
from v17.nba_context_history_audit import audit_history, COMPONENTS, SHOT_KEYS

class TestHistory(unittest.TestCase):
    def setUp(self):
        self.kw=dict(player_id='nba:123',season='2026-27',season_types={'regular'},event_start='2026-12-09T23:00:00Z',decision_as_of='2026-12-09T22:00:00Z',expected_played_event_ids=[str(i) for i in range(10)],reviewed_field_map={k:k for k in (*COMPONENTS,*SHOT_KEYS,'MIN')},verified_receipt_digests={'a'*64,'b'*64})
        self.pages=[dict(receipt_sha256='a'*64,observed_at='2026-12-09T21:00:00Z',player_id='nba:123',season='2026-27',season_types=['regular'],request_before=None,next_before=None,games=[dict(event_id=str(i),commence_time=f'2026-11-{i+1:02}T23:00:00Z',season='2026-27',season_type='regular',status='final',stats=dict(MIN=30,PTS=20,REB=7,AST=5,FGM=7,FGA=15,FG3M=2,FG3A=5,FTM=4,FTA=5)) for i in range(10)])]
    def run_audit(self): return audit_history(self.pages,**self.kw)
    def test_complete(self):
        r=self.run_audit();self.assertEqual(r['status'],'RESEARCH_EVIDENCE_SHAPE_READY');self.assertTrue(r['season_complete']);self.assertFalse(r['rank_eligible']);self.assertEqual(len(r['rows']),10)
    def test_pagination(self):
        p=self.pages[0];q=copy.deepcopy(p);q.update(receipt_sha256='b'*64,request_before='2026-11-06T23:00:00Z');q['games']=p['games'][:5];p['games']=p['games'][5:];p['next_before']=q['request_before'];self.pages.append(q);self.assertTrue(self.run_audit()['season_complete'])
    def test_no_inventory(self):
        self.kw['expected_played_event_ids']=None;self.assertFalse(self.run_audit()['season_complete'])
    def test_incomplete_page(self):
        self.pages[0]['next_before']='2026-11-01T23:00:00Z';self.assertIn('PAGINATION_INCOMPLETE',self.run_audit()['missing'])
    def test_wrong_inventory(self):
        self.kw['expected_played_event_ids'].append('missing');self.assertIn('SEASON_EVENT_INVENTORY_MISMATCH',self.run_audit()['missing'])
    def test_wrong_player(self):
        self.pages[0]['player_id']='nba:999';self.assertEqual(self.run_audit()['rows'],[])
    def test_late_capture(self):
        self.pages[0]['observed_at']='2026-12-09T22:30:00Z';self.assertEqual(self.run_audit()['status'],'HOLD')
    def test_duplicate(self):
        self.pages[0]['games'].append(self.pages[0]['games'][0]);self.assertEqual(self.run_audit()['rows'],[])
    def test_missing_shots(self):
        del self.pages[0]['games'][0]['stats']['FTA'];r=self.run_audit();self.assertIn('SHOT_PROFILE_INCOMPLETE_OR_INVALID',r['missing']);self.assertIsNone(r['rows'][-1]['shot_profile'])
    def test_wrong_arithmetic(self):
        self.pages[0]['games'][0]['stats']['FGM']=8;self.assertIn('SHOT_PROFILE_INCOMPLETE_OR_INVALID',self.run_audit()['missing'])
    def test_unverified_digest(self):
        self.kw['verified_receipt_digests']=set();self.assertEqual(self.run_audit()['rows'],[])
    def test_started(self):
        self.kw['decision_as_of']=self.kw['event_start'];self.assertEqual(self.run_audit()['status'],'HOLD')
    def test_wrong_season_type(self):
        self.pages[0]['games'][0]['season_type']='preseason';self.assertEqual(self.run_audit()['rows'],[])
    def test_missing_cursor(self):
        del self.pages[0]['next_before'];self.assertEqual(self.run_audit()['status'],'HOLD')
    def test_missing_minutes(self):
        del self.pages[0]['games'][0]['stats']['MIN'];self.assertEqual(self.run_audit()['rows'],[])
    def test_no_field_mapping(self):
        self.kw['reviewed_field_map']={};self.assertEqual(self.run_audit()['rows'],[])

if __name__=='__main__':unittest.main()
