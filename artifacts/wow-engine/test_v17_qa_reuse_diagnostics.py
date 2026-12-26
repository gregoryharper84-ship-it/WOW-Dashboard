"""Regression for QA reuse-step diagnostics and bounded GitHub API retries.

The reuse step must log the typed HOLD reason from ``--discover-reuse`` instead
of letting ``set -e`` discard it at the command-substitution assignment. The
receipt reader must retry only transient GitHub API read failures, within fixed
attempt and sleep bounds.
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from io import BytesIO
from datetime import datetime, timedelta, timezone
from pathlib import Path
from textwrap import dedent
from urllib.error import HTTPError, URLError

import pytest

ROOT = Path(__file__).resolve().parents[2]
QA_WF = ROOT / ".github/workflows/wow-v17-independent-qa-check.yml"
RECEIPT = ROOT / ".github/scripts/independent_source_review_receipt.py"
REPO = "gregoryharper84-ship-it/WOW-Dashboard"
HEAD = "a" * 40

_spec = importlib.util.spec_from_file_location("independent_source_review_receipt_qa_reuse", RECEIPT)
review = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
sys.modules[_spec.name] = review
_spec.loader.exec_module(review)


def _step_script(wf: Path, name: str) -> str:
    body = wf.read_text().split(f"      - name: {name}\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= 6:
            break
        lines.append(line)
    return dedent("\n".join(lines).split("        run: |\n", 1)[1]) + "\n"


FAKE_REUSE_PYTHON = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
mode = os.environ.get("FAKE_DISCOVER_MODE", "hold")
def value(flag):
    return args[args.index(flag) + 1]
if "--capture" in args:
    Path(value("--output")).write_text(json.dumps({
        "pr": {"head": {"sha": os.environ["HEAD_SHA"], "ref": os.environ["HEAD_REF"]},
               "base": {"sha": "b" * 40}},
        "diff_sha256": "d" * 64,
    }))
    sys.exit(0)
if "--discover-reuse" in args:
    out = Path(value("--output"))
    out.mkdir(parents=True, exist_ok=True)
    def write(summary):
        (out / "reuse-summary.json").write_text(json.dumps(summary))
    def emit(summary):
        print(json.dumps(summary, sort_keys=True))
    if mode == "crash":
        sys.exit(2)
    if mode == "reuse":
        summary = {"disposition": "reuse", "reason": "SOURCE_REVIEW_RECEIPT_REUSED",
                   "artifact_id": 77, "index_discovery_used": True,
                   "source_indexed": True, "can_execute": False}
        write(summary)
        (out / "wow-v17-independent-source-review.json").write_text("{}")
        (out / "wow-v17-independent-source-review.json.sha256").write_text("d" * 64)
        (out / "source-review-run.json").write_text("{}")
        emit({"disposition": "reuse", "reason": "SOURCE_REVIEW_RECEIPT_REUSED",
              "index_discovery_used": True, "source_indexed": True})
        sys.exit(0)
    if mode == "hold":
        summary = {"disposition": "hold", "reason": "SOURCE_REVIEW_GITHUB_API_UNAVAILABLE",
                   "artifact_id": None, "matches": [], "can_execute": False}
        write(summary); emit(summary); sys.exit(1)
    if mode == "exception_hold":
        emit({"status": "HOLD", "reason": "SOURCE_REVIEW_GITHUB_TOKEN_MISSING"})
        sys.exit(1)
    if mode == "noisy_hold_summary":
        summary = {"disposition": "hold", "reason": "SOURCE_REVIEW_ARTIFACT_CONFLICT",
                   "artifact_id": None, "matches": [], "can_execute": False}
        write(summary); print("warning: non-json stdout"); sys.exit(1)
    if mode == "missing_disposition_summary":
        write({"disposition": "absent", "reason": "SOURCE_REVIEW_ARTIFACT_MISSING"})
        emit({"status": "HOLD"}); sys.exit(0)
    if mode == "nonzero_absent":
        summary = {"disposition": "absent", "reason": "SOURCE_REVIEW_ARTIFACT_MISSING",
                   "artifact_id": None, "matches": [], "can_execute": False}
        write(summary); emit(summary); sys.exit(2)
    summary = {"disposition": "absent", "reason": "SOURCE_REVIEW_ARTIFACT_MISSING",
               "artifact_id": None, "matches": [], "can_execute": False}
    write(summary); emit(summary); sys.exit(0)
sys.exit(2)
'''


def _run_reuse_step(tmp_path, mode):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    fake_python = bindir / "python"
    fake_python.write_text(FAKE_REUSE_PYTHON)
    fake_python.chmod(fake_python.stat().st_mode | stat.S_IEXEC)
    runner = tmp_path / "runner"
    runner.mkdir(exist_ok=True)
    out = tmp_path / "github-output.txt"
    env = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        RUNNER_TEMP=str(runner),
        GITHUB_OUTPUT=str(out),
        GITHUB_REPOSITORY=REPO,
        GITHUB_RUN_ID="9999",
        PR_NUMBER="7",
        HEAD_SHA=HEAD,
        HEAD_REF="fix/issue-1830",
        POLICY_MODE="provider_advisory",
        GITHUB_TOKEN="read-only",
        FAKE_DISCOVER_MODE=mode,
    )
    proc = subprocess.run(
        ["bash", "-c", _step_script(
            QA_WF, "Discover verified same-evidence prior source-review receipt")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    return proc, out.read_text() if out.exists() else ""


def test_reuse_step_logs_typed_hold_reason_instead_of_set_e_abort(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "hold")
    assert proc.returncode == 1
    assert ("::error::SOURCE_REVIEW_RECEIPT_REUSE_HOLD:"
            "SOURCE_REVIEW_GITHUB_API_UNAVAILABLE") in proc.stdout
    assert "unspecified" not in proc.stdout
    assert "disposition=hold" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_GITHUB_API_UNAVAILABLE" in outputs.splitlines()


def test_reuse_step_reads_artifact_id_from_private_summary_file(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "reuse")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "artifact_id=77" in outputs.splitlines()
    assert "disposition=reuse" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_RECEIPT_REUSED" in outputs.splitlines()
    assert "run_id=12345" not in proc.stdout
    assert "semantic_producer" not in proc.stdout


def test_reuse_step_absent_disposition_still_succeeds(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "absent")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::notice::SOURCE_REVIEW_RECEIPT_ABSENT:SOURCE_REVIEW_ARTIFACT_MISSING" in proc.stdout
    assert "disposition=absent" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_ARTIFACT_MISSING" in outputs.splitlines()


def test_reuse_step_crash_without_summary_logs_typed_hold(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "crash")
    assert proc.returncode == 1
    assert ("::error::SOURCE_REVIEW_RECEIPT_REUSE_HOLD:"
            "SOURCE_REVIEW_REUSE_DISCOVERY_FAILED") in proc.stdout
    assert "disposition=hold" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_REUSE_DISCOVERY_FAILED" in outputs.splitlines()


def test_reuse_step_preserves_exception_hold_shape_typed_reason(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "exception_hold")
    assert proc.returncode == 1
    assert ("::error::SOURCE_REVIEW_RECEIPT_REUSE_HOLD:"
            "SOURCE_REVIEW_GITHUB_TOKEN_MISSING") in proc.stdout
    assert "SOURCE_REVIEW_REUSE_DISCOVERY_FAILED" not in proc.stdout
    assert "disposition=hold" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_GITHUB_TOKEN_MISSING" in outputs.splitlines()


def test_reuse_step_falls_back_to_summary_when_stdout_is_not_json(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "noisy_hold_summary")
    assert proc.returncode == 1
    assert ("::error::SOURCE_REVIEW_RECEIPT_REUSE_HOLD:"
            "SOURCE_REVIEW_ARTIFACT_CONFLICT") in proc.stdout
    assert "disposition=hold" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_ARTIFACT_CONFLICT" in outputs.splitlines()


def test_reuse_step_falls_back_when_stdout_object_lacks_disposition(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "missing_disposition_summary")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ("::notice::SOURCE_REVIEW_RECEIPT_ABSENT:"
            "SOURCE_REVIEW_ARTIFACT_MISSING") in proc.stdout
    assert "disposition=absent" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_ARTIFACT_MISSING" in outputs.splitlines()


def test_reuse_step_normalizes_nonzero_non_hold_to_typed_hold(tmp_path):
    proc, outputs = _run_reuse_step(tmp_path, "nonzero_absent")
    assert proc.returncode == 1
    assert ("::error::SOURCE_REVIEW_RECEIPT_REUSE_HOLD:"
            "SOURCE_REVIEW_REUSE_DISCOVERY_FAILED") in proc.stdout
    assert "disposition=hold" in outputs.splitlines()
    assert "reason=SOURCE_REVIEW_REUSE_DISCOVERY_FAILED" in outputs.splitlines()


def test_real_discover_reuse_without_token_emits_exception_hold_contract(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    out = tmp_path / "reuse"
    code = review.main([
        "--discover-reuse", "--repository", REPO, "--pr-number", "7",
        "--head-sha", HEAD, "--head-ref", "fix/issue-1830",
        "--base-sha", "b" * 40, "--diff-sha256", "d" * 64,
        "--policy-mode", "provider_advisory", "--output", str(out),
    ])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload == {"status": "HOLD", "reason": "SOURCE_REVIEW_GITHUB_TOKEN_MISSING"}
    assert not (out / "reuse-summary.json").exists()


def test_discover_reuse_console_summary_redacts_semantic_producer_identifiers(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("GITHUB_TOKEN", "read-only")
    discovered = {
        "disposition": "reuse",
        "reason": "SOURCE_REVIEW_RECEIPT_REUSED",
        "artifact_id": 778,
        "index_discovery_used": True,
        "source_indexed": True,
        "semantic_producer": {"run_id": 12345, "run_attempt": 2},
        "matches": [{"semantic_producer": {"run_id": 12345, "run_attempt": 2}}],
        "artifact": {"review": "pass"},
        "run": {"id": 12345, "run_attempt": 2},
        "policy": {"decision": "PASS"},
    }
    monkeypatch.setattr(review, "discover_same_evidence_source_review", lambda **_: discovered)
    monkeypatch.setattr(
        review, "write_artifact",
        lambda artifact, path: path.write_text(json.dumps(artifact), encoding="utf-8"),
    )
    output = tmp_path / "reuse"
    code = review.main([
        "--discover-reuse", "--repository", REPO, "--pr-number", "7",
        "--head-sha", HEAD, "--head-ref", "fix/shared-qa",
        "--base-sha", "b" * 40, "--diff-sha256", "d" * 64,
        "--policy-mode", "provider_advisory", "--output", str(output),
    ])
    console = capsys.readouterr().out
    payload = json.loads(console)
    assert code == 0
    assert payload == {
        "disposition": "reuse",
        "reason": "SOURCE_REVIEW_RECEIPT_REUSED",
        "index_discovery_used": True,
        "source_indexed": True,
    }
    assert "semantic_producer" not in console
    assert "run_id" not in console
    assert "artifact_id" not in console
    local_summary = json.loads((output / "reuse-summary.json").read_text(encoding="utf-8"))
    assert local_summary["semantic_producer"]["run_id"] == 12345
    assert local_summary["artifact_id"] == 778


def _github_api_failure(status, body, headers=None):
    return HTTPError(
        "https://api.github.com/repos/" + review.CANONICAL_REPOSITORY + "/pulls/1822",
        status, "error", headers or {}, BytesIO(json.dumps(body).encode("utf-8")),
    )


def test_github_get_json_retries_transient_network_failure_then_succeeds():
    calls: list[str] = []
    sleeps: list[float] = []

    def opener(request, timeout):
        calls.append(request.full_url)
        assert timeout == 30
        if len(calls) == 1:
            raise URLError("temporary network failure")
        return BytesIO(b'{"number": 1822}')

    result = review._github_get_json(
        repository=review.CANONICAL_REPOSITORY,
        path="/pulls/1822",
        token="read-only",
        sleeper=sleeps.append,
        opener=opener,
        clock=lambda: 0.0,
    )
    assert result == {"number": 1822}
    assert len(calls) == 2
    assert sleeps == [review.GITHUB_API_READ_FALLBACK_BACKOFF_SECONDS]


def test_github_get_json_retries_rate_limit_wait_then_succeeds():
    calls = 0
    sleeps: list[float] = []

    def opener(request, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _github_api_failure(
                403,
                {"message": "API rate limit exceeded for installation"},
                {"Retry-After": "2", "X-RateLimit-Remaining": "0"},
            )
        return BytesIO(b'{"number": 1822}')

    result = review._github_get_json(
        repository=review.CANONICAL_REPOSITORY,
        path="/pulls/1822",
        token="read-only",
        max_attempts=3,
        max_sleep_seconds=10,
        total_budget_seconds=30,
        sleeper=sleeps.append,
        opener=opener,
        clock=lambda: 0.0,
    )
    assert result == {"number": 1822}
    assert calls == 2
    assert sleeps == [2.0]


def test_github_get_json_bounds_transient_5xx_retries():
    calls = 0
    sleeps: list[float] = []

    def opener(request, timeout):
        nonlocal calls
        calls += 1
        raise _github_api_failure(503, {"message": "Service Unavailable"})

    with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_GITHUB_API_UNAVAILABLE"):
        review._github_get_json(
            repository=review.CANONICAL_REPOSITORY,
            path="/pulls/1822",
            token="read-only",
            max_attempts=3,
            max_sleep_seconds=10,
            total_budget_seconds=30,
            fallback_backoff_seconds=2.0,
            sleeper=sleeps.append,
            opener=opener,
            clock=lambda: 0.0,
        )
    assert calls == 3
    assert sleeps == [2.0, 4.0]


@pytest.mark.parametrize(
    ("status", "headers", "body"),
    [
        (404, {}, {"message": "Not Found"}),
        (403, {"X-RateLimit-Remaining": "4999"},
         {"message": "Resource not accessible by integration"}),
        (401, {}, {"message": "Bad credentials"}),
    ],
)
def test_github_get_json_does_not_retry_non_transient_http_failures(status, headers, body):
    calls = 0
    sleeps: list[float] = []

    def opener(request, timeout):
        nonlocal calls
        calls += 1
        raise _github_api_failure(status, body, headers)

    with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_GITHUB_API_UNAVAILABLE"):
        review._github_get_json(
            repository=review.CANONICAL_REPOSITORY,
            path="/pulls/1822",
            token="read-only",
            sleeper=sleeps.append,
            opener=opener,
            clock=lambda: 0.0,
        )
    assert calls == 1
    assert sleeps == []


def test_github_get_json_refuses_rate_limit_wait_over_the_bound():
    calls = 0
    sleeps: list[float] = []

    def opener(request, timeout):
        nonlocal calls
        calls += 1
        raise _github_api_failure(
            403,
            {"message": "API rate limit exceeded for installation"},
            {"Retry-After": "120", "X-RateLimit-Remaining": "0"},
        )

    with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_GITHUB_API_UNAVAILABLE"):
        review._github_get_json(
            repository=review.CANONICAL_REPOSITORY,
            path="/pulls/1822",
            token="read-only",
            max_attempts=5,
            max_sleep_seconds=10,
            total_budget_seconds=20,
            sleeper=sleeps.append,
            opener=opener,
            clock=lambda: 0.0,
        )
    assert calls == 1
    assert sleeps == []


def test_github_download_artifact_retries_transient_api_error_then_downloads():
    api_calls = 0
    sleeps: list[float] = []
    blob_urls: list[str] = []
    redirect = HTTPError(
        f"https://api.github.com/repos/{review.CANONICAL_REPOSITORY}/actions/artifacts/44/zip",
        302, "Found",
        {"Location": "https://pipelines.actions.githubusercontent.com/artifact.zip"},
        BytesIO(b""),
    )

    def api_opener(request, timeout):
        nonlocal api_calls
        api_calls += 1
        if api_calls == 1:
            raise _github_api_failure(503, {"message": "Service Unavailable"})
        location = redirect.headers["Location"]
        redirected = review._TrustedArtifactRedirect().redirect_request(
            request, None, 302, "Found", {"Location": location}, location,
        )
        return blob_opener(redirected, timeout)

    def blob_opener(request, timeout):
        blob_urls.append(request.full_url)
        return BytesIO(b"artifact-zip-bytes")

    result = review._github_download_artifact(
        repository=review.CANONICAL_REPOSITORY,
        artifact_id=44,
        token="read-only",
        sleeper=sleeps.append,
        api_opener=api_opener,
        clock=lambda: 0.0,
    )
    assert result == b"artifact-zip-bytes"
    assert api_calls == 2
    assert blob_urls == ["https://pipelines.actions.githubusercontent.com/artifact.zip"]
    assert sleeps == [review.GITHUB_API_READ_FALLBACK_BACKOFF_SECONDS]


def test_github_download_artifact_retries_transient_blob_download_failure():
    api_calls = 0
    blob_calls = 0
    sleeps: list[float] = []

    def api_opener(request, timeout):
        nonlocal api_calls
        api_calls += 1
        location = "https://pipelines.actions.githubusercontent.com/artifact.zip"
        redirected = review._TrustedArtifactRedirect().redirect_request(
            request, None, 302, "Found", {"Location": location}, location,
        )
        return blob_opener(redirected, timeout)

    def blob_opener(request, timeout):
        nonlocal blob_calls
        blob_calls += 1
        if blob_calls == 1:
            raise URLError("temporary blob failure")
        return BytesIO(b"artifact-zip-bytes")

    result = review._github_download_artifact(
        repository=review.CANONICAL_REPOSITORY,
        artifact_id=44,
        token="read-only",
        max_attempts=3,
        max_sleep_seconds=10,
        total_budget_seconds=30,
        fallback_backoff_seconds=2.0,
        sleeper=sleeps.append,
        api_opener=api_opener,
        clock=lambda: 0.0,
    )
    assert result == b"artifact-zip-bytes"
    assert api_calls == 2
    assert blob_calls == 2
    assert sleeps == [2.0]


def test_github_download_artifact_does_not_retry_non_transient_404():
    calls = 0
    sleeps: list[float] = []

    def api_opener(request, timeout):
        nonlocal calls
        calls += 1
        raise _github_api_failure(404, {"message": "Not Found"})

    with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED"):
        review._github_download_artifact(
            repository=review.CANONICAL_REPOSITORY,
            artifact_id=44,
            token="read-only",
            sleeper=sleeps.append,
            api_opener=api_opener,
            clock=lambda: 0.0,
        )
    assert calls == 1
    assert sleeps == []


def _trusted_index_run(run_id: int, attempt: int = 1):
    return {
        "id": run_id,
        "run_attempt": attempt,
        "workflow_id": review.WORKFLOW_ID,
        "path": review.WORKFLOW_PATH,
        "event": "workflow_run",
        "head_branch": "main",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": "success",
    }


def test_exact_head_index_loads_semantic_producer_without_global_run_scan(monkeypatch):
    now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
    identity = review.exact_evidence_identity(
        repository=REPO,
        pr_number=77,
        head_sha=HEAD,
        head_ref="fix/shared-qa",
        base_sha="b" * 40,
        diff_sha256="d" * 64,
        policy_mode="provider_advisory",
    )
    index_name = f"{review.SOURCE_REVIEW_INDEX_PREFIX}-77-{HEAD}"
    metadata = {
        "id": 700,
        "name": index_name,
        "expired": False,
        "created_at": (now - timedelta(minutes=5)).isoformat(),
        "workflow_run": {"id": 900},
    }
    manifest = {
        "schema_version": 1,
        "repository": REPO,
        "pr_number": 77,
        "head_sha": HEAD,
        "evidence_identity": identity,
        "index_run_id": 900,
        "index_run_attempt": 1,
        "source_review_artifact_id": 701,
        "source_review_run_id": 899,
        "source_review_run_attempt": 1,
    }
    calls = []
    monkeypatch.setattr(review, "_exact_name_artifacts", lambda **kwargs: [metadata])
    monkeypatch.setattr(
        review, "_download_named_json_artifact",
        lambda **kwargs: (manifest, metadata),
    )

    def get_json(path):
        calls.append(path)
        if path == "/actions/runs/900/attempts/1":
            return _trusted_index_run(900)
        if path == "/actions/runs/899/attempts/1":
            return _trusted_index_run(899)
        raise AssertionError(f"unexpected API lookup: {path}")

    runs, cutover, index_found = review._load_indexed_source_review_runs(
        repository=REPO,
        pr_number=77,
        head_sha=HEAD,
        identity=identity,
        json_fetch=get_json,
        artifact_fetch=lambda _: b"",
        now=now,
    )
    assert cutover is False
    assert index_found is True
    assert len(runs) == 1
    assert runs[0]["id"] == 899
    assert runs[0]["_indexed_source_artifact_id"] == 701
    assert calls == ["/actions/runs/900/attempts/1", "/actions/runs/899/attempts/1"]
    assert all("/actions/workflows/" not in path for path in calls)


def test_old_verified_index_marker_completes_legacy_scan_cutover(monkeypatch):
    now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
    index_name = f"{review.SOURCE_REVIEW_INDEX_PREFIX}-77-{HEAD}"
    metadata = {
        "id": 700,
        "name": index_name,
        "expired": False,
        "created_at": (now - timedelta(hours=7)).isoformat(),
        "workflow_run": {"id": 900},
    }
    manifest = {
        "schema_version": 1,
        "repository": REPO,
        "pr_number": 77,
        "head_sha": HEAD,
        "evidence_identity": None,
        "index_run_id": 900,
        "index_run_attempt": 1,
        "source_review_artifact_id": None,
        "source_review_run_id": None,
        "source_review_run_attempt": None,
    }
    monkeypatch.setattr(review, "_exact_name_artifacts", lambda **kwargs: [metadata])
    monkeypatch.setattr(
        review, "_download_named_json_artifact",
        lambda **kwargs: (manifest, metadata),
    )
    runs, cutover, index_found = review._load_indexed_source_review_runs(
        repository=REPO,
        pr_number=77,
        head_sha=HEAD,
        identity={},
        json_fetch=lambda path: _trusted_index_run(900),
        artifact_fetch=lambda _: b"",
        now=now,
    )
    assert runs == []
    assert cutover is True
    assert index_found is True


def test_qa_workflow_publishes_exact_head_index_before_reviewer_and_caps_legacy_bootstrap():
    workflow = QA_WF.read_text()
    names = [line.strip() for line in workflow.splitlines() if line.strip().startswith("- name:")]
    index_position = names.index("- name: Build exact-head source-review discovery index")
    upload_position = names.index("- name: Upload exact-head source-review discovery index")
    reviewer_position = names.index("- name: Mint dedicated semantic reviewer App token")
    assert index_position < upload_position < reviewer_position
    assert "wow-v17-independent-source-review-index-${{ steps.target.outputs.pr_number }}-${{ steps.target.outputs.head_sha }}" in workflow
    index_block = workflow.split("      - name: Build exact-head source-review discovery index", 1)[1].split(
        "      - name: Mint dedicated semantic reviewer App token", 1
    )[0]
    assert "retention-days: 1" in index_block
    assert "source_review_index_artifact.outcome != 'failure'" in workflow
    assert "steps.reuse.outputs.source_indexed != 'true'" in workflow
    assert "steps.reuse.outputs.index_discovery_used != 'true'" in workflow
    assert 'echo "index_discovery_used=$index_discovery_used" >> "$GITHUB_OUTPUT"' in workflow
    assert "artifact_id=$(jq -er '.artifact_id' \"$RUNNER_TEMP/reuse/reuse-summary.json\")" in workflow
    source = RECEIPT.read_text()
    assert "MAX_PRIOR_QA_RUNS_SCANNED = 2000" in source
    assert "SOURCE_REVIEW_INDEX_CUTOVER_GRACE = timedelta(hours=6)" in source


def test_discovery_stops_global_qa_run_scan_after_verified_index_cutover(monkeypatch):
    now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(
        review, "_load_indexed_source_review_runs",
        lambda **kwargs: ([], True, True),
    )
    requested = []

    def get_json(path):
        requested.append(path)
        raise AssertionError(f"global run scan must be disabled after cutover: {path}")

    result = review.discover_same_evidence_source_review(
        repository=REPO,
        pr_number=77,
        head_sha=HEAD,
        head_ref="fix/shared-qa",
        base_sha="b" * 40,
        diff_sha256="d" * 64,
        policy_mode="provider_advisory",
        token="read-only",
        now=now,
        get_json=get_json,
        download_artifact=lambda _: b"",
    )
    assert result["disposition"] == "absent"
    assert result["reason"] == "SOURCE_REVIEW_ARTIFACT_MISSING"
    assert requested == []


@pytest.mark.parametrize("run,attempt,pointer,skip", [
    ("900", "1", None, True),
    ("901", "1", None, False),
    ("900", "2", None, False),
    ("900", "1", 23, False),
    ("", "", None, False),
])
def test_live_empty_index_never_authenticates_itself(monkeypatch, run, attempt, pointer, skip):
    now = datetime(2026, 12, 21, 13, 18, 19, tzinfo=timezone.utc)
    monkeypatch.setenv("GITHUB_RUN_ID", run)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
    metadata = {
        "id": 700, "name": f"{review.SOURCE_REVIEW_INDEX_PREFIX}-77-{HEAD}",
        "created_at": (now - timedelta(seconds=5)).isoformat(), "workflow_run": {"id": 900},
    }
    manifest = {
        "schema_version": 1, "repository": REPO, "pr_number": 77, "head_sha": HEAD,
        "index_run_id": 900, "index_run_attempt": 1, "evidence_identity": None,
        "source_review_artifact_id": pointer, "source_review_run_id": None,
        "source_review_run_attempt": None,
    }
    monkeypatch.setattr(review, "_exact_name_artifacts", lambda **kwargs: [metadata])
    monkeypatch.setattr(review, "_download_named_json_artifact", lambda **kwargs: (manifest, metadata))
    live = dict(_trusted_index_run(900), status="in_progress", conclusion=None)

    def discover():
        return review._load_indexed_source_review_runs(
            repository=REPO, pr_number=77, head_sha=HEAD, identity={},
            json_fetch=lambda path: live, artifact_fetch=lambda _: b"", now=now,
        )

    if skip:
        assert discover()[:2] == ([], False)
        live["head_branch"] = "other"
        with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_WORKFLOW_RUN_UNTRUSTED"):
            discover()
    else:
        with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_WORKFLOW_RUN_UNTRUSTED"):
            discover()
