"""Negative-path tests for the protected lease lifecycle CLI."""
from __future__ import annotations

import json

import pytest

from v17.engineering_fenced_writer import FencingHold
from v17.engineering_fenced_lease_cli import read_receipt, trusted_context, write_receipt

REPO = "gregoryharper84-ship-it/WOW-Dashboard"


def env():
    return {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW": "wow-v17-engineering-mutation-gateway",
        "GITHUB_RUN_ID": "488900",
        "GITHUB_RUN_ATTEMPT": "1",
        "WOW_ENGINEERING_OWNER_RUN_ID": "402222",
        "WOW_ENGINEERING_OWNER_RUN_ATTEMPT": "3",
        "WOW_ENGINEERING_SOURCE_RUN_ID": "402222",
        "WOW_ENGINEERING_SOURCE_RUN_ATTEMPT": "3",
        "WOW_CAN_EXECUTE": "false",
        "WOW_DRY_RUN_ONLY": "true",
        "WOW_ENGINEERING_LEASE_GROUP": "GLOBAL",
    }


def test_gateway_cli_binds_owner_to_source_run_identity():
    run, attempt = trusted_context(env())
    assert (run, attempt) == ("402222", "3")


def test_gateway_cli_rejects_wrong_workflow_context():
    values = env()
    values["GITHUB_WORKFLOW"] = "untrusted"
    with pytest.raises(FencingHold, match="UNTRUSTED_ENGINEERING_WORKFLOW_CONTEXT"):
        trusted_context(values)


def test_receipt_must_match_source_run_and_lease_group(tmp_path):
    path = tmp_path / "lease.json"
    path.write_text(json.dumps([{
        "incident_id":1739,"owner_id":"github-actions:402222:3:mutation-gateway",
        "epoch":7,"lease_group":"GLOBAL","branch":"pending",
    }]))
    assert read_receipt(path, env())["epoch"] == 7
    path.write_text(json.dumps([{
        "incident_id":1739,"owner_id":"github-actions:402222:2:mutation-gateway",
        "epoch":7,"lease_group":"GLOBAL","branch":"pending",
    }]))
    with pytest.raises(FencingHold, match="WRITER_LEASE_RECEIPT_UNVERIFIED"):
        read_receipt(path, env())


def test_receipt_write_is_atomic_and_canonical(tmp_path):
    path = tmp_path / "lease.json"
    write_receipt(path, {"incident_id":1739,"owner_id":"github-actions:402222:3:mutation-gateway",
                         "epoch":7,"lease_group":"GLOBAL","branch":"pending"})
    assert json.loads(path.read_text())[0]["epoch"] == 7
    assert not path.with_suffix(".json.tmp").exists()
