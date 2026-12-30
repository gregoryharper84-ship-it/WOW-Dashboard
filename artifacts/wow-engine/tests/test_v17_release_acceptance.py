"""Automatic PRODUCTION_VERIFIED for ordinary Class A/B repairs (#1021)."""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[1]
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from v17 import release_acceptance as ra  # noqa: E402
from v17.lean_production_readback import OBSERVER_PATH, OBSERVER_WORKFLOW, REPO  # noqa: E402

HEAD, MERGE, MAIN = "a" * 40, "b" * 40, "c" * 40
NOW = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.timezone.utc)
TOKEN = "SPREAD_FORWARD_PRODUCTION_CANARY_PASS"
PROOF = f"Acceptance-Proof: #77 | canary.yml | Verify production NCAAF | {TOKEN}"
BODY = "Incident: #77\nWOW-Change-Class: A\n"
COMMIT = f"fix: repair it\n\nRefs #77\n{PROOF}\n"
SMALL = [{"filename": "artifacts/wow-engine/v17/ncaaf_spread_context.py", "status": "modified"}]


def at(hour, minute=0):
    return f"2026-12-30T{hour:02d}:{minute:02d}:00Z"


class World:
    """Fake GitHub: merged 08:00, first live readback 08:20, canary 09:00."""

    def __init__(self):
        self.pr = {"number": 5, "body": BODY, "merged_at": at(8), "changed_files": 1,
                   "merge_commit_sha": MERGE, "head": {"sha": HEAD}}
        self.files = list(SMALL)
        self.commits = [{"sha": "d" * 40, "commit": {"message": "wip"}},
                        {"sha": HEAD, "commit": {"message": COMMIT}}]
        self.issue = {"state": "open", "labels": []}
        self.qa = [{"id": 1, "app": {"id": ra.QA_APP_ID}, "conclusion": "success"}]
        self.open_prs = []
        self.manifest = {"restoration": [], "acceleration": []}
        self.compare = "ahead"
        self.observers = [self.observer(1, 8, 15)]
        self.runs = [self.run(100, 9)]
        self.logs = {1: self.readback(), 100: TOKEN}
        self.job_conclusion = "success"

    @staticmethod
    def observer(run_id, hour, minute):
        return {"id": run_id, "name": OBSERVER_WORKFLOW, "path": OBSERVER_PATH,
                "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
                "head_branch": "main", "head_sha": MAIN, "status": "completed",
                "conclusion": "success", "event": "schedule",
                "created_at": at(hour, minute), "updated_at": at(hour, minute + 5)}

    @staticmethod
    def run(run_id, hour, **changes):
        return {"id": run_id, "head_repository": {"full_name": REPO}, "head_sha": MAIN,
                "event": "schedule", "created_at": at(hour), **changes}

    @staticmethod
    def readback(**changes):
        return "x " + json.dumps({
            "status": "WEB_WORKER_LIVE_SHA_AND_HEALTH_OBSERVED", "target_sha": MAIN,
            "observed_main_sha": MAIN, "web_deploy_id": "dep-a1", "worker_deploy_id": "dep-b2",
            "health_live": "HTTP_200", "production_verified": False, "can_execute": False, **changes})

    def read(self, path):
        path = path.removeprefix(f"repos/{REPO}/")
        if path == "pulls/5":
            return self.pr
        if path.startswith("pulls/5/files"):
            return self.files if "page=1" in path.split("&") else []
        if path.startswith("pulls/5/commits"):
            return self.commits if "page=1" in path.split("&") else []
        if path.startswith("pulls?state=open"):
            return self.open_prs if "page=1" in path.split("&") else []
        if path in {"issues/77", "issues/1021"}:
            return self.issue
        if "/check-runs" in path:
            assert HEAD in path
            return {"check_runs": self.qa}
        if path.startswith("compare/"):
            base, target = path.removeprefix("compare/").split("...")
            assert base == MERGE
            return {"status": self.compare if target == MAIN else "behind"}
        if path.startswith("actions/workflows/canary.yml/runs"):
            return {"workflow_runs": self.runs}
        if path.startswith("actions/workflows/wow-v17-lean-production-readback.yml/runs"):
            return {"workflow_runs": self.observers}
        if path.startswith("actions/runs/"):
            run_id = int(path.split("/")[2])
            name = "Read-only observation" if run_id < 100 else "Verify production NCAAF spread"
            return {"total_count": 1, "jobs": [
                {"id": run_id, "name": name, "conclusion": self.job_conclusion}]}
        raise AssertionError(path)

    def decide(self):
        return ra.decide(5, read=self.read, read_log=lambda job: self.logs[job],
                         manifest=self.manifest, trust_roots=frozenset({"artifacts/wow-engine/v17/root.py"}),
                         protected=["artifacts/wow-engine/v17/guarded*"], now=NOW)


