"""Offline unit and fail-closed security tests for WOW V17 data inventory & archive manifest."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from v17.evidence.cross_sport_data_inventory import (
    SportLayerEvidenceInput,
    build_inventory_report,
    evaluate_sport_evidence,
    render_markdown_dashboard,
)
from v17.evidence.raw_source_archive_manifest import (
    RawArchiveManifest,
    RawArchiveObjectRecord,
    sha256_bytes,
    verify_archive_manifest_against_disk,
)


def _valid_sha(seed: str = "wow-v17") -> str:
    return sha256_bytes(seed.encode("utf-8"))


def test_prospective_archive_rejects_post_tipoff_capture() -> None:
    tipoff = datetime(2026, 12, 20, 0, 30, tzinfo=timezone.utc)
    with pytest.raises(ValidationError, match="POST_EVENT_CAPTURE_FORBIDDEN"):
        RawArchiveObjectRecord(
            object_key="nba/2026-12-20/game_001.json",
            sport="NBA",
            lane="LLP_TEAM_BETTING_ENGINE",
            event_id="nba_001",
            competition_scope="NBA_W3STD_REGULAR_SEASON",
            source_id="nba_official_injury_pdf",
            source_url="https://ak-static.cms.nba.com/referee/injury/test.pdf",
            capture_mode="PROSPECTIVE_PREGAME_CAPTURE",
            event_start_utc=tipoff,
            retrieved_at_utc=tipoff + timedelta(minutes=1),
            byte_size=128,
            sha256=_valid_sha("post"),
            source_rights_status="APPROVED",
        )


def test_historical_backfill_is_never_eligible_as_pregame_proof() -> None:
    tipoff = datetime(2025, 1, 10, 0, 0, tzinfo=timezone.utc)
    rec = RawArchiveObjectRecord(
        object_key="nba/backfill/game_001.json",
        sport="NBA",
        lane="LLP_TEAM_BETTING_ENGINE",
        event_id="nba_hist_001",
        competition_scope="NBA_W3STD_REGULAR_SEASON",
        source_id="w3std_backfill",
        source_url="https://example.org/nba/hist_001.json",
        capture_mode="HISTORICAL_CORPUS_BACKFILL",
        event_start_utc=tipoff,
        retrieved_at_utc=datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc),
        byte_size=256,
        sha256=_valid_sha("hist"),
        source_rights_status="APPROVED",
    )
    assert rec.eligible_as_pregame_proof is False


def test_archive_manifest_disk_verification_catches_tampering(tmp_path: Path) -> None:
    payload = b'{"event_id":"nba_001","status":"PREGAME"}'
    rel_key = "nba/2026-12-20/game_001.json"
    file_path = tmp_path / rel_key
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(payload)

    tipoff = datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc)
    rec = RawArchiveObjectRecord(
        object_key=rel_key,
        sport="NBA",
        lane="LLP_TEAM_BETTING_ENGINE",
        event_id="nba_001",
        competition_scope="NBA_W3STD_REGULAR_SEASON",
        source_id="nba_official",
        source_url="https://ak-static.cms.nba.com/referee/injury/game_001.json",
        capture_mode="PROSPECTIVE_PREGAME_CAPTURE",
        event_start_utc=tipoff,
        retrieved_at_utc=tipoff - timedelta(minutes=30),
        byte_size=len(payload),
        sha256=sha256_bytes(payload),
        source_rights_status="APPROVED",
    )
    manifest = RawArchiveManifest(
        bucket_name="wow-nba-raw",
        sport="NBA",
        expected_event_count=1,
        objects=(rec,),
    )

    ok_receipt = verify_archive_manifest_against_disk(manifest, tmp_path)
    assert ok_receipt["passed"] is True
    assert ok_receipt["can_execute"] is False
    assert ok_receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"

    # Mutate 1 byte on disk -> must fail closed
    file_path.write_bytes(payload + b" ")
    bad_receipt = verify_archive_manifest_against_disk(manifest, tmp_path)
    assert bad_receipt["passed"] is False
    assert "RAW_ARCHIVE_SHA256_MISMATCH" in bad_receipt["typed_blockers"]
    assert "RAW_ARCHIVE_BYTE_SIZE_MISMATCH" in bad_receipt["typed_blockers"]


def test_cross_sport_inventory_flags_identity_calibrator_and_p0_gaps() -> None:
    ncaab_blocked = SportLayerEvidenceInput(
        sport="ncaab",
        lane="LLP_TEAM_BETTING_ENGINE",
        priority="P1",
        owner="AG",
        raw_bytes_archived=True,
        raw_archive_sha256_verified=True,
        source_rights_approved=False,
        canonical_ids_reconciled=True,
        event_clock_timezone_normalized=False,
        pregame_snapshot_count=12,
        stale_or_post_start_snapshot_count=2,
        required_lineup_or_role_fields_present=False,
        training_rows=112568,
        immutable_training_manifest_sha256=_valid_sha("ncaab-train"),
        fitted_artifact_persisted=True,
        calibrator_method="IDENTITY_RAW_PROBABILITY_V1",
        calibrator_bound_to_model_sha=False,
        db_calibration_method_supported=True,
        untouched_holdout_verified=True,
        lower_bound_reliability_passed=False,
        quarantined_cohorts=(),
        official_settlement_reconciled=False,
        void_dnp_retirement_rules_verified=True,
        immutable_prediction_receipts_operational=False,
        sirt_certified=False,
    )
    row = evaluate_sport_evidence(ncaab_blocked)
    assert row.overall_status == "BLOCKED"
    assert "EVENT_CLOCK_TIMEZONE_UNNORMALIZED" in row.all_blockers
    assert "PREGAME_SNAPSHOT_STALE_OR_POST_START_LEAKAGE" in row.all_blockers
    assert "IDENTITY_OR_MISSING_CALIBRATOR_FORBIDDEN" in row.all_blockers
    assert "SIRT_INDEPENDENT_CERTIFICATION_PENDING" in row.all_blockers

    report = build_inventory_report([ncaab_blocked])
    assert report["can_execute"] is False
    assert report["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert report["summary"]["blocked"] == 1
    md = render_markdown_dashboard(report)
    assert "NCAAB" in md
    assert "IDENTITY_OR_MISSING_CALIBRATOR_FORBIDDEN" in md


def test_manifest_forbids_can_execute_true_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        RawArchiveManifest(
            bucket_name="wow-nba-raw",
            sport="NBA",
            expected_event_count=0,
            objects=(),
            can_execute=True,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        RawArchiveManifest(
            bucket_name="wow-nba-raw",
            sport="NBA",
            expected_event_count=0,
            objects=(),
            rogue_field="blocked",  # type: ignore[call-arg]
        )

