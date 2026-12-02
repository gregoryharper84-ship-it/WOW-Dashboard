"""Selection rules for the dispatcher's integration repair lane.

The selector is stateless and spends nothing: it picks at most one pull that needs
a real code repair, records who owns a mechanical refresh, and excludes any pull
whose evidence is unattested instead of guessing.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from v17.pr_integration_reservation import plan_integration

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
SHA = "a" * 40
OTHER = "b" * 40


def pull(**overrides):
    record = {
        "number": 2859,
        "head_sha": SHA,
        "state": "open",
        "draft": False,
        "review_state": "APPROVED",
        "checks": {"status": "SUCCESS", "sha": SHA},
        "accepted_head_sha": SHA,
        "behind_by": 0,
        "age_hours": 10.0,
    }
    record.update(overrides)
    return record


def test_ready_pull_is_selected_without_merge_authority():
    result = plan_integration([pull()], now=NOW)
    assert result["decision"] == "SELECTED"
    assert result["selected_pull_number"] == 2859
    assert result["requires_refresh"] is False
    assert result["requires_fresh_acceptance"] is False
    assert result["can_execute"] is False
    assert result["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_behind_main_is_selected_as_refresh_and_requires_fresh_acceptance():
    result = plan_integration([pull(behind_by=37)], now=NOW)
    assert result["decision"] == "SELECTED"
    assert result["requires_refresh"] is True
    assert result["requires_fresh_acceptance"] is True
    assert result["requires_code_repair"] is False


def test_green_checks_on_an_older_head_never_select_the_pull():
    stale = pull(checks={"status": "SUCCESS", "sha": OTHER})
    result = plan_integration([stale], now=NOW)
    assert result["decision"] == "NO_ELIGIBLE_PULL"
    assert result["selected_pull_number"] is None
    assert result["requires_code_repair"] is False
    # The pull is attested but not selectable, so it waits rather than being excluded.
    assert result["waiting"] == [2859]
    assert result["excluded"] == []


def test_oldest_eligible_pull_is_selected_before_newer_work():
    old = pull(number=2666, age_hours=500.0, behind_by=12)
    fresh = pull(number=2891, age_hours=4.0)
    result = plan_integration([fresh, old], now=NOW)
    assert result["selected_pull_number"] == 2666
    assert result["waiting"] == [2891]


def test_only_one_pull_is_ever_selected():
    first = pull(number=2859)
    second = pull(
        number=2864,
        head_sha=OTHER,
        checks={"status": "SUCCESS", "sha": OTHER},
        accepted_head_sha=OTHER,
    )
    result = plan_integration([first, second], now=NOW)
    assert result["selected_pull_number"] == 2859
    assert result["waiting"] == [2864]


def test_closed_draft_and_unapproved_pulls_are_never_selectable():
    closed = pull(number=1, state="merged")
    draft = pull(number=2, draft=True)
    unapproved = pull(number=3, review_state="CHANGES_REQUESTED")
    result = plan_integration([closed, draft, unapproved], now=NOW)
    assert result["decision"] == "NO_ELIGIBLE_PULL"
    assert result["selected_pull_number"] is None
    # A closed/merged pull is not waiting work; draft and unapproved pulls are.
    assert 1 not in result["waiting"]
    assert result["waiting"] == [2, 3]


def test_unattested_pull_is_excluded_without_blocking_the_inventory():
    """One cloudy merge state must not blind every other pull."""
    cloudy = pull(number=2903, behind_by=None)
    result = plan_integration([pull(number=2901), cloudy], now=NOW)
    assert result["decision"] == "SELECTED"
    assert result["selected_pull_number"] == 2901
    assert result["excluded"] == [
        {"index": 1, "invalid": True, "number": 2903, "blockers": ["PULL_1_BEHIND_BASE_UNATTESTED"]}
    ]
    assert result["blockers"] == []


def test_unrecognised_merge_state_excludes_only_that_pull():
    result = plan_integration([pull(merge_state="SOMETHING_NEW"), pull(number=2900)], now=NOW)
    assert result["decision"] == "SELECTED"
    assert result["selected_pull_number"] == 2900
    assert result["excluded"][0]["blockers"] == ["PULL_0_MERGE_STATE_UNKNOWN"]


def test_duplicate_pull_numbers_are_excluded_rather_than_blocking():
    duplicate = pull(number=2859, head_sha=OTHER)
    result = plan_integration([pull(), duplicate, pull(number=2900)], now=NOW)
    assert result["decision"] == "SELECTED"
    assert result["selected_pull_number"] == 2900
    assert [item["number"] for item in result["excluded"]] == [2859, 2859]
    assert {item["blockers"][0] for item in result["excluded"]} == {"DUPLICATE_PULL_NUMBER"}


def test_a_fully_unattested_inventory_selects_nothing_and_keeps_reasons():
    result = plan_integration([pull(behind_by=None), {"number": "nope"}], now=NOW)
    assert result["decision"] == "NO_ELIGIBLE_PULL"
    assert result["selected_pull_number"] is None
    assert result["excluded"][0]["blockers"] == ["PULL_0_BEHIND_BASE_UNATTESTED"]
    malformed = result["excluded"][1]["blockers"]
    assert "PULL_1_NUMBER_INVALID" in malformed
    assert "PULL_1_HEAD_SHA_INVALID" in malformed


def test_plan_exposes_no_unread_per_pull_projection():
    """excluded/waiting/starvation_risk are the only per-pull outputs."""
    result = plan_integration([pull(), pull(number=2900, behind_by=12)], now=NOW)
    assert "pulls" not in result
    assert set(result) == {
        "can_execute",
        "terminal_authority",
        "decision",
        "blockers",
        "selected_pull_number",
        "selected_head_sha",
        "requires_code_repair",
        "requires_refresh",
        "requires_fresh_acceptance",
        "refresh_owner",
        "refresh_owner_reason",
        "excluded",
        "waiting",
        "starvation_risk",
    }


def test_starvation_risk_is_visible_for_waiting_work():
    waiting = pull(number=2859, age_hours=120.0, review_state="PENDING")
    selected = pull(
        number=2900,
        head_sha=OTHER,
        age_hours=2.0,
        checks={"status": "SUCCESS", "sha": OTHER},
        accepted_head_sha=OTHER,
    )
    result = plan_integration([selected, waiting], now=NOW)
    assert result["selected_pull_number"] == 2900
    assert result["starvation_risk"] == [2859]


def test_selection_is_deterministic_for_equal_ages():
    a = pull(number=2900, head_sha=OTHER, age_hours=8.0, checks={"status": "SUCCESS", "sha": OTHER},
             accepted_head_sha=OTHER)
    b = pull(number=2666, head_sha=OTHER, age_hours=8.0, checks={"status": "SUCCESS", "sha": OTHER},
             accepted_head_sha=OTHER)
    assert plan_integration([a, b], now=NOW)["selected_pull_number"] == 2666
    assert plan_integration([b, a], now=NOW)["selected_pull_number"] == 2666


def test_naive_now_is_rejected():
    with pytest.raises(ValueError, match="NOW_MUST_BE_TIMEZONE_AWARE"):
        plan_integration([pull()], now=datetime(2026, 11, 28, 12, 0))


def test_unreadable_inventory_shape_is_blocked():
    result = plan_integration("not-a-list", now=NOW)  # type: ignore[arg-type]
    assert result["decision"] == "BLOCKED_EVIDENCE"
    assert result["blockers"] == ["PULL_INVENTORY_NOT_A_SEQUENCE"]
    assert result["can_execute"] is False


def test_merge_conflict_is_a_code_repair_not_a_mechanical_refresh():
    conflict = pull(merge_state="DIRTY", behind_by=9, age_hours=200.0)
    result = plan_integration([conflict], now=NOW)
    assert result["decision"] == "SELECTED"
    assert result["selected_pull_number"] == 2859
    assert result["requires_code_repair"] is True
    assert result["requires_refresh"] is False
    assert result["refresh_owner"] is None


def test_failing_required_checks_are_a_code_repair():
    failing = pull(checks={"status": "FAILURE", "sha": SHA}, behind_by=3)
    result = plan_integration([failing], now=NOW)
    assert result["selected_pull_number"] == 2859
    assert result["requires_code_repair"] is True
    assert result["requires_refresh"] is False
    assert result["selected_head_sha"] == SHA


def test_behind_main_alone_is_owned_by_keep_current_not_a_repair():
    result = plan_integration(
        [pull(behind_by=21, merge_state="BEHIND", author_login="wow-engineering[bot]")],
        now=NOW,
    )
    assert result["requires_refresh"] is True
    assert result["requires_code_repair"] is False
    assert result["refresh_owner"] == "WOW_V17_ENGINEERING_PR_KEEP_CURRENT"
    assert result["refresh_owner_reason"] == "KEEP_CURRENT_SELECTS_THIS_PULL"


def test_ordinary_author_is_never_credited_to_the_bot_only_sweep():
    result = plan_integration(
        [pull(behind_by=21, merge_state="BEHIND", author_login="some-human")], now=NOW
    )
    assert result["decision"] == "SELECTED"
    assert result["requires_refresh"] is True
    assert result["refresh_owner"] is None
    assert result["refresh_owner_reason"] == "NO_AUTOMATIC_REFRESH_OWNER_FOR_AUTHOR"


def test_unattested_author_cannot_be_credited_to_any_sweep():
    result = plan_integration([pull(behind_by=21, merge_state="BEHIND")], now=NOW)
    assert result["refresh_owner"] is None
    assert result["refresh_owner_reason"] == "AUTHOR_UNATTESTED"


def test_merge_state_not_attested_as_behind_is_not_credited_to_the_sweep():
    result = plan_integration(
        [pull(behind_by=21, author_login="wow-engineering[bot]")], now=NOW
    )
    assert result["refresh_owner"] is None
    assert result["refresh_owner_reason"] == "MERGE_STATE_NOT_ATTESTED_AS_BEHIND"
