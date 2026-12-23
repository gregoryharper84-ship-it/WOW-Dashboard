"""A finished Claude worker's outcome reaches the existing ledger exactly once."""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import uuid
from pathlib import Path

import pytest
import yaml

from v17 import engineering_delivery_ledger as dl
from v17 import engineering_receipts as er

ROOT = Path(__file__).resolve().parents[2]
FLOW = ROOT / ".github/workflows/wow-v17-engineering-delivery-ledger.yml"
WORKER = ROOT / dl.WORKFLOW_PATH
RUN = 51064893344
URL = "https://ledger.invalid"
# Field-for-field the comment run 51064893344 left on #2401.
BASE = {
    "incident": "#2401", "disposition": "UNRESOLVED_TYPED_FAILURE", "delivery": "FAILED",
    "delivery_code": "ACTIONABLE_REPAIR_IMPLEMENTATION_FAILED",
    "accountable_owner": "gregoryharper84-ship-it",
    "next_authorized_action": "Re-dispatch implementation under a fresh lease.",
    "revisit_trigger": "Next dispatcher cycle.", "workflow_run_id": str(RUN),
    "run_attempt": "1", "provider": "Anthropic fallback", "risk_class": "R1",
    "lease_group": "P0_RECOMMENDATION_RESTORE", "lease_epoch": "2",
    "worker_id": f"github-actions:{RUN}:1:anthropic", "implementation_head_sha": "NONE",
    "pull_request": "NONE", "independent_qa_approval": "false",
    "merge_or_deploy_authorized": "false", "can_execute": "false",
    "terminal_authority": "V17_TERMINAL_REDUCER",
}


def body(**changes):
    return (f"<!-- WOW_REPAIR_DELIVERY_RECEIPT:run={RUN}:attempt=1 -->\n"
            "### WOW V17 repair delivery receipt (append-only)\n"
            + "\n".join(f"- {k}: {v}" for k, v in {**BASE, **changes}.items()))


def reader(comments, *, step="success", run=None, incident="2401"):
    paths = []

    def read(path):
        paths.append(path)
        if path.endswith(f"/actions/runs/{RUN}"):
            return {"id": RUN, "path": dl.WORKFLOW_PATH, "event": "workflow_dispatch",
                    "head_branch": "main", "status": "completed", "run_attempt": 1,
                    "created_at": "2026-12-22T13:05:44Z",
                    "display_title": f"wow-v17-claude-engineering-worker lease=G incident={incident}",
                    **(run or {})}
        if "/jobs?" in path:
            steps = [] if step is None else [{"name": dl.RECEIPT_STEP, "conclusion": step}]
            return {"total_count": 1, "jobs": [{"name": dl.JOB_NAME, "steps": steps}]}
        return [{"user": {"login": who}, "body": text} for who, text in comments]

    read.paths = paths
    return read


@pytest.fixture
def store(monkeypatch):
    rows = []

    def fake(request, timeout=0):
        if request.get_method() == "POST":
            rows.append({**json.loads(request.data), "receipt_id": str(uuid.uuid4()),
                         "can_execute": False})
            out = rows[-1:]
        elif "worker_run_id=eq." in request.full_url:
            out = [r for r in rows if r["worker_run_id"].replace(":", "%3A") in request.full_url]
        else:
            out = [r for r in rows if r["receipt_id"] in request.full_url]
        return io.BytesIO(json.dumps(out).encode())

    monkeypatch.setattr(er, "urlopen", fake)
    return rows


BOT = dl.RECEIPT_AUTHOR


def test_real_failed_run_is_recorded_once_with_its_exact_reason(store):
    read = reader([(BOT, body())])
    assert dl.record_run(read, RUN, URL, "k").startswith("PERSISTED_AND_VERIFIED:incident=2401")
    assert dl.record_run(read, RUN, URL, "k") == "ALREADY_RECORDED"
    row, = store
    assert (row["provider"], row["role"], row["lease_epoch"]) == ("claude", "implementer", 2)
    assert row["disposition"] == "BLOCKED_WITH_EXACT_REASON"
    assert row["typed_blocker"] == "ACTIONABLE_REPAIR_IMPLEMENTATION_FAILED"
    assert row["tests"][0]["native_disposition"] == "UNRESOLVED_TYPED_FAILURE"
    assert "qa_decision" not in row and "release_decision" not in row


