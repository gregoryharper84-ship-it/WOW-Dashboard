"""Real Postgres proof for the NCAAF atomic candidate persistence RPC.

Starts a throwaway local PostgreSQL with ``pgserver`` (bundled binaries), applies
``ncaaf_fitted_model_registry.sql``, the calibrator table from
``ncaaf_runtime_contract.sql``, and the unapplied migration
``migrations/20261220_ncaaf_atomic_candidate_persist_rpc.sql``. The server and
its temporary data directory are removed after the module finishes.

Run with: ``pip install -r requirements-test.txt``. ``pgserver`` is a test-only
dependency and is not part of the production ``requirements.txt``.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

import pgserver
import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_SQL = (ROOT / "ncaaf_fitted_model_registry.sql").read_text()
RUNTIME_SQL = (ROOT / "ncaaf_runtime_contract.sql").read_text()
MIGRATION_SQL = (
    ROOT / "migrations" / "20261220_ncaaf_atomic_candidate_persist_rpc.sql"
).read_text()
RPC = "public.wow_ncaaf_persist_candidate_artifacts"
MODELS = "public.wow_ncaaf_fitted_model_artifacts"
CALIBRATORS = "public.wow_ncaaf_calibrator_artifacts"


def _calibrator_table_sql() -> str:
    match = re.search(
        r"create table if not exists public\.wow_ncaaf_calibrator_artifacts \(.*?\n\);",
        RUNTIME_SQL,
        re.S,
    )
    assert match, "calibrator table DDL not found in ncaaf_runtime_contract.sql"
    return match.group(0)


@pytest.fixture(scope="module")
def db():
    base = Path(tempfile.mkdtemp(prefix="wow_ncaaf_pg_")) / "data"
    server = pgserver.get_server(str(base), cleanup_mode="delete")
    try:
        with psycopg.connect(server.get_uri(), autocommit=True) as conn:
            for role in ("anon", "authenticated", "service_role"):
                conn.execute(
                    f"do $$ begin if not exists (select 1 from pg_roles "
                    f"where rolname='{role}') then create role {role}; end if; end $$;"
                )
            conn.execute(REGISTRY_SQL)
            conn.execute(_calibrator_table_sql())
            conn.execute(MIGRATION_SQL)
            yield conn
    finally:
        server.cleanup()
        shutil.rmtree(base.parent, ignore_errors=True)


@pytest.fixture(autouse=True)
def _empty_registry(db):
    db.execute(f"truncate table {CALIBRATORS}, {MODELS}")
    yield


def _model_row(
    version: str = "V1",
    *,
    checksum: str | None = None,
    payload: dict | None = None,
    training_seasons: list[int] | None = None,
) -> dict:
    return {
        "provider_identity": "WOW_NCAAF_FITTED_MODEL_V1",
        "model_family": "NCAAF_LOGISTIC_V1",
        "model_artifact_version": version,
        "feature_schema_version": "NCAAF_FEATURES_V1",
        "feature_transform_version": "NCAAF_FEATURE_TRANSFORM_V1",
        "specialist_version": "wow-llp-ncaaf-trust-layer",
        "certification_id": "CALLER_SUPPLIED_CERT",
        "lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "training_dataset_hash": "a" * 64,
        "training_code_sha": "abcdef1234567890",
        "artifact_checksum": checksum if checksum is not None else f"chk-{version}",
        "artifact_format": "STANDARDIZED_LOGISTIC_JSON_V1",
        "artifact_payload": payload if payload is not None else {"coef": [1, 2]},
        "training_rows": 300,
        "training_seasons": training_seasons if training_seasons is not None else [2022, 2023],
        "validation_start_date": "2024-01-01",
        "validation_end_date": "2024-02-01",
        "validation_metrics": {"brier": 0.2},
        "calibration_method": "EMPIRICAL_WILSON_BINS_V1",
        "calibrator_version": f"CAL-{version}",
        "calibration_training_n": 60,
        "promoted": True,
        "active": True,
        "probability_publishable": True,
        "can_execute": True,
    }


def _calibrator_row(
    version: str = "V1",
    *,
    payload: dict | None = None,
    training_n: int = 60,
) -> dict:
    return {
        "calibrator_version": f"CAL-{version}",
        "model_artifact_version": version,
        "calibration_method": "EMPIRICAL_WILSON_BINS_V1",
        "training_n": training_n,
        "calibration_start_date": "2024-01-01",
        "calibration_end_date": "2024-02-01",
        "payload": payload if payload is not None else {"bins": [0.5]},
        "metrics": {"gap": 0.01},
        "calibration_health_status": "PASS",
        "active": True,
        "probability_publishable": True,
        "can_execute": True,
    }


def _call(db, model_row: dict, calibrator_row: dict) -> dict:
    return db.execute(
        f"select {RPC}(%s::jsonb, %s::jsonb)",
        (json.dumps(model_row), json.dumps(calibrator_row)),
    ).fetchone()[0]


def _persist(db, version: str = "V1") -> dict:
    response = _call(db, _model_row(version), _calibrator_row(version))
    assert response["ok"] is True, response
    return response


def test_persist_forces_candidate_flags_and_ignores_caller_approval_labels(db):
    response = _call(db, _model_row(), _calibrator_row())
    assert response == {
        "ok": True,
        "code": "NCAAF_CANDIDATE_ARTIFACTS_PERSISTED",
        "model_artifact_version": "V1",
        "calibrator_version": "CAL-V1",
        "can_execute": False,
    }

    model = db.execute(
        f"select promoted, active, probability_publishable, can_execute, "
        f"lifecycle_state, certification_id, training_seasons from {MODELS} "
        f"where model_artifact_version = 'V1'"
    ).fetchone()
    assert model == (False, False, False, False, "CANDIDATE", "UNSET_CANDIDATE", [2022, 2023])

    calibrator = db.execute(
        f"select calibration_health_status, active, probability_publishable, can_execute "
        f"from {CALIBRATORS} where calibrator_version = 'CAL-V1'"
    ).fetchone()
    assert calibrator == ("BLOCKED", False, False, False)


def test_identical_retry_is_idempotent(db):
    first = _persist(db)
    model_before = db.execute(
        f"select artifact_id from {MODELS} where model_artifact_version = 'V1'"
    ).fetchone()[0]
    calibrator_before = db.execute(
        f"select calibrator_id from {CALIBRATORS} where calibrator_version = 'CAL-V1'"
    ).fetchone()[0]

    second = _persist(db)

    assert second == first
    assert db.execute(
        f"select artifact_id from {MODELS} where model_artifact_version = 'V1'"
    ).fetchall() == [(model_before,)]
    assert db.execute(
        f"select calibrator_id from {CALIBRATORS} where calibrator_version = 'CAL-V1'"
    ).fetchall() == [(calibrator_before,)]


def test_same_version_model_conflict_is_rejected_without_overwrite(db):
    _persist(db)

    response = _call(db, _model_row(payload={"coef": [9, 9]}), _calibrator_row())

    assert response["ok"] is False
    assert response["code"] == "NCAAF_CANDIDATE_ARTIFACT_PERSIST_FAILED"
    assert "NCAAF_PERSIST_MODEL_VERSION_CONFLICT" in response["detail"]
    assert db.execute(
        f"select artifact_checksum, artifact_payload from {MODELS} "
        f"where model_artifact_version = 'V1'"
    ).fetchone() == ("chk-V1", {"coef": [1, 2]})


def test_same_version_calibrator_conflict_is_rejected_without_overwrite(db):
    _persist(db)

    response = _call(db, _model_row(), _calibrator_row(payload={"bins": [0.9]}))

    assert response["ok"] is False
    assert response["code"] == "NCAAF_CANDIDATE_ARTIFACT_PERSIST_FAILED"
    assert "NCAAF_PERSIST_CALIBRATOR_VERSION_CONFLICT" in response["detail"]
    assert db.execute(
        f"select payload from {CALIBRATORS} where calibrator_version = 'CAL-V1'"
    ).fetchone() == ({"bins": [0.5]},)


def test_invalid_calibrator_rolls_back_model_insert(db):
    response = _call(
        db,
        _model_row("V2"),
        _calibrator_row("V2", training_n=0),
    )

    assert response["ok"] is False
    assert response["code"] == "NCAAF_CANDIDATE_ARTIFACT_PERSIST_FAILED"
    assert db.execute(
        f"select count(*) from {MODELS} where model_artifact_version = 'V2'"
    ).fetchone()[0] == 0
    assert db.execute(
        f"select count(*) from {CALIBRATORS} where calibrator_version = 'CAL-V2'"
    ).fetchone()[0] == 0


def test_empty_training_seasons_rolls_back_model_insert(db):
    response = _call(
        db,
        _model_row("V3", training_seasons=[]),
        _calibrator_row("V3"),
    )

    assert response["ok"] is False
    assert response["code"] == "NCAAF_CANDIDATE_ARTIFACT_PERSIST_FAILED"
    assert db.execute(
        f"select count(*) from {MODELS} where model_artifact_version = 'V3'"
    ).fetchone()[0] == 0
    assert db.execute(
        f"select count(*) from {CALIBRATORS} where calibrator_version = 'CAL-V3'"
    ).fetchone()[0] == 0
