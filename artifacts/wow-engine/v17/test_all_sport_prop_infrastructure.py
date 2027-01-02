from __future__ import annotations

from datetime import datetime, timedelta, timezone

from v17.all_sport_prop_infrastructure import (
    LIFECYCLE_STAGES,
    SPORT_ADAPTERS,
    STAGE_FAILURE,
    STAGE_HOLD,
    STAGE_SUCCESS,
    assess_lifecycle_request,
    build_all_sport_prop_inventory,
    pregame_evidence_blocker,
    reconcile_exact_once,
    report_forward_cohort,
    sport_adapter,
    thesis_key,
)
from v17.cross_sport_certification_inventory import CERTIFICATION_SPORTS
from v17.prop_capability_manifest import DECLARED_PROP_LANES
from v17.prop_route_lifecycle import hydration_route_registered


DECLARED_PROP_SPORTS = (
    "NFL",
    "NBA",
    "MLB",
    "NHL",
    "NCAAF",
    "NCAAB",
    "WNBA",
    "SOCCER",
    "TENNIS",
    "PGA",
    "MMA",
    "BOXING",
)


def test_every_declared_sport_has_an_adapter_preserving_identity_and_opportunity_fields() -> None:
    assert set(CERTIFICATION_SPORTS) <= set(SPORT_ADAPTERS)
    for sport in DECLARED_PROP_SPORTS:
        adapter = sport_adapter(sport)
        assert adapter.sport == sport
        assert adapter.official_event_id_fields
        assert adapter.player_identity_fields
        assert adapter.exact_line_identity_fields
        assert adapter.opportunity_evidence_fields
        assert adapter.can_execute is False
    assert sport_adapter("GOLF").sport == "PGA"
    assert "minutes" in sport_adapter("NBA").opportunity_evidence_fields
    assert "snaps" in sport_adapter("NFL").opportunity_evidence_fields
    assert "batting_order" in sport_adapter("MLB").opportunity_evidence_fields
    assert "ice_time" in sport_adapter("NHL").opportunity_evidence_fields
    assert "shot_opportunities" in sport_adapter("SOCCER").opportunity_evidence_fields
    assert "surface" in sport_adapter("TENNIS").opportunity_evidence_fields


def test_hydration_registration_matches_existing_exact_route_hydrators() -> None:
    assert hydration_route_registered("NBA", "POINTS") is True
    assert hydration_route_registered("NBA", "REBOUNDS_ASSISTS") is True
    assert hydration_route_registered("NBA", "FANTASY_SCORE") is False
    assert hydration_route_registered("WNBA", "PRA") is True
    assert hydration_route_registered("WNBA", "FANTASY_SCORE") is False
    assert hydration_route_registered("NFL", "PASSING_YARDS") is True
    assert hydration_route_registered("NFL", "TARGETS") is False
    assert hydration_route_registered("MLB", "PITCHER_STRIKEOUTS") is True
    assert hydration_route_registered("NHL", "POINTS") is False
    assert pregame_evidence_blocker("NBA", "POINTS") == "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
    assert pregame_evidence_blocker("WNBA", "PRA") is None
    assert pregame_evidence_blocker("NHL", "POINTS") == "EXACT_ROUTE_HYDRATION_REQUIRED"


