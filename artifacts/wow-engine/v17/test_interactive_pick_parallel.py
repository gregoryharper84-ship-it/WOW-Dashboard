from __future__ import annotations

import threading
import time
from contextlib import contextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v17.interactive_pick_parallel as subject
from pick_request_runtime_core import PickRequestBatch


def _row(key: str) -> dict:
    return {
        "row_key": key,
        "event_id": "evt-1",
        "event_start_time": "2026-09-22T00:00:00+00:00",
        "sport": "NFL",
        "league": "NFL",
        "player": f"Player {key}",
        "stat_type": "RECEIVING_YARDS",
        "line": 50.5,
        "direction": "MORE",
        "source_type": "NORMALIZED",
    }


def test_compact_rows_score_concurrently_preserve_order_and_reapply_portfolio(monkeypatch):
    monkeypatch.setenv("WOW_INTERACTIVE_PROP_SCORE_WORKERS", "2")
    monkeypatch.setattr(subject, "prehydrate_batch", lambda batch, market_api: batch)
    monkeypatch.setattr(subject, "enforce_top10_completion", lambda response, rows: response)
    stage_calls = []
    labels = {}

    @contextmanager
    def timer(stage):
        stage_calls.append(stage)
        yield

    monkeypatch.setattr(subject, "stage_timer", timer)
    monkeypatch.setattr(subject, "annotate_request", lambda **kwargs: labels.update(kwargs))
    monkeypatch.setattr(subject.pick_runtime, "_canonical_stat", lambda sport, stat: stat)
    monkeypatch.setattr(
        subject.pick_runtime,
        "_portfolio_leg",
        lambda row_key, row, stat, result: {"row_key": row_key, "event_id": row.event_id},
    )
    portfolio_calls = []

    def portfolio(request_id, scored_legs):
        portfolio_calls.append((request_id, [leg[0]["row_key"] for leg in scored_legs]))
        for _leg, outcome in scored_legs:
            outcome["portfolio_governance"] = {"status": "PASS", "can_execute": False}

    monkeypatch.setattr(subject.pick_runtime, "_apply_portfolio_governance", portfolio)
    monkeypatch.setattr(subject.pick_runtime, "_telemetry", lambda outcomes: {"model_completed": len(outcomes)})
    monkeypatch.setattr(
        subject.pick_runtime,
        "_specialist_utilization_summary",
        lambda outcomes: {"rows_audited": len(outcomes), "can_execute": False},
    )
    monkeypatch.setattr(subject.pick_runtime, "_compact_pick_outcome", lambda outcome: dict(outcome))

    lock = threading.Lock()
    active = 0
    max_active = 0
    calls = []
    app = FastAPI()

    @app.post("/score-pick-request", operation_id="scoreWowPickRequest")
    def canonical(batch: PickRequestBatch):
        nonlocal active, max_active
        row = batch.rows[0]
        with lock:
            active += 1
            max_active = max(max_active, active)
            calls.append(row.row_key)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {
            "rows": [
                {
                    "row_key": row.row_key,
                    "terminal_status": "COMPLETED",
                    "result": {"prediction": {"prediction_id": f"p-{row.row_key}"}},
                    "rank_eligible": True,
                    "probability_publishable": True,
                    "pick_rejected": False,
                    "infrastructure_blocked": False,
                    "can_execute": False,
                }
            ],
            "can_execute": False,
        }

    assert subject.install_interactive_pick_parallel_wrapper(app, market_api=object()) is True
    client = TestClient(app)
    response = client.post(
        "/score-pick-request",
        json={"request_id": "parallel", "response_mode": "COMPACT", "rows": [_row("a"), _row("b"), _row("c")]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["can_execute"] is False
    assert body["reconciliation_pass"] is True
    assert body["rows_completed"] == 3
    assert [row["row_key"] for row in body["rows"]] == ["a", "b", "c"]
    assert max_active >= 2
    assert sorted(calls) == ["a", "b", "c"]
    assert portfolio_calls == [("parallel", ["a", "b", "c"])]
    assert body["interactive_parallelism"]["workers"] == 2
    assert stage_calls == ["hydration", "fitted_scoring", "reconciliation"]
    assert labels == {"sport": "NFL", "row_count": 3, "batch_size": 3}


def test_compact_multirow_one_worker_prehydrates_before_serial_scoring(monkeypatch):
    monkeypatch.setenv("WOW_INTERACTIVE_PROP_SCORE_WORKERS", "1")
    prepared_calls = []
    app = FastAPI()
    calls = []

    def prehydrate(batch, market_api):
        prepared_calls.append([row.row_key for row in batch.rows])
        return batch

    monkeypatch.setattr(subject, "prehydrate_batch", prehydrate)

    @app.post("/score-pick-request", operation_id="scoreWowPickRequest")
    def canonical(batch: PickRequestBatch):
        calls.append([row.row_key for row in batch.rows])
        return {"rows": [], "can_execute": False}

    assert subject.install_interactive_pick_parallel_wrapper(app, market_api=object()) is True
    client = TestClient(app)
    response = client.post(
        "/score-pick-request",
        json={"request_id": "serial-compact", "response_mode": "COMPACT", "rows": [_row("a"), _row("b")]},
    )
    assert response.status_code == 200
    assert response.json()["can_execute"] is False
    assert prepared_calls == [["a", "b"]]
    assert calls == [["a", "b"]]


def test_full_mode_keeps_canonical_serial_boundary(monkeypatch):
    monkeypatch.setenv("WOW_INTERACTIVE_PROP_SCORE_WORKERS", "2")
    monkeypatch.setattr(subject, "prehydrate_batch", lambda batch, market_api: (_ for _ in ()).throw(AssertionError("must not prehydrate here")))
    app = FastAPI()
    calls = []

    @app.post("/score-pick-request", operation_id="scoreWowPickRequest")
    def canonical(batch: PickRequestBatch):
        calls.append(len(batch.rows))
        return {"rows": [], "can_execute": False}

    assert subject.install_interactive_pick_parallel_wrapper(app, market_api=object()) is True
    client = TestClient(app)
    response = client.post(
        "/score-pick-request",
        json={"request_id": "full", "response_mode": "FULL", "rows": [_row("a"), _row("b")]},
    )
    assert response.status_code == 200
    assert response.json()["can_execute"] is False
    assert calls == [2]


def test_parallel_summary_line_carries_held_row_codes(monkeypatch, caplog):
    # Drives a real held row through _unexpected_row_failure/_terminal and the
    # real _merge_compact_response, so the codes= field is proven against the
    # shape pick_runtime actually produces rather than a hand-built row.
    import logging

    monkeypatch.setenv("WOW_INTERACTIVE_PROP_SCORE_WORKERS", "2")
    monkeypatch.setattr(subject, "prehydrate_batch", lambda batch, market_api: batch)
    monkeypatch.setattr(subject, "annotate_request", lambda **kwargs: None)
    monkeypatch.setattr(subject, "enforce_top10_completion", lambda response, rows: response)
    monkeypatch.setattr(
        subject.pick_runtime, "_apply_portfolio_governance",
        lambda request_id, scored_legs: None,
    )
    app = FastAPI()

    @app.post("/score-pick-request")
    def canonical(batch: PickRequestBatch):
        # No row comes back, so _extract_single_outcome hands this row to
        # _unexpected_row_failure, which terminates it through _terminal.
        return {"rows": [], "can_execute": False}

    assert subject.install_interactive_pick_parallel_wrapper(app, market_api=object()) is True
    caplog.set_level(logging.WARNING, logger="wow.v17.interactive.parallel")
    body = TestClient(app).post(
        "/score-pick-request",
        json={"request_id": "codes", "response_mode": "COMPACT",
              "rows": [_row("a"), _row("b")]},
    ).json()

    assert body["rows_held"] == 2
    assert {row["code"] for row in body["rows"]} == {"ROW_SCORING_UNAVAILABLE"}
    assert all(row["terminal_status"] == "HELD" for row in body["rows"])
    messages = [r.getMessage() for r in caplog.records
                if "WOW_V17_INTERACTIVE_SCORING" in r.getMessage()]
    assert messages, "the summary line must be emitted"
    assert "codes=ROW_SCORING_UNAVAILABLE" in messages[-1]
    assert "held=2" in messages[-1]
    assert "can_execute=false" in messages[-1]

def test_held_row_codes_ignores_completed_rows():
    merged = {"rows": [
        {"terminal_status": "HELD", "code": "ROW_SCORING_UNAVAILABLE"},
        {"terminal_status": "COMPLETED", "code": "GOVERNED_PROBABILITY_PUBLISHED"},
        {"terminal_status": "HELD"},
    ]}
    assert subject._held_row_codes(merged) == ["ROW_SCORING_UNAVAILABLE"]


def _parallel_app(monkeypatch, endpoint):
    monkeypatch.setenv("WOW_INTERACTIVE_PROP_SCORE_WORKERS", "2")
    monkeypatch.setattr(subject, "prehydrate_batch", lambda batch, market_api: batch)
    monkeypatch.setattr(subject, "annotate_request", lambda **kwargs: None)
    monkeypatch.setattr(subject, "enforce_top10_completion", lambda response, rows: response)
    monkeypatch.setattr(
        subject.pick_runtime, "_apply_portfolio_governance",
        lambda request_id, scored_legs: None,
    )
    app = FastAPI()
    app.post("/score-pick-request")(endpoint)
    assert subject.install_interactive_pick_parallel_wrapper(app, market_api=object()) is True
    return TestClient(app)


def _post_compact(client):
    return client.post(
        "/score-pick-request",
        json={"request_id": "split", "response_mode": "COMPACT",
              "rows": [_row("a"), _row("b")]},
    )


def test_endpoint_failure_still_terminates_the_row(monkeypatch):
    def endpoint(batch: PickRequestBatch):
        return {"rows": [{"row_key": batch.rows[0].row_key, "terminal_status": "COMPLETED"}],
                "can_execute": False}

    client = _parallel_app(monkeypatch, endpoint)
    monkeypatch.setattr(
        subject, "_invoke_captured_endpoint",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("upstream blew up")),
    )
    body = _post_compact(client).json()
    assert body["rows_held"] == 2
    assert {row["code"] for row in body["rows"]} == {"ROW_SCORING_UNAVAILABLE"}
    assert body["can_execute"] is False


def test_extraction_defect_fails_the_request(monkeypatch):
    def endpoint(batch: PickRequestBatch):
        return {"rows": [{"row_key": batch.rows[0].row_key}], "can_execute": False}

    client = _parallel_app(monkeypatch, endpoint)
    monkeypatch.setattr(
        subject, "_extract_single_outcome",
        lambda *_a, **_k: (_ for _ in ()).throw(KeyError("rows")),
    )
    resp = _post_compact(client)
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert detail["code"] == "TEAM_EVENT_CONSTRUCTION_FAULT"
    assert detail["error_type"] == "KeyError"
    assert detail["can_execute"] is False
    assert "ROW_SCORING_UNAVAILABLE" not in resp.text


def test_compact_merge_defect_fails_the_request(monkeypatch):
    def endpoint(batch: PickRequestBatch):
        return {"rows": [{"row_key": batch.rows[0].row_key, "terminal_status": "HELD"}],
                "can_execute": False}

    client = _parallel_app(monkeypatch, endpoint)
    monkeypatch.setattr(
        subject, "_merge_compact_response",
        lambda *_a, **_k: (_ for _ in ()).throw(TypeError("merge shape invalid")),
    )
    resp = _post_compact(client)
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert detail["code"] == "TEAM_EVENT_CONSTRUCTION_FAULT"
    assert detail["error_type"] == "TypeError"
    assert detail["can_execute"] is False
