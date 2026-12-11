import unittest
from rvi_market_validation import exact_line, paired_categorical, block_interval, drift_benchmark


def row(i=1):
    return dict(sport='SOCCER',league='TEST',season='2026',market='MONEYLINE',period='FULL',settlement_rule='REGULATION',side='1X2',line='NA',outcome_schema='1X2',split='TEST',event_id=str(i),contract_id='ML',issued_at='2026-12-01T12:00Z',event_start_at='2026-12-01T13:00Z',label_available_at='2026-12-01T15:00Z',actual='DRAW',baseline={'HOME':.4,'DRAW':.2,'AWAY':.4},challenger={'HOME':.3,'DRAW':.4,'AWAY':.3})

class MarketTests(unittest.TestCase):
    def test_push(self): self.assertEqual(exact_line({'10':.2,'11':.3,'12':.5},11,'OVER'),{'WIN':.5,'PUSH':.3,'LOSS':.2})
    def test_under(self): self.assertEqual(exact_line({'10':.2,'11':.3,'12':.5},11.5,'UNDER')['WIN'],.5)
    def test_spread(self): self.assertEqual(exact_line({'-3':.5,'2':.5},-2.5,'ABOVE')['WIN'],.5)
    def test_split_line(self):
        with self.assertRaises(ValueError): exact_line({'1':1},1.25,'OVER')
    def test_duplicate_mass(self):
        with self.assertRaises(ValueError): exact_line({'1':.5,'1.0':.5},1,'OVER')
    def test_not_normalized(self):
        with self.assertRaises(ValueError): exact_line({'1':.8},1,'OVER')
    def test_draw(self):
        r=paired_categorical([row(1),row(2)],min_events=2); self.assertLess(r['delta']['brier'],0); self.assertFalse(r['can_execute'])
    def test_void(self):
        r=row(2);r['actual']='VOID'; a=paired_categorical([row(),r],min_events=1);self.assertEqual(a['counts']['void'],1);self.assertEqual(a['paired'],1)
    def test_abstain(self):
        r=row(2);r['challenger']=None; a=paired_categorical([row(),r],min_events=2);self.assertIsNone(a['baseline']);self.assertEqual(a['coverage'],.5)
    def test_unresolved(self):
        r=row(2);r.update(actual="UNRESOLVED",label_available_at=None);a=paired_categorical([row(),r],min_events=1);self.assertEqual(a["counts"]["unresolved"],1)
    def test_mixed(self):
        r=row(2);r['period']='HALF';
        with self.assertRaises(ValueError): paired_categorical([row(),r],min_events=1)
    def test_no_draw(self):
        r=row();r['challenger']={'HOME':.5,'AWAY':.5}
        with self.assertRaises(ValueError): paired_categorical([r],min_events=1)
    def test_duplicate(self):
        with self.assertRaises(ValueError): paired_categorical([row(),row()],min_events=1)
    def test_post_start(self):
        r=row();r['issued_at']=r['event_start_at']
        with self.assertRaises(ValueError): paired_categorical([r],min_events=1)
    def test_push_schema(self):
        r=row();r.update(outcome_schema='PUSH_AWARE',market='GAME_TOTAL',line='210',side='OVER',actual='PUSH',baseline={'WIN':.4,'PUSH':.2,'LOSS':.4},challenger={'WIN':.3,'PUSH':.4,'LOSS':.3});self.assertLess(paired_categorical([r],min_events=1)['delta']['log_loss'],0)
    def test_blocks(self):
        a=block_interval({'a':[2,-.2,-.3],'b':[2,-.2,-.3]},replicates=100,seed=1,min_blocks=2);self.assertEqual(a['brier_95'],[-.1,-.1])
    def test_small_blocks(self): self.assertEqual(block_interval({'a':[2,0,0]},replicates=100,seed=1,min_blocks=2)['status'],'INSUFFICIENT_BLOCKS')
    def test_drift(self):
        a=drift_benchmark([1,6,7,14],[5,10],length=20,max_delay=3);self.assertEqual((a['detected'],a['missed'],a['unmatched_alarms'],a['delays']),(1,1,3,[1]))
    def test_drift_duplicate(self):
        with self.assertRaises(ValueError): drift_benchmark([1,1],[1],length=10,max_delay=1)
