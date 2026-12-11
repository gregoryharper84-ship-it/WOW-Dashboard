"""The loop consumes amrt_evidence QA/Release blocks; this is their producer.

Before this module nothing in the repository published an ``amrt_evidence``
block, so the operating loop could name the next stage but never reach it.
These tests pin the producer to the evidence the QA and Release checks already
published: it republishes, it never decides, and it never invents an approval.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import pytest

from v17.agent_identity_policy import (
    QA_CHECK, RELEASE_CHECK, REQUIRED_REGRESSION_CHECKS,
)
from v17.amrt_evidence_producer import (
    EvidencePublishHold, evidence_row, published_evidence, publish_missing,
    qa_block, release_block,
)
from v17.amrt_operating_loop import bounded_cycle, cycle_evidence_from_ledger
from v17.amrt_protected_worker_adoption import (
    DeliveryTarget, delivery_target, publish_stage_evidence, run_operating_cycle,
)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
MERGE = "c" * 40
BASE_SHA = "9" * 40
QA_APP = 5245832
RELEASE_APP = 5245833
GHA_APP = 15368
NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
EXPIRES = (NOW + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
INCIDENT = "1021"
OWNER = "gregoryharper84-ship-it"
GROUP = "P0_ENGINEERING_AUTONOMY"
WORKER = "github-actions:9001:1"
REPO_FULL = "gregoryharper84-ship-it/WOW-Dashboard"


def check(name, *, app=GHA_APP, sha=HEAD, conclusion="success",
          status="completed", rid=1, completed_at="2026-12-03T10:00:00Z"):
    return {
        "id": rid, "name": name, "head_sha": sha, "status": status,
        "conclusion": conclusion, "app": {"id": app},
        "completed_at": completed_at,
    }


def regressions(**overrides):
    return [
        check(name, rid=index + 1, **overrides)
        for index, name in enumerate(REQUIRED_REGRESSION_CHECKS)
    ]


def qa_runs(*, app=QA_APP, **overrides):
    return [check(QA_CHECK, app=app, rid=99, **overrides)]


def release_runs(*, app=RELEASE_APP, **overrides):
    return [check(RELEASE_CHECK, app=app, rid=98, **overrides)]


def merged_pull(*, head=HEAD, merge=MERGE, number=2845, base="main"):
    return {
        "number": number, "state": "closed", "merged": True,
        "merge_commit_sha": merge, "merged_at": "2026-12-03T11:00:00Z",
        "base": {"ref": base, "sha": BASE_SHA},
        "head": {"sha": head},
    }


def open_pull(*, head=HEAD, number=2845):
    return {
        "number": number, "state": "open", "merged": False,
        "merge_commit_sha": None, "merged_at": None, "draft": False,
        "head": {"sha": head, "ref": "engineering/app-2845"},
        "base": {"ref": "main", "sha": BASE_SHA},
    }


def passing_qa(*, head_sha=HEAD):
    return qa_block(
        head_sha=head_sha, qa_app_id=str(QA_APP),
        qa_check_runs=qa_runs(sha=head_sha),
        regression_check_runs=regressions(sha=head_sha),
    )


# --------------------------------------------------------------------------
# QA: republish the independent App's own exact-head pass
# --------------------------------------------------------------------------

def test_qa_block_republishes_the_independent_exact_head_pass():
    block = passing_qa()
    assert block == {
        "actor": f"github-app:{QA_APP}",
        "head_sha": HEAD,
        "decision": "PASS",
        "negative_regression_pass": True,
        "receipt_ref": f"github:check-run:99@{HEAD}",
    }


def test_qa_block_refuses_a_same_named_check_from_another_app():
    """The check name is public; the App identity is the authority."""
    with pytest.raises(EvidencePublishHold, match="AMRT_QA_EVIDENCE_FOREIGN_SOURCE"):
        qa_block(
            head_sha=HEAD, qa_app_id=str(QA_APP),
            qa_check_runs=qa_runs(app=RELEASE_APP),
            regression_check_runs=regressions(),
        )


def test_qa_block_refuses_a_missing_pending_or_failing_verdict():
    for runs, code in (
        ([], "AMRT_QA_EVIDENCE_MISSING"),
        (qa_runs(status="in_progress", conclusion=None), "AMRT_QA_EVIDENCE_PENDING"),
        (qa_runs(conclusion="failure"), "AMRT_QA_EVIDENCE_NOT_PASS"),
        (qa_runs(sha=OTHER_HEAD), "AMRT_QA_EVIDENCE_HEAD_MISMATCH"),
    ):
        with pytest.raises(EvidencePublishHold, match=code):
            qa_block(
                head_sha=HEAD, qa_app_id=str(QA_APP), qa_check_runs=runs,
                regression_check_runs=regressions(),
            )


def test_qa_block_requires_every_required_regression_green():
    with pytest.raises(
        EvidencePublishHold, match="AMRT_QA_EVIDENCE_REGRESSION_NOT_GREEN",
    ):
        qa_block(
            head_sha=HEAD, qa_app_id=str(QA_APP), qa_check_runs=qa_runs(),
            regression_check_runs=[
                row for row in regressions()
                if row["name"] != REQUIRED_REGRESSION_CHECKS[1]
            ],
        )


def test_qa_block_refuses_a_run_without_a_durable_identity():
    """The block's receipt ref is the run it names, so that run must exist."""
    for run_id in (0, None, "99", True):
        with pytest.raises(
            EvidencePublishHold, match="AMRT_QA_EVIDENCE_RUN_ID_INVALID",
        ):
            qa_block(
                head_sha=HEAD, qa_app_id=str(QA_APP),
                qa_check_runs=[check(QA_CHECK, app=QA_APP, rid=run_id)],
                regression_check_runs=regressions(),
            )


