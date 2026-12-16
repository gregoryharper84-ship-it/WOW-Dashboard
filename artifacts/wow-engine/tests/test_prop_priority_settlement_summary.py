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


def test_held_sample_includes_roster_codes_without_player_name():
    row = {
        "route": "NFL:ANYTIME_TD", "status": "HELD", "player": "Secret Name",
        "roster_blocker": "NFL_WEEKLY_ROSTER_PLAYER_ABSENT", "roster_status": "ACT",
    }
    summary = settlement_held_summary({"results": [row]})
    sample, = summary["held_samples"]
    assert sample["roster_blocker"] == row["roster_blocker"]
    assert sample["roster_status"] == row["roster_status"]
    assert "Secret Name" not in json.dumps(summary)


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


class _StatementTimeout(Exception):
    """Stand-in for postgrest APIError: carries the SQLSTATE on ``.code``."""

    def __init__(self, code):
        super().__init__("canceling statement due to statement timeout")
        self.code = code


def _raise_through_db_call(code):
    def run(req, db):
        settlement_runtime._db_call(
            "wow_predictions.select_exact_route_forward_settlement_candidates",
            lambda: (_ for _ in ()).throw(_StatementTimeout(code)),
        )
    return run


def test_db_call_failure_keeps_message_and_carries_typed_fields():
    try:
        _raise_through_db_call("57014")(None, None)
    except RuntimeError as exc:
        assert isinstance(exc, settlement_runtime.SettlementPersistenceError)
        assert str(exc) == "wow_predictions.select_exact_route_forward_settlement_candidates:_StatementTimeout"
        assert exc.boundary == "wow_predictions.select_exact_route_forward_settlement_candidates"
        assert exc.error_type == "_StatementTimeout" and exc.error_code == "57014"
    else:
        raise AssertionError("expected a persistence failure")


def test_persistence_failure_returns_typed_503_and_logs_one_line(monkeypatch, caplog):
    monkeypatch.setattr(settlement_runtime, "run_exact_route_settlement", _raise_through_db_call("57014"))
    monkeypatch.setattr(runtime, "scout_route_auth_dependency", lambda dep: Depends(lambda: None))
    app = FastAPI()
    runtime.install_priority_prop_lifecycle_runtime(app, auth_dependency=lambda: None, db_client_fn=lambda: None)
    with caplog.at_level(logging.WARNING, logger="wow.v17.prop_priority_lifecycle_runtime"):
        response = TestClient(app).post("/v17/prop-priority-settlement-run",
                                        json={"routes": ["NFL:ANYTIME_TD"], "limit": 4})
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "SETTLEMENT_PERSISTENCE_FAILED"
    assert body["boundary"] == "wow_predictions.select_exact_route_forward_settlement_candidates"
    assert body["error_type"] == "_StatementTimeout" and body["error_code"] == "57014"
    assert body["can_execute"] is False
    assert body["automatic_certification"] is False and body["automatic_promotion"] is False
    assert "settled_or_voided" not in body and "held" not in body
    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith(runtime.SETTLEMENT_FAILURE_LOG_PREFIX)]
    assert len(lines) == 1 and "\n" not in lines[0]
    assert json.loads(lines[0].split(" ", 1)[1]) == body


def test_untrusted_error_code_is_dropped(monkeypatch):
    monkeypatch.setattr(settlement_runtime, "run_exact_route_settlement",
                        _raise_through_db_call("57014'; drop table x; --"))
    monkeypatch.setattr(runtime, "scout_route_auth_dependency", lambda dep: Depends(lambda: None))
    app = FastAPI()
    runtime.install_priority_prop_lifecycle_runtime(app, auth_dependency=lambda: None, db_client_fn=lambda: None)
    response = TestClient(app).post("/v17/prop-priority-settlement-run",
                                    json={"routes": ["NFL:ANYTIME_TD"], "limit": 4})
    assert response.status_code == 503 and response.json()["error_code"] is None


def test_other_errors_are_not_reported_as_persistence_failures(monkeypatch):
    def run(req, db):
        raise RuntimeError("OFFICIAL_SOURCE_HTTP_500")
    monkeypatch.setattr(settlement_runtime, "run_exact_route_settlement", run)
    monkeypatch.setattr(runtime, "scout_route_auth_dependency", lambda dep: Depends(lambda: None))
    app = FastAPI()
    runtime.install_priority_prop_lifecycle_runtime(app, auth_dependency=lambda: None, db_client_fn=lambda: None)
    response = TestClient(app, raise_server_exceptions=False).post(
        "/v17/prop-priority-settlement-run", json={"routes": ["NFL:ANYTIME_TD"], "limit": 4})
    assert response.status_code == 500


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


class _FailingQuery:
    """Minimal wow_predictions query stub whose execute() raises ``exc``."""

    def __init__(self, exc):
        self._exc = exc

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        raise self._exc


class _FailingDb:
    def __init__(self, exc):
        self._exc = exc

    def table(self, _name):
        return _FailingQuery(self._exc)


def test_scope_guard_keyset_read_failure_carries_its_boundary():
    import v17.prop_exact_route_settlement_scope_guard as guard
    from datetime import datetime, timezone
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    try:
        guard._eligible_forward_predictions(_FailingDb(_StatementTimeout("57014")),
                                            requested_routes={("NFL", "ANYTIME_TD")}, now=now)
    except settlement_runtime.SettlementPersistenceError as exc:
        assert exc.boundary == guard.CANDIDATE_READ_BOUNDARY
        assert exc.error_type == "_StatementTimeout" and exc.error_code == "57014"
    else:
        raise AssertionError("expected a persistence failure")


def test_scope_guard_cursor_integrity_error_is_not_a_persistence_failure():
    import v17.prop_exact_route_settlement_scope_guard as guard
    from datetime import datetime, timezone
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    try:
        guard._eligible_forward_predictions(_FailingDb(ValueError("PREDICTION_KEYSET_CURSOR_STALLED")),
                                            requested_routes={("NFL", "ANYTIME_TD")}, now=now)
    except settlement_runtime.SettlementPersistenceError:
        raise AssertionError("cursor integrity must not be reported as persistence")
    except ValueError as exc:
        assert str(exc) == "PREDICTION_KEYSET_CURSOR_STALLED"
    else:
        raise AssertionError("expected the cursor error")
