from __future__ import annotations

from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from nfl_event_model_v17 import NFLModelInputsInsufficient
import v17.nfl_current_season_summary_refresh as refresh
import v17.nfl_team_event_specialist as specialist


def _req():
    return SimpleNamespace(
        sport_specific_evidence={
            "season": 2026,
            "week": 3,
            "gameday": "2026-09-24",
            "schedule_content_sha256": "schedule-sha",
            "canonical_game_id": "2026_03_ATL_GB",
            "canonical_home_team": "GB",
            "canonical_away_team": "ATL",
            "required_home_season_prior_games": 2,
            "required_away_season_prior_games": 2,
            "provider_event_id": "sharpapi-nfl_falcons_packers_2026-09-24_b3",
            "identity_resolution": "PROVIDER_ID_TO_CANONICAL_SCHEDULE_MATCH",
        },
        research_run_id="wow-scout-test",
        event_key="NFL:sharpapi-test",
        requested_slate_date="2026-09-24",
        requested_timezone="America/Chicago",
        event_start_time_utc="2026-09-25T00:15:00Z",
        home_team="Green Bay Packers",
        away_team="Atlanta Falcons",
        source_snapshot_id="source-1",
        latest_material_update_timestamp="2026-09-23T15:00:00Z",
    )


def _feature(home_seen: int, away_seen: int):
    return {
        "features": {
            "home_season_prior_games": home_seen,
            "away_season_prior_games": away_seen,
        },
        "row_inputs_hash": f"row-{home_seen}-{away_seen}",
        "feature_schema_version": "NFL_P2_FEATURES_V1",
        "max_prior_gameday": "2026-09-20",
        "source_content_sha256s": ["schedule-sha", "pbp-sha"],
    }


def _model_result():
    return {
        "model_artifact_id": "model-1",
        "model_version": "NFL_EVENT_V17_TEST",
        "model_timestamp": "2026-09-23T00:00:00Z",
        "raw_home_probability": 0.61,
        "raw_away_probability": 0.39,
        "calibrated_home_probability": 0.60,
        "calibrated_away_probability": 0.40,
        "calibrated_home_lower_bound": 0.55,
        "calibrated_home_upper_bound": 0.65,
        "calibrated_away_lower_bound": 0.35,
        "calibrated_away_upper_bound": 0.45,
        "calibration_method": "PLATT",
        "calibration_version": "test",
        "calibration_training_n": 100,
        "calibration_operation_receipt": {
            "schema_version": "NFL_CALIBRATION_OPERATION_V1",
            "producer": "nfl_event_model_v17.score_feature_row",
            "status": "COMPLETED",
            "model_artifact_id": "model-1",
            "artifact_checksum": "artifact-sha256",
            "model_version": "NFL_EVENT_V17_TEST",
            "calibration_method": "PLATT",
            "calibration_version": "test",
            "calibration_training_n": 100,
            "uncertainty_method": "test",
            "model_timestamp": "2026-09-23T00:00:00Z",
            "feature_row_hash": "row-2-2",
            "raw_home_probability": 0.61,
            "calibrated_home_probability": 0.60,
            "calibrated_away_probability": 0.40,
            "calibrated_home_lower_bound": 0.55,
            "calibrated_home_upper_bound": 0.65,
            "calibrated_away_lower_bound": 0.35,
            "calibrated_away_upper_bound": 0.45,
            "can_execute": False,
        },
        "uncertainty_method": "test",
        "can_execute": False,
    }


class _PredictionInsert:
    def __init__(self):
        self.payload = None
        self.rows = []
        self.mode = None
        self.identity_key = None

    def select(self, *_args):
        self.mode = "select"
        return self

    def eq(self, column, value):
        assert column == "prediction_identity_key"
        self.identity_key = value
        return self

    def limit(self, _value):
        return self

    def insert(self, payload):
        self.mode = "insert"
        self.payload = payload
        return self

    def execute(self):
        """Fake client execute hook for the history-repair regression harness."""
        if self.mode == "select":
            matches = [
                row for row in self.rows
                if row.get("prediction_identity_key") == self.identity_key
            ]
            self.mode = None
            return SimpleNamespace(data=matches[:1])
        assert self.mode == "insert"
        row = {
            **self.payload,
            "score_snapshot_id": f"score-{len(self.rows) + 1}",
            "event_prediction_id": f"prediction-{len(self.rows) + 1}",
        }
        self.rows.append(row)
        self.mode = None
        return SimpleNamespace(data=[row])


