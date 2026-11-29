"""Database-backed proof that team-event fail-closed evidence survives jsonb.

The in-process fake in ``v17/test_team_event_request_runtime.py`` models a
PostgREST table with Python objects; it cannot prove that PostgreSQL keeps the
nested evidence blocks through a real ``jsonb`` column, nor that the production
reconciliation read sees what the database actually stored. This module
provisions the table contract ``persist_row_detail`` depends on, drives the real
``persist_row_detail`` and ``read_row_detail_page`` through a minimal
psycopg-backed PostgREST adapter, and inspects the stored jsonb directly.

Two supported targets, as in ``test_v17_basketball_calibrator_rpc_postgres.py``:

* ``WOW_TEST_POSTGRES_DSN`` -- an authorized disposable database (CI service
  container or a scratch project).
* the local ``pgserver`` package -- a throwaway PostgreSQL cluster started by the
  test.

When neither is available the module skips with an explicit reason; it never
reports a pass without touching a database.

This repository carries no migration for the row-detail table (it lives in the
governed Supabase project), so the test provisions exactly the columns the
production reader selects. It claims the persistence contract, not the deployed
schema.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

psycopg = pytest.importorskip(
    "psycopg", reason="psycopg is required for database-backed persistence proof"
)
from psycopg.rows import dict_row  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from v17.daily_response_contract import (  # noqa: E402
    DAILY_ROW_DETAIL_TABLE,
    persist_row_detail,
    read_row_detail_page,
)

ROW_DETAIL_DDL = f"""
create table if not exists public.{DAILY_ROW_DETAIL_TABLE} (
  run_id text not null,
  row_index integer not null,
  lane text,
  row_status text,
  identity jsonb not null default '{{}}'::jsonb,
  detail jsonb not null,
  captured_at timestamptz not null,
  primary key (run_id, row_index)
);
"""

READER_COLUMNS = {
    "run_id",
    "row_index",
    "lane",
    "row_status",
    "identity",
    "detail",
    "captured_at",
}


class _PgPostgrest:
    """Minimal PostgREST-shaped adapter over a real psycopg connection.

    Only the surface the production persistence code calls is implemented, and
    every value crosses the boundary as real SQL: ``detail`` is written as jsonb
    and read back as a decoded object.
    """

    def __init__(self, conn) -> None:
        self._conn = conn
        self._state: dict[str, object] = {}

    def table(self, name):
        assert name == DAILY_ROW_DETAIL_TABLE
        self._state = {
            "op": None,
            "columns": None,
            "payload": None,
            "on_conflict": None,
            "run_id": None,
            "order": None,
            "start": 0,
            "end": None,
        }
        return self

    def upsert(self, payload, on_conflict=None):
        state = self._state
        state["op"] = "upsert"
        state["payload"] = list(payload)
        state["on_conflict"] = on_conflict
        return self

    def select(self, columns):
        state = self._state
        state["op"] = "select"
        state["columns"] = [column.strip() for column in str(columns).split(",")]
        return self

    def eq(self, column, value):
        assert column == "run_id"
        self._state["run_id"] = value
        return self

    def order(self, column, **_kwargs):
        assert column == "row_index"
        self._state["order"] = column
        return self

    def range(self, start, end):
        self._state["start"] = int(start)
        self._state["end"] = int(end)
        return self

    def limit(self, count):
        self._state["start"] = 0
        self._state["end"] = int(count) - 1
        return self

    def execute(self):
        state = self._state
        if state["op"] == "upsert":
            assert state["on_conflict"] == "run_id,row_index"
            for row in state["payload"]:
                self._conn.execute(
                    f"insert into public.{DAILY_ROW_DETAIL_TABLE}"
                    " (run_id, row_index, lane, row_status, identity, detail, captured_at)"
                    " values (%s, %s, %s, %s, %s, %s, %s)"
                    " on conflict (run_id, row_index) do update set"
                    " lane = excluded.lane,"
                    " row_status = excluded.row_status,"
                    " identity = excluded.identity,"
                    " detail = excluded.detail,"
                    " captured_at = excluded.captured_at",
                    (
                        row["run_id"],
                        row["row_index"],
                        row.get("lane"),
                        row.get("row_status"),
                        Jsonb(row.get("identity") or {}),
                        Jsonb(row["detail"]),
                        row["captured_at"],
                    ),
                )
            return SimpleNamespace(data=[])

        columns = state["columns"]
        assert columns and set(columns) <= READER_COLUMNS, columns
        sql = (
            f"select {', '.join(columns)} from public.{DAILY_ROW_DETAIL_TABLE}"
            " where run_id = %s"
        )
        if state["order"]:
            sql += f" order by {state['order']}"
        params: tuple[object, ...] = (state["run_id"],)
        if state["end"] is not None:
            sql += " limit %s offset %s"
            params += (state["end"] - state["start"] + 1, state["start"])
        return SimpleNamespace(
            data=[dict(row) for row in self._conn.execute(sql, params).fetchall()]
        )


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    server = None
    if not dsn:
        try:
            import pgserver
        except ImportError:  # pragma: no cover - environment dependent
            pytest.skip(
                "WOW_TEST_POSTGRES_UNAVAILABLE: set WOW_TEST_POSTGRES_DSN to an "
                "authorized disposable PostgreSQL database or install the pgserver "
                "test package"
            )
        server = pgserver.get_server(
            str(tmp_path_factory.mktemp("pgdata")), cleanup_mode=None
        )
        dsn = server.get_uri()
    try:
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
            conn.execute(ROW_DETAIL_DDL)
        yield dsn
    finally:
        if server is not None:
            server.cleanup()


@pytest.fixture()
def conn(cluster):
    with psycopg.connect(cluster, autocommit=True, row_factory=dict_row) as connection:
        connection.execute(f"delete from public.{DAILY_ROW_DETAIL_TABLE}")
        yield connection


def _fail_closed_row(monkeypatch):
    """Build the real NHL fail-closed detail and wrap it as a terminal row.

    The fixtures come from the unit module so this proof cannot drift from the
    path the engine actually runs; only the store underneath differs.
    """
    from fastapi import HTTPException

    from v17 import team_event_request_runtime as team_event_module
    from v17.daily_snapshot_runtime import _terminal_row
    from v17.team_event_request_runtime import score_team_event_request
    from v17.test_team_event_request_runtime import (
        _FakeEventApi,
        _NHL_EVENT_ID,
        _SourceSession,
        _nhl_request,
    )

    req, _start = _nhl_request(capture_official_source=False)
    session = _SourceSession(error=AssertionError("persistence must not fetch"))
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    detail = exc_info.value.detail

    row = _terminal_row(
        "MONEYLINE",
        {
            "official_event_id": _NHL_EVENT_ID,
            "sport": "NHL",
            "can_execute": False,
        },
        detail,
        {
            "final_terminal": "HELD",
            "stages": ["EVENT_IDENTITY", "SPORT_MODEL_SELECTED"],
            "can_execute": False,
        },
    )
    assert session.calls == []
    assert row["row_status"] == "HELD"
    assert row["probability_publishable"] is False
    return row


REQUEST_CONTEXT = {
    "requested_slate_date": "2026-11-04",
    "requested_timezone": "America/Chicago",
    "caller_class": "V17_DAILY_ACTION",
    "can_execute": False,
}


def test_fail_closed_evidence_blocks_survive_the_jsonb_round_trip(conn, monkeypatch):
    """Real write, real jsonb column, real paged read-back: nothing is dropped."""
    row = _fail_closed_row(monkeypatch)
    db = _PgPostgrest(conn)

    receipt = persist_row_detail(
        db, run_id="v17-nhl-held-pg", rows=[row], request_context=REQUEST_CONTEXT
    )
    assert receipt["status"] == "PERSISTED"
    assert receipt["rows_persisted"] == 1
    assert receipt["detail_available"] is True
    assert receipt["blockers"] == []

    page = read_row_detail_page(db, run_id="v17-nhl-held-pg")
    assert page["status"] == "OK"
    assert page["returned"] == 1
    stored = page["rows"][0]

    assert stored["row_status"] == "HELD"
    assert stored["lane"] == "MONEYLINE"
    # The whole detail survives jsonb exactly, not merely the two evidence keys.
    assert stored["detail"] == {**row, "daily_request_context": REQUEST_CONTEXT}

    result = stored["detail"]["result"]
    assert result["official_source"] == row["result"]["official_source"]
    assert result["team_event_capability"] == row["result"]["team_event_capability"]
    assert result["code"] == row["result"]["code"]
    assert result["probability_publishable"] is False
    assert stored["detail"]["can_execute"] is False
    assert stored["captured_at"] is not None

    source = result["official_source"]
    assert source["status"] == "HELD"
    assert source["hold_code"] == "NHL_SOURCE_CAPTURE_NOT_REQUESTED"
    assert result["team_event_capability"]["blocker"] == (
        "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"
    )


def test_persisted_blocks_are_jsonb_objects_not_strings(conn, monkeypatch):
    """The evidence must be queryable jsonb, not an opaque serialized blob.

    A store that escaped the detail into a JSON string would satisfy dict
    equality after a decode but would break every SQL consumer of the ledger.
    """
    row = _fail_closed_row(monkeypatch)
    persist_row_detail(
        _PgPostgrest(conn),
        run_id="v17-nhl-held-jsonb",
        rows=[row],
        request_context=REQUEST_CONTEXT,
    )

    proof = conn.execute(
        f"""
        select jsonb_typeof(detail) as detail_type,
               jsonb_typeof(detail -> 'result') as result_type,
               jsonb_typeof(detail -> 'result' -> 'official_source') as source_type,
               jsonb_typeof(detail -> 'result' -> 'team_event_capability') as capability_type,
               detail -> 'result' ->> 'code' as code,
               detail -> 'result' -> 'official_source' ->> 'status' as source_status,
               detail -> 'result' -> 'official_source' ->> 'hold_code' as hold_code,
               (detail -> 'result' ->> 'probability_publishable')::boolean as publishable,
               (detail ->> 'can_execute')::boolean as can_execute
          from public.{DAILY_ROW_DETAIL_TABLE}
         where run_id = %s
        """,
        ("v17-nhl-held-jsonb",),
    ).fetchone()

    assert proof["detail_type"] == "object"
    assert proof["result_type"] == "object"
    assert proof["source_type"] == "object"
    assert proof["capability_type"] == "object"
    assert proof["code"] == row["result"]["code"]
    assert proof["source_status"] == "HELD"
    assert proof["hold_code"] == "NHL_SOURCE_CAPTURE_NOT_REQUESTED"
    assert proof["publishable"] is False
    assert proof["can_execute"] is False


def test_repersisting_a_run_replaces_detail_without_duplicating_rows(conn, monkeypatch):
    """The governed upsert key is real: a re-run cannot fork a run's evidence."""
    row = _fail_closed_row(monkeypatch)
    db = _PgPostgrest(conn)

    first = persist_row_detail(
        db, run_id="v17-nhl-held-twice", rows=[row], request_context=REQUEST_CONTEXT
    )
    second = persist_row_detail(
        db,
        run_id="v17-nhl-held-twice",
        rows=[{**row, "row_status": "HELD"}],
        request_context={**REQUEST_CONTEXT, "caller_class": "RETRY"},
    )
    assert first["status"] == second["status"] == "PERSISTED"

    stored_rows = conn.execute(
        f"select count(*) as total from public.{DAILY_ROW_DETAIL_TABLE}"
        " where run_id = %s",
        ("v17-nhl-held-twice",),
    ).fetchone()["total"]
    assert stored_rows == 1

    page = read_row_detail_page(db, run_id="v17-nhl-held-twice")
    assert page["returned"] == 1
    stored = page["rows"][0]["detail"]
    assert stored["daily_request_context"]["caller_class"] == "RETRY"
    assert stored["result"]["official_source"] == row["result"]["official_source"]
    assert stored["result"]["team_event_capability"] == row["result"]["team_event_capability"]


