from __future__ import annotations

import os
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import errors


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "20261207_nba_candidate_corpus_manifest_binding.sql"
ROLLBACK = ROOT / "migrations" / "20261207_nba_candidate_corpus_manifest_binding_rollback.sql"
ARTIFACT_TABLE = "public.wow_basketball_team_event_model_artifacts"
CALIBRATOR_TABLE = "public.wow_basketball_team_event_calibrators"
MANIFEST_COLUMN = "ordered_corpus_manifest_sha256"
TRIGGER_NAME = "wow_basketball_artifact_corpus_binding_guard"
FUNCTION_NAME = "public.wow_basketball_artifact_corpus_binding_guard()"


def _column_exists(cur, column: str) -> bool:
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'wow_basketball_team_event_model_artifacts'
               AND column_name = %s
        )
        """,
        (column,),
    )
    return bool(cur.fetchone()[0])


def _insert_artifact(
    cur,
    artifact_id: str,
    *,
    calibrator_id: str | None = None,
    manifest: str | None = None,
    checksum: str = "a" * 64,
) -> None:
    cur.execute(
        f"""
        INSERT INTO {ARTIFACT_TABLE} (
            artifact_id, sport, model_family, model_artifact_version,
            feature_schema_version, artifact_format, artifact_payload,
            artifact_checksum, training_row_count, train_start_date,
            train_end_date, holdout_row_count, calibrator_id, {MANIFEST_COLUMN}
        )
        VALUES (
            %s, 'NBA', 'NBA_TEAM_EVENT_LOGISTIC', 'NBA_V1',
            'NBA_TEAM_EVENT_V1', 'WOW_BASKETBALL_LOGISTIC_JSON_V1',
            '{{"training_dataset_hash":"c"}}'::jsonb, %s, 700,
            '2023-10-01', '2025-04-01', 100, %s, %s
        )
        """,
        (artifact_id, checksum, calibrator_id, manifest),
    )


def test_candidate_binding_migration_and_guarded_rollback_on_real_postgres():
    dsn = os.getenv("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("WOW_TEST_POSTGRES_DSN is required for the disposable PostgreSQL contract")
    if os.getenv("WOW_TEST_POSTGRES_DISPOSABLE") != "1":
        pytest.fail("WOW_TEST_POSTGRES_DISPOSABLE=1 is required; refusing a non-disposable database")
    if os.getenv("WOW_CAN_EXECUTE", "").lower() != "false":
        pytest.fail("WOW_CAN_EXECUTE=false is required")
    if os.getenv("WOW_DRY_RUN_ONLY", "").lower() != "true":
        pytest.fail("WOW_DRY_RUN_ONLY=true is required")
    assert MIGRATION.is_file() and ROLLBACK.is_file()

    migration_sql = MIGRATION.read_text(encoding="utf-8")
    rollback_sql = ROLLBACK.read_text(encoding="utf-8")
    conn = psycopg.connect(dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP TABLE IF EXISTS {ARTIFACT_TABLE} CASCADE")
            cur.execute(f"DROP TABLE IF EXISTS {CALIBRATOR_TABLE} CASCADE")
            cur.execute(f"DROP FUNCTION IF EXISTS {FUNCTION_NAME} CASCADE")
            cur.execute(
                """
                DO $roles$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                        CREATE ROLE anon NOLOGIN;
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                        CREATE ROLE authenticated NOLOGIN;
                    END IF;
                END;
                $roles$;
                """
            )
            cur.execute(
                f"""
                CREATE TABLE {CALIBRATOR_TABLE} (
                    calibrator_id uuid PRIMARY KEY,
                    sport text NOT NULL,
                    model_artifact_version text NOT NULL
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE {ARTIFACT_TABLE} (
                    artifact_id uuid PRIMARY KEY,
                    sport text NOT NULL,
                    model_family text NOT NULL,
                    model_artifact_version text NOT NULL,
                    feature_schema_version text NOT NULL,
                    artifact_format text NOT NULL,
                    artifact_payload jsonb NOT NULL,
                    artifact_checksum text NOT NULL,
                    training_row_count integer NOT NULL,
                    train_start_date date NOT NULL,
                    train_end_date date NOT NULL,
                    holdout_row_count integer NOT NULL,
                    holdout_brier double precision,
                    holdout_log_loss double precision,
                    holdout_accuracy double precision,
                    active boolean NOT NULL DEFAULT false,
                    promoted boolean NOT NULL DEFAULT false,
                    certified_at timestamptz,
                    created_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )

            # Apply twice to prove ADD COLUMN / constraint / trigger setup is idempotent.
            cur.execute(migration_sql, prepare=False)
            cur.execute(migration_sql)
            assert _column_exists(cur, "calibrator_id")
            assert _column_exists(cur, MANIFEST_COLUMN)
            cur.execute(
                "SELECT prosecdef FROM pg_proc WHERE oid=to_regprocedure(%s)",
                (FUNCTION_NAME,),
            )
            # Trigger guard needs no privilege elevation; it only compares OLD/NEW.
            assert cur.fetchone()[0] is False

            calibrator_a = "11111111-1111-4111-8111-111111111111"
            calibrator_b = "22222222-2222-4222-8222-222222222222"
            artifact_id = "33333333-3333-4333-8333-333333333333"
            calibrator_wrong_sport = "33333333-3333-4333-8333-333333333333"
            calibrator_wrong_version = "44444444-4444-4444-8444-444444444444"
            cur.execute(
                f"""
                INSERT INTO {CALIBRATOR_TABLE}
                    (calibrator_id, sport, model_artifact_version)
                VALUES
                    (%s, 'NBA', 'NBA_V1'),
                    (%s, 'NBA', 'NBA_V2'),
                    (%s, 'WNBA', 'NBA_V1')
                """,
                (calibrator_a, calibrator_wrong_version, calibrator_wrong_sport),
            )
            # NULL binding columns are deliberate; first binding is permitted.
            _insert_artifact(cur, artifact_id)
            digest_a = "a" * 64
            digest_b = "b" * 64
            cur.execute(
                f"UPDATE {ARTIFACT_TABLE} SET calibrator_id=%s, {MANIFEST_COLUMN}=%s WHERE artifact_id=%s",
                (calibrator_a, digest_a, artifact_id),
            )
            cur.execute(
                f"SELECT calibrator_id::text, {MANIFEST_COLUMN} FROM {ARTIFACT_TABLE} WHERE artifact_id=%s",
                (artifact_id,),
            )
            assert cur.fetchone() == (calibrator_a, digest_a)

            # The original training snapshot and model identity cannot be rewritten.
            with pytest.raises(errors.RaiseException, match="BASKETBALL_ARTIFACT_IDENTITY_IMMUTABLE"):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET artifact_payload=%s::jsonb WHERE artifact_id=%s",
                    ('{"tampered":true}', artifact_id),
                )
            with pytest.raises(errors.RaiseException, match="BASKETBALL_ARTIFACT_IDENTITY_IMMUTABLE"):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET artifact_checksum=%s WHERE artifact_id=%s",
                    ("f" * 64, artifact_id),
                )
            with pytest.raises(errors.RaiseException, match="BASKETBALL_ARTIFACT_IDENTITY_IMMUTABLE"):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET training_row_count=999 WHERE artifact_id=%s",
                    (artifact_id,),
                )

            # The storage boundary rejects malformed digest values.
            with pytest.raises(errors.CheckViolation):
                _insert_artifact(
                    cur,
                    "44444444-4444-4444-8444-444444444444",
                    manifest="A" * 64,
                )

            # Composite FK rejects a real calibrator from the wrong artifact version.
            with pytest.raises(errors.ForeignKeyViolation):
                _insert_artifact(
                    cur,
                    "55555555-5555-4555-8555-555555555555",
                    calibrator_id=calibrator_wrong_version,
                )

            # It also rejects a calibrator from a different sport with the same version.
            with pytest.raises(errors.ForeignKeyViolation):
                _insert_artifact(
                    cur,
                    "66666666-6666-4666-8666-666666666666",
                    calibrator_id=calibrator_wrong_sport,
                )

            # Once bound, neither corpus nor calibrator identity can be repointed.
            with pytest.raises(errors.RaiseException, match="BASKETBALL_ARTIFACT_CORPUS_MANIFEST_IMMUTABLE"):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET {MANIFEST_COLUMN}=%s WHERE artifact_id=%s",
                    (digest_b, artifact_id),
                )
            with pytest.raises(errors.RaiseException, match="BASKETBALL_ARTIFACT_CALIBRATOR_BINDING_IMMUTABLE"):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET calibrator_id=%s WHERE artifact_id=%s",
                    (calibrator_b, artifact_id),
                )

            # Rollback must refuse while any candidate still depends on the binding.
            with pytest.raises(errors.RaiseException, match="BASKETBALL_ARTIFACT_CORPUS_BINDING_ROLLBACK_REFUSED"):
                cur.execute(rollback_sql, prepare=False)
            conn.rollback()
            assert _column_exists(cur, "calibrator_id")
            assert _column_exists(cur, MANIFEST_COLUMN)

            # After the disposable candidate is removed, rollback is complete and
            # removes both columns, constraints, trigger and function.
            cur.execute(f"DELETE FROM {ARTIFACT_TABLE} WHERE artifact_id=%s", (artifact_id,))
            cur.execute(rollback_sql)
            assert not _column_exists(cur, "calibrator_id")
            assert not _column_exists(cur, MANIFEST_COLUMN)
            cur.execute(
                "SELECT count(*) FROM pg_trigger WHERE tgrelid=%s::regclass AND tgname=%s",
                (ARTIFACT_TABLE, TRIGGER_NAME),
            )
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT to_regprocedure(%s)", (FUNCTION_NAME,))
            assert cur.fetchone()[0] is None
            cur.execute(
                """
                SELECT count(*) FROM pg_constraint
                 WHERE conrelid = %s::regclass
                   AND conname IN (
                     'wow_basketball_artifact_calibrator_fk',
                     'wow_basketball_artifact_calibrator_identity_fk',
                     'wow_basketball_artifact_corpus_manifest_format'
                   )
                """,
                (ARTIFACT_TABLE,),
            )
            assert cur.fetchone()[0] == 0
            cur.execute(
                "SELECT to_regclass('public.wow_basketball_calibrator_binding_identity_uq')"
            )
            assert cur.fetchone()[0] is None
    finally:
        # This test is permitted only against an explicitly disposable CI database.
        # Closing the connection rolls back any still-open failed migration transaction.
        conn.close()


def test_new_fit_persist_bind_readback_uses_disposable_postgres_write_fences():
    """CI entrypoint: persist-time bind of a newly inserted candidate on real Postgres."""
    from tests.test_v17_shared_basketball_artifact_binding_postgres import (
        run_failed_bind_postgres_cannot_score,
        run_new_fit_postgres_persist_bind_readback,
    )

    run_new_fit_postgres_persist_bind_readback()
    run_failed_bind_postgres_cannot_score()