class _DB:
    def __init__(self):
        self.predictions = _PredictionInsert()

    def table(self, name):
        assert name == "wow_nfl_event_predictions"
        return self.predictions


def _patch_model(monkeypatch, *, publishable=True):
    monkeypatch.setattr(
        specialist,
        "load_champion_model",
        lambda db: SimpleNamespace(
            artifact_id="model-1",
            model_artifact_version="NFL_EVENT_V17_TEST",
            model_family="NFL_EVENT_V17_TEST",
            feature_schema_version="NFL_P2_FEATURES_V1",
            artifact_checksum="artifact-sha256",
            probability_publishable=publishable,
        ),
    )
    monkeypatch.setattr(specialist, "score_feature_row", lambda model, row: _model_result())
    monkeypatch.setattr(specialist, "feature_order_hash", lambda: "feature-order-hash")


def test_stale_current_season_history_refreshes_once_then_scores(monkeypatch):
    """Stale history triggers one refresh, then scores with repaired evidence."""
    calls = {"features": 0, "refresh": 0}

    def feature_row(**kwargs):
        """Build a minimal feature row for the repair/scoring test harness."""
        calls["features"] += 1
        return _feature(0, 1) if calls["features"] == 1 else _feature(2, 2)

    monkeypatch.setattr(specialist, "_prediction_feature_row", feature_row)
    monkeypatch.setattr(
        refresh,
        "refresh_current_season_summaries",
        lambda db, *, season: calls.__setitem__("refresh", calls["refresh"] + 1) or {
            "status": "COMPLETED",
            "season": season,
            "can_execute": False,
        },
    )
    _patch_model(monkeypatch)

    result = specialist.score_nfl_team_event(_req(), db=_DB())

    assert calls == {"features": 2, "refresh": 1}
    assert result["code"] == "NFL_FITTED_MODEL_PATH_PROVEN"
    assert result["probability_publishable"] is True
    assert result["can_execute"] is False


def test_refresh_must_close_exact_history_gap_or_route_remains_held(monkeypatch):
    """Partial refresh that leaves the gap open keeps the route held."""
    calls = {"refresh": 0}
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(0, 1))
    monkeypatch.setattr(
        refresh,
        "refresh_current_season_summaries",
        lambda db, *, season: calls.__setitem__("refresh", calls["refresh"] + 1),
    )
    monkeypatch.setattr(
        specialist,
        "load_champion_model",
        lambda db: pytest.fail("model must not run with stale current-season history"),
    )

    with pytest.raises(NFLModelInputsInsufficient, match="NFL_CURRENT_SEASON_HISTORY_STALE:HOME=0/2:AWAY=1/2"):
        specialist.score_nfl_team_event(_req(), db=object())

    assert calls["refresh"] == 1


def test_refresh_source_failure_stays_typed_inputs_insufficient(monkeypatch):
    """Refresh transport failure stays MODEL_INPUTS_INSUFFICIENT."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(0, 1))

    def fail_refresh(db, *, season):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(refresh, "refresh_current_season_summaries", fail_refresh)

    with pytest.raises(NFLModelInputsInsufficient, match="NFL_CURRENT_SEASON_HISTORY_REFRESH_FAILED:RuntimeError"):
        specialist.score_nfl_team_event(_req(), db=object())


def test_overcount_never_triggers_repair_or_model(monkeypatch):
    """Overcounted history does not invent a repair or invoke the model."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(3, 2))
    monkeypatch.setattr(
        refresh,
        "refresh_current_season_summaries",
        lambda *args, **kwargs: pytest.fail("overcount must remain fail-closed without repair"),
    )
    monkeypatch.setattr(
        specialist,
        "load_champion_model",
        lambda db: pytest.fail("model must not run after history overcount"),
    )

    with pytest.raises(NFLModelInputsInsufficient, match="NFL_CURRENT_SEASON_HISTORY_STALE:HOME=3/2:AWAY=2/2"):
        specialist.score_nfl_team_event(_req(), db=object())


