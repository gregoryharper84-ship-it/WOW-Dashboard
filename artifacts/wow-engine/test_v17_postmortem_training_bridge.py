"""Postmortem/Core Intelligence proposal routing into existing V17 research lanes."""
from __future__ import annotations
from types import SimpleNamespace
import pytest
from v17.core_intelligence_compounding import ChallengerProposal
from v17.postmortem_training_bridge import (
    HANDOFF_SCHEMA_VERSION, attach_trainer_handoffs, build_handoff_ledger_rows,
    build_postmortem_trainer_handoff,
)


def proposal(*, proposal_type="SPECIALIST_CHALLENGER",
             target_key="EVENT|NHL|OUTRIGHT_WINNER|UNKNOWN_STAT|NHL_EVENT_SPECIALIST",
             evidence_n=80, **overrides):
    row = {
        "proposal_id": "00000000-0000-0000-0000-000000000001", "proposal_type": proposal_type,
        "trigger_source": "SPECIALIST_SCORECARD", "trigger_id": "scorecard-1",
        "target_key": target_key, "specialist_id": "NHL_EVENT_SPECIALIST",
        "sport": "NHL", "market_family": "OUTRIGHT_WINNER", "stat_type": None,
        "evidence_n": evidence_n,
        "recipe": {"required_validation": ["SOURCE_REVIEW", "TIME_SPLIT_HOLDOUT", "SHADOW_REPLAY"]},
        "authority": "ADVISORY_ONLY", "automatic_certification": False,
        "automatic_promotion": False, "probability_publishable": False, "can_execute": False,
    }
    row.update(overrides)
    return row


def test_event_specialist_routes_to_existing_nhl_native_factory_without_training():
    result = build_postmortem_trainer_handoff(proposal())
    assert result["schema_version"] == HANDOFF_SCHEMA_VERSION
    assert result["handoff_status"] == "ROUTED"
    assert result["handoff_kind"] == "UNIVERSAL_INHOUSE_TRAINER"
    assert result["trainer_route"] == "NHL.TEAM_EVENT.WINNER"
    assert result["trainer_adapter_status"] == "NATIVE_FACTORY_RECIPE"
    assert result["training_invoked"] is False and result["candidate_created"] is False
    assert result["can_execute"] is False and result["automatic_promotion"] is False
    assert result["probability_publishable"] is False and result["receipt_sha256"]


def test_nba_empirical_fixed_window_routes_to_existing_trainer_with_real_corpus_gate():
    row = proposal(
        target_key="EVENT|NBA|OUTRIGHT_WINNER|UNKNOWN_STAT|NBA_EVENT_SPECIALIST",
        sport="NBA", market_family="OUTRIGHT_WINNER", specialist_id="NBA_EVENT_SPECIALIST",
    )
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "ROUTED"
    assert result["trainer_route"] == "NBA.TEAM_EVENT.WINNER"
    assert "EMPIRICAL_FIXED_WINDOW" in result["trainer_adapter_status"]
    assert result["next_action"] == "RUN_EXISTING_TRAINER_WITH_PINNED_REAL_CORPUS_AND_AUTHORIZED_DB"
    assert result["training_invoked"] is False
    assert result["candidate_created"] is False


def test_prop_model_feature_requires_exact_direction_and_fixture_adapter():
    row = proposal(proposal_type="MODEL_FEATURE_CHALLENGER",
        target_key="PROP|NBA|NBA|PROP|REBOUNDS|NBA_REBOUNDS_MODEL|ARTIFACT_1|CAL_1|MORE",
        sport="NBA", market_family="PROP", stat_type="REBOUNDS", specialist_id=None)
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "HOLD"
    assert result["code"] == "TRAINER_FIXTURE_ONLY_ADAPTER"
    assert result["trainer_route"] == "NBA.PROP.REBOUNDS"


def test_existing_but_unverified_points_adapter_remains_evidence_gated():
    row = proposal(proposal_type="MODEL_FEATURE_CHALLENGER",
        target_key="PROP|NBA|NBA|PROP|POINTS|NBA_POINTS_MODEL|ARTIFACT_1|CAL_1|MORE",
        sport="NBA", market_family="PROP", stat_type="POINTS", specialist_id=None)
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "HOLD"
    assert result["code"] == "TRAINER_ADAPTER_EVIDENCE_GATED"
    assert result["trainer_route"] == "NBA.PROP.POINTS"


