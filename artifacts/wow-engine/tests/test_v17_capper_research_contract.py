"""Existing full-coverage engine shard exercises capper policy and isolated SQL.

No live database: GitHub Actions' existing disposable PostgreSQL service only.
The candidate SQL is never registered as a production migration.
"""
from pathlib import Path
import os
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]


def test_root_capper_regressions_in_existing_engine_shard():
    run = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests",
         "-p", "test_capper*.py", "-v"],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    match = re.search(r"Ran (\d+) tests?", run.stderr)
    assert match and int(match.group(1)) >= 37, "capper regression collection incomplete"


@pytest.fixture
def db():
    if (os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("GITHUB_JOB") != "regression-shards"):
        pytest.skip("requires the existing regression-shards disposable PostgreSQL service")
    import psycopg
    # Fixed CI-only service credentials, not environment-derived production DSNs.
    with psycopg.connect(
        "postgresql://wow_agent_ci:wow_agent_ci@127.0.0.1:5432/wow_agent_ci",
        connect_timeout=5,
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
