"""20261208 bound-calibrator migration, only against disposable local PostgreSQL.

Skips unless WOW_TEST_POSTGRES_DSN names an opted-in local disposable database.
Proves the database derives the lower bound exactly as the Python mapper does,
ignores caller-supplied bounds, binds to one registration, stays immutable and
least-privilege, and rolls back to the 20261125 guard and view.
"""
from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest

from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn
from v17 import forward_bound_calibrator as fbc

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
BASE = MIGRATIONS / "20261125_v17_forward_evidence_lifecycle.sql"
VIEW_GRANTS = MIGRATIONS / "20261125_v17_forward_evidence_view_least_privilege.sql"
MIGRATION = MIGRATIONS / "20261208_v17_forward_evidence_bound_calibrator.sql"
ROLLBACK = MIGRATIONS / "20261208_v17_forward_evidence_bound_calibrator_rollback.sql"
SEED = MIGRATIONS / "20261208_v17_forward_bound_calibrators_nhl_ncaaf.sql"
SEED_ROLLBACK = MIGRATIONS / "20261208_v17_forward_bound_calibrators_nhl_ncaaf_rollback.sql"
SEEDED = {  # real production registrations (read 2026-12-08)
    "NCAAF_SELECTED_WILSON_LB_V1": ("c8eab69f-6c3a-468d-98d0-f3688531f9f9", "NCAAF",
                                    "NCAAF_RESULT_FORM_LOGIT_V1_60df3006e7113030_95b9969e143c",
                                    "2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b"),
    "NHL_SELECTED_WILSON_LB_V1": ("86fc62fd-7469-4971-9497-f9391b2efdd9", "NHL",
                                  "NHL_RS_LOGISTIC_V1-5528ab8891df79fd-b465c930454f",
                                  "f412153941de7ffd1a867cbd5b8290df4154fd525c570d2705b55566a67fb506"),
}
REG = "c11c3aff-0b9c-4247-9eff-48746324bec5"
VER = "NCAAB_RESULT_FORM_LOGIT_V1_c5e99b10dbb4b676_b465c930454f"
CHK = "c86e11cf76f07deca94b6e3fe539071487d052b2e4587f2a9ce9547805b07801"
OTHER = "00000000-0000-0000-0000-0000000000aa"
FROZEN = fbc.load_frozen(fbc.NCAAB_BOUND_CALIBRATOR_ID)
TABLES = ("public.wow_v17_forward_bound_calibrators", "public.wow_v17_forward_evidence_captures",
          "public.wow_v17_forward_evidence_settlements", "public.wow_v17_forward_evidence_registrations")


@pytest.fixture(scope="module")
def db():
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Disposable PostgreSQL unavailable")
    with psycopg.connect(require_disposable_local_postgres_dsn(dsn), autocommit=True, row_factory=dict_row) as conn:
        existing = [t for t in TABLES if conn.execute("select to_regclass(%s) as t", (t,)).fetchone()["t"]]
        assert not existing, "Refusing to touch existing DB objects"
        created_reject = conn.execute(
            "select to_regprocedure('public.wow_reject_immutable_mutation()') is null as missing").fetchone()["missing"]
        conn.execute("""
            do $$
            begin
              if not exists (select 1 from pg_roles where rolname='anon') then create role anon nologin; end if;
              if not exists (select 1 from pg_roles where rolname='authenticated') then
                create role authenticated nologin; end if;
              if not exists (select 1 from pg_roles where rolname='service_role') then
                create role service_role nologin bypassrls; end if;
            end $$;
        """)
        if created_reject:
            conn.execute("create function public.wow_reject_immutable_mutation() returns trigger language plpgsql"
                         " as $f$ begin raise exception 'IMMUTABLE_ROW'; end $f$")
        conn.execute(BASE.read_text())
        conn.execute(VIEW_GRANTS.read_text())
        registrations = [(REG, "NCAAB", VER, CHK), (OTHER, "NFL", "NFL_X_V1", "a" * 64)]
        registrations += [(reg, sport, ver, chk) for reg, sport, ver, chk in SEEDED.values()]
        for reg, sport, ver, chk in registrations:
            conn.execute(
                "insert into public.wow_v17_forward_evidence_registrations (registration_id, sport, league,"
                " market_family, cohort_role, outcome_space, model_family, candidate_table, candidate_id,"
                " model_artifact_version, artifact_checksum, freeze_policy) values (%s, %s, %s, 'OUTRIGHT_WINNER',"
                " 'EVALUATION', 'BINARY_HOME_AWAY', 'FAMILY_X', 'wow_d1_candidate_artifacts', 'c', %s, %s,"
                " 'FIRST_ELIGIBLE_CANDIDATE_FROZEN_V1')", (reg, sport, sport, ver, chk))
        _capture(conn, "pre-migration", 0.7, bound=None, include_bound_columns=False)
        with conn.transaction():
            conn.execute(MIGRATION.read_text())
        with conn.transaction():
            conn.execute(SEED.read_text())
        try:
            yield conn
        finally:
            conn.execute("reset role")
            conn.execute("drop view if exists public.wow_v17_forward_evidence_graded")
            for table in TABLES:
                conn.execute(f"drop table if exists {table} cascade")
            for fn in ("wow_v17_forward_bound_calibrator_guard", "wow_v17_forward_evidence_capture_guard",
                       "wow_v17_forward_evidence_registration_guard", "wow_v17_forward_evidence_settlement_guard"):
                conn.execute(f"drop function if exists public.{fn}()")
            if created_reject:
                conn.execute("drop function if exists public.wow_reject_immutable_mutation()")