def test_same_immutable_prediction_identity_reuses_first_receipt(monkeypatch):
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    _patch_model(monkeypatch)
    calls = {"score": 0}

    def score(model, row):
        calls["score"] += 1
        return _model_result()

    monkeypatch.setattr(specialist, "score_feature_row", score)
    db = _DB()

    first = specialist.score_nfl_team_event(_req(), db=db)
    second = specialist.score_nfl_team_event(_req(), db=db)

    assert calls["score"] == 1
    assert len(db.predictions.rows) == 1
    assert first["event_prediction_id"] == second["event_prediction_id"]
    assert first["score_snapshot_id"] == second["score_snapshot_id"]
    assert first["prediction_reused"] is False
    assert second["prediction_reused"] is True
    assert len(db.predictions.rows[0]["prediction_identity_key"]) == 64
    assert second["can_execute"] is False


def test_changed_feature_snapshot_creates_new_prediction(monkeypatch):
    features = [_feature(2, 2), _feature(2, 2)]
    features[0]["row_inputs_hash"] = "snapshot-a"
    features[1]["row_inputs_hash"] = "snapshot-b"
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: features.pop(0))
    _patch_model(monkeypatch)
    calls = {"score": 0}

    def score(model, row):
        calls["score"] += 1
        return _model_result()

    monkeypatch.setattr(specialist, "score_feature_row", score)
    db = _DB()

    first = specialist.score_nfl_team_event(_req(), db=db)
    second = specialist.score_nfl_team_event(_req(), db=db)

    assert calls["score"] == 2
    assert len(db.predictions.rows) == 2
    assert first["event_prediction_id"] != second["event_prediction_id"]
    assert first["prediction_reused"] is False
    assert second["prediction_reused"] is False
    assert db.predictions.rows[0]["prediction_identity_key"] != db.predictions.rows[1]["prediction_identity_key"]
    assert second["can_execute"] is False


