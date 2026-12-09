import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'contracts'))
from validate_capper_minimization import capture, sporting_grade, manifest, partition, Rejected, POLICY
R, T, E = 'a'*64, 'b'*64, 'c'*64

def row(**kw):
    x = dict(record_id='rec_'+'a'*16, source_id='src_'+'b'*16, source_mapping_version='v1',slip_id='slip_'+'c'*16,leg_id='leg_'+'d'*16, revision=0, platform='EXAMPLE',posted_at='2026-12-08T12:00:00Z',captured_at='2026-12-08T12:01:00Z',event_start_at='2026-12-08T20:00:00Z',is_live_play=False,sport='NBA',game_date='2026-12-08',event_id='synthetic-event',player_id='synthetic-player',market='PRA',period='FULL_GAME',line='39.5',direction='OVER',comparator='GT',provenance_digest='d'*64,research_scope_digest=R,training_scope_digest=T,posted_implied_prob='0.57')
    x.update(kw); return x

def grade(**kw):
    x = dict(record_id=row()['record_id'],event_id=row()['event_id'],player_id=row()['player_id'],market='PRA',period='FULL_GAME',actual_value='40',margin_to_line='0.5',grade='MET',graded_at='2026-12-09T01:00:00Z',final=True,official_evidence_digest=E)
    x.update(kw); return x

def finals(**kw):
    x = dict(event_id=row()['event_id'],player_id=row()['player_id'],market='PRA',period='FULL_GAME',actual_value='40')
    x.update(kw); return {E: x}

def man(**kw):
    x=dict(contract_id=POLICY['contract_id'],contract_version=POLICY['version'],can_execute=False,terminal_reducer='V17_TERMINAL_REDUCER',probability_publishable=False,promotion_authorized=False,cohort_digest='e'*64,source_mapping_version='v1',training_scope_digest=T)
    x.update(kw); return x

