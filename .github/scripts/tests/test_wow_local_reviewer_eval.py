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


if __name__ == "__main__":
    unittest.main()
