"""MLB 1IP fitted scores must persist a non-publishable immutable receipt."""
from types import SimpleNamespace

import mlb_1ip_ingress_runtime as ingress
from mlb_1ip_artifact_pipeline import TrainingRow
from mlb_1ip_empirical_pmf import (
    CALIBRATOR_VERSION,
    FEATURE_TRANSFORM_VERSION,
    fit_empirical_pmf,
)


VALIDATED_LINES = [11.5, 13.5, 15.5, 17.5, 19.5, 21.5]


class _Decision:
    terminal_label = "MODEL_QUALIFIED_HOLD"
    pick_rejected = False
    verdict_class = "MODEL_SUPPORTED_HOLD"
    infrastructure_blocked = False
    terminal_cause = "MODEL_SUPPORTED"
    concurrent_infrastructure_blockers = ()


class _Table:
    def __init__(self):
        self.payload = None

    def upsert(self, payload, on_conflict=None):
        self.payload = payload
        self.on_conflict = on_conflict
        return self

    def execute(self):
        return SimpleNamespace(data=[self.payload or {"queue_id": "queue-1"}])


class _Client:
    def __init__(self):
        self.tables = {}

    def table(self, name):
        table = self.tables.setdefault(name, _Table())
        return table


def _artifact():
    rows = []
    rows.extend(TrainingRow(bf=3, pitches=12 + i % 4) for i in range(450))
    rows.extend(TrainingRow(bf=4, pitches=16 + i % 5) for i in range(400))
    rows.extend(TrainingRow(bf=5, pitches=21 + i % 6) for i in range(300))
    payload = fit_empirical_pmf(rows)
    return {
        "ok": True,
        "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY",
        "model_family": payload["model_family"],
        "model_artifact_version": "MLB_1IP_TEST_ARTIFACT_V1",
        "artifact_checksum": payload["artifact_checksum"],
        "certification_id": "PROP-CERT-TEST-MLB-1IP",
        "artifact_payload": payload,
        "supported_line_min": 11.5,
        "supported_line_max": 21.5,
        "feature_schema_version": "PROP_FEATURES_V1",
        "feature_transform_version": FEATURE_TRANSFORM_VERSION,
        "calibrator_version": CALIBRATOR_VERSION,
        "specialist_version": "wow.mlb-first-inning-pitch-count-expert@1",
        "lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "training_dataset_hash": "training-dataset-hash",
        "training_code_sha": "training-code-sha",
        "training_rows": payload["training_rows"],
        "validation_metrics": {"validated_lines": VALIDATED_LINES},
        "probability_publishable": False,
        "can_execute": False,
    }


class _MarketAPI:
    def __init__(self):
        client = _Client()
        persisted = []

        def persist(row):
            persisted.append(row)
            return {
                "prediction_id": "11111111-1111-5111-8111-111111111111",
                "probability_publishable": False,
                "can_execute": False,
                "source_snapshot_id": row.source_snapshot_id,
            }

        self.client = client
        self.persisted = persisted
        self.prod = SimpleNamespace(get_client=lambda: client, base_api=SimpleNamespace(_persist_fn=persist))
        self._artifact = _artifact()

    def _prop_route_artifact(self, sport, stat):
        return dict(self._artifact)


def _row():
    return SimpleNamespace(
        event_id="777",
        event_start_time="2099-09-01T20:00:00+00:00",
        player="Test Pitcher",
        line=15.5,
        direction="MORE",
        source_type="NORMALIZED",
        platform=None,
        money_lane_status="PAYOUT_UNRESOLVED",
        evidence=SimpleNamespace(
            captured_at="2099-08-31T12:00:00+00:00",
            game_log=[],
            box_score_log=[],
            role_status={"status": "CONFIRMED", "role": "STARTING_PITCHER"},
            role_timestamp="2099-08-31T12:00:00+00:00",
            opportunity_ledger={"status": "PASS"},
            source_timestamps={"caller": "2099-08-31T12:00:00+00:00"},
            evidence_version="PROP_EVIDENCE_V1",
            rate_provenance="CALLER_SUPPLIED_1IP_V1",
            opponent_context=None,
            lineup_evidence={
                "starter_name": "Test Pitcher",
                "starter_name_at_capture": "Test Pitcher",
                "starter_status": "CONFIRMED",
                "official_lineup_status": "CONFIRMED",
                "projected_top_four": [
                    {"player": "A", "handedness": "R", "p_pa_vs_pitcher_profile": 4.0},
                    {"player": "B", "handedness": "L", "p_pa_vs_pitcher_profile": 4.1},
                    {"player": "C", "handedness": "R", "p_pa_vs_pitcher_profile": 4.2},
                    {"player": "D", "handedness": "L", "p_pa_vs_pitcher_profile": 4.3},
                ],
                "failure_path_prior": {"status": "RESOLVED_FROM_OFFICIAL_PRIOR_STARTS"},
            },
        ),
    )


def _terminal(row_key, status, code, *, detail=None, acquisition=None, **kwargs):
    return {
        "row_key": row_key,
        "terminal_status": status,
        "code": code,
        "terminal_label": (detail or {}).get("terminal_label", "MODEL_UNAVAILABLE"),
        "detail": detail or {},
        "acquisition": acquisition or {},
        "probability_publishable": False,
        "can_execute": False,
    }


def test_completed_1ip_score_persists_non_publishable_prediction_receipt():
    market_api = _MarketAPI()
    out = ingress.score_mlb_1ip_ingress(
        row=_row(),
        row_key="r-persist",
        market_api=market_api,
        request_id="req-persist",
        run_research=lambda **kwargs: (True, {"stages": []}),
        terminal=_terminal,
        reduce_terminal=lambda **kwargs: _Decision(),
    )
    assert out["model_evaluated"] is True
    assert out["probability_publishable"] is False
    assert out["can_execute"] is False
    assert out["result"]["probability_publishable"] is False
    prediction_id = out.get("prediction_id") or (out.get("result") or {}).get("prediction", {}).get("prediction_id")
    assert prediction_id
    assert market_api.persisted
    persisted = market_api.persisted[0]
    assert persisted.probability_publishable is False
    assert persisted.calibration_status == "MLB_1IP_EMPIRICAL_TEMPORAL_CAL_V1"
    assert persisted.model_artifact_lifecycle_state == "PROSPECTIVE_CERTIFIED"
    assert "wow_prop_evidence_snapshots" in market_api.client.tables


def test_incomplete_1ip_provenance_holds_without_a_receipt():
    market_api = _MarketAPI()
    market_api._artifact.pop("training_dataset_hash")
    out = ingress.score_mlb_1ip_ingress(
        row=_row(),
        row_key="r-provenance",
        market_api=market_api,
        request_id="req-provenance",
        run_research=lambda **kwargs: (True, {"stages": []}),
        terminal=_terminal,
        reduce_terminal=lambda **kwargs: _Decision(),
    )
    assert out["terminal_status"] == "HELD"
    assert out["code"] == "MLB_1IP_PREDICTION_PROVENANCE_INCOMPLETE"
    assert out["detail"]["model_evaluated"] is True
    assert out.get("prediction_id") is None
    assert market_api.persisted == []
    assert out["can_execute"] is False
