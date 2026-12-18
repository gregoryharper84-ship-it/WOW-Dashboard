from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import pytest

from ncaaf_three_way_trainer import train_calibrate_test, candidate_clears_research_screen
from ncaaf_trainer import FEATURES, TrainingRow, NCAAFTrainingError


def manifest_hash(index: int) -> str:
    return sha256(f"manifest-{index}".encode()).hexdigest()


def make_rows(n=300):
    start = datetime(2022, 8, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        signal = ((i % 20) - 9.5) / 5.0
        home_won = (signal + (0.25 if i % 3 else -0.25)) > 0
        features = {name: 0.0 for name in FEATURES}
        features["power_delta"] = signal
        features["off_epa_delta"] = signal * 0.4
        features["def_epa_delta"] = -signal * 0.2
        features["neutral_site"] = float(i % 7 == 0)
        kickoff = start + timedelta(days=i)
        rows.append(TrainingRow(
            event_start_time=kickoff.isoformat(),
            feature_as_of=(kickoff - timedelta(hours=12)).isoformat(),
            home_won=home_won,
            features=features,
            official_event_id=f"evt-{i}",
            label_settled_at=(kickoff + timedelta(hours=3)).isoformat(),
            feature_row_id=f"feature-row-{i}",
            feature_source_manifest_sha256=manifest_hash(i),
        ))
    return rows


def replace_row(row: TrainingRow, **changes) -> TrainingRow:
    values = {
        "event_start_time": row.event_start_time,
        "feature_as_of": row.feature_as_of,
        "home_won": row.home_won,
        "features": row.features,
        "official_event_id": row.official_event_id,
        "label_settled_at": row.label_settled_at,
        "feature_row_id": row.feature_row_id,
        "feature_source_manifest_sha256": row.feature_source_manifest_sha256,
    }
    values.update(changes)
    return TrainingRow(**values)


def test_three_way_lifecycle_keeps_calibration_and_test_disjoint():
    candidate = train_calibrate_test(make_rows())
    assert candidate.metrics.train_n == 180
    assert candidate.metrics.calibration_n == 60
    assert candidate.metrics.test_n == 60
    assert candidate.calibration_end_event < candidate.test_start_event
    assert candidate.calibrator_payload["training_n"] == 60
    assert candidate.probability_publishable is False
    assert candidate.can_execute is False
    assert all(0.0 < b["calibrated_probability"] < 1.0 for b in candidate.calibrator_payload["bins"])


def test_research_screen_never_changes_publication_state():
    candidate = train_calibrate_test(make_rows())
    assert isinstance(candidate_clears_research_screen(candidate), bool)
    assert candidate.probability_publishable is False


def test_three_way_metrics_measure_calibration_bias_and_lower_bound_reliability():
    candidate = train_calibrate_test(make_rows())
    metrics = candidate.metrics
    assert -1.0 <= metrics.raw_test_calibration_bias <= 1.0
    assert -1.0 <= metrics.calibrated_test_calibration_bias <= 1.0
    assert metrics.calibration_bias == pytest.approx(metrics.calibrated_test_calibration_bias)
    assert 0.0 < metrics.calibrated_test_lower_bound_mean < 1.0
    assert -1.0 <= metrics.calibrated_test_lower_bound_reliability_gap <= 1.0
    assert metrics.calibrated_test_lower_bound_ordering_violations == 0


def test_three_way_rejects_small_sample():
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(make_rows(299))
    assert exc.value.code == "NCAAF_THREE_WAY_SAMPLE_INSUFFICIENT"


def test_three_way_rejects_duplicate_official_event_overlap():
    rows = make_rows()
    rows = [
        replace_row(row, official_event_id="evt-shared" if index in {10, 11} else f"evt-{index}")
        for index, row in enumerate(rows)
    ]
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == "NCAAF_TRAINING_EVENT_OVERLAP_DETECTED"


def test_three_way_rejects_same_event_straddling_a_partition_boundary():
    rows = make_rows()
    # The two copies would land on opposite sides of the train/calibration cut.
    rows[179] = replace_row(rows[179], official_event_id=rows[180].official_event_id)
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == "NCAAF_TRAINING_EVENT_OVERLAP_DETECTED"


def test_three_way_requires_event_identity_for_both_directions():
    rows = make_rows()
    rows[0] = replace_row(rows[0], official_event_id=None)
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == "NCAAF_TRAINING_EVENT_IDENTITY_MISSING"


def test_three_way_rejects_leakage():
    rows = make_rows()
    bad = rows[10]
    rows[10] = replace_row(bad, feature_as_of=bad.event_start_time)
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == "NCAAF_TRAINING_LEAKAGE_DETECTED"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"label_settled_at": None}, "NCAAF_TRAINING_LABEL_AS_OF_MISSING"),
        ({"label_settled_at": "not-a-timestamp"}, "NCAAF_TRAINING_LABEL_AS_OF_INVALID"),
        ({"label_settled_at": "2022-08-11T00:00:00"}, "NCAAF_TRAINING_LABEL_AS_OF_INVALID"),
    ],
)
def test_three_way_requires_valid_label_as_of_timestamp(changes, code):
    rows = make_rows()
    rows[10] = replace_row(rows[10], **changes)
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == code


