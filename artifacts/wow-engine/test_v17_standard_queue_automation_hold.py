"""#1021: AUTO selection skips incidents held by an automation-hold label.

A standing incident-scoped refusal is recorded as `needs-owner`; AUTO
selection moves on to the next eligible incident until the owner removes the
label. Offline only; can_execute=false.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parents[1]
sys.path.insert(0, str(ENGINE / "v17"))

import engineering_24x7_selector  # noqa: E402
from engineering_dispatch_queue import (  # noqa: E402
    AUTOMATION_HOLD_LABELS, build_queue, standard_queue_excluding_rapid_conflicts,
)

MANIFEST = json.loads((ENGINE / "v17" / "engineering_dispatch_manifest.json").read_text())
STANDARD = [int(e["issue_number"]) for e in MANIFEST["restoration"]
            if str(e.get("execution_lane")).upper() == "STANDARD"]


def issues(labels_by_number=None, *, with_labels=True):
    rows = []
    for entry in MANIFEST["restoration"] + MANIFEST["acceleration"]:
        number = int(entry["issue_number"])
        row = {"number": number, "title": f"#{number}", "body": "", "state": "OPEN",
               "updatedAt": "2026-12-14T00:00:00Z"}
        if with_labels:
            row["labels"] = [{"name": n} for n in (labels_by_number or {}).get(number, [])]
        rows.append(row)
    return rows


def standard_ids(rows):
    return [r["incident_id"] for r in standard_queue_excluding_rapid_conflicts(
        build_queue(MANIFEST, rows))["records"]]


def test_needs_owner_incident_is_skipped_and_next_is_eligible():
    baseline = standard_ids(issues())
    assert baseline, "manifest must expose at least one STANDARD incident"
    first = int(baseline[0])
    held = standard_queue_excluding_rapid_conflicts(
        build_queue(MANIFEST, issues({first: ["Needs-Owner"]})))
    assert str(first) not in [r["incident_id"] for r in held["records"]]
    assert {"incident_id": str(first), "reason": "AUTOMATION_HOLD_LABEL",
            "keys": ["needs-owner"]} in held["deferred_standard"]
    assert [r["incident_id"] for r in held["records"]] == baseline[1:]


@pytest.mark.parametrize("label", sorted(AUTOMATION_HOLD_LABELS))
def test_every_hold_label_defers(label):
    first = int(standard_ids(issues())[0])
    assert str(first) not in standard_ids(issues({first: [label]}))


def test_unrelated_labels_do_not_defer():
    first = int(standard_ids(issues())[0])
    assert standard_ids(issues({first: ["P0", "RESTORATION_SURGE"]})) == standard_ids(issues())


def test_records_carry_verified_labels():
    first = int(standard_ids(issues())[0])
    queue = build_queue(MANIFEST, issues({first: ["needs-owner", "P1"]}))
    row = next(r for r in queue["records"] if r["incident_id"] == str(first))
    assert row["labels"] == ["needs-owner", "p1"] and row["labels_verified"] is True
    legacy = build_queue(MANIFEST, issues(with_labels=False))
    assert all(r["labels"] == [] and r["labels_verified"] is False for r in legacy["records"])


@pytest.mark.parametrize("bad", ["needs-owner", [{"name": ""}], [{"nope": 1}], [None]])
def test_malformed_labels_fail_closed(bad):
    rows = issues()
    rows[0]["labels"] = bad
    with pytest.raises(ValueError, match="ISSUE_LABELS_INVALID"):
        build_queue(MANIFEST, rows)


def test_hold_labels_match_the_24x7_selector():
    assert AUTOMATION_HOLD_LABELS == frozenset(engineering_24x7_selector.STOP_LABELS)


def test_unverified_labels_fail_closed_in_standard_gemini_and_p0():
    from v17.engineering_gemini_headless import select_incident
    from v17.p0_parallel_dispatch import select_parallel

    first = int(standard_ids(issues())[0])
    standard = standard_queue_excluding_rapid_conflicts(
        build_queue(MANIFEST, issues(with_labels=False)))
    assert all(r["incident_id"] != str(first) for r in standard["records"])
    assert {"incident_id": str(first), "reason": "AUTOMATION_HOLD_LABEL",
            "keys": ["labels-unverified"]} in standard["deferred_standard"]

    entry = MANIFEST["restoration"][0]
    number = int(entry["issue_number"])
    unverified = {"number": number, "title": f"#{number}", "body": "", "state": "OPEN"}
    gemini = select_incident(MANIFEST, [unverified])
    assert gemini["code"] == "GEMINI_INCIDENT_AUTOMATION_HOLD"
    p0 = select_parallel(build_queue(MANIFEST, [unverified])["records"])
    assert p0["selected"] == []
    assert any(row["reason"] == "AUTOMATION_HOLD_LABEL" and row["keys"] == ["labels-unverified"]
               for row in p0["skipped"])


def test_exact_target_workers_fail_closed_on_held_or_unverified_target(tmp_path):
    for name in ("wow-v17-claude-engineering-worker.yml",
                 "wow-v17-chatgpt-engineering-worker.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text()
        assert "engineering_dispatch_queue.py check-hold" in text
        assert "TARGET_INCIDENT_AUTOMATION_HOLD" in text
    tool = ENGINE / "v17" / "engineering_dispatch_queue.py"
    manifest = ENGINE / "v17" / "engineering_dispatch_manifest.json"
    first = int(standard_ids(issues())[0])
    path = tmp_path / "queue.json"
    for rows, expected in (
        (issues({first: ["needs-owner"]}), "needs-owner"),
        (issues(with_labels=False), "labels-unverified"),
    ):
        path.write_text(json.dumps(build_queue(MANIFEST, rows)))
        proc = subprocess.run(
            [sys.executable, str(tool), "check-hold", "--manifest", str(manifest),
             "--queue", str(path), "--incident", str(first)],
            capture_output=True, text=True, check=False,
        )
        assert proc.returncode != 0
        assert f"AUTOMATION_HOLD_LABEL:{expected}" in proc.stderr
    path.write_text(json.dumps(build_queue(MANIFEST, issues())))
    proc = subprocess.run(
        [sys.executable, str(tool), "check-hold", "--manifest", str(manifest),
         "--queue", str(path), "--incident", str(first)],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["held"] is False


def test_gemini_selector_skips_owner_held_incident_and_restores_after_label_removal():
    from v17.engineering_gemini_headless import select_incident

    entry = MANIFEST["restoration"][0]
    number = int(entry["issue_number"])
    issue = {"number": number, "title": f"#{number}", "body": "", "state": "OPEN",
             "labels": [{"name": "needs-owner"}]}
    held = select_incident(MANIFEST, [issue])
    assert held["status"] == "NO_ACTION"
    assert held["code"] == "GEMINI_INCIDENT_AUTOMATION_HOLD"
    assert held["can_execute"] is False
    restored = select_incident(MANIFEST, [{**issue, "labels": []}])
    assert restored["status"] == "SELECTED"
    assert restored["incident_id"] == str(number)


@pytest.mark.parametrize("name", [
    "wow-v17-claude-engineering-worker.yml",
    "wow-v17-chatgpt-engineering-worker.yml",
    "wow-v17-gemini-engineering-worker.yml",
    "wow-v17-p0-rapid-dispatch.yml",
    "wow-v17-engineering-provider-dispatcher.yml",
])
def test_auto_selection_workflows_fetch_labels(name):
    text = (ROOT / ".github" / "workflows" / name).read_text()
    assert "--json number,title,body,state,updatedAt,labels" in text


def test_claude_worker_records_scoped_refusals_as_needs_owner():
    text = (ROOT / ".github" / "workflows" / "wow-v17-claude-engineering-worker.yml").read_text()
    assert "ACTIONABLE_REPAIR_POLICY_BOUNDARY|ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE) hold_label" in text
    assert "-f 'labels[]=needs-owner'" in text
    # The label call can never suppress the typed delivery error that follows.
    assert "|| echo \"::warning::AUTOMATION_HOLD_LABEL_NOT_APPLIED" in text


def test_check_hold_reevaluates_recoverable_holds_but_preserves_owner_holds(tmp_path):
    tool = ENGINE / "v17" / "engineering_dispatch_queue.py"
    manifest_path = ENGINE / "v17" / "engineering_dispatch_manifest.json"
    first = int(standard_ids(issues())[0])
    path = tmp_path / "queue.json"
    for label, held in (("blocked", False), ("no-autobuild", False),
                        ("no-auto-build", False), ("wontfix", True),
                        ("security-hold", True), ("needs-owner", True)):
        path.write_text(json.dumps(build_queue(MANIFEST, issues({first: [label]}))))
        proc = subprocess.run(
            [sys.executable, str(tool), "check-hold", "--manifest", str(manifest_path),
             "--queue", str(path), "--incident", str(first)],
            capture_output=True, text=True, check=False,
        )
        if held:
            assert proc.returncode != 0, label
            assert f"AUTOMATION_HOLD_LABEL:{label}" in proc.stderr
        else:
            assert proc.returncode == 0, (label, proc.stderr)
            payload = json.loads(proc.stdout)
            assert payload["held"] is False
            assert payload["recoverable_holds_reevaluated"] == [label]
