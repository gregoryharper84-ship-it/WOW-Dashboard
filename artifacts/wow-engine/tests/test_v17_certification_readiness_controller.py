from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from v17.certification_readiness_controller import (
    CERTIFIED_ROUTE,
    CertificationRouteEvidence,
    GATE_IDS,
    NO_PROP_CATEGORY_PLACEHOLDER,
    NOT_CERTIFIED,
    ProductionEvidenceSourceUnavailable,
    TERMINAL_AUTHORITY,
    assess_route,
    build_certification_readiness_report,
    build_certification_readiness_report_from_source,
    build_route_inventory,
    main,
    _issue_reviewed_calibration_policy_attestation,
)
from v17.certification_readiness_source import ReadOnlyProductionEvidenceSource
from v17.host_routing import accepted_full_model_operation_ids
from v17.prop_capability_manifest import DECLARED_PROP_LANES
from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS

CHECKSUM = "a" * 64
OTHER_CHECKSUM = "b" * 64
PROP_COHORT = "ARTIFACT_COHORT|PLAYER_PROP:NFL:RECEIVING_YARDS"
TEAM_COHORT = "ARTIFACT_COHORT|TEAM_EVENT:NBA:WINNER"
CALIBRATION_METHOD = "PLATT_TIME_SPLIT_V1"


def _prop_calibration_policy(**overrides) -> dict:
    policy = {
        "policy_id": "V17_NFL_RECEIVING_YARDS_FORWARD_CERT_POLICY_V1",
        "route_id": "PLAYER_PROP:NFL:RECEIVING_YARDS",
        "review_status": "APPROVED",
        "reviewed_by": "owner-governance-reviewer-2026-12",
        "model_artifact_version": "nfl-receiving-yards-v17.4",
        "artifact_checksum": CHECKSUM,
        "calibrator_version": "nfl-receiving-yards-cal-v2",
        "feature_schema_version": "v17-prop-features-v3",
        "calibration_cohort": PROP_COHORT,
        "calibration_method": CALIBRATION_METHOD,
        "min_forward_validation_n": 200,
        "max_brier_score": 0.30,
        "max_log_loss": 0.75,
        "max_ece": 0.10,
        "max_abs_calibration_bias": 0.10,
        "min_lower_bound_reliability_margin": 0.0,
    }
    policy.update(overrides)
    return policy


def _issue_registered_policy(policy: dict):
    import v17.certification_readiness_controller as controller_module

    previous = controller_module._REVIEWED_CALIBRATION_POLICY_REGISTRY
    raw_policy_id = policy.get("policy_id")
    registry_key = (
        raw_policy_id.strip()
        if isinstance(raw_policy_id, str) and raw_policy_id.strip()
        else "REGISTERED_TEST_POLICY"
    )
    try:
        controller_module._REVIEWED_CALIBRATION_POLICY_REGISTRY = {
            registry_key: policy
        }
        return _issue_reviewed_calibration_policy_attestation(registry_key)
    finally:
        controller_module._REVIEWED_CALIBRATION_POLICY_REGISTRY = previous


def _prop_policy_attestation(**overrides):
    return _issue_registered_policy(_prop_calibration_policy(**overrides))


def _team_calibration_policy() -> dict:
    return _prop_calibration_policy(
        policy_id="V17_NBA_MONEYLINE_FORWARD_CERT_POLICY_V1",
        route_id="TEAM_EVENT:NBA:WINNER",
        model_artifact_version="nba-moneyline-v17.2",
        calibrator_version="nba-moneyline-cal-v1",
        feature_schema_version="v17-nba-team-event-features-v2",
        calibration_cohort=TEAM_COHORT,
    )


def _team_policy_attestation():
    return _issue_registered_policy(_team_calibration_policy())


def _weak_calibration_metrics() -> dict:
    return {
        "brier_score": 0.99,
        "log_loss": 50.0,
        "expected_calibration_error": 0.99,
        "calibration_bias": 0.99,
        "lower_bound_reliability_margin": -0.99,
        "calibrated_lower_bound": 0.01,
    }


def _receipt() -> dict:
    return {
        "action_operation_id": "scoreWowV17PickRequest",
        "prediction_id": "pred-nfl-rec-1",
        "immutable_receipt_hash": "receipt-hash-nfl-rec-1",
        "reconciliation_status": "PASS",
        "sport": "NFL",
        "stat_type": "RECEIVING_YARDS",
        "feature_schema_version": "v17-prop-features-v3",
        "model_family": "NFL_RECEIVING_YARDS",
        "model_artifact_version": "nfl-receiving-yards-v17.4",
        "artifact_checksum": CHECKSUM,
        "calibrator_version": "nfl-receiving-yards-cal-v2",
        "certification_id": "cert-nfl-rec-1",
        "calibration_evidence_hash": "cert-evidence-hash-nfl-rec-1",
        "raw_model_probability": 0.61,
        "calibrated_probability": 0.58,
        "calibrated_lower_bound": 0.54,
        "terminal_authority": TERMINAL_AUTHORITY,
        "terminal_label": "HOLD",
        "terminal_receipt_id": "terminal-nfl-rec-1",
        "production": True,
        "receipt_source": "PRODUCTION_ACTION_CANARY_RECEIPTS",
        "can_execute": False,
    }


def full_prop_evidence() -> dict:
    return {
        "sport": "NFL",
        "surface": "PROP",
        "market": "PLAYER_PROP",
        "prop_category": "RECEIVING_YARDS",
        "feature_schema_version": "v17-prop-features-v3",
        "controlling_specialist": "wow.nfl-receiving-yards-prop-expert",
        "model_family": "NFL_RECEIVING_YARDS",
        "model_version": "nfl-receiving-yards-v17.4",
        "calibrator_version": "nfl-receiving-yards-cal-v2",
        "artifact_checksum": CHECKSUM,
        "training_dataset_hash": "dataset-hash-nfl-rec-1",
        "training_code_sha": "code-sha-nfl-rec-1",
        "training_provenance_complete": True,
        "training_sample_n": 12000,
        "fitted_model_present": True,
        "forward_validation_sample_n": 400,
        "calibration_status": "CALIBRATION_CERTIFIED_PASS",
        "calibration_certified_pass": True,
        "calibration_cohort": PROP_COHORT,
        "calibration_method": CALIBRATION_METHOD,
        "calibration_policy_attestation": _prop_policy_attestation(),
        "calibration_metrics": {
            "brier_score": 0.21,
            "log_loss": 0.63,
            "expected_calibration_error": 0.04,
            "calibration_bias": 0.01,
            "lower_bound_reliability_margin": 0.08,
            "calibrated_lower_bound": 0.54,
        },
        "deterministic_replay_ready": True,
        "replay_status": "DETERMINISTIC_REPLAY_READY_FOR_INDEPENDENT_REVIEW",
        "leakage_free": True,
        "leakage_result": {"leakage_free": True, "status": "LEAKAGE_CHECK_PASS"},
        "chronology_valid": True,
        "chronology_result": {"chronology_valid": True, "status": "CHRONOLOGY_CHECK_PASS"},
        "independent_review_status": "PASS",
        "independent_reviewer": "owner-independent-reviewer-2026-12",
        "certification_id": "cert-nfl-rec-1",
        "certification_evidence_hash": "cert-evidence-hash-nfl-rec-1",
        "promoted": True,
        "active": True,
        "lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "promotion_certification_id": "cert-nfl-rec-1",
        "promotion_model_version": "nfl-receiving-yards-v17.4",
        "promotion_artifact_checksum": CHECKSUM,
        "model_adapter_registered": True,
        "calibrator_adapter_registered": True,
        "hydration_registered": True,
        "production_adapter": {
            "model_adapter_registered": True,
            "calibrator_adapter_registered": True,
        },
        "hydration": {"registered": True, "provider": "nfl_prop_hydrator"},
        "runtime_model_version": "nfl-receiving-yards-v17.4",
        "runtime_artifact_checksum": CHECKSUM,
        "runtime_calibrator_version": "nfl-receiving-yards-cal-v2",
        "canonical_action_receipt": _receipt(),
        "terminal_result": {
            "terminal_authority": TERMINAL_AUTHORITY,
            "terminal_label": "HOLD",
            "terminal_receipt_id": "terminal-nfl-rec-1",
            "prediction_id": "pred-nfl-rec-1",
            "can_execute": False,
        },
        "can_execute": False,
    }


def full_team_evidence() -> dict:
    evidence = full_prop_evidence()
    evidence.update(
        {
            "sport": "NBA",
            "surface": "TEAM_EVENT",
            "market": "MONEYLINE",
            "prop_category": None,
            "calibration_cohort": TEAM_COHORT,
            "calibration_method": CALIBRATION_METHOD,
            "calibration_policy_attestation": _team_policy_attestation(),
            "feature_schema_version": "v17-nba-team-event-features-v2",
            "controlling_specialist": "wow.nba-game-winner-expert",
            "model_family": "NBA_MONEYLINE",
            "model_version": "nba-moneyline-v17.2",
            "calibrator_version": "nba-moneyline-cal-v1",
            "certification_id": "cert-nba-ml-1",
            "certification_evidence_hash": "cert-evidence-hash-nba-ml-1",
            "promotion_certification_id": "cert-nba-ml-1",
            "promotion_model_version": "nba-moneyline-v17.2",
            "runtime_model_version": "nba-moneyline-v17.2",
            "runtime_calibrator_version": "nba-moneyline-cal-v1",
        }
    )
    receipt = _receipt()
    receipt.pop("stat_type")
    receipt.update(
        {
            "action_operation_id": "scoreWowTeamEventRequest",
            "sport": "NBA",
            "market": "MONEYLINE",
            "feature_schema_version": "v17-nba-team-event-features-v2",
            "model_family": "NBA_MONEYLINE",
            "model_artifact_version": "nba-moneyline-v17.2",
            "calibrator_version": "nba-moneyline-cal-v1",
            "certification_id": "cert-nba-ml-1",
            "calibration_evidence_hash": "cert-evidence-hash-nba-ml-1",
            "prediction_id": "pred-nba-ml-1",
            "terminal_receipt_id": "terminal-nba-ml-1",
        }
    )
    evidence["canonical_action_receipt"] = receipt
    evidence["terminal_result"] = {
        "terminal_authority": TERMINAL_AUTHORITY,
        "terminal_label": "HOLD",
        "terminal_receipt_id": "terminal-nba-ml-1",
        "prediction_id": "pred-nba-ml-1",
        "can_execute": False,
    }
    return evidence


class _FakeResult:
    def __init__(self, data: list[dict]) -> None:
        self.data = data


def _project_columns(rows: list[dict], columns: str) -> list[dict]:
    selected = [column.strip() for column in columns.split(",") if column.strip()]
    return [
        {column: row[column] for column in selected if column in row}
        for row in rows
    ]


class _FakeQuery:
    def __init__(self, db: "_FakeDB", table: str, rows: list[dict]) -> None:
        self.db = db
        self.table = table
        self.rows = deepcopy(rows)

    def select(self, columns: str) -> "_FakeQuery":
        self.db.calls.append(("select", self.table, columns))
        self.rows = _project_columns(self.rows, columns)
        return self

    def eq(self, column: str, value) -> "_FakeQuery":
        self.db.calls.append(("eq", self.table, column, value))
        self.rows = [row for row in self.rows if row.get(column) == value]
        return self

    def order(self, column: str, desc: bool = False) -> "_FakeQuery":
        self.db.calls.append(("order", self.table, column, desc))
        self.rows.sort(
            key=lambda row: (row.get(column) is None, str(row.get(column) or "")),
            reverse=desc,
        )
        return self

    def limit(self, count: int) -> "_FakeQuery":
        self.db.calls.append(("limit", self.table, count))
        self.rows = self.rows[:count]
        return self

    def range(self, start: int, end: int) -> "_FakeQuery":
        self.db.calls.append(("range", self.table, start, end))
        self.rows = self.rows[start : end + 1]
        return self

    def execute(self) -> _FakeResult:
        self.db.calls.append(("execute", self.table))
        if self.table in self.db.fail_on_execute:
            raise RuntimeError(f"store failure: {self.table}")
        return _FakeResult(deepcopy(self.rows))


class _FakeTable:
    def __init__(self, db: "_FakeDB", name: str, rows: list[dict]) -> None:
        self.db = db
        self.name = name
        self.rows = rows

    def select(self, columns: str) -> _FakeQuery:
        self.db.calls.append(("select", self.name, columns))
        return _FakeQuery(
            self.db, self.name, _project_columns(self.rows, columns)
        )


class _FakeDB:
    def __init__(
        self,
        tables: dict[str, list[dict]],
        *,
        fail_on_table: str | None = None,
        fail_on_execute: tuple[str, ...] = (),
    ) -> None:
        self.tables = tables
        self.calls: list[tuple] = []
        self.fail_on_table = fail_on_table
        self.fail_on_execute = set(fail_on_execute)

    def table(self, name: str) -> _FakeTable:
        self.calls.append(("table", name))
        if name == self.fail_on_table:
            raise RuntimeError(f"store failure: {name}")
        return _FakeTable(self, name, self.tables.get(name, []))

    def __getattr__(self, name: str):
        if name in {"insert", "update", "upsert", "delete", "rpc"}:
            def _forbidden(*args, **kwargs):
                self.calls.append(("WRITE_ATTEMPT", name))
                raise AssertionError(f"read-only source called {name}")

            return _forbidden
        raise AttributeError(name)


