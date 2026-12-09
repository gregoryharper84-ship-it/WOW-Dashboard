"""Risk-tier policy candidate for the existing QA/Release evaluator (#2136).

The classifier uses protected-main allowlists and trust-root inventory. Unknown
scope, unreadable evidence, or missing contract proof escalates rather than
downgrades. Existing QA findings always win. This module does not authorize
merge, deployment, model publication or execution. Enforcement is staged until
the existing protected workflow and ruleset are independently accepted.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from qa_review_path_selector import evaluate_file, diff_sha256

SHA = re.compile(r"^[0-9a-f]{40}$")
# No production path qualifies automatically until its isolation/contract is
# explicitly reviewed. Do not classify by broad directory or PR-body labels.
TIER1_EXACT_PATHS = frozenset()
POLICY_VERSION = "1"
ENFORCE_RISK_TIER_POLICY = False


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def observe(ev, *, class_a_paths, trust_roots, trust_root_fn, qa_findings,
            tier1_paths=TIER1_EXACT_PATHS):
    """Deterministic decision over the protected-main gather() evidence.

    The current QA evaluator must authenticate any source-review artifact before
    it is counted as an independent PASS. A bare GitHub bot approval or a PR
    body is never enough. Tier 2 additionally needs existing owner authorization
    and distinct QA/Release check identities (the existing Release evaluator).
    """
    reasons = []
    result = dict(version=POLICY_VERSION, mode="ENFORCE" if ENFORCE_RISK_TIER_POLICY else "SHADOW",
                  tier=2, readiness="HOLD", reasons=reasons,
                  can_execute=False, merge_authorized=False,
                  publication_authorized=False, terminal_authority="V17_TERMINAL_REDUCER")
    pr = ev.get("pr") or {}
    head, base = pr.get("head_sha"), pr.get("base_sha")
    result.update(head_sha=head, base_sha=base)
    if (not isinstance(head,str) or not SHA.fullmatch(head) or
        not isinstance(base,str) or not SHA.fullmatch(base) or
        head != ev.get("expected_head_sha") or
        ev.get("risk_policy_final_head") != head or
        ev.get("risk_policy_final_base") != base):
        reasons.append("RISK_POLICY_STALE_TARGET")
    if ev.get("evidence_errors") or ev.get("risk_policy_inventory_complete") is not True:
        reasons.append("RISK_POLICY_EVIDENCE_INCOMPLETE")
    files = ev.get("risk_policy_files")
    types = ev.get("risk_policy_content_types")
    if (not isinstance(files,list) or not files or
        type(pr.get("changed_files")) is not int or len(files) != pr["changed_files"] or
        not isinstance(types,dict)):
        reasons.append("RISK_POLICY_FILE_INVENTORY_INVALID")
    if reasons:
        return result
    names = set()
    eligible = True
    for row in files:
        if not isinstance(row,dict):
            reasons.append("RISK_POLICY_FILE_INVALID")
            return result
        path = row.get("filename")
        if (not isinstance(path,str) or not path or path in names or
            any(p in ("",".","..") for p in path.split("/")) or "\\" in path or
            any(ord(c)<32 for c in path) or
            not isinstance(row.get("sha"),str) or not SHA.fullmatch(row["sha"])):
            reasons.append("RISK_POLICY_FILE_INVALID")
            return result
        names.add(path)
        issues = evaluate_file(row, allowlist=frozenset(class_a_paths | tier1_paths),
                               content_type=types.get(path), trust_root_fn=trust_root_fn)
        if issues:
            eligible = False
    result["diff_sha256"] = diff_sha256(files)
    root = Path(__file__).resolve().parent
    result["policy_sha256"] = _digest({
        "version":POLICY_VERSION,
        "policy":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "selector":hashlib.sha256((root/"qa_review_path_selector.py").read_bytes()).hexdigest(),
        "tier0":sorted(class_a_paths),"tier1":sorted(tier1_paths),
        "trust_roots":sorted(trust_roots),
    })
    if eligible and names <= class_a_paths:
        result["tier"] = 0
    elif eligible and names <= (class_a_paths | tier1_paths):
        result["tier"] = 1
    # Never turn existing QA failure (including security rejection, missing
    # provenance or invalid artifacts) into a pass for any tier.
    if qa_findings:
        reasons.extend("EXISTING_QA:" + str(x) for x in qa_findings)
        return result
    policy = ev.get("qa_review_policy") or {}
    source = ev.get("source_review")
    artifact = source.get("artifact") if isinstance(source,dict) else None
    review = artifact.get("review") if isinstance(artifact,dict) else None
    # Existing qa_findings validated the source artifact only in these modes.
    independent_pass = (policy.get("mode") in ("independent","canary","provider_advisory")
                        and isinstance(review,dict) and review.get("decision") == "PASS"
                        and isinstance(source,dict) and type(source.get("artifact_id")) is int)
    if result["tier"] == 0:
        # Protected-main QA is the deterministic non-author verifier; not a
        # claim of human or semantic source review. Release rechecks it.
        result["readiness"] = "DETERMINISTIC_QA_READY"
    elif result["tier"] == 1 and independent_pass:
        result["readiness"] = "AUTOMATED_RELEASE_READY"
    elif result["tier"] == 2 and independent_pass:
        result["readiness"] = "ESCALATE_TRUST_ROOT_REVIEW"
        reasons.append("RISK_POLICY_HIGH_RISK_REQUIRES_SEPARATE_AUTHORIZATION")
    else:
        reasons.append("RISK_POLICY_INDEPENDENT_EVIDENCE_MISSING")
    return result


def enforcement_findings(observation):
    """Candidate enforcement seam; disabled on protected main until approved."""
    if not ENFORCE_RISK_TIER_POLICY:
        return []
    if observation.get("readiness") in ("DETERMINISTIC_QA_READY","AUTOMATED_RELEASE_READY"):
        return []
    return list(observation.get("reasons") or ["RISK_POLICY_ESCALATION_REQUIRED"])
