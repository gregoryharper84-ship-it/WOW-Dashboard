from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from basketball_team_event_specialist import FEATURE_NAMES, FEATURE_SCHEMA_VERSION, MODEL_FAMILY
from nba_fit_corpus_window import NBA_SEASON_RESET_LAST3_SEASONS
from nba_season_isolated_features import (
    FEATURE_SCHEMA_VERSION as NBA_SEASON_RESET_FEATURE_SCHEMA,
)
from v17.fitted_team_event_certification import TeamEventCertificationError
from v17.multisport_team_event_calibration import CalibrationArtifactInvalid
from v17.nba_current_pregame_scorer import (
    prepare_nba_current_pregame_scorer_receipt,
    resolve_nba_calibrator_artifact,
    resolve_nba_champion_artifact,
)
from v17.nba_event_identity import resolve_nba_current_event_identity
from v17.team_event_capability_manifest import CERTIFIED_TEAM_EVENT_SPORTS


EVENT_START = "2026-10-22T23:00:00Z"
FEATURE_TIMESTAMP = "2026-10-22T16:00:00Z"
TEST_NBA_SPECIALIST = "NBA_GAME_WIN_PROBABILITY_EXPERT_V1"
W3RESET_VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_W3RESET_2024_2026_20270101T131348Z"


def test_overflowing_feature_holds_before_model_resolution():
    package = _feature_package()
    package["features"][FEATURE_NAMES[0]] = 10**400
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: pytest.fail("invalid feature reached model"),
    )
    assert result["blockers"] == ["NBA_CURRENT_FEATURES_INVALID"]
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False


def _schedule(rows):
    return lambda _sport, _season: [dict(row) for row in rows]


def _identity_resolver(rows):
    return lambda **kwargs: resolve_nba_current_event_identity(
        **kwargs,
        fetcher=_schedule(rows),
    )


def _schedule_row(game_id="401999001", game_date="2026-10-22"):
    return {
        "game_id": game_id,
        "game_date": game_date,
        "home_id": "1",
        "away_id": "2",
    }


def _feature_package(event_id="espn-401999001"):
    return {
        "status": "PASS",
        "sport": "NBA",
        "official_event_id": event_id,
        "home_team_id": "espn-1",
        "away_team_id": "espn-2",
        "event_start_time_utc": EVENT_START,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "features": {name: 0.5 for name in FEATURE_NAMES},
        "source_snapshot_id": "snapshot-1",
        "source_snapshot_timestamp": "2026-10-22T15:55:00Z",
        "feature_audit": {
            "feature_as_of": "2026-10-22",
            "feature_timestamp": FEATURE_TIMESTAMP,
            "dataset_id": "nba-history-2026-10-22",
            "source_replay_status": "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS",
            "timestamp_attestation": "VERIFIED",  # Synthetic test-only approval input
        },
    }


def _lineup(update_at="2026-10-22T15:59:00Z", rotation="CONFIRMED"):
    return {
        "injury_report": {"status": "CURRENT"},
        "expected_starters_rotation": rotation,
        "latest_material_update_timestamp": update_at,
    }


def _certification(
    model_version="NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
    feature_schema_version=FEATURE_SCHEMA_VERSION,
):
    certification = SimpleNamespace(
        certification_id="nba-cert-1",
        sport="NBA",
        league_scope="NBA",
        controlling_specialist=TEST_NBA_SPECIALIST,
        model_family=MODEL_FAMILY,
        model_version=model_version,
        artifact_id="nba-artifact-1",
        artifact_sha256="",
        feature_schema_version=feature_schema_version,
        calibration_artifact_id="nba-calibrator-1",
        calibration_sha256="b" * 64,
        calibration_method="PLATT_TIME_SPLIT_V1",
        certification_status="CERTIFIED",
        independent_verification_status="PASS",
        can_execute=False,
    )
    certification.artifact_sha256 = _artifact_checksum(_artifact_payload(certification))
    return certification


def _w3reset_certification():
    return _certification(
        model_version=W3RESET_VERSION,
        feature_schema_version=NBA_SEASON_RESET_FEATURE_SCHEMA,
    )


def _artifact_payload(certification):
    payload = {
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": certification.model_version,
        "feature_schema_version": certification.feature_schema_version,
        "feature_names": list(FEATURE_NAMES),
        "intercept": 0.0,
        "coefficients": [0.0] * len(FEATURE_NAMES),
        "means": [0.0] * len(FEATURE_NAMES),
        "scales": [1.0] * len(FEATURE_NAMES),
        "training_row_count": 300,
        "holdout_row_count": 100,
        "train_start_date": "2025-10-01",
        "train_end_date": "2026-01-01",
        "holdout_brier": 0.2,
        "holdout_log_loss": 0.6,
        "holdout_accuracy": 0.7,
    }
    return payload


