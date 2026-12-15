from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
PERSIST_WORKFLOW = ROOT / ".github" / "workflows" / "wow-v17-scout-brain-persist.yml"
RESUME_WORKFLOW = ROOT / ".github" / "workflows" / "wow-v17-scout-persist-resume.yml"


def _persist() -> dict:
    return yaml.load(PERSIST_WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def _persist_text() -> str:
    return PERSIST_WORKFLOW.read_text(encoding="utf-8")


def _resume_text() -> str:
    return RESUME_WORKFLOW.read_text(encoding="utf-8")


def test_scout_persistence_workflow_run_is_main_only() -> None:
    data = _persist()
    trigger = data["on"]["workflow_run"]

    assert trigger["workflows"] == ["wow-v17-nightly-multiscout"]
    assert trigger["types"] == ["completed"]
    assert trigger["branches"] == ["main"]
    assert "workflow_dispatch" in data["on"]


def test_scout_persistence_remains_nonexecuting() -> None:
    text = _persist_text()

    assert "WOW_CAN_EXECUTE" not in text or 'WOW_CAN_EXECUTE: "true"' not in text
    assert "wow-v17-scout-brain-persist" in text


def test_persist_uploads_receipt_even_when_sync_fails_closed() -> None:
    """Blocked receipts must reach Actions artifacts so resume can stop replaying."""
    text = _persist_text()
    report = text.split("Report persistence receipt", 1)[1].split("Upload persistence receipt", 1)[0]
    upload = text.split("Upload persistence receipt", 1)[1].split(
        "Materialize current Scout boards", 1
    )[0]
    board = text.split("Materialize current Scout boards after successful persistence", 1)[1]

    assert "always()" in report
    assert "!cancelled()" in report
    assert "steps.artifact.outputs.present == 'true'" in report

    assert "always()" in upload
    assert "!cancelled()" in upload
    assert "if-no-files-found: ignore" in upload
    assert "wow-v17-scout-brain-persistence-${{ env.SOURCE_RUN_ID }}" in upload

    assert "success()" in board.split("run:", 1)[0]
    assert "always()" not in board.split("run:", 1)[0]


def test_persist_board_materialize_is_success_only() -> None:
    text = _persist_text()
    board_header = text.split("Materialize current Scout boards after successful persistence", 1)[1]
    board_if = board_header.split("run:", 1)[0]
    assert "success()" in board_if
    assert "always()" not in board_if


def test_resume_treats_not_applicable_receipt_as_terminal() -> None:
    text = _resume_text()
    assert "SCOUT_PERSISTENCE_SOURCE_TERMINAL" in text
    assert "recovery_class=NOT_APPLICABLE" in text or "NOT_APPLICABLE" in text
    assert "BLOCKED_WITH_EXACT_REASON" in text
    assert "persistence-receipt.json" in text
    # Existing receipt (including blocked) still suppresses automatic redispatch.
    check = text.split("Check for existing persistence receipt", 1)[1]
    assert 'echo "present=true"' in check or 'present=true' in check
    assert "terminal=true" in check
