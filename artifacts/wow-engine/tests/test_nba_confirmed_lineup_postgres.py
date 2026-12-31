"""The lineup table refuses bad, late, edited or deleted rows (disposable local PostgreSQL only)."""
from __future__ import annotations

from datetime import timedelta
import os
from pathlib import Path

import pytest

from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "migrations"
MIGRATION, ROLLBACK = ROOT / "20261231_v17_nba_confirmed_lineups.sql", ROOT / "20261231_v17_nba_confirmed_lineups_rollback.sql"
TABLE = "public.wow_v17_nba_confirmed_lineups"


@pytest.fixture()
def db():
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Disposable PostgreSQL unavailable")
    with psycopg.connect(require_disposable_local_postgres_dsn(dsn), autocommit=True, row_factory=dict_row) as conn:
        assert conn.execute("select to_regclass(%s) t", (TABLE,)).fetchone()["t"] is None, "Refusing to touch existing DB objects"
        for role in ("anon", "authenticated", "service_role"):
            if not conn.execute("select 1 from pg_roles where rolname=%s", (role,)).fetchone():
                conn.execute(f"create role {role} nologin" + (" bypassrls" if role == "service_role" else ""))
        conn.execute(MIGRATION.read_text())
        try:
            yield conn
        finally:
            conn.execute("reset role"); conn.execute(ROLLBACK.read_text())
            assert conn.execute("select to_regclass(%s) t", (TABLE,)).fetchone()["t"] is None


def people(first, n=5):
    return [{"nba_person_id": str(first + i), "provider_player_id": f"nba:{first + i}"} for i in range(n)]


def insert(db, *, tip_in=30, lead=1, **change):
    now = db.execute("select clock_timestamp() t").fetchone()["t"]
    row = {"observation_sha256": "a" * 64, "received_at": now - timedelta(days=9), "event_id": "NBA:0022600471", "propline_event_id": "1",
           "official_tip": now + timedelta(minutes=tip_in), "official_tip_receipt": Jsonb({}), "status": "CONFIRMED", "reason": "CONFIRMED",
           "home_team": "DET", "away_team": "NOP", "home_starters": people(1), "away_starters": people(11), "starters_sha256": "b" * 64,
           "source": "PROPLINE_NBA_LINEUPS_V1", "source_sha256": "c" * 64, "source_bytes": 10, "source_http_date": None,
           "source_fetched_at": now - timedelta(seconds=lead), "frozen_at": now, "evidence_version": "NBA_TEN_CONFIRMED_STARTERS_V1", "can_execute": False, **change}
    row = {k: Jsonb(v) if isinstance(v, list) else v for k, v in row.items()}
    db.execute(f"insert into {TABLE} ({','.join(row)}) values ({','.join(['%s'] * len(row))}) on conflict (observation_sha256) do nothing", list(row.values()))
    return now


HELD = dict(status="HELD", reason="STARTER_COUNT_INVALID", home_starters=[], away_starters=[], starters_sha256=None)


def test_service_role_inserts_once_and_the_database_sets_the_clock(db):
    db.execute("set role service_role")
    now = insert(db); insert(db); insert(db, observation_sha256="d" * 64, **HELD)
    rows = db.execute(f"select * from {TABLE} order by observation_sha256").fetchall()
    assert [r["status"] for r in rows] == ["CONFIRMED", "HELD"] and rows[0]["received_at"] >= now


@pytest.mark.parametrize("change", [
    {"tip_in": 0}, {"tip_in": -5}, {"lead": -60}, {"home_starters": people(1, 4)}, {"away_starters": people(11, 6)},
    {"away_starters": people(5)}, {"home_starters": people(1, 4) + people(1, 1)}, {"home_starters": [{"nba_person_id": "x"}] * 5},
    {"home_starters": people(1, 4) + [{"nba_person_id": "9", "provider_player_id": "espn:9"}]}, {"starters_sha256": None},
    {"reason": "OTHER"}, {**HELD, "home_starters": people(1)}, {**HELD, "reason": "CONFIRMED"}, {"can_execute": True}, {"away_team": "DET"},
])
def test_bad_or_late_rows_are_refused(db, change):
    with pytest.raises(psycopg.Error):
        insert(db, **change)
    assert db.execute(f"select count(*) n from {TABLE}").fetchone()["n"] == 0


@pytest.mark.parametrize("statement", [f"update {TABLE} set home_team='BOS'", f"delete from {TABLE}", f"truncate {TABLE}"])
def test_rows_cannot_be_edited_even_by_the_table_owner(db, statement):
    insert(db)
    with pytest.raises(psycopg.Error, match="IMMUTABLE"):
        db.execute(statement)
    db.execute("set role service_role")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(statement)


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_client_roles_have_no_access(db, role):
    db.execute(f"set role {role}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(f"select 1 from {TABLE}")
