import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest

from v17 import research_source_snapshot_store as snapshot_store
from v17.research_identity_reconciliation import IdentityResolution
from v17.research_source_adapters import ResearchFetchResult
from v17.research_source_snapshot_store import snapshot_id_for

ROOT = Path(__file__).resolve().parent
BRAIN_MIGRATION = ROOT / "v17" / "sql" / "20260911_create_wow_scout_brain.sql"
SNAPSHOT_MIGRATION = ROOT / "v17" / "sql" / "20260911_add_scout_source_snapshots_identity.sql"
SNAPSHOT_TEST_DATABASE_URL = os.getenv("WOW_TEST_POSTGRES_DSN", "").strip()
requires_postgres = pytest.mark.skipif(
    not SNAPSHOT_TEST_DATABASE_URL,
    reason="WOW_TEST_POSTGRES_DSN is not configured",
)


def test_snapshot_identity_is_stable_for_same_payload():
    a = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1}], observed_at="2026-09-12T04:00:00Z")
    b = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1}], observed_at="2026-09-12T05:00:00Z")
    assert snapshot_id_for(a) == snapshot_id_for(b)


def test_snapshot_identity_changes_when_provider_payload_changes():
    a = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1, "Status": "Questionable"}])
    b = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1, "Status": "Out"}])
    assert snapshot_id_for(a) != snapshot_id_for(b)


def test_unresolved_identity_has_no_prediction_or_execution_authority():
    result = IdentityResolution(status="IDENTITY_UNRESOLVED", provider="SPORTSDATAIO", sport_key="americanfootball_ncaaf", entity_type="TEAM", provider_entity_id="123", reason_code="VERIFIED_PROVIDER_MAPPING_MISSING")
    payload = result.to_dict()
    assert payload["verified"] is False
    assert payload["prediction_authority"] is False
    assert payload["can_execute"] is False


def test_linked_identity_still_has_no_prediction_or_execution_authority():
    result = IdentityResolution(status="LINKED", provider="SPORTSDATAIO", sport_key="baseball_mlb", entity_type="TEAM", provider_entity_id="15", canonical_entity_id="mlb:LAD", canonical_name="Los Angeles Dodgers", verified=True)
    payload = result.to_dict()
    assert payload["verified"] is True
    assert payload["prediction_authority"] is False
    assert payload["can_execute"] is False


class _Cursor:
    def __init__(self):
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.statements.append((" ".join(sql.split()), params))


class _Connection:
    def __init__(self):
        self.cur = _Cursor()
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True


