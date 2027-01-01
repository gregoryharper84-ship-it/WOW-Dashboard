from hashlib import sha256
import json
from types import SimpleNamespace

from fastapi import FastAPI

from basketball_team_event_specialist import FEATURE_NAMES, FEATURE_SCHEMA_VERSION, MODEL_FAMILY
from nba_season_isolated_features import (
    FEATURE_SCHEMA_VERSION as NBA_SEASON_RESET_FEATURE_SCHEMA,
)
from v17.basketball_team_event_certification_replay import (
    ALREADY_CERTIFIED,
    ARTIFACT_MISSING,
    BLOCKED,
    CALIBRATOR_MISSING,
    CHALLENGER_EVIDENCE_COMPLETE,
    INDEPENDENT_REVIEW_REQUIRED,
    NO_CHALLENGER,
    PASS,
    REGISTERED_ARTIFACT_MISSING,
    STATE_INCONSISTENT,
    assess_basketball_lane,
    build_basketball_certification_report,
    install_basketball_team_event_certification_replay_route,
    run_basketball_certification_replay,
)

VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_20261201T193145Z"
CALIBRATOR = "NBA_TEAM_EVENT_PLATT_V1_20261201T193145Z"
# The registration row frozen by the 2026-11-24 NBA owner decision.
REGISTERED_VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z"
REGISTERED_CALIBRATOR = "NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z"
REGISTERED_CREATED_AT = "2026-11-24T13:34:04+00:00"
W3RESET_VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_W3RESET_2024_2026_20270101T131348Z"
W3RESET_CALIBRATOR = "NBA_TEAM_EVENT_PLATT_V1_W3RESET_2024_2026_20270101T131348Z"


def _artifact(sport="NBA", **overrides):
    version = f"{sport}_TEAM_EVENT_LOGISTIC_V1_20261201T193145Z"
    row = {
        "artifact_id": "7b186ad3-3cb9-4342-9243-115eca276fce",
        "sport": sport,
        "model_family": MODEL_FAMILY,
        "model_artifact_version": version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "artifact_format": "WOW_BASKETBALL_LOGISTIC_JSON_V1",
        "artifact_checksum": "a" * 64,
        "artifact_payload": {"coefficients": {"intercept": 0.1, "beta": [0.2, -0.3]}},
        "training_row_count": 700,
        "train_start_date": "2024-01-01",
        "train_end_date": "2025-01-01",
        "holdout_row_count": 200,
        "holdout_brier": 0.22,
        "holdout_log_loss": 0.64,
        "holdout_accuracy": 0.60,
        "promoted": False,
        "active": False,
        "certified_at": None,
        "created_at": "2026-12-01T19:31:48+00:00",
    }
    row.update(overrides)
    if "artifact_payload" not in overrides:
        payload = {
            **{key: row[key] for key in (
                "sport", "model_family", "model_artifact_version", "feature_schema_version"
            )},
            "feature_names": FEATURE_NAMES,
            "intercept": 0.1,
            "coefficients": [0.2] * len(FEATURE_NAMES),
            "means": [0.0] * len(FEATURE_NAMES),
            "scales": [1.0] * len(FEATURE_NAMES),
        }
        if "artifact_checksum" not in overrides:
            row["artifact_checksum"] = sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        row["artifact_payload"] = {**payload, "artifact_checksum": row["artifact_checksum"]}
    return row


def _calibrator(sport="NBA", **overrides):
    row = {
        "calibrator_id": "11111111-1111-1111-1111-111111111111",
        "sport": sport,
        "calibrator_version": f"{sport}_TEAM_EVENT_PLATT_V1_20261201T193145Z",
        "model_artifact_version": f"{sport}_TEAM_EVENT_LOGISTIC_V1_20261201T193145Z",
        "calibration_method": "PLATT_TIME_SPLIT_V1",
        "coefficients": {"a": -0.05, "b": 1.02},
        "calibration_row_count": 650,
        "brier": 0.23,
        "log_loss": 0.65,
        "ece": 0.04,
        "calibration_bias": -0.002,
        "promoted": False,
        "active": False,
        "created_at": "2026-12-01T19:31:48+00:00",
    }
    row.update(overrides)
    return row