def test_summary_refresh_materializes_only_nonzero_pbp_rows(monkeypatch):
    writes = {}

    monkeypatch.setattr(
        refresh,
        "_load_season_training_games",
        lambda db, season: [{"game_id": "2026_02_GB_NYJ", "season": season}],
    )

    def fake_capture(db, asset, workdir: Path):
        path = workdir / "pbp.csv"
        path.write_text("game_id,play_id\n2026_02_GB_NYJ,1\n", encoding="utf-8")
        return (
            SimpleNamespace(
                local_path=str(path),
                content_sha256="pbp-sha",
                row_count=1,
            ),
            "snapshot-pbp-1",
        )

    monkeypatch.setattr(refresh, "_capture_and_preserve", fake_capture)
    monkeypatch.setattr(refresh, "_read_csv", lambda path: (StringIO(""), iter([{"game_id": "2026_02_GB_NYJ"}])))
    monkeypatch.setattr(
        refresh,
        "build_game_team_summaries",
        lambda reader, **kwargs: [
            {"game_id": "2026_02_GB_NYJ", "team": "GB", "offensive_plays": 60},
            {"game_id": "2026_02_GB_NYJ", "team": "NYJ", "offensive_plays": 0},
        ],
    )

    def fake_upsert(db, table, rows, conflict):
        writes.update({"table": table, "rows": rows, "conflict": conflict})
        return len(rows)

    monkeypatch.setattr(refresh, "_upsert_batches", fake_upsert)

    result = refresh.refresh_current_season_summaries(object(), season=2026)

    assert writes["table"] == "wow_nfl_game_team_summaries"
    assert writes["conflict"] == "game_id,team"
    assert writes["rows"] == [{"game_id": "2026_02_GB_NYJ", "team": "GB", "offensive_plays": 60}]
    assert result["team_game_summaries_materialized"] == 1
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_unpublished_nfl_champion_never_stamps_artifact_false_green_or_reuse(monkeypatch):
    """Real source artifact publishability FALSE must survive both insert and reuse."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    _patch_model(monkeypatch, publishable=False)
    db = _DB()
    first = specialist.score_nfl_team_event(_req(), db=db)
    again = specialist.score_nfl_team_event(_req(), db=db)

    assert len(db.predictions.rows) == 1
    stored = db.predictions.rows[0]
    assert first["event_prediction_id"] == again["event_prediction_id"]
    assert first["prediction_reused"] is False
    assert again["prediction_reused"] is True
    # The immutable SQL prediction table has model_probability_publishable,
    # but not a separate probability_publishable column. The nested fitted
    # receipt and returned results carry both flags.
    assert stored["model_probability_publishable"] is False
    assert stored["can_execute"] is False
    for record in (stored["model_output_snapshot"], first, again):
        assert record["model_probability_publishable"] is False
        assert record["probability_publishable"] is False
        assert record["can_execute"] is False
    assert stored["calibrated_home_probability"] == pytest.approx(0.60)
    assert stored["calibrated_away_probability"] == pytest.approx(0.40)
    assert first["calibrated_selection_probability"] == pytest.approx(0.60)
    assert again["calibrated_selection_probability"] == first["calibrated_selection_probability"]


def test_nfl_missing_champion_publication_flag_fails_closed(monkeypatch):
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    _patch_model(monkeypatch)
    monkeypatch.setattr(
        specialist, "load_champion_model",
        lambda db: SimpleNamespace(
            artifact_id="model-1", model_artifact_version="NFL_EVENT_V17_TEST",
            model_family="NFL_EVENT_V17_TEST",
        ),
    )
    db = _DB()
    result = specialist.score_nfl_team_event(_req(), db=db)
    assert result["model_probability_publishable"] is False
    assert result["probability_publishable"] is False
    assert db.predictions.rows[0]["model_probability_publishable"] is False
    assert result["can_execute"] is False


def test_reused_immutable_nfl_prediction_never_becomes_publishable_retroactively(monkeypatch):
    """Promoting a champion later cannot attest a held historical row."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    db = _DB()
    _patch_model(monkeypatch, publishable=False)
    first = specialist.score_nfl_team_event(_req(), db=db)
    assert first["model_probability_publishable"] is False
    assert first["probability_publishable"] is False
    assert db.predictions.rows[0]["model_probability_publishable"] is False

    # Simulate a separate, properly governed later lifecycle change. This test
    # does not promote any real model, write a production DB row or change P.
    _patch_model(monkeypatch, publishable=True)
    reused = specialist.score_nfl_team_event(_req(), db=db)
    assert reused["prediction_reused"] is True
    assert reused["event_prediction_id"] == first["event_prediction_id"]
    assert reused["model_probability_publishable"] is False
    assert reused["probability_publishable"] is False
    assert reused["calibrated_selection_probability"] == first["calibrated_selection_probability"]
    assert db.predictions.rows[0]["model_probability_publishable"] is False
    assert len(db.predictions.rows) == 1
    assert reused["can_execute"] is False


@pytest.mark.parametrize(
    "disagreement",
    ("missing_row_flag", "missing_snapshot_model_flag", "missing_snapshot_publication_flag",
     "row_held", "snapshot_held"),
)
def test_reused_nfl_prediction_requires_complete_stored_publication_evidence(
    monkeypatch, disagreement,
):
    """Even a publishable champion cannot backfill absent or conflicting receipt flags."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    _patch_model(monkeypatch, publishable=True)
    db = _DB()
    first = specialist.score_nfl_team_event(_req(), db=db)
    row = db.predictions.rows[0]
    snapshot = row["model_output_snapshot"]
    if disagreement == "missing_row_flag":
        row.pop("model_probability_publishable")
    elif disagreement == "missing_snapshot_model_flag":
        snapshot.pop("model_probability_publishable")
    elif disagreement == "missing_snapshot_publication_flag":
        snapshot.pop("probability_publishable")
    elif disagreement == "row_held":
        row["model_probability_publishable"] = False
    else:
        snapshot["probability_publishable"] = False

    reused = specialist.score_nfl_team_event(_req(), db=db)
    assert reused["prediction_reused"] is True
    assert reused["event_prediction_id"] == first["event_prediction_id"]
    assert reused["model_probability_publishable"] is False
    assert reused["probability_publishable"] is False
    assert reused["calibrated_selection_probability"] == first["calibrated_selection_probability"]
    assert reused["can_execute"] is False
    assert len(db.predictions.rows) == 1


def test_reused_nfl_prediction_holds_if_current_artifact_is_not_publishable(monkeypatch):
    """Stored positive flags cannot override a later governed artifact hold."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    _patch_model(monkeypatch, publishable=True)
    db = _DB()
    first = specialist.score_nfl_team_event(_req(), db=db)
    assert first["model_probability_publishable"] is True
    _patch_model(monkeypatch, publishable=False)
    reused = specialist.score_nfl_team_event(_req(), db=db)
    assert reused["prediction_reused"] is True
    assert reused["model_probability_publishable"] is False
    assert reused["probability_publishable"] is False
    assert reused["calibrated_selection_probability"] == first["calibrated_selection_probability"]
    assert db.predictions.rows[0]["model_probability_publishable"] is True
    assert len(db.predictions.rows) == 1
    assert reused["can_execute"] is False


