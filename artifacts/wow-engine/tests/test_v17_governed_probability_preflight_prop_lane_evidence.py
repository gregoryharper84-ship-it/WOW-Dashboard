"""Regression: PROP publication authority comes from PROP's own evidence.

The preflight previously read ``wow_mlb_v2d_calibration_health.probability_publishable``
for the PROP lane.  That let an MLB calibration-health flag authorize a
different lane.  This contract seeds the MLB row as publishable while the PROP
evidence is false; the old body returned ``governed_publishable: true``.  The
second half proves the inverse: PROP's true evidence authorizes even when the
MLB health flag is false.
"""
import os
import uuid
from pathlib import Path

import pytest

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261204_governed_probability_preflight_prop_lane_evidence.sql"
)

_STUB_DDL = """
create schema if not exists public;

create table public.wow_runtime_capabilities(
  capability_key text primary key,
  capability_status text,
  evidence jsonb,
  updated_at timestamptz not null default now()
);

create table public.wow_mlb_v2d_calibration_health(
  assessed_at timestamptz not null default now(),
  calibration_health_status text,
  probability_publishable boolean not null default false,
  blockers text[] not null default '{}',
  forward_shadow_status text,
  forward_shadow_n integer,
  eligible_shadow_n integer,
  graded_shadow_n integer,
  pending_shadow_n integer
);
"""

_SEED = """
insert into public.wow_runtime_capabilities
  (capability_key, capability_status, evidence)
values
  ('PROP_PROBABILITY', 'AVAILABLE',
   jsonb_build_object(
     'probability_publishable', false,
     'evidence_basis', 'TEST_PROP_EVIDENCE'
   ));

insert into public.wow_mlb_v2d_calibration_health
  (calibration_health_status, probability_publishable, blockers)
values
  ('PASS', true, '{}');
"""


class _Cluster:
    def __init__(self, dsn: str, server=None, cleanup=None) -> None:
        self.dsn = dsn
        self.server = server
        self._cleanup = cleanup

    def close(self) -> None:
        if self.server is not None:
            self.server.cleanup()
        elif self._cleanup is not None:
            self._cleanup()


def _start_cluster(tmp_path_factory) -> _Cluster:
    from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if dsn:
        # The shared CI database is also used by the scoped-lane contract, which
        # creates the same public tables. Isolate this contract in its own
        # throwaway database so both files can run in one pytest process.
        import psycopg

        base_dsn = require_disposable_local_postgres_dsn(dsn)
        dbname = f"wow_preflight_{os.getpid()}_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(base_dsn, autocommit=True) as admin:
            admin.execute(f'create database "{dbname}"')
        isolated_dsn = psycopg.conninfo.make_conninfo(base_dsn, dbname=dbname)

        def cleanup() -> None:
            with psycopg.connect(base_dsn, autocommit=True) as admin:
                admin.execute(f'drop database if exists "{dbname}" with (force)')

        return _Cluster(isolated_dsn, cleanup=cleanup)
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


def _preflight(conn) -> dict:
    row = conn.execute(
        "select public.wow_governed_probability_preflight() as payload"
    ).fetchone()
    return row["payload"]


def test_prop_publishability_requires_prop_evidence_not_mlb_health(conn):
    # The MLB health row is deliberately publishable here. It must not authorize
    # the PROP lane while the PROP evidence says false.
    payload = _preflight(conn)
    assert payload["governed_publishable"] is False
    assert payload["probability_publishable"] is False
    assert payload["governed_publication_capability"] == "UNAVAILABLE"
    assert payload["probability_claim_status"] == "CALIBRATION_BLOCKED_NO_PUBLISH"
    assert payload["terminal_ceiling"] == "MODEL_QUALIFIED_HOLD"
    assert payload["capability_evidence"]["probability_publishable"] is False
    assert payload["capability_evidence_basis"] == "TEST_PROP_EVIDENCE"
    assert payload["can_execute"] is False

    # Inverse: PROP's own true evidence authorizes even when the MLB health flag
    # is false. This proves the MLB row is no longer the authority.
    conn.execute(
        """
        update public.wow_runtime_capabilities
        set evidence = jsonb_build_object(
          'probability_publishable', true,
          'evidence_basis', 'TEST_PROP_EVIDENCE'
        )
        where capability_key = 'PROP_PROBABILITY'
        """
    )
    conn.execute(
        """
        update public.wow_mlb_v2d_calibration_health
        set probability_publishable = false
        """
    )

    payload = _preflight(conn)
    assert payload["governed_publishable"] is True
    assert payload["probability_publishable"] is True
    assert payload["governed_publication_capability"] == "AVAILABLE"
    assert payload["probability_claim_status"] == "GOVERNED_CALIBRATED_PUBLISHABLE"
    assert payload["terminal_ceiling"] == "FINAL_APPROVED"
    assert payload["can_execute"] is False

    # Missing or non-boolean evidence is not authority either.
    conn.execute(
        """
        update public.wow_runtime_capabilities
        set evidence = '{}'::jsonb
        where capability_key = 'PROP_PROBABILITY'
        """
    )
    assert _preflight(conn)["governed_publishable"] is False

    conn.execute(
        """
        update public.wow_runtime_capabilities
        set evidence = jsonb_build_object('probability_publishable', 'true')
        where capability_key = 'PROP_PROBABILITY'
        """
    )
    assert _preflight(conn)["governed_publishable"] is False