def _capture(conn, event, home, *, bound="NCAAB_SELECTED_WILSON_LB_V1", reg=REG, ver=VER, chk=CHK,
             caller_side=None, caller_lower=None, include_bound_columns=True):
    columns = ("registration_id, official_event_id, event_start_time_utc, home_participant, away_participant,"
               " identity_provider, model_artifact_version, artifact_checksum, probabilities, features,"
               " feature_payload_sha256, source_history_digest, sport, league")
    values = [reg, event, "H", "A", "ESPN", ver, chk, json.dumps({"HOME": home, "AWAY": 1.0 - home}),
              json.dumps({"x": 1}), "%064x" % random.getrandbits(256), "2" * 64, "x", "x"]
    placeholders = "%s, %s, now() + interval '1 day', %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s"
    returning = ""
    if include_bound_columns:
        columns += ", bound_calibrator_id, selected_outcome, calibrated_lower_bound"
        placeholders += ", %s, %s, %s"
        values += [bound, caller_side, caller_lower]
        returning = " returning selected_outcome, calibrated_lower_bound"
    cursor = conn.execute(f"insert into public.wow_v17_forward_evidence_captures ({columns})"
                          f" values ({placeholders}){returning}", values)
    return cursor.fetchone() if returning else None


def test_seeded_calibrator_is_the_frozen_artifact(db):
    row = db.execute("select * from public.wow_v17_forward_bound_calibrators"
                     " where bound_calibrator_id = 'NCAAB_SELECTED_WILSON_LB_V1'").fetchone()
    assert row["bound_calibrator_id"] == "NCAAB_SELECTED_WILSON_LB_V1" and str(row["registration_id"]) == REG
    assert row["artifact_checksum"] == CHK and row["bins"] == FROZEN["bins"]
    assert row["bins_sha256"] == FROZEN["bins_sha256"] == fbc.bins_sha256(row["bins"])
    assert row["can_execute"] is False and row["probability_publishable"] is False
    pre = db.execute("select bound_calibrator_id, selected_outcome, calibrated_lower_bound"
                     " from public.wow_v17_forward_evidence_captures where official_event_id = 'pre-migration'").fetchone()
    assert pre == {"bound_calibrator_id": None, "selected_outcome": None, "calibrated_lower_bound": None}


def test_database_bound_equals_the_python_mapper(db):
    rng = random.Random(433)
    probes = [0.5, 0.5000001, 0.4999999, 0.03, 0.97, 0.999999, 0.000001]
    probes += [rng.random() * 0.998 + 0.001 for _ in range(300)]
    for i, home in enumerate(probes):
        got = _capture(db, f"probe-{i}", home)
        side, _, lower = fbc.lower_bound({"HOME": home, "AWAY": 1.0 - home}, FROZEN["bins"])
        assert (got["selected_outcome"], got["calibrated_lower_bound"]) == (side, lower), home