def _terminal_row() -> dict:
    return {
        "run_id": "run-nfl-rec-1",
        "row_key": "row-nfl-rec-1",
        "event_id": "event-nfl-1",
        "event_start_time": "2026-12-11T00:00:00+00:00",
        "sport": "NFL",
        "player": "Player One",
        "stat_type": "RECEIVING_YARDS",
        "exact_line": 67.5,
        "direction": "MORE",
        "stage_seq": 5,
        "terminal_status": "COMPLETED",
        "terminal_code": "HOLD",
        "durable_status": "GOVERNED_PUBLICATION_AUTHORIZED",
        "model_evaluated": True,
        "probability_publishable": False,
        "rank_eligible": False,
        "prediction_id": "pred-nfl-rec-1",
        "outcome": {
            "terminal_authority": TERMINAL_AUTHORITY,
            "terminal_status": "COMPLETED",
            "terminal_label": "HOLD",
            "prediction_id": "pred-nfl-rec-1",
            "can_execute": False,
        },
        "can_execute": False,
        "updated_at": "2026-12-10T02:00:00+00:00",
    }


def _production_tables(
    *,
    receipts: list[dict] | None = None,
    terminals: list[dict] | None = None,
    team_certs: list[dict] | None = None,
) -> dict[str, list[dict]]:
    artifact = {
        "artifact_id": "artifact-nfl-rec-1",
        "provider_identity": "WOW_PROP_FITTED_MODEL_V1",
        "model_family": "NFL_RECEIVING_YARDS",
        "model_artifact_version": "nfl-receiving-yards-v17.4",
        "calibrator_version": "nfl-receiving-yards-cal-v2",
        "sport": "NFL",
        "stat_type": "RECEIVING_YARDS",
        "feature_schema_version": "v17-prop-features-v3",
        "feature_transform_version": "ft-v1",
        "specialist_version": "wow.nfl-receiving-yards-prop-expert",
        "certification_id": "cert-nfl-rec-1",
        "lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "training_dataset_hash": "dataset-hash-nfl-rec-1",
        "training_code_sha": "code-sha-nfl-rec-1",
        "artifact_checksum": CHECKSUM,
        "training_rows": 12000,
        "validation_metrics": {},
        "promoted": True,
        "active": True,
        "probability_publishable": False,
        "can_execute": False,
        "candidate_research_active": False,
        "created_at": "2026-12-01T00:00:00+00:00",
    }
    snapshot = {
        "snapshot_id": "snap-nfl-rec-1",
        "cycle_id": "cycle-1",
        "captured_at": "2026-12-10T00:00:00+00:00",
        "health_key": "ARTIFACT_COHORT|PLAYER_PROP:NFL:RECEIVING_YARDS",
        "row_kind": "ARTIFACT_COHORT",
        "sport": "NFL",
        "stat_type": "RECEIVING_YARDS",
        "model_family": "NFL_RECEIVING_YARDS",
        "model_artifact_version": "nfl-receiving-yards-v17.4",
        "artifact_checksum": CHECKSUM,
        "calibrator_version": "nfl-receiving-yards-cal-v2",
        "forward_prediction_n": 400,
        "forward_settled_n": 400,
        "eligible_n": 400,
        "calibration_status": "CALIBRATION_CERTIFIED_PASS",
        "policy_review_status": "PASS",
        "lifecycle_status": "PRODUCTION_REGISTERED",
        "action_canary_verified": True,
        "blockers": [],
        # Mirrors the payload fields emitted by
        # prop_lifecycle_autopilot.build_lifecycle_dashboard artifact rows.
        "payload": {
            "model_family": "NFL_RECEIVING_YARDS",
            "model_artifact_version": "nfl-receiving-yards-v17.4",
            "artifact_checksum": CHECKSUM,
            "forward_prediction_n": 400,
            "forward_settled_n": 400,
            "eligible_n": 400,
            "calibration_method": CALIBRATION_METHOD,
            "brier_score": 0.21,
            "log_loss": 0.63,
            "expected_calibration_error": 0.04,
            "calibration_bias": 0.01,
            "lower_bound_reliability_margin": 0.08,
            "calibration_status": "CALIBRATION_CERTIFIED_PASS",
            "policy_id": "V17_NFL_RECEIVING_YARDS_FORWARD_CERT_POLICY_V1",
            "policy_review_status": "PASS",
            "evidence_hash": "cert-evidence-hash-nfl-rec-1",
            "promotion_package_ready": True,
            "registry_lifecycle_state": "PROSPECTIVE_CERTIFIED",
            "registry_promoted": True,
            "registry_active": True,
            "lifecycle_status": "PRODUCTION_REGISTERED",
            "model_adapter_registered": True,
            "calibrator_adapter_registered": True,
            "hydration_route_registered": True,
            "action_canary_verified": True,
            "blockers": [],
        },
        "can_execute": False,
    }
    receipt = {
        "receipt_id": "receipt-nfl-rec-1",
        "created_at": "2026-12-10T01:00:00+00:00",
        "action_operation_id": "scoreWowV17PickRequest",
        "action_request_fingerprint": "fp-nfl-rec-1",
        "prediction_id": "pred-nfl-rec-1",
        "sport": "NFL",
        "stat_type": "RECEIVING_YARDS",
        "feature_schema_version": "v17-prop-features-v3",
        "model_family": "NFL_RECEIVING_YARDS",
        "model_artifact_version": "nfl-receiving-yards-v17.4",
        "artifact_checksum": CHECKSUM,
        "calibrator_version": "nfl-receiving-yards-cal-v2",
        "certification_id": "cert-nfl-rec-1",
        "calibration_evidence_hash": "cert-evidence-hash-nfl-rec-1",
        "raw_model_probability": 0.61,
        "calibrated_probability": 0.58,
        "calibrated_lower_bound": 0.54,
        "reconciliation_status": "PASS",
        "immutable_receipt_hash": "receipt-hash-nfl-rec-1",
        "can_execute": False,
    }
    return {
        "wow_prop_fitted_model_artifacts": [artifact],
        "wow_prop_lifecycle_health_snapshots": [snapshot],
        "wow_team_event_specialist_certifications": deepcopy(team_certs or []),
        "wow_prop_action_canary_receipts": deepcopy([receipt] if receipts is None else receipts),
        "wow_pick_request_row_states": deepcopy(
            [_terminal_row()] if terminals is None else terminals
        ),
    }


def _source_components(
    *,
    tables: dict[str, list[dict]] | None = None,
) -> tuple[ReadOnlyProductionEvidenceSource, object]:
    db = _FakeDB(tables if tables is not None else _production_tables())
    source = ReadOnlyProductionEvidenceSource(db)
    return source, db


def _source_loaded_prop_evidence(
    tables: dict[str, list[dict]] | None = None,
) -> CertificationRouteEvidence:
    source, _ = _source_components(tables=tables)
    loaded = source.load()
    return next(
        item
        for item in loaded.observations
        if isinstance(item, CertificationRouteEvidence)
        and item.sport == "NFL"
        and item.prop_category == "RECEIVING_YARDS"
    )


def _attested_prop_evidence(
    tables: dict[str, list[dict]] | None = None,
) -> CertificationRouteEvidence:
    """Source-attested evidence with independent-review fields filled for gates 1-5."""
    return replace(
        _source_loaded_prop_evidence(tables),
        deterministic_replay_ready=True,
        replay_status="DETERMINISTIC_REPLAY_READY_FOR_INDEPENDENT_REVIEW",
        leakage_free=True,
        leakage_status="LEAKAGE_CHECK_PASS",
        leakage_result={"status": "LEAKAGE_CHECK_PASS", "leakage_free": True},
        chronology_valid=True,
        chronology_status="CHRONOLOGY_CHECK_PASS",
        chronology_result={"status": "CHRONOLOGY_CHECK_PASS", "chronology_valid": True},
        independent_review_status="PASS",
        independent_reviewer="owner-independent-reviewer-2026-12",
        runtime_model_version="nfl-receiving-yards-v17.4",
        runtime_artifact_checksum=CHECKSUM,
        runtime_calibrator_version="nfl-receiving-yards-cal-v2",
        calibration_policy=None,
        calibration_cohort=PROP_COHORT,
        calibration_method=CALIBRATION_METHOD,
        calibration_policy_attestation=_prop_policy_attestation(),
    )


def _attested_team_evidence() -> CertificationRouteEvidence:
    base = _attested_prop_evidence()
    receipt = deepcopy(dict(base.canonical_action_receipt or {}))
    receipt.pop("stat_type", None)
    receipt.update(
        {
            "action_operation_id": "scoreWowTeamEventRequest",
            "prediction_id": "pred-nba-ml-1",
            "sport": "NBA",
            "market": "MONEYLINE",
            "feature_schema_version": "v17-nba-team-event-features-v2",
            "model_family": "NBA_MONEYLINE",
            "model_artifact_version": "nba-moneyline-v17.2",
            "calibrator_version": "nba-moneyline-cal-v1",
            "certification_id": "cert-nba-ml-1",
            "calibration_evidence_hash": "cert-evidence-hash-nba-ml-1",
        }
    )
    terminal = {
        "terminal_authority": TERMINAL_AUTHORITY,
        "terminal_label": "HOLD",
        "terminal_status": "COMPLETED",
        "terminal_receipt_id": "terminal-nba-ml-1",
        "prediction_id": "pred-nba-ml-1",
        "can_execute": False,
    }
    return replace(
        base,
        sport="NBA",
        surface="TEAM_EVENT",
        market="MONEYLINE",
        prop_category=None,
        stat_type=None,
        feature_schema_version="v17-nba-team-event-features-v2",
        controlling_specialist="wow.nba-game-winner-expert",
        model_family="NBA_MONEYLINE",
        model_version="nba-moneyline-v17.2",
        model_artifact_version="nba-moneyline-v17.2",
        calibrator_version="nba-moneyline-cal-v1",
        certification_id="cert-nba-ml-1",
        certification_evidence_hash="cert-evidence-hash-nba-ml-1",
        promotion_certification_id="cert-nba-ml-1",
        promotion_model_version="nba-moneyline-v17.2",
        runtime_model_version="nba-moneyline-v17.2",
        runtime_calibrator_version="nba-moneyline-cal-v1",
        calibration_policy=None,
        calibration_cohort=TEAM_COHORT,
        calibration_method=CALIBRATION_METHOD,
        calibration_policy_attestation=_team_policy_attestation(),
        canonical_action_receipt=receipt,
        action_receipts=(),
        terminal_result=None,
        terminal_results=(terminal,),
    )


def _first_failure(row: dict) -> tuple[str | None, list[str]]:
    return row["first_failing_gate"], row["first_failing_gate_blockers"]


def _all_booleans_true(value) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "can_execute" and item is not False:
                return True
            if _all_booleans_true(item):
                return True
    elif isinstance(value, list):
        return any(_all_booleans_true(item) for item in value)
    return False


def test_inventory_covers_every_sport_market_and_declared_prop_category() -> None:
    inventory = build_route_inventory()
    prop_sports = {sport for sport, _ in DECLARED_PROP_LANES}
    placeholder_sports = set(EXPECTED_TEAM_EVENT_SPORTS) - prop_sports
    expected_prop_rows = len(DECLARED_PROP_LANES) + len(placeholder_sports)

    assert len(EXPECTED_TEAM_EVENT_SPORTS) == 13
    assert len(DECLARED_PROP_LANES) == 93
    assert len(inventory) == len(EXPECTED_TEAM_EVENT_SPORTS) * 3 + expected_prop_rows
    assert len({row["route_id"] for row in inventory}) == len(inventory)
    assert sum(1 for row in inventory if row["surface"] == "TEAM_EVENT") == 39
    assert sum(1 for row in inventory if row["surface"] == "PROP") == expected_prop_rows
    assert {
        row["route_id"]
        for row in inventory
        if row["surface"] == "PROP" and row["prop_category"] is None
    } == {
        f"PLAYER_PROP:{sport}:{NO_PROP_CATEGORY_PLACEHOLDER}"
        for sport in placeholder_sports
    }

    report = build_certification_readiness_report()
    assert report["route_count"] == len(inventory)
    assert report["team_event_market_count"] == 39
    assert report["prop_category_count"] == expected_prop_rows
    assert report["certified_route_count"] == 0
    assert report["certified_routes"] == []
    assert report["status_counts"] == {NOT_CERTIFIED: len(inventory)}
    assert report["first_failing_gate_counts"] == {"FITTED_CANDIDATE": len(inventory)}
    assert report["report_only"] is True
    assert report["controller_approves"] is False
    assert report["controller_promotes"] is False
    assert report["automatic_certification"] is False
    assert report["automatic_promotion"] is False
    assert report["can_execute"] is False
    assert report["terminal_authority"] == TERMINAL_AUTHORITY
    assert _all_booleans_true(report) is False
    assert set(report["sports_in_inventory"]) == set(EXPECTED_TEAM_EVENT_SPORTS)
    required_route_fields = {
        "model_version",
        "artifact_checksum",
        "training_provenance",
        "training_sample_n",
        "forward_validation_sample_n",
        "calibration_metrics",
        "lower_bound_reliability",
        "leakage_result",
        "chronology_result",
        "independent_review_status",
        "independent_reviewer",
        "promotion_eligible",
        "production_adapter_status",
        "hydration_status",
        "canonical_action_receipt_status",
        "first_failing_gate",
        "next_missing_evidence",
    }
    placeholder_rows = [
        row
        for row in report["routes"]
        if row["surface"] == "PROP" and row["prop_category"] is None
    ]
    assert len(placeholder_rows) == len(placeholder_sports)
    assert all(
        "NO_CURRENT_PROP_CATEGORY_DECLARED" in row["first_failing_gate_blockers"]
        for row in placeholder_rows
    )
    for row in report["routes"]:
        assert required_route_fields.issubset(row)
        assert [gate["gate_id"] for gate in row["gates"]] == list(GATE_IDS)
        assert row["certified"] is False
        assert row["certification_status"] == NOT_CERTIFIED
        assert row["first_failing_gate"] == "FITTED_CANDIDATE"
        assert row["production_adapter_status"] == "HOLD"
        assert row["hydration_status"] == "HOLD"
        assert row["canonical_action_receipt_status"] == "HOLD"
        assert row["promotion_eligible"] is False
        assert row["independent_review_status"] in {"PASS", "HOLD", "FAIL"}
        assert row["can_execute"] is False
        assert row["promotion_eligibility"]["controller_approves"] is False
        assert row["promotion_eligibility"]["controller_promotes"] is False


