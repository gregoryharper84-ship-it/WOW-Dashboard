"""The bound repair target's exact head, required checks and review decision.

The loop's later stages were unreachable live because nothing bound a bound
repair branch's ``head_sha``, its ruleset-required check state or a standing
review decision into the same evidence packet. These tests pin the three reads
that close that seam, including the rules that keep them unable to manufacture
progress: an unread inventory is never a pass, and a review decision is only
ever negative.
"""
from __future__ import annotations

import pytest

from v17.agent_identity_policy import REQUIRED_REGRESSION_CHECKS
from v17.amrt_repair_target_evidence import (
    RepairTargetEvidenceHold,
    bind_repair_target,
    check_run_paths,
    read_required_check_runs,
    read_reviews,
    standing_review_decision,
)

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
HEAD = "a" * 40
BASE = "b" * 40
MAIN = BASE
PR = 2845


def run(name, sha=HEAD, *, app=15368, status="completed", conclusion="success", run_id=1):
    return {
        "id": run_id, "name": name, "head_sha": sha, "status": status,
        "conclusion": conclusion, "app": {"id": app},
    }


def green(sha=HEAD):
    return [run(name, sha, run_id=index + 1) for index, name in enumerate(REQUIRED_REGRESSION_CHECKS)]


def pull(**overrides):
    row = {
        "number": PR,
        "state": "open",
        "draft": False,
        "base": {"ref": "main", "sha": BASE},
        "head": {"sha": HEAD, "ref": "engineering/app-2845"},
    }
    row.update(overrides)
    return row


def reader(*, checks=None, reviews=None, main_sha=MAIN, pr=None):
    """Serve exactly the allowlisted repair-target reads."""
    served = {
        "checks": green() if checks is None else checks,
        "reviews": [] if reviews is None else reviews,
        "main": main_sha,
        "pr": pull() if pr is None else pr,
    }

    def read(path):
        if path == f"/repos/{REPO}/pulls/{PR}":
            return served["pr"]
        if path.startswith(f"/repos/{REPO}/pulls/{PR}/reviews?"):
            page = int(path.rsplit("page=", 1)[1])
            return served["reviews"] if page == 1 else []
        if path == f"/repos/{REPO}/branches/main":
            if served["main"] is None:
                raise OSError("read failed")
            return {"commit": {"sha": served["main"]}}
        if "/check-runs?check_name=" in path:
            name = path.split("check_name=", 1)[1].split("&", 1)[0]
            from urllib.parse import unquote
            name = unquote(name)
            rows = [row for row in served["checks"] if row.get("name") == name]
            return {"total_count": len(rows), "check_runs": rows}
        raise AssertionError("unexpected read: " + path)

    return read


# ---- required checks are the ruleset's, at the exact head -------------------


def test_check_reads_cover_every_required_check_at_the_exact_head():
    paths = check_run_paths(REPO, HEAD)
    assert len(paths) == len(REQUIRED_REGRESSION_CHECKS)
    for path in paths:
        assert f"/commits/{HEAD}/check-runs?" in path
        assert "filter=latest&per_page=100&page=1" in path
        assert repr(path)


def test_check_reads_refuse_anything_but_a_full_sha():
    with pytest.raises(RepairTargetEvidenceHold, match="AMRT_REPAIR_HEAD_SHA_INVALID"):
        check_run_paths(REPO, "main")


def test_green_requires_every_required_check_to_pass():
    assert bind_repair_target(reader(), repo=REPO, pr_number=PR).ci_state == "success"


def test_a_missing_required_check_is_pending_not_success():
    rows = [row for row in green() if row["name"] != REQUIRED_REGRESSION_CHECKS[0]]
    assert bind_repair_target(reader(checks=rows), repo=REPO, pr_number=PR).ci_state == "pending"


def test_an_in_progress_required_check_is_pending():
    rows = green()
    rows[0] = run(rows[0]["name"], status="in_progress", conclusion=None)
    assert bind_repair_target(reader(checks=rows), repo=REPO, pr_number=PR).ci_state == "pending"


def test_a_failed_required_check_is_failure():
    rows = green()
    rows[-1] = run(rows[-1]["name"], conclusion="failure", run_id=99)
    assert bind_repair_target(reader(checks=rows), repo=REPO, pr_number=PR).ci_state == "failure"


def test_a_run_from_another_app_never_counts_as_the_required_check():
    rows = green()
    rows[0] = run(rows[0]["name"], app=15368, conclusion="failure")
    rows.append(run(rows[0]["name"], app=1, conclusion="success", run_id=500))
    assert bind_repair_target(reader(checks=rows), repo=REPO, pr_number=PR).ci_state == "failure"


def test_an_unreadable_check_inventory_is_unread_not_green():
    def read(path):
        if "/check-runs?" in path:
            return {"unexpected": "shape"}
        return reader()(path)

    assert bind_repair_target(read, repo=REPO, pr_number=PR).ci_state == ""