def test_three_way_rejects_label_settled_before_event_start():
    rows = make_rows()
    rows[10] = replace_row(rows[10], label_settled_at=rows[10].event_start_time)
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == "NCAAF_TRAINING_LABEL_BEFORE_EVENT"


def test_three_way_rejects_late_final_label_at_calibration_cutoff():
    rows = make_rows()
    calibration_cutoff = rows[180].event_start_time
    rows[5] = replace_row(rows[5], label_settled_at=calibration_cutoff)
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == "NCAAF_TRAINING_LABEL_NOT_AVAILABLE_BEFORE_CALIBRATION_CUTOFF"


def test_three_way_rejects_corrected_label_after_test_cutoff():
    rows = make_rows()
    test_cutoff = datetime.fromisoformat(rows[240].event_start_time.replace("Z", "+00:00"))
    rows[200] = replace_row(
        rows[200],
        label_settled_at=(test_cutoff + timedelta(minutes=1)).isoformat(),
    )
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == "NCAAF_TRAINING_LABEL_NOT_AVAILABLE_BEFORE_TEST_CUTOFF"


def test_three_way_hash_binds_feature_snapshot_and_label_provenance():
    base = train_calibrate_test(make_rows()).dataset_hash
    mutated_cases = [
        {"feature_row_id": "corrected-feature-row-0"},
        {"feature_source_manifest_sha256": "f" * 64},
        {"label_settled_at": "2022-08-01T04:00:00+00:00"},
        {"home_won": not make_rows()[0].home_won},
    ]
    for changes in mutated_cases:
        rows = make_rows()
        rows[0] = replace_row(rows[0], **changes)
        assert train_calibrate_test(rows).dataset_hash != base


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"feature_row_id": None}, "NCAAF_TRAINING_FEATURE_SNAPSHOT_ID_MISSING"),
        ({"feature_source_manifest_sha256": "bad"}, "NCAAF_TRAINING_SOURCE_MANIFEST_HASH_INVALID"),
    ],
)
def test_three_way_requires_exact_feature_snapshot_identity(changes, code):
    rows = make_rows()
    rows[10] = replace_row(rows[10], **changes)
    with pytest.raises(NCAAFTrainingError) as exc:
        train_calibrate_test(rows)
    assert exc.value.code == code


def test_three_way_partitions_keep_one_event_and_both_directions_together():
    rows = make_rows()
    candidate = train_calibrate_test(rows)
    assert candidate.calibration_start_event == rows[180].event_start_time
    assert candidate.calibration_end_event == rows[239].event_start_time
    assert candidate.test_start_event == rows[240].event_start_time
    # One governed event row carries both home/away directions from home_won.
    train_ids = {row.official_event_id for row in rows[:180]}
    calibration_ids = {row.official_event_id for row in rows[180:240]}
    test_ids = {row.official_event_id for row in rows[240:]}
    assert len(train_ids) == 180 and len(calibration_ids) == 60 and len(test_ids) == 60
    assert train_ids.isdisjoint(calibration_ids)
    assert calibration_ids.isdisjoint(test_ids)
    assert train_ids.isdisjoint(test_ids) and None not in train_ids | calibration_ids | test_ids