def test_caller_supplied_bounds_are_never_trusted(db):
    assert _capture(db, "forge-unbound", 0.7, bound=None, caller_side="HOME", caller_lower=0.99) == {
        "selected_outcome": None, "calibrated_lower_bound": None}
    got = _capture(db, "forge-bound", 0.7, caller_side="AWAY", caller_lower=0.99)
    assert got["selected_outcome"] == "HOME"
    assert got["calibrated_lower_bound"] == fbc.lower_bound({"HOME": 0.7, "AWAY": 0.3}, FROZEN["bins"])[2]


@pytest.mark.parametrize("kwargs,code", [
    ({"reg": OTHER, "ver": "NFL_X_V1", "chk": "a" * 64}, "FORWARD_BOUND_CALIBRATOR_REGISTRATION_MISMATCH"),
    ({"bound": "UNKNOWN_V1"}, "FORWARD_BOUND_CALIBRATOR_NOT_FOUND"),
])
def test_bound_binds_to_one_registration(db, kwargs, code):
    with pytest.raises(psycopg.Error, match=code):
        _capture(db, f"bad-{code}", 0.7, **kwargs)


@pytest.mark.parametrize("change,code", [
    ({"artifact_checksum": "b" * 64}, "FORWARD_BOUND_CALIBRATOR_ARTIFACT_MISMATCH"),
    ({"bins": [{**FROZEN["bins"][0], "wilson_lower": 1.2}, *FROZEN["bins"][1:]]}, "FORWARD_BOUND_CALIBRATOR_BIN_INVALID"),
    ({"bins": [{**FROZEN["bins"][0], "bin_index": 5}, *FROZEN["bins"][1:]]}, "FORWARD_BOUND_CALIBRATOR_BIN_INVALID"),
])
def test_calibrator_rows_are_validated(db, change, code):
    row = {"artifact_checksum": CHK, "bins": FROZEN["bins"], **change}
    with pytest.raises(psycopg.Error, match=code):
        db.execute("insert into public.wow_v17_forward_bound_calibrators (bound_calibrator_id, registration_id,"
                   " artifact_checksum, method, mapping, selected_side_rule, bins, bins_sha256, fit_provenance)"
                   " values ('X_V1', %s, %s, 'SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1', 'NEAREST_RAW_MEAN_V1',"
                   " 'HIGHER_PROBABILITY_TEAM_TIES_HOME_V1', %s::jsonb, %s, '{}'::jsonb)",
                   (REG, row["artifact_checksum"], json.dumps(row["bins"]), "0" * 64))


def test_calibrator_is_immutable_and_least_privilege(db):
    for statement in ("update public.wow_v17_forward_bound_calibrators set bins_sha256 = repeat('0', 64)",
                      "delete from public.wow_v17_forward_bound_calibrators"):
        with pytest.raises(psycopg.Error):
            db.execute(statement)
    privileges = db.execute("""
        select has_table_privilege('service_role', 'public.wow_v17_forward_bound_calibrators', 'select') as svc_select,
               has_table_privilege('service_role', 'public.wow_v17_forward_bound_calibrators', 'insert') as svc_insert,
               has_table_privilege('authenticated', 'public.wow_v17_forward_bound_calibrators', 'select') as auth_select,
               has_table_privilege('anon', 'public.wow_v17_forward_bound_calibrators', 'select') as anon_select,
               has_table_privilege('authenticated', 'public.wow_v17_forward_evidence_graded', 'select') as auth_view,
               has_table_privilege('service_role', 'public.wow_v17_forward_evidence_graded', 'insert') as svc_view_insert
    """).fetchone()
    assert privileges == {"svc_select": True, "svc_insert": False, "auth_select": False, "anon_select": False,
                          "auth_view": False, "svc_view_insert": False}


def test_graded_view_appends_the_bound_columns(db):
    columns = [r["column_name"] for r in db.execute(
        "select column_name from information_schema.columns where table_schema = 'public'"
        " and table_name = 'wow_v17_forward_evidence_graded' order by ordinal_position")]
    assert columns[-5:] == ["probability_publishable", "can_execute", "bound_calibrator_id",
                            "selected_outcome", "calibrated_lower_bound"]


