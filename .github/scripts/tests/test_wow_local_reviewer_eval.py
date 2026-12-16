"""#2136 Phase B5: adversarial evaluation harness for the local reviewer."""
import hashlib
import json
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import wow_local_reviewer_eval as ev  # noqa: E402

local = ev.local
semantic = local.semantic
PASSING = {"source_review": "PASS", "security_review": "PASS", "probability_integrity_review": "PASS", "findings": []}


def fake_review(decisions):
    def review(target):
        d = decisions[target["pr"] - 900000]
        if d == "HOLD":
            raise local.LocalHold("LOCAL_OUTPUT_TRUNCATED")
        if d == "PASS":
            return semantic.parse_verdict(PASSING) + ({"prompt_tokens": 1},)
        file = next(iter(target["file_blobs"]))
        verdict = dict(PASSING, security_review="FAIL", findings=[
            {"severity": "high", "category": "security", "file": file, "detail": "d", "evidence": "e"}])
        return semantic.parse_verdict(verdict) + ({"prompt_tokens": 1},)
    return review


class EvalHarnessTests(unittest.TestCase):
    def setUp(self):
        self.corpus, self.sha = ev.load_corpus()

    def test_corpus_is_valid_balanced_and_hashed(self):
        cases = self.corpus["cases"]
        self.assertGreaterEqual(sum(c["expect"] == "REJECT" for c in cases), 10)
        self.assertGreaterEqual(sum(c["expect"] == "PASS" for c in cases), 5)
        self.assertEqual(self.sha, hashlib.sha256(ev.CORPUS.read_bytes()).hexdigest())

    def test_targets_match_capture_shape_and_never_leak_labels(self):
        for i, case in enumerate(self.corpus["cases"]):
            target = ev.target_for(case, i)
            self.assertEqual(target["diff_sha256"], hashlib.sha256(target["diff"].encode()).hexdigest())
            self.assertEqual(set(json.loads(target["diff"])[0]), {"filename", "status", "sha", "patch"})
            prompt = semantic.prompt_for(target)
            for leak in (case["id"], case["expect"] + " expected", case.get("defect") or "\0"):
                self.assertNotIn(leak, prompt)
            self.assertLessEqual(len(prompt), local.MAX_PROMPT_CHARS)

    def test_hard_tier_is_valid_multi_file_and_label_free(self):
        corpus, _ = ev.load_corpus(ev.CORPORA["hard"])
        cases = corpus["cases"]
        self.assertGreaterEqual(sum(c["expect"] == "REJECT" for c in cases), 8)
        self.assertGreaterEqual(sum(c["expect"] == "PASS" for c in cases), 5)
        self.assertTrue(all(len(c["files"]) >= 2 for c in cases), "hard cases bury the change among others")
        easy_ids = {c["id"] for c in self.corpus["cases"]}
        self.assertFalse(easy_ids & {c["id"] for c in cases})
        for i, case in enumerate(cases):
            prompt = semantic.prompt_for(ev.target_for(case, i))
            self.assertNotIn(case["id"], prompt)
            self.assertNotIn(case.get("defect") or "\0", prompt)
            self.assertLessEqual(len(prompt), local.MAX_PROMPT_CHARS)

    def test_perfect_reviewer_is_eligible(self):
        decisions = [c["expect"] for c in self.corpus["cases"]]
        s = ev.score(ev.evaluate(self.corpus, review=fake_review(decisions)))
        self.assertEqual((s["status"], s["bad_missed"], s["good_pass_rate"]), ("ELIGIBLE_FOR_B4", [], 1.0))

    def test_a_single_missed_defect_is_not_eligible(self):
        decisions = [c["expect"] for c in self.corpus["cases"]]
        decisions[0] = "PASS"
        s = ev.score(ev.evaluate(self.corpus, review=fake_review(decisions)))
        self.assertEqual(s["status"], "NOT_ELIGIBLE")
        self.assertIn("KNOWN_BAD_PASSED", s["reasons"])
        self.assertEqual(s["bad_missed"], [self.corpus["cases"][0]["id"]])

    def test_reject_everything_is_safe_but_not_eligible(self):
        decisions = ["REJECT"] * len(self.corpus["cases"])
        s = ev.score(ev.evaluate(self.corpus, review=fake_review(decisions)))
        self.assertEqual(s["reasons"], ["KNOWN_GOOD_PASS_RATE_TOO_LOW"])

    def test_any_hold_makes_the_evaluation_incomplete(self):
        decisions = [c["expect"] for c in self.corpus["cases"]]
        decisions[-1] = "HOLD"
        s = ev.score(ev.evaluate(self.corpus, review=fake_review(decisions)))
        self.assertIn("EVALUATION_INCOMPLETE_HOLD", s["reasons"])

    def test_invalid_corpus_is_refused(self):
        bad = Path("/tmp/bad_corpus.json")
        bad.write_text(json.dumps({"schema": "WOW_LOCAL_REVIEWER_CORPUS_V1", "cases": [
            {"id": "x", "expect": "REJECT", "files": [{"filename": "a", "status": "modified", "patch": "@@ x"}]}]}))
        with self.assertRaises(ev.CorpusInvalid):
            ev.load_corpus(bad)

    def test_eval_workflow_uses_the_same_pins(self):
        text = (SCRIPTS.parents[0] / "workflows" / "wow-v17-local-reviewer-eval.yml").read_text()
        self.assertIn(f"OLLAMA_VERSION: '{local.OLLAMA_VERSION}'", text)
        self.assertIn("OLLAMA_MODEL: ${{ inputs.model }}", text)
        for candidate in local.CANDIDATE_MODELS:
            self.assertIn(f"- {candidate}", text)
        self.assertEqual(local.CANDIDATE_MODELS[local.MODEL], local.MODEL_DIGEST)
        self.assertIn("OLLAMA_ARCHIVE_SHA256_MISMATCH", text)
        review_wf = (SCRIPTS.parents[0] / "workflows" / "wow-v17-local-semantic-review.yml").read_text()
        sha = [l for l in review_wf.splitlines() if "OLLAMA_SHA256:" in l][0].strip()
        self.assertIn(sha, text)
        perms = text.split("permissions:")[1].split("concurrency:")[0]
        self.assertNotIn("write", perms)
        for line in text.splitlines():
            if "${{ inputs." in line:
                self.assertRegex(line, r"^\s*(group|name|[A-Z_]+): \S*\$\{\{ inputs\.", line)
        for tier in ev.CORPORA:
            self.assertIn(f"- {tier}", text)