def test_inventory_covers_every_declared_route_without_production_upgrade() -> None:
    inventory = build_all_sport_prop_inventory()
    assert inventory["sport_n"] == len(CERTIFICATION_SPORTS) == 13
    assert inventory["production_registered_n"] == 0
    assert inventory["automatic_certification"] is False
    assert inventory["automatic_promotion"] is False
    assert inventory["probability_publishable"] is False
    assert inventory["can_execute"] is False

    route_keys = {(row["sport"], row["stat_type"]) for row in inventory["routes"] if row["stat_type"] != "__SPORT_PROP_CATEGORY_INVENTORY__"}
    assert route_keys == set(DECLARED_PROP_LANES)
    assert {row["sport"] for row in inventory["routes"]} == set(CERTIFICATION_SPORTS)

    by_key = {(row["sport"], row["stat_type"]): row for row in inventory["routes"]}
    nba_points = by_key[("NBA", "POINTS")]
    assert nba_points["hydration_availability"] == "REGISTERED"
    assert nba_points["pregame_evidence_availability"] == "BLOCKED"
    assert nba_points["pregame_evidence_blocker"] == "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
    assert nba_points["declared_lane_status"] == "CANDIDATE_ONLY"
    assert nba_points["publication_allowed"] is False
    assert nba_points["production_registration"] == "NOT_PRODUCTION_REGISTERED"
    assert "NBA_SCALAR_CANDIDATE_NOT_PROMOTED" in nba_points["blockers"]
    assert nba_points["scoring_availability"] == "COLLECTOR_AVAILABLE"

    wnba_pra = by_key[("WNBA", "PRA")]
    assert wnba_pra["hydration_availability"] == "REGISTERED"
    assert wnba_pra["settlement_availability"] == "OFFICIAL_SETTLEMENT_ADAPTER_READY"

    nfl_pass = by_key[("NFL", "PASSING_YARDS")]
    assert nfl_pass["hydration_availability"] == "REGISTERED"
    assert nfl_pass["settlement_availability"] == "OFFICIAL_SETTLEMENT_ADAPTER_READY"

    mlb_k = by_key[("MLB", "PITCHER_STRIKEOUTS")]
    assert mlb_k["hydration_availability"] == "REGISTERED"
    assert mlb_k["settlement_availability"] == "OFFICIAL_SETTLEMENT_ADAPTER_READY"
    assert mlb_k["production_registration"] == "NOT_PRODUCTION_REGISTERED"

    mlb_1ip = by_key[("MLB", "1ST_INNING_PITCHES_THROWN")]
    assert mlb_1ip["hydration_availability"] == "NOT_REGISTERED"
    assert mlb_1ip["scoring_availability"] == "SEPARATE_CONTRACT"
    assert mlb_1ip["settlement_availability"] == "OFFICIAL_SETTLEMENT_ADAPTER_READY"

    nhl_points = by_key[("NHL", "POINTS")]
    assert nhl_points["fitted_artifact_availability"] == "FITTED_MODEL_BUILD_REQUIRED"
    assert nhl_points["hydration_availability"] == "NOT_REGISTERED"
    assert nhl_points["exact_blocker"] == "PROP_FITTED_SPECIALIST_BUILD_REQUIRED"
    assert nhl_points["can_execute"] is False

    cricket = next(row for row in inventory["routes"] if row["sport"] == "CRICKET")
    assert cricket["stat_type"] == "BATTER_RUNS"
    assert all(row["can_execute"] is False for row in inventory["routes"])
    assert all(summary["production_registered_n"] == 0 for summary in inventory["sports"])

    scoped = build_all_sport_prop_inventory(sports=["NFL"])
    assert scoped["sport_n"] == 1
    assert {row["sport"] for row in scoped["routes"]} == {"NFL"}
    assert scoped["route_n"] == sum(1 for sport, _stat in DECLARED_PROP_LANES if sport == "NFL")
    assert scoped["production_registered_n"] == 0
    assert scoped["can_execute"] is False


def _success_payload(**overrides):
    start = datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc)
    captured = start - timedelta(hours=2)
    payload = {
        "sport": "NFL",
        "stat_type": "PASSING_YARDS",
        "event_id": "2026_15_KC_BUF",
        "player": "Test Passer",
        "expected_player": "Test Passer",
        "line": 274.5,
        "offered_line": 274.5,
        "captured_at": captured.isoformat(),
        "event_start_time": start.isoformat(),
        "evidence_status": "PASS",
        "calibrated_probability": 0.57,
        "calibrated_lower_bound": 0.51,
        "settlement_status": "HIT",
        "terminal_receipt_ok": True,
    }
    payload.update(overrides)
    return payload


