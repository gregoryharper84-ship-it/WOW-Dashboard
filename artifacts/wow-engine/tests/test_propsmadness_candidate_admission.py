from v17.propsmadness_candidate_admission import evaluate_candidate_admission


def valid_candidate():
    return {
        "event": {
            "sport": "NFL", "canonical_event_id": "2026_16_X_Y",
            "canonical_player_id": "player-123", "player_name": "Example Player",
            "event_start_utc": "2026-12-23T01:00:00Z",
        },
        "offer": {
            "platform": "PRIZEPICKS", "offer_id": "offer-123",
            "source_url": "https://propsmadness.com/nfl", "captured_at_utc": "2026-12-22T12:00:00Z",
            "settlement_rule": "FULL_GAME_RECEIVING_YARDS", "available": True, "line": 42.5,
        },
        "market": {
            "stat_type": "RECEIVING_YARDS", "period": "FULL_GAME",
            "direction": "MORE", "settlement_rule": "FULL_GAME_RECEIVING_YARDS",
        },
        "role_evidence": {
            "status": "STABLE", "window": "L5",
            "games": [{"week": 1}, {"week": 2}, {"week": 3}],
            "routes_run": 30, "targets": 8,
        },
        "scoring": {},
    }


def test_exact_current_offer_and_stable_role_admitted_only_to_scoring():
    result = evaluate_candidate_admission(
        valid_candidate(), now_utc="2026-12-22T12:00:30Z"
    )
    assert result["status"] == "ELIGIBLE_FOR_FITTED_SCORING_REQUEST"
    assert result["blockers"] == []
    assert result["prediction_authority"] is False
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_stale_or_missing_exact_quote_is_held():
    candidate = valid_candidate()
    candidate["offer"]["captured_at_utc"] = "2026-12-22T11:00:00Z"
    candidate["offer"]["offer_id"] = ""
    result = evaluate_candidate_admission(candidate, now_utc="2026-12-22T12:00:30Z")
    assert result["status"] == "HELD"
    assert "EXACT_OFFER_STALE" in result["blockers"]
    assert "EXACT_OFFER_OFFER_ID_MISSING" in result["blockers"]


def test_unstable_role_and_missing_opportunity_are_held():
    candidate = valid_candidate()
    candidate["role_evidence"]["status"] = "CHANGING"
    candidate["role_evidence"].pop("targets")
    result = evaluate_candidate_admission(candidate, now_utc="2026-12-22T12:00:30Z")
    assert "ROLE_NOT_VERIFIED_STABLE" in result["blockers"]
    assert "OPPORTUNITY_TARGETS_MISSING" in result["blockers"]


def test_fantasy_score_requires_exact_scoring_format_and_rules():
    candidate = valid_candidate()
    candidate["market"]["stat_type"] = "FANTASY_SCORE"
    result = evaluate_candidate_admission(candidate, now_utc="2026-12-22T12:00:30Z")
    assert "FANTASY_SCORING_FORMAT_MISSING" in result["blockers"]
    assert "FANTASY_SCORING_RULES_VERSION_MISSING" in result["blockers"]
    assert "FANTASY_SCORING_RULES_SHA256_MISSING" in result["blockers"]
    assert "FANTASY_SCORING_COMPONENTS_MISSING" in result["blockers"]


def test_more_and_less_are_distinct_market_identities():
    more = valid_candidate()
    less = valid_candidate()
    less["market"]["direction"] = "LESS"
    a = evaluate_candidate_admission(more, now_utc="2026-12-22T12:00:30Z")
    b = evaluate_candidate_admission(less, now_utc="2026-12-22T12:00:30Z")
    assert a["candidate_identity_sha256"] != b["candidate_identity_sha256"]


def test_started_event_is_held():
    candidate = valid_candidate()
    candidate["event"]["event_start_utc"] = "2026-12-22T11:59:00Z"
    result = evaluate_candidate_admission(candidate, now_utc="2026-12-22T12:00:30Z")
    assert "EVENT_ALREADY_STARTED" in result["blockers"]


def test_pick_request_binding_requires_exact_row_line_platform_stat_direction_and_capture():
    from types import SimpleNamespace
    from v17.propsmadness_candidate_admission import evaluate_pick_request_admission

    candidate = valid_candidate()
    candidate["event"]["event_start_utc"] = "2026-12-23T01:00:00Z"
    candidate["offer"]["captured_at_utc"] = "2026-12-22T12:00:00Z"
    candidate["offer"]["platform"] = "PRIZEPICKS"
    candidate["offer"]["source_url"] = "https://prizepicks.com"
    candidate["offer"]["offer_id"] = "pp-123"
    candidate["offer"]["available"] = True
    candidate["offer"]["settlement_rule"] = "FULL_GAME_RECEIVING_YARDS"
    candidate["market"]["settlement_rule"] = "FULL_GAME_RECEIVING_YARDS"
    candidate["market"]["period"] = "FULL_GAME"
    role = dict(candidate["role_evidence"])
    role["canonical_player_id"] = "player-123"
    opportunity = {k: role[k] for k in ("routes_run", "targets")}
    row = SimpleNamespace(
        source_type="PROPSMADNESS",
        candidate_admission={"offer": candidate["offer"], "market": candidate["market"], "scoring": {}},
        evidence=SimpleNamespace(role_status=role, opportunity_ledger=opportunity,
                                 box_score_log=[{"game": 1}, {"game": 2}, {"game": 3}],
                                 evidence_version="PROP_EVIDENCE_V1"),
        event_start_time="2026-12-23T01:00:00Z",
        event_id="2026_16_X_Y", sport="NFL", player="Example Player",
        stat_type="RECEIVING_YARDS", line=42.5, direction="MORE",
        platform="PRIZEPICKS", source_capture_timestamp="2026-12-22T12:00:00Z",
    )
    normalized = {"event_id": "2026_16_X_Y", "stat_type": "RECEIVING_YARDS"}
    out = evaluate_pick_request_admission(row, normalized, now_utc="2026-12-22T12:00:30Z")
    assert out["status"] == "ELIGIBLE_FOR_FITTED_SCORING_REQUEST"
    assert out["source_authentication_independently_attested"] is False
    assert out["prediction_authority"] is False
    assert out["probability_publishable"] is False
    assert out["can_execute"] is False

    row.line = 43.5
    with pytest.raises(ValueError, match="PROPSMADNESS_REQUEST_OFFER_LINE_MISMATCH"):
        evaluate_pick_request_admission(row, normalized, now_utc="2026-12-22T12:00:30Z")
