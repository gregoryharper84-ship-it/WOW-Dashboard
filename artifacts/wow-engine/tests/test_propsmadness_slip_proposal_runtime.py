from v17.propsmadness_slip_proposal_runtime import _scored_directions


def test_only_completed_certified_direction_rows_are_considered():
    row = {
        "lane": "PROPS", "row_status": "COMPLETED",
        "detail": {
            "identity": {"event_id":"e1","sport":"NBA","player":"P","stat_type":"POINTS","line":20.5,"period":"FULL_GAME","event_start_time":"2030-01-01T00:00:00Z"},
            "result": {"outcomes": [{
                "status":"COMPLETED","direction":"MORE","prediction_id":"p1",
                "payload": {
                    "can_execute":False,"probability_publishable":True,"pick_rejected":False,
                    "probability_qualification":{"model_evaluated":True,"rank_eligible":True,"pick_rejected":False},
                    "backend_traversal":{"supabase_evidence":"PASS","governed_model":"PASS","controlling_specialist":"PASS","exact_route_artifact":"PASS","prediction_ledger_write":"PASS"},
                    "evidence":{"ok":True,"hydration_status":"PASS"},
                    "model_evidence":{"calibrated_probability":0.72,"calibrated_probability_lower_bound":0.64},
                    "prediction":{"prediction_id":"p1","model_timestamp":"2026-12-20T10:00:00Z"},
                },
            }]},
        },
    }
    assert len(_scored_directions(row)) == 1
    row["detail"]["result"]["outcomes"][0]["payload"]["probability_publishable"] = False
    assert _scored_directions(row) == []


def test_wrong_lane_and_nonterminal_rows_are_held():
    assert _scored_directions({"lane":"MONEYLINE","row_status":"COMPLETED","detail":{}}) == []
    assert _scored_directions({"lane":"PROPS","row_status":"HELD","detail":{}}) == []


def test_invalid_daily_run_identity_is_rejected_before_database_access():
    from v17.propsmadness_slip_proposal_runtime import build_proposals_from_daily_run
    result = build_proposals_from_daily_run(None, run_id="../unsafe")
    assert result["status"] == "HELD"
    assert result["held"][0]["reason"] == "RUN_ID_INVALID"


def test_malformed_nested_daily_evidence_fails_closed():
    from v17.propsmadness_slip_proposal_runtime import _scored_directions

    malformed_rows = [
        {"lane": "PROPS", "row_status": "COMPLETED", "detail": {"identity": "bad", "result": {}}},
        {"lane": "PROPS", "row_status": "COMPLETED", "detail": {"identity": {}, "result": "bad"}},
        {"lane": "PROPS", "row_status": "COMPLETED", "detail": {"identity": {}, "result": {"outcomes": [None, "bad"]}}},
        {"lane": "PROPS", "row_status": "COMPLETED", "detail": None},
    ]
    for row in malformed_rows:
        assert _scored_directions(row) == []


def test_malformed_daily_detail_row_returns_controlled_hold(monkeypatch):
    import v17.propsmadness_slip_proposal_runtime as runtime

    monkeypatch.setattr(runtime, "read_row_detail_page", lambda *a, **k: {
        "run_id": "run-1", "status": "OK", "terminal": True,
        "can_execute": False, "rows": [None], "next_offset": None,
    })
    result = runtime.build_proposals_from_daily_run(object(), run_id="run-1")
    assert result["status"] == "HELD"
    assert result["held"][0]["reason"] == "DAILY_DETAIL_IDENTITY_OR_GAP"
    assert result["can_execute"] is False


def test_invalid_multirun_values_are_rejected_before_deduplication():
    from v17.propsmadness_slip_proposal_runtime import build_proposals_from_daily_runs

    result = build_proposals_from_daily_runs(None, run_ids=[["not-a-run-id"]])
    assert result["status"] == "HELD"
    assert result["held"][0]["reason"] == "DAILY_RUN_SET_INVALID"
    assert result["can_execute"] is False


def test_malformed_receipt_row_is_held_without_crashing(monkeypatch):
    import v17.propsmadness_slip_proposal_runtime as runtime

    candidate = {
        "prediction_id": "pred-1", "event_id": "event-1", "sport": "NBA",
        "player": "Player", "stat_type": "POINTS", "line": 20.5,
        "direction": "MORE", "model_probability": 0.7,
        "calibrated_probability": 0.7, "calibrated_lower_bound": 0.6,
        "period": "FULL_GAME", "event_start_time": "2099-01-01T00:00:00Z",
    }
    detail = {
        "run_id": "run-1", "row_index": 0, "identity": {},
        "lane": "PROPS", "row_status": "COMPLETED",
        "detail": {"identity": {}, "lane": "PROPS", "row_status": "COMPLETED"},
    }
    monkeypatch.setattr(runtime, "read_row_detail_page", lambda *a, **k: {
        "run_id": "run-1", "status": "OK", "terminal": True,
        "can_execute": False, "rows": [detail], "next_offset": None,
    })
    monkeypatch.setattr(runtime, "_scored_directions", lambda _row: [candidate])
    monkeypatch.setattr(runtime, "lookup_prediction_receipts", lambda *a, **k: {
        "reconciliation_pass": True, "rows": [None],
    })
    result = runtime.build_proposals_from_daily_run(object(), run_id="run-1")
    assert result["status"] == "HELD"
    assert any("RECEIPT_ROW_INVALID" in item.get("reasons", []) for item in result["held"])
    assert result["can_execute"] is False
