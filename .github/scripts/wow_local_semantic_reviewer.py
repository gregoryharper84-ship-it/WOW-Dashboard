#!/usr/bin/env python3
"""Protected local semantic reviewer -- SHADOW ONLY (#2136 Phase B3).

Reviews the exact PR diff with a pinned open model on a pinned Ollama runtime
that listens on loopback only. No external inference, no provider key, no
spend. It reuses the security reviewer's exact capture, untrusted-data prompt
and verdict contract (wow_simple_security_review.capture / prompt_for /
parse_verdict), so a local verdict is directly comparable to a cloud one.

Authority: NONE. It publishes no check, writes nothing to GitHub and its
receipt says so. A local verdict may count only after B5 (adversarial
known-good/known-bad evaluation) and B4 (independent actor attestation).

Fail closed: wrong runtime version, wrong model digest, a prompt that could
not fit the context window, truncated or malformed output, or any transport
error is a typed HOLD -- never a PASS.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import wow_simple_security_review as semantic  # noqa: E402

OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_VERSION = "0.40.9"
MODEL = "qwen2.5-coder:7b"
# Full sha256 manifest digest of MODEL as served by OLLAMA_VERSION, observed
# on the first shadow run (main 551a0583, run 46560243121, 2026-12-01). Any
# other digest is a HOLD; changing the model means changing this pin.
MODEL_DIGEST = "dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364"
# Evaluation-only candidates (#2136 B5). Only MODEL/MODEL_DIGEST backs a
# shadow review; a candidate with an empty digest is measured, never trusted.
CANDIDATE_MODELS = {MODEL: MODEL_DIGEST, "qwen2.5-coder:14b": ""}
NUM_CTX = 32768
NUM_PREDICT = 4096
# Conservative bound so the prompt can never be silently truncated by the
# runtime (Ollama drops prompt tokens beyond num_ctx). ~3 chars/token worst
# case for code; checked again against the runtime's own prompt token count.
MAX_PROMPT_CHARS = (NUM_CTX - NUM_PREDICT) * 3
INFERENCE_TIMEOUT_SECONDS = 3 * 60 * 60
RECEIPT_SCHEMA = "WOW_LOCAL_SEMANTIC_REVIEW_V1"
REVIEWER = "wow-v17-local-semantic-reviewer"


class LocalHold(Exception):
    """The local reviewer could not produce an authentic verdict."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(_NoRedirect())


