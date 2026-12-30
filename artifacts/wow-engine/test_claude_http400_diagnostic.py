"""Offline SDK envelope fixtures. No network or credentials."""
import json
import runpy
from pathlib import Path

inspect_file = runpy.run_path(str(Path(__file__).resolve().parents[2] /
    ".github/actions/wow-claude-agent/claude_execution_outcome_diagnostic.py"))["inspect_execution_file"]


def test_http400_categories(tmp_path):
    path = tmp_path / "events.json"
    generic = "PROVIDER_HTTP_400_REQUEST_REJECTED"
    result = dict(type="result", session_id="a", is_error=True, api_error_status=400, result="private")
    billing = dict(type="assistant", session_id="a", error="billing_error")
    for events, expected in [
        ([billing, result], generic + "_SDK_BILLING_ERROR"),
        ([dict(type="assistant", session_id="a", error="invalid_request"), result], generic + "_SDK_INVALID_REQUEST"),
        ([dict(type="user", error="billing_error"), result], generic),
        ([billing, dict(type="assistant"), result], generic),
        ([billing, dict(result, is_error=False), result], generic),
        ([dict(type="assistant", session_id="a", error=["private"]), result], generic),
        ([dict(type="assistant", session_id="a", error="private"), result], generic),
        ([billing, dict(result, api_error_status="400")], "SDK_RESULT_IS_ERROR_HTTP_UNAVAILABLE"),
        ([billing, dict(result, is_error=False)], "SDK_RESULT_NOT_MARKED_ERROR"),
    ]:
        path.write_text(json.dumps(events))
        assert inspect_file(str(path), runner_temp=str(tmp_path)) == expected


def test_http400_scope(tmp_path):
    path = tmp_path / "sdk.json"
    assistant = dict(type="assistant", session_id="a", error="billing_error",
                     parent_tool_use_id=None)
    result = dict(type="result", session_id="a", is_error=True, api_error_status=400)
    generic = "PROVIDER_HTTP_400_REQUEST_REJECTED"
    for event, expected in [
        (dict(assistant, session_id="b"), generic),
        (dict(assistant, parent_tool_use_id="child"), generic),
        (dict(assistant, session_id=None), generic),
        (assistant, generic + "_SDK_BILLING_ERROR"),
    ]:
        path.write_text(json.dumps([event, result], indent=2))
        assert inspect_file(str(path), runner_temp=str(tmp_path)) == expected