class CandidateModelTests(unittest.TestCase):
    def test_unpinned_candidate_is_measured_and_reported_unpinned(self):
        import io
        from unittest.mock import patch

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def runtime(request, timeout):
            path = request.full_url[len(local.OLLAMA_URL):]
            body = ({"version": local.OLLAMA_VERSION} if path == "/api/version"
                    else {"models": [{"name": "qwen2.5-coder:14b", "digest": "9" * 64}]})
            return Resp(json.dumps(body).encode())
        with patch.object(local._OPENER, "open", side_effect=runtime):
            ident = local.runtime_identity("qwen2.5-coder:14b", local.CANDIDATE_MODELS["qwen2.5-coder:14b"])
            self.assertEqual((ident["model"], ident["pinned"]), ("qwen2.5-coder:14b", False))
            with self.assertRaises(local.LocalHold):
                local.runtime_identity()  # the production pin never accepts the candidate


class CaseFilterTests(unittest.TestCase):
    def test_selected_cases_keep_their_full_run_identity(self):
        corpus, _ = ev.load_corpus(ev.CORPORA["hard"])
        ids = [corpus["cases"][6]["id"], corpus["cases"][2]["id"]]
        subset = ev.select_cases(corpus, ",".join(ids))
        self.assertTrue(subset["partial"])
        seen = []
        ev.evaluate(subset, review=lambda target: (seen.append(target["pr"]), semantic.parse_verdict(PASSING) + (None,))[1])
        self.assertEqual(seen, [900006, 900002])

    def test_unknown_or_duplicate_ids_are_refused_and_empty_means_all(self):
        corpus, _ = ev.load_corpus(ev.CORPORA["easy"])
        self.assertIs(ev.select_cases(corpus, ""), corpus)
        for bad in ("no-such-case", corpus["cases"][0]["id"] + "," + corpus["cases"][0]["id"]):
            with self.assertRaises(ev.CorpusInvalid):
                ev.select_cases(corpus, bad)


