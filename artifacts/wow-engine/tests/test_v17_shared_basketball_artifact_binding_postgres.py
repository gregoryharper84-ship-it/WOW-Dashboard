"""Disposable PostgreSQL proof for persist-time NBA artifact binding.

Uses only an explicitly local disposable database. Production registry rows are
never read or written. A newly inserted candidate must survive real insert,
one-way bind, and independent SQL readback under the existing write fences.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.types.json import Jsonb  # noqa: E402

import basketball_specialist_pipeline as pipeline
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS
from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn
from tests.test_nba_w3std_model_link_e2e import _feature_rows, _season
from v17.basketball_shared_artifact_binding import (
    evaluate_artifact_runtime_readiness,
    read_candidate_certification_receipt,
)
from v17.nba_candidate_binding_producer import build_candidate_binding_payload
from v17.nba_candidate_forward_shadow import (
    NBACandidateForwardShadowError,
    _require_candidate_binding,
)
from v17.nba_team_event_certification_replay import (
    load_governed_corpus,
    ordered_corpus_manifest_sha256,
)

@contextmanager
def _pinned_w3std_regime():
    """The seeded corpus and replay manifest use the W3STD window."""
    original = pipeline.FIT_CORPUS_REGIMES
    pipeline.FIT_CORPUS_REGIMES = {"NBA": NBA_STD_LAST3_SEASONS}
    try:
        yield
    finally:
        pipeline.FIT_CORPUS_REGIMES = original


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = (
    ROOT / "migrations" / "20260915_harden_immutable_mutation_trigger_search_path.sql",
    ROOT / "migrations" / "20260913_basketball_team_event_specialists.sql",
    ROOT / "migrations" / "20260921_create_team_event_specialist_certifications.sql",
    ROOT / "migrations" / "20261007_basketball_calibration_artifact_evidence.sql",
    ROOT / "migrations" / "20261111_basketball_training_games_scheduled_start.sql",
    ROOT / "migrations" / "20261207_nba_candidate_corpus_manifest_binding.sql",
)
ARTIFACT_TABLE = "public.wow_basketball_team_event_model_artifacts"
CALIBRATOR_TABLE = "public.wow_basketball_team_event_calibrators"
OLD_ARTIFACT_ID = "5dd36485-a6df-4ca4-ad65-9b7c973a8443"
OLD_VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261220T174334Z"
OLD_CHECKSUM = "1d54692b3a01ed92913ed168dd19ea01d4ff35594b07a7fe7b5c6d2bd853e199"
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
_CHECKSUM_FIELDS = (
    "sport",
    "model_family",
    "model_artifact_version",
    "feature_schema_version",
    "feature_names",
    "intercept",
    "coefficients",
    "means",
    "scales",
)


def _require_dsn() -> str:
    dsn = os.getenv("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("WOW_TEST_POSTGRES_DSN is required for the disposable PostgreSQL contract")
    if os.getenv("WOW_CAN_EXECUTE", "").lower() != "false":
        pytest.fail("WOW_CAN_EXECUTE=false is required")
    if os.getenv("WOW_DRY_RUN_ONLY", "").lower() != "true":
        pytest.fail("WOW_DRY_RUN_ONLY=true is required")
    return require_disposable_local_postgres_dsn(dsn)


def _ident(name: str) -> str:
    token = str(name or "").strip()
    if not _IDENT.fullmatch(token):
        raise ValueError("POSTGRES_ADAPTER_IDENTIFIER_INVALID:" + token)
    return token


def _adapt(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_adapt(item) for item in value]
    if isinstance(value, list):
        return [_adapt(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _adapt(item) for key, item in value.items()}
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def _sql_value(value: Any) -> Any:
    adapted = _adapt(value)
    if isinstance(adapted, (dict, list)):
        return Jsonb(adapted)
    return adapted


class _PostgresTableClient:
    """Minimal PostgREST-shaped client over a disposable PostgreSQL connection."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn

    def table(self, name: str) -> "_PostgresQuery":
        return _PostgresQuery(self.conn, name)