def test_qa_block_refuses_an_unbound_app_identity():
    for configured in ("", None, "not-an-id"):
        with pytest.raises(
            EvidencePublishHold, match="AMRT_QA_EVIDENCE_APP_IDENTITY_UNBOUND",
        ):
            qa_block(
                head_sha=HEAD, qa_app_id=configured, qa_check_runs=qa_runs(),
                regression_check_runs=regressions(),
            )


# --------------------------------------------------------------------------
# Release: a real merge of the head QA signed, never the Release check itself
# --------------------------------------------------------------------------

def test_release_block_names_the_merge_commit():
    block = release_block(
        head_sha=HEAD, release_app_id=str(RELEASE_APP),
        release_check_runs=release_runs(), pull=merged_pull(), qa=passing_qa(),
    )
    assert block == {
        "actor": f"github-app:{RELEASE_APP}",
        "authorized": True,
        "merge_sha": MERGE,
        "check_run_ref": f"github:check-run:98@{HEAD}",
        "receipt_ref": "github:merge:" + MERGE,
    }


def test_release_block_refuses_to_authorize_an_unmerged_head():
    with pytest.raises(EvidencePublishHold, match="AMRT_RELEASE_NOT_MERGED"):
        release_block(
            head_sha=HEAD, release_app_id=str(RELEASE_APP),
            release_check_runs=release_runs(), pull=open_pull(), qa=passing_qa(),
        )


