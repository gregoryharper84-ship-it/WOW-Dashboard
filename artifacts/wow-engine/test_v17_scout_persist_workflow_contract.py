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
    assert "persistence-receipt.json" in upload

    assert "success()" in board.split("run:", 1)[0]
    assert "always()" not in board.split("run:", 1)[0]


def test_persist_board_materialize_is_success_only() -> None:
    text = _persist_text()
    board_header = text.split("Materialize current Scout boards after successful persistence", 1)[1]
    board_if = board_header.split("run:", 1)[0]
    assert "success()" in board_if
    assert "always()" not in board_if
    assert "steps.artifact.outputs.present == 'true'" in board_if


def test_persist_captures_original_handoff_sha_before_sanitizer() -> None:
    text = _persist_text()
    download = text.split("Download recoverable Scout handoff artifact", 1)[1].split(
        "Bound persistence transport metadata", 1
    )[0]
    assert "id: handoff" in download
    assert "original_sha=" in download
    assert "sha256sum" in download
    sanitizer = text.split("Bound persistence transport metadata", 1)[1].split(
        "Persist through direct database credential", 1
    )[0]
    assert "scout_brain_transport_sanitizer" in sanitizer
    edge_env = text.split("Persist through governed Supabase Edge OIDC", 1)[1].split(
        "run:", 1
    )[0]
    assert "ORIGINAL_HANDOFF_SHA256:" in edge_env
    assert "steps.handoff.outputs.original_sha" in edge_env
    assert "DISCOVERY_ARTIFACT_ID:" in edge_env


def test_persist_steps_bind_source_run_and_artifact_identity() -> None:
    text = _persist_text()
    assert "SOURCE_RUN_ID:" in text
    assert 'echo "id=$artifact_id"' in text
    edge = text.split("Persist through governed Supabase Edge OIDC", 1)[1]
    edge_env = edge.split("run:", 1)[0]
    assert "ARTIFACT_NAME:" in edge_env
    assert "DISCOVERY_ARTIFACT_ID:" in edge_env
    assert "steps.artifact.outputs.name" in edge_env
    assert "steps.artifact.outputs.id" in edge_env


def test_resume_uses_tri_valued_receipt_state() -> None:
    text = _resume_text()
    check = text.split("Check for existing persistence receipt", 1)[1].split(
        "Hold automatic Scout persistence recovery for unverified receipt", 1
    )[0]
    assert "receipt_state=NO_RECEIPT" in check
    assert "receipt_state=VERIFIED_RECEIPT" in check
    assert "receipt_state=UNVERIFIED_RECEIPT" in check
    assert "Never emit VERIFIED_RECEIPT / present=true until ZIP download" in check
    assert "emit_verified" in check
    assert "emit_unverified" in check
    assert "emit_no_receipt" in check
    # Receipt inspection always runs, including for force_replay.
    check_header = text.split("Check for existing persistence receipt", 1)[1].split(
        "run:", 1
    )[0]
    assert "steps.source.outputs.run_id != ''" in check_header
    assert "force_replay != 'true'" not in check_header

    dispatch = text.split("Explicitly resume Scout persistence", 1)[1].split(
        "shell:", 1
    )[0]
    assert "receipt_state == 'NO_RECEIPT'" in dispatch
    assert "force_gate.outputs.refused != 'true'" in dispatch

    writer = text.split("Detect same-source persistence writer state", 1)[1].split(
        "shell:", 1
    )[0]
    assert "receipt_state == 'NO_RECEIPT'" in writer


def test_resume_treats_not_applicable_receipt_as_terminal() -> None:
    text = _resume_text()
    assert "SCOUT_PERSISTENCE_SOURCE_TERMINAL" in text
    assert "NOT_APPLICABLE" in text
    assert "BLOCKED_WITH_EXACT_REASON" in text
    assert "persistence-receipt.json" in text
    check = text.split("Check for existing persistence receipt", 1)[1]
    assert "terminal=true" in check
    assert "source_run_mismatch" in check
    assert "sanitized_handoff_sha256_invalid" in check
    assert "original_handoff_sha256_invalid" in check
    assert "terminal_authority_invalid" in check


def test_resume_keeps_transient_no_receipt_failures_retryable() -> None:
    text = _resume_text()
    check = text.split("Check for existing persistence receipt", 1)[1].split(
        "Hold automatic Scout persistence recovery for unverified receipt", 1
    )[0]
    assert "receipt_state=NO_RECEIPT" in check
    cancelled = text.split("resolve_oldest_cancelled_without_receipt", 1)[1]
    assert "receipt_count" in cancelled
    assert 'if [ "$receipt_count" -eq 0 ]' in cancelled


def test_jq_preserves_boolean_false_can_execute(tmp_path) -> None:
    import json
    import shutil
    import subprocess

    if shutil.which("jq") is None:
        raise AssertionError("jq is required to verify receipt governance reads")
    receipt = tmp_path / "persistence-receipt.json"
    receipt.write_text(json.dumps({"can_execute": False}), encoding="utf-8")
    buggy = subprocess.check_output(
        ["jq", "-r", ".can_execute // empty", str(receipt)], text=True
    )
    fixed = subprocess.check_output(
        [
            "jq",
            "-r",
            'if .can_execute == false then "false" elif .can_execute == true then "true" else empty end',
            str(receipt),
        ],
        text=True,
    )
    assert buggy == ""
    assert fixed.strip() == "false"