def test_non_amrt_pr_outcome_is_recorded(store):
    text = body(incident="#3184", disposition="PR_CREATED", delivery="PR_READY",
                delivery_code="NONE", pull_request="3400", implementation_head_sha="a" * 40)
    dl.record_run(reader([(BOT, text)], incident="3184"), RUN, URL, "k")
    assert store[0]["incident_id"] == "3184"
    assert (store[0]["disposition"], store[0]["pr_number"]) == ("PR_CREATED", 3400)


def test_no_action_run_writes_nothing(store):
    assert dl.record_run(reader([], step="skipped"), RUN, URL, "k") == "NO_REPAIR_ATTEMPT"
    assert store == []


def test_auto_run_searches_the_repository_comments(store):
    read = reader([(BOT, body())], incident="AUTO")
    dl.record_run(read, RUN, URL, "k")
    assert any("/issues/comments?since=" in p for p in read.paths)


@pytest.mark.parametrize("read,code", [
    (reader([(BOT, body())], step=None), "DELIVERY_RECEIPT_STEP_NOT_SUCCESSFUL"),
    (reader([(BOT, body())], step="failure"), "DELIVERY_RECEIPT_STEP_NOT_SUCCESSFUL"),
    (reader([]), "DELIVERY_RECEIPT_MISSING_OR_DUPLICATE"),
    (reader([("someone-else", body())]), "DELIVERY_RECEIPT_MISSING_OR_DUPLICATE"),
    (reader([(BOT, body()), (BOT, body())]), "DELIVERY_RECEIPT_MISSING_OR_DUPLICATE"),
    (reader([(BOT, body())] * 100), "DELIVERY_COMMENTS_NOT_EXHAUSTIVE"),
    (reader([(BOT, body())], run={"head_branch": "x"}), "DELIVERY_RUN_IDENTITY_INVALID"),
    (reader([(BOT, body())], run={"path": "other.yml"}), "DELIVERY_RUN_IDENTITY_INVALID"),
    (reader([(BOT, body())], run={"status": "in_progress"}), "DELIVERY_RUN_NOT_COMPLETED"),
    (reader([(BOT, body(can_execute="true"))]), "DELIVERY_RECEIPT_GOVERNANCE_INVALID"),
    (reader([(BOT, body(independent_qa_approval="true"))]), "DELIVERY_RECEIPT_GOVERNANCE_INVALID"),
    (reader([(BOT, body(workflow_run_id="1"))]), "DELIVERY_RECEIPT_RUN_MISMATCH"),
    (reader([(BOT, body() + "\n- incident: #1")]), "DELIVERY_RECEIPT_FIELD_DUPLICATE"),
    (reader([(BOT, body(disposition="FIXED_AND_VERIFIED"))]), "DELIVERY_RECEIPT_DISPOSITION_UNKNOWN"),
    (reader([(BOT, body(delivery_code="free text"))]), "DELIVERY_RECEIPT_CODE_INVALID"),
])
def test_unproven_receipts_fail_typed_and_write_nothing(store, read, code):
    with pytest.raises(dl.DeliveryError, match=code):
        dl.record_run(read, RUN, URL, "k")
    assert store == []


@pytest.mark.parametrize("field,value", [
    ("incident_id", "9999"), ("disposition", "PR_CREATED"), ("typed_blocker", "OTHER_CODE"),
    ("head_sha", "b" * 40), ("pr_number", 12), ("lease_epoch", 3), ("lease_id", "OTHER"),
    ("tests", []), ("qa_decision", "PASS"),
])
def test_conflicting_existing_row_is_held_not_treated_as_a_replay(store, field, value):
    read = reader([(BOT, body())])
    dl.record_run(read, RUN, URL, "k")
    store[0][field] = value
    with pytest.raises(dl.DeliveryError, match="DELIVERY_LEDGER_CONFLICTING_RECEIPT"):
        dl.record_run(read, RUN, URL, "k")
    assert len(store) == 1


