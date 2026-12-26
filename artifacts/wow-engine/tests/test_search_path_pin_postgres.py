"""search_path pin migration (#3184) on a disposable PostgreSQL.

Skips unless WOW_TEST_POSTGRES_DSN names an opted-in local disposable database.
The migration runs on its own login as a non-superuser shaped like production
postgres: it owns the Kalshi trigger function and is a member of
wow_quota_owner WITH SET but NOT INHERIT. Text checks alone passed a version
that production would have refused with 42501.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

psycopg = pytest.importorskip("psycopg")
from psycopg import errors  # noqa: E402

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
NAME = "20261224_pin_search_path_quota_key_and_kalshi_research_trigger"
UP = (MIGRATIONS / f"{NAME}.sql").read_text()
DOWN = (MIGRATIONS / f"{NAME}_rollback.sql").read_text()

MIGRATOR = "wow_pin_t_migrator"
MIGRATOR_PW = "wow_pin_t_disposable"
KEY = "wow_reviewer_quota.fn_canonical_request_key"
TRIGGER = "public.wow_kalshi_slip_research_immutable"
TABLE = "public.wow_pin_t_research"
ARGS = ("repo", "1", "head", "base", None, "reviewer", "provider", "scope", "model", "policy", "digest")
PINNED = {KEY: ["search_path=pg_catalog, pg_temp"], TRIGGER: ['search_path=""']}
UNPINNED = {KEY: None, TRIGGER: None}

# Bodies as in production (pg_get_functiondef, 2026-12-23).
KEY_SQL = f"""
create function {KEY}(p_repo text, p_pr text, p_head_sha text, p_base_sha text, p_diff_digest text,
    p_reviewer text, p_provider text, p_project_scope text, p_model text, p_policy text,
    p_payload_digest text) returns text language plpgsql immutable as $f$
declare
    v_parts text[] := array[p_repo, p_pr, p_head_sha, p_base_sha, p_diff_digest, p_reviewer,
                            p_provider, p_project_scope, p_model, p_policy, p_payload_digest];
    v_joined text := '';
    v_part text;
begin
    foreach v_part in array v_parts loop
        v_joined := v_joined || encode(sha256(convert_to(coalesce(v_part, ''), 'UTF8')), 'hex');
    end loop;
    return encode(sha256(convert_to(v_joined, 'UTF8')), 'hex');
end $f$"""
TRIGGER_SQL = f"""
create function {TRIGGER}() returns trigger language plpgsql as $f$
begin
  raise exception 'KALSHI_RESEARCH_APPEND_ONLY';
end $f$"""


@pytest.fixture
def db():
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Disposable PostgreSQL unavailable")
    with psycopg.connect(require_disposable_local_postgres_dsn(dsn), autocommit=True) as conn:
        assert conn.execute(
            "select to_regnamespace('wow_reviewer_quota') is null and to_regproc(%s) is null", (TRIGGER,)
        ).fetchone()[0], "Refusing to touch existing objects"
        conn.execute("""do $$ begin
            if to_regrole('wow_quota_owner') is null then create role wow_quota_owner nologin; end if;
        end $$""")
        conn.execute(f"create role {MIGRATOR} login password '{MIGRATOR_PW}'")
        conn.execute(f"grant wow_quota_owner to {MIGRATOR} with inherit false, set true")
        conn.execute(f"create schema wow_reviewer_quota authorization {MIGRATOR}")
        conn.execute("grant usage on schema wow_reviewer_quota to wow_quota_owner")
        conn.execute(KEY_SQL)
        conn.execute(f"alter function {KEY} owner to wow_quota_owner")
        conn.execute(f"revoke all on function {KEY} from public")
        conn.execute(TRIGGER_SQL)
        conn.execute(f"alter function {TRIGGER} owner to {MIGRATOR}")
        conn.execute(f"create table {TABLE} (id int)")
        conn.execute(f"insert into {TABLE} values (1)")
        conn.execute(f"create trigger t before update or delete on {TABLE} "
                     f"for each row execute function {TRIGGER}()")
        params = psycopg.conninfo.conninfo_to_dict(dsn)
        params.update(user=MIGRATOR, password=MIGRATOR_PW)
        mig = psycopg.connect(psycopg.conninfo.make_conninfo(**params), autocommit=True)
        try:
            yield conn, mig
        finally:
            mig.close()
            conn.execute(f"drop table if exists {TABLE}")
            conn.execute(f"drop function if exists {TRIGGER}()")
            conn.execute("drop schema if exists wow_reviewer_quota cascade")
            conn.execute(f"drop role {MIGRATOR}")


def _config(conn):
    return {name: conn.execute("select proconfig from pg_proc where oid = to_regproc(%s)",
                               (name,)).fetchone()[0] for name in (KEY, TRIGGER)}


def _rest(conn):
    """Everything about the functions that the migration must not change."""
    return conn.execute(
        "select proname, prosrc, proowner::regrole::text, proacl::text, provolatile, prosecdef "
        "from pg_proc where oid in (to_regproc(%s), to_regproc(%s)) order by 1", (KEY, TRIGGER)).fetchall()


def test_the_quota_function_needs_its_owner_role(db):
    """The production ownership this migration has to handle."""
    _, mig = db
    with pytest.raises(errors.InsufficientPrivilege, match="must be owner of function"):
        mig.execute(f"alter function {KEY} set search_path = pg_catalog, pg_temp")


def test_production_shaped_migrator_applies_replays_and_rolls_back(db):
    conn, mig = db
    before = _rest(conn)
    assert _config(conn) == UNPINNED
    for _ in range(2):
        mig.execute(UP)
        assert _config(conn) == PINNED
        assert mig.execute("select current_user").fetchone()[0] == MIGRATOR
    assert _rest(conn) == before
    for _ in range(2):
        mig.execute(DOWN)
        assert _config(conn) == UNPINNED
        assert mig.execute("select current_user").fetchone()[0] == MIGRATOR
    assert _rest(conn) == before


def test_behaviour_is_unchanged_under_a_hostile_search_path(db):
    conn, mig = db
    joined = "".join(hashlib.sha256((a or "").encode()).hexdigest() for a in ARGS)
    expected = hashlib.sha256(joined.encode()).hexdigest()
    call = f"select {KEY}({', '.join(['%s'] * len(ARGS))})"
    assert conn.execute(call, ARGS).fetchone()[0] == expected
    mig.execute(UP)
    with conn.transaction():
        conn.execute("create schema wow_pin_t_evil")
        conn.execute("create function wow_pin_t_evil.sha256(bytea) returns bytea "
                     "language sql immutable as $$ select '\\x00'::bytea $$")
        conn.execute("set local search_path = wow_pin_t_evil, pg_catalog")
        assert conn.execute(call, ARGS).fetchone()[0] == expected
        raise psycopg.Rollback
    for statement in (f"update {TABLE} set id = 2", f"delete from {TABLE}"):
        with pytest.raises(errors.RaiseException, match="KALSHI_RESEARCH_APPEND_ONLY"):
            conn.execute(statement)


def test_absent_functions_are_reported_and_nothing_fails(db):
    conn, mig = db
    conn.execute(f"drop table {TABLE}")
    conn.execute(f"drop function {TRIGGER}()")
    conn.execute(f"drop function {KEY}")
    notices = []
    mig.add_notice_handler(lambda d: notices.append(d.message_primary))
    mig.execute(UP)
    assert len(notices) == 2 and all("absent" in n for n in notices)
