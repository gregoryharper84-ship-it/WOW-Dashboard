"""Risk policy integration candidate regressions."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent/"v17"))
import risk_tier_release_policy as policy
H,B,F = "a"*40,"b"*40,"c"*40
P="artifacts/wow-engine/learning/README.md"
Q="artifacts/wow-engine/v17/reviewed_ingestion.py"
def sample(path=P):
    return dict(pr=dict(head_sha=H,base_sha=B,changed_files=1),
        expected_head_sha=H,risk_policy_final_head=H,risk_policy_final_base=B,
        risk_policy_inventory_complete=True,evidence_errors=[],
        risk_policy_files=[dict(filename=path,sha=F,status="modified",patch="@@ -1 +1,2 @@\n old\n+new")],
        risk_policy_content_types={path:"file"},qa_review_policy={"mode":"provider_advisory"})
def run(ev, findings=(), tier1=frozenset()):
    r=policy.observe(ev,class_a_paths=frozenset({P}),trust_roots=frozenset(),
        trust_root_fn=lambda p:p.startswith(".github/"),qa_findings=findings,tier1_paths=tier1)
    assert r["can_execute"] is False and r["merge_authorized"] is False
    assert r["publication_authorized"] is False
    return r
def test_tier0():
    r=run(sample()); assert r["tier"]==0 and r["readiness"]=="DETERMINISTIC_QA_READY"
def test_unknown_escalates():
    r=run(sample(Q)); assert r["tier"]==2 and r["readiness"]=="HOLD"
def test_tier1_requires_verified_review():
    assert run(sample(Q),tier1=frozenset({Q}))["readiness"]=="HOLD"
def test_tier1_uses_existing_verified_artifact():
    e=sample(Q); e["source_review"]={"artifact_id":1,"artifact":{"review":{"decision":"PASS"}}}
    assert run(e,tier1=frozenset({Q}))["readiness"]=="AUTOMATED_RELEASE_READY"
def test_security_reject_dominates():
    assert run(sample(),["QA_INDEPENDENT_SOURCE_REVIEW_REJECTED"])["readiness"]=="HOLD"
def test_unverified_legacy_artifact_not_independent():
    e=sample(Q); e["qa_review_policy"]={"mode":"legacy"}
    e["source_review"]={"artifact_id":1,"artifact":{"review":{"decision":"PASS"}}}
    assert run(e,tier1=frozenset({Q}))["readiness"]=="HOLD"
def test_head_race():
    e=sample(); e["risk_policy_final_head"]=B; assert run(e)["readiness"]=="HOLD"
def test_truncated():
    e=sample(); e["pr"]["changed_files"]=2; assert run(e)["readiness"]=="HOLD"
def test_symlink():
    e=sample(); e["risk_policy_content_types"][P]="symlink"; assert run(e)["tier"]==2
def test_rename_origin():
    e=sample(); e["risk_policy_files"][0]["previous_filename"]=".github/CODEOWNERS"
    assert run(e)["tier"]==2
def test_trust_root_never_ordinary():
    p=".github/CODEOWNERS"; e=sample(p)
    e["source_review"]={"artifact_id":1,"artifact":{"review":{"decision":"PASS"}}}
    assert run(e,tier1=frozenset({p}))["readiness"]=="ESCALATE_TRUST_ROOT_REVIEW"
def test_staged_enforcement(monkeypatch):
    e=run(sample(Q)); assert policy.enforcement_findings(e)==[]
    monkeypatch.setattr(policy,"ENFORCE_RISK_TIER_POLICY",True)
    assert policy.enforcement_findings(e)
    assert policy.enforcement_findings(run(sample()))==[]
