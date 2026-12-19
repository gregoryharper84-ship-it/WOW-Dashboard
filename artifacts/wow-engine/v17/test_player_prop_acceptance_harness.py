from copy import deepcopy
from datetime import datetime, timedelta, timezone

from v17.player_prop_acceptance_harness import (
    ROUTE_BUILD_REQUIRED,
    ROUTE_CERTIFIED_DECLARED,
    ROUTE_REGISTERED_HOLD_ONLY,
    ROUTE_RESEARCH_CANDIDATE,
    classify_declared_lane,
    classify_settlement_result,
    evaluate_acceptance,
    evaluate_snapshot_integrity,
    nfl_post_deploy_acceptance_procedure,
    readiness_matrix,
)
from v17.prop_capability_manifest import DECLARED_PROP_LANES


NOW = datetime(2026, 12, 15, 10, 46, tzinfo=timezone.utc)
START = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)
CAPTURED = datetime(2026, 12, 15, 10, 15, tzinfo=timezone.utc)
OLDER = datetime(2026, 12, 15, 6, 15, tzinfo=timezone.utc)


def _snapshot(**overrides):
    row = {
        "source_snapshot_id": "snap-latest",
        "event_id": "2026_15_SF_LAC",
        "player": "KhaDarel Hodge",
        "stat_type": "RECEIVING_YARDS",
        "period": "FULL_GAME",
        "line": "17.5",
        "direction": "LESS",
        "hydration_status": "PASS",
        "blockers": [],
        "captured_at": CAPTURED.isoformat(),
        "event_start_time": START.isoformat(),
        "availability_status": "ACTIVE",
    }
    row.update(overrides)
    return row


def _packet(**overrides):
    packet = {
        "sport": "NFL",
        "event_id": "2026_15_SF_LAC",
        "player": "KhaDarel Hodge",
        "stat_type": "RECEIVING_YARDS",
        "period": "FULL_GAME",
        "line": 17.5,
        "direction": "LESS",
        "now": NOW.isoformat(),
        "max_snapshot_age_seconds": 6 * 60 * 60,
        "snapshot": _snapshot(),
        "requested_snapshot_id": "snap-latest",
        "scored_snapshot_id": "snap-latest",
        "controlling_specialist": "wow.nfl-player-prop-probability-expert",
        "raw_model_probability": 0.49145414556938505,
        "calibrated_probability": 0.5781756737726451,
        "calibrated_probability_lower_bound": 0.4258344530055652,
        "prediction_id": "pred-1",
        "receipt_lookup": {
            "prediction_id": "pred-1",
            "match_count": 1,
            "is_immutable_pregame": True,
            "event_id": "2026_15_SF_LAC",
            "player": "KhaDarel Hodge",
            "stat_type": "RECEIVING_YARDS",
            "period": "FULL_GAME",
            "line": "17.5",
            "direction": "LESS",
            "source_snapshot_id": "snap-latest",
        },
        "settlement": {
            "status": "SETTLED",
            "prediction_id": "pred-1",
            "official_result": "MISS",
            "settlement_source": "nflverse:stats_player_week_2026.csv#game_id=2026_15_SF_LAC",
        },
        "can_execute": False,
    }
    packet.update(overrides)
    return packet


def test_complete_nfl_packet_passes_scoring_gates_without_production_claim():
    receipt = evaluate_acceptance(_packet())
    assert receipt["acceptance_status"] == "PASSED"
    assert receipt["operational"] is True
    assert receipt["production_operational_claim"] is False
    assert receipt["publication_allowed"] is False
    assert receipt["can_execute"] is False
    assert receipt["requested_snapshot_id"] == receipt["scored_snapshot_id"]
    assert 0 < receipt["calibrated_probability_lower_bound"] < receipt["calibrated_probability"] < 1