def _artifact_checksum(payload):
    checksum_fields = (
        "sport",
        "model_family",
        "model_artifact_version",
        "feature_schema_version",
        "feature_names",
        "intercept",
        "coefficients",
        "means",
        "scales",
    )
    checksum_payload = {field: payload[field] for field in checksum_fields}
    return hashlib.sha256(
        json.dumps(checksum_payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _champion_artifact(certification):
    return {
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": certification.model_version,
        "feature_schema_version": certification.feature_schema_version,
        "artifact_checksum": certification.artifact_sha256,
        "artifact_payload": _artifact_payload(certification),
    }


def _w3reset_feature_package():
    package = _feature_package()
    package["feature_schema_version"] = NBA_SEASON_RESET_FEATURE_SCHEMA
    package["feature_audit"]["feature_design"] = "SEASON_RESET_FORM"
    package["feature_audit"]["fit_regime_tag"] = NBA_SEASON_RESET_LAST3_SEASONS.tag
    return package


def _enable_certified_nba_test_lane(monkeypatch):
    monkeypatch.setitem(CERTIFIED_TEAM_EVENT_SPORTS, "NBA", TEST_NBA_SPECIALIST)


def test_current_season_identity_reaches_typed_feature_hold_without_publishing():
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=None,
        lineup_evidence=None,
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
    )

    assert result["official_event_id"] == "espn-401999001"
    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "NBA_CURRENT_PREGAME_FEATURE_HYDRATION_UNAVAILABLE" in result["blockers"]
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False


def test_nba_without_approved_capability_manifest_entry_stays_unavailable():
    assert "NBA" not in CERTIFIED_TEAM_EVENT_SPORTS
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: pytest.fail(
            "uncertified NBA capability must block before certification lookup"
        ),
    )

    assert result["code"] == "MODEL_UNAVAILABLE"
    assert result["blockers"] == ["NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED"]
    assert result["research_receipt"] is None
    assert result["raw_probability"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("controlling_specialist", "OTHER_NBA_SPECIALIST"),
        ("league_scope", "WNBA"),
    ],
)
def test_certification_must_match_approved_nba_specialist_and_scope(
    field,
    value,
    monkeypatch,
):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    setattr(certification, field, value)
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda *_args: pytest.fail(
            "mismatched NBA certification must not resolve a model artifact"
        ),
    )

    assert result["code"] == "MODEL_UNAVAILABLE"
    assert result["blockers"] == [
        "NBA_CERTIFICATION_SPECIALIST_SCOPE_OR_MODEL_MISMATCH"
    ]
    assert result["research_receipt"] is None
    assert result["raw_probability"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_consecutive_date_same_pairing_identity_holds_instead_of_guessing():
    rows = [
        _schedule_row("401999001", "2026-10-22"),
        _schedule_row("401999002", "2026-10-23"),
    ]
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time="2026-10-23T00:00:00Z",
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=None,
        lineup_evidence=None,
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver(rows),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_CANONICAL_EVENT_AMBIGUOUS"]
    assert result["official_event_id"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_changed_starter_after_feature_snapshot_holds_before_model_resolution():
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(
            update_at="2026-10-22T16:01:00Z",
            rotation="CHANGED",
        ),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: pytest.fail(
            "changed starters must block before model resolution"
        ),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_STARTER_CHANGED_AFTER_FEATURE_HYDRATION"]
    assert result["raw_probability"] is None
    assert result["calibrated_lower_bound"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_refreshed_features_after_starter_change_hold_without_bound_rotation_receipt():
    certification = _certification()
    package = _feature_package()
    package["feature_audit"]["feature_timestamp"] = "2026-10-22T16:02:00Z"
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(
            update_at="2026-10-22T16:01:00Z",
            rotation="CHANGED",
        ),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
    )

    assert result["blockers"] == ["NBA_CHANGED_STARTERS_RECEIPT_UNVERIFIED"]
    assert result["raw_probability"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("field", "value", "expected_blocker"),
    [
        (
            "source_snapshot_timestamp",
            "2026-10-22T23:01:00Z",
            "NBA_SOURCE_SNAPSHOT_AFTER_KICKOFF",
        ),
        (
            "source_snapshot_timestamp",
            "2026-10-22T16:01:00Z",
            "NBA_SOURCE_SNAPSHOT_AFTER_FEATURE",
        ),
        (
            "feature_timestamp",
            "2026-10-22T23:00:00Z",
            "NBA_FEATURE_TIMESTAMP_INVALID_FOR_PREGAME",
        ),
        (
            "feature_as_of",
            "2026-10-23",
            "NBA_FEATURE_AS_OF_AFTER_CUTOFF",
        ),
        (
            "feature_as_of",
            "2026-10-22T15:56:00Z",
            "NBA_FEATURE_AS_OF_AFTER_CUTOFF",
        ),
        (
            "feature_as_of",
            "2026-10-22T15:00:00",
            "NBA_FEATURE_AS_OF_INVALID",
        ),
    ],
)
def test_feature_lineage_rejects_future_or_misordered_timestamps(field, value, expected_blocker):
    package = _feature_package()
    if field == "feature_timestamp":
        package["feature_audit"][field] = value
    elif field == "feature_as_of":
        package["feature_audit"][field] = value
    else:
        package[field] = value

    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: pytest.fail(
            "invalid evidence chronology must block before model resolution"
        ),
    )

    assert result["blockers"] == [expected_blocker]
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("field", "expected_blocker"),
    [
        ("source_snapshot_id", "NBA_SOURCE_SNAPSHOT_ID_MISMATCH"),
        ("source_snapshot_timestamp", "NBA_SOURCE_SNAPSHOT_PROVENANCE_MISSING"),
        ("dataset_id", "NBA_FEATURE_DATASET_ID_MISSING"),
        ("feature_timestamp", "NBA_FEATURE_TIMESTAMP_MISSING"),
    ],
)
def test_current_feature_hydration_requires_bound_timestamped_lineage(field, expected_blocker):
    package = _feature_package()
    if field in {"source_snapshot_id", "source_snapshot_timestamp"}:
        package.pop(field)
    else:
        package["feature_audit"].pop(field)

    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
    )

    assert result["blockers"] == [expected_blocker]
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_certified_artifact_without_current_calibrator_resolver_remains_typed_hold(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_CALIBRATOR_PAYLOAD_RESOLVER_UNAVAILABLE"]
    assert result["certification_id"] == "nba-cert-1"
    assert result["model_artifact_id"] == "nba-artifact-1"
    assert result["model_artifact_version"] == "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z"
    assert result["calibration_artifact_id"] == "nba-calibrator-1"
    assert result["calibration_artifact_sha256"] == "b" * 64
    assert result["calibrated_probability"] is None
    assert result["research_receipt"]["status"] == "RESEARCH_ONLY_NOT_FOR_PUBLICATION"
    assert result["research_receipt"]["raw_probability"] == pytest.approx(0.5)
    assert result["research_receipt"]["source_snapshot_timestamp"] == "2026-10-22T15:55:00Z"
    assert result["research_receipt"]["feature_timestamp"] == FEATURE_TIMESTAMP
    assert result["research_receipt"]["dataset_id"] == "nba-history-2026-10-22"
    assert result["research_receipt"]["model_artifact_id"] == "nba-artifact-1"
    assert result["research_receipt"]["calibration_artifact_id"] == "nba-calibrator-1"
    assert result["research_receipt"]["probability_publishable"] is False
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("source_timestamp", "feature_timestamp", "feature_as_of"),
    [
        (
            "2026-10-22T15:55:00Z",
            FEATURE_TIMESTAMP,
            "2026-10-22",
        ),
        (
            "2026-10-22T15:55:00Z",
            FEATURE_TIMESTAMP,
            "2026-10-22T16:55:00+01:00",
        ),
        (
            FEATURE_TIMESTAMP,
            FEATURE_TIMESTAMP,
            "2026-10-22T15:55:00Z",
        ),
    ],
)
def test_valid_date_and_timestamp_as_of_boundaries_reach_research_only_hold(
    source_timestamp,
    feature_timestamp,
    feature_as_of,
    monkeypatch,
):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    package = _feature_package()
    package["source_snapshot_timestamp"] = source_timestamp
    package["feature_audit"]["feature_timestamp"] = feature_timestamp
    package["feature_audit"]["feature_as_of"] = feature_as_of
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
    )

    assert result["blockers"] == ["NBA_CALIBRATOR_PAYLOAD_RESOLVER_UNAVAILABLE"]
    assert result["research_receipt"]["raw_probability"] == pytest.approx(0.5)
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_resolved_calibrator_still_holds_until_nba_bounds_policy_is_approved(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
        calibration_artifact_resolver=lambda _client, _cert: {
            "calibration_version": "NBA_PLATT_REVIEW_REQUIRED"
        },
    )

    assert result["blockers"] == ["NBA_DYNAMIC_BOUNDS_POLICY_NOT_APPROVED"]
    assert result["calibration_version"] == "NBA_PLATT_REVIEW_REQUIRED"
    assert result["raw_probability"] is None
    assert result["calibrated_probability"] is None
    assert result["calibrated_lower_bound"] is None
    assert result["calibrated_upper_bound"] is None
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False


