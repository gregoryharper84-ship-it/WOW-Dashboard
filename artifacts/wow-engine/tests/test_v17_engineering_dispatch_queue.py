from __future__ import annotations

import json
from pathlib import Path

import pytest

from v17.engineering_dispatch_queue import build_queue
from v17.engineering_agent_team import select_dual_stream_work
from v17.p0_parallel_dispatch import select_parallel


def _manifest():
    return {
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "restoration": [
            {"issue_number": 502, "severity": "P0", "priority_rank": 1, "execution_lane": "RAPID", "rapid_stream": "C", "lease_group": "P0_STREAM_C", "conflict_keys": ["interactive-runtime"]},
            {"issue_number": 960, "severity": "P0", "priority_rank": 2, "execution_lane": "RAPID", "rapid_stream": "B", "lease_group": "P0_STREAM_B", "conflict_keys": ["nfl-full-slate"]},
        ],
        "acceleration": [
            {"issue_number": 1135, "severity": "P1", "priority_rank": 1, "execution_lane": "STANDARD", "conflict_keys": ["failure-capsule"]},
        ],
    }


def test_build_queue_uses_github_open_state_and_preserves_stream_metadata():
    issues = [
        {"number": 502, "title": "restore", "state": "OPEN", "labels": [], "updatedAt": "2026-10-02T00:00:00Z"},
        {"number": 960, "title": "closed", "state": "CLOSED", "updatedAt": "2026-10-02T00:00:00Z"},
        {"number": 1135, "title": "accelerate", "state": "OPEN", "labels": [], "updatedAt": "2026-10-02T00:00:00Z"},
    ]
    queue = build_queue(_manifest(), issues)
    assert [row["incident_id"] for row in queue["records"]] == ["502", "1135"]
    assert queue["records"][0]["work_stream"] == "RESTORATION"
    assert queue["records"][0]["execution_lane"] == "RAPID"
    assert queue["records"][0]["rapid_stream"] == "C"
    assert queue["records"][0]["lease_group"] == "P0_STREAM_C"
    assert queue["records"][1]["work_stream"] == "ACCELERATION"
    assert queue["records"][1]["conflict_keys"] == ["FAILURE-CAPSULE"]
    assert queue["can_execute"] is False
    assert queue["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert queue["rapid_p0_count"] == 1


def test_manifest_duplicate_issue_fails_closed():
    manifest = _manifest()
    manifest["acceleration"].append(
        {"issue_number": 502, "severity": "P2", "priority_rank": 2, "execution_lane": "STANDARD", "conflict_keys": ["x"]}
    )
    with pytest.raises(ValueError, match="duplicate issue_number"):
        build_queue(manifest, [])


def test_manifest_requires_explicit_conflict_keys():
    manifest = _manifest()
    manifest["acceleration"][0]["conflict_keys"] = []
    with pytest.raises(ValueError, match="explicit conflict_keys"):
        build_queue(manifest, [])


def test_repo_manifest_is_valid_and_never_grants_execution():
    path = Path(__file__).parents[1] / "v17" / "engineering_dispatch_manifest.json"
    manifest = json.loads(path.read_text())
    queue = build_queue(manifest, [])
    assert queue["records"] == []
    assert queue["can_execute"] is False
    assert queue["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_repo_manifest_prioritizes_current_llp_restoration_incidents():
    path = Path(__file__).parents[1] / "v17" / "engineering_dispatch_manifest.json"
    manifest = json.loads(path.read_text())
    issues = [
        {"number": 1388, "title": "runtime memory stability", "state": "OPEN", "labels": [], "updatedAt": "2026-10-07T02:00:00Z"},
        {"number": 1313, "title": "full slate acceptance", "state": "OPEN", "labels": [], "updatedAt": "2026-10-07T01:30:00Z"},
        {"number": 502, "title": "interactive user journey", "state": "OPEN", "labels": [], "updatedAt": "2026-10-07T01:00:00Z"},
        {"number": 1247, "title": "stale unmanifested issue", "state": "OPEN", "labels": [], "updatedAt": "2026-10-07T02:10:00Z"},
    ]
    queue = build_queue(manifest, issues)
    decision = select_dual_stream_work(queue["records"])
    assert decision.restoration.incident_id == "1388"
    assert decision.acceleration.incident_id is None
    by_id = {row["incident_id"]: row for row in queue["records"]}
    assert by_id["1388"]["severity"] == "P0"
    assert by_id["1388"]["priority_rank"] == 1
    assert by_id["1313"]["severity"] == "P0"
    assert by_id["1313"]["priority_rank"] == 2
    assert "1247" not in by_id
    assert queue["can_execute"] is False
    assert queue["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_p0_outside_rapid_lane_fails_closed():
    manifest = _manifest()
    manifest["restoration"][0]["execution_lane"] = "STANDARD"
    with pytest.raises(ValueError, match="must use RAPID execution_lane"):
        build_queue(manifest, [])


def test_all_manifested_active_p0_incidents_are_in_rapid_lane():
    path = Path(__file__).parents[1] / "v17" / "engineering_dispatch_manifest.json"
    manifest = json.loads(path.read_text())
    active = {1388, 1313, 502}
    by_id = {int(row["issue_number"]): row for row in manifest["restoration"]}
    assert active <= set(by_id)
    for issue_id in active:
        assert by_id[issue_id]["severity"] == "P0"
        assert by_id[issue_id]["execution_lane"] == "RAPID"
        assert by_id[issue_id]["rapid_stream"] == "LLP_RESTORE"
        assert by_id[issue_id]["lease_group"] == "P0_LLP_RESTORE"

    issues = [
        {"number": issue_id, "title": f"P0 {issue_id}", "state": "OPEN", "labels": [], "updatedAt": "2026-10-07T02:00:00Z"}
        for issue_id in sorted(active)
    ]
    queue = build_queue(manifest, issues)
    assert queue["rapid_p0_count"] == len(active)
    assert all(row["execution_lane"] == "RAPID" for row in queue["records"])
    decision = select_dual_stream_work(queue["records"])
    assert decision.restoration.incident_id == "1388"
    assert decision.acceleration.incident_id is None


def test_cross_sport_restoration_incidents_are_admitted_and_serialized():
    """#823 and #1806 are the canonical incidents behind drafts #1812 and #1822.

    Those draft numbers are pull requests. The live dispatcher builds queue
    records only for manifest issues that `gh issue list` returns, so admitting
    the pull-request numbers cannot select the work. Rapid selection now honors existing LLP_RESTORE priority before stream B; both fixes use stream B. They share
    the LLP writer lease and cross-sport conflict keys. #823 stays behind the
    existing higher-ranked restoration incidents and ahead of #1806.
    """
    path = Path(__file__).parents[1] / "v17" / "engineering_dispatch_manifest.json"
    manifest = json.loads(path.read_text())
    by_issue = {int(row["issue_number"]): row for row in manifest["restoration"]}
    for draft_number in (1812, 1822, 1824):
        assert draft_number not in by_issue
    shared = {"ALL_SPORTS_MONEYLINE", "CROSS_SPORT_MONEYLINE", "LLP_USER_PATH"}
    for issue_id in (823, 1806):
        row = by_issue[issue_id]
        assert row["severity"] == "P0"
        assert row["execution_lane"] == "RAPID"
        assert row["rapid_stream"] == "B"
        assert row["lease_group"] == "P0_LLP_RESTORE"
        assert shared <= {str(key).upper() for key in row["conflict_keys"]}
    assert by_issue[1688]["priority_rank"] < by_issue[823]["priority_rank"] < by_issue[1806]["priority_rank"]
    assert manifest["can_execute"] is False

    issues = [
        {"number": 1388, "title": "runtime memory", "state": "OPEN", "labels": [], "updatedAt": "2026-10-16T18:00:00Z"},
        {"number": 823, "title": "full-slate moneyline", "state": "OPEN", "labels": [], "updatedAt": "2026-10-16T19:00:00Z"},
        {"number": 1806, "title": "publication proof", "state": "OPEN", "labels": [], "updatedAt": "2026-10-16T20:00:00Z"},
        {"number": 1812, "title": "owner identity draft", "state": "OPEN", "labels": [], "updatedAt": "2026-10-16T21:00:00Z"},
        {"number": 1822, "title": "owner publication draft", "state": "OPEN", "labels": [], "updatedAt": "2026-10-16T22:00:00Z"},
        {"number": 1824, "title": "owner combined test draft", "state": "OPEN", "labels": [], "updatedAt": "2026-10-16T23:00:00Z"},
    ]
    queue = build_queue(manifest, issues)
    assert [row["incident_id"] for row in queue["records"]] == ["1388", "823", "1806"]
    decision = select_dual_stream_work(queue["records"])
    assert decision.restoration.incident_id == "1388"
    assert decision.acceleration.incident_id is None
    selected = select_parallel(queue["records"])
    assert [row["incident_id"] for row in selected["selected"]] == ["1388"]
    assert selected["selected"][0]["lease_group"] == "P0_LLP_RESTORE"
    assert selected["can_execute"] is False
    assert all(row["incident_id"] != "1806" for row in selected["selected"])

    # When higher-priority runtime work completes, cross-sport identity becomes runnable.
    identity_only = [row for row in issues if row["number"] == 823]
    identity = select_parallel(build_queue(manifest, identity_only)["records"])
    assert [row["incident_id"] for row in identity["selected"]] == ["823"]

    publication_only = [row for row in issues if row["number"] == 1806]
    publication = select_parallel(build_queue(manifest, publication_only)["records"])
    assert [row["incident_id"] for row in publication["selected"]] == ["1806"]
    assert publication["selected"][0]["lease_group"] == "P0_LLP_RESTORE"


def test_p0_requires_stream_and_lease_metadata():
    manifest = _manifest()
    manifest["restoration"][0].pop("rapid_stream")
    with pytest.raises(ValueError, match="requires rapid_stream and lease_group"):
        build_queue(manifest, [])