@pytest.mark.parametrize("nonfinite", [float("nan"), float("inf"), float("-inf")])
def test_real_jsonb_rejects_non_finite_evidence_fail_closed(conn, nonfinite):
    """Database parity for the in-process fake's non-finite contract.

    The unit test proves the fake rejects a jsonb-incompatible number; this
    proves PostgreSQL itself does, and that the failure stays a typed,
    non-silent persistence result rather than a partial write.
    """
    from v17.daily_snapshot_runtime import _terminal_row

    row = _terminal_row(
        "MONEYLINE",
        {"sport": "NHL", "can_execute": False},
        {
            "official_source": {"nonfinite_evidence": nonfinite},
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        },
        {"final_terminal": "HELD", "can_execute": False},
    )

    receipt = persist_row_detail(
        _PgPostgrest(conn), run_id="v17-nhl-invalid-jsonb", rows=[row]
    )

    assert receipt["status"] == "PERSISTENCE_UNAVAILABLE"
    assert receipt["detail_available"] is False
    assert receipt["rows_persisted"] == 0
    assert receipt["can_execute"] is False
    assert receipt["blockers"][0].startswith(
        "DAILY_ROW_DETAIL_PERSISTENCE_UNAVAILABLE:"
    )
    stored = conn.execute(
        f"select count(*) as total from public.{DAILY_ROW_DETAIL_TABLE}"
    ).fetchone()["total"]
    assert stored == 0