def test_tampered_certified_model_payload_cannot_emit_research_score(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    artifact = _champion_artifact(certification)
    artifact["artifact_payload"]["coefficients"][0] = 0.5
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, _cert: artifact,
    )

    assert result["code"] == "MODEL_OUTPUT_INVALID"
    assert result["blockers"] == ["NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_MISMATCH"]
    assert result["research_receipt"] is None
    assert result["raw_probability"] is None
    assert result["calibrated_lower_bound"] is None
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("resolver_error", "expected_code", "expected_blocker"),
    [
        (
            CalibrationArtifactInvalid(["CALIBRATION_CERTIFICATION_NOT_PASS"]),
            "MODEL_INPUTS_INSUFFICIENT",
            "CALIBRATION_CERTIFICATION_NOT_PASS",
        ),
        (
            ValueError("malformed calibration response"),
            "MODEL_OUTPUT_INVALID",
            "NBA_CERTIFIED_CALIBRATOR_INVALID",
        ),
    ],
)
def test_invalid_calibration_resolution_preserves_failure_class(
    resolver_error,
    expected_code,
    expected_blocker,
    monkeypatch,
):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
        calibration_artifact_resolver=lambda *_args: _raise_calibration_error(
            resolver_error
        ),
    )

    assert result["code"] == expected_code
    assert result["typed_failure"] == expected_code
    assert result["blockers"] == [expected_blocker]
    assert result["raw_probability"] is None
    assert result["calibrated_probability"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


class _Response:
    def __init__(self, data):
        self.data = data


class _Rpc:
    def __init__(self, data):
        self.data = data

    def execute(self):
        return _Response(self.data)


class _Client:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def rpc(self, name, params):
        self.calls.append((name, params))
        return _Rpc(self.data)


def test_champion_resolver_binds_exact_nba_certification_and_rpc_identity():
    certification = _certification()
    row = {
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": certification.model_version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "artifact_checksum": certification.artifact_sha256,
        "artifact_payload": {"sport": "NBA"},
    }
    client = _Client([row])

    resolved = resolve_nba_champion_artifact(client, certification)

    assert resolved == row
    assert client.calls == [
        (
            "wow_basketball_certified_model_artifact",
            {"p_sport": "NBA"},
        )
    ]


def test_champion_resolver_rejects_other_artifact_checksum():
    certification = _certification()
    client = _Client(
        [
            {
                "sport": "NBA",
                "model_family": MODEL_FAMILY,
                "model_artifact_version": certification.model_version,
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "artifact_checksum": "c" * 64,
                "artifact_payload": {"sport": "NBA"},
            }
        ]
    )

    with pytest.raises(ValueError, match="NBA_CERTIFIED_MODEL_ARTIFACT_CERTIFICATION_MISMATCH"):
        resolve_nba_champion_artifact(client, certification)


def test_uncertified_artifact_is_not_converted_to_scorer_failure(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: (
            _raise_not_certified()
        ),
    )

    assert result["code"] == "MODEL_UNAVAILABLE"
    assert result["typed_failure"] == "MODEL_UNAVAILABLE"
    assert result["blockers"] == ["TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"]
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("error_code", "expected_failure"),
    [
        ("TEAM_EVENT_CERTIFICATION_REGISTRY_UNAVAILABLE", "MODEL_SCORER_FAILED"),
        ("TEAM_EVENT_CERTIFICATION_REGISTRY_INVALID_RESPONSE", "MODEL_OUTPUT_INVALID"),
    ],
)
def test_certification_resolution_failures_keep_their_typed_class(
    error_code,
    expected_failure,
    monkeypatch,
):
    _enable_certified_nba_test_lane(monkeypatch)
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: (
            _raise_certification_error(error_code)
        ),
    )

    assert result["typed_failure"] == expected_failure
    assert result["code"] == expected_failure
    assert result["blockers"] == [error_code]
    assert result["can_execute"] is False


