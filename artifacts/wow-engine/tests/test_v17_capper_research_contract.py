"""Existing full-coverage engine shard exercises capper policy and isolated SQL.

No live database: GitHub Actions' existing disposable PostgreSQL service only.
The candidate SQL is never registered as a production migration.
"""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
import time
import os
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
CI_DSN = "postgresql://wow_agent_ci:wow_agent_ci@127.0.0.1:5432/wow_agent_ci"



def test_root_capper_regressions_in_existing_engine_shard():
    run = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests",
         "-p", "test_capper*.py", "-v"],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    match = re.search(r"Ran (\d+) tests?", run.stderr)
    assert match and int(match.group(1)) >= 41, "capper regression collection incomplete"



def test_candidate_sql_function_delimiters():
    sql = (ROOT / "contracts/capper_research_candidate.sql").read_text()
    assert not re.search(r"(?m)(?: AS \$|^\$;)$", sql), "malformed dollar-quote delimiter"
    # The three functions and DO block each have a paired delimiter.
    assert sql.count("$$") == 8


def require_disposable_ci():
    if (os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("GITHUB_JOB") != "regression-shards"):
        pytest.skip("requires the existing regression-shards disposable PostgreSQL service")


@pytest.fixture
def db():
    require_disposable_ci()
    import psycopg
    # Fixed CI-only service credentials, not environment-derived production DSNs.
    with psycopg.connect(
        CI_DSN, connect_timeout=5,
    ) as conn:
        try:
            conn.execute("select pg_advisory_xact_lock(8120261208)")
            assert conn.execute("select current_database(), current_user").fetchone() == (
                "wow_agent_ci", "wow_agent_ci")
            conn.execute((ROOT / "contracts/capper_research_candidate.sql").read_text())
            yield conn
        finally:
            conn.rollback()


S = "src_" + "a" * 16
R = "rec_" + "b" * 16
SLIP = "slip_" + "c" * 16
LEG = "leg_" + "d" * 16
RESEARCH = "1" * 64
TRAINING = "2" * 64
PROVENANCE = "3" * 64
FINAL = "4" * 64


def rejected(conn, statement, params=()):
    import psycopg
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute(statement, params)


def issue(conn, record=R, provenance=PROVENANCE, source=S, research=RESEARCH,
          comparator="GE", captured="2026-12-08T14:01:00Z", revision=0):
    conn.execute(
        """insert into capper_research.verified_captures
        (record_id,source_id,mapping_version,slip_id,leg_id,revision,platform,
         sport,event_id,player_id,market,period,game_date,posted_at,captured_at,
         event_start_at,is_live_play,line,direction,comparator,posted_implied_prob,
         provenance_digest,research_scope_digest,training_scope_digest)
        values (%s,%s,'v1',%s,%s,%s,'FIXTURE','NBA','fixture-event',
         'fixture-player','PRA','FULL_GAME','2026-12-08','2026-12-08T14:00:00Z',
         %s,'2026-12-08T20:00:00Z',false,40,'OVER',%s,0.57,%s,%s,%s)""",
        (record, source, SLIP, LEG, revision, captured, comparator, provenance, research, TRAINING),
    )


def admit(conn, record=R, revision=0):
    conn.execute(
        "insert into capper_research.admissions(record_id,source_id,slip_id,leg_id,revision)"
        " values (%s,%s,%s,%s,%s)", (record, S, SLIP, LEG, revision))


def count(conn):
    return conn.execute("select count(*) from capper_research.eligible_graded").fetchone()[0]


def seed(conn):
    conn.execute("set local role wow_capper_research_issuer")
    for scope, purpose in ((RESEARCH, "RESEARCH"), (TRAINING, "TRAINING")):
        conn.execute("insert into capper_research.scope_receipts values (%s,%s,'v1',%s)",
                     (scope, S, purpose))
    issue(conn)
    conn.execute("set local role wow_capper_research_ingest")
    admit(conn)
    conn.execute("set local role wow_capper_research_issuer")
    conn.execute("insert into capper_research.official_finals values"
                 " (%s,%s,40,32,'2026-12-09T01:00:00Z')", (R, FINAL))
    conn.execute("set local role wow_capper_research_reader")


