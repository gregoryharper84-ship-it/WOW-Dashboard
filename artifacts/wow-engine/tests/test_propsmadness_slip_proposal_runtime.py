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


def _install_valid_proposal_boundaries(monkeypatch, lookup_row, *, event_start="2099-01-01T00:00:00Z"):
    import v17.propsmadness_slip_proposal_runtime as runtime

    candidate = {
        "prediction_id": "pred-valid", "event_id": "event-valid", "sport": "NBA",
        "player": "Player", "stat_type": "POINTS", "line": 20.5,
        "direction": "MORE", "model_probability": 0.7,
        "calibrated_probability": 0.7, "calibrated_lower_bound": 0.6,
        "period": "FULL_GAME", "event_start_time": event_start,
    }
    detail = {
        "run_id": "run-valid", "row_index": 0, "identity": {},
        "lane": "PROPS", "row_status": "COMPLETED",
        "detail": {"identity": {}, "lane": "PROPS", "row_status": "COMPLETED"},
    }
    monkeypatch.setattr(runtime, "read_row_detail_page", lambda *a, **k: {
        "run_id": "run-valid", "status": "OK", "terminal": True,
        "can_execute": False, "rows": [detail], "next_offset": None,
    })
    monkeypatch.setattr(runtime, "_scored_directions", lambda _row: [candidate])
    monkeypatch.setattr(runtime, "lookup_prediction_receipts", lambda *a, **k: {
        "reconciliation_pass": True, "rows": [lookup_row],
    })
    return runtime, candidate


def _valid_receipt(candidate, *, event_start=None):
    prediction = {
        "prediction_id": candidate["prediction_id"], "event_id": candidate["event_id"],
        "sport": candidate["sport"], "player": candidate["player"],
        "stat_type": candidate["stat_type"], "line": candidate["line"],
        "direction": candidate["direction"], "event_start_time": event_start or candidate["event_start_time"],
        "calibrated_probability": candidate["calibrated_probability"],
        "calibrated_probability_lower_bound": candidate["calibrated_lower_bound"],
        "raw_model_probability": candidate["model_probability"],
        "model_timestamp": "2098-12-31T00:00:00Z",
        "model_provider_identity": "WOW_PROP_FITTED_MODEL_V1",
        "model_family": "NBA_PROP", "model_artifact_version": "v1",
        "model_artifact_checksum": "a" * 64, "model_bundle_fingerprint": "b" * 64,
        "feature_snapshot_hash": "c" * 64, "training_dataset_hash": "d" * 64,
        "training_code_sha": "e" * 40, "feature_schema_version": "schema-v1",
        "feature_transform_version": "transform-v1", "specialist_version": "nba-v1",
        "controlling_specialist": "nba-v1", "certification_id": "cert-1",
        "model_artifact_lifecycle_state": "CERTIFIED",
    }
    return {"status": "MATCHED", "match_count": 1, "matches": [{
        "is_immutable_pregame": True, "probability_publishable": True,
        "prediction": prediction,
    }]}


def test_valid_daily_run_reconciles_exact_immutable_receipt(monkeypatch):
    import v17.propsmadness_slip_proposal_runtime as runtime
    candidate = {
        "prediction_id": "pred-valid", "event_id": "event-valid", "sport": "NBA",
        "player": "Player", "stat_type": "POINTS", "line": 20.5,
        "direction": "MORE", "model_probability": 0.7,
        "calibrated_probability": 0.7, "calibrated_lower_bound": 0.6,
        "period": "FULL_GAME", "event_start_time": "2099-01-01T00:00:00Z",
    }
    lookup_row = _valid_receipt(candidate)
    runtime, candidate = _install_valid_proposal_boundaries(monkeypatch, lookup_row)
    monkeypatch.setattr(runtime, "build_model_slip_proposals", lambda *a, **k: {
        "status": "COMPLETE", "slips": [{"slip_id":"s1"}], "held": [], "can_execute": False,
    })
    result = runtime.build_proposals_from_daily_run(object(), run_id="run-valid")
    assert result["status"] == "SUBSET_RESEARCH_ONLY"
    assert result["proposal_scope"] == "SUBSET_RESEARCH_ONLY"
    assert result["full_board_claim_allowed"] is False
    assert result["optimizer_admission"] == "HELD_CURRENT_ACQUISITION_AND_FULL_BOARD_CONFIDENCE_REQUIRED"
    assert result["receipt_verified_candidate_count"] == 1
    assert result["receipt_verified_candidates"][0]["candidate_id"] == "pred-valid"
    assert result["can_execute"] is False


