"""#2136 Phase B3: protected local semantic reviewer (shadow only).

Pins: loopback-only runtime, pinned runtime version and model digest, the
security reviewer's exact prompt and verdict contract, no silent truncation,
typed HOLD on every failure, and a receipt that never claims authority.
"""
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import wow_local_semantic_reviewer as local  # noqa: E402

semantic = local.semantic
DIGEST = local.MODEL_DIGEST
DIFF_ENTRIES = [{"filename": "a.py", "status": "modified", "patch": "+x = eval(user_input)"}]
TARGET = {"pr": 7, "head_sha": "a" * 40, "base_sha": "b" * 40, "diff_sha256": "c" * 64,
          "author": "someone", "title": "t", "diff": json.dumps(DIFF_ENTRIES), "file_blobs": {"a.py": "e" * 40}}
PASSING = {"source_review": "PASS", "security_review": "PASS", "probability_integrity_review": "PASS", "findings": []}


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeRuntime:
    def __init__(self, *, version=local.OLLAMA_VERSION, digest=DIGEST, content=PASSING,
                 done_reason="stop", prompt_tokens=1200, chat_error=None):
        self.version, self.digest, self.content = version, digest, content
        self.done_reason, self.prompt_tokens, self.chat_error = done_reason, prompt_tokens, chat_error
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        assert request.full_url.startswith("http://127.0.0.1:11434/"), request.full_url
        path = request.full_url[len(local.OLLAMA_URL):]
        if path == "/api/version":
            body = {"version": self.version}
        elif path == "/api/tags":
            body = {"models": [{"name": local.MODEL, "digest": self.digest}] if self.digest else []}
        else:
            if self.chat_error:
                raise self.chat_error
            content = self.content if isinstance(self.content, str) else json.dumps(self.content)
            body = {"done": True, "done_reason": self.done_reason, "message": {"content": content},
                    "prompt_eval_count": self.prompt_tokens, "eval_count": 90,
                    "prompt_eval_duration": 30_000_000_000, "eval_duration": 9_000_000_000,
                    "load_duration": 2_000_000_000}
        return _Resp(json.dumps(body).encode())