def test_disposable_pg_exact_line_and_role_boundaries(db):
    seed(db)
    assert db.execute("select sporting_grade,margin_to_line,can_execute,probability_publishable"
                      " from capper_research.eligible_graded").fetchone() == ("MET", 0, False, False)
    rejected(db, "update capper_research.verified_captures set line=41")
    rejected(db, "delete from capper_research.admissions")
    rejected(db, "truncate capper_research.admissions")
    db.execute("set local role wow_capper_research_ingest")
    rejected(db, "insert into capper_research.scope_receipts values (%s,%s,'v1','TRAINING')",
             ("f"*64, S))
    rejected(db, "insert into capper_research.official_finals values (%s,%s,0,0,now())",
             (R, "f"*64))
    rejected(db, "insert into capper_research.admissions(record_id,source_id,slip_id,leg_id,revision)"
                 " values (%s,%s,%s,%s,0)", ("rec_"+"f"*16, S, SLIP, LEG))
    rejected(db, "insert into capper_research.admissions(record_id,source_id,slip_id,leg_id,revision)"
                 " values (%s,%s,%s,%s,0)", (R, S, SLIP, LEG))
    db.execute("set local role wow_capper_research_issuer")
    rejected(db, "insert into capper_research.artifact_manifests(cohort_digest,can_execute)"
                 " values (%s,true)", ("f"*64,))
    rejected(db, "insert into capper_research.artifact_manifests(cohort_digest,terminal_reducer)"
                 " values (%s,'OTHER')", ("e"*64,))
    db.execute("insert into capper_research.artifact_manifests(cohort_digest) values (%s)", ("d"*64,))
    db.execute("set local role wow_capper_research_reader")
    assert count(db) == 1


def test_disposable_pg_conflict_and_revocation_exclude_without_deletion(db):
    seed(db)
    assert count(db) == 1
    db.execute("set local role wow_capper_research_issuer")
    issue(db, record="rec_"+"f"*16, provenance="f"*64)
    db.execute("set local role wow_capper_research_ingest")
    rejected(db, "insert into capper_research.admissions(record_id,source_id,slip_id,leg_id,revision)"
                 " values (%s,%s,%s,%s,0)", ("rec_"+"f"*16,S,SLIP,LEG))
    db.execute("set local role wow_capper_research_reader")
    assert db.execute("select reason from capper_research.exclusions").fetchall() == [("IDENTITY_CONFLICT",)]
    assert count(db) == 0
    assert db.execute("select count(*) from capper_research.verified_captures").fetchone()[0] == 2
    assert db.execute("select count(*) from capper_research.admissions").fetchone()[0] == 1


def test_disposable_pg_scope_revocation(db):
    seed(db)
    db.execute("set local role wow_capper_research_issuer")
    db.execute("insert into capper_research.scope_revocations(scope_digest) values (%s)", (TRAINING,))
    db.execute("set local role wow_capper_research_reader")
    assert count(db) == 0
    assert db.execute("select count(*) from capper_research.official_finals").fetchone()[0] == 1


def test_disposable_pg_wrong_scope_late_capture_and_direction(db):
    seed(db)
    db.execute("set local role wow_capper_research_issuer")
    import psycopg
    for kwargs in (
        {"source": "src_"+"e"*16},
        {"research": TRAINING},
        {"captured": "2026-12-08T20:00:00Z"},
        {"comparator": "LE"},
    ):
        with pytest.raises(psycopg.Error):
            with db.transaction():
                issue(db, record="rec_"+"f"*16, provenance="f"*64, **kwargs)
    db.execute("set local role wow_capper_research_reader")
    assert count(db) == 1