def test_full_six_gate_prop_route_reports_certified_without_promoting() -> None:
    row = assess_route(_attested_prop_evidence())
    assert row["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    assert row["certified"] is True
    assert row["certification_status"] == CERTIFIED_ROUTE
    assert row["first_failing_gate"] is None
    assert row["first_failing_gate_number"] is None
    assert row["next_missing_evidence"] == []
    assert [gate["status"] for gate in row["gates"]] == ["PASS"] * 6
    assert row["promotion_eligible"] is True
    assert row["promotion_eligibility"]["status"] == "PROMOTED"
    assert row["promotion_eligibility"]["controller_approves"] is False
    assert row["promotion_eligibility"]["controller_promotes"] is False
    assert row["production_adapter_status"] == "PASS"
    assert row["hydration_status"] == "PASS"
    assert row["canonical_action_receipt_status"] == "PASS"
    assert row["action_receipt_details"]["receipt"]["operation_id"] == "scoreWowV17PickRequest"
    assert row["action_receipt_details"]["receipt"]["can_execute"] is False
    assert row["terminal_result"]["terminal_authority"] == TERMINAL_AUTHORITY
    assert row["report_only"] is True
    assert row["controller_approves"] is False
    assert row["controller_promotes"] is False
    assert row["automatic_certification"] is False
    assert row["automatic_promotion"] is False
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False

    assert row["source_verification"]["action_receipt"]["table"] == "wow_prop_action_canary_receipts"
    assert row["source_verification"]["terminal_result"]["table"] == "wow_pick_request_row_states"
    assert row["action_receipt_details"]["source_verified"] is True

    report = build_certification_readiness_report([_attested_prop_evidence()])
    assert report["route_count"] == len(build_route_inventory())
    assert report["certified_route_count"] == 1
    assert report["certified_routes"] == ["PLAYER_PROP:NFL:RECEIVING_YARDS"]
    assert report["first_failing_gate_counts"]["ALL_SIX_GATES_PASS"] == 1
    cert_row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    assert cert_row["certified"] is True


def test_team_event_route_rejects_reused_prop_source_attestations() -> None:
    row = assess_route(_attested_team_evidence())
    assert row["route_id"] == "TEAM_EVENT:NBA:WINNER"
    assert row["market"] == "MONEYLINE"
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    gate6 = next(
        gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE"
    )
    assert gate6["status"] == "HOLD"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert row["source_verification"]["action_receipt"] is None
    assert row["source_verification"]["terminal_result"] is None
    assert "scoreWowTeamEventRequest" in accepted_full_model_operation_ids("MONEYLINE")


def test_mapping_input_and_nested_evidence_groups_normalize() -> None:
    evidence = {
        "route_key": "PLAYER_PROP:NFL:RECEIVING_YARDS",
        "artifact": {
            "model_family": "NFL_RECEIVING_YARDS",
            "model_version": "nfl-receiving-yards-v17.4",
            "artifact_checksum": CHECKSUM,
            "calibrator_version": "nfl-receiving-yards-cal-v2",
            "fitted_model_present": True,
            "training_dataset_hash": "dataset-hash-nfl-rec-1",
            "training_code_sha": "code-sha-nfl-rec-1",
            "training_sample_n": 12000,
            "controlling_specialist": "wow.nfl-receiving-yards-prop-expert",
            "feature_schema_version": "v17-prop-features-v3",
            "calibration_cohort": PROP_COHORT,
            "calibration_method": CALIBRATION_METHOD,
        },
        "calibration": {
            "forward_validation_n": 400,
            "status": "CALIBRATION_CERTIFIED_PASS",
            "certified_pass": True,
            "calibration_policy_attestation": _prop_policy_attestation(),
            "metrics": {
                "brier_score": 0.21,
                "log_loss": 0.63,
                "ece": 0.04,
                "bias": 0.01,
                "lower_bound_reliability_margin": 0.08,
            },
        },
        "certification": {
            "deterministic_replay_ready": True,
            "leakage_free": True,
            "chronology_valid": True,
            "certification_id": "cert-nfl-rec-1",
            "evidence_hash": "cert-evidence-hash-nfl-rec-1",
        },
        "independent_review": {
            "status": "PASS",
            "reviewer": "owner-independent-reviewer-2026-12",
        },
        "promotion": {
            "promoted": True,
            "active": True,
            "lifecycle_state": "PROSPECTIVE_CERTIFIED",
            "certification_id": "cert-nfl-rec-1",
            "model_version": "nfl-receiving-yards-v17.4",
            "artifact_checksum": CHECKSUM,
        },
        "production_registration": {
            "model_adapter_registered": True,
            "calibrator_adapter_registered": True,
            "hydration_registered": True,
            "runtime_model_version": "nfl-receiving-yards-v17.4",
            "runtime_artifact_checksum": CHECKSUM,
            "runtime_calibrator_version": "nfl-receiving-yards-cal-v2",
        },
        "action_receipt": _receipt(),
        "terminal_result": full_prop_evidence()["terminal_result"],
        "can_execute": False,
    }
    normalized = CertificationRouteEvidence.from_mapping(evidence)
    row = assess_route(normalized)
    assert [gate["status"] for gate in row["gates"][:5]] == ["PASS"] * 5
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]

    # Raw route-key mappings cannot self-attest production provenance.
    report = build_certification_readiness_report(
        {"PLAYER_PROP:NFL:RECEIVING_YARDS": full_prop_evidence()}
    )
    assert next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )["certified"] is False

    attested_prop = _attested_prop_evidence()
    attested_report = build_certification_readiness_report(
        {"PLAYER_PROP:NFL:RECEIVING_YARDS": attested_prop}
    )
    assert next(
        route for route in attested_report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )["certified"] is True

    team_report = build_certification_readiness_report(
        {"TEAM_EVENT:NBA:MONEYLINE": _attested_team_evidence()}
    )
    assert next(
        route for route in team_report["routes"] if route["route_id"] == "TEAM_EVENT:NBA:WINNER"
    )["certified"] is False


@pytest.mark.parametrize(
    ("patch", "expected_status", "blocker"),
    [
        ({"model_version": None}, "HOLD", "MODEL_VERSION_REQUIRED"),
        ({"model_family": None}, "HOLD", "MODEL_FAMILY_REQUIRED"),
        ({"artifact_checksum": None}, "HOLD", "ARTIFACT_CHECKSUM_REQUIRED"),
        ({"artifact_checksum": "not-a-sha256"}, "FAIL", "ARTIFACT_CHECKSUM_INVALID"),
        ({"fitted_model_present": None}, "HOLD", "FITTED_MODEL_CONFIRMATION_REQUIRED"),
        ({"feature_schema_version": None}, "HOLD", "FEATURE_SCHEMA_VERSION_REQUIRED"),
        ({"calibrator_version": None}, "HOLD", "CALIBRATOR_VERSION_REQUIRED"),
        ({"training_dataset_hash": None, "training_code_sha": None}, "HOLD", "TRAINING_DATASET_HASH_REQUIRED"),
        ({"training_sample_n": 0}, "FAIL", "TRAINING_SAMPLE_SIZE_INVALID"),
        ({"training_sample_n": None}, "HOLD", "TRAINING_SAMPLE_SIZE_REQUIRED"),
        ({"fitted_model_present": False}, "HOLD", "FITTED_MODEL_REQUIRED"),
        ({"training_provenance_complete": False}, "HOLD", "TRAINING_PROVENANCE_INCOMPLETE"),
    ],
)
def test_gate_one_fitted_candidate_identity_and_provenance(
    patch: dict, expected_status: str, blocker: str
) -> None:
    evidence = full_prop_evidence()
    evidence.update(patch)
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "FITTED_CANDIDATE"
    assert row["first_failing_gate_status"] == expected_status
    assert blocker in row["first_failing_gate_blockers"]
    assert blocker in row["next_missing_evidence"]
    assert row["promotion_eligible"] is False


@pytest.mark.parametrize(
    ("patch", "expected_status", "blocker"),
    [
        ({"forward_validation_sample_n": 0}, "FAIL", "FORWARD_VALIDATION_SAMPLE_SIZE_INVALID"),
        ({"forward_validation_sample_n": None}, "HOLD", "FORWARD_VALIDATION_SAMPLE_SIZE_REQUIRED"),
        (
            {"calibration_status": "PHASE_A_PRECALIBRATION"},
            "HOLD",
            "PHASE_A_PRECALIBRATION_NOT_FORWARD_CERTIFICATION",
        ),
        ({"calibration_status": None, "calibration_certified_pass": None}, "HOLD", "FORWARD_CALIBRATION_CERTIFICATION_REQUIRED"),
        ({"calibration_certified_pass": False}, "HOLD", "FORWARD_CALIBRATION_CERTIFICATION_REQUIRED"),
        ({"calibration_status": "CALIBRATION_FAILED"}, "FAIL", "CALIBRATION_CERTIFICATION_FAILED"),
        ({"brier_score": None, "calibration_metrics": {"log_loss": 0.6, "expected_calibration_error": 0.04, "calibration_bias": 0.01, "lower_bound_reliability_margin": 0.08}}, "HOLD", "CALIBRATION_METRIC_REQUIRED:BRIER_SCORE"),
        ({"log_loss": -0.2}, "FAIL", "CALIBRATION_METRIC_INVALID:LOG_LOSS"),
        ({"expected_calibration_error": 1.5}, "FAIL", "CALIBRATION_METRIC_INVALID:EXPECTED_CALIBRATION_ERROR"),
        ({"calibration_metrics": {}}, "HOLD", "CALIBRATION_METRIC_REQUIRED:BRIER_SCORE"),
    ],
)
def test_gate_two_calibration_evidence_and_lower_bound(
    patch: dict, expected_status: str, blocker: str
) -> None:
    evidence = full_prop_evidence()
    evidence.update(patch)
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == expected_status
    assert blocker in row["first_failing_gate_blockers"]
    assert row["promotion_eligible"] is False


@pytest.mark.parametrize(
    ("policy_patch", "remove", "error_code"),
    [
        ({}, ("policy_id",), "CALIBRATION_POLICY_ID_REQUIRED"),
        ({}, ("review_status",), "CALIBRATION_POLICY_REVIEW_REQUIRED"),
        ({}, ("reviewed_by",), "CALIBRATION_POLICY_REVIEWER_REQUIRED"),
        ({"review_status": "PENDING"}, (), "CALIBRATION_POLICY_REVIEW_REQUIRED"),
        ({"reviewed_by": "self"}, (), "CALIBRATION_POLICY_REVIEWER_REQUIRED"),
        ({}, ("route_id",), "CALIBRATION_POLICY_LANE_REQUIRED"),
        ({}, ("model_artifact_version",), "CALIBRATION_POLICY_ARTIFACT_VERSION_REQUIRED"),
        ({}, ("artifact_checksum",), "CALIBRATION_POLICY_ARTIFACT_CHECKSUM_REQUIRED"),
        ({}, ("calibrator_version",), "CALIBRATION_POLICY_CALIBRATOR_REQUIRED"),
        ({}, ("feature_schema_version",), "CALIBRATION_POLICY_FEATURE_SCHEMA_REQUIRED"),
        ({}, ("calibration_cohort",), "CALIBRATION_POLICY_COHORT_REQUIRED"),
        ({}, ("calibration_method",), "CALIBRATION_POLICY_METHOD_REQUIRED"),
        ({}, ("min_forward_validation_n",), "CALIBRATION_POLICY_MIN_SAMPLE_SIZE_REQUIRED"),
        ({}, ("max_brier_score",), "CALIBRATION_POLICY_THRESHOLD_REQUIRED:BRIER_SCORE"),
        ({}, ("max_log_loss",), "CALIBRATION_POLICY_THRESHOLD_REQUIRED:LOG_LOSS"),
        ({}, ("max_ece",), "CALIBRATION_POLICY_THRESHOLD_REQUIRED:EXPECTED_CALIBRATION_ERROR"),
        ({}, ("max_abs_calibration_bias",), "CALIBRATION_POLICY_THRESHOLD_REQUIRED:CALIBRATION_BIAS"),
        ({}, ("min_lower_bound_reliability_margin",), "CALIBRATION_POLICY_THRESHOLD_REQUIRED:LOWER_BOUND_RELIABILITY_MARGIN"),
        ({"max_brier_score": "weak"}, (), "CALIBRATION_POLICY_INVALID"),
        ({"min_forward_validation_n": 0}, (), "CALIBRATION_POLICY_INVALID"),
    ],
)
def test_gate_two_reviewed_policy_requires_complete_fields(
    policy_patch: dict,
    remove: tuple[str, ...],
    error_code: str,
) -> None:
    policy = _prop_calibration_policy(**policy_patch)
    for key in remove:
        policy.pop(key, None)
    with pytest.raises(ValueError, match=error_code):
        _issue_registered_policy(policy)


