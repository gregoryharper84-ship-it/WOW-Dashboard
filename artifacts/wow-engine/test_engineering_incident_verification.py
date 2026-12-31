"""Work-type routing, merged-repair verification and cycle evidence (#1021)."""
from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v17 import engineering_cycle_evidence as cycles
from v17 import engineering_dispatch_queue as queue
from v17 import engineering_incident_verification as v
from v17.engineering_24x7_selector import p0_conflict_held_incidents
from v17.engineering_autonomous_dispatch import select_target

ROOT = Path(__file__).resolve().parents[2]
NOW = dt.datetime(2026, 12, 27, 12, tzinfo=dt.timezone.utc)
MANIFEST = json.loads(v.MANIFEST.read_text())
PROOF = '{"code": "X_PASS", "status": "PASS"}'


def _manifest(**extra):
    base = {"severity": "P1", "execution_lane": "STANDARD"}
    return {**MANIFEST, "restoration": [
        {**base, "issue_number": 1, "priority_rank": 1, "conflict_keys": ["A"], **extra},
        {**base, "issue_number": 2, "priority_rank": 2, "conflict_keys": ["B"]}], "acceleration": []}


ISSUES = [{"number": n, "title": f"defect {n}", "labels": [], "state": "open",
           "updated_at": "2026-12-27T00:00:00Z"} for n in (1, 2)]
VERIFY = {"work_type": "VERIFY", "verification": {"repair_prs": [9]}}


@pytest.mark.parametrize("extra,reason", [({"work_type": "PROGRAM"}, "PROGRAM_NOT_SINGLE_DEFECT"),
                                          (VERIFY, "VERIFICATION_ONLY")])
def test_non_coding_work_never_reaches_a_worker_and_the_next_defect_is_chosen(extra, reason):
    manifest = _manifest(**extra)
    result = select_target(manifest, ISSUES, [])
    text = json.dumps(result)
    assert f"NOT_CODING_WORK:{reason}" in text
    assert result["selected"]["incident_id"] == "2"
    assert p0_conflict_held_incidents(manifest, ISSUES) == {1}


def test_the_workers_own_selection_also_skips_non_coding_work():
    built = queue.build_queue(_manifest(**VERIFY), ISSUES)
    result = queue.standard_queue_excluding_rapid_conflicts(built)
    assert [r["incident_id"] for r in result["records"]] == ["2"]
    assert result["deferred_standard"][0]["reason"] == "NOT_CODING_WORK"


def test_a_run_whose_final_deployment_readback_failed_is_not_a_pass():
    checks = next(e for e in MANIFEST["restoration"] if e["issue_number"] == 1087)["verification"]["checks"]
    final = [c for c in checks if c["job"].startswith("Reconcile")]
    job = [{"id": 1, "name": "Reconcile serialized domain-isolated post-deploy receipts", "conclusion": "success"}]
    good = '{"status": "WEB_WORKER_LIVE_SHA_AND_HEALTH_OBSERVED"}'
    assert v.judge_run(job, final, lambda _: good) == []
    assert v.judge_run(job, final, lambda _: "ACCEPTANCE_WITHDRAWN_FINAL_IDENTITY_NOT_PROVEN")


def test_manifest_rejects_unknown_or_unproven_work_types():
    for extra in ({"work_type": "OTHER"}, {"work_type": "VERIFY"}, {"verification": {}}):
        with pytest.raises(ValueError):
            queue._validate_manifest(_manifest(**extra))
    queue._validate_manifest(MANIFEST)


def test_every_production_verification_entry_names_a_receipt():
    entries = [e for e in MANIFEST["restoration"] if e.get("work_type") == "VERIFY"]
    assert entries
    for entry in entries:
        assert entry["verification"]["checks"]
        assert all(c["job"] and c["proof"] for c in entry["verification"]["checks"])


ENTRY = {"issue_number": 7, "work_type": "VERIFY", "verification": {
    "repair_prs": [70], "workflow": "w.yml", "min_consecutive_passes": 2,
    "checks": [{"job": "canary", "proof": '"status": "PASS"'}],
    "max_web_failures": 0, "web_failure_window_hours": 72}}