def test_disposable_pg_amended_leg_not_double_counted(db):
    seed(db)
    amended = "rec_" + "f" * 16
    db.execute("set local role wow_capper_research_issuer")
    issue(db, record=amended, provenance="f"*64, revision=1)
    db.execute("set local role wow_capper_research_ingest")
    admit(db, record=amended, revision=1)
    rejected(db, "insert into capper_research.capture_keys values (%s,%s,%s,2,%s)",
             (S, SLIP, LEG, amended))
    db.execute("set local role wow_capper_research_issuer")
    db.execute("insert into capper_research.official_finals values"
               " (%s,%s,40,32,'2026-12-09T01:00:00Z')", (amended, FINAL))
    db.execute("set local role wow_capper_research_reader")
    assert count(db) == 1
    assert db.execute("select record_id from capper_research.eligible_graded").fetchone()[0] == R
    assert db.execute("select count(*) from capper_research.admissions").fetchone()[0] == 2
    assert db.execute("select count(*) from capper_research.exclusions").fetchone()[0] == 0


def issue_replay(conn, changes=None):
    from psycopg.types.json import Jsonb

    # Typed candidate assembled only from the synthetic fixture in CI.
    return conn.execute(
        """select capper_research.issue_verified_capture(
          jsonb_populate_record(null::capper_research.verified_captures,
                               to_jsonb(v) || %s::jsonb))
          from capper_research.verified_captures v where record_id=%s""",
        (Jsonb(changes or {}), R),
    ).fetchone()[0]


def test_disposable_pg_replay_and_reused_identity(db):
    seed(db)
    db.execute("set local role wow_capper_research_issuer")
    assert issue_replay(db) == "EXACT_REPLAY"
    assert issue_replay(db, {"line": 42}) == "IDENTITY_CONFLICT"
    assert issue_replay(db) == "IDENTITY_CONFLICT"
    db.execute("set local role wow_capper_research_reader")
    assert count(db) == 0
    assert db.execute("select count(*) from capper_research.verified_captures").fetchone()[0] == 1
    assert db.execute("select count(*) from capper_research.exclusions").fetchone()[0] == 1


def test_disposable_pg_reused_provenance_excludes_both_identities(db):
    seed(db)
    db.execute("set local role wow_capper_research_issuer")
    assert issue_replay(db, {"record_id": "rec_"+"f"*16,
                            "leg_id": "leg_"+"f"*16}) == "IDENTITY_CONFLICT"
    db.execute("set local role wow_capper_research_reader")
    assert count(db) == 0
    assert db.execute("select count(*) from capper_research.exclusions").fetchone()[0] == 2


def test_disposable_pg_replay_does_not_resurrect_revoked_scope(db):
    seed(db)
    db.execute("set local role wow_capper_research_issuer")
    db.execute("insert into capper_research.scope_revocations(scope_digest) values (%s)",
               (TRAINING,))
    assert issue_replay(db) == "SCOPE_REVOKED"
    db.execute("set local role wow_capper_research_reader")
    assert count(db) == 0


@pytest.fixture
def committed_db():
    """Committed synthetic fixtures for cross-session locking; only CI service.

    Hold the same session lock as the rollback fixtures. Refuse collisions
    instead of deleting any preexisting object. Drop only objects we created.
    """
    require_disposable_ci()
    import psycopg
    with psycopg.connect(CI_DSN, connect_timeout=5, autocommit=True) as admin:
        assert admin.execute("select current_database(), current_user").fetchone() == (
            "wow_agent_ci", "wow_agent_ci")
        admin.execute("select pg_advisory_lock(8120261208)")
        installed = False
        try:
            assert admin.execute("select to_regnamespace('capper_research')").fetchone()[0] is None
            assert admin.execute(
                "select count(*) from pg_roles where rolname in "
                "('wow_capper_research_issuer','wow_capper_research_ingest','wow_capper_research_reader')"
            ).fetchone()[0] == 0
            with admin.transaction():
                admin.execute((ROOT / "contracts/capper_research_candidate.sql").read_text())
                admin.execute("set local role wow_capper_research_issuer")
                for scope, purpose in ((RESEARCH, "RESEARCH"), (TRAINING, "TRAINING")):
                    admin.execute("insert into capper_research.scope_receipts values (%s,%s,'v1',%s)",
                                  (scope, S, purpose))
            installed = True
            yield admin
        finally:
            if installed:
                with admin.transaction():
                    admin.execute("drop schema capper_research cascade")
                    admin.execute("drop role wow_capper_research_issuer, "
                                  "wow_capper_research_ingest, wow_capper_research_reader")
            admin.execute("select pg_advisory_unlock(8120261208)")


