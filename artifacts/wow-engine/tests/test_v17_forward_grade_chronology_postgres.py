"""Chronology DDL/rollback acceptance using the guarded disposable PG fixture."""
from pathlib import Path

import pytest

pytest.importorskip("psycopg")
from tests.test_v17_forward_bound_calibrator_postgres import CHK, REG, VER, db  # noqa: E402,F401

SQL = Path(__file__).resolve().parents[1] / "migrations"


def test_grade_chronology_preserves_latest_identity_and_restores_view(db):
    with db.transaction(force_rollback=True):
        # Synthetic historical clock injection is confined to disposable PostgreSQL.
        db.execute("alter table public.wow_v17_forward_evidence_captures "
                   "disable trigger trg_wow_v17_forward_evidence_capture_guard")
        for event, created, start, digest in (
            ("audit-conflict", "2026-01-01 18:00+00", "2026-01-01 19:00+00", "a" * 64),
            ("audit-conflict", "2026-01-01 20:28+00", "2026-01-01 22:00+00", "b" * 64),
            ("audit-normal", "2026-01-01 18:00+00", "2026-01-01 19:00+00", "c" * 64),
        ):
            db.execute("""
                insert into public.wow_v17_forward_evidence_captures
                (registration_id,created_at,sport,league,official_event_id,event_start_time_utc,
                 home_participant,away_participant,identity_provider,model_artifact_version,
                 artifact_checksum,probabilities,features,feature_payload_sha256,source_history_digest)
                values (%s,%s,'NCAAB','NCAAB',%s,%s,'H','A','ESPN',%s,%s,
                        '{"HOME":0.7,"AWAY":0.3}'::jsonb,'{"x":1}'::jsonb,%s,%s)
            """, (REG, created, event, start, VER, CHK, digest, "2" * 64))
        db.execute("alter table public.wow_v17_forward_evidence_captures "
                   "enable trigger trg_wow_v17_forward_evidence_capture_guard")
        for event in ("audit-conflict", "audit-normal"):
            db.execute("""
                insert into public.wow_v17_forward_evidence_settlements
                (sport,league,official_event_id,event_start_time_utc,outcome,
                 home_score,away_score,settlement_source,source_retrieved_at)
                values ('NCAAB','NCAAB',%s,'2026-01-01 19:00+00','HOME',80,70,
                        'ESPN','2026-01-01 21:00+00')
            """, (event,))

        def grades():
            return db.execute(
                "select to_jsonb(g) as row from public.wow_v17_forward_evidence_graded g "
                "where official_event_id like 'audit-%' order by official_event_id").fetchall()

        before = grades()
        assert len(before) == 2
        db.execute((SQL / "20261209_v17_forward_grade_chronology.sql").read_text())
        audit = db.execute(
            "select to_jsonb(a)-'grade_audit_status' as row,grade_audit_status "
            "from public.wow_v17_forward_evidence_grade_audit a "
            "where official_event_id like 'audit-%' order by official_event_id").fetchall()
        assert [a["row"] for a in audit] == [a["row"] for a in before]
        assert [a["grade_audit_status"] for a in audit] == ["START_TIME_CONFLICT", "PASS"]
        assert grades() == before[1:]
        for name in ("wow_v17_forward_evidence_grade_audit", "wow_v17_forward_evidence_graded"):
            p = db.execute("""
                select has_table_privilege('service_role',%s,'select') as svc,
                       has_table_privilege('service_role',%s,'insert') as svc_insert,
                       has_table_privilege('anon',%s,'select') as anon,
                       has_table_privilege('authenticated',%s,'select') as auth,
                       (select 'security_invoker=true'=any(reloptions)
                        from pg_class where oid=%s::regclass) as invoker
            """, (name, name, name, name, name)).fetchone()
            assert p == {"svc": True, "svc_insert": False, "anon": False,
                         "auth": False, "invoker": True}
        db.execute((SQL / "20261209_v17_forward_grade_chronology_rollback.sql").read_text())
        assert grades() == before
        assert db.execute("select to_regclass('public.wow_v17_forward_evidence_grade_audit') as t"
                          ).fetchone()["t"] is None
