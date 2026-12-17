"""Unit tests for NBA source-payload archive acceptance (milestones 7–9)."""
from __future__ import annotations

import hashlib

import pytest

from v17.nba_source_payload_archive_acceptance import (
    REQUIRED_MERGE_SHA,
    build_receipt,
    evaluate_capture_and_readback,
    evaluate_deployment,
    evaluate_pretip_chronology,
    format_github_receipt,
    verify_archive_row_hash,
)


def _archive(**overrides):
    preimage = '{"game_id":"401","home_score":110}'
    digest = hashlib.sha256(preimage.encode("utf-8")).hexdigest()
    row = {
        "game_id": "espn-401",
        "sport": "NBA",
        "source_provider": "SPORTSDATAVERSE_ESPN",
        "source_endpoint": "https://example.test/nba_schedule_2026.csv",
        "source_retrieved_at": "2026-12-17T12:00:00+00:00",
        "source_payload_sha256": digest,
        "payload_preimage_utf8": preimage,
        "payload_preimage_bytes": len(preimage.encode("utf-8")),
        "hash_scope": "SPORTSDATAVERSE_CSV_ROW_CANONICAL_JSON_V1",
        "can_execute": False,
    }
    row.update(overrides)
    return row


def test_required_merge_sha_is_3230_squash():
    assert REQUIRED_MERGE_SHA == "09c36e99692568fb84f5121d85b372eddb4e4110"


def test_deployment_pending_when_live_missing_required_merge():
    result = evaluate_deployment(
        main_sha="d0babfc7cb4de11ab5ef03da2404ab42d358ed8f",
        web_sha="d0babfc7cb4de11ab5ef03da2404ab42d358ed8f",
        worker_sha="d0babfc7cb4de11ab5ef03da2404ab42d358ed8f",
        web_deploy_id="dep-web",
        worker_deploy_id="dep-worker",
        health_ok=True,
        contains_required={"web": False, "worker": False},
    )
    assert result["status"] == "PENDING"
    assert result["reason"] == "LIVE_SHA_MISSING_REQUIRED_3230_MERGE"
    assert result["can_execute"] is False


def test_deployment_pass_when_both_services_on_required_descendant():
    sha = REQUIRED_MERGE_SHA
    result = evaluate_deployment(
        main_sha=sha,
        web_sha=sha,
        worker_sha=sha,
        web_deploy_id="dep-web",
        worker_deploy_id="dep-worker",
        health_ok=True,
        contains_required={"web": True, "worker": True},
    )
    assert result["status"] == "PASS"
    assert result["can_execute"] is False


def test_verify_archive_row_hash_ok_and_mismatch():
    row = _archive()
    assert verify_archive_row_hash(row)["ok"] is True
    bad = _archive(payload_preimage_utf8=row["payload_preimage_utf8"] + " ")
    assert verify_archive_row_hash(bad)["ok"] is False


def test_pretip_chronology_requires_retrieval_before_start():
    assert (
        evaluate_pretip_chronology(
            source_retrieved_at="2026-12-17T12:00:00+00:00",
            scheduled_start_utc="2026-12-17T18:00:00+00:00",
        )["status"]
        == "PASS"
    )
    assert (
        evaluate_pretip_chronology(
            source_retrieved_at="2026-12-17T19:00:00+00:00",
            scheduled_start_utc="2026-12-17T18:00:00+00:00",
        )["status"]
        == "HOLD"
    )
    assert (
        evaluate_pretip_chronology(
            source_retrieved_at="2026-12-17T12:00:00+00:00",
            scheduled_start_utc=None,
        )["status"]
        == "UNVERIFIED"
    )


def test_capture_pending_without_archives_and_readback_pending():
    capture, readback = evaluate_capture_and_readback([], training_by_game_id={})
    assert capture["status"] == "PENDING"
    assert capture["archive_rows_observed"] == 0
    assert readback["status"] == "PENDING"
    assert readback["settlement_independently_validated"] is False


def test_readback_pending_when_hash_ok_but_pretip_unverified():
    row = _archive()
    capture, readback = evaluate_capture_and_readback(
        [row], training_by_game_id={}
    )
    assert capture["status"] == "PASS"
    assert readback["status"] == "PENDING"
    assert readback["reason"] == "HASH_OK_BUT_PRETIP_CHRONOLOGY_UNVERIFIED"
    assert readback["hash_ok"] == 1


def test_all_three_pass_receipt_and_github_body():
    sha = REQUIRED_MERGE_SHA
    deployment = evaluate_deployment(
        main_sha=sha,
        web_sha=sha,
        worker_sha=sha,
        web_deploy_id="dep-web",
        worker_deploy_id="dep-worker",
        health_ok=True,
        contains_required={"web": True, "worker": True},
    )
    row = _archive()
    capture, readback = evaluate_capture_and_readback(
        [row],
        training_by_game_id={
            "espn-401": {"scheduled_start_utc": "2026-12-17T18:00:00+00:00"}
        },
    )
    assert capture["status"] == "PASS"
    assert readback["status"] == "PASS"
    receipt = build_receipt(
        deployment=deployment,
        capture=capture,
        readback=readback,
        observed_at="2026-12-17T18:30:00+00:00",
    )
    assert receipt["all_three_pass"] is True
    assert receipt["certification"] == "NOT_CLAIMED"
    assert receipt["can_execute"] is False
    assert receipt["force_deploy"] is False
    assert receipt["synthetic_evidence"] is False
    body = format_github_receipt(receipt)
    assert "milestones 7–9 PASS" in body
    assert "NOT_CLAIMED" in body