class _PostgresQuery:
    def __init__(self, conn: Any, table_name: str) -> None:
        self.conn = conn
        self.table_name = _ident(table_name)
        self._fields = "*"
        self._filters: list[tuple[str, Any]] = []
        self._orders: list[tuple[str, bool]] = []
        self._limit: int | None = None
        self._range: tuple[int, int] | None = None
        self._insert: dict[str, Any] | None = None
        self._update: dict[str, Any] | None = None

    def select(self, fields: str = "*", **_kwargs: Any) -> "_PostgresQuery":
        self._fields = fields
        return self

    def eq(self, field: str, value: Any) -> "_PostgresQuery":
        self._filters.append((_ident(field), value))
        return self

    def order(self, field: str, desc: bool = False) -> "_PostgresQuery":
        self._orders.append((_ident(field), bool(desc)))
        return self

    def limit(self, count: int) -> "_PostgresQuery":
        self._limit = int(count)
        return self

    def range(self, start: int, end: int) -> "_PostgresQuery":
        self._range = (int(start), int(end))
        return self

    def insert(self, values: dict[str, Any]) -> "_PostgresQuery":
        self._insert = dict(values)
        return self

    def update(self, values: dict[str, Any]) -> "_PostgresQuery":
        self._update = dict(values)
        return self

    def execute(self) -> SimpleNamespace:
        table = f"public.{self.table_name}"
        if self._insert is not None:
            columns = [_ident(key) for key in self._insert]
            placeholders = ", ".join(["%s"] * len(columns))
            sql = (
                f"INSERT INTO {table} ({', '.join(columns)}) "
                f"VALUES ({placeholders}) RETURNING *"
            )
            with self.conn.cursor() as cur:
                cur.execute(sql, [_sql_value(self._insert[key]) for key in self._insert])
                rows = [_jsonable(dict(row)) for row in cur.fetchall()]
            return SimpleNamespace(data=rows)

        where_sql, params = self._where()
        if self._update is not None:
            assignments = []
            update_params: list[Any] = []
            for key, value in self._update.items():
                assignments.append(f"{_ident(key)}=%s")
                update_params.append(_sql_value(value))
            sql = f"UPDATE {table} SET {', '.join(assignments)}{where_sql} RETURNING *"
            with self.conn.cursor() as cur:
                cur.execute(sql, [*update_params, *params])
                rows = [_jsonable(dict(row)) for row in cur.fetchall()]
            return SimpleNamespace(data=rows)

        sql = f"SELECT {self._select_sql()} FROM {table}{where_sql}{self._order_sql()}{self._limit_sql()}"
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_jsonable(dict(row)) for row in cur.fetchall()]
        return SimpleNamespace(data=rows)

    def _select_sql(self) -> str:
        if self._fields.strip() == "*":
            return "*"
        return ", ".join(_ident(part.strip()) for part in self._fields.split(",") if part.strip())

    def _where(self) -> tuple[str, list[Any]]:
        if not self._filters:
            return "", []
        clauses = [f"{field}=%s" for field, _value in self._filters]
        return " WHERE " + " AND ".join(clauses), [value for _field, value in self._filters]

    def _order_sql(self) -> str:
        if not self._orders:
            return ""
        parts = [f"{field} {'DESC' if desc else 'ASC'}" for field, desc in self._orders]
        return " ORDER BY " + ", ".join(parts)

    def _limit_sql(self) -> str:
        if self._range is not None:
            start, end = self._range
            return f" OFFSET {start} LIMIT {end - start + 1}"
        if self._limit is not None:
            return f" LIMIT {self._limit}"
        return ""


def _connect():
    from psycopg.rows import dict_row

    conn = psycopg.connect(_require_dsn(), autocommit=True, row_factory=dict_row)
    return conn


def _ensure_roles(conn: Any) -> None:
    with conn.cursor() as cur:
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
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
                    CREATE ROLE service_role NOLOGIN;
                END IF;
            END;
            $roles$;
            """
        )


def _reset_schema(conn: Any) -> None:
    _ensure_roles(conn)
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS public.wow_nba_pregame_feature_rows CASCADE")
        cur.execute("DROP TABLE IF EXISTS public.wow_wnba_pregame_feature_rows CASCADE")
        cur.execute("DROP TABLE IF EXISTS public.wow_nba_training_games CASCADE")
        cur.execute("DROP TABLE IF EXISTS public.wow_wnba_training_games CASCADE")
        cur.execute(f"DROP TABLE IF EXISTS {ARTIFACT_TABLE} CASCADE")
        cur.execute(f"DROP TABLE IF EXISTS {CALIBRATOR_TABLE} CASCADE")
        cur.execute("DROP TABLE IF EXISTS public.wow_basketball_team_event_certification CASCADE")
        cur.execute("DROP TABLE IF EXISTS public.wow_team_event_specialist_certifications CASCADE")
        cur.execute("DROP FUNCTION IF EXISTS public.wow_basketball_artifact_corpus_binding_guard() CASCADE")
        cur.execute("DROP FUNCTION IF EXISTS public.wow_basketball_calibrator_artifact_digest() CASCADE")
        for path in MIGRATIONS:
            assert path.is_file(), path
            cur.execute(path.read_text(encoding="utf-8"), prepare=False)


def _seed_corpus(conn: Any, *, missing_start: bool = False) -> None:
    games = [row for season in (2023, 2024, 2025, 2026) for row in _season(season)]
    if missing_start:
        games[-1] = {**games[-1], "scheduled_start_utc": None}
    features = _feature_rows(games)
    with conn.cursor() as cur:
        for row in games:
            cur.execute(
                """
                INSERT INTO public.wow_nba_training_games (
                    game_id, season, game_date, status, home_team_id, away_team_id,
                    home_score, away_score, home_win, source_provider, source_endpoint,
                    source_retrieved_at, source_payload_sha256, settled, scheduled_start_utc
                ) VALUES (
                    %s, %s, %s, 'final', %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s
                )
                """,
                (
                    row["game_id"],
                    row["season"],
                    row["game_date"],
                    row["home_team_id"],
                    row["away_team_id"],
                    row["home_score"],
                    row["away_score"],
                    row["home_win"],
                    row["source_provider"],
                    row["source_endpoint"],
                    row["source_retrieved_at"],
                    row["source_payload_sha256"],
                    row["scheduled_start_utc"],
                ),
            )
        for row in features:
            cur.execute(
                """
                INSERT INTO public.wow_nba_pregame_feature_rows (
                    game_id, as_of, feature_schema_version, home_games_prior,
                    away_games_prior, feature_payload, feature_payload_sha256
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    row["game_id"],
                    row["as_of"],
                    row["feature_schema_version"],
                    row["home_games_prior"],
                    row["away_games_prior"],
                    Jsonb(row["feature_payload"]),
                    row["feature_payload_sha256"],
                ),
            )