def test_held_nfl_champion_never_reports_certified_model_reason(monkeypatch):
    """A publication-held champion must not label fresh or reused rows CERTIFIED."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    _patch_model(monkeypatch, publishable=False)
    db = _DB()
    first = specialist.score_nfl_team_event(_req(), db=db)
    reused = specialist.score_nfl_team_event(_req(), db=db)

    assert reused["prediction_reused"] is True
    for record in (first, reused):
        assert record["probability_publishable"] is False
        assert "CERTIFIED" not in record["model_reason"]
        assert record["model_reason"] == "NFL_P2_FITTED_MODEL_PUBLICATION_HELD"
        assert record["can_execute"] is False


def test_publishable_nfl_champion_keeps_certified_model_reason(monkeypatch):
    """Positive counterexample: a publishable champion keeps its existing label."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **kwargs: _feature(2, 2))
    _patch_model(monkeypatch, publishable=True)
    db = _DB()
    first = specialist.score_nfl_team_event(_req(), db=db)
    reused = specialist.score_nfl_team_event(_req(), db=db)

    for record in (first, reused):
        assert record["probability_publishable"] is True
        assert record["row_gates_pass"] is True
        assert record["model_reason"] == "CERTIFIED_NFL_P2_FITTED_MODEL"
        assert record["can_execute"] is False


