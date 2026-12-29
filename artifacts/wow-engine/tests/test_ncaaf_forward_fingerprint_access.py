"""Exact identity access-path regression; never fits, promotes or publishes."""
from pathlib import Path
from types import SimpleNamespace
import os

from v17 import spread_forward_shadow as shadow

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
NAME = "20261224_ncaaf_spread_fingerprint_access"
VIEW = "wow_ncaaf_spread_forward_feature_identity"
INDEX = "wow_d1_training_rows_ncaaf_spread_fingerprint_idx"


class Query:
    def __init__(self, client, name):
        self.client, self.name = client, name
        self.calls = []
        client.queries.append(self)

    def select(self, cols):
        self.calls.append(("select", cols))
        return self

    def eq(self, col, value):
        self.calls.append(("eq", col, value))
        return self

    def order(self, col, desc=False):
        self.calls.append(("order", col, desc))
        return self

    def limit(self, n):
        self.calls.append(("limit", n))
        return self

    def execute(self):
        return SimpleNamespace(data=self.client.rows.get(self.name, []))


class Client:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def table(self, name):
        return Query(self, name)


def test_fingerprint_reads_exact_latest_identity_via_narrow_view():
    feature = {"official_event_id": "latest-f", "event_start_time": "2026-12-23T01:00:00+00:00"}
    game = {"official_event_id": "latest-g", "event_start_time": "2026-12-23T02:00:00+00:00"}
    client = Client({VIEW: [feature], "wow_ncaaf_training_games": [game]})
    assert shadow._ncaaf_forward_source_fingerprint(client) == (
        feature["official_event_id"], feature["event_start_time"],
        game["official_event_id"], game["event_start_time"],
    )
    assert [q.name for q in client.queries] == [VIEW, "wow_ncaaf_training_games"]
    for q in client.queries:
        assert q.calls == [
            ("select", "official_event_id,event_start_time"),
            ("order", "event_start_time", True),
            ("order", "official_event_id", True),
            ("limit", 1),
        ]


def test_fingerprint_empty_view_does_not_invent_evidence():
    assert shadow._ncaaf_forward_source_fingerprint(Client({})) == (None, None, None, None)


def test_migration_pins_same_scope_and_rollback():
    up = (MIGRATIONS / f"{NAME}.sql").read_text().lower()
    down = (MIGRATIONS / f"{NAME}_rollback.sql").read_text().lower()
    for predicate in ("sport = 'ncaaf'",
                      f"model_family = '{shadow.NCAAF_PERSISTED_FEATURE_MODEL_FAMILY.lower()}'",
                      f"feature_schema_version = '{shadow.NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION.lower()}'"):
        assert up.count(predicate) == 2, "partial index and view must use the exact same predicate"
    assert "event_start_time desc, official_event_id desc" in up
    assert "security_invoker = true" in up
    assert f"revoke all on public.{VIEW} from public, anon, authenticated, service_role" in up
    assert f"grant select on public.{VIEW} to service_role" in up
    assert f"drop view if exists public.{VIEW}" in down
    assert f"drop index if exists public.{INDEX}" in down
    assert "drop table" not in down


def test_disposable_postgres_identity_plan_privileges_and_rollback():
    import pytest
    psycopg = pytest.importorskip("psycopg")
    from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Disposable PostgreSQL unavailable")
    with psycopg.connect(require_disposable_local_postgres_dsn(dsn)) as db:
        assert db.execute("select to_regclass('public.wow_d1_training_rows') is null").fetchone()[0]
        try:
            for role in ("anon", "authenticated", "service_role"):
                if db.execute("select to_regrole(%s) is null", (role,)).fetchone()[0]:
                    db.execute(f"create role {role} nologin")
            db.execute("""create table public.wow_d1_training_rows
                (sport text, model_family text, feature_schema_version text,
                 official_event_id text, event_start_time timestamptz)""")
            db.execute("alter table public.wow_d1_training_rows enable row level security")
            db.execute("grant select on public.wow_d1_training_rows to service_role")
            db.execute("create policy service_read on public.wow_d1_training_rows for select to service_role using (true)")
            # Latest timestamp tie, and an out-of-scope row later than all valid data.
            rows = [
                ("NCAAF", shadow.NCAAF_PERSISTED_FEATURE_MODEL_FAMILY, shadow.NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION, "a", "2026-12-23T00:00:00Z"),
                ("NCAAF", shadow.NCAAF_PERSISTED_FEATURE_MODEL_FAMILY, shadow.NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION, "b", "2026-12-23T00:00:00Z"),
                ("NCAAF", "other", shadow.NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION, "x", "2026-12-24T00:00:00Z"),
            ]
            with db.cursor() as cur:
                cur.executemany("insert into public.wow_d1_training_rows values (%s,%s,%s,%s,%s)", rows)
            up = (MIGRATIONS / f"{NAME}.sql").read_text()
            down = (MIGRATIONS / f"{NAME}_rollback.sql").read_text()
            for _ in range(2):
                db.execute(up)
            for role in ("anon", "authenticated"):
                assert not db.execute("select has_table_privilege(%s,%s,'select')", (role, f"public.{VIEW}")).fetchone()[0]
            db.execute("set local role service_role")
            query = f"select official_event_id,event_start_time from public.{VIEW} order by event_start_time desc,official_event_id desc limit 1"
            assert db.execute(query).fetchone()[0] == "b"
            db.execute("set local enable_seqscan=off")
            # This tests index eligibility, not live latency or production plan choice.
            plan = db.execute("explain (format json) " + query).fetchone()[0]
            assert INDEX in str(plan)
            db.execute("reset role")
            for _ in range(2):
                db.execute(down)
            assert db.execute("select to_regclass(%s) is null", (f"public.{VIEW}",)).fetchone()[0]
            assert db.execute("select count(*) from public.wow_d1_training_rows").fetchone()[0] == 3
        finally:
            db.rollback()
