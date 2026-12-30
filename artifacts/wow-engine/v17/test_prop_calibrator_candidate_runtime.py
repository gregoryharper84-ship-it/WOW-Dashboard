import math
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from v17 import prop_calibrator_candidate_runtime as runtime

ARTIFACT = {"sport": "NFL", "stat_type": "ANYTIME_TD", "can_execute": False}
START = datetime(2026, 9, 1, 12, tzinfo=timezone.utc)


def cohort_inputs():
    predictions, outcomes = [], {}
    for i in range(300):
        event = START + timedelta(days=i // 10)
        model = event - timedelta(hours=1)
        predictions.append(dict(
            prediction_id=str(i), event_id=str(i // 10), player=str(i), line=0.5,
            direction="MORE", source_snapshot_id="snapshot", locked_at=model.isoformat(),
            model_timestamp=model.isoformat(), event_start_time=event.isoformat(),
            raw_model_probability=0.3 + 0.04 * (i % 10), **ARTIFACT,
        ))
        outcomes[str(i)] = dict(
            hit=i % 2 == 1, settlement_timestamp=(event + timedelta(hours=3)).isoformat(),
            created_at=(event + timedelta(hours=4)).isoformat(),
        )
    return predictions, outcomes


def cohort(**changes):
    predictions, outcomes = cohort_inputs()
    outcomes["0"].update(changes)
    return runtime.build_independent_raw_observations(predictions, outcomes)[0]


def check_block(rows, reason):
    with patch.object(runtime, "phase_b_platt") as fit, patch.object(runtime, "phase_c_fit_isotonic") as iso:
        packet = runtime.build_calibrator_candidate_packet(ARTIFACT, rows)
        fit.assert_not_called()
        iso.assert_not_called()
    assert reason in packet.blockers
    assert len(packet.evidence_hash) == 64
    assert not any((packet.certification_review_packet_ready, packet.probability_publishable,
                    packet.rank_eligible, packet.can_execute, packet.candidate_parameters))
    return packet


def spy_fit(rows, **kwargs):
    """Build a packet and return it with the (raw, outcome) rows each production fit received."""
    real, fitted = runtime.phase_b_platt, []
    with patch.object(runtime, "phase_b_platt", side_effect=lambda raw, y, *a: (fitted.append(len(raw)), real(raw, y, *a))[1]):
        packet = runtime.build_calibrator_candidate_packet(ARTIFACT, rows, **kwargs)
    return packet, fitted


def test_outer_late_label_is_purged_from_training_only():
    rows = cohort(created_at=(START + timedelta(days=24, minutes=-30)).isoformat())
    packet, fitted = spy_fit(rows)
    assert (packet.training_n, packet.holdout_n, fitted) == (239, 60, [239])
    assert packet.purged_prediction_ids == ("0",)
    assert packet.independent_settled_n == 300
    assert packet.split_policy == "AS_OF_PURGED_SPLIT_V1"


def test_inner_late_label_leaves_only_the_windows_that_forecast_before_it():
    rows = cohort(created_at=(START + timedelta(days=4, hours=-1)).isoformat())
    packet, fitted = spy_fit(rows)
    assert packet.purged_prediction_ids == () and fitted == [240]
    assert [packet.inner_windows[f"fold_{f}"]["purged_n"] for f in range(1, 6)] == [1, 0, 0, 0, 0]
    assert [packet.inner_windows[f"fold_{f}"]["training_n"] for f in range(1, 6)] == [39, 80, 120, 160, 200]


def test_late_label_values_cannot_reach_any_fit_or_metric():
    """Flip every late outcome: nothing but the evidence digest may move."""
    late = {str(i) for i in range(30)}
    recorded = (START + timedelta(days=24)).isoformat()

    def packet(flip):
        predictions, outcomes = cohort_inputs()
        for key in late:
            outcomes[key].update(settlement_timestamp=recorded, created_at=recorded)
            if flip:
                outcomes[key]["hit"] = not outcomes[key]["hit"]
        return runtime.build_calibrator_candidate_packet(
            ARTIFACT, runtime.build_independent_raw_observations(predictions, outcomes)[0])

    before, after = packet(False), packet(True)
    assert set(before.purged_prediction_ids) == late and before.training_n == 210
    for name in ("candidate_parameters", "calibrated_holdout_metrics", "raw_holdout_metrics", "fit_oof_metrics"):
        assert getattr(before, name) == getattr(after, name)
    assert before.evidence_hash != after.evidence_hash


def test_too_few_available_labels_blocks_before_fitting():
    predictions, outcomes = cohort_inputs()
    for row in outcomes.values():  # Everything graded in one batch after the last game.
        row["created_at"] = row["settlement_timestamp"] = (START + timedelta(days=40)).isoformat()
    rows = runtime.build_independent_raw_observations(predictions, outcomes)[0]
    check_block(rows, "CALIBRATOR_CANDIDATE_SPLIT_NOT_MATURE")


def test_holdout_steps_down_until_enough_labels_were_available():
    predictions, outcomes = cohort_inputs()
    batch = (START + timedelta(days=25)).isoformat()
    for i in range(100, 240):  # 100 labels on time; 140 arrive after the first six-day holdout cut.
        outcomes[str(i)].update(settlement_timestamp=batch, created_at=batch)
    never = (START + timedelta(days=40)).isoformat()
    outcomes["0"].update(settlement_timestamp=never, created_at=never)
    packet, fitted = spy_fit(runtime.build_independent_raw_observations(predictions, outcomes)[0])
    assert (packet.training_n, packet.holdout_n, fitted) == (259, 40, [259])
    assert packet.purged_prediction_ids == ("0",)


def test_isotonic_needs_every_inner_window_to_be_evaluable():
    with patch.object(runtime, "PHASE_C_MIN_N", 200), patch.object(runtime, "PHASE_C_MIN_PER_REGION", 0), \
            patch.object(runtime, "phase_c_fit_isotonic") as iso:
        packet = runtime.build_calibrator_candidate_packet(ARTIFACT, cohort())
        iso.assert_not_called()
    assert packet.selected_method == "PLATT_TIME_SPLIT_V1"
    assert [w["evaluable"] for w in packet.inner_windows.values()] == [False, False, False, False, True]


def test_valid_replay():
    packet = runtime.build_calibrator_candidate_packet(ARTIFACT, cohort())
    assert packet.selected_method == "PLATT_TIME_SPLIT_V1"
    assert packet.candidate_parameters == pytest.approx({"a": 0.06454904114913307, "b": 0.762950362947354})
    assert packet.calibrated_holdout_metrics["brier"] == pytest.approx(0.2422848664747856)


@pytest.mark.parametrize("clock", ["created_at", "settlement_timestamp"])
@pytest.mark.parametrize("bad", [None, "invalid", "2026-09-01T16:00:00", START.isoformat()])
def test_invalid_outcome_clock(clock, bad):
    packet = check_block(cohort(**{clock: bad}), "INVALID_LABEL_CHRONOLOGY")
    assert packet.label_violations == {"invalid_chronology": ("0",)}
    assert packet.independent_settled_n == 300


def test_strict_outer_boundary_and_digest():
    cutoff = START + timedelta(days=24, hours=-1)
    local = cutoff.astimezone(timezone(timedelta(hours=-4))).isoformat()
    exact, _ = spy_fit(cohort(created_at=local))
    earlier, _ = spy_fit(cohort(created_at=(cutoff - timedelta(seconds=1)).isoformat()))
    assert exact.purged_prediction_ids == ("0",) and earlier.purged_prediction_ids == ()
    assert exact.evidence_hash != earlier.evidence_hash


def test_small_split_keeps_ids_and_digest():
    rows = cohort()[1:231]  # Adjacent boundaries give 199/31 and 209/21.
    packet = check_block(rows, "CALIBRATOR_CANDIDATE_SPLIT_NOT_MATURE")
    assert packet.blocked_prediction_ids == tuple(row.prediction_id for row in rows)


def test_missing_forecast_or_event_blocks():
    from dataclasses import replace

    for clock in ("model_timestamp", "event_start_time"):
        rows = cohort()
        rows[0] = replace(rows[0], **{clock: ""})
        check_block(rows, "INVALID_LABEL_CHRONOLOGY")


def test_outcome_projection():
    from unittest.mock import MagicMock

    db = MagicMock()
    runtime._outcome_map(db, ["0"])
    projection = db.table.return_value.select.call_args.args[0].split(",")
    assert {"settlement_timestamp", "created_at"} <= set(projection)


def test_latest_refresh_uses_absolute_time():
    predictions, outcomes = cohort_inputs()
    latest = dict(predictions[0], prediction_id="latest", model_timestamp="2026-09-01T06:30:00-05:00",
                  locked_at="2026-09-01T06:30:00-05:00")  # 11:30Z, after the 11:00Z refresh.
    late = START + timedelta(days=24)
    outcomes["latest"] = dict(outcomes["0"], settlement_timestamp=(late - timedelta(minutes=1)).isoformat(),
                              created_at=late.isoformat())
    rows = runtime.build_independent_raw_observations([latest, *predictions], outcomes)[0]
    packet, _ = spy_fit(rows)
    assert packet.purged_prediction_ids == ("latest",)


def test_gated_packets_have_their_own_evidence_version():
    # V1 had no label-availability gate, V2 blocked instead of purging, and V3
    # still trained on forecasts scored after their lock.
    packet = runtime.build_calibrator_candidate_packet(ARTIFACT, cohort())
    assert packet.evidence_version == "V17_PROP_CALIBRATOR_CANDIDATE_EVIDENCE_V4"


def test_isotonic_and_platt_are_compared_on_the_same_as_of_windows():
    with patch.object(runtime, "PHASE_B_MIN_N", 30), patch.object(runtime, "PHASE_C_MIN_N", 200), \
            patch.object(runtime, "PHASE_C_MIN_PER_REGION", 0), \
            patch.object(runtime, "phase_c_promote", return_value=True) as promote:
        packet = runtime.build_calibrator_candidate_packet(ARTIFACT, cohort())
    isotonic, platt = promote.call_args.args
    assert packet.selected_method == "ISOTONIC_V1"
    assert packet.fit_oof_metrics["brier"] == isotonic.brier != platt.brier


def ready_check(*, calibrated_brier, calibrated_log_loss):
    """Build a packet whose holdout metrics are fixed and always beat the raw model."""
    raw = dict(brier=0.30, log_loss=0.80, ece=0.20, calibration_bias=0.1)
    calibrated = dict(brier=calibrated_brier, log_loss=calibrated_log_loss, ece=0.05, calibration_bias=0.0)
    with patch.object(runtime, "_as_of_oof_metrics", return_value=None), \
            patch.object(runtime, "_metrics", side_effect=[raw, calibrated]):
        return runtime.build_calibrator_candidate_packet(ARTIFACT, cohort())


def test_beating_the_raw_model_is_not_enough_without_beating_a_coin_flip():
    ln2 = math.log(2)
    for brier, log_loss in ((0.2507, 0.6946), (0.25, 0.69), (0.24, ln2)):  # Worse, then equal on each metric.
        packet = ready_check(calibrated_brier=brier, calibrated_log_loss=log_loss)
        assert packet.status == "CALIBRATOR_CANDIDATE_HOLDOUT_BLOCKED"
        assert packet.blockers == ("UNTOUCHED_HOLDOUT_NOT_BETTER_THAN_COIN_FLIP",)
        assert packet.certification_review_packet_ready is False
    packet = ready_check(calibrated_brier=0.2499, calibrated_log_loss=0.6930)
    assert packet.blockers == () and packet.certification_review_packet_ready is True


def test_frozen_receiving_yards_cohort_is_held_by_the_coin_flip_floor():
    from v17.research.prop_asof_split_20261216 import replay

    packet = runtime.build_calibrator_candidate_packet(
        {"sport": "NFL", "stat_type": "RECEIVING_YARDS", "can_execute": False}, replay.load("RECEIVING_YARDS"))
    assert (packet.training_n, len(packet.purged_prediction_ids), packet.holdout_n) == (261, 0, 73)
    assert packet.blockers == ("UNTOUCHED_HOLDOUT_NOT_BETTER_THAN_COIN_FLIP",)
