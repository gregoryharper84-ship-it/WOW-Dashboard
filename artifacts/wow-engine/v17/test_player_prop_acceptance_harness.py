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
from v17.prediction_receipt_lookup_runtime import _matched, _receipt as _runtime_receipt
from v17.prop_capability_manifest import DECLARED_PROP_LANES


NOW = datetime(2026, 12, 15, 10, 46, tzinfo=timezone.utc)
START = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)
CAPTURED = datetime(2026, 12, 15, 10, 15, tzinfo=timezone.utc)
OLDER = datetime(2026, 12, 15, 6, 15, tzinfo=timezone.utc)
SCORED = datetime(2026, 12, 15, 10, 20, tzinfo=timezone.utc)
LOCKED = datetime(2026, 12, 15, 10, 21, tzinfo=timezone.utc)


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
            "model_timestamp": SCORED.isoformat(),
            "locked_at": LOCKED.isoformat(),
            "event_start_time": START.isoformat(),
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


def _receipt(**overrides):
    return {**_packet()["receipt_lookup"], **overrides}


def _native_lookup(**row_overrides):
    """The outcome shape returned by prediction_receipt_lookup_runtime."""
    row = {
        "prediction_id": "pred-1",
        "event_id": "2026_15_SF_LAC",
        "event_start_time": START.isoformat(),
        "player": "KhaDarel Hodge",
        "stat_type": "RECEIVING_YARDS",
        "line": 17.5,
        "direction": "LESS",
        "source_snapshot_id": "snap-latest",
        "created_at": LOCKED.isoformat(),
        "model_timestamp": SCORED.isoformat(),
        "locked_at": LOCKED.isoformat(),
        **row_overrides,
    }
    return {**_matched("row-1", _runtime_receipt(row)), "period": "FULL_GAME"}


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
            "model_timestamp": SCORED.isoformat(),
            "locked_at": LOCKED.isoformat(),
            "event_start_time": START.isoformat(),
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

    scored_late = CAPTURED + timedelta(hours=7)
    stale_at_score = evaluate_acceptance(
        _packet(
            now=after_start.isoformat(),
            receipt_lookup=_receipt(
                model_timestamp=scored_late.isoformat(),
                locked_at=(scored_late + timedelta(minutes=1)).isoformat(),
            ),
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
                "model_timestamp": SCORED.isoformat(),
                "locked_at": LOCKED.isoformat(),
                "event_start_time": START.isoformat(),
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
                "model_timestamp": SCORED.isoformat(),
                "locked_at": LOCKED.isoformat(),
                "event_start_time": START.isoformat(),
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


def test_settled_packet_without_persisted_score_time_fails_closed():
    after_start = (START + timedelta(hours=4)).isoformat()
    for missing in ("model_timestamp", "locked_at"):
        for value in (None, "", "2026-12-15T10:20:00", "not-a-time"):
            held = evaluate_acceptance(
                _packet(now=after_start, receipt_lookup=_receipt(**{missing: value}))
            )
            assert held["acceptance_status"] == "HOLD"
            assert "RECEIPT_CHRONOLOGY_UNPROVEN" in held["blockers"]

    # A caller-supplied time cannot stand in for the persisted one.
    asserted = evaluate_acceptance(
        _packet(
            now=after_start,
            scored_at=SCORED.isoformat(),
            receipt_lookup=_receipt(model_timestamp=None),
        )
    )
    assert "SNAPSHOT_FRESHNESS_UNPROVEN" in asserted["blockers"]


def test_receipt_chronology_must_run_capture_score_lock_kickoff():
    after_start = (START + timedelta(hours=4)).isoformat()
    invalid = (
        {"model_timestamp": (LOCKED + timedelta(seconds=1)).isoformat()},
        {"model_timestamp": (CAPTURED - timedelta(seconds=1)).isoformat()},
        {"locked_at": (START + timedelta(seconds=1)).isoformat()},
        {"locked_at": START.isoformat()},
    )
    for overrides in invalid:
        held = evaluate_acceptance(
            _packet(now=after_start, receipt_lookup=_receipt(**overrides))
        )
        assert held["acceptance_status"] == "HOLD", overrides
        assert "RECEIPT_CHRONOLOGY_INVALID" in held["blockers"], overrides

    future_lock = evaluate_acceptance(
        _packet(receipt_lookup=_receipt(locked_at=(NOW + timedelta(minutes=1)).isoformat()))
    )
    assert "RECEIPT_CHRONOLOGY_INVALID" in future_lock["blockers"]

    disagreeing = evaluate_acceptance(_packet(scored_at=LOCKED.isoformat()))
    assert "SCORED_AT_RECEIPT_MISMATCH" in disagreeing["blockers"]


def test_native_lookup_shape_is_read_and_score_after_lock_is_held():
    after_start = (START + timedelta(hours=4)).isoformat()
    valid = evaluate_acceptance(_packet(now=after_start, receipt_lookup=_native_lookup()))
    assert valid["acceptance_status"] == "PASSED"

    lookup = _native_lookup(model_timestamp=(LOCKED + timedelta(minutes=5)).isoformat())
    assert lookup["matches"][0]["is_immutable_pregame"] is True
    held = evaluate_acceptance(_packet(now=after_start, receipt_lookup=lookup))
    assert held["acceptance_status"] == "HOLD"
    assert "RECEIPT_CHRONOLOGY_INVALID" in held["blockers"]


def test_contradictory_nested_receipt_fails_closed():
    nested_false = evaluate_acceptance(
        _packet(receipt_lookup=_receipt(matches=[{"is_immutable_pregame": False}]))
    )
    assert "RECEIPT_NOT_PROVEN_IMMUTABLE_PREGAME" in nested_false["blockers"]
    assert "RECEIPT_LOOKUP_CONTRADICTORY" in nested_false["blockers"]

    contradictions = (
        [{"governed_prediction_id": "pred-other"}],
        [{"prediction": {"source_snapshot_id": "snap-other"}}],
        [{"prediction": {"line": 18.5}}],
        [{"prediction": {"locked_at": SCORED.isoformat()}}],
        [],
        [{"is_immutable_pregame": True}, {"is_immutable_pregame": True}],
        "not-a-list",
    )
    for matches in contradictions:
        held = evaluate_acceptance(_packet(receipt_lookup=_receipt(matches=matches)))
        assert held["acceptance_status"] == "HOLD", matches
        assert "RECEIPT_LOOKUP_CONTRADICTORY" in held["blockers"], matches


def test_receipt_event_start_must_equal_the_snapshot_event_start():
    after_start = (START + timedelta(hours=4)).isoformat()
    for now in (NOW.isoformat(), after_start):
        for shift in (timedelta(hours=1), timedelta(hours=-1), timedelta(seconds=1)):
            held = evaluate_acceptance(
                _packet(
                    now=now,
                    receipt_lookup=_receipt(event_start_time=(START + shift).isoformat()),
                )
            )
            assert held["acceptance_status"] == "HOLD", shift
            assert held["operational"] is False
            assert "RECEIPT_EVENT_START_MISMATCH" in held["blockers"], shift

        for unproven in (None, "", "2026-12-15T18:00:00", "not-a-time"):
            held = evaluate_acceptance(
                _packet(now=now, receipt_lookup=_receipt(event_start_time=unproven))
            )
            assert held["acceptance_status"] == "HOLD", unproven
            assert "RECEIPT_EVENT_START_UNPROVEN" in held["blockers"], unproven

    native = evaluate_acceptance(
        _packet(
            now=after_start,
            receipt_lookup=_native_lookup(
                event_start_time=(START + timedelta(hours=1)).isoformat()
            ),
        )
    )
    assert "RECEIPT_EVENT_START_MISMATCH" in native["blockers"]


def test_same_kickoff_instant_in_another_offset_passes():
    eastern = START.astimezone(timezone(timedelta(hours=-5))).isoformat()
    accepted = evaluate_acceptance(
        _packet(receipt_lookup=_receipt(event_start_time=eastern))
    )
    assert accepted["acceptance_status"] == "PASSED"


def test_lock_at_kickoff_is_not_pregame():
    after_start = (START + timedelta(hours=4)).isoformat()
    lookup = _native_lookup(locked_at=START.isoformat())
    assert lookup["matches"][0]["is_immutable_pregame"] is True
    held = evaluate_acceptance(_packet(now=after_start, receipt_lookup=lookup))
    assert held["acceptance_status"] == "HOLD"
    assert "RECEIPT_CHRONOLOGY_INVALID" in held["blockers"]


def test_packet_event_start_must_agree_with_the_snapshot():
    held = evaluate_acceptance(
        _packet(event_start_time=(START + timedelta(hours=1)).isoformat())
    )
    assert held["acceptance_status"] == "HOLD"
    assert "SNAPSHOT_EVENT_START_MISMATCH" in held["blockers"]