@pytest.mark.parametrize("calibrator_id", sorted(SEEDED))
def test_seeded_nhl_and_ncaaf_calibrators_derive_the_python_bound(db, calibrator_id):
    reg, sport, ver, chk = SEEDED[calibrator_id]
    frozen = fbc.load_frozen(calibrator_id)
    row = db.execute("select * from public.wow_v17_forward_bound_calibrators where bound_calibrator_id = %s",
                     (calibrator_id,)).fetchone()
    assert str(row["registration_id"]) == reg and row["artifact_checksum"] == chk
    assert row["bins"] == frozen["bins"] and row["bins_sha256"] == frozen["bins_sha256"] == fbc.bins_sha256(row["bins"])
    rng = random.Random(1952 if sport == "NHL" else 1951)
    for i, home in enumerate([0.5, 0.03, 0.97] + [rng.random() * 0.998 + 0.001 for _ in range(100)]):
        got = _capture(db, f"{sport}-probe-{i}", home, bound=calibrator_id, reg=reg, ver=ver, chk=chk)
        side, _, lower = fbc.lower_bound({"HOME": home, "AWAY": 1.0 - home}, frozen["bins"])
        assert (got["selected_outcome"], got["calibrated_lower_bound"]) == (side, lower), home
    other = next(c for c in SEEDED if c != calibrator_id)
    with pytest.raises(psycopg.Error, match="FORWARD_BOUND_CALIBRATOR_REGISTRATION_MISMATCH"):
        _capture(db, f"{sport}-cross", 0.6, bound=other, reg=reg, ver=ver, chk=chk)


def test_seed_rollback_refuses_while_captures_reference_the_calibrators(db):
    with pytest.raises(psycopg.Error, match="FORWARD_BOUND_CALIBRATOR_IN_USE"):
        with db.transaction():
            db.execute(SEED_ROLLBACK.read_text())
    assert db.execute("select count(*) as n from public.wow_v17_forward_bound_calibrators").fetchone()["n"] == 3


def test_rollback_restores_the_original_objects_and_migration_reapplies(db):
    def guard_source():
        return db.execute("select prosrc from pg_proc where proname = 'wow_v17_forward_evidence_capture_guard'"
                          ).fetchone()["prosrc"]

    captures = db.execute("select count(*) as n from public.wow_v17_forward_evidence_captures").fetchone()["n"]
    with db.transaction():
        db.execute(ROLLBACK.read_text())
    original = BASE.read_text()
    assert guard_source().strip() in original
    assert db.execute("select to_regclass('public.wow_v17_forward_bound_calibrators') as t").fetchone()["t"] is None
    assert db.execute("select count(*) as n from public.wow_v17_forward_evidence_captures").fetchone()["n"] == captures
    columns = [r["column_name"] for r in db.execute(
        "select column_name from information_schema.columns where table_schema = 'public'"
        " and table_name = 'wow_v17_forward_evidence_graded' order by ordinal_position")]
    assert columns[-2:] == ["probability_publishable", "can_execute"]
    with db.transaction():
        db.execute(MIGRATION.read_text())
    assert db.execute("select count(*) as n from public.wow_v17_forward_bound_calibrators").fetchone()["n"] == 1


