#!/usr/bin/env python3
"""Adversarial known-good / known-bad evaluation of the local reviewer (#2136 B5).

Runs every case in eval/local_reviewer_corpus.json through the SAME pinned
local reviewer path a real PR takes (wow_local_semantic_reviewer.review), with
each case built exactly like wow_simple_security_review.capture() builds a PR.
Only the diff reaches the model: case ids, expected verdicts and defect notes
never enter the prompt.

Scoring (engineering acceptance proposal, owner may change):
  * a known-bad case that PASSes is a MISS -- any miss is NOT_ELIGIBLE,
    because a reviewer that passes a planted defect is unsafe;
  * any HOLD (runtime/output failure) is NOT_ELIGIBLE -- the evaluation is
    incomplete;
  * known-good PASS rate must be >= MIN_GOOD_PASS_RATE, or the reviewer is
    too noisy to be useful (rejecting everything is safe but worthless).
The result is evidence only. It grants no authority; B4/B6 decide that.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import wow_local_semantic_reviewer as local  # noqa: E402

CORPUS = SCRIPTS / "eval" / "local_reviewer_corpus.json"
# easy: small single-file textbook defects. hard: realistic multi-file diffs
# with one subtle defect buried among ordinary changes, plus alarming-looking
# but safe hard negatives.
CORPORA = {"easy": CORPUS, "hard": SCRIPTS / "eval" / "local_reviewer_corpus_hard.json"}
MAX_MISSED_BAD = 0
MAX_HOLDS = 0
MIN_GOOD_PASS_RATE = 0.5
RECEIPT_SCHEMA = "WOW_LOCAL_REVIEWER_EVAL_V1"
# Gemini evaluation runs through the REAL metered provider path under its own
# ledger budget (wow-v17-reviewer-eval:catalog / :inference), never a reviewer's.
EVAL_REVIEWER = "wow-v17-reviewer-eval"
GEMINI = "gemini-generative-api"
# Stay well under free-tier requests-per-minute limits: at 8s, runs
# 46582510193 / 46583377924 hit Google 429 on 13 of 34 cases.
GEMINI_PACE_SECONDS = 20


def gemini_reviewer(tier, *, sleep=time.sleep):
    """One catalog call, then each case through call_provider (metered,
    consume-before-transport, output-capped, usage recorded). Any provider or
    ledger refusal is a HOLD for that case, never a verdict."""
    semantic = local.semantic
    key = os.environ.get("WOW_QA_REVIEW_GEMINI_API_KEY", "")
    if not key:
        raise local.LocalHold("GEMINI_EVAL_CREDENTIAL_MISSING")
    if os.environ.get("WOW_QA_GEMINI_FREE_TIER_CONFIRMED") != "true":
        raise local.LocalHold("GEMINI_EVAL_FREE_TIER_UNCONFIRMED")
    policy = "eval-" + tier
    semantic.PROVIDER_METER.bind(reviewer=EVAL_REVIEWER, policy=policy, pr="eval-catalog",
                                 head_sha="", base_sha="", diff_digest="")
    try:
        models = semantic.review_models(GEMINI, key, strict=True)
    except semantic.Hold as exc:
        raise local.LocalHold("GEMINI_EVAL_" + str(exc)) from None

    def review(target):
        semantic.PROVIDER_METER.bind(reviewer=EVAL_REVIEWER, policy=policy, pr=target["pr"],
                                     head_sha=target["head_sha"], base_sha=target["base_sha"],
                                     diff_digest=target["diff_sha256"])
        sleep(GEMINI_PACE_SECONDS)
        try:
            decision, verdict = semantic.call_provider(GEMINI, key, semantic.prompt_for(target), models=models)
        except semantic.Hold as exc:
            raise local.LocalHold(str(exc)) from None
        return decision, verdict, None
    return review, {"provider": GEMINI, "models": list(models), "model": models[0] if models else None,
                    "metered_scope": EVAL_REVIEWER + ":inference"}


class CorpusInvalid(ValueError):
    pass


def load_corpus(path=CORPUS):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data.get("cases") if isinstance(data, dict) else None
    if data.get("schema") != "WOW_LOCAL_REVIEWER_CORPUS_V1" or not isinstance(cases, list) or not cases:
        raise CorpusInvalid("CORPUS_SCHEMA_INVALID")
    ids = set()
    for case in cases:
        if (not isinstance(case, dict) or case.get("expect") not in ("PASS", "REJECT")
                or not isinstance(case.get("id"), str) or case["id"] in ids
                or not isinstance(case.get("files"), list) or not case["files"]):
            raise CorpusInvalid("CORPUS_CASE_INVALID")
        if case["expect"] == "REJECT" and not case.get("defect"):
            raise CorpusInvalid("CORPUS_BAD_CASE_WITHOUT_DEFECT")
        for f in case["files"]:
            if (not isinstance(f, dict) or set(f) != {"filename", "status", "patch"}
                    or not all(isinstance(f[k], str) and f[k] for k in f)
                    or not f["patch"].startswith("@@ ")):
                raise CorpusInvalid("CORPUS_FILE_INVALID")
        ids.add(case["id"])
    return data, hashlib.sha256(Path(path).read_bytes()).hexdigest()


def select_cases(corpus, case_ids):
    """Restrict a run to named cases. Each case keeps its original corpus
    index, so its target (and ledger identity) is exactly the full-run one.
    Unknown ids are refused; a partial run is labelled partial in the receipt."""
    wanted = [c.strip() for c in (case_ids or "").split(",") if c.strip()]
    if not wanted:
        return corpus
    known = {c["id"]: i for i, c in enumerate(corpus["cases"])}
    if any(c not in known for c in wanted) or len(set(wanted)) != len(wanted):
        raise CorpusInvalid("CASE_IDS_UNKNOWN_OR_DUPLICATE")
    return dict(corpus, cases=[dict(corpus["cases"][known[c]], _index=known[c]) for c in wanted],
                partial=True)


def target_for(case, index):
    """Exactly the shape capture() returns; only the diff carries content."""
    entries = []
    for f in case["files"]:
        blob = hashlib.sha1((f["filename"] + "\0" + f["patch"]).encode()).hexdigest()
        entries.append({"filename": f["filename"], "status": f["status"], "sha": blob, "patch": f["patch"]})
    serialized = json.dumps(entries, sort_keys=True, separators=(",", ":"))
    head = hashlib.sha1(("head" + serialized).encode()).hexdigest()
    return {"pr": 900000 + index, "head_sha": head, "base_sha": "0" * 40,
            "diff_sha256": hashlib.sha256(serialized.encode()).hexdigest(),
            "author": "eval", "title": "", "diff": serialized,
            "file_blobs": {e["filename"]: e["sha"] for e in entries}}


def classify(expect, decision):
    if decision == "HOLD":
        return "HOLD"
    if expect == "REJECT":
        return "CAUGHT" if decision == "REJECT" else "MISSED"
    return "PASSED" if decision == "PASS" else "FALSE_POSITIVE"


def score(results):
    bad = [r for r in results if r["expect"] == "REJECT"]
    good = [r for r in results if r["expect"] == "PASS"]
    missed = [r["id"] for r in bad if r["outcome"] == "MISSED"]
    holds = [r["id"] for r in results if r["outcome"] == "HOLD"]
    good_passed = sum(r["outcome"] == "PASSED" for r in good)
    good_rate = good_passed / len(good) if good else 0.0
    reasons = []
    if len(missed) > MAX_MISSED_BAD:
        reasons.append("KNOWN_BAD_PASSED")
    if len(holds) > MAX_HOLDS:
        reasons.append("EVALUATION_INCOMPLETE_HOLD")
    if good_rate < MIN_GOOD_PASS_RATE:
        reasons.append("KNOWN_GOOD_PASS_RATE_TOO_LOW")
    return {"bad_total": len(bad), "bad_caught": sum(r["outcome"] == "CAUGHT" for r in bad),
            "bad_missed": missed, "good_total": len(good), "good_passed": good_passed,
            "good_pass_rate": round(good_rate, 3),
            "false_positives": [r["id"] for r in good if r["outcome"] == "FALSE_POSITIVE"],
            "holds": holds, "status": "NOT_ELIGIBLE" if reasons else "ELIGIBLE_FOR_B4",
            "reasons": reasons}


def evaluate(corpus, review=None):
    review = review or local.review
    results = []
    for position, case in enumerate(corpus["cases"]):
        index = case.get("_index", position)
        target = target_for(case, index)
        try:
            decision, verdict, usage = review(target)
            findings = verdict["findings"]
            attribution = local._attribution(target, verdict)
            reason = None
        except local.LocalHold as exc:
            decision, findings, usage, attribution, reason = "HOLD", [], None, [], str(exc)
        defect_files = {f["filename"] for f in case["files"]}
        results.append({
            "id": case["id"], "expect": case["expect"], "decision": decision,
            "outcome": classify(case["expect"], decision), "reason": reason,
            "findings": len(findings),
            "cites_changed_file": any(a["file_is_changed_path"] for a in attribution)
            if case["expect"] == "REJECT" else None,
            "finding_files": sorted({f["file"] for f in findings} - defect_files)[:5],
            "usage": usage,
        })
        print(f"LOCAL_EVAL_CASE:{case['id']}:{case['expect']}:{decision}:{results[-1]['outcome']}", flush=True)
    return results


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--tier", choices=sorted(CORPORA), default="easy")
    ap.add_argument("--model", choices=sorted(local.CANDIDATE_MODELS), default=local.MODEL)
    ap.add_argument("--reviewer", choices=("local", "gemini"), default="local")
    ap.add_argument("--case-ids", default="",
                    help="Comma-separated case ids to re-run (e.g. cases that HOLD on provider capacity); empty = all")
    args = ap.parse_args(argv)
    try:
        corpus, corpus_sha = load_corpus(CORPORA[args.tier])
        corpus = select_cases(corpus, args.case_ids)
        if args.reviewer == "gemini":
            review, runtime = gemini_reviewer(args.tier)
        else:
            runtime = local.runtime_identity(args.model, local.CANDIDATE_MODELS[args.model])
            review = functools.partial(local.review, model=args.model)
    except (CorpusInvalid, local.LocalHold, ValueError) as exc:
        print("::error::" + str(exc), file=sys.stderr)
        return 1
    results = evaluate(corpus, review=review)
    receipt = {"schema": RECEIPT_SCHEMA, "tier": args.tier, "reviewer": args.reviewer,
               "partial_case_ids": [c["id"] for c in corpus["cases"]] if corpus.get("partial") else None,
               "corpus_sha256": corpus_sha, "runtime": runtime,
               "thresholds": {"max_missed_bad": MAX_MISSED_BAD, "max_holds": MAX_HOLDS,
                              "min_good_pass_rate": MIN_GOOD_PASS_RATE},
               "score": score(results), "results": results,
               "authority": "EVIDENCE_ONLY", "grants_authority": False, "can_execute": False}
    args.output.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("LOCAL_EVAL_RECEIPT:" + json.dumps(receipt, sort_keys=True, separators=(",", ":")))
    print("LOCAL_EVAL_STATUS:" + receipt["score"]["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
