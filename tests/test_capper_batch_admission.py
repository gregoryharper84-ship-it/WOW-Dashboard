import unittest
from test_capper_minimization import row,R,T
from capper_batch_admission import accept,fingerprint,key,REFERENCE_FIELDS

def fixture(rows, **kw):
    x=row(); refs={k:{x[k]} for k in REFERENCE_FIELDS}; scopes={R:(x['source_id'],x['source_mapping_version'])}; train={T:(x['source_id'],x['source_mapping_version'])}
    p={}
    for r in rows:
        if type(r) is dict and 'provenance_digest' in r:
            try: p[r['provenance_digest']]=fingerprint({k:v for k,v in r.items() if k!='provenance_digest'})
            except Exception: pass
    args=dict(references=refs,research_scopes=scopes,training_scopes=train,provenance=p,for_training=True); args.update(kw)
    return accept(rows,**args)
class BatchTests(unittest.TestCase):
    def test_bound(self): self.assertEqual(len(fixture([row()])[0]),1)
    def test_unregistered_value(self): self.assertEqual(fixture([row(platform='privateAlias')])[1][0]['reason_code'],'UNREGISTERED_STRUCTURED_VALUE')
    def test_research_scope_binding(self): self.assertEqual(fixture([row()],research_scopes={R:('other','v1')})[1][0]['reason_code'],'RESEARCH_SCOPE_BINDING_MISMATCH')
    def test_training_scope_binding(self): self.assertEqual(fixture([row()],training_scopes={T:('other','v1')})[1][0]['reason_code'],'TRAINING_SCOPE_BINDING_MISMATCH')
    def test_missing_provenance_binding(self): self.assertEqual(fixture([row()],provenance={})[1][0]['reason_code'],'PROVENANCE_BINDING_MISMATCH')
    def test_optional_digest_no_raw(self): self.assertEqual(len(fixture([row(training_scope_digest='secret')],for_training=False)[0]),0)
    def test_prior_replay(self): self.assertEqual(fixture([row()],previous=[row()]),([],[],set()))
    def test_prior_conflict(self):
        a,q,c=fixture([row(line='40.5',provenance_digest='e'*64)],previous=[row()]); self.assertEqual(a,[]); self.assertIn(key(row()),c)
    def test_prior_excluded(self): self.assertEqual(len(fixture([row()],excluded=[key(row())])[0]),0)
    def test_id_reuse(self):
        a,q,c=fixture([row(leg_id='leg_'+'f'*16,provenance_digest='e'*64)],previous=[row()]); self.assertEqual(a,[]); self.assertEqual(len(c),2)
    def test_malformed_continues(self):
        a,q,c=fixture([row(market=['private']),row()]); self.assertEqual(len(a),1); self.assertEqual(len(q),1); self.assertNotIn('private',str(q))
    def test_return_copy(self):
        r=row(); a,_,_=fixture([r]); r['line']='99'; self.assertEqual(a[0]['line'],'39.5')
    def test_decimal_equivalent(self): self.assertEqual(fingerprint(row(line='39.50')),fingerprint(row(line='39.5')))
if __name__=='__main__':unittest.main()
