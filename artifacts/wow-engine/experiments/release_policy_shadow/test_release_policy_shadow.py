"""Synthetic adversarial checks; no GitHub or runtime interaction."""
import unittest
from release_policy_shadow import evaluate, policy_digest

H, B = "a"*40, "b"*40
P = "artifacts/wow-engine/learning/README.md"
Q = "artifacts/wow-engine/v17/example_ingestion.py"
def file(path=P, **kw):
    return dict(filename=path, sha="c"*40, status="modified",
                patch="@@ -1,1 +1,2 @@\n old\n+new\n", **kw)
def args():
    return dict(head=H, expected_head=H, base=B, files=[file()], declared_count=1,
        content_types={P:"file", Q:"file"}, tier0_paths={P}, tier1_paths={Q},
        trust_root=lambda p: p.startswith(".github/"), reviewed_isolation=True,
        reviewed_contract=True, checks=[dict(name="native", app_id=15368,
            head_sha=H, id=1, status="completed", conclusion="success")],
        required_checks={"native":15368}, reviews=[dict(user_id=2, id=1,
            state="APPROVED", commit_id=H, trusted_reviewer=True)], author_id=1,
        inventory_complete=True, evidence_verified=True, final_head=H,
        security_veto=False)
class PolicyTests(unittest.TestCase):
    def run_case(self, **kw):
        a=args(); a.update(kw)
        if "expected_policy_sha256" not in a:
            a["expected_policy_sha256"] = policy_digest(a["tier0_paths"], a["tier1_paths"], a["required_checks"])
        r=evaluate(**a)
        self.assertFalse(r["can_execute"])
        self.assertFalse(r["merge_authorized"])
        self.assertFalse(r["publication_authorized"])
        return r
    def test_tier0(self):
        r=self.run_case(); self.assertEqual(r["tier"],0); self.assertTrue(r["ready"])
    def test_tier1(self):
        r=self.run_case(files=[file(Q)]); self.assertEqual(r["tier"],1); self.assertTrue(r["ready"])
    def test_trust_root(self):
        self.assertEqual(self.run_case(files=[file(".github/a")],tier0_paths={".github/a"})["tier"],2)
    def test_stale(self):
        self.assertFalse(self.run_case(expected_head=B)["ready"])
    def test_partial(self):
        self.assertFalse(self.run_case(declared_count=2)["ready"])
    def test_duplicate(self):
        self.assertFalse(self.run_case(files=[file(),file()],declared_count=2)["ready"])
    def test_unknown(self):
        self.assertEqual(self.run_case(files=[file("unknown.py")])["tier"],2)
    def test_unverified(self):
        self.assertFalse(self.run_case(evidence_verified=False)["ready"])
    def test_no_isolation_or_contract(self):
        self.assertEqual(self.run_case(reviewed_isolation=False,reviewed_contract=False)["tier"],2)
    def test_self_approval(self):
        self.assertFalse(self.run_case(author_id=2)["ready"])
    def test_stale_review(self):
        a=args(); a["reviews"][0]["commit_id"]=B
        self.assertFalse(self.run_case(reviews=a["reviews"])["ready"])
    def test_wrong_app(self):
        a=args(); a["checks"][0]["app_id"]=42
        self.assertFalse(self.run_case(checks=a["checks"])["ready"])
    def test_failed_latest(self):
        a=args(); a["checks"].append(dict(a["checks"][0],id=2,conclusion="failure"))
        self.assertFalse(self.run_case(checks=a["checks"])["ready"])
    def test_dismissed(self):
        a=args(); a["reviews"].append(dict(a["reviews"][0],id=2,state="DISMISSED"))
        self.assertFalse(self.run_case(reviews=a["reviews"])["ready"])
    def test_rename(self):
        f=file(previous_filename=".github/a")
        self.assertEqual(self.run_case(files=[f])["tier"],2)
    def test_missing_patch(self):
        f=file(); f.pop("patch")
        self.assertEqual(self.run_case(files=[f])["tier"],2)
    def test_no_checks(self):
        self.assertFalse(self.run_case(required_checks={})["ready"])
    def test_security_veto(self):
        self.assertFalse(self.run_case(security_veto=True)["ready"])
        self.assertFalse(self.run_case(security_veto=None)["ready"])
    def test_head_race(self):
        self.assertFalse(self.run_case(final_head=B)["ready"])
    def test_policy_digest_mismatch(self):
        self.assertFalse(self.run_case(expected_policy_sha256="0"*64)["ready"])
    def test_malformed_evidence(self):
        self.assertFalse(self.run_case(checks=[None])["ready"])
        self.assertFalse(self.run_case(reviews=[None])["ready"])
    def test_policy_hash_binds_allowlist(self):
        self.assertNotEqual(policy_digest({P}, {Q}, {"native":15368}),
                            policy_digest({P,Q}, set(), {"native":15368}))
if __name__ == "__main__":
    unittest.main()