def test_source_snapshot_replay_sql_omits_observed_at_and_guards_unchanged_update(monkeypatch):
    result = ResearchFetchResult(
        True,
        "SPORTSDATAIO",
        "americanfootball_nfl",
        "injuries",
        "ESTABLISHED_STATS_PROVIDER",
        data=[{"PlayerID": 1, "Status": "Questionable"}],
        status=200,
        code="SOURCE_FETCH_OK",
        observed_at="2026-09-12T04:00:00Z",
    )
    conn = _Connection()
    monkeypatch.setattr(snapshot_store, "database_url", lambda: "postgresql://unused")
    monkeypatch.setattr(snapshot_store.psycopg, "connect", lambda url: conn)

    receipt = snapshot_store.persist_source_result(result)

    sql, params = conn.cur.statements[0]
    lowered = sql.lower()
    assert "insert into wow_scout.source_snapshots" in lowered
    assert "on conflict (snapshot_id) do update set" in lowered
    update_clause = lowered.split("on conflict (snapshot_id) do update set", 1)[1].split(" where ", 1)[0]
    assert "observed_at" not in update_clause
    where_clause = lowered.split(" where ", 1)[1]
    assert "observed_at" not in where_clause
    for condition in (
        "source_status is distinct from excluded.source_status",
        "source_code is distinct from excluded.source_code",
        "source_http_status is distinct from excluded.source_http_status",
        "payload is distinct from excluded.payload",
        "payload_hash is distinct from excluded.payload_hash",
        "prediction_authority is distinct from false",
        "can_execute is distinct from false",
    ):
        assert condition in where_clause
    payload_hash = hashlib.sha256(
        json.dumps(result.data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    sid = snapshot_id_for(result)
    assert params[0] == sid
    assert params[5] == "2026-09-12T04:00:00Z"
    assert params[10] == payload_hash
    assert receipt == {
        "snapshot_id": sid,
        "provider": "SPORTSDATAIO",
        "sport_key": "americanfootball_nfl",
        "capability": "injuries",
        "source_status": "OK",
        "source_code": "SOURCE_FETCH_OK",
        "prediction_authority": False,
        "can_execute": False,
    }
    assert conn.committed is True


def _snapshot_row(conn, snapshot_id):
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(
            """
            select observed_at, source_status, source_code, source_http_status,
                   payload, payload_hash, prediction_authority, can_execute,
                   xmin::text as xmin
              from wow_scout.source_snapshots
             where snapshot_id = %s
            """,
            (snapshot_id,),
        )
        return cur.fetchone()


def _result(provider, *, ok, data=None, status=None, code=None, observed_at):
    return ResearchFetchResult(
        ok,
        provider,
        "americanfootball_nfl",
        "injuries",
        "ESTABLISHED_STATS_PROVIDER",
        data=data,
        status=status,
        code=code,
        observed_at=observed_at,
    )


def _assert_observed_at(row, expected):
    assert row["observed_at"].astimezone(timezone.utc) == expected


@pytest.fixture
def snapshot_pg(monkeypatch):
    """Disposable Postgres database with the Scout snapshot schema applied."""
    from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

    dsn = require_disposable_local_postgres_dsn(SNAPSHOT_TEST_DATABASE_URL)
    provider = f"TEST_SNAPSHOT_{uuid.uuid4().hex}"
    monkeypatch.setattr(snapshot_store, "database_url", lambda: dsn)
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(BRAIN_MIGRATION.read_text(encoding="utf-8"))
            cur.execute(SNAPSHOT_MIGRATION.read_text(encoding="utf-8"))
    try:
        yield dsn, provider
    finally:
        try:
            with psycopg.connect(dsn, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "delete from wow_scout.source_snapshots where provider = %s",
                        (provider,),
                    )
        except Exception:
            pass


@requires_postgres
def test_source_snapshot_upsert_postgres_identical_replay_is_noop(snapshot_pg):
    dsn, provider = snapshot_pg
    first = _result(
        provider,
        ok=True,
        data=[{"PlayerID": 1, "Status": "Questionable"}],
        status=200,
        code="SOURCE_FETCH_OK",
        observed_at="2026-09-12T04:00:00Z",
    )
    snapshot_id = snapshot_store.persist_source_result(first)["snapshot_id"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        before = _snapshot_row(conn, snapshot_id)
        _assert_observed_at(before, datetime(2026, 9, 12, 4, 0, tzinfo=timezone.utc))
        assert before["source_status"] == "OK"
        assert before["source_code"] == "SOURCE_FETCH_OK"
        assert before["source_http_status"] == 200
        assert before["payload"] == [{"PlayerID": 1, "Status": "Questionable"}]
        assert before["prediction_authority"] is False
        assert before["can_execute"] is False

        replay = _result(
            provider,
            ok=True,
            data=[{"PlayerID": 1, "Status": "Questionable"}],
            status=200,
            code="SOURCE_FETCH_OK",
            observed_at="2026-09-12T05:00:00Z",
        )
        assert snapshot_store.persist_source_result(replay)["snapshot_id"] == snapshot_id
        after_replay = _snapshot_row(conn, snapshot_id)
        _assert_observed_at(after_replay, datetime(2026, 9, 12, 4, 0, tzinfo=timezone.utc))
        assert after_replay["xmin"] == before["xmin"]
        assert after_replay["payload_hash"] == before["payload_hash"]


@requires_postgres
def test_source_snapshot_upsert_postgres_handles_null_fields_and_changed_updates(snapshot_pg):
    dsn, provider = snapshot_pg
    first = _result(
        provider,
        ok=False,
        data=None,
        status=None,
        code=None,
        observed_at="2026-09-12T06:00:00Z",
    )
    snapshot_id = snapshot_store.persist_source_result(first)["snapshot_id"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        before = _snapshot_row(conn, snapshot_id)
        _assert_observed_at(before, datetime(2026, 9, 12, 6, 0, tzinfo=timezone.utc))
        assert before["source_status"] == "BLOCKED"
        assert before["source_code"] is None
        assert before["source_http_status"] is None
        assert before["payload"] is None

        replay = _result(
            provider,
            ok=False,
            data=None,
            status=None,
            code=None,
            observed_at="2026-09-12T07:00:00Z",
        )
        assert snapshot_store.persist_source_result(replay)["snapshot_id"] == snapshot_id
        after_replay = _snapshot_row(conn, snapshot_id)
        assert after_replay["xmin"] == before["xmin"]
        _assert_observed_at(after_replay, datetime(2026, 9, 12, 6, 0, tzinfo=timezone.utc))

        code_only = _result(
            provider,
            ok=False,
            data=None,
            status=None,
            code="SOURCE_FETCH_OK",
            observed_at="2026-09-12T08:00:00Z",
        )
        assert snapshot_store.persist_source_result(code_only)["snapshot_id"] == snapshot_id
        code_row = _snapshot_row(conn, snapshot_id)
        assert code_row["source_status"] == "BLOCKED"
        assert code_row["source_code"] == "SOURCE_FETCH_OK"
        assert code_row["source_http_status"] is None
        _assert_observed_at(code_row, datetime(2026, 9, 12, 6, 0, tzinfo=timezone.utc))
        assert code_row["xmin"] != before["xmin"]

        changed = _result(
            provider,
            ok=True,
            data=None,
            status=200,
            code="SOURCE_FETCH_OK",
            observed_at="2026-09-12T09:00:00Z",
        )
        assert snapshot_store.persist_source_result(changed)["snapshot_id"] == snapshot_id
        changed_row = _snapshot_row(conn, snapshot_id)
        assert changed_row["source_status"] == "OK"
        assert changed_row["source_code"] == "SOURCE_FETCH_OK"
        assert changed_row["source_http_status"] == 200
        _assert_observed_at(changed_row, datetime(2026, 9, 12, 6, 0, tzinfo=timezone.utc))
        assert changed_row["xmin"] != code_row["xmin"]

        back_to_null = _result(
            provider,
            ok=False,
            data=None,
            status=None,
            code=None,
            observed_at="2026-09-12T10:00:00Z",
        )
        assert snapshot_store.persist_source_result(back_to_null)["snapshot_id"] == snapshot_id
        final_row = _snapshot_row(conn, snapshot_id)
        assert final_row["source_status"] == "BLOCKED"
        assert final_row["source_code"] is None
        assert final_row["source_http_status"] is None
        _assert_observed_at(final_row, datetime(2026, 9, 12, 6, 0, tzinfo=timezone.utc))
        assert final_row["xmin"] != changed_row["xmin"]