class World:
    def __init__(self, logs=(PROOF, PROOF), *, conclusion="success", labels=(), qa="success",
                 qa_app=v.QA_APP_ID, merged="2026-12-20T00:00:00Z", newest=NOW, comments=()):
        self.logs, self.conclusion, self.labels = logs, conclusion, labels
        self.qa, self.qa_app, self.merged, self.newest = qa, qa_app, merged, newest
        self.comments, self.events = list(comments), []

    def read(self, path):
        if "/pulls/" in path:
            return {"merged_at": self.merged, "head": {"sha": "a" * 40}}
        if "/check-runs" in path:
            return {"check_runs": [{"id": 1, "app": {"id": self.qa_app}, "conclusion": self.qa}]}
        if "/workflows/" in path:
            return {"workflow_runs": [{"id": 100 - i, "head_sha": "b" * 40, "created_at":
                    (self.newest - dt.timedelta(hours=i)).isoformat()} for i in range(len(self.logs))]}
        if "/jobs" in path:
            run = int(path.split("/runs/")[1].split("/")[0])
            return {"total_count": 1, "jobs": [{"id": run, "name": "x / canary", "conclusion": self.conclusion}]}
        if "/comments" in path:
            return self.comments
        return {"state": "open", "labels": [{"name": n} for n in self.labels]}

    def write(self, method, path, payload):
        self.events.append((method, payload))
        if method == "POST":
            self.comments.append({"user": {"login": v.AUTHOR}, "body": payload["body"]})

    def go(self, *, failures=0, store=None):
        return v.process(ENTRY, read=self.read, read_log=lambda j: self.logs[100 - j], write=self.write,
                         store=store or (lambda row: self.events.append(("LEDGER", row))),
                         failures=lambda hours: failures, now=NOW, run="55", attempt="1", trigger="schedule")

    @property
    def kinds(self):
        return [e[0] for e in self.events]


def test_proven_repair_is_recorded_then_closed():
    w = World()
    assert w.go()["closed"] is True
    assert w.kinds == ["LEDGER", "POST", "PATCH"]
    row = w.events[0][1]
    assert (row["disposition"], row["qa_decision"]) == ("FIXED_AND_VERIFIED", "PASS")


@pytest.mark.parametrize("log", ["##[error]CANARY_UNAVAILABLE", "\x1b[36;1mprint(" + PROOF + ")", ""])
def test_green_job_without_its_own_receipt_is_a_failure(log):
    w = World((log, PROOF, PROOF))
    result = w.go()
    assert (result["verdict"], result["failed_checks"]) == ("FAILED", ["canary"])
    assert w.kinds == ["POST"]


def test_red_job_fails_even_if_it_printed_a_receipt():
    assert World(conclusion="failure").go()["verdict"] == "FAILED"


@pytest.mark.parametrize("world", [World((PROOF,)), World(conclusion="skipped"),
                                   World(merged="2026-12-27T11:30:00Z"),
                                   World(newest=NOW - dt.timedelta(hours=30))])
def test_thin_skipped_or_stale_evidence_writes_nothing(world):
    assert world.go()["verdict"] == "PENDING"
    assert world.events == []


@pytest.mark.parametrize("kw", [{"labels": ("needs-owner",)}, {"qa": "failure"}, {"qa_app": 1}])
def test_hold_label_or_missing_qa_keeps_the_incident_open(kw):
    w = World(**kw)
    assert w.go()["closed"] is False
    assert w.kinds == ["POST"]


def test_service_failure_blocks_closure():
    w = World()
    assert w.go(failures=1)["reason"] == "WEB_SERVICE_FAILED"
    assert w.kinds == ["POST"]


def test_same_failure_is_reported_once():
    w = World(("", PROOF))
    w.go()
    w.logs = ("", "", PROOF)
    w.go()
    assert w.kinds == ["POST"]


def test_no_ledger_row_means_no_closure():
    def broken(row):
        raise v.ledger.ReceiptError("RECEIPT_WRITE_FAILED")
    w = World()
    with pytest.raises(v.ledger.ReceiptError):
        w.go(store=broken)
    assert w.events == []


def test_unmerged_repair_is_a_typed_hold():
    with pytest.raises(v.VerificationError, match="REPAIR_PR_NOT_MERGED"):
        World(merged=None).go()


BOT = {"event": "workflow_dispatch", "actor": {"login": "github-actions[bot]"},
       "triggering_actor": {"login": "github-actions[bot]"}}


def _rows(*dispositions):
    return [{"incident_id": str(i), "recorded_at": f"2026-12-27T0{i}:00:00Z", "disposition": d,
             "worker_run_id": f"github-actions:{i + 1}:1:" + ("verifier:7" if d == "FIXED_AND_VERIFIED" else "anthropic")}
            for i, d in enumerate(dispositions)]


@pytest.mark.parametrize("rows,streak", [
    (("PR_CREATED", "PR_CREATED"), 2),
    (("PR_CREATED", "FIXED_AND_VERIFIED", "PR_CREATED"), 2),
    (("FIXED_AND_VERIFIED", "FIXED_AND_VERIFIED"), 0),
    (("PR_CREATED", "BLOCKED_WITH_EXACT_REASON", "PR_CREATED"), 1),
    (("PR_CREATED", "PR_CREATED", "BLOCKED_WITH_EXACT_REASON"), 0)])
