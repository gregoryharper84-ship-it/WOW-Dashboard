"""#1021: engineering dispatch must see every open manifest incident.

`gh issue list` returns the newest issues first. With a 200-issue cap and
more than 200 open issues, older manifest incidents (#1021, #1388, #487 ...)
were silently absent from the queue, so AUTO selection fell through to the
only remaining visible standard incident. Every workflow that feeds an
engineering selection must fetch above the open-issue count and fail closed
when the list reaches its cap. Offline only; can_execute=false.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
sys.path.insert(0, str(ENGINE / "v17"))

from engineering_dispatch_queue import build_queue, standard_queue_excluding_rapid_conflicts  # noqa: E402

FETCH_LIMIT = 1000
ISSUE_FIELDS = "--json number,title,body,state,updatedAt"
SELECTION_WORKFLOWS = (
    "wow-v17-chatgpt-engineering-worker.yml",
    "wow-v17-claude-engineering-worker.yml",
    "wow-v17-engineering-provider-dispatcher.yml",
    "wow-v17-gemini-engineering-worker.yml",
    "wow-v17-p0-rapid-dispatch.yml",
)
GUARD = f"jq -e 'type == \"array\" and length < {FETCH_LIMIT}'"


def _issue_list_commands(text: str) -> list[str]:
    """Each `gh issue list` command block that requests the selection fields."""
    blocks = []
    for match in re.finditer(r"gh issue list", text):
        end = text.find(ISSUE_FIELDS, match.start())
        if end != -1 and end - match.start() < 400:
            blocks.append(text[match.start():end + len(ISSUE_FIELDS)])
    return blocks


@pytest.mark.parametrize("name", SELECTION_WORKFLOWS)
def test_selection_issue_lists_fetch_above_open_count_and_fail_closed(name):
    text = (WORKFLOWS / name).read_text()
    commands = _issue_list_commands(text)
    assert commands, name
    for command in commands:
        assert f"--limit {FETCH_LIMIT}" in command, name
        assert "--limit 200" not in command, name
        # The truncation guard follows the fetch before any consumer reads it.
        tail = text[text.index(command) + len(command):][:600]
        assert GUARD in tail, name
        assert "OPEN_ISSUE_INVENTORY_TRUNCATED" in tail, name


def _manifest():
    return json.loads((ENGINE / "v17" / "engineering_dispatch_manifest.json").read_text())


def _open_issues(count: int, manifest_numbers: list[int]) -> list[dict]:
    """Synthetic open inventory: manifest incidents are the oldest numbers."""
    filler = range(10_000, 10_000 + count - len(manifest_numbers))
    numbers = list(filler) + manifest_numbers
    return [{"number": n, "title": f"issue {n}", "body": "", "state": "OPEN",
             "labels": [], "updatedAt": "2026-12-14T00:00:00Z"} for n in numbers]


def test_newest_first_cap_hides_older_manifest_incidents():
    manifest = _manifest()
    numbers = sorted({int(e["issue_number"]) for e in manifest["restoration"]})
    issues = _open_issues(349, numbers)
    newest_first = sorted(issues, key=lambda row: -row["number"])
    capped = build_queue(manifest, newest_first[:200])
    complete = build_queue(manifest, newest_first[:FETCH_LIMIT])
    seen_capped = {r["issue_number"] for r in capped["records"]}
    seen_complete = {r["issue_number"] for r in complete["records"]}
    # With 349 open issues the old cap drops every manifest incident; the
    # complete fetch keeps all of them, including the top P0 #1021.
    assert 1021 not in seen_capped
    assert seen_complete == set(numbers)
    assert standard_queue_excluding_rapid_conflicts(complete)["records"]


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the workflow guard")
@pytest.mark.parametrize("length,ok", [(349, True), (FETCH_LIMIT - 1, True),
                                       (FETCH_LIMIT, False), (0, True)])
def test_truncation_guard_fails_closed_at_cap(tmp_path, length, ok):
    path = tmp_path / "issues.json"
    path.write_text(json.dumps([{"number": i} for i in range(length)]))
    result = subprocess.run(
        ["jq", "-e", f'type == "array" and length < {FETCH_LIMIT}', str(path)],
        capture_output=True, check=False,
    )
    assert (result.returncode == 0) is ok


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the workflow guard")
@pytest.mark.parametrize("payload", ['{"message": "error"}', "null", "not json"])
def test_truncation_guard_rejects_non_array(tmp_path, payload):
    path = tmp_path / "issues.json"
    path.write_text(payload)
    result = subprocess.run(
        ["jq", "-e", f'type == "array" and length < {FETCH_LIMIT}', str(path)],
        capture_output=True, check=False,
    )
    assert result.returncode != 0