def test_lifecycle_success_path_still_holds_independent_certification() -> None:
    result = assess_lifecycle_request(_success_payload())
    assert set(result["stages"]) == set(LIFECYCLE_STAGES)
    assert result["stages"]["OFFICIAL_EVENT_AND_PLAYER_IDENTITY"]["status"] == STAGE_SUCCESS
    assert result["stages"]["SCORING_AND_CALIBRATION"]["status"] == STAGE_SUCCESS
    assert result["stages"]["CALIBRATED_LOWER_BOUND_PRESERVATION"]["status"] == STAGE_SUCCESS
    assert result["stages"]["OFFICIAL_OUTCOME_SETTLEMENT"]["status"] == STAGE_SUCCESS
    assert result["stages"]["INDEPENDENT_CERTIFICATION_HANDOFF"]["status"] == STAGE_HOLD
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert result["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_lifecycle_fail_closed_regression_cases() -> None:
    cases = [
        (_success_payload(offered_line=275.5), "EXACT_PROP_AND_LINE_VALIDATION", STAGE_FAILURE, "EXACT_LINE_MISMATCH"),
        (_success_payload(player="Wrong Player"), "OFFICIAL_EVENT_AND_PLAYER_IDENTITY", STAGE_FAILURE, "PLAYER_IDENTITY_MISMATCH"),
        (_success_payload(captured_at="2026-12-20T01:00:00+00:00"), "POINT_IN_TIME_PREGAME_EVIDENCE", STAGE_HOLD, "EVENT_ALREADY_STARTED"),
        (_success_payload(event_status="POSTPONED"), "POINT_IN_TIME_PREGAME_EVIDENCE", STAGE_HOLD, "EVENT_POSTPONED"),
        (_success_payload(lineup_changed_after_capture=True), "POINT_IN_TIME_PREGAME_EVIDENCE", STAGE_HOLD, "LATE_LINEUP_CHANGE"),
        (_success_payload(evidence_status="FAIL"), "POINT_IN_TIME_PREGAME_EVIDENCE", STAGE_HOLD, "MISSING_EVIDENCE"),
        (_success_payload(duplicate_prediction=True), "IMMUTABLE_PREDICTION_PERSISTENCE", STAGE_HOLD, "DUPLICATE_PREDICTION"),
        (_success_payload(duplicate_settlement=True), "OFFICIAL_OUTCOME_SETTLEMENT", STAGE_HOLD, "DUPLICATE_SETTLEMENT"),
        (_success_payload(settlement_status="PUSH"), "OFFICIAL_OUTCOME_SETTLEMENT", STAGE_HOLD, "VOID_OR_PUSH_EXCLUDED_FROM_HIT_METRICS"),
        (_success_payload(provider_outage=True), "POINT_IN_TIME_PREGAME_EVIDENCE", STAGE_HOLD, "PROVIDER_OUTAGE"),
        (_success_payload(stale_model_artifact=True), "FITTED_SPECIALIST_ROUTING", STAGE_HOLD, "STALE_MODEL_ARTIFACT"),
        (_success_payload(calibration_failed=True), "SCORING_AND_CALIBRATION", STAGE_FAILURE, "CALIBRATION_FAILURE"),
        (_success_payload(terminal_receipt_ok=False), "TERMINAL_REDUCER_RECEIPT", STAGE_HOLD, "TERMINAL_RECEIPT_FAILURE"),
        (_success_payload(sport="NHL", stat_type="POINTS"), "FITTED_SPECIALIST_ROUTING", STAGE_HOLD, "PROP_FITTED_SPECIALIST_BUILD_REQUIRED"),
        (
            _success_payload(
                sport="MMA",
                stat_type="SIGNIFICANT_STRIKES",
                player=None,
                expected_player=None,
                fighter="Fighter A",
                expected_fighter="Fighter A",
            ),
            "FITTED_SPECIALIST_ROUTING",
            STAGE_HOLD,
            "PROP_FITTED_SPECIALIST_BUILD_REQUIRED",
        ),
    ]
    for payload, stage, status, blocker in cases:
        result = assess_lifecycle_request(payload)
        assert result["stages"][stage]["status"] == status, (stage, result["stages"][stage])
        assert result["stages"][stage]["blocker"] == blocker
        assert result["can_execute"] is False
        assert result["probability_publishable"] is False


def test_exact_once_reconciliation_conserves_rows_and_independent_theses() -> None:
    rows = [
        {
            "prediction_id": "p1",
            "settlement_id": "s1",
            "sport": "NFL",
            "event_id": "g1",
            "player": "A",
            "stat_type": "PASSING_YARDS",
            "line": 250.5,
            "direction": "MORE",
            "settlement_status": "HIT",
        },
        {
            "prediction_id": "p2",
            "settlement_id": "s2",
            "sport": "NFL",
            "event_id": "g1",
            "player": "A",
            "stat_type": "PASSING_YARDS",
            "line": 250.5,
            "direction": "LESS",
            "settlement_status": "MISS",
        },
        {
            "prediction_id": "p1",
            "settlement_id": "s3",
            "sport": "NFL",
            "event_id": "g1",
            "player": "A",
            "stat_type": "PASSING_YARDS",
            "line": 250.5,
            "direction": "MORE",
            "settlement_status": "HIT",
        },
        {
            "prediction_id": "p3",
            "settlement_id": "s1",
            "sport": "NFL",
            "event_id": "g2",
            "player": "B",
            "stat_type": "RUSHING_YARDS",
            "line": 70.5,
            "direction": "MORE",
            "settlement_status": "MISS",
        },
        {
            "prediction_id": "p4",
            "sport": "NFL",
            "event_id": "g3",
            "player": "C",
            "stat_type": "RECEIVING_YARDS",
            "line": 60.5,
            "direction": "MORE",
            "settlement_status": "UNSETTLED",
        },
    ]
    result = reconcile_exact_once(rows)
    assert result["conservation_holds"] is True
    assert result["rows_in"] == result["rows_accounted"] == 5
    assert result["independent_thesis_n"] == 3
    assert result["disposition_counts"]["RECONCILED"] == 1
    assert result["disposition_counts"]["DIRECTION_TWIN"] == 1
    assert result["disposition_counts"]["DUPLICATE_PREDICTION"] == 1
    assert result["disposition_counts"]["DUPLICATE_SETTLEMENT"] == 1
    assert result["disposition_counts"]["UNSETTLED"] == 1
    assert result["can_execute"] is False

    pending = reconcile_exact_once(
        [
            {
                "prediction_id": "p-pending",
                "sport": "NFL",
                "event_id": "g-pending",
                "player": "A",
                "stat_type": "PASSING_YARDS",
                "line": 250,
                "settlement_status": "PENDING",
            },
            {
                "prediction_id": "p-error",
                "sport": "NFL",
                "event_id": "g-error",
                "player": "B",
                "stat_type": "RUSHING_YARDS",
                "line": 70.5,
                "settlement_status": "ERROR",
            },
        ]
    )
    assert pending["disposition_counts"]["UNSETTLED"] == 1
    assert pending["disposition_counts"]["UNRECONCILED"] == 1
    assert "RECONCILED" not in pending["disposition_counts"]

    recovered = reconcile_exact_once(
        [
            {
                "sport": "NFL",
                "event_id": "g-recover",
                "player": "A",
                "stat_type": "PASSING_YARDS",
                "line": 250.0,
                "settlement_status": "HIT",
            },
            {
                "prediction_id": "p-recover",
                "settlement_id": "s-recover",
                "sport": "NFL",
                "event_id": "g-recover",
                "player": "a",
                "stat_type": "PASSING_YARDS",
                "line": 250,
                "settlement_status": "HIT",
            },
        ]
    )
    assert recovered["rows"][0]["disposition"] == "UNRECONCILED"
    assert recovered["rows"][1]["disposition"] == "RECONCILED"
    assert recovered["independent_thesis_n"] == 1


def test_forward_cohort_uses_chronology_and_never_certifies_thin_samples() -> None:
    start = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    rows = []
    for index in range(12):
        event_start = start + timedelta(days=index)
        rows.append(
            {
                "sport": "MLB",
                "event_id": f"g{index}",
                "player": "Pitcher",
                "stat_type": "PITCHER_STRIKEOUTS",
                "line": 5.5,
                "model_timestamp": (event_start - timedelta(hours=3)).isoformat(),
                "event_start_time": event_start.isoformat(),
                "calibrated_probability": 0.6,
                "calibrated_lower_bound": 0.52,
                "settlement_status": "HIT" if index % 2 == 0 else "MISS",
            }
        )
    rows.append(
        {
            "sport": "MLB",
            "event_id": "late",
            "player": "Pitcher",
            "stat_type": "PITCHER_STRIKEOUTS",
            "line": 5.5,
            "model_timestamp": start.isoformat(),
            "event_start_time": start.isoformat(),
            "calibrated_probability": 0.6,
            "settlement_status": "HIT",
        }
    )
    rows.append(
        {
            "sport": "MLB",
            "event_id": "g0",
            "player": "Pitcher",
            "stat_type": "PITCHER_STRIKEOUTS",
            "line": 5.5,
            "model_timestamp": (start - timedelta(hours=3)).isoformat(),
            "event_start_time": start.isoformat(),
            "calibrated_probability": 0.61,
            "settlement_status": "HIT",
        }
    )
    rows.append(
        {
            "sport": "MLB",
            "event_id": "voided",
            "player": "Pitcher",
            "stat_type": "PITCHER_STRIKEOUTS",
            "line": 5.5,
            "model_timestamp": (start - timedelta(hours=3)).isoformat(),
            "event_start_time": start.isoformat(),
            "calibrated_probability": 0.6,
            "settlement_status": "VOID",
        }
    )
    report = report_forward_cohort(rows)
    assert report["independent_sample_n"] == 12
    assert report["train_n"] == 10
    assert report["holdout_n"] == 2
    assert report["duplicate_independent_thesis_n"] == 1
    assert report["exclusions"]["CHRONOLOGY_VIOLATION"] == 1
    assert report["exclusions"]["VOID_OR_PUSH_EXCLUDED_FROM_HIT_METRICS"] == 1
    assert report["thin_sample"] is True
    assert report["certification_eligible"] is False
    assert report["thin_sample_blocker"] == "THIN_SAMPLE_HOLD"
    assert report["automatic_certification"] is False
    assert report["train_metrics"]["brier"] is not None
    assert report["holdout_metrics"]["log_loss"] is not None
    assert report["can_execute"] is False


def test_thesis_identity_normalizes_line_case_and_combat_fighter() -> None:
    assert thesis_key(
        {"sport": "NFL", "event_id": "g", "player": "A", "stat_type": "PASSING_YARDS", "line": 250}
    ) == thesis_key(
        {"sport": "NFL", "event_id": "g", "player": "a", "stat_type": "PASSING_YARDS", "line": 250.0}
    )
    assert thesis_key(
        {"sport": "MMA", "event_id": "f1", "fighter": "Fighter A", "stat_type": "SIGNIFICANT_STRIKES", "line": 40.5}
    ) is not None


def test_combat_identity_accepts_declared_fighter_field() -> None:
    start = datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc)
    result = assess_lifecycle_request(
        {
            "sport": "MMA",
            "stat_type": "SIGNIFICANT_STRIKES",
            "event_id": "fight-1",
            "fighter": "Fighter A",
            "expected_fighter": "Fighter A",
            "line": 40.5,
            "offered_line": 40.5,
            "captured_at": (start - timedelta(hours=2)).isoformat(),
            "event_start_time": start.isoformat(),
            "evidence_status": "PASS",
        }
    )
    assert result["stages"]["OFFICIAL_EVENT_AND_PLAYER_IDENTITY"]["status"] == STAGE_SUCCESS
    assert result["can_execute"] is False