def _seed_old_unbound_artifact(conn: Any) -> dict[str, Any]:
    payload = {"model_artifact_version": OLD_VERSION, "note": "historical-unbound-sentinel"}
    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO {ARTIFACT_TABLE} (
                artifact_id, sport, model_family, model_artifact_version,
                feature_schema_version, artifact_format, artifact_payload,
                artifact_checksum, training_row_count, train_start_date,
                train_end_date, holdout_row_count, promoted, active
            ) VALUES (
                %s, 'NBA', %s, %s, 'NBA_TEAM_EVENT_V1',
                'WOW_BASKETBALL_LOGISTIC_JSON_V1', %s, %s, 700,
                '2024-11-01', '2026-04-01', 100, false, false
            )
            RETURNING artifact_id::text, sport, model_artifact_version,
                      artifact_checksum, calibrator_id, ordered_corpus_manifest_sha256,
                      promoted, active
            """,
            (
                OLD_ARTIFACT_ID,
                pipeline.MODEL_FAMILY,
                OLD_VERSION,
                Jsonb(payload),
                OLD_CHECKSUM,
            ),
        )
        return _jsonable(dict(cur.fetchone()))


def _independent_artifact(conn: Any, version: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT artifact_id::text AS artifact_id, sport, model_artifact_version,
                   artifact_checksum, calibrator_id::text AS calibrator_id,
                   ordered_corpus_manifest_sha256, artifact_payload, promoted, active
              FROM {ARTIFACT_TABLE}
             WHERE sport='NBA' AND model_artifact_version=%s
            """,
            (version,),
        )
        rows = cur.fetchall()
    assert len(rows) == 1, version
    return _jsonable(dict(rows[0]))


