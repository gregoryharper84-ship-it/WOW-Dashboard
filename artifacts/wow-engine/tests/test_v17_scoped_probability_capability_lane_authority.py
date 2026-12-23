"""Regression: the MLB-ratified global gate must not authorize another lane.

The scoped helper reads ``wow_governed_deployment_state()``, which is built
from MLB_EVENT_PROBABILITY and the MLB publication ratification. Before this
fix, an AVAILABLE ``NFL_EVENT_PROBABILITY`` row inherited that gate and
returned ``governed_publishable: true`` despite the NFL artifact flag and rows
being false. The evidence blob is still returned, but it is not authority.

The migration is applied to an ephemeral PostgreSQL cluster with minimal
stand-in tables and a fixed ratified global gate.
"""
import os
from pathlib import Path

import pytest

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261204_scoped_probability_capability_lane_authority.sql"
)

_STUB_DDL = """
create schema if not exists public;

create table public.wow_runtime_capabilities(
  capability_key text primary key,
  capability_status text,
  evidence jsonb,
  can_execute boolean not null default false,
  updated_at timestamptz not null default now()
);

create table public.wow_mlb_v2d_calibration_health(
  assessed_at timestamptz,
  calibration_health_status text,
  blockers text[] not null default '{}'
);

create or replace function public.wow_governed_deployment_state()
returns jsonb
language sql
stable
as $function$
  select jsonb_build_object(
    'governed_probability_capability', 'AVAILABLE',
    'probability_publishable', true,
    'calibration_health_status', 'PASS',
    'can_execute', false
  );
$function$;
"""

_SEED = """
insert into public.wow_runtime_capabilities
  (capability_key, capability_status, evidence)
values
  ('MLB_EVENT_PROBABILITY', 'AVAILABLE',
   jsonb_build_object('model_probability_publishable', true, 'probability_publishable', false)),
  ('NFL_EVENT_PROBABILITY', 'AVAILABLE',
   jsonb_build_object('model_probability_publishable', true, 'probability_publishable', false)),
  ('PROP_PROBABILITY', 'AVAILABLE',
   jsonb_build_object('model_probability_publishable', true, 'probability_publishable', false));
"""


def _ensure_roles(conn) -> None:
    conn.execute(
        """
        do $$
        begin
          if not exists (select 1 from pg_roles where rolname = 'anon') then
            create role anon nologin;
          end if;
          if not exists (select 1 from pg_roles where rolname = 'authenticated') then
            create role authenticated nologin;
          end if;
          if not exists (select 1 from pg_roles where rolname = 'service_role') then
            create role service_role nologin;
          end if;
        end $$;
        """
    )


class _Cluster:
    def __init__(self, dsn: str, server=None) -> None:
        self.dsn = dsn
        self.server = server

    def close(self) -> None:
        if self.server is not None:
            self.server.cleanup()


def _start_cluster(tmp_path_factory) -> _Cluster:
    from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if dsn:
        return _Cluster(require_disposable_local_postgres_dsn(dsn))
    try:
        import pgserver
    except ImportError:  # pragma: no cover - environment dependent
        pytest.skip(
            "WOW_TEST_POSTGRES_UNAVAILABLE: set WOW_TEST_POSTGRES_DSN to an authorized "
            "disposable PostgreSQL database or install the pgserver test package"
        )
    path = tmp_path_factory.mktemp("pgdata")
    server = pgserver.get_server(str(path), cleanup_mode=None)
    return _Cluster(server.get_uri(), server)


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    pytest.importorskip(
        "psycopg", reason="psycopg is required for database-backed migration proof"
    )
    cluster = _start_cluster(tmp_path_factory)
    try:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(cluster.dsn, autocommit=True, row_factory=dict_row) as conn:
            _ensure_roles(conn)
            conn.execute(_STUB_DDL)
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
            conn.execute(_SEED)
        yield cluster
    finally:
        cluster.close()


@pytest.fixture()
def conn(cluster):
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(cluster.dsn, autocommit=True, row_factory=dict_row) as connection:
        yield connection


def _scoped(conn, key: str) -> dict:
    row = conn.execute(
        "select public.wow_scoped_probability_capability(%s) as payload", (key,)
    ).fetchone()
    return row["payload"]


def test_global_gate_only_authorizes_the_mlb_lane(conn):
    assert _scoped(conn, "MLB_EVENT_PROBABILITY")["governed_publishable"] is True

    nfl = _scoped(conn, "NFL_EVENT_PROBABILITY")
    assert nfl["source_capability_status"] == "AVAILABLE"
    assert nfl["governed_publishable"] is False
    assert nfl["governed_publication_capability"] == "UNAVAILABLE"
    assert nfl["probability_claim_status"] != "GOVERNED_CALIBRATED_PUBLISHABLE"
    assert nfl["can_execute"] is False
    assert nfl["source_evidence"]["model_probability_publishable"] is True
    assert nfl["source_evidence"]["probability_publishable"] is False

    for key in ("PROP_PROBABILITY", "NOT_A_REAL_CAPABILITY"):
        payload = _scoped(conn, key)
        assert payload["governed_publishable"] is False
        assert payload["governed_publication_capability"] == "UNAVAILABLE"


def test_only_service_role_can_execute_the_scoped_helper(conn):
    for role, expected in (
        ("anon", False),
        ("authenticated", False),
        ("service_role", True),
    ):
        row = conn.execute(
            """
            select has_function_privilege(
              %s,
              'public.wow_scoped_probability_capability(text)',
              'execute'
            ) as allowed
            """,
            (role,),
        ).fetchone()
        assert row["allowed"] is expected, role