def test_forward_cohort_keeps_later_settled_row_and_rejects_invalid_probability() -> None:
    start = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    unsettled_then_settled = [
        {
            "sport": "MLB",
            "event_id": "g0",
            "player": "Pitcher",
            "stat_type": "PITCHER_STRIKEOUTS",
            "line": 5.5,
            "model_timestamp": (start - timedelta(hours=3)).isoformat(),
            "event_start_time": start.isoformat(),
            "settlement_status": "UNSETTLED",
        },
        {
            "sport": "MLB",
            "event_id": "g0",
            "player": "pitcher",
            "stat_type": "PITCHER_STRIKEOUTS",
            "line": "5.50",
            "model_timestamp": (start - timedelta(hours=2)).isoformat(),
            "event_start_time": start.isoformat(),
            "calibrated_probability": 0.6,
            "settlement_status": "HIT",
        },
    ]
    report = report_forward_cohort(unsettled_then_settled)
    assert report["independent_sample_n"] == 1
    assert report["unmatched_outcome_n"] == 1

    invalid = report_forward_cohort(
        [
            {
                "sport": "MLB",
                "event_id": "g1",
                "player": "Pitcher",
                "stat_type": "PITCHER_STRIKEOUTS",
                "line": 5.5,
                "model_timestamp": (start - timedelta(hours=3)).isoformat(),
                "event_start_time": start.isoformat(),
                "calibrated_probability": "bad",
                "settlement_status": "HIT",
            },
            {
                "sport": "MLB",
                "event_id": "g2",
                "player": "Pitcher",
                "stat_type": "PITCHER_STRIKEOUTS",
                "line": 5.5,
                "model_timestamp": (start - timedelta(hours=3)).isoformat(),
                "event_start_time": start.isoformat(),
                "calibrated_probability": 1.5,
                "settlement_status": "MISS",
            },
        ]
    )
    assert invalid["independent_sample_n"] == 0
    assert invalid["exclusions"]["INVALID_CALIBRATED_PROBABILITY"] == 2
    assert invalid["can_execute"] is False