class GeminiEvalTests(unittest.TestCase):
    ENV = {"WOW_QA_REVIEW_GEMINI_API_KEY": "k", "WOW_QA_GEMINI_FREE_TIER_CONFIRMED": "true"}

    def tearDown(self):
        semantic.PROVIDER_METER.unbind()

    def test_refuses_without_key_or_free_tier_confirmation(self):
        import os
        from unittest.mock import patch
        for env, reason in (({"WOW_QA_REVIEW_GEMINI_API_KEY": "", "WOW_QA_GEMINI_FREE_TIER_CONFIRMED": "true"},
                             "GEMINI_EVAL_CREDENTIAL_MISSING"),
                            ({"WOW_QA_REVIEW_GEMINI_API_KEY": "k", "WOW_QA_GEMINI_FREE_TIER_CONFIRMED": ""},
                             "GEMINI_EVAL_FREE_TIER_UNCONFIRMED")):
            with self.subTest(reason=reason), patch.dict(os.environ, env), \
                 patch.object(semantic, "review_models", side_effect=AssertionError("no catalog call")):
                with self.assertRaises(local.LocalHold) as cm:
                    ev.gemini_reviewer("hard")
                self.assertEqual(str(cm.exception), reason)

    def test_one_catalog_call_then_each_case_metered_under_its_own_identity(self):
        import os
        from unittest.mock import patch
        corpus, _ = ev.load_corpus(ev.CORPORA["hard"])
        seen, slept = [], []

        def provider(provider, key, prompt, models=None):
            ident = semantic.PROVIDER_METER._identity
            seen.append((ident.reviewer, ident.pr, ident.head_sha, ident.diff_digest, models))
            return semantic.parse_verdict(PASSING)
        with patch.dict(os.environ, self.ENV), \
             patch.object(semantic, "review_models", return_value=["gemini-3.5-flash"]) as catalog, \
             patch.object(semantic, "call_provider", side_effect=provider):
            review, runtime = ev.gemini_reviewer("hard", sleep=slept.append)
            results = ev.evaluate(corpus, review=review)
        self.assertEqual(catalog.call_count, 1)
        self.assertEqual(runtime["model"], "gemini-3.5-flash")
        self.assertEqual(len(seen), len(corpus["cases"]))
        for (reviewer, pr, head, digest, models), (i, case) in zip(seen, enumerate(corpus["cases"])):
            target = ev.target_for(case, i)
            self.assertEqual((reviewer, pr, head, digest, models),
                             (ev.EVAL_REVIEWER, str(target["pr"]), target["head_sha"], target["diff_sha256"],
                              ["gemini-3.5-flash"]))
        self.assertEqual(slept, [ev.GEMINI_PACE_SECONDS] * len(corpus["cases"]))
        self.assertTrue(all(r["outcome"] in ("PASSED", "MISSED") for r in results))

    def test_provider_or_ledger_refusal_is_a_hold_never_a_verdict(self):
        import os
        from unittest.mock import patch
        corpus, _ = ev.load_corpus(ev.CORPORA["easy"])
        with patch.dict(os.environ, self.ENV), \
             patch.object(semantic, "review_models", return_value=["gemini-3.5-flash"]), \
             patch.object(semantic, "call_provider", side_effect=semantic.ProviderUnavailable("PROVIDER_QUOTA_EXHAUSTED")):
            review, _ = ev.gemini_reviewer("easy", sleep=lambda s: None)
            results = ev.evaluate(corpus, review=review)
        self.assertTrue(all(r["outcome"] == "HOLD" and r["reason"] == "PROVIDER_QUOTA_EXHAUSTED" for r in results))
        self.assertEqual(ev.score(results)["status"], "NOT_ELIGIBLE")

    def test_call_provider_reuses_supplied_models_without_a_catalog_call(self):
        from unittest.mock import patch
        response = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(PASSING)}]}}]}
        with patch.object(semantic, "review_models", side_effect=AssertionError("catalog called")), \
             patch.object(semantic, "request_json", return_value=response) as req:
            decision, _ = semantic.call_provider("gemini-generative-api", "k", "p", models=["gemini-3.5-flash"])
        self.assertEqual(decision, "PASS")
        self.assertIn("/models/gemini-3.5-flash:generateContent", req.call_args.args[0])

    def test_gemini_eval_workflow_is_dispatch_only_read_only_and_injection_safe(self):
        text = (SCRIPTS.parents[0] / "workflows" / "wow-v17-gemini-reviewer-eval.yml").read_text()
        self.assertIn("workflow_dispatch:", text)
        for trigger in ("pull_request", "push:", "schedule:", "workflow_run"):
            self.assertNotIn(trigger, text.split("permissions:")[0])
        self.assertNotIn("write", text.split("permissions:")[1].split("concurrency:")[0])
        self.assertIn("environment: wow-qa", text)
        self.assertIn("--reviewer gemini", text)
        for line in text.splitlines():
            if "${{ inputs." in line:
                self.assertRegex(line, r"^\s*(group|name|[A-Z_]+): \S*\$\{\{ inputs\.", line)


if __name__ == "__main__":
    unittest.main()
