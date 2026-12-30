"""The release verifier must use the authenticated worker readback (#1021).

Before this, an exact web SHA always ended in RELEASE_WORKER_SHA_UNVERIFIED:
nothing read the worker, and the same receipt was posted again every hour.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
ENGINE = ROOT / "artifacts/wow-engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from v17 import release_worker_evidence as rwe  # noqa: E402
from v17.lean_production_readback import OBSERVER_PATH, OBSERVER_WORKFLOW, REPO  # noqa: E402

RELEASE = ROOT / ".github/workflows/wow-v17-release-production-verification-agent.yml"
MAIN, OTHER, MERGE = "a" * 40, "b" * 40, "c" * 40
NOW = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)


def _run(run_id=10, *, minutes_ago=20, **changes):
    stamp = (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    run = {
        "id": run_id, "run_attempt": 1, "name": OBSERVER_WORKFLOW, "path": OBSERVER_PATH,
        "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
        "head_branch": "main", "head_sha": MAIN, "status": "completed",
        "conclusion": "success", "event": "schedule",
        "created_at": stamp, "updated_at": stamp,
    }
    run.update(changes)
    return run


def _receipt(**changes):
    receipt = {
        "status": "WEB_WORKER_LIVE_SHA_AND_HEALTH_OBSERVED",
        "target_sha": MAIN, "observed_main_sha": MAIN,
        "web_deploy_id": "dep-web1", "worker_deploy_id": "dep-worker1",
        "health_live": "HTTP_200", "production_verified": False,
        "terminal": "PENDING_SIRT_INDEPENDENT_ACCEPTANCE",
        "model_ready": "UNVERIFIED", "can_execute": False,
    }
    receipt.update(changes)
    return receipt


def test_newest_authentic_observation_of_exact_main_is_selected():
    runs = [_run(9, minutes_ago=80), _run(11, minutes_ago=5), _run(12, minutes_ago=1, head_sha=OTHER)]
    assert rwe.select_observer_run(runs, main_sha=MAIN, now=NOW)["id"] == 11


@pytest.mark.parametrize("changes", [
    {"head_sha": OTHER}, {"path": ".github/workflows/foreign.yml"}, {"name": "foreign"},
    {"head_branch": "feature"}, {"event": "pull_request"}, {"conclusion": "failure"},
    {"status": "in_progress"}, {"repository": {"full_name": "someone/fork"}},
    {"head_repository": {"full_name": "someone/fork"}}, {"updated_at": "not-a-time"},
])
def test_foreign_or_incomplete_observer_run_is_refused(changes):
    with pytest.raises(rwe.WorkerEvidenceHold):
        rwe.select_observer_run([_run(**changes)], main_sha=MAIN, now=NOW)


@pytest.mark.parametrize("minutes", [rwe.MAX_AGE_SECONDS // 60 + 1, -10])
def test_stale_or_future_observation_is_refused(minutes):
    with pytest.raises(rwe.WorkerEvidenceHold):
        rwe.select_observer_run([_run(minutes_ago=minutes)], main_sha=MAIN, now=NOW)


def test_newer_failed_observation_is_not_hidden_by_an_older_success():
    runs = [_run(9, minutes_ago=60), _run(11, minutes_ago=5, conclusion="failure")]
    with pytest.raises(rwe.WorkerEvidenceHold):
        rwe.select_observer_run(runs, main_sha=MAIN, now=NOW)


def test_valid_receipt_is_bound_to_its_run():
    evidence = rwe.validate_receipt(_receipt(), run=_run(), main_sha=MAIN)
    assert evidence == {
        "main_sha": MAIN, "web_deploy_id": "dep-web1", "worker_deploy_id": "dep-worker1",
        "observer_run_id": 10, "observed_at": _run()["updated_at"], "can_execute": False,
    }


@pytest.mark.parametrize("changes", [
    {"status": "READBACK_PENDING_DEPLOY"}, {"status": "READBACK_HOLD"},
    {"target_sha": OTHER}, {"observed_main_sha": OTHER},
    {"worker_deploy_id": ""}, {"worker_deploy_id": "dep-web1"}, {"web_deploy_id": None},
    {"health_live": "HTTP_503"}, {"can_execute": True}, {"production_verified": True},
])
def test_unproven_receipt_is_refused(changes):
    with pytest.raises(rwe.WorkerEvidenceHold):
        rwe.validate_receipt(_receipt(**changes), run=_run(), main_sha=MAIN)


# --- the workflow's own deterministic step -------------------------------

def _steps():
    return yaml.safe_load(RELEASE.read_text(encoding="utf-8"))["jobs"]["release-verification"]["steps"]


def _classify(tmp_path, *, deployed=MAIN, worker=None):
    body = next(s for s in _steps() if s["name"] == "Verify deterministic exact production state")["run"]
    script = textwrap.dedent(re.search(r"python - <<'PY'\n(.*?)\nPY\n", body, re.S).group(1))
    evidence = tmp_path / "artifacts/wow-engine/v17/.release-evidence"
    evidence.mkdir(parents=True)
    (evidence / "health-live.json").write_text(json.dumps({"status": "ok", "can_execute": False}))
    (evidence / "governance.json").write_text(json.dumps(
        {"can_execute": False, "probability_publishable": None, "deployed_sha": deployed}))
    (evidence / "main-sha.txt").write_text(MAIN)
    if worker is not None:
        (evidence / "worker-evidence.json").write_text(worker if isinstance(worker, str) else json.dumps(worker))
    out = tmp_path / "result.json"
    done = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, text=True, capture_output=True,
                          env={**os.environ, "MERGE_SHA": MERGE, "RESULT_PATH": str(out)})
    assert done.returncode == 0, done.stderr
    return json.loads(out.read_text())


def test_proven_worker_clears_only_the_worker_hold(tmp_path):
    worker = rwe.validate_receipt(_receipt(), run=_run(), main_sha=MAIN)
    result = _classify(tmp_path, worker=worker)
    assert result["blocker"] == "INDEPENDENT_ACCEPTANCE_PENDING"
    assert result["reconciliation"] == "WEB_AND_WORKER_SHA_MATCH_MAIN"
    assert result["worker_deploy_id"] == "dep-worker1"
    assert result["status"] == "PENDING"  # never self-certified
    assert result["can_execute"] is False


@pytest.mark.parametrize("worker", [
    None, "not json", "[]",
    {"main_sha": OTHER, "worker_deploy_id": "dep-worker1"},
    {"main_sha": MAIN, "worker_deploy_id": ""},
])
def test_missing_or_foreign_worker_evidence_keeps_the_hold(tmp_path, worker):
    result = _classify(tmp_path, worker=worker)
    assert result["status"] == "PENDING"
    assert result["blocker"] == "RELEASE_WORKER_SHA_UNVERIFIED"


def test_worker_evidence_never_overrides_web_drift(tmp_path):
    worker = rwe.validate_receipt(_receipt(), run=_run(), main_sha=MAIN)
    assert _classify(tmp_path, deployed=OTHER, worker=worker)["blocker"] == "DEPLOYED_SHA_DRIFT"


# --- repeated receipts ---------------------------------------------------

def _result(**changes):
    return {"status": "PENDING", "blocker": "RELEASE_WORKER_SHA_UNVERIFIED",
            "acceptance": "WEB", "reconciliation": "X", "main_sha": MAIN, "can_execute": False, **changes}


def _comment(result, *, login="github-actions[bot]", merge=MERGE, at="2026-12-30T00:00:00Z"):
    return {"user": {"login": login}, "created_at": at, "body": (
        "## Release / Production Verification Agent\n\n"
        f"- protected_main_merge_sha: `{merge}`\n\n~~~json\n{json.dumps(result)}\n~~~\n")}


def test_unchanged_pending_receipt_is_not_posted_again():
    assert rwe.should_publish(_result(main_sha=OTHER), [_comment(_result())], merge_sha=MERGE) is False


@pytest.mark.parametrize("result,comments", [
    (_result(), []),
    (_result(blocker="DEPLOYED_SHA_DRIFT"), [_comment(_result())]),
    (_result(), [_comment(_result(), login="someone")]),
    (_result(), [_comment(_result(), merge=OTHER)]),
    (_result(status="PRODUCTION_VERIFIED"), [_comment(_result())]),
    (_result(acceptance_reasons=["A"]), [_comment(_result(acceptance_reasons=["B"]))]),
    # A -> B -> A must be published: only the latest receipt counts.
    (_result(), [_comment(_result(blocker="B"), at="2026-12-30T01:00:00Z"), _comment(_result())]),
])
def test_changed_first_or_untrusted_receipts_are_published(result, comments):
    assert rwe.should_publish(result, comments, merge_sha=MERGE) is True


# --- workflow wiring -----------------------------------------------------

def test_workflow_has_no_unused_paid_inference_and_no_render_credential():
    text = RELEASE.read_text(encoding="utf-8")
    assert "wow-chatgpt-agent" not in text
    assert "OPENAI_API_KEY" not in text
    assert "RENDER_API_KEY" not in text
    names = [s.get("name") for s in _steps()]
    assert names.index("Capture deterministic release evidence") \
        < names.index("Attach authenticated worker readback") \
        < names.index("Verify deterministic exact production state") \
        < names.index("Publish release verification receipt")
    worker = next(s for s in _steps() if s.get("name") == "Attach authenticated worker readback")
    assert worker["continue-on-error"] is True