def _call(path, payload=None, *, timeout=30):
    """Loopback-only JSON call to the local runtime. The base URL is a
    constant; callers choose only an allowlisted path."""
    if path not in ("/api/version", "/api/tags", "/api/chat"):
        raise LocalHold("LOCAL_ENDPOINT_UNTRUSTED")
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    request = Request(OLLAMA_URL + path, data=body, method="POST" if body else "GET",
                      headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return json.loads(response.read(2_000_000))
    except HTTPError as exc:
        raise LocalHold("LOCAL_RUNTIME_HTTP_" + str(exc.code)) from None
    except (URLError, TimeoutError, OSError):
        raise LocalHold("LOCAL_RUNTIME_UNAVAILABLE") from None
    except ValueError:
        raise LocalHold("LOCAL_RUNTIME_RESPONSE_INVALID") from None


def runtime_identity(model=MODEL, expected_digest=None):
    expected = MODEL_DIGEST if expected_digest is None else expected_digest
    version = _call("/api/version")
    if not isinstance(version, dict) or version.get("version") != OLLAMA_VERSION:
        raise LocalHold("LOCAL_RUNTIME_VERSION_MISMATCH")
    tags = _call("/api/tags")
    models = tags.get("models") if isinstance(tags, dict) else None
    if not isinstance(models, list):
        raise LocalHold("LOCAL_RUNTIME_RESPONSE_INVALID")
    entry = next((m for m in models if isinstance(m, dict) and m.get("name") == model), None)
    digest = entry.get("digest") if entry else None
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise LocalHold("LOCAL_MODEL_NOT_INSTALLED")
    if expected and digest != expected:
        raise LocalHold("LOCAL_MODEL_DIGEST_MISMATCH")
    return {"ollama_version": version["version"], "model": model, "model_digest": digest,
            "pinned": bool(expected)}


def _attribution(target, verdict):
    """Does each finding point at a real changed file and quote real diff
    text? Recorded for B5 evaluation; never used to drop a finding."""
    changed = set((target.get("file_blobs") or {}).keys())
    diff = target.get("diff") or ""
    try:  # capture() stores the diff as JSON; search the decoded patch text too
        diff += "\n" + "\n".join(str(e.get("patch", "")) for e in json.loads(diff) if isinstance(e, dict))
    except (ValueError, TypeError):
        pass
    return [{"file_is_changed_path": f["file"] in changed,
             "evidence_found_in_diff": f["evidence"].strip() in diff}
            for f in verdict["findings"]]


def review(target, model=MODEL):
    prompt = semantic.prompt_for(target)
    if len(prompt) > MAX_PROMPT_CHARS:
        raise LocalHold("LOCAL_PROMPT_EXCEEDS_CONTEXT")
    started = time.monotonic()
    result = _call("/api/chat", {
        "model": model, "stream": False, "format": semantic.REVIEW_SCHEMA,
        "messages": [{"role": "system", "content": semantic.SYSTEM_ROLE},
                     {"role": "user", "content": prompt}],
        "options": {"temperature": 0, "seed": 0, "num_ctx": NUM_CTX, "num_predict": NUM_PREDICT},
    }, timeout=INFERENCE_TIMEOUT_SECONDS)
    wall = round(time.monotonic() - started, 1)
    if not isinstance(result, dict) or result.get("done") is not True:
        raise LocalHold("LOCAL_OUTPUT_INCOMPLETE")
    if result.get("done_reason") != "stop":
        raise LocalHold("LOCAL_OUTPUT_TRUNCATED")
    prompt_tokens, output_tokens = result.get("prompt_eval_count"), result.get("eval_count")
    if type(prompt_tokens) is not int or type(output_tokens) is not int:
        raise LocalHold("LOCAL_RUNTIME_RESPONSE_INVALID")
    # Never trust a review of a prompt the runtime may have cut short.
    if prompt_tokens >= NUM_CTX - NUM_PREDICT:
        raise LocalHold("LOCAL_PROMPT_TRUNCATED_BY_RUNTIME")
    content = (result.get("message") or {}).get("content")
    if not isinstance(content, str) or len(content) > 70_000:
        raise LocalHold("LOCAL_OUTPUT_INVALID")
    try:
        decision, verdict = semantic.parse_verdict(json.loads(content))
    except ValueError:
        raise LocalHold("LOCAL_OUTPUT_NOT_JSON") from None
    except semantic.Hold as exc:
        raise LocalHold("LOCAL_" + str(exc)) from None

    def seconds(key):
        value = result.get(key)
        return round(value / 1e9, 1) if type(value) is int else None
    usage = {"prompt_tokens": prompt_tokens, "output_tokens": output_tokens, "wall_seconds": wall,
             "prompt_eval_seconds": seconds("prompt_eval_duration"),
             "eval_seconds": seconds("eval_duration"), "load_seconds": seconds("load_duration")}
    return decision, verdict, usage


def make_receipt(target, *, runtime=None, decision="HOLD", verdict=None, usage=None, reason=None):
    receipt = {
        "schema": RECEIPT_SCHEMA, "reviewer": REVIEWER, "repository": semantic.REPO,
        "pr_number": target.get("pr"), "head_sha": target.get("head_sha"),
        "base_sha": target.get("base_sha"), "diff_sha256": target.get("diff_sha256"),
        "decision": decision, "runtime": runtime, "usage": usage,
        "authority": "SHADOW_ADVISORY_ONLY", "publishes_check": False,
        "counts_toward_release": False, "external_inference": False, "can_execute": False,
    }
    if verdict is not None:
        receipt["verdict"] = verdict
        receipt["finding_attribution"] = _attribution(target, verdict)
    if reason is not None:
        receipt["reason"] = reason
    return receipt


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args(argv)
    if (os.environ.get("GITHUB_REPOSITORY") != semantic.REPO
            or os.environ.get("GITHUB_REF") != "refs/heads/main"):
        print("::error::LOCAL_REVIEW_PROTECTED_MAIN_REQUIRED", file=sys.stderr)
        return 1
    if not re.fullmatch(r"[a-f0-9]{40}", args.head_sha):
        print("::error::LOCAL_REVIEW_HEAD_SHA_INVALID", file=sys.stderr)
        return 1
    target = {"pr": args.pr, "head_sha": args.head_sha}
    runtime = None
    try:
        target = semantic.capture(args.pr, args.head_sha, os.environ.get("GH_READ_TOKEN", ""))
        runtime = runtime_identity()
        decision, verdict, usage = review(target)
        receipt = make_receipt(target, runtime=runtime, decision=decision, verdict=verdict, usage=usage)
        code = 0
    except (LocalHold, semantic.Hold) as exc:
        reason = str(exc) if re.fullmatch(r"[A-Z][A-Z0-9_:]{2,120}", str(exc)) else "LOCAL_REVIEW_HOLD"
        receipt = make_receipt(target, runtime=runtime, reason=reason)
        print("::error::" + reason, file=sys.stderr)
        code = 1
    args.output.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("LOCAL_SEMANTIC_REVIEW:" + receipt["decision"] + ":" + str((receipt.get("usage") or {}).get("wall_seconds")))
    # The receipt holds no secret (public PR text, runtime identity, counts);
    # mirror it to the job log so it is readable without artifact access.
    print("LOCAL_SEMANTIC_RECEIPT:" + json.dumps(receipt, sort_keys=True, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