def test_policy_issuer_requires_controller_registry_entry(monkeypatch) -> None:
    import v17.certification_readiness_controller as controller_module

    monkeypatch.setattr(controller_module, "_REVIEWED_CALIBRATION_POLICY_REGISTRY", {})
    with pytest.raises(ValueError, match="CALIBRATION_POLICY_NOT_REVIEWED"):
        _issue_reviewed_calibration_policy_attestation(_prop_calibration_policy())
    with pytest.raises(ValueError, match="CALIBRATION_POLICY_NOT_REVIEWED"):
        _issue_reviewed_calibration_policy_attestation("CALLER_SELF_DECLARED")


def test_policy_issuer_rejects_registry_id_mismatch(monkeypatch) -> None:
    import v17.certification_readiness_controller as controller_module

    monkeypatch.setattr(
        controller_module,
        "_REVIEWED_CALIBRATION_POLICY_REGISTRY",
        {"CALLER_SELF_DECLARED": _prop_calibration_policy()},
    )
    with pytest.raises(ValueError, match="CALIBRATION_POLICY_ID_MISMATCH"):
        _issue_reviewed_calibration_policy_attestation("CALLER_SELF_DECLARED")


@pytest.mark.parametrize(
    ("policy_patch", "error_code"),
    [
        (
            {"min_forward_validation_n": 1},
            "CALIBRATION_POLICY_BOUND_TOO_WEAK:MIN_FORWARD_VALIDATION_N",
        ),
        (
            {"min_settled_predictions": 1},
            "CALIBRATION_POLICY_BOUND_TOO_WEAK:MIN_SETTLED_PREDICTIONS",
        ),
        (
            {"max_brier_score": 1.0},
            "CALIBRATION_POLICY_BOUND_TOO_WEAK:BRIER_SCORE",
        ),
        (
            {"max_log_loss": 100.0},
            "CALIBRATION_POLICY_BOUND_TOO_WEAK:LOG_LOSS",
        ),
        (
            {"max_ece": 1.0},
            "CALIBRATION_POLICY_BOUND_TOO_WEAK:EXPECTED_CALIBRATION_ERROR",
        ),
        (
            {"max_abs_calibration_bias": 1.0},
            "CALIBRATION_POLICY_BOUND_TOO_WEAK:CALIBRATION_BIAS",
        ),
        (
            {"min_lower_bound_reliability_margin": -1.0},
            "CALIBRATION_POLICY_BOUND_TOO_WEAK:LOWER_BOUND_RELIABILITY_MARGIN",
        ),
    ],
)
def test_gate_two_reviewed_policy_rejects_weak_bounds(
    policy_patch: dict, error_code: str
) -> None:
    with pytest.raises(ValueError, match=error_code):
        _issue_registered_policy(_prop_calibration_policy(**policy_patch))


@pytest.mark.parametrize(
    ("policy_patch", "blocker"),
    [
        ({"route_id": "PLAYER_PROP:NFL:RUSHING_YARDS"}, "CALIBRATION_POLICY_LANE_MISMATCH"),
        (
            {"model_artifact_version": "nfl-receiving-yards-v17.5"},
            "CALIBRATION_POLICY_ARTIFACT_VERSION_MISMATCH",
        ),
        (
            {"artifact_checksum": OTHER_CHECKSUM},
            "CALIBRATION_POLICY_ARTIFACT_CHECKSUM_MISMATCH",
        ),
        (
            {"calibrator_version": "nfl-receiving-yards-cal-v3"},
            "CALIBRATION_POLICY_CALIBRATOR_MISMATCH",
        ),
        (
            {"feature_schema_version": "v17-prop-features-v4"},
            "CALIBRATION_POLICY_FEATURE_SCHEMA_MISMATCH",
        ),
        (
            {"calibration_cohort": "ARTIFACT_COHORT|PLAYER_PROP:NFL:RUSHING_YARDS"},
            "CALIBRATION_POLICY_COHORT_MISMATCH",
        ),
        ({"calibration_method": "ISOTONIC_V1"}, "CALIBRATION_POLICY_METHOD_MISMATCH"),
    ],
)
def test_gate_two_policy_attestation_binds_exact_evidence(
    policy_patch: dict, blocker: str
) -> None:
    attestation = _prop_policy_attestation(**policy_patch)
    evidence = replace(
        _attested_prop_evidence(), calibration_policy_attestation=attestation
    )
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert blocker in row["first_failing_gate_blockers"]


def test_gate_two_rejects_caller_supplied_policy_mapping() -> None:
    evidence = replace(
        _attested_prop_evidence(),
        calibration_policy_attestation=None,
        calibration_policy=_prop_calibration_policy(),
    )
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "CALIBRATION_POLICY_NOT_CONTROLLER_ATTESTED" in row["first_failing_gate_blockers"]


def test_mapping_caller_policy_is_rejected_without_controller_attestation() -> None:
    evidence = full_prop_evidence()
    evidence.pop("calibration_policy_attestation")
    evidence["calibration_policy"] = _prop_calibration_policy()
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "CALIBRATION_POLICY_NOT_CONTROLLER_ATTESTED" in row["first_failing_gate_blockers"]


def test_gate_two_self_declared_weak_policy_cannot_certify_all_six_gates() -> None:
    weak_policy = {
        **_prop_calibration_policy(),
        "policy_id": "CALLER_SELF_DECLARED",
        "reviewed_by": "self",
        "min_forward_validation_n": 1,
        "max_brier_score": 1.0,
        "max_log_loss": 100.0,
        "max_ece": 1.0,
        "max_abs_calibration_bias": 1.0,
        "min_lower_bound_reliability_margin": -1.0,
    }
    evidence = replace(
        _attested_prop_evidence(),
        calibration_policy=weak_policy,
        calibration_policy_attestation=None,
        forward_validation_sample_n=1,
        calibration_metrics=_weak_calibration_metrics(),
    )
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["certification_status"] == NOT_CERTIFIED
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "CALIBRATION_POLICY_NOT_CONTROLLER_ATTESTED" in row["first_failing_gate_blockers"]
    gate2 = next(gate for gate in row["gates"] if gate["gate_id"] == "CALIBRATION_EVIDENCE")
    assert gate2["status"] == "FAIL"


def test_gate_two_rejects_caller_policy_even_when_attestation_is_present() -> None:
    weak_policy = {
        **_prop_calibration_policy(),
        "policy_id": "CALLER_SELF_DECLARED",
        "max_brier_score": 1.0,
    }
    evidence = replace(_attested_prop_evidence(), calibration_policy=weak_policy)
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "CALIBRATION_POLICY_NOT_CONTROLLER_ATTESTED" in row["first_failing_gate_blockers"]


def test_forged_policy_attestation_is_rejected_without_controller_membership() -> None:
    import v17.certification_readiness_controller as controller_module

    base = _attested_prop_evidence()
    real = base.calibration_policy_attestation
    assert real is not None
    forged = controller_module.ReviewedCalibrationPolicyAttestation(
        **{field_name: getattr(real, field_name) for field_name in real.__dataclass_fields__}
    )
    row = assess_route(replace(base, calibration_policy_attestation=forged))
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "CALIBRATION_POLICY_ATTESTATION_INVALID" in row["first_failing_gate_blockers"]


@pytest.mark.parametrize("policy", [None, {}])
def test_gate_two_weak_n1_without_policy_fails_closed(policy) -> None:
    evidence = replace(
        _attested_prop_evidence(),
        calibration_policy=policy,
        calibration_policy_attestation=None,
        forward_validation_sample_n=1,
        calibration_metrics=_weak_calibration_metrics(),
    )
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "CALIBRATION_POLICY_REQUIRED" in row["first_failing_gate_blockers"]
    gate2 = next(gate for gate in row["gates"] if gate["gate_id"] == "CALIBRATION_EVIDENCE")
    assert gate2["status"] == "HOLD"
    assert gate2["passed"] is False


def test_mapping_settled_count_cannot_satisfy_forward_validation_count() -> None:
    evidence = full_prop_evidence()
    evidence.pop("forward_validation_sample_n")
    evidence["forward_settled_n"] = 400
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "FORWARD_VALIDATION_SAMPLE_SIZE_REQUIRED" in row["first_failing_gate_blockers"]
    assert row["forward_validation_sample_n"] is None
    assert row["forward_settled_n"] == 400


def test_report_uses_actual_forward_settled_count() -> None:
    evidence = replace(
        _attested_prop_evidence(),
        forward_validation_sample_n=400,
        forward_settled_n=123,
    )
    row = assess_route(evidence)
    assert row["certified"] is True
    assert row["forward_validation_sample_n"] == 400
    assert row["forward_settled_n"] == 123


def test_gate_two_weak_sample_and_metrics_fail_reviewed_policy_bounds() -> None:
    evidence = replace(
        _attested_prop_evidence(),
        forward_validation_sample_n=1,
        calibration_metrics=_weak_calibration_metrics(),
    )
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    for blocker in (
        "CALIBRATION_POLICY_THRESHOLD_FAILED:MIN_FORWARD_VALIDATION_N",
        "CALIBRATION_POLICY_THRESHOLD_FAILED:BRIER_SCORE",
        "CALIBRATION_POLICY_THRESHOLD_FAILED:LOG_LOSS",
        "CALIBRATION_POLICY_THRESHOLD_FAILED:EXPECTED_CALIBRATION_ERROR",
        "CALIBRATION_POLICY_THRESHOLD_FAILED:CALIBRATION_BIAS",
        "CALIBRATION_POLICY_THRESHOLD_FAILED:LOWER_BOUND_RELIABILITY_MARGIN",
    ):
        assert blocker in row["first_failing_gate_blockers"]


def test_gate_two_checks_every_present_min_sample_threshold() -> None:
    attestation = _prop_policy_attestation(min_settled_predictions=200)
    evidence = replace(
        _attested_prop_evidence(),
        forward_validation_sample_n=400,
        forward_settled_n=1,
        calibration_policy=None,
        calibration_policy_attestation=attestation,
    )
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "CALIBRATION_POLICY_THRESHOLD_FAILED:MIN_SETTLED_PREDICTIONS" in row["first_failing_gate_blockers"]


@pytest.mark.parametrize(
    ("patch", "expected_status", "blocker"),
    [
        ({"deterministic_replay_ready": False}, "FAIL", "DETERMINISTIC_REPLAY_FAILED"),
        ({"deterministic_replay_ready": None, "replay_status": None}, "HOLD", "DETERMINISTIC_REPLAY_REQUIRED"),
        ({"leakage_free": False}, "FAIL", "LEAKAGE_DETECTED"),
        ({"leakage_free": None, "leakage_result": None, "leakage_status": None}, "HOLD", "LEAKAGE_CHECK_REQUIRED"),
        ({"leakage_result": {"violations": ["LABEL_CHRONOLOGY_LEAK"]}}, "FAIL", "LEAKAGE_DETECTED"),
        ({"chronology_valid": False}, "FAIL", "CHRONOLOGY_VIOLATION"),
        ({"chronology_valid": None, "chronology_result": None, "chronology_status": None}, "HOLD", "CHRONOLOGY_CHECK_REQUIRED"),
        ({"independent_review_status": "FAIL", "independent_reviewer": "reviewer-1"}, "FAIL", "INDEPENDENT_REVIEW_FAILED"),
        ({"independent_review_status": "HOLD", "independent_reviewer": "reviewer-1"}, "HOLD", "INDEPENDENT_REVIEW_HOLD"),
        ({"independent_review_status": "PASS", "independent_reviewer": None}, "HOLD", "INDEPENDENT_REVIEWER_REQUIRED"),
        ({"independent_review_status": None, "independent_reviewer": None}, "HOLD", "INDEPENDENT_REVIEW_REQUIRED"),
        ({"independent_review_status": "MAYBE"}, "HOLD", "INDEPENDENT_REVIEW_STATUS_INVALID"),
        ({"certification_id": None}, "HOLD", "CERTIFICATION_ID_REQUIRED"),
        ({"certification_evidence_hash": None}, "HOLD", "CERTIFICATION_EVIDENCE_HASH_REQUIRED"),
    ],
)
def test_gate_three_certification_replay_leakage_chronology_review(
    patch: dict, expected_status: str, blocker: str
) -> None:
    evidence = full_prop_evidence()
    evidence.update(patch)
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "CERTIFICATION"
    assert row["first_failing_gate_status"] == expected_status
    assert blocker in row["first_failing_gate_blockers"]


