from v17.first_half_prop_intelligence import evaluate_first_half_candidate

def valid_row():
    return {"event_status":"SCHEDULED","period":"1H","direction":"MORE","exact_line":42.5,"market_id":"PP:1H_PASS_YDS","stat_type":"PASSING_YARDS","event_id":"NFL:2026:W15:AAA_BBB","player_id":"gsis-123","pregame_as_of":"2026-12-20T16:00:00Z","starting_qb_id":"qb-1","starting_qb_status":"CONFIRMED_ACTIVE","player_availability":"ACTIVE","role_status":"STARTER","expected_first_half_exposure":{"plays":32},"first_half_opportunity_distribution":{"p10":80,"p50":125,"p90":170},"game_script_scenarios":{"leading":0.3,"neutral":0.4,"trailing":0.3},"exact_offer_source":"PrizePicks","exact_offer_timestamp":"2026-12-20T16:00:00Z","comparable_first_half_sample_n":10,"pass_attempt_scenarios":{"p50":18}}

def test_reviewable_is_not_probability_or_execution():
    r=evaluate_first_half_candidate(valid_row()).as_dict()
    assert r["status"]=="RESEARCH_REVIEWABLE_UNCERTIFIED" and not r["blockers"]
    assert r["governed_probability"] is None and r["calibrated_lower_bound"] is None and r["can_execute"] is False

def test_full_game_period_holds():
    x=valid_row(); x["period"]="FULL_GAME"
    assert "EXACT_FIRST_HALF_PERIOD_REQUIRED" in evaluate_first_half_candidate(x).blockers

def test_qb_change_requires_conditioned_distribution():
    x=valid_row(); x["quarterback_changed"]=True
    assert "QB_CHANGE_REQUIRES_CONDITIONED_DISTRIBUTION" in evaluate_first_half_candidate(x).blockers

def test_role_and_inactive_changes_require_evidence():
    x=valid_row(); x.update(role_changed=True,material_inactive=True)
    b=evaluate_first_half_candidate(x).blockers
    assert "ROLE_CHANGE_REQUIRES_CONDITIONED_DISTRIBUTION" in b
    assert "INACTIVE_REQUIRES_WORKLOAD_REALLOCATION_EVIDENCE" in b

def test_postgame_leak_holds():
    x=valid_row(); x["settled_value"]=142
    assert any(v.startswith("POSTGAME_FEATURE_LEAK:") for v in evaluate_first_half_candidate(x).blockers)

def test_receiving_requires_routes_and_rushing_requires_carries():
    x=valid_row(); x["stat_type"]="RECEPTIONS"
    assert "ROUTE_PARTICIPATION_MISSING" in evaluate_first_half_candidate(x).blockers
    x=valid_row(); x["stat_type"]="RUSHING_YARDS"
    assert "FIRST_HALF_CARRY_SCENARIOS_MISSING" in evaluate_first_half_candidate(x).blockers

def test_small_sample_warns_without_confidence():
    x=valid_row(); x["comparable_first_half_sample_n"]=4
    r=evaluate_first_half_candidate(x)
    assert "FIRST_HALF_COMPARABLE_SAMPLE_BELOW_8" in r.warnings and r.governed_probability is None

def test_terminal_and_execution_invariants():
    r=evaluate_first_half_candidate(valid_row())
    assert r.terminal_authority=="V17_TERMINAL_REDUCER" and r.can_execute is False