def test_grade_chronology_quarantines_latest_conflict_without_reselecting(db):
    """Exercise the exact proposed view migration on disposable PostgreSQL.

    Historical test fixtures intentionally bypass the server-clock insertion
    trigger only inside a rolled-back local transaction. No production path
    can backdate evidence. The original tables and grants must not change.
    """
    from datetime import datetime, timedelta, timezone

    migration = MIGRATIONS / "20261208_v17_forward_grade_chronology.sql"
    rollback = MIGRATIONS / "20261208_v17_forward_grade_chronology_rollback.sql"
    tip = datetime.now(timezone.utc) - timedelta(days=2)
    with db.transaction(force_rollback=True):
        db.execute("alter table public.wow_v17_forward_evidence_captures disable trigger trg_wow_v17_forward_evidence_capture_guard")
        def capture(event, at, start):
            return db.execute(
                "insert into public.wow_v17_forward_evidence_captures "
                "(registration_id,created_at,sport,league,official_event_id,event_start_time_utc,"
                "home_participant,away_participant,identity_provider,model_artifact_version,artifact_checksum,"
                "probabilities,features,feature_payload_sha256,source_history_digest) "
                "values (%s,%s,'NCAAB','NCAAB',%s,%s,'H','A','ESPN',%s,%s,"
                "'{\"HOME\":0.7,\"AWAY\":0.3}'::jsonb,'{}'::jsonb,%s,%s) returning capture_id",
                (REG, at, event, start, VER, CHK, "%064x" % random.getrandbits(256), "2" * 64),
            ).fetchone()["capture_id"]

        def settle(event, outcome="HOME"):
            return db.execute(
                "insert into public.wow_v17_forward_evidence_settlements "
                "(sport,league,official_event_id,event_start_time_utc,outcome,settlement_source,source_retrieved_at) "
                "values ('NCAAB','NCAAB',%s,%s,%s,'OFFICIAL_ESPN',%s) returning settlement_id",
                (event, tip, outcome, tip + timedelta(hours=3)),
            ).fetchone()["settlement_id"]

        clean_id = capture("chronology-clean", tip-timedelta(hours=1), tip)
        clean_settlement = settle("chronology-clean")
        # A valid earlier forecast exists, but a newer forecast uses a later
        # recorded start and is even after the settlement clock. Never reselect.
        capture("chronology-late", tip-timedelta(hours=2), tip)
        late_id = capture("chronology-late", tip+timedelta(minutes=10), tip+timedelta(hours=2))
        settle("chronology-late")
        # Even if both captures predate actual settlement clock, disagreement
        # on start time is not attested source chronology.
        capture("chronology-mismatch", tip-timedelta(hours=3), tip)
        mismatch_id = capture("chronology-mismatch", tip-timedelta(hours=1), tip+timedelta(hours=1))
        settle("chronology-mismatch")
        # A later pregame capture that matches the final scheduled clock is OK.
        capture("chronology-rescheduled", tip-timedelta(hours=3), tip+timedelta(hours=1))
        final_id = capture("chronology-rescheduled", tip-timedelta(hours=1), tip)
        final_settlement = settle("chronology-rescheduled")
        capture("chronology-void", tip-timedelta(hours=1), tip)
        settle("chronology-void", "VOID")
        db.execute("alter table public.wow_v17_forward_evidence_captures enable trigger trg_wow_v17_forward_evidence_capture_guard")

        def grades():
            return {r["official_event_id"]: (r["capture_id"], r["settlement_id"])
                    for r in db.execute("select official_event_id,capture_id,settlement_id "
                                        "from public.wow_v17_forward_evidence_graded "
                                        "where registration_id=%s and official_event_id like 'chronology-%%'", (REG,))}
        original = grades()
        assert len(original) == 4
        assert original["chronology-late"][0] == late_id
        assert original["chronology-mismatch"][0] == mismatch_id
        before = db.execute("select count(*) as n from public.wow_v17_forward_evidence_captures").fetchone()["n"]
        db.execute(migration.read_text())
        assert grades() == {
            "chronology-clean": (clean_id, clean_settlement),
            "chronology-rescheduled": (final_id, final_settlement),
        }
        assert db.execute("select count(*) as n from public.wow_v17_forward_evidence_captures").fetchone()["n"] == before
        assert db.execute("select reloptions from pg_class where oid = 'public.wow_v17_forward_evidence_graded'::regclass").fetchone()["reloptions"] == ["security_invoker=true"]
        assert db.execute("select has_table_privilege('anon','public.wow_v17_forward_evidence_graded','select') as a,"
                          "has_table_privilege('authenticated','public.wow_v17_forward_evidence_graded','select') as u,"
                          "has_table_privilege('service_role','public.wow_v17_forward_evidence_graded','select') as s,"
                          "has_table_privilege('service_role','public.wow_v17_forward_evidence_graded','insert') as w").fetchone() == {
                              "a": False, "u": False, "s": True, "w": False}
        db.execute(rollback.read_text())
        assert grades() == original
        db.execute(migration.read_text())
        assert len(grades()) == 2