def test_read_required_check_runs_returns_none_for_a_malformed_page():
    assert read_required_check_runs(lambda path: [], repo=REPO, sha=HEAD) is None


# ---- a review decision may only ever block ---------------------------------


def review(state, login="reviewer", review_id=1):
    return {"id": review_id, "state": state, "user": {"login": login}}


def test_no_reviews_is_no_opinion():
    assert standing_review_decision([]) == ""


def test_approval_is_never_derived_here():
    """APPROVED is independent QA's authority, not a REST review list's."""
    assert standing_review_decision([review("APPROVED")]) == ""


def test_a_standing_changes_requested_blocks():
    assert standing_review_decision([review("CHANGES_REQUESTED")]) == "CHANGES_REQUESTED"


def test_a_later_approval_by_the_same_reviewer_clears_the_block():
    rows = [
        review("CHANGES_REQUESTED", review_id=1),
        review("APPROVED", review_id=2),
    ]
    assert standing_review_decision(rows) == ""


def test_a_dismissed_changes_requested_is_no_longer_standing():
    rows = [
        review("CHANGES_REQUESTED", review_id=1),
        review("DISMISSED", review_id=2),
    ]
    assert standing_review_decision(rows) == ""


def test_a_comment_does_not_clear_another_reviewers_block():
    rows = [
        review("CHANGES_REQUESTED", login="a", review_id=1),
        review("COMMENTED", login="b", review_id=2),
    ]
    assert standing_review_decision(rows) == "CHANGES_REQUESTED"


def test_pending_reviews_were_never_submitted():
    assert standing_review_decision([review("PENDING")]) == ""


def test_a_review_without_an_author_is_refused():
    with pytest.raises(RepairTargetEvidenceHold, match="AMRT_REVIEW_AUTHOR_MISSING"):
        standing_review_decision([{"id": 1, "state": "CHANGES_REQUESTED", "user": {}}])


def test_review_reads_are_paged_and_refuse_truncation():
    pages = {
        1: [review("COMMENTED", review_id=index) for index in range(100)],
        2: [review("COMMENTED", review_id=1000)],
    }
    rows = read_reviews(lambda path: pages[int(path.rsplit("page=", 1)[1])], repo=REPO, pr_number=PR)
    assert len(rows) == 101

    with pytest.raises(RepairTargetEvidenceHold, match="AMRT_REVIEW_INVENTORY_NOT_EXHAUSTIVE"):
        read_reviews(
            lambda path: [review("COMMENTED", review_id=index) for index in range(100)],
            repo=REPO, pr_number=PR,
        )


# ---- binding the exact head und every refusal ------------------------------


def test_binding_returns_the_exact_head_and_loop_evidence():
    target = bind_repair_target(reader(), repo=REPO, pr_number=PR)
    assert target.head_sha == HEAD
    assert target.pr_number == PR
    assert target.branch() == {"head_sha": HEAD, "base_is_current": True}
    assert target.pull() == {
        "number": PR, "state": "open", "head_sha": HEAD,
        "ci_state": "success", "review_decision": "",
    }
    assert target.describe() == (
        f"AMRT_REPAIR_EVIDENCE:pr={PR}:head={HEAD}:ci=success"
        ":review=NO_OPINION:base_current=True"
    )


def test_a_behind_branch_is_reported_as_stale():
    target = bind_repair_target(reader(main_sha="d" * 40), repo=REPO, pr_number=PR)
    assert target.base_is_current is False


def test_an_unreadable_main_is_not_a_current_base():
    target = bind_repair_target(reader(main_sha=None), repo=REPO, pr_number=PR)
    assert target.base_is_current is None


@pytest.mark.parametrize("overrides,code", [
    ({"state": "closed"}, "AMRT_REPAIR_PULL_NOT_OPEN"),
    ({"draft": True}, "AMRT_REPAIR_PULL_DRAFT"),
    ({"number": 9999}, "AMRT_REPAIR_PULL_IDENTITY_MISMATCH"),
    ({"base": {"ref": "release", "sha": BASE}}, "AMRT_REPAIR_BASE_NOT_MAIN"),
    ({"head": {"sha": "not-a-sha"}}, "AMRT_REPAIR_HEAD_SHA_INVALID"),
    ({"base": {"ref": "main", "sha": "short"}}, "AMRT_REPAIR_BASE_SHA_INVALID"),
])
def test_binding_refuses_a_target_it_cannot_trust(overrides, code):
    with pytest.raises(RepairTargetEvidenceHold, match=code):
        bind_repair_target(reader(pr=pull(**overrides)), repo=REPO, pr_number=PR)


def test_binding_refuses_an_invalid_pr_number():
    with pytest.raises(RepairTargetEvidenceHold, match="AMRT_REPAIR_PR_INVALID"):
        bind_repair_target(reader(), repo=REPO, pr_number=0)
