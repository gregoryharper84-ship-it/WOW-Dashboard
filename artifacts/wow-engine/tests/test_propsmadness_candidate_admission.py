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