def test_readiness_matrix_covers_every_declared_lane_and_claims_none_operational():
    matrix = readiness_matrix()
    assert matrix["declared_lane_count"] == len(DECLARED_PROP_LANES)
    assert matrix["operational_lane_count"] == 0
    assert matrix["can_execute"] is False
    classes = {lane["route_class"] for lane in matrix["lanes"]}
    assert ROUTE_CERTIFIED_DECLARED in classes
    assert ROUTE_REGISTERED_HOLD_ONLY in classes
    assert ROUTE_RESEARCH_CANDIDATE in classes
    assert ROUTE_BUILD_REQUIRED in classes
    nfl = classify_declared_lane("NFL", "RECEIVING_YARDS")
    assert nfl["route_class"] == ROUTE_CERTIFIED_DECLARED
    assert nfl["hydration_route_registered"] is True
    assert nfl["settlement_adapter_declared"] is True
    assert nfl["operational"] is False
    wnba = classify_declared_lane("WNBA", "POINTS")
    assert wnba["route_class"] == ROUTE_REGISTERED_HOLD_ONLY
    assert wnba["operational"] is False
    nba = classify_declared_lane("NBA", "POINTS")
    assert nba["route_class"] == ROUTE_RESEARCH_CANDIDATE
    nhl = classify_declared_lane("NHL", "SHOTS_ON_GOAL")
    assert nhl["route_class"] == ROUTE_BUILD_REQUIRED
    targets = classify_declared_lane("NFL", "TARGETS")
    assert targets["route_class"] == ROUTE_BUILD_REQUIRED


def test_unsupported_sport_rejects_manufactured_probability():
    receipt = evaluate_acceptance(
        _packet(
            sport="NHL",
            stat_type="SHOTS_ON_GOAL",
            controlling_specialist="wow.nhl-player-prop-probability-expert",
            snapshot=_snapshot(stat_type="SHOTS_ON_GOAL"),
            receipt_lookup={
                **_packet()["receipt_lookup"],
                "stat_type": "SHOTS_ON_GOAL",
            },
        )
    )
    assert receipt["acceptance_status"] == "HOLD"
    assert receipt["operational"] is False
    assert "MANUFACTURED_PROBABILITY_REJECTED" in receipt["blockers"]
    assert "FITTED_SPECIALIST_NOT_AUTHORIZED" in receipt["blockers"]


def test_wnba_complete_evidence_stays_hold_only():
    packet = _packet(
        sport="WNBA",
        event_id="1022600200",
        player="Test Player",
        stat_type="POINTS",
        line=18.5,
        direction="MORE",
        controlling_specialist="wow.wnba-player-prop-probability-expert",
        snapshot=_snapshot(
            event_id="1022600200",
            player="Test Player",
            stat_type="POINTS",
            line=18.5,
            direction="MORE",
        ),
        receipt_lookup={
            "prediction_id": "pred-1",
            "match_count": 1,
            "is_immutable_pregame": True,
            "event_id": "1022600200",
            "player": "Test Player",
            "stat_type": "POINTS",
            "period": "FULL_GAME",
            "line": "18.5",
            "direction": "MORE",
            "source_snapshot_id": "snap-latest",
        },
    )
    receipt = evaluate_acceptance(packet)
    assert receipt["route_class"] == ROUTE_REGISTERED_HOLD_ONLY
    assert receipt["acceptance_status"] == "HOLD"
    assert receipt["operational"] is False
    assert "WNBA_PROP_PROSPECTIVE_NOT_PUBLISHABLE" in receipt["blockers"]


def test_requested_snapshot_must_equal_scored_snapshot():
    receipt = evaluate_acceptance(_packet(scored_snapshot_id="snap-other"))
    assert receipt["acceptance_status"] == "HOLD"
    assert "REQUESTED_SNAPSHOT_SCORED_SNAPSHOT_MISMATCH" in receipt["blockers"]


def test_duplicate_stale_and_tied_snapshots_fail_closed():
    latest = _snapshot()
    older = _snapshot(source_snapshot_id="snap-older", captured_at=OLDER.isoformat())
    duplicate = evaluate_snapshot_integrity(
        [latest, deepcopy(latest)],
        requested_snapshot_id="snap-latest",
        now=NOW,
    )
    assert "DUPLICATE_SNAPSHOT_ID" in duplicate["blockers"]

    stale = evaluate_acceptance(
        _packet(
            snapshot=_snapshot(captured_at=(NOW - timedelta(hours=8)).isoformat()),
            max_snapshot_age_seconds=3600,
        )
    )
    assert "SNAPSHOT_STALE" in stale["blockers"]

    tied = evaluate_snapshot_integrity(
        [
            latest,
            _snapshot(source_snapshot_id="snap-tied", captured_at=CAPTURED.isoformat()),
        ],
        requested_snapshot_id="snap-latest",
        now=NOW,
    )
    assert "TIED_LATEST_CAPTURE_TIMESTAMP" in tied["blockers"]

    older_requested = evaluate_snapshot_integrity(
        [older, latest],
        requested_snapshot_id="snap-older",
        now=NOW,
    )
    assert "REQUESTED_SNAPSHOT_IS_NOT_LATEST" in older_requested["blockers"]

    blocked_latest = evaluate_snapshot_integrity(
        [older, _snapshot(hydration_status="BLOCKED", blockers=["INJURY_REPORT_STALE"])],
        requested_snapshot_id="snap-latest",
        now=NOW,
    )
    assert "LATEST_SNAPSHOT_BLOCKED" in blocked_latest["blockers"]


