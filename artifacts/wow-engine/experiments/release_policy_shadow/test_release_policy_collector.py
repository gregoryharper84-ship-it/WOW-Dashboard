"""Synthetic transport tests for the shadow-only authenticated reader seam."""
import unittest
from copy import deepcopy
from release_policy_shadow import policy_digest
from release_policy_collector import collect, REPOSITORY
H, B, T, F = "a"*40, "b"*40, "c"*40, "d"*40
P = "README.md"
PR = dict(number=1,state="open",draft=False,merged=False,head=dict(sha=H,repo=dict(full_name=REPOSITORY)),
          base=dict(sha=B,ref="main",repo=dict(full_name=REPOSITORY)),user=dict(id=1),changed_files=1)
class CollectorTests(unittest.TestCase):
    def fixture(self):
        prefix="repos/"+REPOSITORY
        data={
            prefix+"/git/ref/heads/main":dict(object=dict(sha=B)),
            prefix+"/pulls/1":PR,
            prefix+"/pulls/1/files?per_page=100&page=1":[dict(filename=P,sha=F,status="modified",patch="@@ -1 +1,2 @@\n old\n+new")],
            prefix+"/git/commits/"+H:dict(tree=dict(sha=T)),
            prefix+"/git/trees/"+T:dict(truncated=False,tree=[dict(path=P,sha=F,type="blob",mode="100644")]),
            prefix+"/commits/"+H+"/check-runs?filter=all&per_page=100&page=1":dict(total_count=1,check_runs=[dict(id=1,name="native",app=dict(id=15368),head_sha=H,status="completed",conclusion="success")]),
            prefix+"/pulls/1/reviews?per_page=100&page=1":[dict(id=1,user=dict(id=2),state="APPROVED",commit_id=H)]
        }
        return deepcopy(data),prefix
    def run_case(self,data,fetch=None,**kw):
        a=dict(fetch=fetch or (lambda p:(200,data[p]) if p in data else (404,None)),
            pr_number=1,expected_head=H,policy_main_sha=B,tier0_paths={P},tier1_paths=set(),
            required_checks={"native":15368},trust_root=lambda p:False,trusted_reviewer_ids={2},
            expected_policy_sha256=policy_digest({P},set(),{"native":15368}),
            reviewed_isolation=True,security_veto=False)
        a.update(kw); r=collect(**a)
        self.assertFalse(r["can_execute"]); self.assertFalse(r["merge_authorized"])
        self.assertFalse(r["publication_authorized"]); return r
    def test_positive(self):
        d,_=self.fixture(); self.assertTrue(self.run_case(d)["ready"])
    def test_missing_security(self):
        d,_=self.fixture(); self.assertFalse(self.run_case(d,security_veto=None)["ready"])
    def test_wrong_blob(self):
        d,p=self.fixture(); d[p+"/git/trees/"+T]["tree"][0]["sha"]=B
        self.assertFalse(self.run_case(d)["ready"])
    def test_symlink(self):
        d,p=self.fixture(); d[p+"/git/trees/"+T]["tree"][0]["mode"]="120000"
        self.assertEqual(self.run_case(d)["tier"],2)
    def test_truncated_checks(self):
        d,p=self.fixture(); d[p+"/commits/"+H+"/check-runs?filter=all&per_page=100&page=1"]["total_count"]=2
        self.assertFalse(self.run_case(d)["ready"])
    def test_wrong_base(self):
        d,p=self.fixture(); d[p+"/pulls/1"]["base"]["sha"]=T
        self.assertFalse(self.run_case(d)["ready"])
    def test_rate_limit(self):
        d,p=self.fixture()
        def f(path):
            return (403,{}) if path.endswith("/reviews?per_page=100&page=1") else (200,d[path])
        self.assertFalse(self.run_case(d,fetch=f)["ready"])
    def test_head_race(self):
        d,p=self.fixture(); seen=0
        def f(path):
            nonlocal seen
            if path == p+"/pulls/1":
                seen+=1
                if seen==2:
                    x=deepcopy(d[path]); x["head"]["sha"]=B; return 200,x
            return 200,d[path]
        self.assertFalse(self.run_case(d,fetch=f)["ready"])
    def test_untrusted_reviewer(self):
        d,_=self.fixture(); self.assertFalse(self.run_case(d,trusted_reviewer_ids=set())["ready"])
if __name__=="__main__":
    unittest.main()
