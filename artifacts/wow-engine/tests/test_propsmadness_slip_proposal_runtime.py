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
