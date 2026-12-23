"""Scout/probe RLS defense-in-depth migration (#1280) on a disposable PostgreSQL.

Skips unless WOW_TEST_POSTGRES_DSN names an opted-in local disposable database.
Proves, per role, that enabling RLS keeps every existing access path and adds
default-deny for any client role that is ever granted access by mistake:
  * the Scout owner writes and reads all 9 wow_scout relations, even without
    BYPASSRLS (no FORCE);
  * wow_quota_owner keeps SELECT/INSERT/UPDATE (not DELETE) and
    wow_quota_auditor keeps SELECT (not INSERT) on wow_probe.pre_20261204;
  * wow_quota_owner keeps owner access to the two bak_20261204 tables;
  * a BYPASSRLS pg_read_all_data reader (supabase_read_only_user) still reads;
  * anon, authenticated and service_role stay denied; a mistaken grant to
    authenticated yields 0 rows and a refused insert;
  * preconditions fail closed, the migration is idempotent and leaves ACLs
    unchanged, and the rollback restores the prior state.
Migration and rollback run on their own login as a non-superuser migrator shaped
like production postgres: it owns the Scout tables and is a member of
wow_quota_owner WITH SET but NOT INHERIT. (The first production apply,
2026-12-15 00:43Z, failed 42501 on the backups because the earlier version of
this test applied as superuser.)
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

psycopg = pytest.importorskip("psycopg")
from psycopg import errors  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
MIGRATION = MIGRATIONS / "20261215_scout_probe_rls_defense_in_depth.sql"
ROLLBACK = MIGRATIONS / "20261215_scout_probe_rls_defense_in_depth_rollback.sql"

SCOUT = ("candidates", "observations", "research_runs", "candidate_history", "final_boards",
         "source_snapshots", "provider_entity_map", "candidate_source_links",
         "storage_compaction_progress")
BAK = ("bak_20261204_reservation", "bak_20261204_window")
PRE = "wow_probe.pre_20261204"
ALL = tuple(f"wow_scout.{t}" for t in SCOUT) + tuple(f"wow_probe.{t}" for t in BAK) + (PRE,)

OWNER = "wow_rls_t_scout_owner"  # production: postgres (owner + migrator). Deliberately NOT bypassrls.
OWNER_PW = "wow_rls_t_disposable"
READER = "wow_rls_t_read_all"     # production: supabase_read_only_user (bypassrls + pg_read_all_data)
NOBYPASS = "wow_rls_t_nobypass"
TEST_ROLES = (OWNER, READER, NOBYPASS)
SEED = 2


@pytest.fixture
def db():
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Disposable PostgreSQL unavailable")
    with psycopg.connect(require_disposable_local_postgres_dsn(dsn), autocommit=True,
                         row_factory=dict_row) as conn:
        existing = conn.execute(
            "select count(*) as n from pg_namespace where nspname in ('wow_scout','wow_probe')"
        ).fetchone()["n"]
        assert existing == 0, "Refusing to touch existing wow_scout/wow_probe schemas"
        conn.execute(f"""
            do $$
            begin
              if to_regrole('anon') is null then create role anon nologin; end if;
              if to_regrole('authenticated') is null then create role authenticated nologin; end if;
              if to_regrole('service_role') is null then create role service_role nologin bypassrls; end if;
              if to_regrole('wow_quota_owner') is null then create role wow_quota_owner nologin; end if;
              if to_regrole('wow_quota_auditor') is null then create role wow_quota_auditor nologin; end if;
            end $$;
            create role {OWNER} login password '{OWNER_PW}';
            create role {READER} nologin bypassrls;
            grant pg_read_all_data to {READER};
            create role {NOBYPASS} nologin;
            create schema wow_scout authorization {OWNER};
            create schema wow_probe authorization {OWNER};
            grant usage on schema wow_probe to wow_quota_owner, wow_quota_auditor;
            grant wow_quota_owner to {OWNER} with inherit false, set true;
        """)
        for table in ALL:
            conn.execute(f"create table {table} (id bigint primary key, payload text not null)")
            conn.execute(f"insert into {table} select g, 'seed' from generate_series(1, {SEED}) g")
            conn.execute(f"alter table {table} owner to {OWNER}")
        for table in BAK:
            conn.execute(f"alter table wow_probe.{table} owner to wow_quota_owner")
        conn.execute(f"grant select, insert, update on {PRE} to wow_quota_owner")
        conn.execute(f"grant select on {PRE} to wow_quota_auditor")
        params = psycopg.conninfo.conninfo_to_dict(dsn)
        params.update(user=OWNER, password=OWNER_PW)
        mig = psycopg.connect(psycopg.conninfo.make_conninfo(**params), autocommit=True,
                              row_factory=dict_row)
        try:
            yield conn, mig
        finally:
            mig.close()
            conn.execute("drop schema if exists wow_scout cascade")
            conn.execute("drop schema if exists wow_probe cascade")
            conn.execute(f"revoke pg_read_all_data from {READER}")
            for role in TEST_ROLES:
                conn.execute(f"drop role if exists {role}")


def _as(conn, role, sql, params=None):
    with conn.transaction():
        conn.execute(f"set local role {role}")
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else None


def _count(conn, role, table):
    return _as(conn, role, f"select count(*) as n from {table}")[0]["n"]


def _state(conn):
    return {r["rel"]: (r["rls"], r["force"], r["acl"]) for r in conn.execute(
        "select n.nspname||'.'||c.relname as rel, c.relrowsecurity as rls, "
        "c.relforcerowsecurity as force, c.relacl::text as acl "
        "from pg_class c join pg_namespace n on n.oid=c.relnamespace "
        "where n.nspname in ('wow_scout','wow_probe') and c.relkind='r'")}


def _policies(conn):
    return sorted((r["tablename"], r["policyname"], r["cmd"], list(r["roles"]), r["qual"], r["with_check"])
                  for r in conn.execute(
                      "select tablename, policyname, cmd, roles::text[] as roles, qual, with_check "
                      "from pg_policies where schemaname in ('wow_scout','wow_probe')"))


def _apply(conn, path):
    with conn.transaction():
        conn.execute(path.read_text())


def test_migrator_matches_production_shape(db):
    db, mig = db
    me = mig.execute("select current_user as u, r.rolsuper, r.rolbypassrls, "
                     "pg_has_role(current_user,'wow_quota_owner','USAGE') as inherits, "
                     "pg_has_role(current_user,'wow_quota_owner','SET') as can_set "
                     "from pg_roles r where r.rolname = current_user").fetchone()
    assert me == {"u": OWNER, "rolsuper": False, "rolbypassrls": False,
                  "inherits": False, "can_set": True}
    with pytest.raises(errors.InsufficientPrivilege, match="must be owner"):
        with mig.transaction():
            mig.execute("alter table wow_probe.bak_20261204_window enable row level security")


def test_applies_idempotently_and_preserves_every_existing_path(db):
    db, mig = db
    before = _state(db)
    assert set(before) == set(ALL) and all(rls is False for rls, _, _ in before.values())
    _apply(mig, MIGRATION)
    _apply(mig, MIGRATION)  # idempotent

    after = _state(db)
    assert all(after[t][:2] == (True, False) for t in ALL), after
    assert {t: v[2] for t, v in after.items()} == {t: v[2] for t, v in before.items()}  # ACLs unchanged
    assert _policies(db) == [
        ("pre_20261204", "wow_probe_pre_20261204_quota_auditor_select", "SELECT",
         ["wow_quota_auditor"], "true", None),
        ("pre_20261204", "wow_probe_pre_20261204_quota_owner_all", "ALL",
         ["wow_quota_owner"], "true", "true"),
    ]

    # Scout writer (owner, no BYPASSRLS): BEGIN/APPEND/FINALIZE/MATERIALIZE and compaction.
    for table in (f"wow_scout.{t}" for t in SCOUT):
        _as(db, OWNER, f"insert into {table} values (100, 'append')")
        _as(db, OWNER, f"update {table} set payload = 'finalize' where id = 100")
        assert _count(db, OWNER, table) == SEED + 1
        _as(db, OWNER, f"delete from {table} where id = 100")
        assert _count(db, READER, table) == SEED
    _as(db, OWNER, f"insert into {PRE} values (100, 'owner')")
    _as(db, OWNER, f"delete from {PRE} where id = 100")

    # wow_quota_owner on pre_20261204: exactly SELECT/INSERT/UPDATE.
    assert _count(db, "wow_quota_owner", PRE) == SEED
    _as(db, "wow_quota_owner", f"insert into {PRE} values (101, 'quota')")
    _as(db, "wow_quota_owner", f"update {PRE} set payload = 'quota2' where id = 101")
    assert _as(db, "wow_quota_owner", f"select payload from {PRE} where id = 101") == [{"payload": "quota2"}]
    with pytest.raises(errors.InsufficientPrivilege):
        _as(db, "wow_quota_owner", f"delete from {PRE} where id = 101")

    # wow_quota_auditor on pre_20261204: exactly SELECT.
    assert _count(db, "wow_quota_auditor", PRE) == SEED + 1
    with pytest.raises(errors.InsufficientPrivilege):
        _as(db, "wow_quota_auditor", f"insert into {PRE} values (102, 'auditor')")

    # Backup tables: wow_quota_owner keeps owner access; the auditor stays out.
    for table in (f"wow_probe.{t}" for t in BAK):
        _as(db, "wow_quota_owner", f"insert into {table} values (100, 'bak')")
        assert _count(db, "wow_quota_owner", table) == SEED + 1
        with pytest.raises(errors.InsufficientPrivilege):
            _count(db, "wow_quota_auditor", table)

    # Client roles: no schema access, including BYPASSRLS service_role.
    for role in ("anon", "authenticated", "service_role"):
        for table in ("wow_scout.candidates", PRE):
            with pytest.raises(errors.InsufficientPrivilege):
                _count(db, role, table)


def test_mistaken_client_grant_is_default_deny_after_migration(db):
    db, mig = db
    _apply(mig, MIGRATION)
    with pytest.raises(errors.InsufficientPrivilege, match="row-level security"):
        with db.transaction():
            db.execute("grant usage on schema wow_scout to authenticated")
            db.execute("grant select, insert on wow_scout.observations to authenticated")
            db.execute("set local role authenticated")
            assert db.execute("select count(*) as n from wow_scout.observations").fetchone()["n"] == 0
            db.execute("insert into wow_scout.observations values (200, 'leak')")
    # The transaction rolled back: the grant is gone and the owner still sees everything.
    assert not db.execute(
        "select has_table_privilege('authenticated','wow_scout.observations','select') as p").fetchone()["p"]
    assert _count(db, READER, "wow_scout.observations") == SEED


@pytest.mark.parametrize("setup, code", [
    ("grant select on wow_scout.candidates to authenticated", "SCOUT_RLS_UNEXPECTED_GRANTEE"),
    ("grant select on wow_probe.bak_20261204_window to public", "SCOUT_RLS_UNEXPECTED_GRANTEE"),
    ("grant delete on wow_probe.pre_20261204 to service_role", "SCOUT_RLS_UNEXPECTED_GRANTEE"),
    (f"grant pg_read_all_data to {NOBYPASS}", "SCOUT_RLS_NON_BYPASS_ALL_DATA_ROLE"),
    ("alter table wow_scout.provider_entity_map rename to provider_entity_map_x",
     "SCOUT_RLS_RELATION_MISSING"),
])
def test_preconditions_fail_closed_without_partial_change(db, setup, code):
    db, _ = db  # setup needs superuser; the checks do not depend on the role
    before = _state(db)
    with pytest.raises(errors.RaiseException, match=code):
        with db.transaction():
            db.execute(setup)
            db.execute(MIGRATION.read_text())
    assert _state(db) == before
    assert _policies(db) == []


def test_rollback_restores_prior_state_and_access(db):
    db, mig = db
    before = _state(db)
    _apply(mig, MIGRATION)
    _apply(mig, ROLLBACK)
    _apply(mig, ROLLBACK)  # idempotent
    assert _state(db) == before
    assert _policies(db) == []
    assert _count(db, "wow_quota_auditor", PRE) == SEED
    assert _count(db, OWNER, "wow_scout.candidates") == SEED