def _certification(sport="NBA", **overrides):
    row = {
        "sport": sport,
        "capability_status": "SHADOW",
        "reason_code": "CERTIFICATION_REPLAY_REQUIRED",
        "model_artifact_version": f"{sport}_TEAM_EVENT_LOGISTIC_V1_20261201T193145Z",
        "calibrator_version": f"{sport}_TEAM_EVENT_PLATT_V1_20261201T193145Z",
        "corpus_rows": 1000,
        "settled_rows": 950,
        "certification_notes": {
            "calibration_training_cutoff": "2025-01-01",
            "calibration_training_rows": 700,
            "calibration_holdout_overlap_rows": 0,
            "untouched_holdout_evidence": {
                "holdout_rows": 200,
                "holdout_start_date": "2025-01-02",
                "holdout_end_date": "2025-06-01",
            },
        },
        "updated_at": "2026-12-01T19:31:48+00:00",
    }
    row.update(overrides)
    return row


def _receipt(artifact=None, calibrator=None):
    artifact = artifact or _artifact()
    calibrator = calibrator or _calibrator()
    return {
        "sport": artifact["sport"],
        "model_artifact_version": artifact["model_artifact_version"],
        "artifact_checksum": artifact["artifact_checksum"],
        "calibrator_version": calibrator["calibrator_version"],
        "independent_review_status": "PASS",
        "replay_status": "PASS",
    }


def test_inert_lane_without_receipt_requires_independent_review():
    result = assess_basketball_lane(
        "NBA", _artifact(), _calibrator(), _certification()
    ).as_dict()
    assert result["status"] == INDEPENDENT_REVIEW_REQUIRED
    assert result["blockers"] == ["INDEPENDENT_CERTIFICATION_REVIEW_REQUIRED"]
    assert result["promotion_state"] == "INERT"
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_bound_receipt_passes_without_promoting_anything():
    artifact = _artifact()
    result = assess_basketball_lane(
        "NBA",
        artifact,
        _calibrator(),
        _certification(),
        certification_evidence_receipts=[_receipt()],
    ).as_dict()
    assert result["status"] == PASS
    assert result["blockers"] == []
    assert result["independent_review_bound"] is True
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert artifact["promoted"] is False


def test_unbound_receipt_does_not_satisfy_independent_review():
    artifact = _artifact()
    receipt = {**_receipt(), "artifact_checksum": "b" * 64}
    result = assess_basketball_lane(
        "NBA",
        artifact,
        _calibrator(),
        _certification(),
        certification_evidence_receipts=[receipt],
    ).as_dict()
    assert result["status"] == INDEPENDENT_REVIEW_REQUIRED
    assert result["independent_review_bound"] is False


def test_stale_certification_binding_to_prior_fit_blocks():
    result = assess_basketball_lane(
        "NBA",
        _artifact(),
        _calibrator(),
        _certification(
            model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
            calibrator_version="NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
        ),
        certification_evidence_receipts=[_receipt()],
    ).as_dict()
    assert result["status"] == BLOCKED
    assert "CERTIFICATION_ARTIFACT_BINDING_STALE" in result["blockers"]
    assert "CERTIFICATION_CALIBRATOR_BINDING_STALE" in result["blockers"]