class LocalReviewerTests(unittest.TestCase):
    def run_with(self, runtime, fn, *args):
        with patch.object(local._OPENER, "open", side_effect=runtime):
            return fn(*args)

    def test_runtime_is_loopback_only_and_paths_are_allowlisted(self):
        self.assertTrue(local.OLLAMA_URL.startswith("http://127.0.0.1:"))
        with self.assertRaises(local.LocalHold) as cm:
            local._call("/api/pull", {"model": "anything"})
        self.assertEqual(str(cm.exception), "LOCAL_ENDPOINT_UNTRUSTED")

    def test_runtime_identity_pins_version_and_reports_digest(self):
        ident = self.run_with(FakeRuntime(), local.runtime_identity)
        self.assertEqual(ident, {"ollama_version": local.OLLAMA_VERSION, "model": local.MODEL,
                                 "model_digest": DIGEST, "pinned": bool(local.MODEL_DIGEST)})
        for runtime, reason in ((FakeRuntime(version="0.0.1"), "LOCAL_RUNTIME_VERSION_MISMATCH"),
                                (FakeRuntime(digest=None), "LOCAL_MODEL_NOT_INSTALLED"),
                                (FakeRuntime(digest="not-a-digest"), "LOCAL_MODEL_NOT_INSTALLED")):
            with self.subTest(reason=reason), self.assertRaises(local.LocalHold) as cm:
                self.run_with(runtime, local.runtime_identity)
            self.assertEqual(str(cm.exception), reason)

    def test_model_digest_is_pinned(self):
        self.assertRegex(local.MODEL_DIGEST, r"^[a-f0-9]{64}$")
        ident = self.run_with(FakeRuntime(), local.runtime_identity)
        self.assertTrue(ident["pinned"])
        with self.assertRaises(local.LocalHold) as cm:
            self.run_with(FakeRuntime(digest="0" * 64), local.runtime_identity)
        self.assertEqual(str(cm.exception), "LOCAL_MODEL_DIGEST_MISMATCH")

    def test_pinned_digest_must_match_exactly(self):
        with patch.object(local, "MODEL_DIGEST", "f" * 64):
            with self.assertRaises(local.LocalHold) as cm:
                self.run_with(FakeRuntime(), local.runtime_identity)
            self.assertEqual(str(cm.exception), "LOCAL_MODEL_DIGEST_MISMATCH")
            ok = self.run_with(FakeRuntime(digest="f" * 64), local.runtime_identity)
            self.assertTrue(ok["pinned"])

    def test_review_uses_the_exact_shared_prompt_and_verdict_contract(self):
        runtime = FakeRuntime()
        decision, verdict, usage = self.run_with(runtime, local.review, TARGET)
        self.assertEqual((decision, verdict), semantic.parse_verdict(PASSING))
        sent = json.loads(runtime.requests[-1].data)
        self.assertEqual(sent["format"], semantic.REVIEW_SCHEMA)
        self.assertEqual(sent["messages"], [{"role": "system", "content": semantic.SYSTEM_ROLE},
                                            {"role": "user", "content": semantic.prompt_for(TARGET)}])
        self.assertEqual(sent["options"], {"temperature": 0, "seed": 0, "num_ctx": local.NUM_CTX,
                                           "num_predict": local.NUM_PREDICT})
        self.assertEqual(usage["prompt_tokens"], 1200)
        self.assertEqual(usage["prompt_eval_seconds"], 30.0)

    def test_risk_finding_rejects_and_attribution_is_measured(self):
        content = dict(PASSING, security_review="FAIL", findings=[
            {"severity": "high", "category": "security", "file": "a.py", "detail": "eval of input",
             "evidence": "x = eval(user_input)"},
            {"severity": "low", "category": "security", "file": "invented.py", "detail": "made up",
             "evidence": "not in the diff"}])
        decision, verdict, _ = self.run_with(FakeRuntime(content=content), local.review, TARGET)
        self.assertEqual(decision, "REJECT")
        receipt = local.make_receipt(TARGET, decision=decision, verdict=verdict)
        self.assertEqual(receipt["finding_attribution"], [
            {"file_is_changed_path": True, "evidence_found_in_diff": True},
            {"file_is_changed_path": False, "evidence_found_in_diff": False}])

    def test_every_failure_is_a_typed_hold(self):
        cases = (
            (FakeRuntime(done_reason="length"), "LOCAL_OUTPUT_TRUNCATED"),
            (FakeRuntime(prompt_tokens=local.NUM_CTX - local.NUM_PREDICT), "LOCAL_PROMPT_TRUNCATED_BY_RUNTIME"),
            (FakeRuntime(content="not json"), "LOCAL_OUTPUT_NOT_JSON"),
            (FakeRuntime(content={"verdict": "PASS"}), "LOCAL_SEMANTIC_SCHEMA_INVALID"),
            (FakeRuntime(chat_error=URLError("down")), "LOCAL_RUNTIME_UNAVAILABLE"),
            (FakeRuntime(chat_error=TimeoutError()), "LOCAL_RUNTIME_UNAVAILABLE"),
        )
        for runtime, reason in cases:
            with self.subTest(reason=reason), self.assertRaises(local.LocalHold) as cm:
                self.run_with(runtime, local.review, TARGET)
            self.assertEqual(str(cm.exception), reason)

    def test_oversized_prompt_is_refused_before_inference(self):
        big = dict(TARGET, diff="x" * (local.MAX_PROMPT_CHARS + 1))
        runtime = FakeRuntime()
        with self.assertRaises(local.LocalHold) as cm:
            self.run_with(runtime, local.review, big)
        self.assertEqual(str(cm.exception), "LOCAL_PROMPT_EXCEEDS_CONTEXT")
        self.assertEqual(runtime.requests, [])

    def test_local_review_never_uses_the_paid_provider_path(self):
        with patch.object(semantic, "request_json", side_effect=AssertionError("provider path used")):
            decision, _, _ = self.run_with(FakeRuntime(), local.review, TARGET)
        self.assertEqual(decision, "PASS")

    def test_receipt_never_claims_authority(self):
        receipt = local.make_receipt(TARGET, decision="PASS", verdict=semantic.parse_verdict(PASSING)[1])
        self.assertEqual((receipt["authority"], receipt["publishes_check"], receipt["counts_toward_release"],
                          receipt["external_inference"], receipt["can_execute"]),
                         ("SHADOW_ADVISORY_ONLY", False, False, False, False))

    def test_main_requires_protected_main_and_writes_a_hold_receipt(self):
        out = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "local-review-test.json"
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "someone/else", "GITHUB_REF": "refs/heads/main"}):
            self.assertEqual(local.main(["--pr", "7", "--head-sha", "a" * 40, "--output", str(out)]), 1)
        env = {"GITHUB_REPOSITORY": semantic.REPO, "GITHUB_REF": "refs/heads/main", "GH_READ_TOKEN": "t"}
        with patch.dict(os.environ, env), \
             patch.object(semantic, "capture", side_effect=semantic.Hold("PR_NOT_OPEN")):
            self.assertEqual(local.main(["--pr", "7", "--head-sha", "a" * 40, "--output", str(out)]), 1)
        receipt = json.loads(out.read_text())
        self.assertEqual((receipt["decision"], receipt["reason"], receipt["publishes_check"]),
                         ("HOLD", "PR_NOT_OPEN", False))

    def test_main_writes_a_full_receipt_for_a_completed_review(self):
        out = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "local-review-ok.json"
        env = {"GITHUB_REPOSITORY": semantic.REPO, "GITHUB_REF": "refs/heads/main", "GH_READ_TOKEN": "t"}
        with patch.dict(os.environ, env), patch.object(semantic, "capture", return_value=TARGET), \
             patch.object(local._OPENER, "open", side_effect=FakeRuntime()):
            self.assertEqual(local.main(["--pr", "7", "--head-sha", "a" * 40, "--output", str(out)]), 0)
        receipt = json.loads(out.read_text())
        self.assertEqual((receipt["decision"], receipt["head_sha"], receipt["runtime"]["model_digest"]),
                         ("PASS", "a" * 40, DIGEST))
        stdout = io.StringIO()
        with patch.dict(os.environ, env), patch.object(semantic, "capture", return_value=TARGET), \
             patch.object(local._OPENER, "open", side_effect=FakeRuntime()), patch("sys.stdout", stdout):
            local.main(["--pr", "7", "--head-sha", "a" * 40, "--output", str(out)])
        logged = [line for line in stdout.getvalue().splitlines() if line.startswith("LOCAL_SEMANTIC_RECEIPT:")]
        self.assertEqual(json.loads(logged[0].split(":", 1)[1]), json.loads(out.read_text()))