def test_directionless_prop_specialist_is_held_instead_of_mixing_more_and_less():
    row = proposal(target_key="PROP|NBA|PROP|POINTS|NBA_POINTS_SPECIALIST",
        sport="NBA", market_family="PROP", stat_type="POINTS", specialist_id="NBA_POINTS_SPECIALIST")
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "HOLD"
    assert result["code"] == "TRAINER_DIRECTION_COHORT_REQUIRED"


def test_prop_recalibration_routes_to_existing_refit_scheduler_not_duplicate_trainer():
    row = proposal(proposal_type="RECALIBRATION_CHALLENGER",
        target_key="PROP|NBA|NBA|PROP|POINTS|NBA_POINTS_MODEL|ARTIFACT_1|CAL_1|LESS",
        sport=None, market_family=None, stat_type=None, specialist_id=None)
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "ROUTED"
    assert result["handoff_kind"] == "REFIT_SCHEDULER"
    assert result["trainer_route"] == "NBA.PROP.POINTS"
    assert "AT_LEAST_50_MATURED_UNIQUE_FIT_EVENTS" in result["required_inputs"]
    assert result["candidate_created"] is False


@pytest.mark.parametrize("direction", ["UNKNOWN", "UNKNOWN_DIRECTION", ""])
def test_prop_recalibration_rejects_unknown_or_missing_direction(direction):
    row = proposal(
        proposal_type="RECALIBRATION_CHALLENGER",
        target_key=f"PROP|NBA|NBA|PROP|POINTS|NBA_POINTS_MODEL|ARTIFACT_1|CAL_1|{direction}",
        sport=None, market_family=None, stat_type=None, specialist_id=None,
    )
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "HOLD"
    assert result["code"] == "TRAINER_DIRECTION_COHORT_REQUIRED"


def test_handoff_id_changes_when_an_immutable_proposal_revision_changes():
    original = proposal()
    low_evidence = proposal(evidence_n=10)
    first = build_postmortem_trainer_handoff(original)
    second = build_postmortem_trainer_handoff(low_evidence)
    assert first["handoff_id"] != second["handoff_id"]
    assert first["receipt_sha256"] != second["receipt_sha256"]


def test_event_recalibration_is_held_until_role_aware_event_cohort_exists():
    row = proposal(proposal_type="RECALIBRATION_CHALLENGER",
        target_key="EVENT|NHL|NHL|OUTRIGHT_WINNER|WINNER|NHL_MODEL|ARTIFACT_1|CAL_1|HOME",
        sport=None, market_family=None, stat_type=None, specialist_id=None)
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "HOLD"
    assert result["code"] == "TRAINER_EVENT_ROLE_EVIDENCE_REQUIRED"


def test_unsupported_sport_route_is_a_typed_hold():
    row = proposal(target_key="PROP|NFL|NFL|PROP|PASSING_YARDS|NFL_PASS_MODEL|ARTIFACT_1|CAL_1|MORE",
        sport="NFL", market_family="PROP", stat_type="PASSING_YARDS", specialist_id=None)
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "HOLD"
    assert result["code"] == "TRAINER_ROUTE_UNSUPPORTED"
    assert result["trainer_route"] == "NFL.PROP.PASSING_YARDS"


def test_signal_hypotheses_route_to_existing_experiment_workflow():
    row = proposal(proposal_type="SIGNAL_REWEIGHT_OR_ABLATION_CHALLENGER",
        target_key="PROP|NBA|PLAYER_PROP|POINTS|PACE_SIGNAL", evidence_n=20,
        sport=None, market_family=None, stat_type=None, specialist_id=None)
    result = build_postmortem_trainer_handoff(row)
    assert result["handoff_status"] == "ROUTED"
    assert result["handoff_kind"] == "MODEL_IMPROVEMENT_EXPERIMENT"
    assert result["training_invoked"] is False


@pytest.mark.parametrize("evidence_n", [0, 1, 29, True, "30"])
def test_insufficient_or_malformed_evidence_never_reaches_trainer(evidence_n):
    result = build_postmortem_trainer_handoff(proposal(evidence_n=evidence_n))
    assert result["handoff_status"] == "HOLD"
    expected = "TRAINER_EVIDENCE_COUNT_INVALID" if isinstance(evidence_n, (bool, str)) else "TRAINER_EVIDENCE_FLOOR_NOT_MET"
    assert result["code"] == expected


@pytest.mark.parametrize("field,value", [
    ("can_execute", True), ("automatic_certification", True),
    ("automatic_promotion", True), ("probability_publishable", True), ("authority", "PRODUCTION"),
])
def test_unsafe_proposal_is_held(field, value):
    result = build_postmortem_trainer_handoff(proposal(**{field: value}))
    assert result["handoff_status"] == "HOLD"
    assert result["code"] in {"TRAINER_PROPOSAL_SAFETY_INVALID", "TRAINER_PROPOSAL_AUTHORITY_INVALID"}