def _raise_not_certified():
    raise TeamEventCertificationError(
        "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED",
        "NBA",
    )


def _raise_certification_error(code):
    raise TeamEventCertificationError(code, "NBA")


def _raise_calibration_error(error):
    raise error


@pytest.mark.parametrize(("source_status", "timestamp_status", "expected"), [
    ("MISSING", "VERIFIED", "NBA_SOURCE_EVENT_REPLAY_NOT_VERIFIED"),
    ("RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS", "NOT_ESTABLISHED", "NBA_SOURCE_TIMESTAMP_ATTESTATION_NOT_VERIFIED"),
    ("RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS", None, "NBA_SOURCE_TIMESTAMP_ATTESTATION_NOT_VERIFIED"),
])
def test_research_only_source_clock_cannot_reach_certified_model_even_when_manifest_enabled(
    monkeypatch, source_status, timestamp_status, expected
):
    _enable_certified_nba_test_lane(monkeypatch)
    feature = _feature_package()
    feature["feature_audit"]["source_replay_status"] = source_status
    feature["feature_audit"]["timestamp_attestation"] = timestamp_status
    receipt = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=feature,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: pytest.fail(
            "unverified raw source cannot invoke even a test-certified model"
        ),
    )
    assert receipt["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert receipt["blockers"] == [expected]
    assert receipt["raw_probability"] is None
    assert receipt["calibrated_probability"] is None
    assert receipt["probability_publishable"] is False
    assert receipt["rank_eligible"] is False
    assert receipt["can_execute"] is False


def _valid_nba_calibration_artifact():
    return {
        "artifact_type": "BINARY_PLATT_CALIBRATOR",
        "sport": "NBA",
        "calibration_method": "BINARY_PLATT_CALIBRATOR",
        "calibration_version": "v1.0",
        "health_status": "PASS",
        "certification_status": "PASS",
        # Synthetic TEST-ONLY approval is a SEPARATE registry receipt, never
        # placed inside the digest-protected calibrator payload in production.
        "bounds_approval_receipt": {
            "status": "APPROVED",
            "policy_version": "NBA_DYNAMIC_BOUNDS_V1",
            "independent_verification_status": "PASS",
            "can_execute": False,
            "certification_id": "nba-cert-1",
            "calibration_artifact_id": "nba-calibrator-1",
            "calibration_sha256": "b" * 64,
        },
        "calibration_artifact_id": "nba-calibrator-1",
        "calibration_sha256": "b" * 64,
        "training_n": 100,
        "platt_a": 1.0,
        "platt_b": 0.0,
        "residual_quantile_90": 0.05,
        "source_data_hash": "a" * 64,
        "split_hash": "b" * 64,
        "fit_end": "2026-10-22T00:00:00Z",
        "brier_score": 0.21,
        "calibration_error": 0.03,
    }


def test_approved_bounds_policy_computes_dynamic_calibrated_bounds(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
        calibration_artifact_resolver=lambda _client, _cert: _valid_nba_calibration_artifact(),
    )

    assert result["status"] == "SCORED"
    assert result["code"] == "NBA_PREGAME_SCORED"
    assert result["raw_probability"] is not None
    assert result["calibrated_probability"] is not None
    assert 0.001 <= result["calibrated_lower_bound"] <= result["calibrated_probability"] <= result["calibrated_upper_bound"] <= 0.999
    assert result["dynamic_uncertainty"] == 0.05
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False



@pytest.mark.parametrize(
    "mutation",
    [
        {"bounds_approval_receipt": None},
        {"bounds_approval_receipt": {}},
        {"bounds_approval_receipt": {"status": "REVIEW_REQUIRED"}},
        {"calibration_artifact_id": "other-artifact"},
        {"calibration_sha256": "c" * 64},
        {"artifact_type": "OTHER"},
        {"health_status": "REVIEW_REQUIRED"},
        {"certification_status": "REVIEW_REQUIRED"},
    ],
)
def test_nba_bounds_type_or_unapproved_proof_never_scored(monkeypatch, mutation):
    _enable_certified_nba_test_lane(monkeypatch)
    artifact = _valid_nba_calibration_artifact()
    artifact.update(mutation)
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_a, **_kw: _certification(),
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
        calibration_artifact_resolver=lambda _client, _cert: artifact,
    )
    assert result["status"] == "HOLD"
    assert result["blockers"] == ["NBA_DYNAMIC_BOUNDS_POLICY_NOT_APPROVED"]
    assert result["calibrated_probability"] is None
    assert result["calibrated_lower_bound"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "REVIEW_REQUIRED"),
        ("policy_version", "UNKNOWN"),
        ("independent_verification_status", "FAIL"),
        ("can_execute", True),
        ("certification_id", "other-certification"),
        ("calibration_artifact_id", "other-calibrator"),
        ("calibration_sha256", "c" * 64),
    ],
)
def test_nba_bounds_approval_must_be_separately_bound(monkeypatch, field, value):
    _enable_certified_nba_test_lane(monkeypatch)
    artifact = _valid_nba_calibration_artifact()
    artifact["bounds_approval_receipt"] = {
        **artifact["bounds_approval_receipt"], field: value
    }
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: _certification(),
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
        calibration_artifact_resolver=lambda _client, _cert: artifact,
    )
    assert result["status"] == "HOLD"
    assert result["blockers"] == ["NBA_DYNAMIC_BOUNDS_POLICY_NOT_APPROVED"]
    assert result["calibrated_lower_bound"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False



def test_nba_calibrator_resolver_requires_bound_artifact_and_no_table_fallback():
    certification = _certification()
    artifact = _valid_nba_calibration_artifact()

    class RPCClient:
        def __init__(self, record=None, failure=None):
            self.record = record
            self.failure = failure
            self.table_called = False

        def rpc(self, name, params):
            assert name == "wow_basketball_certified_calibrator_artifact"
            assert params == {
                "p_sport": "NBA",
                "p_calibrator_id": certification.calibration_artifact_id,
            }
            if self.failure is not None:
                raise self.failure
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.record))

        def table(self, _name):
            self.table_called = True
            raise AssertionError("direct-table fallback is forbidden")

    flat = RPCClient(artifact)
    with pytest.raises(ValueError, match="^NBA_CERTIFIED_CALIBRATOR_INVALID$"):
        resolve_nba_calibrator_artifact(flat, certification)
    assert flat.table_called is False

    mismatch = RPCClient({**artifact, "calibration_sha256": "c" * 64})
    with pytest.raises(ValueError, match="NBA_CERTIFIED_CALIBRATOR_CERTIFICATION_MISMATCH"):
        resolve_nba_calibrator_artifact(mismatch, certification)
    assert mismatch.table_called is False

    empty = RPCClient(None)
    with pytest.raises(LookupError, match="NBA_CERTIFIED_CALIBRATOR_UNAVAILABLE"):
        resolve_nba_calibrator_artifact(empty, certification)
    assert empty.table_called is False

    failed = RPCClient(failure=RuntimeError("transport"))
    with pytest.raises(RuntimeError, match="NBA_CALIBRATOR_RESOLUTION_FAILED"):
        resolve_nba_calibrator_artifact(failed, certification)
    assert failed.table_called is False

