"""Shadow-only risk-tier evaluation; never a release authorization.
Reuses #2721 content checks. Inputs must be supplied by a future trusted
protected-main collector; this experiment does not authenticate GitHub data.
No runtime imports, workflow changes, network calls or publication authority.
"""
import hashlib
import json
import re
from pathlib import Path
from selector import evaluate_file, diff_sha256

SHA = re.compile(r"^[0-9a-f]{40}$")

def policy_digest(tier0_paths, tier1_paths, required_checks):
    here = Path(__file__).resolve().parent
    data = dict(tier0=sorted(tier0_paths), tier1=sorted(tier1_paths),
                required_checks=required_checks,
                evaluator=hashlib.sha256((here/"release_policy_shadow.py").read_bytes()).hexdigest(),
                selector=hashlib.sha256((here/"selector.py").read_bytes()).hexdigest())
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def evaluate(*, head, expected_head, base, files, declared_count, content_types,
             tier0_paths, tier1_paths, trust_root, reviewed_isolation,
             reviewed_contract, checks, required_checks, reviews, author_id,
             inventory_complete, evidence_verified, final_head=None, security_veto=None,
             expected_policy_sha256=None):
    reasons = []
    valid_sha = lambda x: isinstance(x, str) and bool(SHA.fullmatch(x))
    result = dict(mode="SHADOW_ONLY", tier=2, ready=False, can_execute=False,
                  merge_authorized=False, publication_authorized=False,
                  head_sha=head, base_sha=base, reasons=reasons)
    if not all(valid_sha(x) for x in (head, expected_head, base, final_head)) or head != expected_head or head != final_head:
        reasons.append("STALE_OR_INVALID_SHA")
    if security_veto is not False:
        reasons.append("SECURITY_VETO_OR_UNVERIFIED")
    if (not isinstance(tier0_paths, (set, frozenset)) or
            not isinstance(tier1_paths, (set, frozenset)) or
            not all(isinstance(p, str) for p in tier0_paths | tier1_paths) or
            not isinstance(content_types, dict) or not callable(trust_root) or
            not isinstance(checks, list) or not all(isinstance(c, dict) for c in checks) or
            not isinstance(reviews, list) or not all(isinstance(r, dict) for r in reviews) or
            not isinstance(required_checks, dict) or
            not all(isinstance(k, str) and type(v) is int and v > 0 for k,v in required_checks.items())):
        reasons.append("MALFORMED_POLICY_OR_EVIDENCE")
        return result
    fingerprint = policy_digest(tier0_paths, tier1_paths, required_checks)
    result["policy_sha256"] = fingerprint
    if expected_policy_sha256 != fingerprint:
        reasons.append("POLICY_DIGEST_MISMATCH")
    if inventory_complete is not True or evidence_verified is not True:
        reasons.append("UNVERIFIED_EVIDENCE")
    if not isinstance(files, list) or type(declared_count) is not int or not 0 < declared_count <= 100 or len(files) != declared_count:
        reasons.append("INCOMPLETE_FILE_INVENTORY")
    if reasons:
        return result
    names = []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("filename"), str) or not valid_sha(f.get("sha")):
            reasons.append("INVALID_FILE")
            return result
        n = f["filename"]
        if (not n or n.startswith("/") or "\\" in n or any(p in ("", ".", "..") for p in n.split("/")) or
                any(ord(c) < 32 for c in n) or n in names):
            reasons.append("INVALID_OR_DUPLICATE_PATH")
            return result
        names.append(n)
        if (f.get("status") not in ("added", "modified", "changed") or
                "previous_filename" in f or not isinstance(f.get("patch"), str)):
            reasons.append("UNSUPPORTED_FILE_OPERATION")
            return result
        if n.startswith((".github/", ".agents/", ".claude/")) or trust_root(n):
            reasons.append("TRUST_ROOT")
        for reason in evaluate_file(f, allowlist=frozenset(tier0_paths | tier1_paths),
                                    content_type=content_types.get(n), trust_root_fn=trust_root):
            reasons.append(reason)
    result["diff_sha256"] = diff_sha256(files)
    if reasons:
        return result
    if set(names) <= tier0_paths and reviewed_isolation is True:
        result["tier"] = 0
    elif set(names) <= (tier0_paths | tier1_paths) and reviewed_contract is True:
        result["tier"] = 1
    else:
        reasons.append("RISK_NOT_PROVEN")
        return result
    if not required_checks:
        reasons.append("NO_REQUIRED_CHECK_POLICY")
    for name, app in required_checks.items():
        candidates = [c for c in checks if c.get("name") == name and c.get("app_id") == app and c.get("head_sha") == head]
        ids = [c.get("id") for c in candidates]
        if not ids or any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids):
            reasons.append("CHECK_MISSING_OR_AMBIGUOUS:" + name)
            continue
        latest = max(candidates, key=lambda c: c["id"])
        if latest.get("status") != "completed" or latest.get("conclusion") != "success":
            reasons.append("CHECK_NOT_GREEN:" + name)
    if type(author_id) is not int or author_id <= 0:
        reasons.append("AUTHOR_UNVERIFIED")
        return result
    by_reviewer = {}
    review_ids = set()
    for review in reviews:
        uid, rid = review.get("user_id"), review.get("id")
        if type(uid) is not int or uid <= 0 or type(rid) is not int or rid <= 0 or rid in review_ids:
            reasons.append("REVIEW_INVENTORY_INVALID")
            return result
        review_ids.add(rid)
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            if uid not in by_reviewer or rid > by_reviewer[uid]["id"]:
                by_reviewer[uid] = review
    if any(r.get("state") == "CHANGES_REQUESTED" for r in by_reviewer.values()):
        reasons.append("UNRESOLVED_CHANGES_REQUESTED")
    if not any(uid != author_id and r.get("state") == "APPROVED" and
               r.get("commit_id") == head and r.get("trusted_reviewer") is True
               for uid, r in by_reviewer.items()):
        reasons.append("NONAUTHOR_EXACT_HEAD_REVIEW_MISSING")
    result["ready"] = not reasons
    return result