def test_complete_evidence_is_verified_and_names_its_proof():
    result = World().decide()
    assert result["status"] == "PRODUCTION_VERIFIED"
    assert result["acceptance_policy"] == ra.POLICY
    assert result["merge_sha"] == MERGE
    assert result["incident"] == 77
    assert result["acceptance_runs"] == [100]
    assert result["acceptance_reasons"] == []
    assert result["can_execute"] is False


def _body(text):
    return lambda w: w.pr.update(body=text)


def _commit(text):
    return lambda w: w.commits[-1].update(commit={"message": text})


@pytest.mark.parametrize("change,reason", [
    (_body(BODY.replace("Class: A", "Class: C")), "CHANGE_CLASS_NOT_A_OR_B"),
    (_body(BODY.replace("WOW-Change-Class: A\n", "")), "CHANGE_CLASS_NOT_A_OR_B"),
    (_body(BODY + "WOW-Change-Class: B\n"), "CHANGE_CLASS_NOT_A_OR_B"),
    (lambda w: w.files.__setitem__(0, {"filename": ".github/workflows/x.yml"}), "DIFF_NEEDS_OWNER"),
    (lambda w: w.files.__setitem__(0, {"filename": "artifacts/wow-engine/v17/root.py"}), "TRUST_ROOT_CHANGED"),
    (lambda w: w.files.__setitem__(0, {"filename": "docs/x.md", "previous_filename":
                                       "artifacts/wow-engine/v17/root.py"}), "TRUST_ROOT_CHANGED"),
    (lambda w: w.files.__setitem__(0, {"filename": "artifacts/wow-engine/v17/guarded_a.py"}), "DIFF_NEEDS_OWNER"),
    (lambda w: w.files.__setitem__(0, {"filename": "artifacts/wow-engine/v17/nba_calibrator.py"}), "DIFF_NEEDS_OWNER"),
    (lambda w: w.pr.update(changed_files=2), "DIFF_INCOMPLETE"),
    (_body(BODY.replace("Incident: #77\n", "")), "INCIDENT_NOT_NAMED_ONCE"),
    (_body(BODY + "Incident: #78\n"), "INCIDENT_NOT_NAMED_ONCE"),
    (lambda w: w.issue.update(labels=[{"name": "needs-owner"}]), "INCIDENT_ON_HOLD"),
    (lambda w: w.manifest["restoration"].append({"issue_number": 77, "work_type": "PROGRAM"}), "INCIDENT_NOT_ONE_REPAIR"),
    (lambda w: w.manifest["restoration"].append({"issue_number": 77, "work_type": "VERIFY"}), "INCIDENT_NOT_ONE_REPAIR"),
    (lambda w: w.open_prs.append({"number": 9, "body": "Incident: #77"}), "OTHER_OPEN_REPAIR"),
    (lambda w: w.open_prs.append({"number": 9, "body": "Fixes #77"}), "OTHER_OPEN_REPAIR"),
    (lambda w: w.open_prs.append({"number": 9, "body": "- Incident: #77"}), "OTHER_OPEN_REPAIR"),
    (_commit("fix: no proof"), "ACCEPTANCE_PROOF_NOT_NAMED_ONCE"),
    (_commit(COMMIT + PROOF + " | 3"), "ACCEPTANCE_PROOF_NOT_NAMED_ONCE"),
    # The description can be edited after the merge, so it is never the proof.
    (lambda w: (_commit("fix: no proof")(w), _body(BODY + PROOF)(w)), "ACCEPTANCE_PROOF_NOT_NAMED_ONCE"),
    (lambda w: w.commits.pop(), "COMMITS_NOT_BOUND_TO_HEAD"),
    (_commit(COMMIT.replace("#77 |", "#78 |")), "ACCEPTANCE_PROOF_FOR_ANOTHER_INCIDENT"),
    (lambda w: (_body(BODY.replace("77", "1021"))(w), _commit(COMMIT.replace("#77", "#1021"))(w)), "INCIDENT_NOT_ONE_REPAIR"),
    (_commit(COMMIT.replace("canary.yml", "wow-v17-nightly-engineering-scan.yml")), "ACCEPTANCE_PROOF_INVALID"),
    (_commit(COMMIT.replace("canary.yml", "../canary.yml")), "ACCEPTANCE_PROOF_INVALID"),
    (_commit(COMMIT.replace(TOKEN, "ok")), "ACCEPTANCE_PROOF_INVALID"),
    (_commit(COMMIT.replace(TOKEN, "CANARY_FAILED_CLOSED")), "ACCEPTANCE_PROOF_INVALID"),
    (_commit(COMMIT.replace(TOKEN, TOKEN + " | 0")), "ACCEPTANCE_PROOF_INVALID"),
])
def test_owner_or_author_must_act(change, reason):
    world = World()
    change(world)
    result = world.decide()
    assert result["status"] == "PENDING"
    assert reason in result["acceptance_reasons"]