def test_scratch_wrong_identity_and_direction_fail_closed():
    scratched = evaluate_acceptance(
        _packet(snapshot=_snapshot(availability_status="SCRATCHED"))
    )
    assert "PLAYER_UNAVAILABLE_OR_SCRATCHED" in scratched["blockers"]

    wrong_player = evaluate_acceptance(
        _packet(snapshot=_snapshot(player="Other Player"))
    )
    assert "SNAPSHOT_PLAYER_IDENTITY_MISMATCH" in wrong_player["blockers"]

    wrong_event = evaluate_acceptance(
        _packet(snapshot=_snapshot(event_id="2026_15_OTHER"))
    )
    assert "SNAPSHOT_EVENT_IDENTITY_MISMATCH" in wrong_event["blockers"]

    wrong_direction = evaluate_acceptance(_packet(direction="LESS", snapshot=_snapshot(direction="MORE")))
    assert "SNAPSHOT_DIRECTION_IDENTITY_MISMATCH" in wrong_direction["blockers"]


def test_missing_settlement_duplicate_receipt_and_provider_outage_hold():
    missing = evaluate_acceptance(_packet(settlement=None))
    assert missing["acceptance_status"] == "HOLD"
    assert "HOLD_SETTLEMENT_EVIDENCE_MISSING" in missing["blockers"]

    duplicate = evaluate_acceptance(_packet(duplicate_receipt_attempt=True))
    assert "DUPLICATE_RECEIPT_ATTEMPT" in duplicate["blockers"]

    outage = classify_settlement_result(
        {
            "status": "OFFICIAL_SOURCE_UNAVAILABLE",
            "blocker": "NFL_CANONICAL_PLAYER_STATS_SOURCE_UNAVAILABLE",
        }
    )
    assert outage["reconciled"] is False
    assert outage["retry_allowed"] is True
    held = evaluate_acceptance(
        _packet(
            settlement={
                "status": "OFFICIAL_SOURCE_UNAVAILABLE",
                "blocker": "NFL_CANONICAL_PLAYER_STATS_SOURCE_UNAVAILABLE",
            }
        )
    )
    assert held["acceptance_status"] == "HOLD"


def test_push_void_dnp_and_postponement_reconcile_only_with_official_source():
    for official in ("PUSH", "VOID_PLAYER_DNP", "VOID_POSTPONED"):
        classified = classify_settlement_result(
            {
                "status": "SETTLED" if official == "PUSH" else "SETTLED_VOID_DNP",
                "prediction_id": "pred-1",
                "official_result": official,
                "settlement_source": "official-source",
            }
        )
        assert classified["reconciled"] is True
        receipt = evaluate_acceptance(
            _packet(
                settlement={
                    "status": "SETTLED" if official == "PUSH" else "SETTLED_VOID_DNP",
                    "prediction_id": "pred-1",
                    "official_result": official,
                    "settlement_source": "official-source",
                }
            )
        )
        assert receipt["acceptance_status"] == "PASSED"

    postponed = classify_settlement_result(
        {"status": "NOT_FINAL", "official_state": "postponed"}
    )
    assert postponed["classification"] == "HOLD_EVENT_POSTPONED_OR_NOT_FINAL"
    assert postponed["reconciled"] is False


def test_active_roster_missing_stat_row_is_not_converted_to_dnp():
    classified = classify_settlement_result(
        {
            "status": "OFFICIAL_PLAYER_STAT_ROW_MISSING",
            "blocker": "NFL_CANONICAL_PLAYER_GAME_ROW_REQUIRED",
            "roster_status": "ACT",
            "canonical_game_id": "2026_12_CHI_DET",
            "player": "Tyson Bagent",
        }
    )
    assert classified["classification"] == "HOLD_ACTIVE_ROSTER_PLAYER_GAME_ROW_MISSING"
    assert classified["reconciled"] is False
    assert classified["settlement_rules_weakened"] is False

    forged = classify_settlement_result(
        {
            "status": "SETTLED_VOID_DNP",
            "official_result": "VOID_PLAYER_DNP",
            "prediction_id": "pred-1",
            "settlement_source": "forged",
            "roster_status": "ACT",
        }
    )
    assert forged["classification"] == "HOLD_ACTIVE_ROSTER_CANNOT_VOID_AS_DNP"
    assert forged["dnp_inferred_from_active_roster"] is True


