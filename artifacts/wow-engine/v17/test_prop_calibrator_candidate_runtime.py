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


def test_outer_late_label():
    rows = cohort(created_at=(START + timedelta(days=24, minutes=-30)).isoformat())
    packet = check_block(rows, "OUTER_TRAINING_LABEL_UNAVAILABLE")
    assert (packet.training_n, packet.holdout_n) == (240, 60)
    assert packet.label_violations["outer"] == ("0",)


def test_inner_late_label():
    rows = cohort(created_at=(START + timedelta(days=4, hours=-1)).isoformat())
    packet = check_block(rows, "INNER_TRAINING_LABEL_UNAVAILABLE")
    assert packet.label_violations == {"fold_1": ("0",)}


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
    rows = cohort(created_at=cutoff.astimezone(timezone(timedelta(hours=-4))).isoformat())
    exact = check_block(rows, "OUTER_TRAINING_LABEL_UNAVAILABLE")
    later = check_block(cohort(created_at=(cutoff + timedelta(seconds=1)).isoformat()),
                        "OUTER_TRAINING_LABEL_UNAVAILABLE")
    assert exact.evidence_hash != later.evidence_hash
    assert len(exact.label_violations) == 6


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
    packet = check_block(rows, "OUTER_TRAINING_LABEL_UNAVAILABLE")
    assert packet.label_violations["outer"] == ("latest",)


def test_gated_packets_have_their_own_evidence_version():
    # V1 packets were fitted without the label-availability gate.
    packet = runtime.build_calibrator_candidate_packet(ARTIFACT, cohort())
    assert packet.evidence_version == "V17_PROP_CALIBRATOR_CANDIDATE_EVIDENCE_V2"