@pytest.mark.parametrize("change,reason", [
    (lambda w: w.qa.clear(), "INDEPENDENT_QA_NOT_PASSED"),
    (lambda w: w.qa.append({"id": 2, "app": {"id": ra.QA_APP_ID}, "conclusion": "failure"}), "INDEPENDENT_QA_NOT_PASSED"),
    (lambda w: w.qa.__setitem__(0, {"id": 1, "app": {"id": 999}, "conclusion": "success"}), "INDEPENDENT_QA_NOT_PASSED"),
    (lambda w: w.observers.clear(), "DEPLOYMENT_NOT_OBSERVED"),
    (lambda w: w.logs.update({1: World.readback(worker_deploy_id="")}), "DEPLOYMENT_NOT_OBSERVED"),
    (lambda w: setattr(w, "compare", "diverged"), "DEPLOYMENT_NOT_OBSERVED"),
    (lambda w: w.observers.__setitem__(0, World.observer(1, 7, 0)), "DEPLOYMENT_NOT_OBSERVED"),
    (lambda w: w.runs.clear(), "ACCEPTANCE_RUNS_INSUFFICIENT"),
    # Before the fix was live, a pull request run, a fork, or an old pass proves nothing.
    (lambda w: w.runs.__setitem__(0, World.run(100, 8)), "ACCEPTANCE_RUNS_INSUFFICIENT"),
    (lambda w: w.runs.__setitem__(0, World.run(100, 9, event="pull_request")), "ACCEPTANCE_RUNS_INSUFFICIENT"),
    (lambda w: w.runs.__setitem__(0, World.run(100, 9, head_repository={"full_name": "x/y"})), "ACCEPTANCE_RUNS_INSUFFICIENT"),
    (_commit(COMMIT.replace(TOKEN, TOKEN + " | 2")), "ACCEPTANCE_RUNS_INSUFFICIENT"),
    # The run was on code without the merge.
    (lambda w: w.runs.__setitem__(0, World.run(100, 9, head_sha="e" * 40)), "ACCEPTANCE_RUNS_INSUFFICIENT"),
    # A green job that did not print the receipt is a failure (#1152).
    (lambda w: w.logs.update({100: "SPREAD_FORWARD_NCAAF_CANARY_UNAVAILABLE"}), "ACCEPTANCE_PROOF_FAILED"),
    (lambda w: w.logs.update({100: "\x1b[36;1mecho " + TOKEN}), "ACCEPTANCE_PROOF_FAILED"),
])
def test_missing_or_failed_evidence_holds(change, reason):
    world = World()
    change(world)
    result = world.decide()
    assert result["status"] == "PENDING"
    assert result["acceptance_reasons"] == [reason]
    assert result["blocker"] != ""


