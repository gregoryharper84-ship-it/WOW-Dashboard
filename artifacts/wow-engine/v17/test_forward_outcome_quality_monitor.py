"""Focused unit tests for v17.forward_outcome_quality_monitor."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import time
from typing import Any

import pytest

from v17.forward_outcome_quality_monitor import (
    ANOMALY_INVALID_OUTCOME,
    ANOMALY_INVALID_PROBABILITY,
    AUTHORITY,
    CAN_EXECUTE,
    OutcomeQualityRecord,
    STATUS_INSUFFICIENT_SAMPLE,
    STATUS_OBSERVED_DIAGNOSTIC_ONLY,
    _compute_drift,
    build_outcome_quality_report,
    load_all_readonly_sources,
    main,
)


def _rec(
    p: Any,
    outcome: Any,
    *,
    sport: str = "NFL",
    market: str = "MONEYLINE",
    model_id: str = "nfl-v1",
    push: bool = False,
    void: bool = False,
    lb: Any = None,
    ts: datetime | str | None = None,
    pid: str | None = None,
) -> OutcomeQualityRecord:
    return OutcomeQualityRecord(
        sport=sport,
        market=market,
        model_id=model_id,
        predicted_probability=p,
        outcome=outcome,
        push=push,
        void=void,
        calibrated_lower_bound=lb,
        event_timestamp=ts,
        prediction_id=pid,
    )


def test_hand_computed_brier_log_loss_ece_and_skill():
    # 4 exact observations:
    # Bin 2 ([0.2, 0.3)): p=0.25, y=0 (1 row) -> |0 - 0.25| = 0.25
    # Bin 7 ([0.7, 0.8)): (0.75, 1), (0.75, 1), (0.75, 0) -> mean_p=0.75, obs=2/3 -> |2/3 - 0.75| = 1/12
    records = [
        _rec(0.25, 0, pid="p1"),
        _rec(0.75, 1, pid="p2"),
        _rec(0.75, 1, pid="p3"),
        _rec(0.75, 0, pid="p4"),
    ]
    report = build_outcome_quality_report(records, min_sample_size=4, n_bins=10)
    assert report["can_execute"] is False
    assert report["authority"] == AUTHORITY == "OBSERVABILITY_ONLY"
    assert report["probability_publishable"] is False
    assert report["certification_granted"] is False
    assert report["calibration_health_gate_override"] is False

    group = report["groups"][0]
    assert group["status"] == STATUS_OBSERVED_DIAGNOSTIC_ONLY
    assert group["n"] == 4
    assert group["coverage"] == 1.0
    assert group["hit_rate"] == pytest.approx(0.5, abs=1e-6)
    assert group["mean_predicted_p"] == pytest.approx(0.625, abs=1e-6)

    # Hand-computed Brier: ((0.25-0)^2 + (0.75-1)^2 + (0.75-1)^2 + (0.75-0)^2) / 4
    # = (0.0625 + 0.0625 + 0.0625 + 0.5625) / 4 = 0.75 / 4 = 0.1875
    expected_brier = 0.1875
    assert group["brier"] == pytest.approx(expected_brier, abs=1e-6)

    # Climatology Brier = 0.5 * 0.5 = 0.25; BSS = 1 - 0.1875 / 0.25 = 0.25
    assert group["brier_climatology"] == pytest.approx(0.25, abs=1e-6)
    assert group["brier_skill_vs_climatology"] == pytest.approx(0.25, abs=1e-6)

    # Hand-computed log loss:
    # (-ln(0.75) - ln(0.75) - ln(0.75) - ln(0.25)) / 4
    expected_ll = (-3.0 * math.log(0.75) - math.log(0.25)) / 4.0
    assert group["log_loss"] == pytest.approx(expected_ll, abs=1e-6)

    # Hand-computed ECE: (1/4)*0.25 + (3/4)*(1/12) = 0.0625 + 0.0625 = 0.125
    assert group["ece"] == pytest.approx(0.125, abs=1e-6)


def test_push_and_void_excluded_from_binary_metrics():
    records = [
        _rec(0.6, 1, pid="w1"),
        _rec(0.6, 0, pid="l1"),
        _rec(0.6, "PUSH", pid="push1"),
        _rec(0.6, 1, push=True, pid="push2"),
        _rec(0.6, "VOID", pid="void1"),
        _rec(0.6, 0, void=True, pid="void2"),
        _rec(0.6, None, pid="pending1"),
    ]
    report = build_outcome_quality_report(records, min_sample_size=2)
    group = report["groups"][0]
    assert group["n"] == 2
    assert group["push_n"] == 2
    assert group["void_n"] == 2
    assert group["pending_n"] == 1
    assert group["total_rows"] == 7
    assert group["settled_n"] == 6
    assert group["coverage"] == pytest.approx(6 / 7, abs=1e-6)
    assert group["binary_coverage"] == pytest.approx(2 / 7, abs=1e-6)
    assert group["hit_rate"] == pytest.approx(0.5, abs=1e-6)
    assert report["reconciliation"]["conserved"] is True


def test_invalid_probabilities_typed_and_never_clamped():
    records = [
        _rec(0.6, 1, pid="ok1"),
        _rec(0.0, 0, pid="zero"),
        _rec(1.0, 1, pid="one"),
        _rec(-0.1, 0, pid="neg"),
        _rec(1.2, 1, pid="gt1"),
        _rec(float("nan"), 1, pid="nan"),
        _rec(None, 1, pid="none"),
        _rec(True, 1, pid="bool"),
    ]
    report = build_outcome_quality_report(records, min_sample_size=1)
    group = report["groups"][0]
    assert group["n"] == 1
    assert group["invalid_probability_n"] == 7
    assert group["brier"] == pytest.approx((0.6 - 1.0) ** 2, abs=1e-6)
    codes = [a["code"] for a in group["typed_anomalies"]]
    assert codes == [ANOMALY_INVALID_PROBABILITY] * 7
    assert report["reconciliation"]["conserved"] is True


def test_insufficient_sample_never_emits_pass():
    records = [_rec(0.65, 1, pid=f"p{i}") for i in range(10)]
    report = build_outcome_quality_report(records, min_sample_size=30)
    group = report["groups"][0]
    assert group["status"] == STATUS_INSUFFICIENT_SAMPLE
    assert group["min_sample_size"] == 30
    assert group["n"] == 10
    # Verify "PASS" never appears as a status anywhere in the serialized report
    assert '"PASS"' not in json.dumps(report)


def test_favorite_band_stratification():
    records = [
        # heavy_favorite (>= 0.7): 3 rows, 3 wins -> 100% hit rate
        _rec(0.80, 1),
        _rec(0.85, 1),
        _rec(0.70, 1),
        # moderate_favorite ([0.5, 0.7)): 2 rows, 1 win -> 50% hit rate
        _rec(0.50, 1),
        _rec(0.65, 0),
        # underdog (< 0.5): 1 row, 0 wins -> 0% hit rate
        _rec(0.30, 0),
    ]
    report = build_outcome_quality_report(records, min_sample_size=5)
    bands = report["groups"][0]["probability_bands"]
    assert bands["heavy_favorite"]["n"] == 3
    assert bands["heavy_favorite"]["hit_rate"] == pytest.approx(1.0, abs=1e-6)
    assert bands["heavy_favorite"]["share"] == pytest.approx(0.5, abs=1e-6)

    assert bands["moderate_favorite"]["n"] == 2
    assert bands["moderate_favorite"]["hit_rate"] == pytest.approx(0.5, abs=1e-6)

    assert bands["underdog"]["n"] == 1
    assert bands["underdog"]["hit_rate"] == pytest.approx(0.0, abs=1e-6)


def test_lower_bound_reliability_per_bin():
    records = [
        # Bin 6 ([0.6, 0.7)): obs=0.5 < mean_lb=0.58 -> below lower bound
        _rec(0.65, 1, lb=0.58),
        _rec(0.65, 0, lb=0.58),
        # Bin 8 ([0.8, 0.9)): obs=1.0 >= mean_lb=0.72 -> not below lower bound
        _rec(0.82, 1, lb=0.72),
        _rec(0.84, 1, lb=0.72),
    ]
    report = build_outcome_quality_report(records, min_sample_size=4, n_bins=10)
    lb = report["groups"][0]["lower_bound_reliability"]
    assert lb["available"] is True
    assert lb["bins_evaluated"] == 2
    assert lb["bins_below_lower_bound"] == 1
    assert lb["fraction_bins_below_lower_bound"] == pytest.approx(0.5, abs=1e-6)


def test_drift_computation_recent_vs_prior():
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
    recent_ts = now - timedelta(days=3)
    prior_ts = now - timedelta(days=20)

    # Prior window: accurate (p=0.8, y=1 -> brier=0.04)
    # Recent window: degraded (p=0.8, y=0 -> brier=0.64)
    records = [
        *[_rec(0.8, 1, ts=prior_ts, pid=f"prior-{i}") for i in range(10)],
        *[_rec(0.8, 0, ts=recent_ts, pid=f"recent-{i}") for i in range(10)],
    ]
    report = build_outcome_quality_report(
        records,
        min_sample_size=10,
        drift_window_days=14,
        min_drift_window_n=10,
        as_of_utc=now,
    )
    drift = report["groups"][0]["drift"]
    assert drift["status"] == STATUS_OBSERVED_DIAGNOSTIC_ONLY
    assert drift["recent_n"] == 10
    assert drift["prior_n"] == 10
    assert drift["brier_delta"] == pytest.approx(0.60, abs=1e-6)
    assert drift["hit_rate_delta"] == pytest.approx(-1.0, abs=1e-6)


def test_drift_insufficient_sample_when_one_window_small():
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
    records = [_rec(0.6, 1, ts=now - timedelta(days=2)) for _ in range(12)]
    report = build_outcome_quality_report(
        records, min_sample_size=10, drift_window_days=14, min_drift_window_n=10, as_of_utc=now
    )
    drift = report["groups"][0]["drift"]
    assert drift["status"] == STATUS_INSUFFICIENT_SAMPLE
    assert drift["recent_n"] == 12
    assert drift["prior_n"] == 0
    assert drift["brier_delta"] is None


def test_conservation_across_multiple_groups_and_invalid_outcomes():
    records = [
        _rec(0.7, 1, sport="NFL", market="MONEYLINE", model_id="m1"),
        _rec(0.7, "GARBAGE_OUTCOME", sport="NFL", market="MONEYLINE", model_id="m1"),
        _rec(0.6, 0, sport="NBA", market="MONEYLINE", model_id="m2"),
        _rec(0.6, "PUSH", sport="NBA", market="MONEYLINE", model_id="m2"),
        _rec(1.5, 1, sport="NBA", market="MONEYLINE", model_id="m2"),
        _rec(0.5, None, sport="MLB", market="K", model_id="m3"),
    ]
    report = build_outcome_quality_report(records, min_sample_size=1)
    rec = report["reconciliation"]
    assert rec["total_rows_in"] == 6
    assert rec["settled_binary_n"] == 2
    assert rec["push_n"] == 1
    assert rec["void_n"] == 0
    assert rec["pending_n"] == 1
    assert rec["invalid_probability_n"] == 1
    assert rec["invalid_outcome_n"] == 1
    assert rec["conserved"] is True

    nfl = [g for g in report["groups"] if g["sport"] == "NFL"][0]
    assert nfl["typed_anomalies"][0]["code"] == ANOMALY_INVALID_OUTCOME


class _FakeQuery:
    """Mimics PostgREST: unranged selects are capped at ``server_cap`` rows."""

    def __init__(self, rows: list[dict[str, Any]], server_cap: int = 1000):
        self._rows = list(rows)
        self._server_cap = server_cap
        self._range: tuple[int, int] | None = None

    def select(self, *_args: Any, **_kwargs: Any) -> "_FakeQuery":
        return self

    def gte(self, column: str, value: Any) -> "_FakeQuery":
        self._rows = [
            r for r in self._rows if r.get(column) is not None and str(r.get(column)) >= str(value)
        ]
        return self

    def lte(self, column: str, value: Any) -> "_FakeQuery":
        self._rows = [
            r for r in self._rows if r.get(column) is not None and str(r.get(column)) <= str(value)
        ]
        return self

    def in_(self, column: str, values: list[str]) -> "_FakeQuery":
        wanted = set(values)
        self._rows = [r for r in self._rows if str(r.get(column)) in wanted]
        return self

    def order(self, column: str) -> "_FakeQuery":
        self._rows.sort(key=lambda r: str(r.get(column)))
        return self

    def range(self, start: int, end: int) -> "_FakeQuery":
        self._range = (start, end)
        return self

    def execute(self) -> Any:
        class _Resp:
            def __init__(self, data: list[dict[str, Any]]):
                self.data = data

        if self._range is None:
            return _Resp(self._rows[: self._server_cap])
        start, end = self._range
        return _Resp(self._rows[start : min(end + 1, start + self._server_cap)])


class _FakeDB:
    def __init__(self, tables: dict[str, list[dict[str, Any]]]):
        self._tables = tables

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self._tables.get(name, []))


def test_readonly_loaders_and_cli_offline(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    now = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)
    fake_db = _FakeDB(
        {
            "wow_nfl_forward_verified_grades_v2": [
                {
                    "event_prediction_id": "nfl-1",
                    "model_version": "nfl-v2",
                    "calibrated_probability": 0.65,
                    "calibrated_lower_bound": 0.55,
                    "outcome": 1,
                    "event_start_time_utc": now.isoformat(),
                }
            ],
            "wow_nba_candidate_forward_verified_grades": [
                {
                    "capture_id": "nba-1",
                    "model_artifact_version": "nba-v1",
                    "home_win_probability": 0.58,
                    "outcome": 0,
                    "event_start_time_utc": now.isoformat(),
                }
            ],
            "wow_v17_forward_evidence_graded": [
                {
                    "capture_id": "nhl-1",
                    "sport": "NHL",
                    "market_family": "MONEYLINE",
                    "outcome_space": "BINARY_HOME_AWAY",
                    "model_artifact_version": "nhl-v1",
                    "probabilities": {"HOME": 0.62, "AWAY": 0.38},
                    "outcome": "HOME",
                    "event_start_time_utc": now.isoformat(),
                }
            ],
            "wow_predictions": [
                {
                    "prediction_id": "pred-1",
                    "sport": "MLB",
                    "market_type": "PROP_DISCRETE_PMF",
                    "stat_type": "PITCHER_STRIKEOUTS",
                    "model_artifact_version": "mlb-k-v1",
                    "calibrated_probability": 0.61,
                    "calibrated_probability_lower_bound": 0.52,
                    "event_start_time": now.isoformat(),
                }
            ],
            "wow_outcomes": [
                {
                    "prediction_id": "pred-1",
                    "hit": True,
                    "push": False,
                    "void": False,
                    "official_result": "WIN",
                }
            ],
        }
    )

    records = load_all_readonly_sources(fake_db, days=30, as_of_utc=now)
    assert len(records) == 4
    report = build_outcome_quality_report(records, min_sample_size=1, as_of_utc=now)
    assert {g["sport"] for g in report["groups"]} == {"NFL", "NBA", "NHL", "MLB"}
    assert report["reconciliation"]["conserved"] is True

    # Test CLI offline JSON input
    json_path = tmp_path / "records.json"
    json_path.write_text(
        json.dumps(
            [
                {
                    "sport": "NFL",
                    "market": "MONEYLINE",
                    "model_id": "nfl-v2",
                    "predicted_probability": 0.72,
                    "outcome": 1,
                }
            ]
        ),
        encoding="utf-8",
    )
    rc = main(["--input-json", str(json_path), "--min-sample", "1"])
    assert rc == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["can_execute"] is False
    assert captured["authority"] == "OBSERVABILITY_ONLY"
    assert captured["groups"][0]["n"] == 1


def test_loaders_page_past_the_postgrest_row_cap() -> None:
    now = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)
    n = 2_345
    preds = [
        {
            "prediction_id": f"p-{i:05d}",
            "sport": "NFL",
            "stat_type": "RECEIVING_YARDS",
            "model_artifact_version": "nfl-prop-v1",
            "calibrated_probability": 0.6,
            "event_start_time": now.isoformat(),
        }
        for i in range(n)
    ]
    outcomes = [
        {"prediction_id": f"p-{i:05d}", "hit": i % 2 == 0, "push": False, "void": False}
        for i in range(n)
    ]
    grades = [
        {
            "event_prediction_id": f"g-{i:05d}",
            "model_version": "nfl-ml",
            "calibrated_probability": 0.6,
            "outcome": 1,
            "event_start_time_utc": now.isoformat(),
        }
        for i in range(1_500)
    ]
    db = _FakeDB(
        {
            "wow_predictions": preds,
            "wow_outcomes": outcomes,
            "wow_nfl_forward_verified_grades_v2": grades,
        }
    )

    records = load_all_readonly_sources(db, days=30, as_of_utc=now, sources=["wow_predictions", "nfl_v2"])

    props = [r for r in records if r.source_table == "wow_predictions+wow_outcomes"]
    assert len(props) == n
    assert len({r.prediction_id for r in props}) == n
    assert all(r.outcome is not None for r in props)
    assert len([r for r in records if r.source_table == "wow_nfl_forward_verified_grades_v2"]) == 1_500


def test_lower_bound_reliability_uses_bounded_subset_only() -> None:
    records = [
        _rec(0.65, 0, lb=0.60, pid="bounded-loss"),
        _rec(0.65, 1, lb=None, pid="unbounded-win-1"),
        _rec(0.65, 1, lb=None, pid="unbounded-win-2"),
    ]
    report = build_outcome_quality_report(records, min_sample_size=3, n_bins=10)
    group = report["groups"][0]
    lb = group["lower_bound_reliability"]
    bin_info = lb["bins"][0]

    assert group["ece"] == pytest.approx(abs((2.0 / 3.0) - 0.65), abs=1e-6)
    assert bin_info["observed_frequency"] == pytest.approx(2.0 / 3.0, abs=1e-6)
    assert bin_info["lower_bound_n"] == 1
    assert bin_info["lower_bound_observed_frequency"] == pytest.approx(0.0, abs=1e-6)
    assert bin_info["mean_calibrated_lower_bound"] == pytest.approx(0.60, abs=1e-6)
    assert bin_info["observed_below_lower_bound"] is True
    assert lb["bins_evaluated"] == 1
    assert lb["bins_below_lower_bound"] == 1


def test_as_of_utc_upper_bounds_loaders_and_report() -> None:
    as_of = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
    in_range = (as_of - timedelta(days=2)).isoformat()
    future = (as_of + timedelta(hours=1)).isoformat()

    fake_db = _FakeDB(
        {
            "wow_nfl_forward_verified_grades_v2": [
                {
                    "event_prediction_id": "nfl-in",
                    "model_version": "nfl-v2",
                    "calibrated_probability": 0.65,
                    "outcome": 1,
                    "event_start_time_utc": in_range,
                },
                {
                    "event_prediction_id": "nfl-future",
                    "model_version": "nfl-v2",
                    "calibrated_probability": 0.65,
                    "outcome": 0,
                    "event_start_time_utc": future,
                },
            ],
            "wow_nba_candidate_forward_verified_grades": [
                {
                    "capture_id": "nba-in",
                    "model_artifact_version": "nba-v1",
                    "home_win_probability": 0.58,
                    "outcome": 1,
                    "event_start_time_utc": in_range,
                },
                {
                    "capture_id": "nba-future",
                    "model_artifact_version": "nba-v1",
                    "home_win_probability": 0.58,
                    "outcome": 0,
                    "event_start_time_utc": future,
                },
            ],
            "wow_v17_forward_evidence_graded": [
                {
                    "capture_id": "nhl-in",
                    "sport": "NHL",
                    "market_family": "MONEYLINE",
                    "outcome_space": "BINARY_HOME_AWAY",
                    "model_artifact_version": "nhl-v1",
                    "probabilities": {"HOME": 0.62, "AWAY": 0.38},
                    "outcome": "HOME",
                    "event_start_time_utc": in_range,
                },
                {
                    "capture_id": "nhl-future",
                    "sport": "NHL",
                    "market_family": "MONEYLINE",
                    "outcome_space": "BINARY_HOME_AWAY",
                    "model_artifact_version": "nhl-v1",
                    "probabilities": {"HOME": 0.62, "AWAY": 0.38},
                    "outcome": "AWAY",
                    "event_start_time_utc": future,
                },
            ],
            "wow_predictions": [
                {
                    "prediction_id": "pred-in",
                    "sport": "MLB",
                    "stat_type": "PITCHER_STRIKEOUTS",
                    "model_artifact_version": "mlb-k-v1",
                    "calibrated_probability": 0.61,
                    "event_start_time": in_range,
                },
                {
                    "prediction_id": "pred-future",
                    "sport": "MLB",
                    "stat_type": "PITCHER_STRIKEOUTS",
                    "model_artifact_version": "mlb-k-v1",
                    "calibrated_probability": 0.61,
                    "event_start_time": future,
                },
            ],
            "wow_outcomes": [
                {"prediction_id": "pred-in", "hit": True, "push": False, "void": False},
                {"prediction_id": "pred-future", "hit": False, "push": False, "void": False},
            ],
        }
    )

    loaded = load_all_readonly_sources(fake_db, days=30, as_of_utc=as_of)
    assert sorted(r.prediction_id for r in loaded) == ["nba-in", "nfl-in", "nhl-in", "pred-in"]

    injected = [
        _rec(0.65, 1, ts=in_range, pid="in-1"),
        _rec(0.65, 0, ts=future, pid="future-1"),
    ]
    report = build_outcome_quality_report(injected, min_sample_size=1, as_of_utc=as_of)
    assert report["reconciliation"]["total_rows_in"] == 1
    assert report["reconciliation"]["conserved"] is True
    assert report["groups"][0]["n"] == 1
    assert report["groups"][0]["hit_rate"] == pytest.approx(1.0, abs=1e-6)


def test_compute_drift_excludes_records_after_as_of_utc() -> None:
    as_of = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
    prior_ts = as_of - timedelta(days=20)
    recent_ts = as_of - timedelta(days=3)
    future_ts = as_of + timedelta(days=1)

    rows = [
        *[(prior_ts, 0.8, 1.0, None) for _ in range(10)],
        *[(recent_ts, 0.8, 1.0, None) for _ in range(10)],
        *[(future_ts, 0.8, 0.0, None) for _ in range(10)],
    ]
    drift = _compute_drift(
        rows,
        as_of_utc=as_of,
        drift_window_days=14,
        min_drift_window_n=10,
        n_bins=10,
    )
    assert drift["status"] == STATUS_OBSERVED_DIAGNOSTIC_ONLY
    assert drift["recent_n"] == 10
    assert drift["prior_n"] == 10
    assert drift["hit_rate_delta"] == pytest.approx(0.0, abs=1e-6)
    assert drift["brier_delta"] == pytest.approx(0.0, abs=1e-6)


def test_naive_as_of_utc_treated_as_utc_not_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "America/New_York")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        naive_as_of = datetime(2026, 12, 2, 12, 0, 0)
        records = [
            _rec(0.65, 1, ts="2026-12-02T11:30:00+00:00", pid="before"),
            _rec(0.65, 0, ts="2026-12-02T13:00:00+00:00", pid="after"),
        ]
        report = build_outcome_quality_report(records, min_sample_size=1, as_of_utc=naive_as_of)
        assert report["as_of_utc"] == "2026-12-02T12:00:00+00:00"
        assert report["groups"][0]["n"] == 1
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(time, "tzset"):
            time.tzset()