def test_missing_and_ambiguous_receipts_produce_no_verified_candidates(monkeypatch):
    import v17.propsmadness_slip_proposal_runtime as runtime
    candidate = {
        "prediction_id": "pred-valid", "event_id": "event-valid", "sport": "NBA",
        "player": "Player", "stat_type": "POINTS", "line": 20.5,
        "direction": "MORE", "model_probability": 0.7,
        "calibrated_probability": 0.7, "calibrated_lower_bound": 0.6,
        "period": "FULL_GAME", "event_start_time": "2099-01-01T00:00:00Z",
    }
    for receipt in [
        {"status": "NOT_FOUND", "match_count": 0, "matches": []},
        {"status": "AMBIGUOUS", "match_count": 2, "matches": [{}, {}]},
    ]:
        runtime, _ = _install_valid_proposal_boundaries(monkeypatch, receipt)
        result = runtime.build_proposals_from_daily_run(object(), run_id="run-valid")
        assert result["status"] == "HELD"
        assert result["receipt_verified_candidate_count"] == 0
        assert result["can_execute"] is False


def test_receipt_identity_probability_and_event_start_conflicts_are_held(monkeypatch):
    import v17.propsmadness_slip_proposal_runtime as runtime
    candidate = {
        "prediction_id": "pred-valid", "event_id": "event-valid", "sport": "NBA",
        "player": "Player", "stat_type": "POINTS", "line": 20.5,
        "direction": "MORE", "model_probability": 0.7,
        "calibrated_probability": 0.7, "calibrated_lower_bound": 0.6,
        "period": "FULL_GAME", "event_start_time": "2099-01-01T00:00:00Z",
    }
    cases = []
    wrong_identity = _valid_receipt(candidate)
    wrong_identity["matches"][0]["prediction"]["event_id"] = "other-event"
    cases.append(wrong_identity)
    wrong_probability = _valid_receipt(candidate)
    wrong_probability["matches"][0]["prediction"]["calibrated_probability"] = 0.71
    cases.append(wrong_probability)
    wrong_start = _valid_receipt(candidate, event_start="2099-01-01T01:00:00Z")
    cases.append(wrong_start)
    for receipt in cases:
        runtime, _ = _install_valid_proposal_boundaries(monkeypatch, receipt)
        result = runtime.build_proposals_from_daily_run(object(), run_id="run-valid")
        assert result["receipt_verified_candidate_count"] == 0
        assert any("DAILY_AND_IMMUTABLE_RECEIPT_CONFLICT" in row.get("reasons", []) for row in result["held"])
        assert result["can_execute"] is False


def test_stale_event_candidate_is_not_proposed():
    row = {
        "lane": "PROPS", "row_status": "COMPLETED",
        "detail": {
            "identity": {"event_id":"e1","sport":"NBA","player":"P","stat_type":"POINTS","line":20.5,"period":"FULL_GAME","event_start_time":"2020-01-01T00:00:00Z"},
            "result": {"outcomes": [{"status":"COMPLETED","direction":"MORE","prediction_id":"p1","payload":{
                "can_execute":False,"probability_publishable":True,"pick_rejected":False,
                "probability_qualification":{"model_evaluated":True,"rank_eligible":True,"pick_rejected":False},
                "backend_traversal":{"supabase_evidence":"PASS","governed_model":"PASS","controlling_specialist":"PASS","exact_route_artifact":"PASS","prediction_ledger_write":"PASS"},
                "evidence":{"ok":True,"hydration_status":"PASS"},
                "model_evidence":{"calibrated_probability":0.72,"calibrated_probability_lower_bound":0.64},
                "prediction":{"prediction_id":"p1","model_timestamp":"2019-12-31T10:00:00Z"},
            }}]},
        },
    }
    assert _scored_directions(row) == []


def test_batch_with_any_held_run_never_reports_complete(monkeypatch):
    import v17.propsmadness_slip_proposal_runtime as runtime
    candidate = {"candidate_id":"pred-1"}
    def build_one(_db, *, run_id):
        if run_id == "run-held":
            return {"status":"HELD","receipt_verified_candidates":[],"held":[{"reason":"RUN_READBACK_HELD"}]}
        return {"status":"SUBSET_RESEARCH_ONLY","receipt_verified_candidates":[candidate],"held":[]}
    monkeypatch.setattr(runtime, "build_proposals_from_daily_run", build_one)
    monkeypatch.setattr(runtime, "build_model_slip_proposals", lambda *a, **k: {
        "status":"COMPLETE","slips":[{"slip_id":"s1"}],"held":[],"can_execute":False,
    })
    result = runtime.build_proposals_from_daily_runs(object(), run_ids=["run-good","run-held"])
    assert result["status"] == "PARTIAL_SUBSET_RESEARCH_ONLY"
    assert result["proposal_scope"] == "SUBSET_RESEARCH_ONLY"
    assert result["full_board_claim_allowed"] is False
    assert result["can_execute"] is False
