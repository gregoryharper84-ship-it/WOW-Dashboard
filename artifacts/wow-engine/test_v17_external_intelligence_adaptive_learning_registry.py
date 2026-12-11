"""Fail-closed tests for the External Intelligence fit/verify registry."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from v17 import external_intelligence_adaptive_learning_registry as subject


def test_registry_covers_the_december_11_intelligence_table() -> None:
    keys = [row["key"] for row in subject.REGISTRY_LANES]
    assert keys == [
        subject.LANE_NBA_PLAYER_PROPS,
        subject.LANE_NBA_MONEYLINE,
        subject.LANE_NFL_PROPS_AND_MONEYLINE,
        subject.LANE_NHL_PREDICTIONS,
        subject.LANE_OTHER_SPORTS,
        subject.LANE_CAPPER_INTELLIGENCE,
        subject.LANE_INDEPENDENT_RESEARCH,
    ]
    assert subject.CAN_EXECUTE is False
    assert subject.PROBABILITY_PUBLISHABLE is False


def test_offline_nfl_prop_artifacts_integrity_verify() -> None:
    result = subject.verify_known_offline_prop_artifacts()
    nfl = [row for row in result["files"] if row["sport"] == "NFL"]
    assert len(nfl) == 1
    assert nfl[0]["ok"] is True
    assert nfl[0]["verified_rows"] >= 3
    assert result["verified_artifact_rows"] >= 3


def test_corrupt_checksum_fails_closed() -> None:
    path = Path(__file__).resolve().parent / "data" / "wow_nfl_prop_artifacts_v1.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    bad = copy.deepcopy(rows[0])
    bad["artifact_checksum"] = "0" * 64
    verified = subject.verify_offline_prop_artifact_row(bad)
    assert verified["ok"] is False
    assert "ARTIFACT_CHECKSUM_MISMATCH" in verified["blockers"]


def test_publishable_or_executable_artifact_is_rejected() -> None:
    path = Path(__file__).resolve().parent / "data" / "wow_nfl_prop_artifacts_v1.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    bad = copy.deepcopy(rows[0])
    bad["probability_publishable"] = True
    bad["can_execute"] = True
    verified = subject.verify_offline_prop_artifact_row(bad)
    assert "ARTIFACT_PROBABILITY_PUBLISHABLE_FORBIDDEN" in verified["blockers"]
    assert "ARTIFACT_CAN_EXECUTE_FORBIDDEN" in verified["blockers"]



def test_empty_training_code_sha_fails_closed() -> None:
    path = Path(__file__).resolve().parent / "data" / "wow_nfl_prop_artifacts_v1.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    bad = copy.deepcopy(rows[0])
    bad["training_code_sha"] = ""
    verified = subject.verify_offline_prop_artifact_row(bad)
    assert verified["ok"] is False
    assert "ARTIFACT_TRAINING_CODE_SHA_INVALID" in verified["blockers"]


def test_malformed_artifact_file_rows_are_not_silently_discarded(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parent / "data" / "wow_nfl_prop_artifacts_v1.json"
    rows = json.loads(source.read_text(encoding="utf-8"))
    target = tmp_path / "malformed-artifacts.json"
    target.write_text(json.dumps([rows[0], None]), encoding="utf-8")

    result = subject.verify_offline_prop_artifact_file(target)

    assert result["ok"] is False
    assert result["row_count"] == 2
    assert result["verified_rows"] == 1
    assert "ARTIFACT_ROW_SCHEMA_INVALID:1" in result["blockers"]
    assert result["rows"][1]["ok"] is False

def test_build_registry_report_advances_what_existing_evidence_allows() -> None:
    report = subject.build_registry_report()
    assert report["registry_version"] == subject.REGISTRY_VERSION
    assert report["research_update"] == "2026-12-11"
    assert report["can_execute"] is False
    assert report["probability_publishable"] is False
    assert report["automatic_promotion"] is False
    assert report["production_certified_lanes"] == []
    assert len(report["lanes"]) == 7

    by_key = {row["key"]: row for row in report["lanes"]}
    assert by_key[subject.LANE_NFL_PROPS_AND_MONEYLINE]["status"] == (
        subject.STATUS_FITTED_AND_INTEGRITY_VERIFIED
    )
    assert by_key[subject.LANE_NBA_PLAYER_PROPS]["status"] in {
        subject.STATUS_RESEARCH_VERIFIED_HOLD,
        subject.STATUS_FIT_UNVERIFIED,
    }
    assert by_key[subject.LANE_NBA_MONEYLINE]["status"] in {
        subject.STATUS_RESEARCH_VERIFIED_HOLD,
        subject.STATUS_FIT_UNVERIFIED,
    }
    assert by_key[subject.LANE_NHL_PREDICTIONS]["status"] == subject.STATUS_FIT_UNVERIFIED
    assert by_key[subject.LANE_CAPPER_INTELLIGENCE]["status"] == (
        subject.STATUS_ACCESS_VERIFIED_RIGHTS_UNRESOLVED
    )
    assert by_key[subject.LANE_INDEPENDENT_RESEARCH]["status"] == (
        subject.STATUS_RESEARCH_AVAILABLE_NOT_PRODUCTION_CERTIFIED
    )
    assert by_key[subject.LANE_OTHER_SPORTS]["status"] == (
        subject.STATUS_FITTED_AND_INTEGRITY_VERIFIED
    )

    for lane in report["lanes"]:
        assert lane["can_execute"] is False
        assert lane["probability_publishable"] is False
        assert lane["production_certified"] is False


def test_capper_lane_never_grants_probability_authority() -> None:
    lane = subject.assess_capper_intelligence()
    assert lane["evidence"]["direct_probability_weight"] == 0.0
    assert "NO_EXTERNAL_PROBABILITY_PROMOTION" in lane["blockers"]
    assert lane["status"] == subject.STATUS_ACCESS_VERIFIED_RIGHTS_UNRESOLVED


def test_write_research_update_receipt(tmp_path: Path) -> None:
    target = tmp_path / "receipt.json"
    report = subject.build_registry_report()
    written = subject.write_research_update_receipt(report, path=target)
    assert written == target
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert loaded["receipt_sha256"] == report["receipt_sha256"]
    assert loaded["research_update"] == "2026-12-11"


def test_main_json_exit_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert subject.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["registry_version"] == subject.REGISTRY_VERSION
