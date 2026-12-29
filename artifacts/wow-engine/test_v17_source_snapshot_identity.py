import hashlib
import json
import os
import uuid
from contextlib import suppress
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


class _Connection:
    def __init__(self):
        self.statements = []
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.statements.append((" ".join(sql.split()), params))

    def commit(self):
        self.committed = True


def _result(provider, observed_at, *, ok=True, data=None, status=None, code=None):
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


def test_source_snapshot_replay_sql_omits_observed_at_and_guards_unchanged_update(monkeypatch):
    result = _result(
        "SPORTSDATAIO",
        "2026-09-12T04:00:00Z",
        data=[{"PlayerID": 1, "Status": "Questionable"}],
        status=200,
        code="SOURCE_FETCH_OK",
    )
    conn = _Connection()
    monkeypatch.setattr(snapshot_store, "database_url", lambda: "postgresql://unused")
    monkeypatch.setattr(snapshot_store.psycopg, "connect", lambda url: conn)

    receipt = snapshot_store.persist_source_result(result)

    sql, params = conn.statements[0]
    lowered = sql.lower()
    assert "insert into wow_scout.source_snapshots" in lowered
    assert "on conflict (snapshot_id) do update set" in lowered
    update_clause = lowered.split("on conflict (snapshot_id) do update set", 1)[1].split(" where ", 1)[0]
    assert "observed_at=excluded.observed_at" in update_clause
    where_clause = lowered.split(" where ", 1)[1]
    assert "excluded.observed_at >= wow_scout.source_snapshots.observed_at and (" in where_clause
    assert "observed_at is distinct from" not in where_clause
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


def _assert_observed_at(row, hour):
    assert row["observed_at"].astimezone(timezone.utc) == datetime(
        2026, 9, 12, hour, tzinfo=timezone.utc
    )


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
        with suppress(Exception):
            with psycopg.connect(dsn, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "delete from wow_scout.source_snapshots where provider = %s",
                        (provider,),
                    )