def test_identity_hold_and_invalid_probability_fail_closed():
    identity = classify_settlement_result(
        {
            "status": "IDENTITY_UNRESOLVED",
            "blocker": "NFL_CANONICAL_EVENT_PLAYER_IDENTITY_REQUIRED",
        }
    )
    assert identity["classification"] == "HOLD_CANONICAL_IDENTITY_UNRESOLVED"

    bad_bound = evaluate_acceptance(_packet(calibrated_probability_lower_bound=0.9))
    assert "CALIBRATED_LOWER_BOUND_EXCEEDS_PROBABILITY" in bad_bound["blockers"]

    bad_prob = evaluate_acceptance(_packet(calibrated_probability=1.0))
    assert "CALIBRATED_PROBABILITY_INVALID" in bad_prob["blockers"]

    missing_receipt = evaluate_acceptance(_packet(prediction_id="", receipt_lookup={}))
    assert "IMMUTABLE_RECEIPT_MISSING" in missing_receipt["blockers"]
    assert "INDEPENDENT_RECEIPT_LOOKUP_MISSING" in missing_receipt["blockers"]


def test_post_deploy_procedure_does_not_claim_production():
    procedure = nfl_post_deploy_acceptance_procedure()
    assert procedure["production_operational_claim"] is False
    assert procedure["can_execute"] is False
    assert len(procedure["steps"]) == 8


def test_freshness_requested_id_and_nonfinite_line_fail_closed():
    missing_age = evaluate_acceptance(_packet(max_snapshot_age_seconds=None))
    assert missing_age["acceptance_status"] == "HOLD"
    assert "SNAPSHOT_FRESHNESS_UNPROVEN" in missing_age["blockers"]

    naive_now = evaluate_acceptance(_packet(now="2026-12-15T10:46:00"))
    assert "SNAPSHOT_FRESHNESS_UNPROVEN" in naive_now["blockers"]

    omitted_requested = evaluate_acceptance(_packet(requested_snapshot_id=""))
    assert "REQUESTED_SNAPSHOT_ID_MISSING" in omitted_requested["blockers"]
    assert omitted_requested["acceptance_status"] == "HOLD"

    nonfinite = evaluate_acceptance(
        _packet(
            line="NaN",
            snapshot=_snapshot(line="NaN"),
            receipt_lookup={**_packet()["receipt_lookup"], "line": "NaN"},
        )
    )
    assert nonfinite["acceptance_status"] == "HOLD"
    assert "EXACT_IDENTITY_INCOMPLETE" in nonfinite["blockers"]


def test_started_event_holds_until_bound_settlement_is_reconciled():
    after_start = START + timedelta(hours=4)
    unsettled = evaluate_acceptance(
        _packet(
            now=after_start.isoformat(),
            settlement={
                "status": "NOT_FINAL",
                "official_state": "IN",
            },
        )
    )
    assert "EVENT_ALREADY_STARTED" in unsettled["blockers"]
    assert unsettled["acceptance_status"] == "HOLD"

    settled = evaluate_acceptance(_packet(now=after_start.isoformat()))
    assert settled["acceptance_status"] == "PASSED"
    assert "EVENT_ALREADY_STARTED" not in settled["blockers"]
    assert "SNAPSHOT_STALE" not in settled["blockers"]

    stale_at_score = evaluate_acceptance(
        _packet(
            now=after_start.isoformat(),
            scored_at=(CAPTURED + timedelta(hours=7)).isoformat(),
        )
    )
    assert "SNAPSHOT_STALE" in stale_at_score["blockers"]