def _recomputed_checksum(row: dict[str, Any]) -> str:
    payload = row["artifact_payload"]
    canonical = {field: payload[field] for field in _CHECKSUM_FIELDS}
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def run_new_fit_postgres_persist_bind_readback() -> None:
    conn = _connect()
    try:
        _reset_schema(conn)
        _seed_corpus(conn)
        old_before = _seed_old_unbound_artifact(conn)
        client = _PostgresTableClient(conn)

        with _pinned_w3std_regime():
            fit = pipeline.fit_and_persist("NBA", client=client, provenance_complete=True)
        version = fit["model_artifact_version"]
        inserted = _independent_artifact(conn, version)
        checksum = _recomputed_checksum(inserted)
        games, features = load_governed_corpus(client, fit_regime=NBA_STD_LAST3_SEASONS)
        manifest = ordered_corpus_manifest_sha256(games, features)

        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT calibrator_id::text AS calibrator_id, model_artifact_version
                  FROM {CALIBRATOR_TABLE}
                 WHERE sport='NBA' AND model_artifact_version=%s
                """,
                (version,),
            )
            calibrators = [_jsonable(dict(row)) for row in cur.fetchall()]

        assert fit["can_execute"] is False
        assert fit["candidate_corpus_binding"]["status"] == "BINDING_PERSISTED"
        assert inserted["artifact_checksum"] == checksum
        assert inserted["calibrator_id"] == calibrators[0]["calibrator_id"]
        assert len(calibrators) == 1
        assert inserted["ordered_corpus_manifest_sha256"] == manifest
        assert inserted["promoted"] is False
        assert inserted["active"] is False
        assert evaluate_artifact_runtime_readiness(inserted)["runtime_ready"] is True

        receipt = read_candidate_certification_receipt(
            client,
            sport="NBA",
            model_artifact_version=version,
            artifact_checksum=checksum,
        )
        assert receipt["receipt_readback"] is True
        assert receipt["binding"]["model_artifact_id"] == inserted["artifact_id"]
        assert receipt["binding"]["artifact_checksum"] == checksum
        assert receipt["binding"]["calibrator_id"] == inserted["calibrator_id"]
        assert receipt["binding"]["ordered_corpus_manifest_sha256"] == manifest
        assert receipt["can_execute"] is False
        assert receipt["probability_publishable"] is False

        with conn.cursor() as cur:
            with pytest.raises(psycopg.errors.RaiseException, match="BASKETBALL_ARTIFACT_IDENTITY_IMMUTABLE"):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET artifact_checksum=%s WHERE artifact_id=%s",
                    ("f" * 64, inserted["artifact_id"]),
                )
            with pytest.raises(
                psycopg.errors.RaiseException,
                match="BASKETBALL_ARTIFACT_CALIBRATOR_BINDING_IMMUTABLE",
            ):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET calibrator_id=%s WHERE artifact_id=%s",
                    (OLD_ARTIFACT_ID, inserted["artifact_id"]),
                )
            with pytest.raises(
                psycopg.errors.RaiseException,
                match="BASKETBALL_ARTIFACT_CORPUS_MANIFEST_IMMUTABLE",
            ):
                cur.execute(
                    f"UPDATE {ARTIFACT_TABLE} SET ordered_corpus_manifest_sha256=%s WHERE artifact_id=%s",
                    ("b" * 64, inserted["artifact_id"]),
                )

        old_after = _independent_artifact(conn, OLD_VERSION)
        assert old_after["artifact_id"] == old_before["artifact_id"]
        assert old_after["artifact_checksum"] == OLD_CHECKSUM
        assert old_after["calibrator_id"] is None
        assert old_after["ordered_corpus_manifest_sha256"] is None
        assert evaluate_artifact_runtime_readiness(old_after)["runtime_ready"] is False
        assert _independent_artifact(conn, version)["calibrator_id"] == inserted["calibrator_id"]
    finally:
        conn.close()


def run_failed_bind_postgres_cannot_score() -> None:
    conn = _connect()
    try:
        _reset_schema(conn)
        _seed_corpus(conn, missing_start=True)
        old_before = copy.deepcopy(_seed_old_unbound_artifact(conn))
        client = _PostgresTableClient(conn)

        with _pinned_w3std_regime():
            fit = pipeline.fit_and_persist("NBA", client=client, provenance_complete=True)
        version = fit["model_artifact_version"]
        saved = _independent_artifact(conn, version)

        assert fit["persisted_status"] == "SHADOW"
        assert fit["candidate_corpus_binding"]["status"] == "HOLD"
        assert fit["candidate_corpus_binding"]["code"] == "CANDIDATE_CORPUS_EVENT_START_MISSING"
        assert saved["calibrator_id"] is None
        assert saved["ordered_corpus_manifest_sha256"] is None
        assert saved["promoted"] is False
        assert saved["active"] is False
        assert evaluate_artifact_runtime_readiness(saved)["runtime_ready"] is False
        surface = build_candidate_binding_payload(client, version)
        assert surface["bindings_complete"] is False
        assert surface["candidate"] is None
        with pytest.raises(NBACandidateForwardShadowError) as scored:
            _require_candidate_binding(client, version)
        assert scored.value.typed_failure == "MODEL_INPUTS_INSUFFICIENT"
        receipt = read_candidate_certification_receipt(
            client,
            sport="NBA",
            model_artifact_version=version,
            artifact_checksum=saved["artifact_checksum"],
        )
        assert receipt["receipt_readback"] is False
        assert receipt["probability_publishable"] is False
        assert receipt["can_execute"] is False
        old_after = _independent_artifact(conn, OLD_VERSION)
        assert old_after["artifact_id"] == old_before["artifact_id"]
        assert old_after["calibrator_id"] is None
        assert old_after["ordered_corpus_manifest_sha256"] is None
    finally:
        conn.close()


def test_new_nba_fit_survives_disposable_postgres_bind_and_write_fences():
    run_new_fit_postgres_persist_bind_readback()


def test_failed_nba_bind_on_disposable_postgres_cannot_be_scored():
    run_failed_bind_postgres_cannot_score()