def test_nba_bridge_registration_and_model_invocation(monkeypatch):
    import v17.nba_current_pregame_scorer as nba_scorer
    import v17.team_event_bridge_runtime as bridge_runtime

    # The bridge registry is global. Isolate its mutation from other tests.
    monkeypatch.setattr(
        bridge_runtime,
        "TEAM_EVENT_BRIDGES",
        dict(bridge_runtime.TEAM_EVENT_BRIDGES),
    )

    # Real pregame identity is a server-owned boundary; test its downstream
    # missing-feature HOLD without reaching an external schedule provider.
    monkeypatch.setattr(
        nba_scorer,
        "resolve_nba_current_event_identity",
        lambda **_kwargs: {
            "event_id": "espn-401999001",
            "home_team_id": "espn-1",
            "away_team_id": "espn-2",
            "identity_provider": "TEST_ONLY",
            "identity_resolution": "TEST_FIXTURE",
        },
    )
    from v17.team_event_bridge_runtime import (
        _register_nba_bridge_if_available,
        score_registered_team_event_request,
    )
    from v17.team_event_request_runtime import TeamEventRequest

    registered = _register_nba_bridge_if_available()
    assert registered is True
    assert "NBA" in bridge_runtime.TEAM_EVENT_BRIDGES
    reg = bridge_runtime.TEAM_EVENT_BRIDGES["NBA"]
    assert reg.adapter_name == "V17_NBA_TEAM_EVENT_BRIDGE"
    assert reg.controlling_specialist == "NBA_GAME_WIN_PROBABILITY_EXPERT_V1"
    nba_health = bridge_runtime.team_event_bridge_health()["NBA"]
    assert nba_health["registered"] is True
    assert nba_health["status"] == "BLOCKED"
    assert nba_health["request_scoring_path_ready"] is False
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" in nba_health["readiness_blockers"]

    from datetime import datetime, timedelta, timezone
    future_start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()

    req = TeamEventRequest(
        requester_host_identity="WOW_BETTING_ENGINE",
        research_run_id="test-nba",
        requested_slate_date=future_start[:10],
        requested_timezone="UTC",
        candidate_family="OUTRIGHT_WINNER",
        decision_intent="BEST_SIDE",
        event_key="NBA:401999001",
        sport="NBA",
        league="NBA",
        official_event_id="espn-401999001",
        home_team="espn-1",
        away_team="espn-2",
        event_start_time_utc=future_start,
        settlement_basis="FULL_GAME_INCLUDING_OVERTIME",
        source_snapshot_id="snapshot-1",
    )
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc_info:
        score_registered_team_event_request(req, event_api=object())

    detail = exc_info.value.detail
    assert exc_info.value.status_code == 422
    assert detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert detail["model_invoked"] is False
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" in detail["blockers"]
    assert detail["backend_route_status"] == "SPORT_SPECIFIC_TEAM_EVENT_BRIDGE_BLOCKED"

    # The shared dispatcher forwards its own historical False default. The
    # NBA bridge must override it, even when a caller explicitly supplies False.
    with pytest.raises(HTTPException) as registered_override:
        score_registered_team_event_request(
            req, event_api=object(), canonical_hydration_required=False,
        )
    registered_detail = registered_override.value.detail
    assert registered_detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert registered_detail["model_invoked"] is False
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" in registered_detail["blockers"]
    assert registered_detail["can_execute"] is False

    # Explicitly requesting the legacy caller-feature path is not a security
    # bypass: no server-owned hydration means no numerical model invocation.
    with pytest.raises(HTTPException) as override:
        nba_scorer.score_nba_team_event_request(
            req, event_api=object(), canonical_hydration_required=False,
        )
    assert override.value.status_code == 422
    denied = override.value.detail
    assert denied["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert denied["model_invoked"] is False
    assert denied["canonical_hydration_required"] is False
    assert "NBA_UNTRUSTED_CALLER_FEATURES_REJECTED" in denied["blockers"]
    assert denied["probability_publishable"] is False
    assert denied["can_execute"] is False

def test_public_nba_route_requires_real_server_hydration_not_caller_verified_labels():
    """An unimplemented canonical path must reject fake VERIFIED user evidence."""
    from datetime import datetime, timedelta, timezone
    from fastapi import HTTPException
    from v17.team_event_request_runtime import TeamEventRequest
    from v17.nba_current_pregame_scorer import score_nba_team_event_request

    start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    req = TeamEventRequest(
        requester_host_identity="WOW_BETTING_ENGINE",
        research_run_id="nba-public-attestation-negative",
        requested_slate_date=start[:10],
        requested_timezone="UTC",
        candidate_family="OUTRIGHT_WINNER",
        decision_intent="BEST_SIDE",
        event_key="NBA:fake-verified",
        sport="NBA",
        league="NBA",
        official_event_id="espn-401999001",
        home_team="espn-1",
        away_team="espn-2",
        event_start_time_utc=start,
        settlement_basis="FULL_GAME_INCLUDING_OVERTIME",
        source_snapshot_id="caller-only-snapshot",
        sport_specific_evidence={
            "source_snapshot_id": "caller-only-snapshot",
            "feature_package": _feature_package(),
            "lineup_evidence": _lineup(),
            "timestamp_attestation": "VERIFIED",
        },
    )
    with pytest.raises(HTTPException) as caught:
        score_nba_team_event_request(
            req, event_api=object(), canonical_hydration_required=True,
        )
    assert caught.value.status_code == 422
    assert caught.value.detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" in caught.value.detail["blockers"]
    assert caught.value.detail["model_invoked"] is False
    assert caught.value.detail["probability_publishable"] is False
    assert caught.value.detail["can_execute"] is False


def test_w3reset_certified_artifact_reaches_scored_receipt_with_dynamic_bounds(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _w3reset_certification()
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_w3reset_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
        calibration_artifact_resolver=lambda _client, _cert: _valid_nba_calibration_artifact(),
    )

    assert result["status"] == "SCORED"
    assert result["code"] == "NBA_PREGAME_SCORED"
    assert result["model_artifact_version"] == W3RESET_VERSION
    assert result["raw_probability"] == pytest.approx(0.5)
    assert result["calibrated_probability"] == pytest.approx(0.5)
    assert result["calibrated_lower_bound"] == pytest.approx(0.45)
    assert result["calibrated_upper_bound"] == pytest.approx(0.55)
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False


def test_w3reset_artifact_rejects_cumulative_feature_package(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _w3reset_certification()
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda *_args: pytest.fail(
            "schema mismatch must hold before model resolution"
        ),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_FEATURE_SCHEMA_MISMATCH"]
    assert result["raw_probability"] is None
    assert result["can_execute"] is False


def test_legacy_artifact_rejects_w3reset_feature_package(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_w3reset_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda *_args: pytest.fail(
            "schema mismatch must hold before model resolution"
        ),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_FEATURE_SCHEMA_MISMATCH"]
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        ("feature_design", None),
        ("feature_design", "CUMULATIVE_FORM"),
        ("fit_regime_tag", None),
        ("fit_regime_tag", "W3STD_2024_2026"),
    ],
)
def test_w3reset_feature_package_requires_exact_fit_regime_marker(monkeypatch, mutation):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _w3reset_certification()
    package = _w3reset_feature_package()
    field, value = mutation
    if value is None:
        package["feature_audit"].pop(field)
    else:
        package["feature_audit"][field] = value
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda *_args: pytest.fail(
            "mismatched feature regime must hold before model resolution"
        ),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_FEATURE_REGIME_MISMATCH"]
    assert result["can_execute"] is False


def test_cumulative_artifact_rejects_season_reset_design_marker(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification()
    package = _feature_package()
    package["feature_audit"]["feature_design"] = "SEASON_RESET_FORM"
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda *_args: pytest.fail(
            "mismatched feature regime must hold before model resolution"
        ),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_FEATURE_REGIME_MISMATCH"]
    assert result["can_execute"] is False


def test_w3reset_certification_schema_must_match_version_regime(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification(
        model_version=W3RESET_VERSION,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
    )
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_w3reset_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda *_args: pytest.fail(
            "mismatched certification schema must hold before model resolution"
        ),
    )

    assert result["code"] == result["typed_failure"] == "MODEL_OUTPUT_INVALID"
    assert result["blockers"] == ["NBA_CERTIFICATION_FEATURE_SCHEMA_MISMATCH"]
    assert result["can_execute"] is False


def test_champion_resolver_binds_w3reset_schema_and_rejects_cumulative_row():
    certification = _w3reset_certification()
    row = {
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": W3RESET_VERSION,
        "feature_schema_version": NBA_SEASON_RESET_FEATURE_SCHEMA,
        "artifact_checksum": certification.artifact_sha256,
        "artifact_payload": {"sport": "NBA"},
    }
    assert resolve_nba_champion_artifact(_Client([row]), certification) == row

    wrong = dict(row, feature_schema_version=FEATURE_SCHEMA_VERSION)
    with pytest.raises(ValueError, match="NBA_CERTIFIED_MODEL_ARTIFACT_CERTIFICATION_MISMATCH"):
        resolve_nba_champion_artifact(_Client([wrong]), certification)


def test_w3reset_payload_schema_mismatch_cannot_emit_research_score(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _w3reset_certification()
    payload = _artifact_payload(certification)
    payload["feature_schema_version"] = FEATURE_SCHEMA_VERSION
    certification.artifact_sha256 = _artifact_checksum(payload)
    artifact = {
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": W3RESET_VERSION,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "artifact_checksum": certification.artifact_sha256,
        "artifact_payload": payload,
    }
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_w3reset_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, _cert: artifact,
    )

    assert result["code"] == "MODEL_OUTPUT_INVALID"
    assert result["blockers"] == ["NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_MISMATCH"]
    assert result["raw_probability"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("mutation", "expected_blocker"),
    [
        (
            lambda package: package.__setitem__("official_event_id", "espn-401999002"),
            "NBA_FEATURE_EVENT_IDENTITY_MISMATCH",
        ),
        (
            lambda package: package.__setitem__("event_start_time_utc", "2026-10-23T00:00:00Z"),
            "NBA_FEATURE_EVENT_TIME_MISMATCH",
        ),
        (
            lambda package: package["feature_audit"].__setitem__("feature_as_of", "2026-10-23"),
            "NBA_FEATURE_AS_OF_AFTER_CUTOFF",
        ),
    ],
)
def test_w3reset_cross_game_or_stale_features_hold_before_model(monkeypatch, mutation, expected_blocker):
    _enable_certified_nba_test_lane(monkeypatch)
    package = _w3reset_feature_package()
    mutation(package)
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: pytest.fail(
            "invalid current inputs must hold before certification"
        ),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == [expected_blocker]
    assert result["can_execute"] is False


def test_w3reset_unconfirmed_rotation_holds_before_model(monkeypatch):
    _enable_certified_nba_test_lane(monkeypatch)
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_w3reset_feature_package(),
        lineup_evidence=_lineup(rotation="CHANGED"),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: pytest.fail(
            "unconfirmed rotation must hold before certification"
        ),
    )

    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert result["blockers"] == ["NBA_CHANGED_STARTERS_RECEIPT_UNVERIFIED"]
    assert result["can_execute"] is False


@pytest.mark.parametrize("version", [
    "NBA_TEAM_EVENT_LOGISTIC_V1_W3RESET_2025_2027_20270101T131348Z",
    "NBA_MODEL_V1",
])
@pytest.mark.parametrize("sport, typed, blocker", [
    ("NBA", "MODEL_OUTPUT_INVALID", "NBA_FIT_REGIME_UNRECOGNISED"),
    # Another sport's certificate stays a scope mismatch.
    ("WNBA", "MODEL_UNAVAILABLE", "NBA_CERTIFICATION_SPECIALIST_SCOPE_OR_MODEL_MISMATCH"),
])
def test_unknown_certified_regime_keeps_its_typed_blocker(monkeypatch, version, sport, typed, blocker):
    _enable_certified_nba_test_lane(monkeypatch)
    certification = _certification(model_version=version)
    certification.sport = sport
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=_w3reset_feature_package(),
        lineup_evidence=_lineup(),
        source_snapshot_id="snapshot-1",
        client=object(),
        identity_resolver=_identity_resolver([_schedule_row()]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda *_a: pytest.fail("no model may be resolved"),
        calibration_artifact_resolver=lambda *_a: pytest.fail("no calibrator may be resolved"),
    )
    assert result["status"] == "HOLD"
    assert result["typed_failure"] == typed
    assert result["blockers"] == [blocker]
    assert result["raw_probability"] is None
    assert result["can_execute"] is False