def test_late_deployment_is_still_observed_after_many_failed_readbacks():
    world = World()
    world.observers = [World.observer(i, 8, i) for i in range(1, 41)]
    world.logs.update({i: World.readback(worker_deploy_id="") for i in range(1, 40)})
    world.logs[40] = World.readback()
    assert world.decide()["status"] == "PRODUCTION_VERIFIED"


def test_newest_failure_beats_an_older_pass():
    world = World()
    world.runs.append(World.run(101, 10))
    world.logs[101] = "no receipt"
    assert world.decide()["acceptance_reasons"] == ["ACCEPTANCE_PROOF_FAILED"]


def test_requested_consecutive_passes_are_counted():
    world = World()
    _commit(COMMIT.replace(TOKEN, TOKEN + " | 2"))(world)
    world.runs.append(World.run(101, 10))
    world.logs[101] = TOKEN
    result = world.decide()
    assert result["status"] == "PRODUCTION_VERIFIED"
    assert result["acceptance_runs"] == [101, 100]


@pytest.mark.parametrize("blocker", ["DEPLOYED_SHA_DRIFT", "RELEASE_WORKER_SHA_UNVERIFIED", ""])
def test_no_decision_without_proven_deployment_parity(blocker, tmp_path):
    source, out = tmp_path / "in.json", tmp_path / "out.json"
    source.write_text(json.dumps({"status": "PENDING", "blocker": blocker}))
    called = []
    assert ra.main(["--pr", "5", "--result", str(source), "--output", str(out)],
                   run=lambda number: called.append(number)) == 0
    assert not called
    assert json.loads(out.read_text()) == json.loads(source.read_text())


def test_unreadable_evidence_keeps_the_pending_result(tmp_path):
    source, out = tmp_path / "in.json", tmp_path / "out.json"
    source.write_text(json.dumps({"status": "PENDING", "blocker": "INDEPENDENT_ACCEPTANCE_PENDING"}))

    def broken(number):
        raise ra.VerificationError("GITHUB_CALL_FAILED:x:502")

    assert ra.main(["--pr", "5", "--result", str(source), "--output", str(out)], run=broken) == 0
    assert json.loads(out.read_text())["blocker"] == "INDEPENDENT_ACCEPTANCE_PENDING"


def test_decision_is_merged_over_the_deployment_proof(tmp_path):
    source, out = tmp_path / "in.json", tmp_path / "out.json"
    source.write_text(json.dumps({"status": "PENDING", "blocker": "INDEPENDENT_ACCEPTANCE_PENDING",
                                  "production_sha": MAIN, "worker_deploy_id": "dep-b2"}))
    assert ra.main(["--pr", "5", "--result", str(source), "--output", str(out)],
                   run=lambda number: World().decide()) == 0
    merged = json.loads(out.read_text())
    assert merged["status"] == "PRODUCTION_VERIFIED"
    assert merged["production_sha"] == MAIN and merged["worker_deploy_id"] == "dep-b2"


def test_repeating_the_same_proof_in_two_commits_is_one_proof():
    world = World()
    world.commits[0]["commit"]["message"] = COMMIT
    assert world.decide()["status"] == "PRODUCTION_VERIFIED"


def test_editing_the_description_after_the_merge_changes_no_proof():
    world = World()
    world.pr["body"] = BODY + PROOF.replace("canary.yml", "other.yml")
    result = world.decide()
    assert result["acceptance_proof"]["workflow"] == "canary.yml"