def test_only_consecutive_repair_cycles_meet_the_target(rows, streak):
    report = cycles.summarize(_rows(*rows), lambda run, attempt: BOT)
    assert report["consecutive_repair_cycles"] == streak
    assert report["evidence_target_met"] is (streak >= 2)
    assert report["acceptance"] == "OWNER_DECISION"


def test_cycles_are_ordered_by_run_not_by_recording_time():
    # 2026-12-27: run 2 (#1152, PR) was recorded two seconds before run 1 (#1309, blocked).
    rows = _rows("BLOCKED_WITH_EXACT_REASON", "PR_CREATED")
    rows[0]["recorded_at"], rows[1]["recorded_at"] = rows[1]["recorded_at"], rows[0]["recorded_at"]
    assert cycles.summarize(rows, lambda run, attempt: BOT)["consecutive_repair_cycles"] == 1


def _interim(row):
    return [{**row, "role": "conductor", "disposition": d}
            for d in ("IN_PROGRESS", "BLOCKED_WITH_EXACT_REASON", "BLOCKED_WITH_EXACT_REASON")]


def test_a_runs_delivery_row_replaces_its_interim_rows():
    # 2026-12-30/31: runs 52769143617 and 52871741225 each wrote five conductor
    # rows before their PR_CREATED row, and the report read 0 instead of 2.
    first, second = _rows("PR_CREATED", "PR_CREATED")
    rows = [second, *_interim(second), first, *_interim(first)]
    report = cycles.summarize(rows, lambda run, attempt: BOT)
    assert report["consecutive_repair_cycles"] == 2 and report["unattended_cycles"] == 2
    # A real failure still breaks the streak, also when it has interim rows.
    failed = {**second, "disposition": "BLOCKED_WITH_EXACT_REASON"}
    report = cycles.summarize([failed, *_interim(second), first], lambda run, attempt: BOT)
    assert report["consecutive_repair_cycles"] == 0 and report["unattended_cycles"] == 2


def test_interim_rows_without_a_delivery_are_one_unproductive_cycle():
    first, second = _rows("PR_CREATED", "PR_CREATED")
    report = cycles.summarize([*_interim(second), first], lambda run, attempt: BOT)
    assert report["consecutive_repair_cycles"] == 0 and report["unattended_cycles"] == 2


def test_failed_github_call_names_the_endpoint_but_not_the_response(monkeypatch):
    class Done:
        returncode, stdout, stderr = 1, "", "gh: secret-looking text (HTTP 403)"
    calls = []
    monkeypatch.setattr(v.subprocess, "run", lambda args, **k: calls.append(args) or Done)
    with pytest.raises(v.VerificationError) as exc:
        v._gh_log(5)
    assert str(exc.value) == "GITHUB_CALL_FAILED:actions/jobs/5/logs:403"
    assert "--allow-escape-sequences" in calls[0]


def test_dry_run_never_writes(capsys):
    w = World()
    assert v.dry_run({"restoration": [ENTRY], "acceleration": []}, read=w.read,
                     read_log=lambda j: PROOF, now=NOW) == 0
    assert '"verdict": "PASSED"' in capsys.readouterr().out and w.events == []


def test_runs_started_or_rerun_by_a_person_do_not_count():
    for field in ("actor", "triggering_actor"):
        run = copy.deepcopy(BOT)
        run[field]["login"] = "gregoryharper84-ship-it"
        assert cycles.summarize(_rows("PR_CREATED"), lambda *_: run)["unattended_cycles"] == 0
    # Scheduled runs name the owner as actor; only a later attempt is a person's rerun.
    owner = {"login": "gregoryharper84-ship-it"}
    for attempt, counted in ((1, 1), (2, 0)):
        run = {"event": "schedule", "actor": owner, "triggering_actor": owner, "run_attempt": attempt}
        assert cycles.summarize(_rows("PR_CREATED"), lambda *_: run)["unattended_cycles"] == counted


def test_workflow_runs_no_agent_and_is_a_protected_control():
    from v17 import agent_identity_policy as policy
    path = ".github/workflows/wow-v17-engineering-incident-verification.yml"
    text = (ROOT / path).read_text()
    assert path in policy.GOVERNANCE_WORKFLOWS_EXTRA
    assert "schedule:" in text and "contents: read" in text and "pull-requests: read" in text
    assert not any(word in text for word in ("ANTHROPIC", "OPENAI", "contents: write", "actions: write"))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