def test_condition_hold_status_blocks_despite_true_flag() -> None:
    evidence = full_prop_evidence()
    evidence["leakage_free"] = True
    evidence["leakage_result"] = {"leakage_free": True, "status": "LEAKAGE_CHECK_HOLD"}
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "CERTIFICATION"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "LEAKAGE_CHECK_REQUIRED" in row["first_failing_gate_blockers"]

    evidence = full_prop_evidence()
    evidence["chronology_valid"] = True
    evidence["chronology_result"] = {"chronology_valid": True, "status": "CHRONOLOGY_CHECK_REQUIRED"}
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "CERTIFICATION"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "CHRONOLOGY_CHECK_REQUIRED" in row["first_failing_gate_blockers"]


def test_gate_three_nested_leakage_violation_reports_violation_code() -> None:
    evidence = full_prop_evidence()
    evidence["leakage_free"] = True
    evidence["leakage_result"] = {"violations": ["LABEL_CHRONOLOGY_LEAK"], "status": "LEAKAGE_CHECK_FAIL"}
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "CERTIFICATION"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "LEAKAGE_DETECTED" in row["first_failing_gate_blockers"]
    assert "LABEL_CHRONOLOGY_LEAK" in row["first_failing_gate_blockers"]


@pytest.mark.parametrize(
    ("patch", "expected_status", "blocker"),
    [
        ({"promoted": False}, "HOLD", "EXACT_ARTIFACT_NOT_PROMOTED"),
        ({"active": False}, "HOLD", "EXACT_ARTIFACT_NOT_ACTIVE"),
        ({"lifecycle_state": "SHADOW"}, "HOLD", "CERTIFIED_LIFECYCLE_STATE_REQUIRED"),
        ({"promotion_blockers": ["OWNER_REVIEW_REQUIRED"]}, "HOLD", "PROMOTION_BLOCKERS_UNRESOLVED"),
        ({"promotion_model_version": "nfl-receiving-yards-v17.3"}, "FAIL", "PROMOTION_ARTIFACT_VERSION_MISMATCH"),
        ({"promotion_artifact_checksum": OTHER_CHECKSUM}, "FAIL", "PROMOTION_ARTIFACT_CHECKSUM_MISMATCH"),
        ({"promotion_certification_id": "cert-other"}, "FAIL", "PROMOTION_CERTIFICATION_ID_MISMATCH"),
        ({"promotion_model_version": None}, "HOLD", "PROMOTION_MODEL_VERSION_REQUIRED"),
        ({"promotion_artifact_checksum": None}, "HOLD", "PROMOTION_ARTIFACT_CHECKSUM_REQUIRED"),
        ({"promotion_certification_id": None}, "HOLD", "PROMOTION_CERTIFICATION_ID_REQUIRED"),
    ],
)
def test_gate_four_governed_promotion_and_exact_identity(
    patch: dict, expected_status: str, blocker: str
) -> None:
    evidence = full_prop_evidence()
    evidence.update(patch)
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "GOVERNED_PROMOTION"
    assert row["first_failing_gate_status"] == expected_status
    assert blocker in row["first_failing_gate_blockers"]


def test_gate_four_not_yet_promoted_is_eligible_but_controller_does_not_promote() -> None:
    evidence = full_prop_evidence()
    evidence.update({"promoted": False, "active": False, "lifecycle_state": None})
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "GOVERNED_PROMOTION"
    assert row["promotion_eligible"] is True
    assert row["promotion_eligibility"]["status"] == "ELIGIBLE_FOR_GOVERNED_PROMOTION"
    assert row["promotion_eligibility"]["requires_manual_governed_transition"] is True
    assert row["promotion_eligibility"]["controller_approves"] is False
    assert row["promotion_eligibility"]["controller_promotes"] is False
    assert row["certified"] is False


def test_gate_four_identity_mismatch_withdraws_promotion_eligibility() -> None:
    evidence = full_prop_evidence()
    evidence["promotion_artifact_checksum"] = OTHER_CHECKSUM
    row = assess_route(evidence)
    assert row["promotion_eligible"] is False
    assert row["promotion_eligibility"]["status"] == "IDENTITY_MISMATCH"


@pytest.mark.parametrize(
    ("patch", "expected_status", "blocker"),
    [
        ({"model_adapter_registered": False}, "HOLD", "MODEL_FAMILY_RUNTIME_ADAPTER_REQUIRED"),
        ({"calibrator_adapter_registered": False}, "HOLD", "CALIBRATOR_RUNTIME_ADAPTER_REQUIRED"),
        ({"hydration_registered": False}, "HOLD", "EXACT_ROUTE_HYDRATION_REQUIRED"),
        ({"runtime_model_version": None}, "HOLD", "RUNTIME_MODEL_VERSION_REQUIRED"),
        ({"runtime_artifact_checksum": None}, "HOLD", "RUNTIME_ARTIFACT_CHECKSUM_REQUIRED"),
        ({"runtime_calibrator_version": None}, "HOLD", "RUNTIME_CALIBRATOR_VERSION_REQUIRED"),
        ({"runtime_model_version": "nfl-receiving-yards-v17.3"}, "FAIL", "RUNTIME_MODEL_VERSION_MISMATCH"),
        ({"runtime_artifact_checksum": OTHER_CHECKSUM}, "FAIL", "RUNTIME_ARTIFACT_CHECKSUM_MISMATCH"),
        ({"runtime_calibrator_version": "other-calibrator"}, "FAIL", "RUNTIME_CALIBRATOR_VERSION_MISMATCH"),
    ],
)
def test_gate_five_production_registration_and_hydration(
    patch: dict, expected_status: str, blocker: str
) -> None:
    evidence = full_prop_evidence()
    evidence.update(patch)
    if "model_adapter_registered" in patch:
        evidence["production_adapter"] = {
            "model_adapter_registered": patch["model_adapter_registered"],
            "calibrator_adapter_registered": True,
        }
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_REGISTRATION"
    assert row["first_failing_gate_status"] == expected_status
    assert blocker in row["first_failing_gate_blockers"]


def _with_receipt_patch(patch: dict, *, remove: tuple[str, ...] = ()) -> CertificationRouteEvidence:
    evidence = _attested_prop_evidence()
    receipt = deepcopy(dict(evidence.canonical_action_receipt or {}))
    for key in remove:
        receipt.pop(key, None)
    receipt.update(patch)
    return replace(
        evidence,
        canonical_action_receipt=receipt,
        action_receipts=(),
        terminal_result=None,
        terminal_results=evidence.terminal_results,
    )


@pytest.mark.parametrize(
    ("patch", "remove", "expected_status", "blocker"),
    [
        ({"production": False}, (), "FAIL", "ACTION_RECEIPT_NON_PRODUCTION"),
        ({"production": None, "synthetic": True}, (), "FAIL", "ACTION_RECEIPT_NON_PRODUCTION"),
        ({"production": None, "source": "local_test"}, (), "FAIL", "ACTION_RECEIPT_NON_PRODUCTION"),
        ({"action_operation_id": "scoreUnapprovedEndpoint"}, (), "FAIL", "ACTION_RECEIPT_OPERATION_NOT_CANONICAL"),
        ({"sport": "NBA"}, (), "FAIL", "ACTION_RECEIPT_SPORT_MISMATCH"),
        ({"stat_type": "RUSHING_YARDS"}, (), "FAIL", "ACTION_RECEIPT_STAT_TYPE_MISMATCH"),
        ({"model_artifact_version": "other-version"}, (), "FAIL", "ACTION_RECEIPT_MODEL_VERSION_MISMATCH"),
        ({"artifact_checksum": OTHER_CHECKSUM}, (), "FAIL", "ACTION_RECEIPT_ARTIFACT_CHECKSUM_MISMATCH"),
        ({"certification_id": "other-cert"}, (), "FAIL", "ACTION_RECEIPT_CERTIFICATION_ID_MISMATCH"),
        ({"calibration_evidence_hash": "other-hash"}, (), "FAIL", "ACTION_RECEIPT_CERTIFICATION_EVIDENCE_HASH_MISMATCH"),
        ({"reconciliation_status": "FAILED"}, (), "FAIL", "ACTION_RECEIPT_RECONCILIATION_FAILED"),
        ({"reconciliation_status": None}, (), "HOLD", "ACTION_RECEIPT_RECONCILIATION_REQUIRED"),
        ({"calibrated_lower_bound": 0.60}, (), "FAIL", "ACTION_RECEIPT_PROBABILITY_PACKAGE_INVALID"),
        ({"raw_model_probability": 1.2}, (), "FAIL", "ACTION_RECEIPT_PROBABILITY_PACKAGE_INVALID"),
        ({"calibrated_probability": None}, (), "HOLD", "ACTION_RECEIPT_PROBABILITY_PACKAGE_REQUIRED"),
        ({"prediction_id": None}, (), "HOLD", "ACTION_RECEIPT_PREDICTION_ID_REQUIRED"),
        ({"immutable_receipt_hash": None}, (), "HOLD", "ACTION_RECEIPT_IMMUTABLE_HASH_REQUIRED"),
    ],
)
def test_gate_six_canonical_action_receipt_and_terminal_result(
    patch: dict, remove: tuple[str, ...], expected_status: str, blocker: str
) -> None:
    evidence = _with_receipt_patch(patch, remove=remove)
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == expected_status
    assert blocker in row["first_failing_gate_blockers"]


def test_gate_six_missing_receipt_or_terminal_points_to_missing_evidence() -> None:
    evidence = full_prop_evidence()
    evidence["canonical_action_receipt"] = None
    evidence["terminal_result"] = {}
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "CANONICAL_ACTION_RECEIPT_REQUIRED" in row["first_failing_gate_blockers"]
    assert "TERMINAL_RESULT_REQUIRED" in row["first_failing_gate_blockers"]

    evidence = full_prop_evidence()
    evidence["canonical_action_receipt"] = None
    row = assess_route(evidence)
    # The top-level terminal result alone cannot satisfy gate 6.
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert "CANONICAL_ACTION_RECEIPT_REQUIRED" in row["first_failing_gate_blockers"]
    assert row["canonical_action_receipt_status"] == "HOLD"


def test_production_provenance_contradictions_fail_closed() -> None:
    row = assess_route(_with_receipt_patch({"environment": "test"}))
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "ACTION_RECEIPT_NON_PRODUCTION" in row["first_failing_gate_blockers"]

    row = assess_route(_with_receipt_patch({"production": False}))
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert "ACTION_RECEIPT_NON_PRODUCTION" in row["first_failing_gate_blockers"]

    row = assess_route(_with_receipt_patch({"production": None, "source": "staging"}))
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert "ACTION_RECEIPT_NON_PRODUCTION" in row["first_failing_gate_blockers"]

    # Caller-supplied positive flags or source strings are ignored, never proof.
    for mutate in (
        lambda ev: ev.update({"evidence_source": "PRODUCTION_DB"}),
        lambda ev: ev.update({"evidence_source": "LOCAL_TEST"}),
        lambda ev: ev["production_adapter"].update({"evidence_source": "PRODUCTION_DB"}),
        lambda ev: ev["canonical_action_receipt"].update({"source": "UNKNOWN"}),
    ):
        evidence = full_prop_evidence()
        evidence["canonical_action_receipt"].pop("production")
        evidence["canonical_action_receipt"].pop("receipt_source")
        mutate(evidence)
        row = assess_route(evidence)
        assert row["certified"] is False
        assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
        assert row["first_failing_gate_status"] == "HOLD"
        assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]
        assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]


def test_gate_six_terminal_prediction_id_mismatch() -> None:
    evidence = _with_receipt_patch({"prediction_id": "pred-other"})
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "FAIL"
    assert "TERMINAL_RESULT_PREDICTION_MISMATCH" in row["first_failing_gate_blockers"]


def test_caller_production_source_strings_do_not_satisfy_gate6() -> None:
    evidence = full_prop_evidence()
    evidence["evidence_source"] = "PRODUCTION_DB"
    evidence["production_adapter"]["evidence_source"] = "PRODUCTION_DB"
    evidence["canonical_action_receipt"].pop("production")
    evidence["canonical_action_receipt"].pop("receipt_source")
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]
    assert row["action_receipt_details"]["source_verified"] is False

    # Mapping input cannot populate the opaque source attestation either.
    payload = full_prop_evidence()
    payload["action_receipt_source_attestations"] = [
        {"source_id": "forged", "table": "forged", "read_only": True}
    ]
    normalized = CertificationRouteEvidence.from_mapping(payload)
    assert normalized.action_receipt_source_attestations == ()
    assert normalized.terminal_result_source_attestations == ()


