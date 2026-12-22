"""Regression cases for archive isolation and advisory inventory integrity."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import pytest
from pydantic import ValidationError
from v17.evidence.raw_source_archive_manifest import RawArchiveManifest, RawArchiveObjectRecord, sha256_bytes, verify_archive_manifest_against_disk
from v17.evidence.cross_sport_data_inventory import SportLayerEvidenceInput, build_inventory_report, evaluate_sport_evidence

NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
PAYLOAD = b"test evidence"


def record(key="nba/game.json", event="game", **overrides):
    values = dict(object_key=key, sport="NBA", lane="LLP_TEAM_BETTING_ENGINE",
                  event_id=event, competition_scope="NBA_W3STD_REGULAR_SEASON",
                  source_id="fixture", source_url="https://example.org/game.json",
                  capture_mode="PROSPECTIVE_PREGAME_CAPTURE", event_start_utc=NOW,
                  retrieved_at_utc=NOW-timedelta(minutes=1), byte_size=len(PAYLOAD),
                  sha256=sha256_bytes(PAYLOAD), source_rights_status="APPROVED")
    values.update(overrides)
    return RawArchiveObjectRecord(**values)


def manifest(*objects, expected=1):
    return RawArchiveManifest(bucket_name="wow-nba-raw", sport="NBA",
                              expected_event_count=expected, objects=objects)


def all_positive(**overrides):
    values = dict(sport="NBA", lane="LLP_TEAM_BETTING_ENGINE", priority="P0", owner="AG",
                  raw_bytes_archived=True, raw_archive_sha256_verified=True, source_rights_approved=True,
                  canonical_ids_reconciled=True, event_clock_timezone_normalized=True,
                  pregame_snapshot_count=1, stale_or_post_start_snapshot_count=0,
                  required_lineup_or_role_fields_present=True, training_rows=1,
                  immutable_training_manifest_sha256=sha256_bytes(PAYLOAD), fitted_artifact_persisted=True,
                  calibrator_method="PLATT", calibrator_bound_to_model_sha=True,
                  db_calibration_method_supported=True, untouched_holdout_verified=True,
                  lower_bound_reliability_passed=True, official_settlement_reconciled=True,
                  void_dnp_retirement_rules_verified=True, immutable_prediction_receipts_operational=True,
                  sirt_certified=True)
    values.update(overrides)
    return SportLayerEvidenceInput(**values)


def test_sibling_prefix_escape_is_rejected(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    sibling = tmp_path / "archive-outside"
    sibling.mkdir()
    (sibling / "secret.json").write_bytes(PAYLOAD)
    with pytest.raises(ValueError, match="PATH_TRAVERSAL_BLOCKED"):
        verify_archive_manifest_against_disk(manifest(record("../archive-outside/secret.json")), root)


def test_symlink_to_sibling_prefix_is_rejected(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    sibling = tmp_path / "archive-outside"
    sibling.mkdir()
    (sibling / "secret.json").write_bytes(PAYLOAD)
    (root / "linked").symlink_to(sibling, target_is_directory=True)
    with pytest.raises(ValueError, match="PATH_TRAVERSAL_BLOCKED"):
        verify_archive_manifest_against_disk(manifest(record("linked/secret.json")), root)


def test_empty_archive_is_not_success(tmp_path):
    receipt = verify_archive_manifest_against_disk(manifest(expected=0), tmp_path)
    assert not receipt["passed"]
    assert "RAW_ARCHIVE_EMPTY" in receipt["typed_blockers"]


def test_unexpected_extra_event_is_not_success(tmp_path):
    (tmp_path / "nba").mkdir()
    (tmp_path / "nba/game.json").write_bytes(PAYLOAD)
    (tmp_path / "nba/game2.json").write_bytes(PAYLOAD)
    receipt = verify_archive_manifest_against_disk(
        manifest(record(), record("nba/game2.json", "game2"), expected=1), tmp_path)
    assert not receipt["passed"]
    assert "RAW_ARCHIVE_UNEXPECTED_EVENTS" in receipt["typed_blockers"]


def test_missing_objects_not_counted_as_archived(tmp_path):
    receipt = verify_archive_manifest_against_disk(manifest(record()), tmp_path)
    assert receipt["archived_event_count"] == 0
    assert receipt["unaccounted_events"] == 1


def test_duplicate_lane_sport_is_not_double_counted():
    with pytest.raises(ValueError, match="DUPLICATE_SPORT_LANE"):
        build_inventory_report([all_positive(), all_positive()])


def test_empty_inventory_is_not_success():
    with pytest.raises(ValueError, match="INVENTORY_EMPTY"):
        build_inventory_report([])


def test_claimed_certification_is_not_authoritative():
    row = evaluate_sport_evidence(all_positive())
    assert row.overall_status == "AUDIT_NEEDED"
    report = build_inventory_report([all_positive()])
    assert report["summary"]["certified_ready"] == 0
    assert report["summary"]["audit_needed"] == 1


def test_coercion_of_boolean_claims_is_rejected():
    with pytest.raises(ValidationError):
        all_positive(sirt_certified="true")


def test_unknown_identity_variant_is_blocked():
    row = evaluate_sport_evidence(all_positive(calibrator_method="IDENTITY_RAW_PROBABILITY_V2"))
    assert "IDENTITY_OR_MISSING_CALIBRATOR_FORBIDDEN" in row.all_blockers


def test_blank_sport_rejected():
    with pytest.raises(ValidationError):
        all_positive(sport="  ")


def test_verified_bytes_do_not_authenticate_provenance(tmp_path):
    (tmp_path / "nba").mkdir()
    (tmp_path / "nba/game.json").write_bytes(PAYLOAD)
    receipt = verify_archive_manifest_against_disk(manifest(record()), tmp_path)
    assert receipt["passed"]
    assert receipt["verification_scope"] == "LOCAL_BYTE_INTEGRITY_AND_DECLARED_METADATA_ONLY"
    assert not receipt["source_rights_independently_verified"]
    assert not receipt["pregame_timestamp_independently_verified"]
    assert receipt["can_execute"] is False


def test_report_digest_covers_full_advisory_envelope():
    import json
    report = build_inventory_report([all_positive()])
    digest = report.pop("inventory_receipt_sha256")
    assert sha256_bytes(json.dumps(report, sort_keys=True, separators=(",", ":")).encode()) == digest
    assert report["publication_authority"] is False
    assert report["summary"]["certified_ready"] == 0


def test_partially_missing_multi_object_event_is_not_complete(tmp_path):
    (tmp_path / "nba").mkdir()
    (tmp_path / "nba/game.json").write_bytes(PAYLOAD)
    receipt = verify_archive_manifest_against_disk(
        manifest(record(), record("nba/game-other.json")), tmp_path)
    assert receipt["archived_event_count"] == 0
    assert receipt["unaccounted_events"] == 1


def test_cli_reports_audit_needed_for_valid_json(tmp_path):
    import json
    from v17.evidence.cross_sport_data_inventory import main
    source = tmp_path / "input.json"
    source.write_text(json.dumps([all_positive().model_dump(mode="json")]))
    out = tmp_path / "report.json"
    markdown = tmp_path / "report.md"
    assert main(["--input-json", str(source), "--out-json", str(out), "--out-md", str(markdown)]) == 0
    report = json.loads(out.read_text())
    assert report["summary"]["audit_needed"] == 1
    assert report["summary"]["certified_ready"] == 0
    assert "not independent certification" in markdown.read_text()