class ContractTests(unittest.TestCase):
    def check(self, x, train=True): return capture(x,for_training=train,authorized_research={R},authorized_training={T})
    def test_valid(self): self.assertTrue(self.check(row()))
    def test_raw_fields(self):
        for key in ('discord_message_id','username','raw_text','screenshot','channel_url','reactions'):
            with self.subTest(key=key), self.assertRaises(Rejected): self.check(row(**{key:'forbidden'}))
    def test_raw_in_allowed_id(self):
        with self.assertRaises(Rejected): self.check(row(source_id='https://private.example/raw'))
    def test_bad_numeric(self):
        for v in ('NaN','Infinity',None,True):
            with self.subTest(v=v), self.assertRaises(Rejected): self.check(row(line=v))
    def test_price_missing_research_only(self):
        self.assertTrue(self.check(row(posted_implied_prob=None),False))
        with self.assertRaises(Rejected): self.check(row(posted_implied_prob=None))
    def test_no_training_rights(self):
        with self.assertRaises(Rejected): capture(row(),for_training=True,authorized_research={R})
    def test_no_research_rights(self):
        with self.assertRaises(Rejected): capture(row())
    def test_late_capture(self):
        with self.assertRaises(Rejected): self.check(row(captured_at='2026-12-08T20:00:00Z'))
    def test_naive_time(self):
        with self.assertRaises(Rejected): self.check(row(posted_at='2026-12-08T12:00:00'))
    def test_live_excluded(self):
        with self.assertRaises(Rejected): self.check(row(is_live_play=True))
    def test_malformed_probability(self):
        for v in (0,1,True,'NaN'):
            with self.subTest(v=v), self.assertRaises(Rejected): self.check(row(posted_implied_prob=v))
    def test_probability_precision_matches_cohort(self):
        # SQL previously admitted >12 fractional digits that cohort canonical() rejects.
        with self.assertRaises(Rejected): self.check(row(posted_implied_prob='0.5712345678901'))
        self.assertTrue(self.check(row(posted_implied_prob='0.571234567890')))
    def test_optional_training_digest_validated_without_training(self):
        bad = 'private username and raw URL https://example.invalid/private'
        with self.assertRaises(Rejected): capture(row(training_scope_digest=bad),authorized_research={R})
        a,q=partition([row(training_scope_digest=bad)],authorized_research={R})
        self.assertEqual((len(a),len(q)),(0,1))
        self.assertEqual(q[0]['reason_code'],'INVALID_EVIDENCE_DIGEST')
        self.assertNotIn('private',str(q))
    def test_quarantine_continue_and_redact(self):
        a,q=partition([row(raw_text='never copy'),row()],for_training=True,authorized_research={R},authorized_training={T})
        self.assertEqual(len(a),1); self.assertEqual(len(q),1); self.assertNotIn('never copy',str(q)); self.assertEqual(set(q[0]),{'record_id','reason_code','contract_version'})
    def test_duplicate_idempotent(self):
        a,q=partition([row(),row()],authorized_research={R}); self.assertEqual((len(a),len(q)),(1,0))
    def test_conflicting_revision(self):
        a,q=partition([row(),row(line='40.5'),row()],authorized_research={R}); self.assertEqual((len(a),len(q)),(0,3))
    def test_record_id_reuse_quarantines_both(self):
        other = row(leg_id='leg_'+'f'*16,event_id='other-event',player_id='other-player',
                    provenance_digest='e'*64)
        a,q=partition([row(),other],authorized_research={R})
        self.assertEqual(len(a),0)
        self.assertEqual(len(q),2)
        self.assertEqual({item['reason_code'] for item in q},{'IDENTITY_CONFLICT'})
    def test_independent_grade(self): self.assertTrue(sporting_grade(grade(),row(),verified_final_digests=finals()))
    def test_grade_identity_and_period(self):
        for x in (grade(player_id='different'),grade(period='Q1'),grade(event_id='different')):
            with self.assertRaises(Rejected): sporting_grade(x,row(),verified_final_digests=finals())
    def test_grade_no_final_or_receipt(self):
        with self.assertRaises(Rejected): sporting_grade(grade(final=False),row(),verified_final_digests=finals())
        with self.assertRaises(Rejected): sporting_grade(grade(),row())
    def test_grade_rejects_fabricated_actual_under_verified_digest(self):
        # Digest membership alone must not authorize a rewritten result/label.
        with self.assertRaises(Rejected):
            sporting_grade(grade(actual_value='0',margin_to_line='-39.5',grade='MISSED'),
                           row(),verified_final_digests=finals())
        with self.assertRaises(Rejected):
            sporting_grade(grade(),row(),verified_final_digests=finals(player_id='different-player'))
        with self.assertRaises(Rejected):
            sporting_grade(grade(),row(),verified_final_digests={E})
    def test_inclusive_line(self): self.assertTrue(sporting_grade(grade(actual_value='40',margin_to_line='0'),row(line='40',comparator='GE'),verified_final_digests=finals(actual_value='40')))
    def test_exact_equal_not_platform_push(self): self.assertTrue(sporting_grade(grade(actual_value='40',margin_to_line='0',grade='EQUAL'),row(line='40'),verified_final_digests=finals(actual_value='40')))
    def test_margin_under(self): self.assertTrue(sporting_grade(grade(actual_value='39',margin_to_line='0.5'),row(direction='UNDER',comparator='LT'),verified_final_digests=finals(actual_value='39')))
    def test_manifest(self): self.assertTrue(manifest(man(),authorized_training={T}))
    def test_manifest_execution_forbidden(self):
        for key in ('can_execute','probability_publishable','promotion_authorized'):
            with self.subTest(key=key),self.assertRaises(Rejected): manifest(man(**{key:True}),authorized_training={T})
    def test_manifest_wrong_reducer(self):
        with self.assertRaises(Rejected): manifest(man(terminal_reducer='OTHER'),authorized_training={T})
    def test_manifest_unknown_scope(self):
        with self.assertRaises(Rejected): manifest(man())
if __name__ == '__main__': unittest.main()