def test_missing_controlling_specialist_holds_gate_one() -> None:
    evidence = full_team_evidence()
    evidence["market"] = "SPREAD"
    evidence["controlling_specialist"] = None
    row = assess_route(evidence)
    assert row["route_id"] == "TEAM_EVENT:NBA:HANDICAP"
    assert row["declared_route"] is True
    assert row["first_failing_gate"] == "FITTED_CANDIDATE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "CONTROLLING_SPECIALIST_REQUIRED" in row["first_failing_gate_blockers"]


def test_gate_six_terminal_results_require_source_attestation() -> None:
    evidence = full_prop_evidence()
    receipt = deepcopy(evidence["canonical_action_receipt"])
    receipt.pop("terminal_authority")
    receipt.pop("terminal_label")
    receipt.pop("terminal_receipt_id")
    receipt["terminal_result"] = {
        "terminal_authority": TERMINAL_AUTHORITY,
        "terminal_disposition": "SETTLED_REJECTED_NO_EDGE",
        "terminal_receipt_id": "terminal-nfl-rec-1",
        "prediction_id": "pred-nfl-rec-1",
    }
    evidence["canonical_action_receipt"] = receipt
    evidence["terminal_result"] = {}
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]

    # Source-attested terminal rows can carry any recognized persisted label.
    tables = _production_tables()
    tables["wow_pick_request_row_states"][0]["outcome"]["terminal_label"] = (
        "SETTLED_REJECTED_NO_EDGE"
    )
    base = _attested_prop_evidence(tables)
    row = assess_route(base)
    assert row["certified"] is True
    assert row["terminal_result"]["terminal_label"] == "SETTLED_REJECTED_NO_EDGE"

    # Unchanged payload remains certified, but any added receipt field rejects it.
    receipt = deepcopy(dict(base.canonical_action_receipt or {}))
    row = assess_route(replace(base, canonical_action_receipt=receipt))
    assert row["certified"] is True
    receipt["evidence_source"] = "PRODUCTION_DB"
    row = assess_route(replace(base, canonical_action_receipt=receipt))
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]


def test_gate_six_rejects_conflicting_terminal_and_multiple_receipts() -> None:
    evidence = full_prop_evidence()
    evidence["terminal_result"] = {
        "terminal_authority": TERMINAL_AUTHORITY,
        "terminal_label": "PASS",
    }
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert "TERMINAL_RESULT_CONFLICT" in row["first_failing_gate_blockers"]

    evidence = _attested_prop_evidence()
    bad = deepcopy(dict(evidence.canonical_action_receipt or {}))
    bad["artifact_checksum"] = OTHER_CHECKSUM
    evidence = replace(evidence, action_receipts=(bad,))
    row = assess_route(evidence)
    assert row["certified"] is True  # the exact matching receipt still passes
    assert "ACTION_RECEIPT_ARTIFACT_CHECKSUM_MISMATCH" in row["action_receipt_details"]["receipt"]["other_receipt_blockers"]


def test_placeholder_identities_and_opaque_provenance_never_certify() -> None:
    evidence = full_prop_evidence()
    evidence.update(
        {
            "model_version": "UNKNOWN",
            "model_family": "N/A",
            "calibrator_version": "TBD",
            "feature_schema_version": "N/A",
            "certification_id": "TBD",
            "certification_evidence_hash": "UNKNOWN",
            "independent_reviewer": "N/A",
        }
    )
    row = assess_route(evidence)
    assert row["certified"] is False
    assert row["first_failing_gate"] == "FITTED_CANDIDATE"
    assert "MODEL_VERSION_REQUIRED" in row["first_failing_gate_blockers"]
    assert "MODEL_FAMILY_REQUIRED" in row["first_failing_gate_blockers"]
    assert "CALIBRATOR_VERSION_REQUIRED" in row["first_failing_gate_blockers"]
    assert "FEATURE_SCHEMA_VERSION_REQUIRED" in row["first_failing_gate_blockers"]
    certification_gate = next(gate for gate in row["gates"] if gate["gate_id"] == "CERTIFICATION")
    assert "INDEPENDENT_REVIEWER_REQUIRED" in certification_gate["blockers"]
    assert "CERTIFICATION_ID_REQUIRED" in certification_gate["blockers"]
    assert "CERTIFICATION_EVIDENCE_HASH_REQUIRED" in certification_gate["blockers"]

    for provenance in ("trust-me", {"foo": "bar"}):
        evidence = full_prop_evidence()
        evidence.pop("training_dataset_hash")
        evidence.pop("training_code_sha")
        evidence["training_provenance"] = provenance
        row = assess_route(evidence)
        assert row["certified"] is False
        assert row["first_failing_gate"] == "FITTED_CANDIDATE"
        assert "TRAINING_DATASET_HASH_REQUIRED" in row["first_failing_gate_blockers"]
        assert "TRAINING_CODE_SHA_REQUIRED" in row["first_failing_gate_blockers"]


def test_terminal_result_requires_recognized_label_and_receipt_links() -> None:
    evidence = full_prop_evidence()
    evidence["terminal_result"]["terminal_label"] = "TOTALLY_MADE_UP"
    evidence["canonical_action_receipt"]["terminal_label"] = "TOTALLY_MADE_UP"
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "TERMINAL_RESULT_UNRECOGNIZED" in row["first_failing_gate_blockers"]

    evidence = full_prop_evidence()
    evidence["terminal_result"].pop("prediction_id")
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "TERMINAL_RESULT_PREDICTION_ID_REQUIRED" in row["first_failing_gate_blockers"]

    evidence = full_prop_evidence()
    evidence["terminal_result"].pop("terminal_receipt_id")
    evidence["canonical_action_receipt"].pop("terminal_receipt_id")
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "TERMINAL_RESULT_RECEIPT_ID_REQUIRED" in row["first_failing_gate_blockers"]


def test_mapping_key_conflict_is_rejected() -> None:
    with pytest.raises(ValueError, match="conflicts with route key"):
        build_certification_readiness_report(
            {"PLAYER_PROP:NFL:RECEIVING_YARDS": full_team_evidence()}
        )
    with pytest.raises(ValueError, match="conflicts with route key"):
        build_certification_readiness_report(
            {"TEAM_EVENT:NBA:MONEYLINE": full_prop_evidence()}
        )
    conflicting_payload = full_prop_evidence()
    conflicting_payload["route_key"] = "PLAYER_PROP:NBA:POINTS"
    with pytest.raises(ValueError, match="conflicts with route key"):
        assess_route(conflicting_payload)


def test_can_execute_true_is_rejected_everywhere() -> None:
    evidence = full_prop_evidence()
    evidence["can_execute"] = True
    with pytest.raises(ValueError, match="execution authority"):
        assess_route(evidence)
    with pytest.raises(ValueError, match="execution authority"):
        build_certification_readiness_report([evidence])

    evidence = full_prop_evidence()
    evidence["canonical_action_receipt"]["can_execute"] = True
    with pytest.raises(ValueError, match="execution authority"):
        assess_route(evidence)

    evidence = full_prop_evidence()
    evidence["terminal_result"]["can_execute"] = True
    with pytest.raises(ValueError, match="execution authority"):
        assess_route(evidence)

    with pytest.raises(ValueError, match="execution authority"):
        assess_route(CertificationRouteEvidence(sport="NFL", can_execute=True))


def test_missing_can_execute_false_on_receipt_is_only_hold_not_pass() -> None:
    evidence = full_prop_evidence()
    evidence["canonical_action_receipt"].pop("can_execute")
    row = assess_route(evidence)
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "ACTION_RECEIPT_CAN_EXECUTE_FALSE_REQUIRED" in row["first_failing_gate_blockers"]


def test_undeclared_extra_routes_are_preserved_never_certified_or_dropped() -> None:
    extra = full_prop_evidence()
    extra["prop_category"] = "KICKING_POINTS"
    extra.pop("declared_route", None)
    row = assess_route(extra)
    assert row["route_id"] == "PLAYER_PROP:NFL:KICKING_POINTS"
    assert row["declared_route"] is False
    assert row["certified"] is False
    assert row["first_failing_gate"] == "FITTED_CANDIDATE"
    assert "PROP_ROUTE_NOT_DECLARED" in row["first_failing_gate_blockers"]

    report = build_certification_readiness_report([extra])
    assert report["route_count"] == len(build_route_inventory()) + 1
    assert report["certified_route_count"] == 0
    extra_row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:KICKING_POINTS"
    )
    assert extra_row["declared_route"] is False
    assert extra_row["certified"] is False

    team_extra = full_team_evidence()
    team_extra["market"] = "WINNER_MARGIN"
    team_extra["surface"] = "TEAM_EVENT"
    team_extra["sport"] = "NBA"
    row = assess_route(team_extra)
    assert row["route_id"] == "TEAM_EVENT:NBA:WINNER_MARGIN"
    assert row["declared_route"] is False
    assert row["first_failing_gate"] == "FITTED_CANDIDATE"
    assert "TEAM_EVENT_MARKET_NOT_DECLARED" in row["first_failing_gate_blockers"]

    unclassified_prop = full_prop_evidence()
    unclassified_prop["sport"] = "LACROSSE"
    unclassified_prop["prop_category"] = None
    unclassified_prop["surface"] = "PROP"
    row = assess_route(unclassified_prop)
    assert row["route_id"] == f"PLAYER_PROP:LACROSSE:{NO_PROP_CATEGORY_PLACEHOLDER}"
    assert row["declared_route"] is False
    assert "NO_CURRENT_PROP_CATEGORY_DECLARED" in row["first_failing_gate_blockers"]


def test_duplicate_normalized_routes_are_rejected() -> None:
    first = full_team_evidence()
    second = full_team_evidence()
    second["market"] = "WINNER"  # alias of MONEYLINE
    with pytest.raises(ValueError, match="duplicate certification readiness route"):
        build_certification_readiness_report([first, second])

    prop_alias = full_prop_evidence()
    prop_alias["prop_category"] = "receiving yards"
    with pytest.raises(ValueError, match="duplicate certification readiness route"):
        build_certification_readiness_report([full_prop_evidence(), prop_alias])


def test_cli_writes_json_report(tmp_path: Path) -> None:
    evidence_path = tmp_path / "evidence.json"
    output_path = tmp_path / "report.json"
    raw_evidence = full_prop_evidence()
    raw_evidence.pop("calibration_policy_attestation")
    evidence_path.write_text(json.dumps([raw_evidence]), encoding="utf-8")
    assert main(["--evidence", str(evidence_path), "--output", str(output_path)]) == 0
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["route_count"] == len(build_route_inventory())
    # Raw evidence still reports gates 1-5, but cannot satisfy source-verified gate 6.
    assert report["certified_routes"] == []
    assert report["can_execute"] is False
    assert report["terminal_authority"] == TERMINAL_AUTHORITY


@pytest.mark.parametrize(
    ("patch", "remove", "expected_status", "blocker"),
    [
        ({"terminal_authority": "OTHER_REDUCER"}, (), "FAIL", "TERMINAL_RESULT_AUTHORITY_MISMATCH"),
        ({"terminal_label": "PENDING"}, (), "HOLD", "TERMINAL_RESULT_NOT_TERMINAL"),
        ({"terminal_label": "ERROR"}, (), "FAIL", "TERMINAL_RESULT_FAILED"),
        ({"terminal_label": "TOTALLY_MADE_UP"}, (), "HOLD", "TERMINAL_RESULT_UNRECOGNIZED"),
        ({}, ("terminal_result_id",), "HOLD", "TERMINAL_RESULT_RECEIPT_ID_REQUIRED"),
        ({"prediction_id": None}, (), "HOLD", "TERMINAL_RESULT_PREDICTION_ID_REQUIRED"),
    ],
)
def test_gate_six_source_attested_terminal_result_validation(
    patch: dict,
    remove: tuple[str, ...],
    expected_status: str,
    blocker: str,
) -> None:
    base = _attested_prop_evidence()
    terminal = deepcopy(dict(base.terminal_results[0]))
    for key in remove:
        terminal.pop(key, None)
    terminal.update(patch)
    row = assess_route(replace(base, terminal_results=(terminal,), terminal_result=None))
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == expected_status
    assert blocker in row["first_failing_gate_blockers"]