def test_two_existing_rows_for_one_attempt_are_a_conflict(store):
    read = reader([(BOT, body())])
    dl.record_run(read, RUN, URL, "k")
    store.append(dict(store[0]))
    with pytest.raises(dl.DeliveryError, match="DELIVERY_LEDGER_CONFLICTING_RECEIPT"):
        dl.record_run(read, RUN, URL, "k")


def test_concurrency_serializes_one_run_and_never_drops_another():
    """A shared group keeps one pending run, so a third outcome would be lost."""
    group = yaml.load(FLOW.read_text(), Loader=yaml.BaseLoader)["concurrency"]
    key = ("${{ github.event.workflow_run.id || "
           "github.event.client_payload.worker_run_id || inputs.worker_run_id }}")
    # Event, dispatch and manual replays of one run share the key; distinct runs do not.
    assert group["group"] == "wow-v17-engineering-delivery-ledger-" + key
    assert group["cancel-in-progress"] == "false"
    assert group["queue"] == "max"


@pytest.mark.parametrize("name", ["SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SERVICE_KEY"])
def test_either_service_key_name_is_accepted(monkeypatch, name):
    for other in ("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SERVICE_KEY"):
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "k")
    monkeypatch.setenv("WORKER_RUN_ID", str(RUN))
    seen = []

    def fake_record(read, run, url, key, **kwargs):
        seen.append((key, kwargs))
        return "OK"

    monkeypatch.setattr(dl, "record_run", fake_record)
    assert dl.main() == 0 and seen == [("k", {"wait_seconds": dl.WAIT_FOR_COMPLETION_SECONDS})]


def test_missing_credential_is_typed(store):
    with pytest.raises(dl.DeliveryError, match="DELIVERY_LEDGER_CREDENTIAL_UNAVAILABLE"):
        dl.record_run(reader([(BOT, body())]), RUN, URL, "")


def test_every_code_the_worker_can_emit_is_accepted():
    source = WORKER.read_text()
    codes = set(re.findall(r"\bfail (ACTIONABLE_REPAIR_[A-Z_]+)", source))
    assert len(codes) >= 10
    for code in codes | {"ACTIONABLE_REPAIR_DELIVERY_UNVERIFIED:NOT_RUN",
                         "ACTIONABLE_REPAIR_DELIVERY_UNVERIFIED:cancelled"}:
        assert dl.to_ledger_row(body(delivery_code=code), run_id=RUN, attempt=1)["typed_blocker"] == code


def test_receipt_contract_matches_the_worker_that_writes_it():
    source = WORKER.read_text()
    jobs = yaml.safe_load(source)["jobs"]
    assert [j["name"] for j in jobs.values()] == [dl.JOB_NAME]
    step, = [s for s in jobs["multi-agent-engineering"]["steps"] if s.get("name") == dl.RECEIPT_STEP]
    assert set(re.findall(r"^- ([a-z_]+): ", step["run"], re.MULTILINE)) == set(BASE)


def test_workflow_is_agent_free_read_only_and_main_only():
    source = FLOW.read_text()
    flow = yaml.load(source, Loader=yaml.BaseLoader)
    assert flow["permissions"] == {"actions": "read", "contents": "read", "issues": "read"}
    assert flow["on"]["workflow_run"]["workflows"] == ["wow-v17-claude-engineering-worker"]
    assert flow["on"]["repository_dispatch"]["types"] == ["claude-worker-completed"]
    assert flow["on"]["workflow_dispatch"]["inputs"]["worker_run_id"]["required"] == "true"
    job, = flow["jobs"].values()
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "github.event_name == 'repository_dispatch'" in job["if"]
    assert [s.get("uses") for s in job["steps"]] == ["actions/checkout@v6", None]
    assert job["steps"][0]["with"] == {"ref": "${{ github.sha }}", "persist-credentials": "false"}
    assert "${{" not in job["steps"][1]["run"]
    assert job["steps"][1]["env"]["WORKER_RUN_ID"] == (
        "${{ github.event.workflow_run.id || github.event.client_payload.worker_run_id "
        "|| inputs.worker_run_id }}"
    )
    assert "ANTHROPIC" not in source and "CLAUDE_CODE" not in source