@pytest.mark.parametrize("first_commits", [True, False])
def test_disposable_pg_competing_sessions_commit_or_rollback(committed_db, first_commits):
    import psycopg
    admin = committed_db
    pid_ready = Queue()
    second_record = "rec_" + "f"*16

    def competing_capture():
        with psycopg.connect(CI_DSN, connect_timeout=5) as second:
            second.execute("set local lock_timeout = '10s'")
            second.execute("set local statement_timeout = '15s'")
            second.execute("set local role wow_capper_research_issuer")
            pid_ready.put(second.info.backend_pid)
            issue(second, record=second_record, provenance="f"*64)
            second.commit()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with psycopg.connect(CI_DSN, connect_timeout=5) as first:
            first.execute("set local role wow_capper_research_issuer")
            issue(first)
            future = executor.submit(competing_capture)
            try:
                second_pid = pid_ready.get(timeout=5)
                deadline = time.monotonic() + 5
                blocked = False
                while time.monotonic() < deadline:
                    blockers = admin.execute("select pg_blocking_pids(%s)", (second_pid,)).fetchone()[0]
                    if first.info.backend_pid in blockers:
                        blocked = True
                        break
                    if future.done():
                        break
                    time.sleep(0.05)
                assert blocked, "competing capture did not wait on unique-key arbitration"
                if first_commits:
                    first.commit()
                else:
                    first.rollback()
            finally:
                first.rollback()
            future.result(timeout=20)

    with admin.transaction():
        admin.execute("set local role wow_capper_research_reader")
        assert admin.execute("select count(*) from capper_research.verified_captures").fetchone()[0] == (
            2 if first_commits else 1)
        assert admin.execute("select count(*) from capper_research.capture_keys").fetchone()[0] == 1
        assert admin.execute("select count(*) from capper_research.exclusions").fetchone()[0] == (
            1 if first_commits else 0)


def test_disposable_pg_snapshot_invalidates_after_committed_revocation(committed_db):
    import psycopg
    sys.path.insert(0, str(ROOT / "contracts"))
    try:
        from capper_cohort_snapshot import CohortHold, read_snapshot, require_current_snapshot
    finally:
        sys.path.pop(0)
    admin = committed_db
    with admin.transaction():
        admin.execute("set local role wow_capper_research_issuer")
        issue(admin)
        admin.execute("set local role wow_capper_research_ingest")
        admit(admin)
        admin.execute("set local role wow_capper_research_issuer")
        admin.execute("insert into capper_research.official_finals values"
                      " (%s,%s,40,32,'2026-12-09T01:00:00Z')", (R, FINAL))
    with psycopg.connect(CI_DSN, connect_timeout=5) as reader:
        reader.read_only = True
        reader.execute("set local role wow_capper_research_reader")
        snapshot = read_snapshot(reader)
        assert (snapshot.row_count, snapshot.unique_source_theses, snapshot.unique_events) == (1,1,1)
        assert require_current_snapshot(reader, snapshot) == snapshot
        with admin.transaction():
            admin.execute("set local role wow_capper_research_issuer")
            admin.execute("insert into capper_research.scope_revocations(scope_digest) values (%s)",
                          (TRAINING,))
        with pytest.raises(CohortHold, match="COHORT_CHANGED"):
            require_current_snapshot(reader, snapshot)
        assert read_snapshot(reader).row_count == 0