def test_source_loads_registry_receipt_terminal_and_gate6_passes_without_flags() -> None:
    db = _FakeDB(_production_tables())
    source = ReadOnlyProductionEvidenceSource(db)
    loaded = source.load()
    assert loaded.metadata["read_only"] is True
    assert loaded.metadata["query_mode"] == "SELECT_ONLY"
    assert loaded.metadata["pagination"] == {
        "mode": "RANGE_SELECT_WITH_UNIQUE_TIEBREAKERS",
        "page_size": 1000,
        "row_limit": None,
        "truncated": False,
    }
    assert loaded.metadata["row_counts"]["prop_artifact_rows"] == 1
    assert loaded.metadata["row_counts"]["action_receipt_rows"] == 1
    assert loaded.metadata["row_counts"]["terminal_result_rows"] == 1
    assert set(loaded.metadata["tables"].values()) == {
        "wow_prop_fitted_model_artifacts",
        "wow_prop_lifecycle_health_snapshots",
        "wow_team_event_specialist_certifications",
        "wow_prop_action_canary_receipts",
        "wow_pick_request_row_states",
    }

    evidence = next(
        item
        for item in loaded.observations
        if isinstance(item, CertificationRouteEvidence)
        and item.sport == "NFL"
        and item.prop_category == "RECEIVING_YARDS"
    )
    assert evidence.registry_source_attestation is not None
    assert len(evidence.action_receipt_source_attestations) == 1
    assert len(evidence.terminal_result_source_attestations) == 1
    assert evidence.model_artifact_version == "nfl-receiving-yards-v17.4"
    assert evidence.artifact_checksum == CHECKSUM
    assert evidence.training_sample_n == 12000
    assert evidence.forward_validation_sample_n == 400
    assert evidence.promoted is True and evidence.active is True
    assert evidence.independent_review_status is None
    assert evidence.deterministic_replay_ready is None
    assert evidence.runtime_model_version is None
    receipt = evidence.canonical_action_receipt or {}
    assert receipt["action_operation_id"] == "scoreWowV17PickRequest"
    assert "production" not in receipt
    assert "receipt_source" not in receipt
    assert "terminal_authority" not in receipt
    assert evidence.terminal_result is None
    terminal = evidence.terminal_results[0]
    assert terminal["terminal_authority"] == TERMINAL_AUTHORITY
    assert terminal["terminal_authority_basis"] == "PERSISTED_ROW_OUTCOME"
    assert terminal["terminal_result_id"] == "wow_pick_request_row_states:run-nfl-rec-1:row-nfl-rec-1"
    assert terminal["prediction_id"] == "pred-nfl-rec-1"

    report = build_certification_readiness_report_from_source(source)
    assert report["evidence_source"]["status"] == "PASS"
    assert report["evidence_source"]["read_only"] is True
    assert report["evidence_source"]["source_verified"] is True
    assert report["certified_routes"] == []
    assert report["controller_approves"] is False
    assert report["controller_promotes"] is False
    assert report["can_execute"] is False
    cert_row = next(
        row for row in report["routes"] if row["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    gates = {gate["gate_id"]: gate for gate in cert_row["gates"]}
    # Real dashboard payloads carry policy id/review status but no reviewed
    # thresholds, replay/leakage/chronology/review, or runtime identity; those
    # gates must stay held, not fabricated.
    assert gates["FITTED_CANDIDATE"]["status"] == "PASS"
    assert gates["CALIBRATION_EVIDENCE"]["status"] == "HOLD"
    assert "CALIBRATION_POLICY_REQUIRED" in gates["CALIBRATION_EVIDENCE"]["blockers"]
    assert gates["CERTIFICATION"]["status"] == "HOLD"
    for blocker in (
        "DETERMINISTIC_REPLAY_REQUIRED",
        "LEAKAGE_CHECK_REQUIRED",
        "CHRONOLOGY_CHECK_REQUIRED",
        "INDEPENDENT_REVIEW_REQUIRED",
    ):
        assert blocker in gates["CERTIFICATION"]["blockers"]
    assert gates["GOVERNED_PROMOTION"]["status"] == "PASS"
    assert gates["PRODUCTION_REGISTRATION"]["status"] == "HOLD"
    assert "RUNTIME_MODEL_VERSION_REQUIRED" in gates["PRODUCTION_REGISTRATION"]["blockers"]
    assert gates["PRODUCTION_ACCEPTANCE"]["status"] == "PASS"
    assert cert_row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert cert_row["first_failing_gate_status"] == "HOLD"
    assert cert_row["source_verification"]["action_receipt"]["table"] == "wow_prop_action_canary_receipts"
    assert cert_row["source_verification"]["terminal_result"]["table"] == "wow_pick_request_row_states"
    assert cert_row["action_receipt_details"]["receipt"]["production_provenance"].startswith(
        "READ_ONLY_SOURCE:PRODUCTION_READ_ONLY_SUPABASE"
    )
    assert cert_row["terminal_result"]["terminal_authority_basis"] == "PERSISTED_ROW_OUTCOME"

    call_names = {call[0] for call in db.calls}
    assert call_names <= {"table", "select", "eq", "order", "range", "execute"}
    assert "WRITE_ATTEMPT" not in call_names
    queried_tables = {call[1] for call in db.calls if call[0] == "table"}
    assert queried_tables == {
        "wow_prop_fitted_model_artifacts",
        "wow_prop_lifecycle_health_snapshots",
        "wow_team_event_specialist_certifications",
        "wow_prop_action_canary_receipts",
        "wow_pick_request_row_states",
    }
    artifact_select = next(
        call[2]
        for call in db.calls
        if call[0] == "select" and call[1] == "wow_prop_fitted_model_artifacts"
    )
    assert "training_rows" in artifact_select.split(",")
    receipt_select = next(
        call[2]
        for call in db.calls
        if call[0] == "select" and call[1] == "wow_prop_action_canary_receipts"
    )
    assert "production" not in receipt_select.split(",")
    assert "receipt_source" not in receipt_select.split(",")


def test_source_attested_evidence_certifies_all_six_gates_without_promoting() -> None:
    evidence = _attested_prop_evidence()
    report = build_certification_readiness_report([evidence])
    assert report["certified_routes"] == ["PLAYER_PROP:NFL:RECEIVING_YARDS"]
    assert report["controller_approves"] is False
    assert report["controller_promotes"] is False
    assert report["automatic_certification"] is False
    assert report["automatic_promotion"] is False
    assert report["can_execute"] is False
    row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    assert row["source_verification"]["registry"]["table"] == (
        "wow_prop_fitted_model_artifacts+wow_prop_lifecycle_health_snapshots"
    )
    assert row["source_verification"]["action_receipt"]["read_only"] is True
    assert row["source_verification"]["terminal_result"]["read_only"] is True
    assert row["action_receipt_details"]["source_verified"] is True


def test_read_only_source_empty_receipts_hold_gate6_as_missing_not_unavailable() -> None:
    tables = _production_tables(receipts=[], terminals=[])
    source = ReadOnlyProductionEvidenceSource(_FakeDB(tables))
    report = build_certification_readiness_report_from_source(source)
    assert report["evidence_source"]["status"] == "PASS"
    assert report["evidence_source"]["row_counts"]["action_receipt_rows"] == 0
    assert report["evidence_source"]["row_counts"]["terminal_result_rows"] == 0
    assert report["certified_routes"] == []
    row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "HOLD"
    assert "CANONICAL_ACTION_RECEIPT_REQUIRED" in gate6["blockers"]
    assert "TERMINAL_RESULT_REQUIRED" in gate6["blockers"]
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" not in gate6["blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" not in gate6["blockers"]
    assert row["first_failing_gate"] == "CALIBRATION_EVIDENCE"
    assert row["first_failing_gate_status"] == "HOLD"


def test_source_store_unavailable_fails_closed_and_differs_from_empty() -> None:
    failing = ReadOnlyProductionEvidenceSource(
        _FakeDB(_production_tables(), fail_on_table="wow_prop_action_canary_receipts")
    )
    with pytest.raises(ProductionEvidenceSourceUnavailable) as error:
        failing.load()
    assert error.value.table == "wow_prop_action_canary_receipts"
    report = build_certification_readiness_report_from_source(failing)
    assert report["evidence_source"]["status"] == "UNAVAILABLE"
    assert report["evidence_source"]["read_only"] is True
    assert report["evidence_source"]["source_verified"] is False
    assert report["evidence_source"]["blockers"] == [
        "PRODUCTION_EVIDENCE_SOURCE_UNAVAILABLE:wow_prop_action_canary_receipts"
    ]
    assert report["certified_routes"] == []
    assert report["can_execute"] is False

    execute_failure = ReadOnlyProductionEvidenceSource(
        _FakeDB(
            _production_tables(),
            fail_on_execute=("wow_pick_request_row_states",),
        )
    )
    failed_report = build_certification_readiness_report_from_source(execute_failure)
    assert failed_report["evidence_source"]["status"] == "UNAVAILABLE"
    assert "PRODUCTION_EVIDENCE_SOURCE_UNAVAILABLE:wow_pick_request_row_states" in failed_report["evidence_source"]["blockers"]

    factory_failure = ReadOnlyProductionEvidenceSource(
        db_factory=lambda: (_ for _ in ()).throw(RuntimeError("do-not-leak-secret-value"))
    )
    factory_report = build_certification_readiness_report_from_source(factory_failure)
    assert factory_report["evidence_source"]["status"] == "UNAVAILABLE"
    assert factory_report["evidence_source"]["error"]["error_type"] == "RuntimeError"
    assert "do-not-leak-secret-value" not in json.dumps(factory_report)

    empty_source = ReadOnlyProductionEvidenceSource(
        _FakeDB(
            {
                "wow_prop_fitted_model_artifacts": [],
                "wow_prop_lifecycle_health_snapshots": [],
                "wow_team_event_specialist_certifications": [],
                "wow_prop_action_canary_receipts": [],
                "wow_pick_request_row_states": [],
            }
        )
    )
    empty_report = build_certification_readiness_report_from_source(empty_source)
    assert empty_report["evidence_source"]["status"] == "PASS"
    assert empty_report["evidence_source"]["row_counts"]["observations"] == 0
    assert empty_report["route_count"] == len(build_route_inventory())
    assert empty_report["certified_routes"] == []


def test_source_ignores_extra_caller_flags_and_requires_exact_prediction_link() -> None:
    tables = _production_tables()
    tables["wow_prop_action_canary_receipts"][0].update(
        {
            "production": True,
            "receipt_source": "PRODUCTION_DB",
            "synthetic": False,
        }
    )
    source = ReadOnlyProductionEvidenceSource(_FakeDB(tables))
    loaded = source.load()
    evidence = next(
        item
        for item in loaded.observations
        if isinstance(item, CertificationRouteEvidence)
        and item.prop_category == "RECEIVING_YARDS"
    )
    assert "production" not in (evidence.canonical_action_receipt or {})
    assert "receipt_source" not in (evidence.canonical_action_receipt or {})
    assert "synthetic" not in (evidence.canonical_action_receipt or {})
    gate6 = next(
        gate for gate in assess_route(evidence)["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE"
    )
    assert gate6["status"] == "PASS"

    mismatched_tables = _production_tables()
    mismatched_terminal = mismatched_tables["wow_pick_request_row_states"][0]
    mismatched_terminal["prediction_id"] = "pred-other"
    mismatched_terminal["outcome"]["prediction_id"] = "pred-other"
    report = build_certification_readiness_report_from_source(
        ReadOnlyProductionEvidenceSource(_FakeDB(mismatched_tables))
    )
    row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    assert row["certified"] is False
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "FAIL"
    assert "TERMINAL_RESULT_PREDICTION_MISMATCH" in gate6["blockers"]


def test_source_missing_persisted_terminal_authority_does_not_pass_gate6() -> None:
    tables = _production_tables()
    outcome = tables["wow_pick_request_row_states"][0]["outcome"]
    outcome.pop("terminal_authority", None)
    outcome.pop("global_terminal_reducer", None)
    source = ReadOnlyProductionEvidenceSource(_FakeDB(tables))
    loaded = source.load()
    assert loaded.metadata["row_counts"]["terminal_result_rows"] == 1
    assert loaded.metadata["skipped_row_counts"]["terminal_result_rows"] == 0
    evidence = next(
        item
        for item in loaded.observations
        if isinstance(item, CertificationRouteEvidence)
        and item.sport == "NFL"
        and item.prop_category == "RECEIVING_YARDS"
    )
    terminal = evidence.terminal_results[0]
    assert terminal["terminal_authority"] is None
    assert terminal["terminal_authority_basis"] is None
    report = build_certification_readiness_report_from_source(source)
    row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    assert row["certified"] is False
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "HOLD"
    assert "TERMINAL_RESULT_AUTHORITY_REQUIRED" in gate6["blockers"]
    assert row["terminal_result"]["terminal_authority"] is None
    assert row["terminal_result"]["terminal_authority_basis"] is None


def test_source_accepts_persisted_global_terminal_reducer_authority() -> None:
    tables = _production_tables()
    outcome = tables["wow_pick_request_row_states"][0]["outcome"]
    outcome.pop("terminal_authority", None)
    outcome["global_terminal_reducer"] = TERMINAL_AUTHORITY
    source = ReadOnlyProductionEvidenceSource(_FakeDB(tables))
    loaded = source.load()
    evidence = next(
        item
        for item in loaded.observations
        if isinstance(item, CertificationRouteEvidence)
        and item.sport == "NFL"
        and item.prop_category == "RECEIVING_YARDS"
    )
    terminal = evidence.terminal_results[0]
    assert terminal["terminal_authority"] == TERMINAL_AUTHORITY
    assert terminal["terminal_authority_basis"] == "PERSISTED_ROW_OUTCOME"
    gate6 = next(
        gate for gate in assess_route(evidence)["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE"
    )
    assert gate6["status"] == "PASS"


def test_source_persisted_terminal_authority_conflict_stays_failed() -> None:
    tables = _production_tables()
    tables["wow_pick_request_row_states"][0]["outcome"]["terminal_authority"] = "OTHER_REDUCER"
    report = build_certification_readiness_report_from_source(
        ReadOnlyProductionEvidenceSource(_FakeDB(tables))
    )
    row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    assert row["certified"] is False
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "FAIL"
    assert "TERMINAL_RESULT_AUTHORITY_MISMATCH" in gate6["blockers"]
    assert row["terminal_result"]["terminal_authority_basis"] == "PERSISTED_ROW_OUTCOME"


def test_source_team_event_registry_has_no_team_action_receipt_bypass() -> None:
    team_cert = {
        "certification_id": "cert-nba-ml-1",
        "created_at": "2026-12-01T00:00:00+00:00",
        "sport": "NBA",
        "league_scope": "NBA",
        "controlling_specialist": "wow.nba-game-winner-expert",
        "model_family": "NBA_MONEYLINE",
        "model_version": "nba-moneyline-v17.2",
        "artifact_id": "artifact-nba-ml-1",
        "artifact_sha256": OTHER_CHECKSUM,
        "feature_schema_version": "v17-nba-team-event-features-v2",
        "input_contract_version": "v1",
        "calibration_artifact_id": "cal-nba-ml-1",
        "calibration_sha256": "c" * 64,
        "calibration_method": "platt",
        "independent_verification_status": "PASS",
        "verification_receipt": {
            "reviewer": "owner-independent-reviewer-2026-12",
            "evidence_hash": "cert-evidence-hash-nba-ml-1",
            "training_dataset_hash": "dataset-hash-nba-ml-1",
            "training_code_sha": "code-sha-nba-ml-1",
            "training_sample_n": 5000,
            "forward_validation_sample_n": 300,
            "calibration_status": "CALIBRATION_CERTIFIED_PASS",
            "brier_score": 0.20,
            "log_loss": 0.62,
            "expected_calibration_error": 0.03,
            "calibration_bias": 0.01,
            "lower_bound_reliability_margin": 0.07,
            "deterministic_replay_ready": True,
            "leakage_free": True,
            "chronology_valid": True,
        },
        "certification_status": "CERTIFIED",
        "certified_at": "2026-12-02T00:00:00+00:00",
        "probability_publishable": False,
        "can_execute": False,
    }
    tables = _production_tables(team_certs=[team_cert])
    # Even a prop-shaped receipt for NBA/MONEYLINE cannot become a team receipt.
    tables["wow_prop_action_canary_receipts"].append(
        {
            "receipt_id": "receipt-nba-ml-bogus",
            "created_at": "2026-12-10T01:00:00+00:00",
            "action_operation_id": "scoreWowTeamEventRequest",
            "action_request_fingerprint": "fp-nba-ml-1",
            "prediction_id": "pred-nba-ml-1",
            "sport": "NBA",
            "stat_type": "MONEYLINE",
            "feature_schema_version": "v17-nba-team-event-features-v2",
            "model_family": "NBA_MONEYLINE",
            "model_artifact_version": "nba-moneyline-v17.2",
            "artifact_checksum": OTHER_CHECKSUM,
            "calibrator_version": "c" * 64,
            "certification_id": "cert-nba-ml-1",
            "calibration_evidence_hash": "cert-evidence-hash-nba-ml-1",
            "raw_model_probability": 0.61,
            "calibrated_probability": 0.58,
            "calibrated_lower_bound": 0.54,
            "reconciliation_status": "PASS",
            "immutable_receipt_hash": "receipt-hash-nba-ml-1",
            "can_execute": False,
        }
    )
    loaded = ReadOnlyProductionEvidenceSource(_FakeDB(tables)).load()
    team_evidence = next(
        item
        for item in loaded.observations
        if isinstance(item, CertificationRouteEvidence) and item.sport == "NBA"
    )
    assert team_evidence.model_family == "NBA_MONEYLINE"
    assert team_evidence.certification_id == "cert-nba-ml-1"
    assert team_evidence.independent_review_status == "PASS"
    assert team_evidence.registry_source_attestation is not None
    assert team_evidence.action_receipt_source_attestations == ()
    assert team_evidence.terminal_result_source_attestations == ()
    assert team_evidence.canonical_action_receipt is None
    assert team_evidence.action_receipts == ()
    assert team_evidence.terminal_results == ()
    assert loaded.metadata["gate6_source_limitations"]["TEAM_EVENT"] == [
        "NO_PRODUCTION_TEAM_ACTION_RECEIPT_TABLE",
        "NO_PRODUCTION_TEAM_TERMINAL_RESULT_TABLE",
    ]

    report = build_certification_readiness_report_from_source(
        ReadOnlyProductionEvidenceSource(_FakeDB(tables))
    )
    row = next(
        route for route in report["routes"] if route["route_id"] == "TEAM_EVENT:NBA:WINNER"
    )
    assert row["certified"] is False
    assert row["source_notes"] == [
        "NO_PRODUCTION_TEAM_ACTION_RECEIPT_TABLE",
        "NO_PRODUCTION_TEAM_TERMINAL_RESULT_TABLE",
    ]
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "HOLD"
    assert "CANONICAL_ACTION_RECEIPT_REQUIRED" in gate6["blockers"]
    assert "TERMINAL_RESULT_REQUIRED" in gate6["blockers"]


def test_source_paginates_without_silent_row_cap() -> None:
    tables = _production_tables()
    base_receipt = tables["wow_prop_action_canary_receipts"][0]
    for suffix in ("2", "3"):
        extra = deepcopy(base_receipt)
        extra["receipt_id"] = f"receipt-nfl-rec-{suffix}"
        extra["immutable_receipt_hash"] = f"receipt-hash-nfl-rec-{suffix}"
        tables["wow_prop_action_canary_receipts"].append(extra)
    db = _FakeDB(tables)
    source = ReadOnlyProductionEvidenceSource(db, page_size=1)
    loaded = source.load()
    assert loaded.metadata["row_counts"]["action_receipt_rows"] == 3
    range_starts = [
        call[2]
        for call in db.calls
        if call[0] == "range" and call[1] == "wow_prop_action_canary_receipts"
    ]
    assert range_starts == [0, 1, 2, 3]
    assert all(
        call[0] in {"table", "select", "eq", "order", "range", "execute"}
        for call in db.calls
    )


def test_source_row_limit_fails_closed_instead_of_truncating() -> None:
    tables = _production_tables()
    extra = deepcopy(tables["wow_prop_action_canary_receipts"][0])
    extra["receipt_id"] = "receipt-nfl-rec-extra"
    tables["wow_prop_action_canary_receipts"].append(extra)
    source = ReadOnlyProductionEvidenceSource(
        _FakeDB(tables), page_size=1, max_rows=1
    )
    with pytest.raises(ProductionEvidenceSourceUnavailable) as error:
        source.load()
    assert error.value.table == "wow_prop_action_canary_receipts"
    assert error.value.error_type == "ROW_LIMIT_EXCEEDED"
    report = build_certification_readiness_report_from_source(source)
    assert report["evidence_source"]["status"] == "UNAVAILABLE"
    assert report["evidence_source"]["blockers"] == [
        "PRODUCTION_EVIDENCE_SOURCE_UNAVAILABLE:wow_prop_action_canary_receipts"
    ]
    assert report["certified_routes"] == []
    assert report["can_execute"] is False


def test_forged_source_attestation_is_rejected_without_issuer_membership() -> None:
    import v17.certification_readiness_controller as controller_module

    evidence = _attested_prop_evidence()
    real_receipt_attestation = evidence.action_receipt_source_attestations[0]
    forged = controller_module.ReadOnlySourceAttestation(
        source_id=real_receipt_attestation.source_id,
        source_kind=real_receipt_attestation.source_kind,
        table=real_receipt_attestation.table,
        read_only=True,
    )
    chosen = evidence.__class__(
        **{
            **evidence.__dict__,
            "action_receipt_source_attestations": (forged,),
            "terminal_result_source_attestations": (forged,),
        }
    )
    row = assess_route(chosen)
    assert row["certified"] is False
    assert row["source_verification"]["action_receipt"] is None
    assert row["source_verification"]["terminal_result"] is None
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] != "PASS"


def test_gate6_rejects_mutated_receipt_and_terminal_payloads() -> None:
    base = _attested_prop_evidence()
    receipt = deepcopy(dict(base.canonical_action_receipt or {}))
    receipt["immutable_receipt_hash"] = "tampered-receipt-hash"
    receipt["calibrated_probability"] = 0.999
    row = assess_route(replace(base, canonical_action_receipt=receipt))
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]
    assert row["source_verification"]["action_receipt"] is None
    assert row["action_receipt_details"]["source_verified"] is False

    terminal = deepcopy(dict(base.terminal_results[0]))
    terminal["terminal_label"] = "SETTLED_HOME_WIN"
    row = assess_route(
        replace(base, terminal_results=(terminal,), terminal_result=None)
    )
    assert row["certified"] is False
    assert row["first_failing_gate"] == "PRODUCTION_ACCEPTANCE"
    assert row["first_failing_gate_status"] == "HOLD"
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in row["first_failing_gate_blockers"]
    assert row["source_verification"]["terminal_result"] is None
    assert row["action_receipt_details"]["source_verified"] is False


def test_gate6_rejects_transferred_source_attestations() -> None:
    base = _attested_prop_evidence()
    other_source = ReadOnlyProductionEvidenceSource(
        _FakeDB(_production_tables()), source_id="OTHER_READ_ONLY_SOURCE"
    )
    other = next(
        item
        for item in other_source.load().observations
        if isinstance(item, CertificationRouteEvidence)
        and item.prop_category == "RECEIVING_YARDS"
    )
    cross_source = replace(
        base,
        action_receipt_source_attestations=other.action_receipt_source_attestations,
        terminal_result_source_attestations=other.terminal_result_source_attestations,
    )
    row = assess_route(cross_source)
    assert row["certified"] is False
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "HOLD"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert row["source_verification"]["action_receipt"] is None
    assert row["source_verification"]["terminal_result"] is None

    swapped = replace(
        base,
        action_receipt_source_attestations=base.terminal_result_source_attestations,
        terminal_result_source_attestations=base.action_receipt_source_attestations,
    )
    row = assess_route(swapped)
    assert row["certified"] is False
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "HOLD"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert row["source_verification"]["action_receipt"] is None
    assert row["source_verification"]["terminal_result"] is None

    other_prediction_tables = _production_tables()
    other_prediction_tables["wow_prop_action_canary_receipts"][0]["prediction_id"] = (
        "pred-other"
    )
    other_prediction_tables["wow_pick_request_row_states"][0]["prediction_id"] = (
        "pred-other"
    )
    other_prediction_tables["wow_pick_request_row_states"][0]["outcome"][
        "prediction_id"
    ] = "pred-other"
    other_prediction = _source_loaded_prop_evidence(other_prediction_tables)
    cross_prediction = replace(
        base,
        action_receipt_source_attestations=other_prediction.action_receipt_source_attestations,
        terminal_result_source_attestations=other_prediction.terminal_result_source_attestations,
    )
    row = assess_route(cross_prediction)
    assert row["certified"] is False
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "HOLD"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert row["source_verification"]["action_receipt"] is None
    assert row["source_verification"]["terminal_result"] is None

    moved = replace(base, sport="NBA", prop_category="POINTS", stat_type="POINTS")
    row = assess_route(moved)
    assert row["certified"] is False
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] != "PASS"
    assert "ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert "TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED" in gate6["blockers"]
    assert row["source_verification"]["action_receipt"] is None
    assert row["source_verification"]["terminal_result"] is None


def test_source_skips_terminal_row_without_persisted_terminal_label() -> None:
    tables = _production_tables()
    del tables["wow_pick_request_row_states"][0]["outcome"]["terminal_label"]
    source = ReadOnlyProductionEvidenceSource(_FakeDB(tables))
    loaded = source.load()
    assert loaded.metadata["skipped_row_counts"]["terminal_result_rows"] == 1
    report = build_certification_readiness_report_from_source(source)
    row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "HOLD"
    assert "TERMINAL_RESULT_REQUIRED" in gate6["blockers"]
    assert row["certified"] is False


def test_report_rejects_combining_observations_and_source() -> None:
    source = ReadOnlyProductionEvidenceSource(_FakeDB(_production_tables()))
    with pytest.raises(ValueError, match="either observations or a read-only source"):
        build_certification_readiness_report([full_prop_evidence()], source=source)


def test_cli_production_source_wires_read_only_adapter(tmp_path: Path, monkeypatch) -> None:
    import v17.certification_readiness_source as source_module

    output_path = tmp_path / "report.json"
    source = ReadOnlyProductionEvidenceSource(_FakeDB(_production_tables()))
    monkeypatch.setattr(
        source_module,
        "ReadOnlyProductionEvidenceSource",
        lambda: source,
    )
    assert main(["--production-source", "--output", str(output_path)]) == 0
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["certified_routes"] == []
    assert report["evidence_source"]["status"] == "PASS"
    assert report["evidence_source"]["read_only"] is True
    assert report["evidence_source"]["source_verified"] is True
    assert report["can_execute"] is False
    row = next(
        route for route in report["routes"] if route["route_id"] == "PLAYER_PROP:NFL:RECEIVING_YARDS"
    )
    gate6 = next(gate for gate in row["gates"] if gate["gate_id"] == "PRODUCTION_ACCEPTANCE")
    assert gate6["status"] == "PASS"