def test_release_block_refuses_a_different_head_than_qa_signed():
    with pytest.raises(EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_HEAD_MISMATCH"):
        release_block(
            head_sha=HEAD, release_app_id=str(RELEASE_APP),
            release_check_runs=release_runs(),
            pull=merged_pull(head=OTHER_HEAD), qa=passing_qa(),
        )


def test_release_block_refuses_a_merge_without_qa_at_that_head():
    for qa in (None, passing_qa(head_sha=OTHER_HEAD), {"decision": "PASS"}):
        with pytest.raises(
            EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_REQUIRES_QA",
        ):
            release_block(
                head_sha=HEAD, release_app_id=str(RELEASE_APP),
                release_check_runs=release_runs(), pull=merged_pull(), qa=qa,
            )


def test_release_block_refuses_a_merge_outside_protected_main():
    for base in ({**merged_pull()["base"], "ref": "release/2026"}, None):
        pull = {**merged_pull(), "base": base}
        with pytest.raises(
            EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_BASE_NOT_MAIN",
        ):
            release_block(
                head_sha=HEAD, release_app_id=str(RELEASE_APP),
                release_check_runs=release_runs(), pull=pull, qa=passing_qa(),
            )


def test_release_block_refuses_the_qa_app_as_its_own_authority():
    with pytest.raises(
        EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_ACTOR_NOT_INDEPENDENT",
    ):
        release_block(
            head_sha=HEAD, release_app_id=str(QA_APP),
            release_check_runs=release_runs(app=QA_APP), pull=merged_pull(),
            qa=passing_qa(),
        )


def test_release_block_refuses_a_release_check_completed_after_the_merge():
    """A post-merge re-run is the latest run; it did not gate the merge."""
    with pytest.raises(
        EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_CHECK_AFTER_MERGE",
    ):
        release_block(
            head_sha=HEAD, release_app_id=str(RELEASE_APP),
            release_check_runs=release_runs(completed_at="2026-12-03T11:00:01Z"),
            pull=merged_pull(), qa=passing_qa(),
        )
    # The ruleset requires the pass first; the same instant is the boundary.
    block = release_block(
        head_sha=HEAD, release_app_id=str(RELEASE_APP),
        release_check_runs=release_runs(completed_at="2026-12-03T11:00:00Z"),
        pull=merged_pull(), qa=passing_qa(),
    )
    assert block["authorized"] is True


def test_release_block_refuses_unreadable_order_timestamps():
    for merged_at in (None, "", "not-a-time", "2026-12-03T11:00:00"):
        with pytest.raises(
            EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_MERGE_TIME_INVALID",
        ):
            release_block(
                head_sha=HEAD, release_app_id=str(RELEASE_APP),
                release_check_runs=release_runs(),
                pull={**merged_pull(), "merged_at": merged_at},
                qa=passing_qa(),
            )
    for completed_at in (None, "", "not-a-time", "2026-12-03T11:00:00"):
        with pytest.raises(
            EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_CHECK_TIME_INVALID",
        ):
            release_block(
                head_sha=HEAD, release_app_id=str(RELEASE_APP),
                release_check_runs=release_runs(completed_at=completed_at),
                pull=merged_pull(), qa=passing_qa(),
            )


def test_release_block_refuses_a_foreign_or_failing_release_check():
    with pytest.raises(
        EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_FOREIGN_SOURCE",
    ):
        release_block(
            head_sha=HEAD, release_app_id=str(RELEASE_APP),
            release_check_runs=release_runs(app=QA_APP), pull=merged_pull(),
            qa=passing_qa(),
        )
    with pytest.raises(EvidencePublishHold, match="AMRT_RELEASE_EVIDENCE_NOT_PASS"):
        release_block(
            head_sha=HEAD, release_app_id=str(RELEASE_APP),
            release_check_runs=release_runs(conclusion="failure"),
            pull=merged_pull(), qa=passing_qa(),
        )


# --------------------------------------------------------------------------
# Rows: append-only, owned by the publishing role, never a closure
# --------------------------------------------------------------------------

def row_for(kind="qa", block=None):
    block = passing_qa() if kind == "qa" else release_block(
        head_sha=HEAD, release_app_id=str(RELEASE_APP),
        release_check_runs=release_runs(), pull=merged_pull(), qa=passing_qa(),
    )
    return evidence_row(
        incident_id=INCIDENT, kind=kind, block=block, pr_number=2845,
        head_sha=HEAD, worker_run_id=WORKER, priority="P0", change_class="B",
    )


def stored(row, *, receipt_id="r-1", recorded_at=NOW):
    return {**row, "receipt_id": receipt_id, "recorded_at": recorded_at.isoformat()}


def test_evidence_row_is_routed_evidence_and_never_a_closure():
    row = row_for("qa")
    assert row["role"] == "conductor"
    assert row["provider"] == "automation"
    assert row["disposition"] == "IN_PROGRESS"
    assert "can_execute" not in row  # the database owns that column
    meta = row["tests"][0]
    assert meta["amrt_role"] == "INDEPENDENT_QA"
    assert meta["amrt_state"] == "ROUTED"
    assert meta["can_execute"] is False
    assert meta["amrt_evidence"]["qa"]["decision"] == "PASS"

    release = row_for("release")["tests"][0]
    assert release["amrt_role"] == "RELEASE_VERIFICATION"
    assert release["amrt_evidence"]["release"]["merge_sha"] == MERGE


def test_evidence_row_refuses_an_unknown_kind():
    with pytest.raises(EvidencePublishHold, match="AMRT_EVIDENCE_KIND_INVALID"):
        evidence_row(
            incident_id=INCIDENT, kind="production", block=passing_qa(),
            pr_number=2845, head_sha=HEAD, worker_run_id=WORKER,
            priority="P0", change_class="B",
        )


def test_published_evidence_only_counts_under_its_own_role():
    assert published_evidence([stored(row_for("qa"))])["qa"] == passing_qa()

    misattributed = stored(row_for("qa"))
    misattributed["tests"][0]["amrt_role"] = "CODE_CI_ENGINEER"
    assert published_evidence([misattributed])["qa"] is None


# --------------------------------------------------------------------------
# Publishing: idempotent, per-kind, and nothing on a refusal
# --------------------------------------------------------------------------

def publish(receipts, *, pull):
    written = []
    result = publish_missing(
        receipts=receipts, incident_id=INCIDENT, pr_number=2845, head_sha=HEAD,
        pull=pull, qa_app_id=str(QA_APP), release_app_id=str(RELEASE_APP),
        qa_check_runs=qa_runs(), regression_check_runs=regressions(),
        release_check_runs=release_runs(), worker_run_id=WORKER,
        priority="P0", change_class="B", write=written.append,
    )
    return result, written


def test_publish_missing_is_idempotent_for_the_same_head():
    receipts = [stored(row_for("qa"), receipt_id="r-1"),
                stored(row_for("release"), receipt_id="r-2")]
    result, written = publish(receipts, pull=merged_pull())
    assert result.rows == () and written == []


def test_publish_missing_publishes_nothing_when_the_verdict_is_not_a_pass():
    result = publish_missing(
        receipts=[], incident_id=INCIDENT, pr_number=2845, head_sha=HEAD,
        pull=open_pull(), qa_app_id=str(QA_APP), release_app_id=str(RELEASE_APP),
        qa_check_runs=[], regression_check_runs=[], release_check_runs=[],
        worker_run_id=WORKER, priority="P0", change_class="B",
        write=lambda row: pytest.fail("nothing may be written"),
    )
    assert result.rows == ()
    assert "AMRT_QA_EVIDENCE_MISSING" in result.holds
    # Release evidence can never precede the QA signature it must reference.
    assert "AMRT_RELEASE_EVIDENCE_REQUIRES_QA" in result.holds


def test_an_open_pr_publishes_qa_only():
    result, written = publish([], pull=open_pull())
    assert [row["tests"][0]["amrt_role"] for row in written] == ["INDEPENDENT_QA"]
    assert "AMRT_RELEASE_NOT_MERGED" in result.holds


def block_row(kind, block):
    return stored(evidence_row(
        incident_id=INCIDENT, kind=kind, block=block, pr_number=2845,
        head_sha=HEAD, worker_run_id=WORKER, priority="P0", change_class="B",
    ))


def test_a_non_pass_block_at_the_head_does_not_suppress_the_real_pass():
    _result, written = publish(
        [block_row("qa", {**passing_qa(), "decision": "HOLD"})],
        pull=open_pull(),
    )
    assert [row["tests"][0]["amrt_evidence"]["qa"]["decision"]
            for row in written] == ["PASS"]


def test_a_non_authorizing_block_is_not_read_as_the_merge():
    release = release_block(
        head_sha=HEAD, release_app_id=str(RELEASE_APP),
        release_check_runs=release_runs(), pull=merged_pull(), qa=passing_qa(),
    )
    _result, written = publish(
        [block_row("release", {**release, "authorized": False})],
        pull=merged_pull(),
    )
    release_rows = [row for row in written
                    if "release" in row["tests"][0]["amrt_evidence"]]
    assert [row["tests"][0]["amrt_evidence"]["release"]["authorized"]
            for row in release_rows] == [True]


# --------------------------------------------------------------------------
# The whole point: the published blocks carry the loop to production proof
# --------------------------------------------------------------------------

def manifest_entry():
    return {
        "issue_number": int(INCIDENT), "amrt_owned": True, "can_execute": False,
        "severity": "P0", "execution_lane": "RAPID", "change_class": "B",
        "lease_group": GROUP, "amrt_accountable_owner": OWNER,
        "conflict_keys": ["ENGINEERING_AUTONOMY"],
    }


def manifest():
    return {"restoration": [manifest_entry()]}


def issue():
    return {
        "number": int(INCIDENT), "state": "open",
        "html_url": f"https://github.com/{REPO_FULL}/issues/{INCIDENT}",
        "assignees": [{"login": OWNER}],
    }


def assembled(receipts):
    return cycle_evidence_from_ledger(
        incident_id=INCIDENT, now=NOW, issue=issue(),
        manifest_entry=manifest_entry(), lease=None, receipts=receipts,
        branch={"head_sha": HEAD},
        pr={"state": "merged", "head_sha": HEAD, "ci_state": "success",
            "review_decision": ""},
        implementation_actor=WORKER,
    )


def test_without_a_producer_the_loop_can_never_leave_independent_qa():
    decision = bounded_cycle(assembled([]))
    assert decision.action == "REQUEST_INDEPENDENT_QA"
    assert decision.next_owner == "INDEPENDENT_QA"


def test_published_blocks_advance_the_loop_to_production_proof():
    receipts = [stored(row_for("qa"), receipt_id="r-1"),
                stored(row_for("release"), receipt_id="r-2")]
    evidence = assembled(receipts)
    assert evidence["qa"] == passing_qa()
    assert evidence["release"]["merge_sha"] == MERGE

    decision = bounded_cycle(evidence)
    assert decision.action == "COMPLETE_PRODUCTION_PROOF"
    assert decision.stage == "PRODUCTION_VERIFY"
    # Production proof is still owed, but QA and Release are no longer the gap.
    assert "AMRT_AUTHORIZED_RELEASE_EVIDENCE_MISSING" not in decision.reasons
    assert "AMRT_INDEPENDENT_QA_NOT_YET_SIGNED" not in decision.reasons


# --------------------------------------------------------------------------
# The worker: publish on the existing QA/Release check path
# --------------------------------------------------------------------------

def check_runs_by_name(path):
    name = unquote(path.split("check_name=", 1)[1].split("&", 1)[0])
    if name == QA_CHECK:
        return qa_runs()
    if name == RELEASE_CHECK:
        return release_runs()
    return [row for row in regressions() if row["name"] == name]


def read_open(path):
    if "/pulls?" in path:
        return [{
            "number": 2845, "state": "open", "draft": False,
            "body": f"Incident: #{INCIDENT}",
            "user": {"login": "wow-engineering[bot]"},
            "base": {"ref": "main", "sha": BASE_SHA,
                     "repo": {"full_name": REPO_FULL}},
            "head": {"sha": HEAD, "ref": "engineering/app-2845",
                     "repo": {"full_name": REPO_FULL}},
            "changed_files": 1,
        }]
    if "/files?" in path:
        return [{"filename": "docs/note.md"}]
    if "/check-runs?" in path:
        return {"check_runs": check_runs_by_name(path)}
    if path.endswith("/pulls/2845"):
        return open_pull()
    raise AssertionError("unexpected read: " + path)


def read_merged(path):
    if "/pulls?" in path:
        return []
    if "/check-runs?" in path:
        return {"check_runs": check_runs_by_name(path)}
    if path.endswith("/pulls/2845"):
        return merged_pull()
    raise AssertionError("unexpected read: " + path)


def test_worker_publishes_qa_before_merge_and_release_after(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    written = []
    target = delivery_target(read=read_open, issue_number=INCIDENT, receipts=[])
    assert target is not None and target.merged is False

    first = publish_stage_evidence(
        read=read_open, target=target, issue_number=INCIDENT, receipts=[],
        worker_run_id=WORKER, qa_app_id=str(QA_APP),
        release_app_id=str(RELEASE_APP), write=written.append,
    )
    assert [row["tests"][0]["amrt_role"] for row in first.rows] == ["INDEPENDENT_QA"]

    # The merge closes the PR, so it leaves the open inventory. The worker
    # resumes the delivered head from the evidence it published itself.
    receipts = [stored(first.rows[0], receipt_id="r-qa")]
    after = delivery_target(
        read=read_merged, issue_number=INCIDENT, receipts=receipts,
    )
    assert after is not None and after.merged is True
    assert after.pr_number == 2845 and after.head_sha == HEAD

    # The block is read through the loop's own rule, so a row that does not
    # publish QA under the QA role cannot resume a delivered head.
    misattributed = dict(receipts[0])
    misattributed["tests"] = [{**receipts[0]["tests"][0],
                               "amrt_role": "CODE_CI_ENGINEER"}]
    assert delivery_target(
        read=read_merged, issue_number=INCIDENT, receipts=[misattributed],
    ) is None

    second = publish_stage_evidence(
        read=read_merged, target=after, issue_number=INCIDENT,
        receipts=receipts, worker_run_id=WORKER, qa_app_id=str(QA_APP),
        release_app_id=str(RELEASE_APP), write=written.append,
    )
    assert [row["tests"][0]["amrt_role"] for row in second.rows] == [
        "RELEASE_VERIFICATION",
    ]
    assert second.rows[0]["tests"][0]["amrt_evidence"]["release"]["merge_sha"] == MERGE


def test_worker_does_not_publish_a_post_merge_release_rerun(tmp_path, monkeypatch):
    """The re-run is the latest run, so it must not be read as the gate."""
    monkeypatch.chdir(tmp_path)

    def read_rerun(path):
        if "/check-runs?" in path:
            name = unquote(path.split("check_name=", 1)[1].split("&", 1)[0])
            if name == RELEASE_CHECK:
                return {"check_runs": release_runs(
                    completed_at="2026-12-03T12:00:00Z",
                )}
            return {"check_runs": check_runs_by_name(path)}
        return read_merged(path)

    receipts = [stored(row_for("qa"), receipt_id="r-qa")]
    target = delivery_target(
        read=read_rerun, issue_number=INCIDENT, receipts=receipts,
    )
    assert target is not None and target.merged is True
    written = []
    result = publish_stage_evidence(
        read=read_rerun, target=target, issue_number=INCIDENT,
        receipts=receipts, worker_run_id=WORKER, qa_app_id=str(QA_APP),
        release_app_id=str(RELEASE_APP), write=written.append,
    )
    assert result.rows == () and written == []
    assert "AMRT_RELEASE_EVIDENCE_CHECK_AFTER_MERGE" in result.holds


def test_worker_refuses_to_publish_without_an_evidence_writer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = delivery_target(read=read_open, issue_number=INCIDENT, receipts=[])
    with pytest.raises(ValueError, match="AMRT_EVIDENCE_CREDENTIAL_UNAVAILABLE"):
        publish_stage_evidence(
            read=read_open, target=target, issue_number=INCIDENT, receipts=[],
            worker_run_id=WORKER, qa_app_id=str(QA_APP),
            release_app_id=str(RELEASE_APP),
        )


# --------------------------------------------------------------------------
# A merged delivery head must still reach the loop
# --------------------------------------------------------------------------

def lease_data():
    return {
        "work_item_id": INCIDENT, "worker_id": WORKER, "lease_epoch": 3,
        "expires_at": EXPIRES, "lease_group": GROUP, "worker_mode": "RUNNING",
        "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def comments_body():
    fields = {
        "lease_epoch": "3", "worker_id": WORKER, "lease_expires_at": EXPIRES,
        "lease_group": GROUP, "worker_mode": "RUNNING",
        "current_restoration_target": INCIDENT, "can_execute": "false",
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }
    return "\n".join([
        "<!-- WOW_DUAL_STREAM_HEARTBEAT:" + GROUP + " -->",
        *(f"- {key}: {value}" for key, value in fields.items()),
    ])


def read_cycle(path):
    if "/pulls?" in path:
        return []
    if "issues/1138/comments?" in path:
        return [{"body": comments_body()}]
    if path.endswith("/issues/" + INCIDENT):
        return issue()
    raise AssertionError("unexpected read: " + path)


def test_merged_delivery_head_reaches_the_cycle_instead_of_redispatched(
    tmp_path, monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    receipts = [stored(row_for("qa"), receipt_id="r-1"),
                stored(row_for("release"), receipt_id="r-2")]
    decision = run_operating_cycle(
        read=read_cycle, manifest=manifest(), lease_data=lease_data(),
        issue_number=INCIDENT, lease_group=GROUP, worker_id=WORKER, now=NOW,
        receipts=receipts,
        # The producer's own resolved delivery: merged, so it left the open
        # inventory, and the cycle binds the signed head it carries.
        target=DeliveryTarget(
            pr_number=2845, head_sha=HEAD, pull=merged_pull(),
            ci_state="success",
        ),
    )
    assert decision.action == "COMPLETE_PRODUCTION_PROOF"
    payload = json.loads(
        (Path("artifacts/wow-engine/v17/.agent-handoff/amrt-cycle.json")).read_text()
    )
    assert payload["action"] == "COMPLETE_PRODUCTION_PROOF"
    assert payload["can_execute"] is False


def test_worker_allowlist_still_admits_only_bounded_reads():
    from v17.amrt_protected_worker_adoption import ALLOWED_GITHUB_PATH

    assert ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/commits/{HEAD}/check-runs"
        "?check_name=WOW%20Independent%20QA%20exact-head"
        "&filter=latest&per_page=100&page=1"
    )
    assert not ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/commits/{HEAD}/check-runs"
        "?check_name=x&filter=latest&per_page=100&page=2"
    )