@requires_postgres
def test_source_snapshot_upsert_postgres_identical_replay_is_noop(snapshot_pg):
    dsn, provider = snapshot_pg
    first = _result(
        provider,
        "2026-09-12T04:00:00Z",
        data=[{"PlayerID": 1, "Status": "Questionable"}],
        status=200,
        code="SOURCE_FETCH_OK",
    )
    snapshot_id = snapshot_store.persist_source_result(first)["snapshot_id"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        before = _snapshot_row(conn, snapshot_id)
        _assert_observed_at(before, 4)
        assert before["source_status"] == "OK"
        assert before["source_code"] == "SOURCE_FETCH_OK"
        assert before["source_http_status"] == 200
        assert before["payload"] == [{"PlayerID": 1, "Status": "Questionable"}]
        assert before["prediction_authority"] is False
        assert before["can_execute"] is False

        replay = _result(
            provider,
            "2026-09-12T05:00:00Z",
            data=[{"PlayerID": 1, "Status": "Questionable"}],
            status=200,
            code="SOURCE_FETCH_OK",
        )
        assert snapshot_store.persist_source_result(replay)["snapshot_id"] == snapshot_id
        after_replay = _snapshot_row(conn, snapshot_id)
        _assert_observed_at(after_replay, 4)
        assert after_replay["xmin"] == before["xmin"]
        assert after_replay["payload_hash"] == before["payload_hash"]


@requires_postgres
def test_source_snapshot_upsert_postgres_handles_null_fields_and_changed_updates(snapshot_pg):
    dsn, provider = snapshot_pg
    first = _result(provider, "2026-09-12T06:00:00Z", ok=False)
    snapshot_id = snapshot_store.persist_source_result(first)["snapshot_id"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        before = _snapshot_row(conn, snapshot_id)
        _assert_observed_at(before, 6)
        assert before["source_status"] == "BLOCKED"
        assert before["source_code"] is None
        assert before["source_http_status"] is None
        assert before["payload"] is None

        replay = _result(provider, "2026-09-12T07:00:00Z", ok=False)
        assert snapshot_store.persist_source_result(replay)["snapshot_id"] == snapshot_id
        after_replay = _snapshot_row(conn, snapshot_id)
        assert after_replay["xmin"] == before["xmin"]
        assert after_replay["payload_hash"] == before["payload_hash"]
        _assert_observed_at(after_replay, 6)

        code_only = _result(provider, "2026-09-12T08:00:00Z", ok=False, code="SOURCE_FETCH_OK")
        assert snapshot_store.persist_source_result(code_only)["snapshot_id"] == snapshot_id
        code_row = _snapshot_row(conn, snapshot_id)
        assert code_row["source_status"] == "BLOCKED"
        assert code_row["source_code"] == "SOURCE_FETCH_OK"
        assert code_row["source_http_status"] is None
        _assert_observed_at(code_row, 8)
        assert code_row["xmin"] != before["xmin"]

        changed = _result(provider, "2026-09-12T09:00:00Z", status=200, code="SOURCE_FETCH_OK")
        assert snapshot_store.persist_source_result(changed)["snapshot_id"] == snapshot_id
        changed_row = _snapshot_row(conn, snapshot_id)
        assert changed_row["source_status"] == "OK"
        assert changed_row["source_code"] == "SOURCE_FETCH_OK"
        assert changed_row["source_http_status"] == 200
        _assert_observed_at(changed_row, 9)
        assert changed_row["xmin"] != code_row["xmin"]

        back_to_null = _result(provider, "2026-09-12T10:00:00Z", ok=False)
        assert snapshot_store.persist_source_result(back_to_null)["snapshot_id"] == snapshot_id
        final_row = _snapshot_row(conn, snapshot_id)
        assert final_row["source_status"] == "BLOCKED"
        assert final_row["source_code"] is None
        assert final_row["source_http_status"] is None
        _assert_observed_at(final_row, 10)
        assert final_row["xmin"] != changed_row["xmin"]


@requires_postgres
def test_source_snapshot_blocked_to_ok_transition_read_path_chronology_and_freshness(snapshot_pg):
    """Review 7832519107: BLOCKED->OK (and reverse) advances observed_at monotonically.

    A post-cutoff BLOCKED->OK transition must not retroactively look pre-cutoff,
    must satisfy post-transition freshness reads, and an out-of-order replay
    must never move observed_at backwards.
    """
    dsn, provider = snapshot_pg
    cutoff = "2026-09-12T08:30:00Z"
    pre_cutoff_blocked = _result(
        provider, "2026-09-12T06:00:00Z", ok=False, data=[], status=504, code="UPSTREAM_TIMEOUT"
    )
    snapshot_id = snapshot_store.persist_source_result(pre_cutoff_blocked)["snapshot_id"]

    with psycopg.connect(dsn, autocommit=True) as conn:
        # Post-cutoff BLOCKED -> OK recovery with identical empty payload hash.
        post_cutoff_ok = _result(
            provider, "2026-09-12T09:00:00Z", ok=True, data=[], status=200, code="SOURCE_FETCH_OK"
        )
        assert snapshot_store.persist_source_result(post_cutoff_ok)["snapshot_id"] == snapshot_id

        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            # Read-path cutoff query: post-cutoff OK must NOT appear as <= cutoff.
            cur.execute(
                """
                select snapshot_id, observed_at, source_status
                  from wow_scout.source_snapshots
                 where provider = %s
                   and sport_key = 'americanfootball_nfl'
                   and source_status = 'OK'
                   and observed_at <= %s::timestamptz
                """,
                (provider, cutoff),
            )
            assert cur.fetchall() == []

            # Read-path freshness query: post-cutoff OK IS fresh (>= cutoff).
            cur.execute(
                """
                select snapshot_id, observed_at, source_status
                  from wow_scout.source_snapshots
                 where provider = %s
                   and sport_key = 'americanfootball_nfl'
                   and source_status = 'OK'
                   and observed_at >= %s::timestamptz
                 order by observed_at desc
                """,
                (provider, cutoff),
            )
            fresh_rows = cur.fetchall()
            assert len(fresh_rows) == 1
            assert fresh_rows[0]["snapshot_id"] == snapshot_id
            _assert_observed_at(fresh_rows[0], 9)

        # Identical OK replay at 10:00Z remains a zero-write no-op (xmin unchanged, observed_at=09:00Z).
        ok_before = _snapshot_row(conn, snapshot_id)
        identical_ok_replay = _result(
            provider, "2026-09-12T10:00:00Z", ok=True, data=[], status=200, code="SOURCE_FETCH_OK"
        )
        snapshot_store.persist_source_result(identical_ok_replay)
        ok_after = _snapshot_row(conn, snapshot_id)
        assert ok_after["xmin"] == ok_before["xmin"]
        _assert_observed_at(ok_after, 9)

        # Reverse transition OK -> BLOCKED at 11:00Z advances observed_at to 11:00Z.
        later_blocked = _result(
            provider, "2026-09-12T11:00:00Z", ok=False, data=[], status=503, code="UPSTREAM_UNAVAILABLE"
        )
        snapshot_store.persist_source_result(later_blocked)
        blocked_row = _snapshot_row(conn, snapshot_id)
        assert blocked_row["source_status"] == "BLOCKED"
        _assert_observed_at(blocked_row, 11)

        # Out-of-order late-arriving older OK (07:00Z) must NOT overwrite newer BLOCKED (11:00Z):
        # preserves newer state+time together as a zero-write no-op (review 7849810535).
        out_of_order_ok = _result(
            provider, "2026-09-12T07:00:00Z", ok=True, data=[], status=200, code="SOURCE_FETCH_OK"
        )
        snapshot_store.persist_source_result(out_of_order_ok)
        mono_row = _snapshot_row(conn, snapshot_id)
        assert mono_row["source_status"] == "BLOCKED"
        assert mono_row["source_code"] == "UPSTREAM_UNAVAILABLE"
        assert mono_row["source_http_status"] == 503
        assert mono_row["xmin"] == blocked_row["xmin"]
        _assert_observed_at(mono_row, 11)

        # Equal-timestamp conflict (11:00Z BLOCKED -> 11:00Z OK) explicitly supersedes
        # (last-writer-wins at equal observed_at), while identical replay stays zero-write.
        same_ts_ok = _result(
            provider, "2026-09-12T11:00:00Z", ok=True, data=[], status=200, code="SOURCE_FETCH_OK"
        )
        snapshot_store.persist_source_result(same_ts_ok)
        eq_row = _snapshot_row(conn, snapshot_id)
        assert eq_row["source_status"] == "OK"
        assert eq_row["source_code"] == "SOURCE_FETCH_OK"
        assert eq_row["source_http_status"] == 200
        assert eq_row["xmin"] != blocked_row["xmin"]
        _assert_observed_at(eq_row, 11)

        # Identical replay at equal timestamp remains a zero-write no-op.
        snapshot_store.persist_source_result(same_ts_ok)
        eq_replay = _snapshot_row(conn, snapshot_id)
        assert eq_replay["xmin"] == eq_row["xmin"]
        _assert_observed_at(eq_replay, 11)

        # Reverse out-of-order direction: late-arriving older BLOCKED (08:00Z) must NOT
        # overwrite newer OK (11:00Z) — preserves newer state+time with zero write.
        out_of_order_blocked = _result(
            provider, "2026-09-12T08:00:00Z", ok=False, data=[], status=503, code="UPSTREAM_UNAVAILABLE"
        )
        snapshot_store.persist_source_result(out_of_order_blocked)
        rev_row = _snapshot_row(conn, snapshot_id)
        assert rev_row["source_status"] == "OK"
        assert rev_row["source_code"] == "SOURCE_FETCH_OK"
        assert rev_row["source_http_status"] == 200
        assert rev_row["xmin"] == eq_row["xmin"]
        _assert_observed_at(rev_row, 11)
