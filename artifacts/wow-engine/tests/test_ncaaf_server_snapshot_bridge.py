"""NCAAF bridge restoration: server-owned snapshot scoring and typed failures."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import ncaaf_fitted_provider as provider
from ncaaf_event_feature_handoff import (
    CURRENT_CONTEXT_RECEIPT_PURPOSES,
    build_current_event_feature_snapshot,
)
from ncaaf_feature_compiler import REQUIRED_SCOPED_KEYS
from ncaaf_trainer import FEATURES
import v17.team_event_bridge_runtime as bridges

NOW = datetime.now(timezone.utc).replace(microsecond=0)
KICKOFF = NOW + timedelta(hours=6)
SNAPSHOT_AS_OF = NOW - timedelta(minutes=30)
SNAPSHOT_CREATED_AT = NOW - timedelta(minutes=20)
REFRESH_AT = NOW - timedelta(minutes=5)
EVENT_ID = "401900001"


@pytest.fixture(autouse=True)
def _scout_barrier(monkeypatch):
    monkeypatch.setattr(
        bridges._base_runtime,
        "_run_mandatory_scout_research",
        lambda req: {"pass_scout_research_barrier": True},
    )


def _sha(payload):
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _evidence():
    rows = []
    for index, (kind, scope) in enumerate(REQUIRED_SCOPED_KEYS):
        team = {"HOME": "Louisville", "AWAY": "Florida State"}.get(scope)
        payload = {"value": 0.8 if kind == "QB_CERTAINTY" else index + 1.0}
        if kind == "REST_TRAVEL":
            payload = {"rest_days": 7.0}
            if scope == "AWAY":
                payload["travel_distance_miles"] = 120.0
        elif kind == "WEATHER":
            payload = {"wind_mph": 8.0, "precip_probability": 0.2, "temperature_f": 70.0}
        rows.append({
            "evidence_id": f"evidence-{index}",
            "official_event_id": EVENT_ID,
            "event_start_time": KICKOFF.isoformat(),
            "evidence_kind": kind,
            "scope": scope,
            "team": team,
            "source_provider": "TEST_APPROVED_NCAAF_RECEIPT",
            "source_record_id": f"source-record-{index}",
            "evidence_timestamp": (NOW - timedelta(hours=2) + timedelta(seconds=index)).isoformat(),
            "payload": payload,
            "payload_sha256": _sha(payload),
            "provenance_grade": "A",
            "blocker_codes": [],
            "can_execute": False,
        })
    return rows


def _receipt(purpose, index):
    return {
        "purpose": purpose,
        "official_event_id": EVENT_ID,
        "source_provider": "TEST_OFFICIAL_NCAAF_SOURCE",
        "source_record_id": f"{purpose.lower()}-{index}",
        "evidence_timestamp": (NOW - timedelta(minutes=80) + timedelta(seconds=index)).isoformat(),
        "payload_sha256": _sha({"purpose": purpose, "index": index}),
    }


def _event():
    return {
        "official_event_id": EVENT_ID,
        "event_start_time": KICKOFF.isoformat(),
        "home_team": "Louisville",
        "away_team": "Florida State",
        "venue": "Cardinal Stadium",
        "neutral_site": False,
        "source_receipt": _receipt("OFFICIAL_EVENT", 1),
        "can_execute": False,
    }


def _context():
    receipts = [
        _receipt(purpose, i + 2)
        for i, purpose in enumerate(CURRENT_CONTEXT_RECEIPT_PURPOSES)
    ]
    injury_timestamp = next(
        receipt["evidence_timestamp"]
        for receipt in receipts
        if receipt["purpose"] == "INJURY_REPORT"
    )
    return {
        "starting_qb_status_home": "CONFIRMED",
        "starting_qb_status_away": "CONFIRMED",
        "depth_chart_status": "CURRENT",
        "injury_evidence_timestamp": injury_timestamp,
        "lineup_status": "REFRESHED",
        "receipts": receipts,
    }


def _refreshed_context():
    context = _context()
    normalized_receipts = [
        {
            "purpose": receipt["purpose"],
            "source_provider": receipt["source_provider"],
            "source_record_id": receipt["source_record_id"],
            "evidence_timestamp": datetime.fromisoformat(
                receipt["evidence_timestamp"].replace("Z", "+00:00")
            ).astimezone(timezone.utc).isoformat(),
            "payload_sha256": receipt["payload_sha256"],
        }
        for receipt in context["receipts"]
    ]
    injury_timestamp = datetime.fromisoformat(
        context["injury_evidence_timestamp"].replace("Z", "+00:00")
    ).astimezone(timezone.utc).isoformat()
    refresh_payload = {
        field: str(context[field]).strip()
        for field in (
            "starting_qb_status_home",
            "starting_qb_status_away",
            "depth_chart_status",
            "lineup_status",
        )
    }
    refresh_payload["injury_evidence_timestamp"] = injury_timestamp
    refresh_payload["receipts"] = normalized_receipts
    context["refresh_receipt"] = {
        "purpose": "CURRENT_CONTEXT_REFRESH",
        "official_event_id": EVENT_ID,
        "source_provider": "TEST_OFFICIAL_NCAAF_SOURCE",
        "source_record_id": "context-refresh-1",
        "evidence_timestamp": REFRESH_AT.isoformat(),
        "payload_sha256": _sha(refresh_payload),
    }
    return context


def _snapshot():
    built = build_current_event_feature_snapshot(
        _event(), _evidence(), current_context=_context(), now=SNAPSHOT_AS_OF
    )
    return {
        **built,
        "ok": True,
        "code": "NCAAF_EVENT_FEATURE_SNAPSHOT_READY",
        "probability_publishable": False,
        "feature_snapshot_id": "snapshot-1",
        "created_at": SNAPSHOT_CREATED_AT.isoformat(),
    }


def _artifact_payload():
    payload = {
        "feature_names": list(FEATURES),
        "scaler_mean": [0.0] * len(FEATURES),
        "scaler_scale": [1.0] * len(FEATURES),
        "coefficients": [0.0] * len(FEATURES),
        "intercept": 0.4054651081081644,
        "split_policy": "CHRONOLOGICAL_60_20_20",
        "train_end_index": 180,
        "calibration_end_index": 240,
    }
    payload["coefficients"][0] = 0.25
    return payload


def _artifact_response(**overrides):
    payload = _artifact_payload()
    response = {
        "ok": True,
        "code": "NCAAF_CERTIFIED_MODEL_ARTIFACT_READY",
        "artifact_id": "artifact-1",
        "provider_identity": provider.PROVIDER_IDENTITY,
        "model_family": "NCAAF_LOGISTIC_V1",
        "model_artifact_version": "ncaaf-v1",
        "feature_schema_version": "NCAAF_FEATURES_V1",
        "feature_transform_version": "NCAAF_FEATURE_TRANSFORM_V1",
        "specialist_version": "wow-llp-ncaaf-trust-layer",
        "certification_id": "cert-1",
        "lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "training_dataset_hash": "a" * 64,
        "training_code_sha": "b" * 64,
        "artifact_checksum": _sha(payload),
        "artifact_format": "STANDARDIZED_LOGISTIC_JSON_V1",
        "artifact_payload": payload,
        "training_rows": 300,
        "training_seasons": [2022, 2023, 2024, 2025],
        "validation_start_date": "2025-08-01",
        "validation_end_date": "2025-12-31",
        "validation_metrics": {
            "brier": 0.22,
            "log_loss": 0.64,
            "calibration_bias": 0.01,
            "lower_bound_reliability_gap": 0.02,
        },
        "calibration_method": "EMPIRICAL_WILSON_BINS_V1",
        "calibrator_version": "cal-v1",
        "calibration_training_n": 60,
        "probability_publishable": True,
        "can_execute": False,
    }
    response.update(overrides)
    if "artifact_checksum" not in overrides:
        response["artifact_checksum"] = _sha(response["artifact_payload"])
    return response


def _calibrator_response(**overrides):
    response = {
        "ok": True,
        "calibrator_version": "cal-v1",
        "model_artifact_version": "ncaaf-v1",
        "calibration_method": "EMPIRICAL_WILSON_BINS_V1",
        "training_n": 60,
        "calibration_health_status": "PASS",
        "probability_publishable": True,
        "payload": {
            "method": "EMPIRICAL_WILSON_BINS_V1",
            "bins": [
                {
                    "raw_min": 0.0,
                    "raw_max": 0.5,
                    "raw_mean": 0.25,
                    "calibrated_probability": 0.35,
                    "wilson_lower": 0.20,
                    "wilson_upper": 0.50,
                },
                {
                    "raw_min": 0.5000001,
                    "raw_max": 1.0,
                    "raw_mean": 0.75,
                    "calibrated_probability": 0.62,
                    "wilson_lower": 0.45,
                    "wilson_upper": 0.78,
                },
            ],
        },
    }
    response.update(overrides)
    return response


class _RPC:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return SimpleNamespace(data=self._fn())


class _DB:
    def __init__(
        self,
        snapshot,
        *,
        artifact_response=None,
        artifact_error=None,
        calibrator_response=None,
    ):
        self.snapshot = snapshot
        self.artifact_response = artifact_response or _artifact_response()
        self.artifact_error = artifact_error
        self.calibrator_response = calibrator_response or _calibrator_response()
        self.calls = []

    def rpc(self, name, args):
        self.calls.append((name, args))
        if name == "wow_ncaaf_certified_model_artifact":
            def load():
                if self.artifact_error is not None:
                    raise self.artifact_error
                return self.artifact_response
            return _RPC(load)
        if name == "wow_ncaaf_latest_event_features":
            return _RPC(lambda: self.snapshot)
        if name == "wow_ncaaf_active_calibrator":
            return _RPC(lambda: self.calibrator_response)
        raise AssertionError(f"unexpected RPC {name}")


def _request(snapshot, context, *, evidence=None):
    payload = {
        "expected_source_manifest_sha256": snapshot["source_manifest"]["snapshot_sha256"],
        "current_context": context,
        # Poisoned caller features must never be scored.
        "features": {
            "feature_schema_version": "NCAAF_FEATURES_V1",
            "feature_as_of": "1999-01-01T00:00:00+00:00",
            "power_delta": 999.0,
        },
    }
    if evidence is not None:
        payload = evidence
    return SimpleNamespace(
        requester_host_identity="WOW_BETTING_ENGINE",
        candidate_family="OUTRIGHT_WINNER",
        decision_intent="BEST_SIDE",
        research_run_id="ncaaf-test-run",
        official_event_id=EVENT_ID,
        event_key=f"NCAAF:{EVENT_ID}",
        sport="NCAAF",
        league="NCAAF",
        home_team="Louisville",
        away_team="Florida State",
        event_start_time_utc=KICKOFF.isoformat(),
        latest_material_update_timestamp=None,
        sport_specific_evidence=payload,
    )


def _score(db, request):
    return bridges.score_ncaaf_team_event_request(
        request, event_api=SimpleNamespace(get_client=lambda: db)
    )


def test_bridge_scores_server_snapshot_with_static_calibration_and_holds_bounds():
    snapshot = _snapshot()
    db = _DB(snapshot)
    result = _score(db, _request(snapshot, _refreshed_context()))

    assert [name for name, _ in db.calls] == [
        "wow_ncaaf_certified_model_artifact",
        "wow_ncaaf_latest_event_features",
        "wow_ncaaf_active_calibrator",
    ]
    assert result["code"] == result["terminal_label"] == "MODEL_RESEARCH_ONLY_HOLD"
    assert result["model_version"] == "ncaaf-v1"
    assert result["model_artifact_checksum"] == _artifact_response()["artifact_checksum"]
    assert result["calibration_version"] == "cal-v1"
    assert result["calibration_training_n"] == 60
    assert result["canonical_hydration_verified"] is True
    assert result["source_manifest_sha256"] == snapshot["source_manifest"]["snapshot_sha256"]
    assert result["static_calibrated_home_probability"] == result["calibrated_probability"]
    assert result["static_calibrated_home_probability"] in {0.35, 0.62}
    assert result["static_calibration_lower_diagnostic"] in {0.20, 0.45}
    assert result["calibrated_lower_bound"] is None
    assert result["calibrated_upper_bound"] is None
    assert "NCAAF_CERTIFIED_DYNAMIC_BOUND_NOT_AVAILABLE" in result["blockers"]
    assert "NCAAF_MODEL_CANDIDATE_UNCERTIFIED" in result["blockers"]
    assert "OFFICIAL_PUBLICATION_NOT_CERTIFIED" in result["blockers"]
    assert result["model_invoked"] is True
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False
    # The poisoned caller feature map was not used; raw probability matches
    # the server snapshot's own feature row.
    assert 0.0 < result["raw_home_probability"] < 1.0
    assert result["raw_home_probability"] != pytest.approx(0.999999)


def test_bridge_rejects_caller_features_without_refreshed_server_context():
    snapshot = _snapshot()
    db = _DB(snapshot)
    request = _request(
        snapshot,
        None,
        evidence={
            "expected_source_manifest_sha256": snapshot["source_manifest"]["snapshot_sha256"],
            "features": {"power_delta": 999.0},
        },
    )
    with pytest.raises(HTTPException) as caught:
        _score(db, request)
    detail = caught.value.detail
    assert caught.value.status_code == 422
    assert detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "NCAAF_CURRENT_EVENT_CONTEXT_REFRESH_REQUIRED" in detail["blockers"]
    assert detail["model_invoked"] is False
    assert [name for name, _ in db.calls] == ["wow_ncaaf_certified_model_artifact"]


def test_bridge_preserves_typed_registry_unavailable_failure():
    snapshot = _snapshot()
    db = _DB(snapshot, artifact_error=RuntimeError("database down"))
    with pytest.raises(HTTPException) as caught:
        _score(db, _request(snapshot, _refreshed_context()))
    detail = caught.value.detail
    assert caught.value.status_code == 503
    assert detail["code"] == "MODEL_SCORER_FAILED"
    assert "NCAAF_MODEL_REGISTRY_UNAVAILABLE" in detail["blockers"]
    assert detail["model_invoked"] is False
    assert detail["can_execute"] is False


def test_bridge_preserves_typed_non_publishable_artifact_failure():
    snapshot = _snapshot()
    db = _DB(snapshot, artifact_response=_artifact_response(probability_publishable=False))
    with pytest.raises(HTTPException) as caught:
        _score(db, _request(snapshot, _refreshed_context()))
    detail = caught.value.detail
    assert caught.value.status_code == 409
    assert detail["code"] == "MODEL_UNAVAILABLE"
    assert "NCAAF_ARTIFACT_NOT_PUBLISHABLE" in detail["blockers"]
    assert detail["model_invoked"] is False
    assert detail["can_execute"] is False


def test_bridge_preserves_typed_calibrator_unavailable_failure():
    snapshot = _snapshot()
    db = _DB(
        snapshot,
        calibrator_response={
            "ok": False,
            "code": "NCAAF_CERTIFIED_CALIBRATOR_NOT_FOUND",
            "probability_publishable": False,
            "can_execute": False,
        },
    )
    with pytest.raises(HTTPException) as caught:
        _score(db, _request(snapshot, _refreshed_context()))
    detail = caught.value.detail
    assert caught.value.status_code == 409
    assert detail["code"] == "MODEL_UNAVAILABLE"
    assert "NCAAF_CERTIFIED_CALIBRATOR_NOT_FOUND" in detail["blockers"]
    assert detail["model_invoked"] is False
    assert detail["can_execute"] is False