def test_explicit_route_fields_must_match_the_frozen_cohort():
    result = build_postmortem_trainer_handoff(proposal(sport="NBA"))
    assert result["handoff_status"] == "HOLD"
    assert result["code"] == "TRAINER_PROPOSAL_COHORT_MISMATCH"


def test_invalid_proposal_uuid_is_not_written_to_handoff_ledger():
    row = proposal(proposal_id="not-a-uuid")
    receipt = build_postmortem_trainer_handoff(row)
    assert receipt["handoff_status"] == "HOLD"
    assert receipt["code"] == "TRAINER_PROPOSAL_ID_INVALID"
    assert build_handoff_ledger_rows([receipt]) == []


def test_handoff_ledger_rows_are_append_only_receipt_payloads():
    receipt = build_postmortem_trainer_handoff(proposal())
    rows = build_handoff_ledger_rows([receipt])
    assert len(rows) == 1
    assert rows[0]["handoff_id"] == receipt["handoff_id"]
    assert rows[0]["receipt_sha256"] == receipt["receipt_sha256"]
    assert rows[0]["authority"] == "ADVISORY_ONLY"
    assert rows[0]["can_execute"] is False
    assert rows[0]["automatic_promotion"] is False


def test_handoff_identity_is_deterministic_and_proposal_recipe_is_preserved():
    row = proposal()
    first, second = build_postmortem_trainer_handoff(row), build_postmortem_trainer_handoff(row)
    assert first["handoff_id"] == second["handoff_id"]
    assert first["receipt_sha256"] == second["receipt_sha256"]
    rows, handoffs = attach_trainer_handoffs([row])
    assert len(rows) == len(handoffs) == 1
    assert rows[0]["recipe"]["required_validation"] == row["recipe"]["required_validation"]
    assert rows[0]["recipe"]["trainer_handoff"]["receipt_sha256"] == handoffs[0]["receipt_sha256"]


class _Query:
    def __init__(self, db, table):
        self.db, self.table_name, self.pending = db, table, None
    def upsert(self, rows, on_conflict=None, ignore_duplicates=False):
        assert ignore_duplicates is True
        self.pending = (rows, on_conflict)
        return self
    def execute(self):
        rows, key = self.pending
        stored = self.db.written.setdefault(self.table_name, {})
        for row in rows:
            stored.setdefault(row[key], row)
        return SimpleNamespace(data=rows)


class _Db:
    def __init__(self):
        self.written = {}
    def table(self, name):
        return _Query(self, name)


def test_compounding_cycle_persists_handoff_in_existing_append_only_proposal_recipe(monkeypatch):
    from v17 import core_intelligence_compounding_runtime as compounding
    candidate = ChallengerProposal(**proposal())
    monkeypatch.setattr(compounding, "load_observations", lambda *_a, **_k: [])
    monkeypatch.setattr(compounding, "_source_receipts", lambda *_a, **_k: ({}, {}, {}, {}))
    monkeypatch.setattr(compounding, "build_challenger_proposals", lambda **_k: (candidate,))
    monkeypatch.setattr(compounding, "_candidate_promotion_evidence", lambda *_a, **_k: ([], []))
    db = _Db()
    result = compounding.run_compounding_memory_cycle(db, base_summary={"hypotheses": []})
    stored = db.written["wow_intelligence_challenger_proposals"]["00000000-0000-0000-0000-000000000001"]
    assert stored["recipe"]["trainer_handoff"]["handoff_status"] == "ROUTED"
    ledger = db.written["wow_intelligence_trainer_handoffs"]
    assert len(ledger) == 1
    handoff_row = next(iter(ledger.values()))
    assert handoff_row["proposal_id"] == "00000000-0000-0000-0000-000000000001"
    assert handoff_row["handoff_status"] == "ROUTED"
    assert handoff_row["receipt"]["candidate_created"] is False
    assert result["trainer_handoff_ledger_write_attempt_n"] == 1
    assert result["trainer_handoff_persistence_skip_n"] == 0
    assert result["trainer_handoff_n"] == 1
    assert result["trainer_handoff_ready_n"] == 1
    assert result["trainer_handoff_hold_n"] == 0
    assert result["can_execute"] is False
    assert result["challenger_proposals"][0]["proposal_id"] == "00000000-0000-0000-0000-000000000001"
