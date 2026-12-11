"""The existing worker publishes one governed AMRT cycle decision per run."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from v17.amrt_protected_worker_adoption import (
    operating_cycle, read_incident_receipts, run_operating_cycle,
    source_pr_inventory,
)

WORKER = "github-actions:9001:1"
ISSUE = "1021"
GROUP = "P0_ENGINEERING_AUTONOMY"
OWNER = "gregoryharper84-ship-it"
URL = "https://github.com/gregoryharper84-ship-it/WOW-Dashboard/issues/1021"
REPO_FULL = "gregoryharper84-ship-it/WOW-Dashboard"
HEAD_SHA = "579c2d4f0eb7c12c6df5b4f358d5b2a76d0a346c"
BASE_SHA = "9c1f0a4b6d2e8f3a5b7c9d1e2f4a6b8c0d2e4f6a"
MAIN_SHA = BASE_SHA
NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
EXPIRES = (NOW + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def manifest(**overrides):
    row = {
        "issue_number": int(ISSUE),
        "amrt_owned": True, "can_execute": False, "severity": "P0",
        "execution_lane": "RAPID", "change_class": "B",
        "lease_group": GROUP, "amrt_accountable_owner": OWNER,
        "conflict_keys": ["ENGINEERING_AUTONOMY"],
    }
    row.update(overrides)
    return {"restoration": [row]}


def issue():
    return {
        "number": int(ISSUE), "html_url": URL, "state": "open",
        "assignees": [{"login": OWNER}, {"login": "Copilot"}],
    }


def lease_data():
    return {
        "work_item_id": ISSUE, "worker_id": WORKER,
        "lease_epoch": 3, "expires_at": EXPIRES,
        "lease_group": GROUP, "worker_mode": "RUNNING",
        "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def heartbeat():
    return {
        "lease_epoch": "3", "worker_id": WORKER,
        "lease_expires_at": EXPIRES, "lease_group": GROUP,
        "worker_mode": "RUNNING", "current_restoration_target": ISSUE,
        "can_execute": "false", "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def comments_body():
    return "\n".join([
        "<!-- WOW_DUAL_STREAM_HEARTBEAT:" + GROUP + " -->",
        *(f"- {key}: {value}" for key, value in heartbeat().items()),
    ])


def open_pr(
    number, *, body=None, login="wow-engineering[bot]", state="open",
    draft=False, paths=("docs/note.md",),
):
    """One `/pulls` row plus its changed paths, as GitHub returns them."""
    return {
        "pr": {
            "number": number, "state": state, "draft": draft,
            "body": body if body is not None else f"Incident: #{ISSUE}",
            "changed_files": len(paths),
            "user": {"login": login},
            "base": {
                "ref": "main", "sha": BASE_SHA,
                "repo": {"full_name": REPO_FULL},
            },
            "head": {
                "sha": HEAD_SHA, "ref": f"engineering/app-{number}",
                "repo": {"full_name": REPO_FULL},
            },
        },
        "files": list(paths),
    }


def required_checks(sha=HEAD_SHA, *, status="completed", conclusion="success"):
    from v17.agent_identity_policy import REQUIRED_REGRESSION_CHECKS

    return [
        {"id": index + 1, "name": name, "head_sha": sha, "status": status,
         "conclusion": conclusion, "app": {"id": 15368}}
        for index, name in enumerate(REQUIRED_REGRESSION_CHECKS)
    ]


def read_from(
    rows, *, files=None, checks=None, reviews=None, main_sha=MAIN_SHA,
):
    """Serve the one inventory, plus the bound target's stage evidence."""
    by_number = files or {}
    stage_checks = required_checks() if checks is None else checks
    stage_reviews = [] if reviews is None else reviews

    def read(path):
        if "/pulls?" in path:
            page = int(path.rsplit("page=", 1)[1])
            return [row["pr"] for row in rows] if page == 1 else []
        if "/pulls/" in path and "/files?" in path:
            number = int(path.rsplit("/pulls/", 1)[1].split("/", 1)[0])
            return [{"filename": p} for p in by_number.get(number, [])]
        if "/check-runs?check_name=" in path:
            from urllib.parse import unquote

            name = unquote(path.split("check_name=", 1)[1].split("&", 1)[0])
            return {"check_runs": [row for row in stage_checks if row["name"] == name]}
        if "/reviews?" in path:
            page = int(path.rsplit("page=", 1)[1])
            return stage_reviews if page == 1 else []
        if path.endswith("/branches/main"):
            return {"commit": {"sha": main_sha}}
        if "/pulls/" in path:
            number = int(path.rsplit("/pulls/", 1)[1])
            return next(row["pr"] for row in rows if row["pr"]["number"] == number)
        return fake_read(path)

    return read


