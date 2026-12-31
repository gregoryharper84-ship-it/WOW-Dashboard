"""The offer board table refuses bad, late, edited or deleted rows (disposable local PostgreSQL only)."""
from __future__ import annotations

from datetime import timedelta
import os
from pathlib import Path

import pytest

from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "migrations"
MIGRATION, ROLLBACK = ROOT / "20261231_v17_nba_points_offer_boards.sql", ROOT / "20261231_v17_nba_points_offer_boards_rollback.sql"
TABLE = "public.wow_v17_nba_points_offer_boards"


@pytest.fixture()
def db():
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Disposable PostgreSQL unavailable")
    with psycopg.connect(require_disposable_local_postgres_dsn(dsn), autocommit=True, row_factory=dict_row) as conn:
        assert conn.execute("select to_regclass(%s) t", (TABLE,)).fetchone()["t"] is None, "Refusing to touch existing DB objects"
        for role in ("anon", "authenticated", "service_role"):
            if not conn.execute("select 1 from pg_roles where rolname=%s", (role,)).fetchone():
                conn.execute(f"create role {role} nologin" + (" bypassrls" if role == "service_role" else ""))
        conn.execute(MIGRATION.read_text())
        try:
            yield conn
        finally:
            conn.execute("reset role"); conn.execute(ROLLBACK.read_text())
            assert conn.execute("select to_regclass(%s) t", (TABLE,)).fetchone()["t"] is None


def insert(db, *, tip_in=30, lead=1, quote_age=60, offer=None, **change):
    now = db.execute("select clock_timestamp() t").fetchone()["t"]
    fetched = now - timedelta(seconds=lead)
    one = {"book": "dk", "player": "A B", "line": 14.5, "over_price": -115, "under_price": 100, "identity": "MATCHED_STARTER",
           "nba_person_id": "77", "team": "ATL", "lineup_status": "confirmed",
           "market_last_update": (fetched - timedelta(seconds=quote_age)).isoformat()}
    held = {**one, "player": "C D", "identity": "PLAYER_NOT_IN_LINEUP", "nba_person_id": None}
    row = {"board_sha256": "a" * 64, "received_at": now - timedelta(days=9), "event_id": "NBA:0022600471", "propline_event_id": "1",
           "official_tip": now + timedelta(minutes=tip_in), "official_tip_receipt": Jsonb({}), "source": "PROPLINE_NBA_EVENT_ODDS_V1",
           "odds_sha256": "b" * 64, "odds_bytes": 10, "odds_fetched_at": fetched, "lineup_sha256": "c" * 64, "lineup_fetched_at": fetched,
           "offers": [{**one, **(offer or {})}, held], "offer_count": 2, "matched_player_count": 1, "excluded": [], "frozen_at": now,
           "evidence_version": "NBA_POINTS_OFFER_BOARD_V1", "can_execute": False, **change}
    row = {k: Jsonb(v) if isinstance(v, list) else v for k, v in row.items()}
    db.execute(f"insert into {TABLE} ({','.join(row)}) values ({','.join(['%s'] * len(row))}) on conflict (board_sha256) do nothing", list(row.values()))
    return now


def test_service_role_inserts_once_and_the_database_sets_the_clock(db):
    db.execute("set role service_role")
    now = insert(db); insert(db)
    rows = db.execute(f"select * from {TABLE}").fetchall()
    assert len(rows) == 1 and rows[0]["received_at"] >= now and rows[0]["offers"][0]["line"] == 14.5


@pytest.mark.parametrize("change", [
    {"tip_in": 0}, {"tip_in": -5}, {"lead": -60}, {"quote_age": -5}, {"offers": [], "offer_count": 0}, {"offer_count": 3},
    {"matched_player_count": 2}, {"can_execute": True}, {"offer": {"line": None}}, {"offer": {"line": -1}}, {"offer": {"over_price": 50}},
    {"offer": {"under_price": "x"}}, {"offer": {"book": ""}}, {"offer": {"player": None}}, {"offer": {"nba_person_id": None}},
    {"offer": {"nba_person_id": "x1"}}, {"offer": {"identity": "PLAYER_NOT_IN_LINEUP"}}, {"offer": {"identity": None}},
    {"offer": {"market_last_update": None}}, {"event_id": "991179"}, {"source": "OTHER"},
])
def test_bad_or_late_rows_are_refused(db, change):
    with pytest.raises(psycopg.Error):
        insert(db, **change)
    assert db.execute(f"select count(*) n from {TABLE}").fetchone()["n"] == 0


@pytest.mark.parametrize("frozen_after_tip", [0, 2])
def test_a_row_frozen_or_fetched_after_tip_is_refused_even_when_received_before_it(db, frozen_after_tip):
    """Received one second before tip, while the writer's clocks already read tip or later."""
    now = db.execute("select clock_timestamp() t").fetchone()["t"]
    tip = now + timedelta(seconds=1)
    clocks = {"official_tip": tip, "frozen_at": tip + timedelta(seconds=frozen_after_tip)}
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(db, **clocks)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(db, **clocks, odds_fetched_at=clocks["frozen_at"])
    insert(db, official_tip=tip + timedelta(seconds=20))
    assert db.execute(f"select count(*) n from {TABLE}").fetchone()["n"] == 1


AMBIGUOUS = {"book": "dk", "player": "A B", "line": 9.5, "reason": "QUOTE_AMBIGUOUS"}


def test_a_row_may_hold_only_excluded_quotes_but_never_nothing(db):
    insert(db, offers=[], offer_count=0, matched_player_count=0, excluded=[AMBIGUOUS])
    assert db.execute(f"select excluded from {TABLE}").fetchone()["excluded"] == [AMBIGUOUS]


@pytest.mark.parametrize("change", [
    {"quote_age": 600}, {"offers": [], "offer_count": 0, "matched_player_count": 0}, {"offer": {"lineup_status": None}},
    {"offer": {"lineup_status": "questionable"}}, {"excluded": [{**AMBIGUOUS, "reason": "OTHER"}]}, {"excluded": [{"book": "dk"}]},
    {"excluded": [{**AMBIGUOUS, "over_price": -110}]}, {"offer": {"player": "C D"}, "repeat": True},
])
def test_stale_unclear_or_repeated_quotes_are_refused(db, change):
    change = dict(change); change.pop("repeat", None)
    with pytest.raises(psycopg.Error):
        insert(db, **change)
    assert db.execute(f"select count(*) n from {TABLE}").fetchone()["n"] == 0


@pytest.mark.parametrize("statement", [f"update {TABLE} set odds_bytes=1", f"delete from {TABLE}", f"truncate {TABLE}"])
def test_rows_cannot_be_edited_even_by_the_table_owner(db, statement):
    insert(db)
    with pytest.raises(psycopg.Error, match="IMMUTABLE"):
        db.execute(statement)
    db.execute("set role service_role")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(statement)


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_client_roles_have_no_access(db, role):
    db.execute(f"set role {role}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(f"select 1 from {TABLE}")
