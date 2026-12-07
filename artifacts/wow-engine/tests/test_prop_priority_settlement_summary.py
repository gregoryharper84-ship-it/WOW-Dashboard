"""Priority settlement held-reason summary (#487): observability only."""
from __future__ import annotations

import json
import logging

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import v17.prop_exact_route_settlement as settlement_runtime
import v17.prop_priority_lifecycle_runtime as runtime
from v17.prop_priority_lifecycle_runtime import SETTLEMENT_SUMMARY_LOG_PREFIX, settlement_held_summary

RESULT = {
    "held": 3, "settled_or_voided": 1, "pending_predictions_considered": 4,
    "results": [
        {"prediction_id": "p1", "route": "NFL:RECEIVING_YARDS", "status": "SETTLED", "player": "Secret Name"},
        {"prediction_id": "p2", "route": "NFL:RECEIVING_YARDS", "status": "OFFICIAL_EVENT_ID_MISMATCH",
         "blocker": "NFL_PROVIDER_EVENT_ID_NOT_EXACTLY_RESOLVED", "match_n": 0, "player": "Secret Name"},
        {"prediction_id": "p3", "route": "NFL:ANYTIME_TD", "status": "OFFICIAL_SOURCE_UNAVAILABLE",
         "blocker": "NFL_EVENT_STATUS_SOURCE_UNAVAILABLE", "error_type": "RuntimeError"},
        {"prediction_id": "p4", "route": "NFL:ANYTIME_TD", "status": "OFFICIAL_SOURCE_UNAVAILABLE",
         "blocker": "NFL_EVENT_STATUS_SOURCE_UNAVAILABLE", "error_type": "RuntimeError"},
        "not-a-row",
    ],
}


def test_summary_counts_route_status_blocker_and_samples_only_typed_fields():
    out = settlement_held_summary(RESULT)
    assert out["by_route_status_blocker"] == {
        "NFL:ANYTIME_TD|OFFICIAL_SOURCE_UNAVAILABLE|NFL_EVENT_STATUS_SOURCE_UNAVAILABLE": 2,
        "NFL:RECEIVING_YARDS|OFFICIAL_EVENT_ID_MISMATCH|NFL_PROVIDER_EVENT_ID_NOT_EXACTLY_RESOLVED": 1,
        "NFL:RECEIVING_YARDS|SETTLED|": 1,
        "ROW_NOT_OBJECT": 1,
    }
    assert [s["prediction_id"] for s in out["held_samples"]] == ["p2", "p3", "p4"]
    assert out["held_samples"][0]["match_n"] == 0
    assert "Secret Name" not in json.dumps(out)
    assert len(settlement_held_summary(RESULT, sample_limit=1)["held_samples"]) == 1


def test_endpoint_logs_summary_and_keeps_settlement_response(monkeypatch, caplog):
    monkeypatch.setattr(settlement_runtime, "run_exact_route_settlement",
                        lambda req, db: json.loads(json.dumps(RESULT)))
    monkeypatch.setattr(runtime, "scout_route_auth_dependency", lambda dep: Depends(lambda: None))
    app = FastAPI()
    runtime.install_priority_prop_lifecycle_runtime(app, auth_dependency=lambda: None, db_client_fn=lambda: None)
    with caplog.at_level(logging.WARNING, logger="wow.v17.prop_priority_lifecycle_runtime"):
        body = TestClient(app).post("/v17/prop-priority-settlement-run",
                                    json={"routes": ["NFL:ANYTIME_TD"], "limit": 4}).json()
    assert body["held"] == 3 and body["settled_or_voided"] == 1 and body["can_execute"] is False
    assert body["automatic_certification"] is False and body["automatic_promotion"] is False
    assert body["held_by_status"]["NFL:RECEIVING_YARDS|SETTLED|"] == 1
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith(SETTLEMENT_SUMMARY_LOG_PREFIX)]
    assert len(lines) == 1 and "Secret Name" not in lines[0] and "\n" not in lines[0]
    logged = json.loads(lines[0].split(" ", 1)[1])
    assert logged["held"] == 3 and logged["can_execute"] is False


def test_summary_failure_never_changes_the_response(monkeypatch):
    monkeypatch.setattr(settlement_runtime, "run_exact_route_settlement",
                        lambda req, db: json.loads(json.dumps(RESULT)))
    monkeypatch.setattr(runtime, "scout_route_auth_dependency", lambda dep: Depends(lambda: None))

    def boom(_result, **_kw):
        raise RuntimeError("summary bug")
    monkeypatch.setattr(runtime, "settlement_held_summary", boom)
    app = FastAPI()
    runtime.install_priority_prop_lifecycle_runtime(app, auth_dependency=lambda: None, db_client_fn=lambda: None)
    body = TestClient(app).post("/v17/prop-priority-settlement-run",
                                json={"routes": ["NFL:ANYTIME_TD"], "limit": 4}).json()
    assert body["held"] == 3 and "held_by_status" not in body
