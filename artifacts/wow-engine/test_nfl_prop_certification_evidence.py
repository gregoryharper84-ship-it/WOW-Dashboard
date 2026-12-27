import hashlib
import importlib.util
import json
from pathlib import Path

from v17.prop_capability_manifest import SUPPORTED_HOLD_ONLY, prop_capability

ROOT = Path(__file__).resolve().parent
EXPECTED = {"PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "ANYTIME_TD"}
SPECIALIST = "wow.nfl-player-prop-probability-expert"
BLOCKER = "NFL_PROP_PROSPECTIVE_NOT_PUBLISHABLE"


def _artifacts():
    return json.loads((ROOT / "data/wow_nfl_prop_artifacts_v1.json").read_text(encoding="utf-8"))


def _load_generator():
    spec = importlib.util.spec_from_file_location(
        "generate_nfl_prop_activation",
        ROOT / "scripts/generate_nfl_prop_activation.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_all_exact_routes_have_passed_frozen_certification_evidence():
    rows = _artifacts()
    assert {r["stat_type"] for r in rows} == EXPECTED
    for row in rows:
        m = row["validation_metrics"]
        assert row["certification_eligible"] is True
        assert row["lifecycle_state"] == "PROSPECTIVE_CERTIFIED"
        assert row["promoted"] is True and row["active"] is True
        assert m["validation_status"] == "PASS" and m["blockers"] == []
        assert m["holdout_season"] == 2025 and m["whole_week_chronological_split"] is True
        assert m["holdout_rows"] >= 300 and m["calibration_rows"] >= 300 and m["train_rows"] >= 1000
        assert m["holdout_ood_rate_z_gt_6"] <= 0.08
        assert row["source_license_id"] == "CC-BY-4.0"
        assert row["can_execute"] is False and row["probability_publishable"] is False
        blob = json.dumps(row["artifact_payload"], sort_keys=True, separators=(",", ":"), default=str)
        assert hashlib.sha256(blob.encode()).hexdigest() == row["artifact_checksum"]
        if row["stat_type"] == "ANYTIME_TD":
            assert m["brier_ratio_vs_naive"] <= 1.03
        else:
            assert m["mae_ratio_vs_naive"] <= 1.03


def test_manifest_declares_only_validated_exact_routes_as_nfl_prospective_hold():
    for stat in EXPECTED:
        lane = prop_capability("NFL", stat)
        assert lane.lane_status == SUPPORTED_HOLD_ONLY
        assert lane.route_active is True
        assert lane.publication_allowed is False
        assert lane.declared_skill_status == "PROSPECTIVE_CERTIFIED"
        assert lane.blocker == BLOCKER
        assert lane.controlling_specialist == SPECIALIST
        assert lane.certified_line_support_source == "wow_prop_fitted_model_artifacts"
        assert lane.can_execute is False
    unsupported = prop_capability("NFL", "TACKLES")
    assert unsupported.route_active is False and unsupported.publication_allowed is False


def test_activation_migration_is_exact_and_fail_closed():
    sql = (ROOT / "migrations/20260920_nfl_direct_prop_governed_activation.sql").read_text(encoding="utf-8")
    for stat in EXPECTED:
        assert stat in sql
    assert SPECIALIST in sql
    assert "PROSPECTIVE_CERTIFIED" in sql
    compact = sql.replace(" ", "")
    assert "probability_publishable=false" in compact and "can_execute=false" in compact
    assert "MODEL_UNAVAILABLE" in sql


def test_activation_generator_cannot_regenerate_production_publication():
    generator = _load_generator()
    by_stat = generator._validated_artifacts()
    assert set(by_stat) == EXPECTED
    migration_path = ROOT / "migrations/20260920_nfl_direct_prop_governed_activation.sql"
    migration = generator._migration(by_stat)
    assert migration == migration_path.read_text(encoding="utf-8")
    assert "lifecycle_state='PROSPECTIVE_CERTIFIED'" in migration
    compact = migration.replace(" ", "")
    assert "probability_publishable=false" in compact and "can_execute=false" in compact
    # The generator writes only the migration. It must not carry or rewrite
    # legacy manifest/test publication scaffolding.
    for removed in ("_patch_manifest", "_write_test", "TEST_SOURCE", "MANIFEST_LANE_ROWS"):
        assert not hasattr(generator, removed)


def test_activation_generator_accepts_trainer_candidate_but_never_publishable_rows():
    generator = _load_generator()
    row = generator._validated_artifacts()["PASSING_YARDS"]
    trainer_shaped = {**row, "lifecycle_state": "CANDIDATE", "promoted": False, "active": False}
    assert generator._artifact_row_blockers("PASSING_YARDS", trainer_shaped) == []
    publishable = {**row, "probability_publishable": True}
    assert "probability_not_publishable" in generator._artifact_row_blockers("PASSING_YARDS", publishable)
    executable = {**row, "can_execute": True}
    assert "can_execute_false" in generator._artifact_row_blockers("PASSING_YARDS", executable)
    legacy = {**row, "lifecycle_state": "CERTIFIED" + "_PRODUCTION"}
    assert "lifecycle_state_not_publishable" in generator._artifact_row_blockers("PASSING_YARDS", legacy)
    assert generator._artifact_row_blockers("PASSING_YARDS", row) == []