def test_receipt_lookup_requires_immutable_pregame_and_safe_match_count():
    unproven = evaluate_acceptance(
        _packet(
            receipt_lookup={
                **_packet()["receipt_lookup"],
                "is_immutable_pregame": False,
            }
        )
    )
    assert "RECEIPT_NOT_PROVEN_IMMUTABLE_PREGAME" in unproven["blockers"]

    nested = evaluate_acceptance(
        _packet(
            receipt_lookup={
                "prediction_id": "pred-1",
                "match_count": 1,
                "event_id": "2026_15_SF_LAC",
                "player": "KhaDarel Hodge",
                "stat_type": "RECEIVING_YARDS",
                "period": "FULL_GAME",
                "line": "17.5",
                "direction": "LESS",
                "source_snapshot_id": "snap-latest",
                "matches": [{"is_immutable_pregame": True}],
            }
        )
    )
    assert nested["acceptance_status"] == "PASSED"

    malformed = evaluate_acceptance(
        _packet(receipt_lookup={**_packet()["receipt_lookup"], "match_count": "N/A"})
    )
    assert "RECEIPT_LOOKUP_NOT_UNIQUE" in malformed["blockers"]
    assert malformed["can_execute"] is False


def test_settlement_hold_and_prediction_binding_fail_closed():
    conflicting = classify_settlement_result(
        {
            "status": "IDENTITY_UNRESOLVED",
            "blocker": "NFL_CANONICAL_EVENT_PLAYER_IDENTITY_REQUIRED",
            "prediction_id": "pred-1",
            "official_result": "MISS",
            "settlement_source": "official-source",
        }
    )
    assert conflicting["reconciled"] is False
    assert conflicting["classification"] == "HOLD_CANONICAL_IDENTITY_UNRESOLVED"
    held = evaluate_acceptance(
        _packet(
            settlement={
                "status": "IDENTITY_UNRESOLVED",
                "blocker": "NFL_CANONICAL_EVENT_PLAYER_IDENTITY_REQUIRED",
                "prediction_id": "pred-1",
                "official_result": "MISS",
                "settlement_source": "official-source",
            }
        )
    )
    assert held["acceptance_status"] == "HOLD"
    assert "HOLD_CANONICAL_IDENTITY_UNRESOLVED" in held["blockers"]

    mismatched = evaluate_acceptance(
        _packet(
            settlement={
                "status": "SETTLED",
                "prediction_id": "pred-other",
                "official_result": "MISS",
                "settlement_source": "official-source",
            }
        )
    )
    assert "HOLD_SETTLEMENT_PREDICTION_MISMATCH" in mismatched["blockers"]

    missing_id = evaluate_acceptance(
        _packet(
            settlement={
                "status": "SETTLED",
                "official_result": "MISS",
                "settlement_source": "official-source",
            }
        )
    )
    assert "HOLD_SETTLEMENT_PREDICTION_ID_MISSING" in missing_id["blockers"]


def test_mlb_nonstarter_voids_are_recognized_terminal_results():
    for official, status in (
        ("VOID_NOT_STARTING_PITCHER", "SETTLED_VOID_NOT_STARTER"),
        ("VOID_NOT_STARTING_BATTER", "SETTLED_VOID_NOT_STARTER"),
    ):
        classified = classify_settlement_result(
            {
                "status": status,
                "outcome": {
                    "prediction_id": "pred-mlb",
                    "official_result": official,
                    "settlement_source": "mlb-statsapi",
                },
            }
        )
        assert classified["reconciled"] is True
        assert classified["classification"] == f"RECONCILED_{official}"
        assert classified["prediction_id"] == "pred-mlb"

    pitcher = evaluate_acceptance(
        _packet(
            sport="MLB",
            event_id="823499",
            player="Max Fried",
            stat_type="PITCHER_STRIKEOUTS",
            line=5.5,
            direction="MORE",
            controlling_specialist="wow.mlb-pitcher-failure-path-expert",
            snapshot=_snapshot(
                event_id="823499",
                player="Max Fried",
                stat_type="PITCHER_STRIKEOUTS",
                line=5.5,
                direction="MORE",
            ),
            receipt_lookup={
                "prediction_id": "pred-1",
                "match_count": 1,
                "is_immutable_pregame": True,
                "event_id": "823499",
                "player": "Max Fried",
                "stat_type": "PITCHER_STRIKEOUTS",
                "period": "FULL_GAME",
                "line": "5.5",
                "direction": "MORE",
                "source_snapshot_id": "snap-latest",
            },
            settlement={
                "status": "SETTLED_VOID_NOT_STARTER",
                "outcome": {
                    "prediction_id": "pred-1",
                    "official_result": "VOID_NOT_STARTING_PITCHER",
                    "settlement_source": "mlb-statsapi",
                },
            },
        )
    )
    assert pitcher["acceptance_status"] == "PASSED"
    assert pitcher["production_operational_claim"] is False
    assert pitcher["settlement"]["official_result"] == "VOID_NOT_STARTING_PITCHER"