def test_worker_dispatches_recorder_without_actions_write():
    """GITHUB_TOKEN suppresses workflow_run; repository_dispatch still starts it."""
    worker = yaml.load(WORKER.read_text(), Loader=yaml.BaseLoader)
    assert worker["permissions"]["actions"] == "read"
    assert worker["permissions"]["contents"] == "write"
    step = worker["jobs"]["multi-agent-engineering"]["steps"][-1]
    assert step["name"] == "Queue delivery ledger recorder"
    assert step["if"] == "always()"
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "WORKER_RUN_ID": "${{ github.run_id }}",
    }
    assert "${{" not in step["run"]
    assert "repos/$GITHUB_REPOSITORY/dispatches" in step["run"]
    assert "claude-worker-completed" in step["run"]
    assert "client_payload" in step["run"] and "worker_run_id" in step["run"]


def test_worker_dispatch_step_posts_exact_repository_dispatch(tmp_path):
    worker = yaml.load(WORKER.read_text(), Loader=yaml.BaseLoader)
    step = worker["jobs"]["multi-agent-engineering"]["steps"][-1]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    gh = fake_bin / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf '%s\\n' \"$@\" > \"$CAPTURE_ARGS\"\n"
        "cat > \"$CAPTURE_STDIN\"\n"
    )
    gh.chmod(0o755)
    args_file = tmp_path / "args"
    stdin_file = tmp_path / "stdin"
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "gregoryharper84-ship-it/WOW-Dashboard",
        "WORKER_RUN_ID": str(RUN),
        "GH_TOKEN": "not-a-secret",
        "CAPTURE_ARGS": str(args_file),
        "CAPTURE_STDIN": str(stdin_file),
    }
    subprocess.run(["bash", "-c", step["run"]], env=env, cwd=tmp_path, check=True)
    assert args_file.read_text().splitlines() == [
        "api", "--method", "POST",
        "repos/gregoryharper84-ship-it/WOW-Dashboard/dispatches",
        "--input", "-",
    ]
    assert json.loads(stdin_file.read_text()) == {
        "event_type": "claude-worker-completed",
        "client_payload": {"worker_run_id": str(RUN)},
    }


def test_find_receipt_waits_for_in_progress_worker_to_complete():
    completed = reader([(BOT, body())])
    pending = reader([(BOT, body())], run={"status": "in_progress"})
    states = iter([pending, completed])

    def read(path):
        if path.endswith(f"/actions/runs/{RUN}"):
            return next(states, completed)(path)
        return completed(path)

    now = [0.0]
    sleeps = []

    def clock():
        return now[0]

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    receipt = dl.find_receipt(read, RUN, wait_seconds=5, sleep=sleep, clock=clock)
    assert receipt is not None and receipt[1] == 1
    assert sleeps == [1.0]


def test_find_receipt_wait_timeout_is_still_a_typed_hold():
    pending = reader([(BOT, body())], run={"status": "in_progress"})
    now = [0.0]
    sleeps = []

    def clock():
        return now[0]

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    with pytest.raises(dl.DeliveryError, match="DELIVERY_RUN_NOT_COMPLETED"):
        dl.find_receipt(pending, RUN, wait_seconds=2, sleep=sleep, clock=clock)
    assert sleeps == [1.0, 1.0]
    assert pending.paths.count(f"repos/{dl.REPO}/actions/runs/{RUN}") == 3