@pytest.mark.parametrize(
    "failure",
    (
        "missing_source_snapshot",
        "missing_source_hashes",
        "source_after_kickoff",
        "model_after_kickoff",
        "feature_schema_mismatch",
        "artifact_identity_mismatch",
        "execution_enabled",
        "calibration_receipt_missing",
        "calibration_receipt_probability_mismatch",
        "calibrated_bounds_invalid",
        "calibrated_pair_not_normalized",
        "invalid_event_start_time",
        "naive_source_timestamp",
        "missing_feature_row_hash",
        "empty_source_hash_value",
        "artifact_checksum_missing",
        "model_version_mismatch",
        "calibration_method_missing",
        "calibration_version_missing",
        "calibration_training_n_invalid",
        "canonical_event_missing",
        "research_run_id_missing",
    ),
)
def test_publishability_requires_artifact_and_row_gate_conjunction(monkeypatch, failure):
    req = _req()
    feature = _feature(2, 2)
    model_result = _model_result()

    if failure == "missing_source_snapshot":
        req.source_snapshot_id = ""
    elif failure == "missing_source_hashes":
        feature["source_content_sha256s"] = []
    elif failure == "source_after_kickoff":
        req.latest_material_update_timestamp = "2026-09-26T00:00:00Z"
    elif failure == "model_after_kickoff":
        model_result["model_timestamp"] = "2026-09-26T00:00:00Z"
    elif failure == "feature_schema_mismatch":
        feature["feature_schema_version"] = "UNEXPECTED_SCHEMA"
    elif failure == "artifact_identity_mismatch":
        model_result["model_artifact_id"] = "different-artifact"
    elif failure == "calibration_receipt_missing":
        model_result["calibration_operation_receipt"] = None
    elif failure == "calibration_receipt_probability_mismatch":
        model_result["calibrated_home_probability"] = 0.58
    elif failure == "calibrated_bounds_invalid":
        model_result["calibrated_home_lower_bound"] = 0.70
        model_result["calibration_operation_receipt"]["calibrated_home_lower_bound"] = 0.70
    elif failure == "calibrated_pair_not_normalized":
        model_result["calibrated_away_probability"] = 0.30
        model_result["calibration_operation_receipt"]["calibrated_away_probability"] = 0.30
    elif failure == "invalid_event_start_time":
        req.event_start_time_utc = "not-a-timestamp"
    elif failure == "naive_source_timestamp":
        req.latest_material_update_timestamp = "2026-09-23T15:00:00"
    elif failure == "missing_feature_row_hash":
        feature["row_inputs_hash"] = ""
    elif failure == "empty_source_hash_value":
        feature["source_content_sha256s"] = ["schedule-sha", ""]
    elif failure == "artifact_checksum_missing":
        model_result["artifact_checksum_missing"] = True
    elif failure == "model_version_mismatch":
        model_result["model_version"] = "DIFFERENT_MODEL_VERSION"
    elif failure == "calibration_method_missing":
        model_result["calibration_method"] = None
    elif failure == "calibration_version_missing":
        model_result["calibration_version"] = None
    elif failure == "calibration_training_n_invalid":
        model_result["calibration_training_n"] = "not-an-integer"
    elif failure == "canonical_event_missing":
        req.sport_specific_evidence = {}
    elif failure == "research_run_id_missing":
        req.research_run_id = ""
    else:
        model_result["can_execute"] = True

    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **_kwargs: feature)
    _patch_model(monkeypatch, publishable=True)
    if failure == "artifact_checksum_missing":
        model = specialist.load_champion_model(None)
        model.artifact_checksum = ""
        monkeypatch.setattr(specialist, "load_champion_model", lambda _db: model)
    monkeypatch.setattr(
        specialist, "score_feature_row", lambda _model, _feature: model_result,
    )
    db = _DB()

    result = specialist.score_nfl_team_event(req, db=db)
    stored = db.predictions.rows[0]

    assert stored["model_probability_publishable"] is False
    assert stored["model_output_snapshot"]["row_gates_pass"] is False
    assert result["model_probability_publishable"] is False
    assert result["probability_publishable"] is False
    assert result["row_gates_pass"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize("concurrent_row_gates_pass", (True, False))
def test_concurrent_duplicate_insert_reuses_winning_immutable_row_without_upgrading_gates(
    monkeypatch, concurrent_row_gates_pass,
):
    """A uniqueness race re-reads the winner; absent/false row gates stay held."""
    monkeypatch.setattr(specialist, "_prediction_feature_row", lambda **_kwargs: _feature(2, 2))
    _patch_model(monkeypatch, publishable=True)
    db = _DB()
    insert = db.predictions
    select_calls = {"n": 0}

    def concurrent_execute():
        if insert.mode == "select":
            select_calls["n"] += 1
            if select_calls["n"] == 1:
                insert.mode = None
                return SimpleNamespace(data=[])
            matches = [
                row for row in insert.rows
                if row.get("prediction_identity_key") == insert.identity_key
            ]
            insert.mode = None
            return SimpleNamespace(data=matches[:1])

        assert insert.mode == "insert"
        winner = {
            **insert.payload,
            "score_snapshot_id": "score-concurrent-winner",
            "event_prediction_id": "prediction-concurrent-winner",
        }
        if not concurrent_row_gates_pass:
            winner["model_output_snapshot"]["row_gates_pass"] = False
        insert.rows.append(winner)
        insert.mode = None
        raise RuntimeError("concurrent writer won immutable identity insert")

    monkeypatch.setattr(insert, "execute", concurrent_execute)
    result = specialist.score_nfl_team_event(_req(), db=db)

    assert select_calls["n"] == 2
    assert len(insert.rows) == 1
    assert result["prediction_reused"] is True
    assert result["event_prediction_id"] == "prediction-concurrent-winner"
    assert result["row_gates_pass"] is concurrent_row_gates_pass
    assert result["model_probability_publishable"] is concurrent_row_gates_pass
    assert result["probability_publishable"] is concurrent_row_gates_pass
    assert result["can_execute"] is False
