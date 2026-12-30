"""PR metadata preflight requires canonical incident and change-class lines."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "pr_metadata_preflight.py"
WORKFLOW = ROOT / ".github" / "workflows" / "wow-pr-metadata-preflight.yml"
TEMPLATE = ROOT / ".github" / "pull_request_template.md"

spec = importlib.util.spec_from_file_location("pr_metadata_preflight", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_valid_body_requires_incident_and_change_class_and_warns_opt_in():
    result = mod.validate_pr_body(
        "WOW-Change-Class: A\nIncident: #3366\n"
    )
    assert result["valid"] is True
    assert result["incident_id"] == "3366"
    assert result["change_class"] == "A"
    assert result["warnings"] == ["PR_METADATA_ORDINARY_OPT_IN_NOT_SET"]


def test_opt_in_removes_notice_and_class_b_is_valid():
    result = mod.validate_pr_body(
        "WOW-Change-Class: B\nIncident: #42\nWOW-Ordinary-Auto-Merge: true\n"
    )
    assert result["valid"] is True
    assert result["change_class"] == "B"
    assert result["ordinary_auto_merge"] is True
    assert result["warnings"] == []


def test_missing_or_ambiguous_incident_fails():
    assert mod.validate_pr_body("WOW-Change-Class: A\n")["valid"] is False
    duplicate = mod.validate_pr_body(
        "WOW-Change-Class: A\nIncident: #1\nIncident: #2\n"
    )
    assert duplicate["valid"] is False
    assert "PR_METADATA_INCIDENT_MISSING_OR_AMBIGUOUS" in duplicate["errors"]


def test_missing_duplicate_or_invalid_change_class_fails():
    missing = mod.validate_pr_body("Incident: #1\n")
    assert "PR_METADATA_CHANGE_CLASS_MISSING_OR_AMBIGUOUS" in missing["errors"]
    duplicate = mod.validate_pr_body(
        "Incident: #1\nWOW-Change-Class: A\nWOW-Change-Class: B\n"
    )
    assert "PR_METADATA_CHANGE_CLASS_MISSING_OR_AMBIGUOUS" in duplicate["errors"]
    invalid = mod.validate_pr_body("Incident: #1\nWOW-Change-Class: D\n")
    assert invalid["valid"] is False
    assert "PR_METADATA_CHANGE_CLASS_INVALID" in invalid["errors"]


def test_crlf_pr_body_is_validated_after_normalization():
    result = mod.validate_pr_body(
        "WOW-Change-Class: B\r\nIncident: #12\r\nWOW-Ordinary-Auto-Merge: true\r\n"
    )
    assert result["valid"] is True
    assert result["incident_id"] == "12"
    assert result["change_class"] == "B"
    assert result["ordinary_auto_merge"] is True
    assert result["warnings"] == []


def test_template_has_required_placeholders_and_does_not_opt_in_by_default():
    body = TEMPLATE.read_text(encoding="utf-8")
    assert "WOW-Change-Class: <A|B|C>" in body
    assert "Incident: #<issue-number>" in body
    result = mod.validate_pr_body(body)
    assert result["valid"] is False
    assert result["ordinary_auto_merge"] is False


def test_main_reads_event_path_and_writes_summary(tmp_path, monkeypatch):
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps({"pull_request": {"body": "WOW-Change-Class: A\nIncident: #7\n"}}),
        encoding="utf-8",
    )
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert mod.main() == 0
    assert "incident_id: `7`" in summary.read_text(encoding="utf-8")

    event.write_text(
        json.dumps({"pull_request": {"body": "WOW-Change-Class: A\n"}}),
        encoding="utf-8",
    )
    assert mod.main() == 1


def test_workflow_checks_out_protected_base_and_runs_validator():
    body = WORKFLOW.read_text(encoding="utf-8")
    assert "pull_request_target:" in body
    assert "github.event.pull_request.base.sha" in body
    assert "python3 .github/scripts/pr_metadata_preflight.py" in body
    assert "persist-credentials: false" in body