def test_calibrator_must_bind_the_exact_artifact_version():
    result = assess_basketball_lane(
        "NBA",
        _artifact(),
        _calibrator(model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_OTHER"),
        _certification(
            calibrator_version="NBA_TEAM_EVENT_PLATT_V1_20261201T193145Z"
        ),
    ).as_dict()
    assert "CALIBRATOR_ARTIFACT_VERSION_MISMATCH" in result["blockers"]
    assert result["status"] == BLOCKED


def test_blocked_calibration_method_cannot_pass():
    result = assess_basketball_lane(
        "NBA",
        _artifact(),
        _calibrator(calibration_method="PLATT_TIME_SPLIT_V1_BLOCKED"),
        _certification(),
        certification_evidence_receipts=[_receipt()],
    ).as_dict()
    assert "CALIBRATOR_STATUS_BLOCKED" in result["blockers"]
    assert result["status"] == BLOCKED


def test_overlapping_calibration_and_holdout_notes_block():
    notes = _certification()["certification_notes"]
    overlapping = {
        **notes,
        "untouched_holdout_evidence": {
            **notes["untouched_holdout_evidence"],
            "holdout_start_date": "2024-12-20",
        },
    }
    result = assess_basketball_lane(
        "NBA",
        _artifact(),
        _calibrator(),
        _certification(certification_notes=overlapping),
        certification_evidence_receipts=[_receipt()],
    ).as_dict()
    assert "CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED" in result["blockers"]
    assert result["status"] == BLOCKED


def test_notes_must_describe_the_persisted_partition_counts():
    notes = _certification()["certification_notes"]
    result = assess_basketball_lane(
        "NBA",
        _artifact(),
        _calibrator(),
        _certification(
            certification_notes={**notes, "calibration_training_rows": 699}
        ),
        certification_evidence_receipts=[_receipt()],
    ).as_dict()
    assert "CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED" in result["blockers"]


def test_promoted_artifact_is_not_replay_eligible():
    artifact = _artifact(promoted=True, active=True, certified_at="2026-12-01T20:00:00+00:00")
    result = assess_basketball_lane(
        "NBA",
        artifact,
        _calibrator(promoted=True),
        _certification(),
    ).as_dict()
    assert result["status"] == BLOCKED
    assert "CERTIFICATION_PREMATURE_PROMOTION" in result["blockers"]
    assert result["promotion_state"] == "INCONSISTENT"


def test_missing_artifact_and_calibrator_are_typed():
    missing_artifact = assess_basketball_lane(
        "NBA", None, None, _certification()
    ).as_dict()
    assert missing_artifact["status"] == ARTIFACT_MISSING
    assert missing_artifact["blockers"] == ["FITTED_ARTIFACT_MISSING"]

    missing_calibrator = assess_basketball_lane(
        "NBA", _artifact(), None, _certification()
    ).as_dict()
    assert missing_calibrator["status"] == CALIBRATOR_MISSING
    assert "FITTED_CALIBRATOR_MISSING" in missing_calibrator["blockers"]


def test_boolean_partition_count_cannot_satisfy_replay():
    result = assess_basketball_lane(
        "NBA",
        _artifact(training_row_count=True),
        _calibrator(),
        _certification(),
    ).as_dict()
    assert "ARTIFACT_PARTITIONS_INVALID" in result["blockers"]
    assert result["status"] == BLOCKED


def test_certified_lane_reports_already_certified():
    result = assess_basketball_lane(
        "NBA",
        _artifact(promoted=True, active=True, certified_at="2026-12-01T20:00:00+00:00"),
        _calibrator(promoted=True, active=True),
        _certification(capability_status="CERTIFIED", reason_code="OK"),
    ).as_dict()
    assert result["status"] == ALREADY_CERTIFIED
    assert result["blockers"] == []
    assert result["promotion_state"] == "CERTIFIED_ACTIVE"
    assert result["automatic_certification"] is False


def test_certified_status_with_inert_artifact_is_inconsistent():
    result = assess_basketball_lane(
        "NBA",
        _artifact(),
        _calibrator(),
        _certification(capability_status="CERTIFIED", reason_code="OK"),
    ).as_dict()
    assert result["status"] == STATE_INCONSISTENT
    assert "CERTIFICATION_STATE_INCONSISTENT" in result["blockers"]


def _registered_pair():
    artifact = _artifact(
        model_artifact_version=REGISTERED_VERSION,
        created_at=REGISTERED_CREATED_AT,
    )
    calibrator = _calibrator(
        model_artifact_version=REGISTERED_VERSION,
        calibrator_version=REGISTERED_CALIBRATOR,
        created_at=REGISTERED_CREATED_AT,
    )
    certification = _certification(
        model_artifact_version=REGISTERED_VERSION,
        calibrator_version=REGISTERED_CALIBRATOR,
        updated_at="2026-11-24T13:34:07+00:00",
    )
    return artifact, calibrator, certification


def test_frozen_nba_registration_replays_the_registered_pair_not_the_challenger():
    registered, registered_calibrator, certification = _registered_pair()
    report = build_basketball_certification_report(
        [registered, _artifact()],
        [registered_calibrator, _calibrator()],
        [certification],
    )
    nba = next(row for row in report["sports"] if row["sport"] == "NBA")

    assert nba["model_artifact_version"] == REGISTERED_VERSION
    assert nba["registered_model_artifact_version"] == REGISTERED_VERSION
    assert "CERTIFICATION_ARTIFACT_BINDING_STALE" not in nba["blockers"]
    assert "CERTIFICATION_CALIBRATOR_BINDING_STALE" not in nba["blockers"]
    assert nba["status"] == INDEPENDENT_REVIEW_REQUIRED

    challenger = nba["challenger"]
    assert challenger["model_artifact_version"] == VERSION
    assert challenger["status"] == CHALLENGER_EVIDENCE_COMPLETE
    assert challenger["registered"] is False
    assert challenger["evaluated_separately"] is True
    assert challenger["automatic_promotion"] is False
    assert challenger["probability_publishable"] is False
    assert challenger["can_execute"] is False

    assert report["summary"]["registered_bindings"] == 1
    assert report["summary"]["challengers_unregistered"] == 1
    assert report["automatic_certification"] is False
    assert report["automatic_promotion"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_freeze_scope_matches_the_maintenance_pipeline_policy():
    from basketball_specialist_pipeline import FROZEN_FORWARD_CANDIDATE_SPORTS

    assert "NBA" in FROZEN_FORWARD_CANDIDATE_SPORTS
    assert "WNBA" not in FROZEN_FORWARD_CANDIDATE_SPORTS


def test_registered_binding_passes_with_receipt_without_promoting_the_challenger():
    registered, registered_calibrator, certification = _registered_pair()
    report = build_basketball_certification_report(
        [registered, _artifact()],
        [registered_calibrator, _calibrator()],
        [certification],
        certification_evidence_receipts=[_receipt(registered, registered_calibrator)],
    )
    nba = next(row for row in report["sports"] if row["sport"] == "NBA")

    assert nba["status"] == PASS
    assert nba["independent_review_bound"] is True
    assert nba["challenger"]["status"] == CHALLENGER_EVIDENCE_COMPLETE
    assert nba["artifact_checksum"] == registered["artifact_checksum"]
    assert registered["promoted"] is False
    assert registered["active"] is False


def test_registration_naming_an_absent_artifact_is_never_replaced_by_the_challenger():
    _, _, certification = _registered_pair()
    report = build_basketball_certification_report(
        [_artifact()],
        [_calibrator()],
        [certification],
    )
    nba = next(row for row in report["sports"] if row["sport"] == "NBA")

    assert nba["status"] == REGISTERED_ARTIFACT_MISSING
    assert nba["blockers"] == ["REGISTERED_ARTIFACT_NOT_FOUND"]
    assert nba["model_artifact_version"] is None
    assert nba["registered_model_artifact_version"] == REGISTERED_VERSION
    assert nba["challenger"]["model_artifact_version"] == VERSION
    assert report["summary"]["registered_artifact_missing"] == 1


def test_registered_artifact_never_borrows_the_challenger_calibrator():
    registered, _, certification = _registered_pair()
    report = build_basketball_certification_report(
        [registered, _artifact()],
        [_calibrator()],
        [certification],
    )
    nba = next(row for row in report["sports"] if row["sport"] == "NBA")

    assert nba["status"] == CALIBRATOR_MISSING
    assert "FITTED_CALIBRATOR_MISSING" in nba["blockers"]
    assert nba["calibrator_version"] is None


def test_wnba_registers_its_newest_fit_and_reports_no_challenger():
    report = build_basketball_certification_report(
        [_artifact("WNBA")],
        [_calibrator("WNBA")],
        [_certification("WNBA")],
    )
    wnba = next(row for row in report["sports"] if row["sport"] == "WNBA")

    assert wnba["model_artifact_version"] == VERSION.replace("NBA", "WNBA")
    assert wnba["status"] == INDEPENDENT_REVIEW_REQUIRED
    assert wnba["challenger"]["status"] == NO_CHALLENGER


def test_report_keeps_nba_and_wnba_lanes_separate():
    report = build_basketball_certification_report(
        [_artifact("NBA")],
        [_calibrator("NBA")],
        [_certification("NBA")],
    )
    rows = {row["sport"]: row for row in report["sports"]}
    assert rows["NBA"]["status"] == INDEPENDENT_REVIEW_REQUIRED
    assert rows["WNBA"]["status"] == ARTIFACT_MISSING
    assert report["summary"]["artifacts_present"] == 1
    assert report["summary"]["blocked"] == 1
    assert report["can_execute"] is False
    assert report["probability_publishable"] is False


def test_report_selects_latest_artifact_per_sport():
    older = _artifact(
        model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_OLD",
        created_at="2026-11-30T10:00:00+00:00",
        holdout_brier=0.99,
    )
    latest = _artifact()
    report = build_basketball_certification_report(
        [older, latest],
        [_calibrator()],
        [_certification()],
    )
    nba = next(row for row in report["sports"] if row["sport"] == "NBA")
    assert nba["model_artifact_version"] == VERSION
    assert nba["status"] == INDEPENDENT_REVIEW_REQUIRED


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, key, value):
        self.rows = [row for row in self.rows if row.get(key) == value]
        return self

    def order(self, key, *, desc=False):
        self.rows = sorted(self.rows, key=lambda row: row[key], reverse=desc)
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def execute(self):
        return SimpleNamespace(data=list(self.rows))

    def insert(self, *_args, **_kwargs):
        raise AssertionError("basketball replay must never insert")

    def upsert(self, *_args, **_kwargs):
        raise AssertionError("basketball replay must never upsert")

    def update(self, *_args, **_kwargs):
        raise AssertionError("basketball replay must never update")

    def delete(self, *_args, **_kwargs):
        raise AssertionError("basketball replay must never delete")


class _DB:
    def __init__(self, tables):
        self.tables = tables
        self.accessed = []

    def table(self, name):
        self.accessed.append(name)
        return _Query(self.tables.get(name, []))


def test_replay_reads_only_the_three_evidence_tables():
    db = _DB({
        "wow_basketball_team_event_model_artifacts": [_artifact()],
        "wow_basketball_team_event_calibrators": [_calibrator()],
        "wow_basketball_team_event_certification": [_certification()],
    })
    report = run_basketball_certification_replay(db)
    assert set(db.accessed) == {
        "wow_basketball_team_event_model_artifacts",
        "wow_basketball_team_event_calibrators",
        "wow_basketball_team_event_certification",
    }
    assert report["status"] == "BASKETBALL_CERTIFICATION_REPLAY_COMPLETE"
    assert report["automatic_promotion"] is False


def test_route_install_is_idempotent():
    app = FastAPI()
    install_basketball_team_event_certification_replay_route(
        app, auth_dependency=lambda: None, db_client_fn=lambda: _DB({})
    )
    install_basketball_team_event_certification_replay_route(
        app, auth_dependency=lambda: None, db_client_fn=lambda: _DB({})
    )
    paths = [route.path for route in app.router.routes]
    assert paths.count(
        "/internal/v17/basketball-team-event-certification-replay"
    ) == 1


def test_registered_pair_outside_both_challenger_windows_still_replays():
    artifact, calibrator, certification = _registered_pair()
    artifacts = [
        _artifact(model_artifact_version=f"later-fit-{i}") for i in range(205)
    ]
    # Two issues at once: wrong newer calibrations for the same fit, and a
    # historical registered calibrator outside the global lookback window.
    calibrators = [
        _calibrator(calibrator_version=f"later-cal-{i}", model_artifact_version=REGISTERED_VERSION)
        for i in range(405)
    ]
    db = _DB({
        "wow_basketball_team_event_model_artifacts": [*artifacts, artifact],
        "wow_basketball_team_event_calibrators": [*calibrators, calibrator],
        "wow_basketball_team_event_certification": [certification],
    })
    nba = run_basketball_certification_replay(db)["sports"][0]
    assert nba["status"] == INDEPENDENT_REVIEW_REQUIRED
    assert nba["model_artifact_version"] == REGISTERED_VERSION
    assert nba["calibrator_version"] == REGISTERED_CALIBRATOR
    assert nba["challenger"]["model_artifact_version"].startswith("later-fit-")


def test_exact_calibrator_wins_against_newer_same_fit_calibration():
    old_fit, old_cal, cert = _registered_pair()
    new_cal = _calibrator(model_artifact_version=REGISTERED_VERSION)
    nba = build_basketball_certification_report([old_fit], [old_cal, new_cal], [cert])["sports"][0]
    assert nba["status"] == INDEPENDENT_REVIEW_REQUIRED
    assert nba["calibrator_version"] == REGISTERED_CALIBRATOR


def test_replay_rejects_missing_or_tampered_artifact_payload_despite_receipt():
    for replacement in ({}, {"intercept": 0.2}, {"scales": [0.0] * len(FEATURE_NAMES)}):
        artifact = _artifact()
        valid_receipt = _receipt(artifact)
        artifact["artifact_payload"] = (
            {**artifact["artifact_payload"], **replacement} if replacement else {}
        )
        result = assess_basketball_lane(
            "NBA", artifact, _calibrator(), _certification(),
            certification_evidence_receipts=[valid_receipt],
        ).as_dict()
        assert result["status"] == BLOCKED
        assert result["independent_review_bound"] is False


def test_certified_status_cannot_use_inactive_calibrator():
    artifact = _artifact(promoted=True, active=True, certified_at="2026-12-01T20:00:00+00:00")
    result = assess_basketball_lane(
        "NBA", artifact, _calibrator(), _certification(capability_status="CERTIFIED", reason_code="OK"),
    ).as_dict()
    assert result["status"] == STATE_INCONSISTENT
    assert result["promotion_state"] == "INCONSISTENT"


def _w3reset_artifact():
    return _artifact(
        model_artifact_version=W3RESET_VERSION,
        feature_schema_version=NBA_SEASON_RESET_FEATURE_SCHEMA,
    )


def _w3reset_calibrator():
    return _calibrator(
        calibrator_version=W3RESET_CALIBRATOR,
        model_artifact_version=W3RESET_VERSION,
    )


def _w3reset_certification():
    return _certification(
        model_artifact_version=W3RESET_VERSION,
        calibrator_version=W3RESET_CALIBRATOR,
    )


def test_w3reset_artifact_passes_acceptance_with_bound_receipt():
    artifact = _w3reset_artifact()
    calibrator = _w3reset_calibrator()
    result = assess_basketball_lane(
        "NBA",
        artifact,
        calibrator,
        _w3reset_certification(),
        certification_evidence_receipts=[_receipt(artifact, calibrator)],
    ).as_dict()
    assert result["status"] == PASS
    assert result["blockers"] == []
    assert result["independent_review_bound"] is True
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False


def test_w3reset_version_with_cumulative_schema_is_blocked():
    artifact = _artifact(model_artifact_version=W3RESET_VERSION)
    result = assess_basketball_lane(
        "NBA",
        artifact,
        _w3reset_calibrator(),
        _w3reset_certification(),
        certification_evidence_receipts=[_receipt(artifact, _w3reset_calibrator())],
    ).as_dict()
    assert result["status"] == BLOCKED
    assert "ARTIFACT_FEATURE_SCHEMA_UNSUPPORTED" in result["blockers"]
    assert result["can_execute"] is False


def test_legacy_nba_version_with_season_reset_schema_is_blocked():
    artifact = _artifact(feature_schema_version=NBA_SEASON_RESET_FEATURE_SCHEMA)
    result = assess_basketball_lane(
        "NBA",
        artifact,
        _calibrator(),
        _certification(),
        certification_evidence_receipts=[_receipt(artifact)],
    ).as_dict()
    assert result["status"] == BLOCKED
    assert "ARTIFACT_FEATURE_SCHEMA_UNSUPPORTED" in result["blockers"]


def test_wnba_cumulative_schema_behavior_is_unchanged():
    artifact = _artifact("WNBA")
    calibrator = _calibrator("WNBA")
    result = assess_basketball_lane(
        "WNBA",
        artifact,
        calibrator,
        _certification("WNBA"),
        certification_evidence_receipts=[_receipt(artifact, calibrator)],
    ).as_dict()
    assert result["status"] == PASS
    assert result["blockers"] == []


def test_wnba_rejects_season_reset_schema():
    version = "WNBA_TEAM_EVENT_LOGISTIC_V1_W3RESET_2024_2026_20270101T131348Z"
    calibrator_version = "WNBA_TEAM_EVENT_PLATT_V1_W3RESET_2024_2026_20270101T131348Z"
    artifact = _artifact(
        "WNBA",
        model_artifact_version=version,
        feature_schema_version=NBA_SEASON_RESET_FEATURE_SCHEMA,
    )
    result = assess_basketball_lane(
        "WNBA",
        artifact,
        _calibrator(
            "WNBA",
            calibrator_version=calibrator_version,
            model_artifact_version=version,
        ),
        _certification(
            "WNBA",
            model_artifact_version=version,
            calibrator_version=calibrator_version,
        ),
    ).as_dict()
    assert result["status"] == BLOCKED
    assert "ARTIFACT_FEATURE_SCHEMA_UNSUPPORTED" in result["blockers"]


def test_w3reset_checksum_mismatch_is_blocked():
    artifact = _artifact(
        model_artifact_version=W3RESET_VERSION,
        feature_schema_version=NBA_SEASON_RESET_FEATURE_SCHEMA,
        artifact_checksum="b" * 64,
    )
    result = assess_basketball_lane(
        "NBA",
        artifact,
        _w3reset_calibrator(),
        _w3reset_certification(),
        certification_evidence_receipts=[_receipt(artifact, _w3reset_calibrator())],
    ).as_dict()
    assert result["status"] == BLOCKED
    assert "ARTIFACT_CHECKSUM_MISMATCH" in result["blockers"]
    assert result["independent_review_bound"] is False


def test_w3reset_payload_schema_mismatch_is_blocked():
    artifact = _w3reset_artifact()
    artifact["artifact_payload"]["feature_schema_version"] = FEATURE_SCHEMA_VERSION
    result = assess_basketball_lane(
        "NBA",
        artifact,
        _w3reset_calibrator(),
        _w3reset_certification(),
        certification_evidence_receipts=[_receipt(artifact, _w3reset_calibrator())],
    ).as_dict()
    assert result["status"] == BLOCKED
    assert "ARTIFACT_PAYLOAD_INVALID" in result["blockers"]
