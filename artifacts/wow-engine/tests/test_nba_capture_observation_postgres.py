"""Tests the V2 migration only against explicitly authorized disposable local PostgreSQL."""
from datetime import timedelta
import os
from pathlib import Path
from uuid import uuid4

import pytest

from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1] / "migrations"
MIGRATION = ROOT / "20261203_v17_nba_capture_observations.sql"
ROLLBACK = ROOT / "20261203_v17_nba_capture_observations_rollback.sql"
TABLE = "public.wow_v17_nba_capture_observations"
FN = "public.wow_v17_nba_capture_observations_set_received_at()"


@pytest.fixture(scope="module")
def db():
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Disposable PostgreSQL unavailable")
    with psycopg.connect(require_disposable_local_postgres_dsn(dsn),
                         autocommit=True, row_factory=dict_row) as conn:
        existing = conn.execute(
            "select to_regclass(%s) as tbl, to_regprocedure(%s) as fn", (TABLE, FN)
        ).fetchone()
        assert existing == {"tbl": None, "fn": None}, "Refusing to touch existing DB objects"
        conn.execute("""
            do $$
            begin
              if not exists (select 1 from pg_roles where rolname='anon') then
                create role anon nologin;
              end if;
              if not exists (select 1 from pg_roles where rolname='authenticated') then
                create role authenticated nologin;
              end if;
              if not exists (select 1 from pg_roles where rolname='service_role') then
                create role service_role nologin bypassrls;
              end if;
            end $$;
        """)
        conn.execute(MIGRATION.read_text())
        try:
            yield conn
        finally:
            conn.execute("reset role")
            conn.execute(f"drop table {TABLE}")
            conn.execute(f"drop function {FN}")


def _now(db):
    return db.execute("select clock_timestamp() as t").fetchone()["t"]


def _insert(db, *, anchor=None, **overrides):
    if anchor is None:
        anchor = _now(db)
    row = {
        "received_at": anchor - timedelta(days=1),  # MUST be replaced by database clock
        "sport": "NBA",
        "official_event_id": "espn-401999999",
        "event_start_time_utc": anchor + timedelta(minutes=20),
        "source_snapshot_id": "sha256:" + "a"*64,
        "source_raw_sha256": "a"*64,
        "feature_payload_sha256": "b"*64,
        "dataset_id": "sha256:" + "c"*64,
        "source_http_at": anchor - timedelta(seconds=3),
        "source_captured_at": anchor - timedelta(seconds=2),
        "feature_frozen_at": anchor - timedelta(seconds=1),
        "observation_sha256": uuid4().hex*2,
        "attestation_policy": "SUPABASE_SERVER_CLOCK_NBA_OBSERVATION_V2",
    }
    row.update(overrides)
    return db.execute(
        f"insert into {TABLE} ({', '.join(row)}) values ({', '.join(['%s'] * len(row))}) returning *",
        tuple(row.values()),
    ).fetchone()


def test_server_clock_and_distinct_observations(db):
    db.execute("set role service_role")
    try:
        before = _now(db)
        first = _insert(db)
        second = _insert(db)
        assert before <= first["received_at"] <= second["received_at"] <= _now(db)
        assert first["source_raw_sha256"] == second["source_raw_sha256"]
        assert first["feature_payload_sha256"] == second["feature_payload_sha256"]
        assert first["attestation_id"] != second["attestation_id"]
        with pytest.raises(psycopg.errors.UniqueViolation):
            _insert(db, **{k: v for k, v in first.items() if k != "attestation_id"})
        stored = db.execute(
            f"select received_at from {TABLE} where attestation_id = %s",
            (first["attestation_id"],),
        ).fetchone()
        assert stored["received_at"] == first["received_at"]
    finally:
        db.execute("reset role")


@pytest.mark.parametrize("field,delta", [
    ("event_start_time_utc", -1),
    ("source_captured_at", 10),
    ("feature_frozen_at", 10),
])
def test_impossible_or_late_clock_rejected(db, field, delta):
    anchor = _now(db)
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert(db, anchor=anchor, **{field: anchor + timedelta(seconds=delta)})


def test_source_freshness_matches_exact_300_second_capture_boundary(db):
    anchor = _now(db)
    capture_at = anchor - timedelta(seconds=2)
    boundary = capture_at - timedelta(seconds=300)
    accepted = _insert(db, anchor=anchor, source_http_at=boundary)
    assert accepted["source_captured_at"] - accepted["source_http_at"] == timedelta(seconds=300)
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert(db, anchor=anchor, source_http_at=boundary - timedelta(microseconds=1))


def test_read_write_privileges_and_nondestructive_rollback(db):
    db.execute("begin")
    try:
        for role in ("anon", "authenticated"):
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert db.execute("select has_table_privilege(%s,%s,%s) as ok",
                                  (role, TABLE, privilege)).fetchone()["ok"] is False
        for privilege in ("UPDATE", "DELETE", "TRUNCATE", "TRIGGER"):
            assert db.execute("select has_table_privilege(%s,%s,%s) as ok",
                              ("service_role", TABLE, privilege)).fetchone()["ok"] is False
        proof = db.execute("select relrowsecurity from pg_class where oid=%s::regclass",
                           (TABLE,)).fetchone()
        assert proof["relrowsecurity"] is True
        count = db.execute(f"select count(*) as n from {TABLE}").fetchone()["n"]
        sql = ROLLBACK.read_text()
        db.execute(sql[sql.index("revoke insert"):sql.index("commit;")])
        assert db.execute("select has_table_privilege('service_role',%s,'INSERT') as ok",
                          (TABLE,)).fetchone()["ok"] is False
        assert db.execute("select has_table_privilege('service_role',%s,'SELECT') as ok",
                          (TABLE,)).fetchone()["ok"] is True
        assert db.execute(f"select count(*) as n from {TABLE}").fetchone()["n"] == count
    finally:
        db.execute("rollback")
