#!/usr/bin/env python3
"""Validate canonical PR incident and change-class metadata before merge.

Reads the pull_request event from GITHUB_EVENT_PATH.  The only required
metadata lines are one canonical ``Incident: #<n>`` line and one
``WOW-Change-Class: A|B|C`` line.  A missing ordinary opt-in line produces a
notice, not a failure, because opt-in remains the author's policy choice.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "artifacts" / "wow-engine"))
from v17.engineering_incident_identity import exact_incident_id  # noqa: E402

CHANGE_CLASS_RE = re.compile(r"(?m)^WOW-Change-Class[ \t]*:[ \t]*([A-Za-z])[ \t]*$")
ORDINARY_RE = re.compile(r"(?m)^WOW-Ordinary-Auto-Merge[ \t]*:[ \t]*true[ \t]*$")
EXPECTED_CHANGE_CLASSES = {"A", "B", "C"}


def validate_pr_body(body: str) -> dict[str, Any]:
    normalized = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    matches = list(CHANGE_CLASS_RE.finditer(normalized))
    errors: list[str] = []
    warnings: list[str] = []

    try:
        incident = exact_incident_id(normalized)
    except ValueError:
        incident = None
    if incident is None:
        errors.append("PR_METADATA_INCIDENT_MISSING_OR_AMBIGUOUS")
    if len(matches) != 1:
        errors.append("PR_METADATA_CHANGE_CLASS_MISSING_OR_AMBIGUOUS")
    change_class = matches[0].group(1) if len(matches) == 1 else None
    if change_class is not None and change_class not in EXPECTED_CHANGE_CLASSES:
        errors.append("PR_METADATA_CHANGE_CLASS_INVALID")

    ordinary_opt_in = bool(ORDINARY_RE.search(normalized))
    if not ordinary_opt_in and change_class in {"A", "B"} and not errors:
        warnings.append("PR_METADATA_ORDINARY_OPT_IN_NOT_SET")
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "incident_id": incident,
        "change_class": change_class,
        "ordinary_auto_merge": ordinary_opt_in,
        "can_execute": False,
    }


def main() -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    try:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("::error::PR_METADATA_EVENT_UNREADABLE")
        return 1
    pr = event.get("pull_request")
    if not isinstance(pr, dict):
        print("::error::PR_METADATA_EVENT_INVALID")
        return 1
    result = validate_pr_body(str(pr.get("body") or ""))
    for error in result["errors"]:
        print(f"::error::{error}")
    for warning in result["warnings"]:
        print(
            f"::notice::{warning}: add the line 'WOW-Ordinary-Auto-Merge: true' "
            "to opt into ordinary-lane branch updates and auto-merge."
        )
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write("### PR metadata preflight\n\n")
                fh.write(f"- valid: `{str(result['valid']).lower()}`\n")
                fh.write(f"- incident_id: `{result['incident_id']}`\n")
                fh.write(f"- change_class: `{result['change_class']}`\n")
                fh.write(f"- ordinary_auto_merge: `{str(result['ordinary_auto_merge']).lower()}`\n")
                for error in result["errors"]:
                    fh.write(f"- error: `{error}`\n")
                for warning in result["warnings"]:
                    fh.write(f"- notice: `{warning}`\n")
                fh.write("- can_execute: `false`\n")
        except OSError:
            pass
    print(json.dumps(result, sort_keys=True))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