def fake_read(path):
    if path.endswith("/issues/" + ISSUE):
        return issue()
    if "/pulls?" in path:
        return []
    if "issues/1138/comments?" in path:
        return [{"body": comments_body()}]
    raise AssertionError("unexpected source query: " + path)


def test_admitted_writer_receives_the_dispatch_action():
    decision = operating_cycle(
        manifest=manifest(), issue=issue(), lease_data=lease_data(),
        issue_number=ISSUE, worker_id=WORKER, now=NOW,
    )
    assert decision.stage == "REPAIR"
    assert decision.action == "DISPATCH_IMPLEMENTATION"
    assert decision.can_execute is False


def test_unowned_manifest_row_blocks_dispatch_with_a_named_repair():
    decision = operating_cycle(
        manifest=manifest(amrt_accountable_owner=""),
        issue=issue(), lease_data=lease_data(),
        issue_number=ISSUE, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "REPAIR_ADMISSION"
    assert "AMRT_ACCOUNTABLE_OWNER_MISSING" in decision.reasons


def test_unassigned_owner_blocks_dispatch():
    unassigned = issue()
    unassigned["assignees"] = [{"login": "Copilot"}]
    decision = operating_cycle(
        manifest=manifest(), issue=unassigned, lease_data=lease_data(),
        issue_number=ISSUE, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "REPAIR_ADMISSION"
    assert "AMRT_ACCOUNTABLE_OWNER_NOT_ASSIGNED" in decision.reasons


def test_cycle_publishes_durable_handoff_evidence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    decision = run_operating_cycle(
        read=fake_read, manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    path = Path("artifacts/wow-engine/v17/.agent-handoff/amrt-cycle.json")
    payload = json.loads(path.read_text())
    assert payload["incident_id"] == ISSUE
    assert payload["action"] == decision.action == "DISPATCH_IMPLEMENTATION"
    assert payload["can_execute"] is False
    assert payload["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert payload["accountable_owner"] == OWNER
    assert payload["worker_id"] == WORKER


def test_inventory_counts_only_open_prs_naming_the_incident():
    rows = [
        open_pr(2845),
        open_pr(2222, body="unrelated work"),
        open_pr(1111, state="closed"),
    ]
    numbers, bindable = source_pr_inventory(
        read_from(rows, files={2845: ["docs/note.md"]}), ISSUE,
    )
    assert numbers == (2845,)
    assert bindable == (2845,)


def test_inventory_paginates_beyond_the_first_page():
    def read(path):
        if "/pulls?" in path:
            page = int(path.rsplit("page=", 1)[1])
            if page == 1:
                return [open_pr(1000 + index, paths=())["pr"] for index in range(100)]
            if page == 2:
                return [open_pr(2845, paths=())["pr"]]
            return []
        return fake_read(path)

    numbers, _ = source_pr_inventory(read, ISSUE)
    assert 2845 in numbers
    assert len(numbers) == 101


def test_truncated_inventory_is_refused_not_guessed():
    def read(path):
        if "/pulls?" in path:
            page = int(path.rsplit("page=", 1)[1])
            return [open_pr(1000 * page + i, paths=())["pr"] for i in range(100)]
        return fake_read(path)

    with pytest.raises(RuntimeError, match="AMRT_OPEN_PR_INVENTORY_NOT_EXHAUSTIVE"):
        source_pr_inventory(read, ISSUE)


def test_inventory_refuses_a_declared_trust_root_from_a_subdirectory_cwd(monkeypatch):
    """The worker may run from artifacts/wow-engine; the policy must not follow it."""
    monkeypatch.chdir(Path(__file__).resolve().parent)
    paths = ("artifacts/wow-engine/github_actions_oidc.py",)
    numbers, bindable = source_pr_inventory(
        read_from([open_pr(2940, paths=paths)], files={2940: list(paths)}), ISSUE,
    )
    assert numbers == (2940,)
    assert bindable == ()


def test_cycle_holds_a_declared_trust_root_from_a_non_root_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    paths = ("artifacts/wow-engine/github_actions_oidc.py",)
    decision = run_operating_cycle(
        read=read_from([open_pr(2940, paths=paths)], files={2940: list(paths)}),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "SELECT_EXISTING_SOURCE_PR"
    assert decision.requires_owner_action is True
    assert "AMRT_OPEN_SOURCE_PRS_NOT_REPAIRABLE" in decision.reasons


def test_two_bindable_prs_require_owner_selection_live(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = [open_pr(2845), open_pr(2222)]

    decision = run_operating_cycle(
        read=read_from(rows, files={2845: ["docs/a.md"], 2222: ["docs/b.md"]}),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "SELECT_EXISTING_SOURCE_PR"
    assert decision.requires_owner_action is True
    assert decision.next_owner == OWNER
    assert "OPEN_SOURCE_PR_COUNT:2" in decision.reasons


def test_single_bindable_pr_binds_its_exact_head_live(tmp_path, monkeypatch):
    """Adoption alone was the dead end: the bound head must reach the loop."""
    monkeypatch.chdir(tmp_path)
    decision = run_operating_cycle(
        read=read_from([open_pr(2845)], files={2845: ["docs/note.md"]}),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    payload = json.loads(
        Path("artifacts/wow-engine/v17/.agent-handoff/amrt-cycle.json").read_text()
    )
    assert decision.evidence_refs == (HEAD_SHA,)
    assert decision.requires_owner_action is False
    # Green required checks on the bound head move the incident to its next
    # unmet governed stage instead of restating adoption forever.
    assert decision.action == "REQUEST_INDEPENDENT_QA"
    assert decision.next_owner == "INDEPENDENT_QA"
    assert payload["action"] == "REQUEST_INDEPENDENT_QA"
    assert payload["can_execute"] is False


def test_bound_head_with_pending_checks_awaits_ci(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    decision = run_operating_cycle(
        read=read_from(
            [open_pr(2845)], files={2845: ["docs/note.md"]},
            checks=required_checks(status="in_progress", conclusion=None),
        ),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "AWAIT_EXACT_HEAD_CI"
    assert decision.evidence_refs == (HEAD_SHA,)


def test_bound_head_with_failed_checks_is_a_repair(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    decision = run_operating_cycle(
        read=read_from(
            [open_pr(2845)], files={2845: ["docs/note.md"]},
            checks=required_checks(conclusion="failure"),
        ),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "REPAIR_CI_FAILURE"
    assert decision.stage == "REPAIR"


def test_bound_head_with_a_standing_block_requests_rework(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    decision = run_operating_cycle(
        read=read_from(
            [open_pr(2845)], files={2845: ["docs/note.md"]},
            reviews=[{"id": 1, "state": "CHANGES_REQUESTED", "user": {"login": "reviewer"}}],
        ),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "REWORK_EXACT_HEAD"


def test_bound_branch_behind_main_is_refreshed_not_dispatched(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    decision = run_operating_cycle(
        read=read_from(
            [open_pr(2845)], files={2845: ["docs/note.md"]},
            main_sha="d" * 40,
        ),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "REFRESH_STALE_BRANCH"


def test_unreadable_stage_evidence_never_advances_the_cycle(tmp_path, monkeypatch):
    """A failed read is a hold, never an adoption and never a dispatch."""
    monkeypatch.chdir(tmp_path)
    base = read_from([open_pr(2845)], files={2845: ["docs/note.md"]})

    def read(path):
        if "/check-runs?" in path:
            raise OSError("checks unavailable")
        return base(path)

    decision = run_operating_cycle(
        read=read, manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.stage == "REGRESSION"
    assert decision.action == "COLLECT_STAGE_EVIDENCE"
    assert decision.requires_owner_action is False
    assert "AMRT_REPAIR_TARGET_EVIDENCE_UNAVAILABLE" in decision.reasons
    assert "AMRT_BOUND_TARGET_EVIDENCE_UNREAD" in decision.reasons
    payload = json.loads(
        Path("artifacts/wow-engine/v17/.agent-handoff/amrt-cycle.json").read_text()
    )
    assert payload["action"] == "COLLECT_STAGE_EVIDENCE"


def test_a_typed_stage_evidence_refusal_survives_into_the_cycle(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = read_from([open_pr(2845)], files={2845: ["docs/note.md"]})

    def read(path):
        if path.endswith("/pulls/2845"):
            raise ValueError("AMRT_REPAIR_PULL_NOT_OPEN")
        return base(path)

    decision = run_operating_cycle(
        read=read, manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "COLLECT_STAGE_EVIDENCE"
    assert decision.reasons[0] == "AMRT_REPAIR_PULL_NOT_OPEN"


def test_worker_prompts_do_not_authorize_an_unread_adoption():
    """The prompt may only authorize actions that carry a read exact head."""
    root = Path(__file__).resolve().parents[2]
    for name in (
        "wow-v17-chatgpt-engineering-worker.yml",
        "wow-v17-claude-engineering-worker.yml",
    ):
        text = (root / ".github" / "workflows" / name).read_text()
        assert "REPAIR_CI_FAILURE" in text
        assert "REWORK_EXACT_HEAD" in text
        assert "including COLLECT_STAGE_EVIDENCE and ADOPT_EXISTING_SOURCE_PR" in text
        assert "or one of ADOPT_EXISTING_SOURCE_PR" not in text


def test_trust_root_pr_live_is_not_announced_as_adopted(tmp_path, monkeypatch):
    """The loop now sees the same bindability the worker's resolver enforces."""
    monkeypatch.chdir(tmp_path)
    paths = (".github/workflows/wow-engineering-24x7.yml",)
    decision = run_operating_cycle(
        read=read_from([open_pr(2940, paths=paths)], files={2940: list(paths)}),
        manifest=manifest(), lease_data=lease_data(),
        issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
    )
    assert decision.action == "SELECT_EXISTING_SOURCE_PR"
    assert decision.requires_owner_action is True
    assert "AMRT_OPEN_SOURCE_PRS_NOT_REPAIRABLE" in decision.reasons


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def test_ledger_read_keeps_the_newest_rows_and_refuses_truncation(monkeypatch):
    newest_first = [
        {"receipt_id": "b", "recorded_at": "2026-12-02T12:00:00+00:00"},
        {"receipt_id": "a", "recorded_at": "2026-12-02T11:00:00+00:00"},
    ]
    monkeypatch.setattr(
        "v17.amrt_protected_worker_adoption.urlopen",
        lambda request, timeout: _Response(newest_first),
    )
    rows = read_incident_receipts("https://example.supabase.co", "key", ISSUE, limit=5)
    assert [row["receipt_id"] for row in rows] == ["a", "b"]

    with pytest.raises(ValueError, match="AMRT_LEDGER_READ_NOT_EXHAUSTIVE"):
        read_incident_receipts("https://example.supabase.co", "key", ISSUE, limit=1)


@pytest.mark.parametrize("url,credential,code", [
    ("", "key", "AMRT_LEDGER_READ_CONFIGURATION_MISSING"),
    ("http://example.com", "key", "AMRT_LEDGER_READ_CONFIGURATION_MISSING"),
    ("https://example.supabase.co", "", "AMRT_LEDGER_READ_CREDENTIAL_MISSING"),
])
def test_ledger_read_refuses_untrusted_configuration(url, credential, code):
    with pytest.raises(ValueError, match=code):
        read_incident_receipts(url, credential, ISSUE)


def test_cycle_refuses_a_lease_that_the_live_heartbeat_no_longer_owns():
    def stale(path):
        if "/pulls?" in path:
            return []
        if "/comments?" not in path:
            return issue()
        return [{"body": comments_body().replace("- lease_epoch: 3", "- lease_epoch: 5")}]

    with pytest.raises(ValueError, match="AMRT_ACTIVE_LEASE_HEARTBEAT_MISMATCH"):
        run_operating_cycle(
            read=stale, manifest=manifest(), lease_data=lease_data(),
            issue_number=ISSUE, lease_group=GROUP, worker_id=WORKER, now=NOW,
        )


def test_allowlist_admits_exactly_the_shared_inventory_reads():
    from v17.amrt_protected_worker_adoption import ALLOWED_GITHUB_PATH

    assert ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/pulls?state=open&per_page=100&page=1"
    )
    assert ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/pulls/2940/files?per_page=100&page=1"
    )
    assert not ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/pulls/2940/files?per_page=100&page=2"
    )
    assert not ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/issues/1021/timeline?per_page=100&page=1"
    )
    # The bound repair target's stage evidence: exactly four more reads.
    assert ALLOWED_GITHUB_PATH.fullmatch(f"/repos/{REPO_FULL}/pulls/2845")
    assert ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/pulls/2845/reviews?per_page=100&page=1"
    )
    assert ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/commits/{HEAD_SHA}/check-runs"
        "?check_name=WOW%20required-three%20regression&filter=latest&per_page=100&page=1"
    )
    assert ALLOWED_GITHUB_PATH.fullmatch(f"/repos/{REPO_FULL}/branches/main")
    assert not ALLOWED_GITHUB_PATH.fullmatch(
        f"/repos/{REPO_FULL}/commits/{HEAD_SHA}/check-runs"
        "?check_name=WOW%20required-three%20regression&filter=latest&per_page=100&page=2"
    )
    assert not ALLOWED_GITHUB_PATH.fullmatch(f"/repos/{REPO_FULL}/branches/main/protection")
