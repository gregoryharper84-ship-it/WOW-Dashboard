"""Replay the arithmetic-audit migration in real PostgreSQL (#1920).

Uses the production writer, ``persist_audit``, as ``service_role``: it fails on
the original ledger and stores a readable receipt after the migration.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
import uuid

import pytest

import python_arithmetic_auditor as auditor

psycopg = pytest.importorskip("psycopg")
from psycopg import sql  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

DSN = os.getenv("WOW_TEST_POSTGRES_DSN", "")
DISPOSABLE = os.getenv("WOW_TEST_POSTGRES_DISPOSABLE") == "1"
pytestmark = pytest.mark.skipif(not (DSN and DISPOSABLE), reason="disposable PostgreSQL not configured")

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
LEDGER = MIGRATIONS / "20260902_wolfram_arithmetic_audit_ledger.sql"
FORWARD = MIGRATIONS / "20261021_python_arithmetic_audit_ledger_provider_verdicts.sql"
TABLE = "public.wow_wolfram_arithmetic_audits"
PYTHON = ("PASS", auditor.INPUT_INVALID, auditor.OUTPUT_INVALID, auditor.CALCULATION_MISMATCH)
WOLFRAM = ("PASS", "WOLFRAM_AUDIT_INPUT_INVALID", "WOLFRAM_AUDIT_UNAVAILABLE",
           "WOLFRAM_OUTPUT_INVALID", "WOLFRAM_CALCULATION_MISMATCH")
PREDICTION = str(uuid.UUID(int=1))


class _Client:
    """The two calls persist_audit makes, over SQL."""

    def __init__(self, db):
        self.db, self.op, self.arg = db, None, None

    def table(self, name):
        assert f"public.{name}" == TABLE
        return self

    def insert(self, payload):
        self.op, self.arg = "insert", payload
        return self

    def select(self, _columns):
        self.op = "select"
        return self

    def eq(self, key, value):
        assert key == "arithmetic_audit_id"
        self.arg = value
        return self

    def limit(self, _n):
        return self

    def execute(self):
        if self.op == "insert":
            row = _insert(self.db, **self.arg)
        else:
            row = self.db.execute(f"select * from {TABLE} where arithmetic_audit_id=%s", (self.arg,)).fetchone()
        return SimpleNamespace(data=[row] if row else [])


def _insert(db, **values):
    row = {"prediction_id": PREDICTION, "audited_at": "2026-12-26T19:00:00+00:00", "audit_required": True,
           "claim_count": 0, "receipts": [], "audit_payload_hash": uuid.uuid4().hex * 2, **values}
    row["receipts"] = Jsonb(row["receipts"])
    query = sql.SQL("insert into {} ({}) values ({}) returning *").format(
        sql.SQL(TABLE), sql.SQL(",").join(map(sql.Identifier, row)), sql.SQL(",").join(sql.Placeholder() * len(row)))
    with db.transaction():
        return db.execute(query, list(row.values())).fetchone()


@pytest.fixture
def db():
    if urlparse(DSN).hostname not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("refusing a non-local database")
    name = f"wow_arith_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
        for role in ("anon", "authenticated", "service_role"):
            if not admin.execute("select 1 from pg_roles where rolname=%s", (role,)).fetchone():
                admin.execute(sql.SQL("create role {} nologin").format(sql.Identifier(role)))
    try:
        with psycopg.connect(DSN, dbname=name, autocommit=True, row_factory=psycopg.rows.dict_row) as conn:
            conn.execute("create table public.wow_predictions (prediction_id uuid primary key)")
            conn.execute("insert into public.wow_predictions values (%s)", (PREDICTION,))
            conn.execute(LEDGER.read_text())
            # Supabase's service_role bypasses RLS; a policy gives the CI role the
            # same reach here without changing a cluster-wide role.
            conn.execute(f"create policy svc on {TABLE} to service_role using (true) with check (true)")
            conn.execute("grant usage on schema public to service_role")
            conn.execute("grant select on public.wow_predictions to service_role")
            yield conn
    finally:
        with psycopg.connect(DSN, autocommit=True) as admin:
            admin.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))


def _audit():
    return auditor.audit_claims([{
        "claim_id": "c", "template_id": "PROBABILITY_COMPLEMENT",
        "inputs": {"probability": 0.4878}, "reported_result": 0.5122,
    }])


def _guards(db):
    return db.execute("""
        select (select array_agg(conname||pg_get_constraintdef(oid) order by conname) from pg_constraint
                 where conrelid=%(t)s::regclass and conname !~ '_(provider|verdict)_check$') as constraints,
               (select array_agg(pg_get_triggerdef(oid)||tgenabled::text order by tgname) from pg_trigger
                 where tgrelid=%(t)s::regclass and not tgisinternal) as triggers,
               (select relrowsecurity::text||relacl::text from pg_class where oid=%(t)s::regclass) as access
    """, {"t": TABLE}).fetchone()


def test_production_writer_fails_before_and_reads_back_after(db):
    legacy = _insert(db, provider="WOLFRAM_ALPHA", verdict="WOLFRAM_AUDIT_UNAVAILABLE")
    guards = _guards(db)
    audit = _audit()
    assert audit["verdict"] == "PASS"

    db.execute("set role service_role")
    with pytest.raises(psycopg.errors.CheckViolation):
        auditor.persist_audit(_Client(db), prediction_id=PREDICTION, audit=audit)
    db.execute("reset role")

    db.execute(FORWARD.read_text())
    db.execute(FORWARD.read_text())  # a second apply changes nothing

    db.execute("set role service_role")
    stored = auditor.persist_audit(_Client(db), prediction_id=PREDICTION, audit=audit)
    db.execute("reset role")
    assert (stored["provider"], stored["verdict"], stored["ledger_readback"]) == ("PYTHON_PRIMARY", "PASS", "PASS")
    assert stored["can_execute"] is False and stored["blocks_model_probability"] is False

    assert _guards(db) == guards
    assert db.execute(f"select * from {TABLE} where provider='WOLFRAM_ALPHA'").fetchall() == [legacy]


def test_only_each_providers_own_verdicts_are_accepted(db):
    db.execute(FORWARD.read_text())
    verdicts = {*PYTHON, *WOLFRAM, auditor.LEDGER_WRITE_UNPROVEN, auditor.NOT_REQUIRED, "", "pass"}
    allowed = {("PYTHON_PRIMARY", v) for v in PYTHON} | {("WOLFRAM_ALPHA", v) for v in WOLFRAM}
    for provider in ("PYTHON_PRIMARY", "WOLFRAM_ALPHA", "OTHER"):
        for verdict in sorted(verdicts):
            if (provider, verdict) in allowed:
                _insert(db, provider=provider, verdict=verdict)
            else:
                with pytest.raises(psycopg.errors.CheckViolation):
                    _insert(db, provider=provider, verdict=verdict)


def test_existing_guards_still_refuse_after_the_migration(db):
    db.execute(FORWARD.read_text())
    good = {"provider": "PYTHON_PRIMARY", "verdict": "PASS"}
    row = _insert(db, **good)
    for bad in ({"can_execute": True}, {"blocks_model_probability": True}, {"audit_required": False},
                {"claim_count": -1}, {"receipts": {}}, {"audit_payload_hash": "x"}):
        with pytest.raises(psycopg.errors.CheckViolation):
            _insert(db, **good, **bad)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _insert(db, **good, prediction_id=str(uuid.uuid4()))
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert(db, **good, audit_payload_hash=row["audit_payload_hash"])
    for statement in (f"update {TABLE} set verdict='PASS'", f"delete from {TABLE}"):
        with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
            db.execute(statement)