def test_cancelled_persist_does_not_publish_a_terminal_receipt() -> None:
    """Cancellation/timeout must not upload a success or blocked receipt.

    A cancelled writer leaves NO_RECEIPT, which resume treats as retryable.
    That is not a VERIFIED_RECEIPT and must not refresh boards.
    """
    text = _persist_text()
    report = text.split("Report persistence receipt", 1)[1].split("Upload persistence receipt", 1)[0]
    upload = text.split("Upload persistence receipt", 1)[1].split(
        "Materialize current Scout boards", 1
    )[0]
    board = text.split("Materialize current Scout boards after successful persistence", 1)[1]
    assert "!cancelled()" in report
    assert "!cancelled()" in upload
    assert "success()" in board.split("run:", 1)[0]
    assert "timeout-minutes: 45" in text
    assert "group: wow-v17-scout-brain-persist-global" in text
    persist_idx = text.index("Persist through governed Supabase Edge OIDC")
    concurrency_idx = text.index("group: wow-v17-scout-brain-persist-global")
    assert concurrency_idx < persist_idx


def test_resume_holds_corrupt_or_mismatched_receipt_artifacts() -> None:
    """Unreadable/mismatched receipts must HOLD as UNVERIFIED_RECEIPT."""
    text = _resume_text()
    check = text.split("Check for existing persistence receipt", 1)[1].split(
        "Hold automatic Scout persistence recovery for unverified receipt", 1
    )[0]
    assert "SCOUT_PERSISTENCE_RECEIPT_NOT_VERIFIED" in check
    assert "recovery_class=EVIDENCE_PENDING" in check
    assert "disposition=NOT_VERIFIED" in check
    assert "receipt_state=UNVERIFIED_RECEIPT" in check
    assert "zip_corrupt" in check
    assert "receipt_json_missing" in check
    assert "receipt_json_invalid" in check
    assert "receipt_json_not_unique" in check
    assert "source_run_mismatch" in check
    assert "discovery_artifact_name_invalid" in check
    assert "can_execute_not_false" in check
    assert "terminal_authority_invalid" in check
    assert ".can_execute // empty" not in check
    assert 'if .can_execute == false then "false"' in check

    hold_step = text.split(
        "Hold automatic Scout persistence recovery for unverified receipt", 1
    )[1].split("Refuse force_replay against a verified receipt", 1)[0]
    assert "UNVERIFIED_RECEIPT" in hold_step
    assert "force_replay != 'true'" in hold_step

    # Auto/bare dispatch is only for NO_RECEIPT.
    dispatch = text.split("Explicitly resume Scout persistence", 1)[1].split(
        "shell:", 1
    )[0]
    assert "force_replay != 'true' && steps.existing.outputs.receipt_state == 'NO_RECEIPT'" in dispatch


def test_bare_workflow_dispatch_does_not_force_replay() -> None:
    text = _resume_text()
    trigger = text.split("workflow_dispatch:", 1)[1].split("permissions:", 1)[0]
    assert "source_run_id:" in trigger
    assert "force_replay:" in trigger
    assert "force_replay_reason:" in trigger
    assert "default: false" in trigger

    source = text.split("Resolve completed Multi-Scout source run", 1)[1].split(
        "Verify recoverable discovery artifact exists", 1
    )[0]
    assert "Bare workflow_dispatch is NOT a force-replay" in source
    assert "INPUT_FORCE_REPLAY" in source
    assert "INPUT_SOURCE_RUN_ID" in source
    assert "INPUT_FORCE_REPLAY_REASON" in source
    assert "SCOUT_PERSISTENCE_FORCE_REPLAY_INVALID" in source
    assert "exact numeric source_run_id" in source
    assert "non-empty force_replay_reason" in source
    # Bare dispatch keeps force_replay=false and uses ordinary resolution.
    assert 'echo "force_replay=false"' in source
    assert "environment: wow-qa" in text


def test_force_replay_requires_exact_source_and_cannot_bypass_verified() -> None:
    text = _resume_text()
    assert "SCOUT_PERSISTENCE_FORCE_REPLAY_REFUSED" in text
    refuse = text.split("Refuse force_replay against a verified receipt", 1)[1].split(
        "Record owner-approved UNVERIFIED exact-source recovery", 1
    )[0]
    assert "VERIFIED_RECEIPT" in refuse
    assert "refused=true" in refuse

    approved = text.split(
        "Record owner-approved UNVERIFIED exact-source recovery", 1
    )[1].split("Detect same-source persistence writer state", 1)[0]
    assert "SCOUT_PERSISTENCE_OWNER_APPROVED_UNVERIFIED_RECOVERY" in approved
    assert "environment=wow-qa" in approved

    dispatch = text.split("Explicitly resume Scout persistence", 1)[1].split(
        "shell:", 1
    )[0]
    # UNVERIFIED is only reachable with explicit force_replay, not bare dispatch.
    assert "force_replay == 'true'" in dispatch
    assert "UNVERIFIED_RECEIPT" in dispatch
    assert "force_gate.outputs.refused != 'true'" in dispatch
    # VERIFIED cannot be dispatched by the force path once refused.
    assert "refused != 'true'" in dispatch
