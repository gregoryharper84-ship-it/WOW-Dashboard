"""Lock the live NFL V2-forward terminal reducer fail-closed.

The applied reducer is ``20261124_nfl_terminal_authority_v2_forward_cohort.sql``.
Forward health PASS is not publication. An empty independent specialist
certificate keeps ``probability_publishable=false``. These tests never apply
DDL, issue certificates, or flip registry flags.
"""
from pathlib import Path
import re

from v17.nfl_daily_stage_receipts import _forward_certification_proven
from test_v17_nfl_calibration_producer_receipt import _CertifiedDb, _bound_evidence


ROOT = Path(__file__).resolve().parents[1]
LIVE_SQL = ROOT / "migrations" / "20261124_nfl_terminal_authority_v2_forward_cohort.sql"
REGISTRY_SQL = ROOT / "migrations" / "20260901_nfl_event_model_p0.sql"


def _sql() -> str:
    return LIVE_SQL.read_text()


def test_live_reducer_requires_independent_certificate_and_v3_v2_cohort():
    sql = _sql()
    assert sql.lower().count("create or replace function public.wow_v17_reduce_nfl_event_terminal_label") == 1
    for token in (
        "wow_v17_active_team_event_certification('NFL','NFL')",
        "v_cert->>'certification_status'='CERTIFIED'",
        "v_cert->>'independent_verification_status'='PASS'",
        "v_cert->>'probability_publishable'='true'",
        "v_health.schema_version='NFL_FORWARD_CALIBRATION_HEALTH_V3'",
        "from public.wow_nfl_forward_verified_grades_v2",
        "NFL_INDEPENDENT_SPECIALIST_CERTIFICATION_UNPROVEN",
        "The fitted registry stays non-publishing",
        "'can_execute',false",
        "'probability_publishable',(v_label='FINAL_APPROVED')",
    ):
        assert token in sql
    assert "NFL_FORWARD_CALIBRATION_HEALTH_V2'" not in sql
    assert sql.index("if not v_certified then") < sql.index("if cardinality(v_blockers)=0")


def test_live_reducer_cannot_issue_certificates_or_flip_registry_flags():
    live = "\n".join(line for line in _sql().splitlines() if not line.lstrip().startswith("--"))
    for forbidden in (
        "insert into public.wow_team_event_specialist_certifications",
        "update public.wow_nfl_event_fitted_model_artifacts",
        "probability_publishable=true",
        "set can_execute",
        "drop constraint",
        "alter table",
    ):
        assert forbidden not in live.lower()
    registry = REGISTRY_SQL.read_text()
    assert "constraint wow_nfl_event_fitted_registry_not_probability_publication check (probability_publishable = false)" in registry


def test_forward_health_pass_cannot_publish_without_independent_certificate():
    _, row, _ = _bound_evidence()
    uncertified = _CertifiedDb(False, 170)
    uncertified.certificate = {
        "ok": False,
        "code": "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED",
        "sport": "NFL",
        "league_scope": "NFL",
        "probability_publishable": False,
        "can_execute": False,
    }
    uncertified.health = {
        "schema_version": "NFL_FORWARD_CALIBRATION_HEALTH_V3",
        "graded_n": 170,
        "minimum_forward_required": 100,
        "status": "PASS",
        "certification_recommendation": "FORWARD_EVIDENCE_PASS",
        "blockers": [],
    }
    assert uncertified.model["probability_publishable"] is False
    assert _forward_certification_proven(uncertified, row) is False


def test_live_sql_does_not_treat_registry_publishable_false_as_optional():
    sql = _sql()
    assert re.search(r"a\.probability_publishable", sql) is None
    assert "if not r.model_probability_publishable and not v_certified then" in sql