if __name__ == "__main__":
    unittest.main()


class WorkflowPinTests(unittest.TestCase):
    WORKFLOW = SCRIPTS.parents[0] / "workflows" / "wow-v17-local-semantic-review.yml"

    def test_workflow_pins_match_the_worker(self):
        text = self.WORKFLOW.read_text()
        self.assertIn(f"OLLAMA_VERSION: '{local.OLLAMA_VERSION}'", text)
        self.assertIn(f"OLLAMA_MODEL: '{local.MODEL}'", text)
        self.assertIn("OLLAMA_HOST: '127.0.0.1:11434'", text)
        self.assertIn("OLLAMA_ARCHIVE_SHA256_MISMATCH", text)

    def test_workflow_is_read_only_and_dispatch_only(self):
        text = self.WORKFLOW.read_text()
        self.assertIn("workflow_dispatch:", text)
        for trigger in ("pull_request", "push:", "schedule:", "workflow_run"):
            self.assertNotIn(trigger, text.split("permissions:")[0])
        perms = text.split("permissions:")[1].split("concurrency:")[0]
        self.assertNotIn("write", perms)
        import re
        # Inputs may only reach YAML values (env/group/name), never a shell line.
        for line in text.splitlines():
            if "${{ inputs." in line:
                self.assertRegex(line, r"^\s*(group|name|[A-Z_]+): \S*\$\{\{ inputs\.", line)
