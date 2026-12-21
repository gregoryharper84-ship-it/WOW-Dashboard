"""NCAAB identical result-form duplicates, team-side semantics, prior-event lists."""
from __future__ import annotations

from copy import deepcopy

import pytest

from v17.binary_candidate_lifecycle import BinaryTrainingRow
from v17.ncaab_training_row_identity import (
    DYNAMIC_FAMILY,
    RESULT_FORM_FAMILY,
    NCAABTrainingRowIdentityError,
    _manifest,
    assert_prior_events_precede_target,
    canonicalize_fit_rows_to_persisted_ledger,
    classify_event_versions,
    fitted_identity,
    is_identical_source_refresh,
    payloads_excluding_identical_refreshes,
)
from v17 import team_state_challenger_training as training


FEATURES = {
    "home_recent_win_rate": 1.0,
    "away_recent_win_rate": 1.0,
    "home_recent_point_diff": 28.285714285714285,
    "away_recent_point_diff": 27.285714285714285,
}


def _result_form_row(*, created_at: str, source_sha: str, manifest_sha: str) -> dict:
    return {
        "created_at": created_at,
        "sport": "NCAAB",
        "league": "NCAAB",
        "model_family": RESULT_FORM_FAMILY,
        "feature_schema_version": "NCAAB_TEAM_FORM_PRIOR_V1",
        "official_event_id": "NCAAB:401364342",
        "event_start_time": "2021-12-04T02:00:00+00:00",
        "feature_as_of": "2021-12-04T01:59:59+00:00",
        "features": dict(FEATURES),
        "outcome_json": {"home_win": True},
        "source_manifest": {
            "policy": "SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1",
            "game_id": "401364342",
            "source_sha256": source_sha,
            "home_prior_event_ids": ["401369133", "401372164", "401372165"],
            "away_prior_event_ids": ["401372121", "401372122", "401372123"],
            "market_features_used": False,
        },
        "source_manifest_sha256": manifest_sha,
        "market_features_used": False,
        "can_execute": False,
    }


def _dynamic_row(*, created_at: str, source_sha: str, manifest_sha: str) -> dict:
    return {
        "created_at": created_at,
        "sport": "NCAAB",
        "league": "NCAAB",
        "model_family": DYNAMIC_FAMILY,
        "feature_schema_version": "NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2",
        "official_event_id": "NCAAB:401364342",
        "event_start_time": "2021-12-04T02:00:00+00:00",
        "feature_as_of": "2021-12-04T01:59:59+00:00",
        "features": {"home_win_rate_l5": 1.0, "away_win_rate_l5": 1.0, "home_games_prior": 7, "away_games_prior": 7},
        "outcome_json": {"home_win": True},
        "source_manifest": {
            "program": "LLP_DYNAMIC_TEAM_STATE_CHALLENGER_V1",
            "event_id": "NCAAB:401364342",
            "home_prior_events": 7,
            "away_prior_events": 7,
            "source_manifest": {"sha256": source_sha, "license": "CC-BY-4.0"},
            "market_features_used": False,
        },
        "source_manifest_sha256": manifest_sha,
        "market_features_used": False,
        "can_execute": False,
    }


def test_result_form_duplicate_is_source_refresh_not_home_away_split():
    first = _result_form_row(
        created_at="2026-10-09T21:35:47+00:00",
        source_sha="1b498227c26a40e2793c906fd293c070081d9d8a9308d0247cda537388d268b7",
        manifest_sha="2d2017abfede6cc9a39caf9fd88d57d45a971d624357704f963222f6a50cdf2b",
    )
    second = _result_form_row(
        created_at="2026-12-12T05:52:04+00:00",
        source_sha="c7cbbb2db7a94fce24f1e928ce43a83e56d15be1ed99cb037e39056d70d2f5ca",
        manifest_sha="9d63448682eeb6841b86aaa83d0ab99961f7c1869120eba4726e2d0ee903cf6b",
    )
    assert is_identical_source_refresh(first, second) is True
    assert "home_recent_win_rate" in first["features"]
    assert "away_recent_win_rate" in first["features"]
    report = classify_event_versions([first, second])
    assert report["identical_duplicate_pairs"] == 1
    assert report["rows_missing_home_or_away_features"] == 0
    assert report["result_form_family_preserved"] is True
    assert report["can_execute"] is False


def test_dynamic_family_is_classified_separately_and_never_dropped():
    result_form = [
        _result_form_row(created_at="2026-10-09T21:35:47+00:00", source_sha="a" * 64, manifest_sha="b" * 64),
        _result_form_row(created_at="2026-12-12T05:52:04+00:00", source_sha="c" * 64, manifest_sha="d" * 64),
    ]
    dynamic = [
        _dynamic_row(created_at="2026-09-17T21:51:24+00:00", source_sha="a" * 64, manifest_sha="e" * 64),
        _dynamic_row(created_at="2026-12-12T07:19:06+00:00", source_sha="c" * 64, manifest_sha="f" * 64),
    ]
    report = classify_event_versions(result_form + dynamic)
    assert set(report["families_seen"]) == {RESULT_FORM_FAMILY, DYNAMIC_FAMILY}
    assert report["dynamic_family_preserved"] is True
    assert report["identical_duplicate_pairs"] == 2
    kept = payloads_excluding_identical_refreshes(dynamic[:1], dynamic[1:])
    assert kept == []
    changed = deepcopy(dynamic[1])
    changed["features"] = dict(changed["features"])
    changed["features"]["home_win_rate_l5"] = 0.5
    kept_changed = payloads_excluding_identical_refreshes(dynamic[:1], [changed])
    assert len(kept_changed) == 1


def test_feature_value_change_is_classified_as_a_new_fitted_version():
    first = _dynamic_row(created_at="2026-09-17T21:51:24+00:00", source_sha="a" * 64, manifest_sha="e" * 64)
    first["features"] = dict(first["features"])
    first["features"]["home_win_rate_l5"] = 0.8
    second = deepcopy(first)
    second["created_at"] = "2026-12-12T07:19:06+00:00"
    second["features"] = dict(second["features"])
    second["features"]["home_win_rate_l5"] = 0.4
    second["source_manifest_sha256"] = "f" * 64
    report = classify_event_versions([first, second])
    assert report["feature_changing_version_groups"] == 1
    assert report["identical_duplicate_pairs"] == 0
    assert report["dynamic_family_preserved"] is True


def test_result_form_prior_event_ids_must_precede_target_kickoff():
    row = _result_form_row(created_at="2026-10-09T21:35:47+00:00", source_sha="a" * 64, manifest_sha="b" * 64)
    starts = {
        "401369133": "2021-11-20T00:00:00+00:00",
        "401372164": "2021-11-22T00:00:00+00:00",
        "401372165": "2021-11-24T00:00:00+00:00",
        "401372121": "2021-11-19T00:00:00+00:00",
        "401372122": "2021-11-21T00:00:00+00:00",
        "401372123": "2021-11-23T00:00:00+00:00",
    }
    assert_prior_events_precede_target(row, starts)
    starts["401372123"] = "2021-12-04T02:00:00+00:00"
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        assert_prior_events_precede_target(row, starts)
    assert caught.value.code == "NCAAB_PRIOR_EVENT_NOT_CHRONOLOGICAL"


def test_target_game_id_cannot_appear_in_prior_lists():
    row = _result_form_row(created_at="2026-10-09T21:35:47+00:00", source_sha="a" * 64, manifest_sha="b" * 64)
    row["source_manifest"]["home_prior_event_ids"] = ["401364342"]
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        assert_prior_events_precede_target(row, {"401364342": "2021-12-04T02:00:00+00:00"})
    assert caught.value.code == "NCAAB_PRIOR_EVENT_INCLUDES_TARGET"


class _LedgerQuery:
    def __init__(self, db):
        self.db = db
        self.filters = {}
        self.payload = None
        self.bounds = None

    def select(self, *_a, **_k):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def order(self, *_a, **_k):
        return self

    def range(self, start, end):
        self.bounds = (start, end)
        return self

    def upsert(self, payload, **_k):
        self.payload = [dict(row) for row in payload]
        return self

    def execute(self):
        from types import SimpleNamespace
        if self.payload is not None:
            self.db.upserts.extend(self.payload)
            self.db.rows.extend(self.payload)
            return SimpleNamespace(data=self.payload)
        rows = [
            row for row in self.db.rows
            if all(row.get(k) == v for k, v in self.filters.items())
        ]
        if self.bounds:
            rows = rows[self.bounds[0]: self.bounds[1] + 1]
        return SimpleNamespace(data=rows)


class _Ledger:
    def __init__(self, rows):
        self.rows = list(rows)
        self.upserts = []

    def table(self, name):
        assert name == "wow_d1_training_rows"
        return _LedgerQuery(self)


def test_ncaab_dynamic_persist_skips_identical_source_refresh_and_keeps_family():
    existing = _dynamic_row(created_at="2026-09-17T21:51:24+00:00", source_sha="a" * 64, manifest_sha="e" * 64)
    refresh = _dynamic_row(created_at="2026-12-12T07:19:06+00:00", source_sha="c" * 64, manifest_sha="f" * 64)
    db = _Ledger([existing])
    row = BinaryTrainingRow(
        refresh["official_event_id"],
        refresh["event_start_time"],
        refresh["feature_as_of"],
        True,
        refresh["features"],
        refresh["source_manifest_sha256"],
    )
    training._persist_rows(
        db,
        sport="NCAAB",
        league="NCAAB",
        schema="NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2",
        model_family=DYNAMIC_FAMILY,
        rows=[row],
        metadata=[{"source_manifest": refresh["source_manifest"]}],
        multiclass=False,
    )
    assert db.upserts == []
    assert all(item["model_family"] == DYNAMIC_FAMILY for item in db.rows)


class _TrainQuery:
    def __init__(self, db, table):
        self.db = db
        self.table = table
        self.filters = {}
        self.payload = None
        self.bounds = None

    def select(self, *_a, **_k):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def order(self, *_a, **_k):
        return self

    def range(self, start, end):
        self.bounds = (start, end)
        return self

    def limit(self, n):
        self.bounds = (0, n - 1)
        return self

    def upsert(self, payload, **_k):
        rows = payload if isinstance(payload, list) else [payload]
        self.payload = [dict(row) for row in rows]
        return self

    def execute(self):
        from types import SimpleNamespace
        if self.payload is not None:
            if self.table == "wow_d1_training_rows":
                self.db.upserts.extend(self.payload)
                self.db.rows.extend(self.payload)
            else:
                self.db.candidates.extend(self.payload)
            return SimpleNamespace(data=self.payload)
        source = self.db.rows if self.table == "wow_d1_training_rows" else self.db.candidates
        rows = [row for row in source if all(row.get(k) == v for k, v in self.filters.items())]
        if self.bounds:
            rows = rows[self.bounds[0]: self.bounds[1] + 1]
        return SimpleNamespace(data=rows)


class _TrainDB:
    def __init__(self, rows):
        self.rows = list(rows)
        self.upserts = []
        self.candidates = []

    def table(self, name):
        assert name in {"wow_d1_training_rows", "wow_d1_candidate_artifacts"}
        return _TrainQuery(self, name)


def _ncaab_events(source_tag: str, n: int = 90):
    from datetime import datetime, timedelta, timezone
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    teams = [f"T{i}" for i in range(10)]
    rows = []
    for i in range(n):
        home = teams[i % 10]
        away = teams[(i * 3 + 1) % 10]
        if home == away:
            away = teams[(teams.index(home) + 1) % 10]
        hs = 100 + (i % 11)
        aws = 96 + ((i * 7) % 13)
        rows.append({
            "event_id": f"NCAAB:E{i}",
            "event_start_time": (base + timedelta(days=i)).isoformat(),
            "season": 2025 if i < 45 else 2026,
            "home_team": home,
            "away_team": away,
            "home_score": hs,
            "away_score": aws,
            "home_process_margin": (hs - aws) * 0.7,
            "away_process_margin": (aws - hs) * 0.7,
            "source_manifest": {"source": "TEST_PRIOR_ONLY", "sha256": source_tag},
        })
    return rows


def test_hash_only_ncaab_refresh_fits_the_persisted_ledger_identity(monkeypatch):
    from types import SimpleNamespace
    from v17 import binary_candidate_lifecycle as lifecycle

    original_events = _ncaab_events("a" * 64)
    persisted_rows, persisted_meta, names = training.build_dynamic_binary_rows(
        original_events, expected_season_games=31,
    )
    ledger = []
    for row, meta in zip(persisted_rows, persisted_meta):
        ledger.append({
            "created_at": "2026-09-17T21:51:24+00:00",
            "sport": "NCAAB",
            "league": "NCAAB",
            "model_family": DYNAMIC_FAMILY,
            "feature_schema_version": "NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2",
            "official_event_id": row.event_id,
            "event_start_time": row.event_start_time,
            "feature_as_of": row.feature_as_of,
            "features": dict(row.features),
            "outcome_json": {"home_win": bool(row.positive_outcome)},
            "source_manifest": dict(meta["source_manifest"]),
            "source_manifest_sha256": row.source_manifest_sha256,
            "market_features_used": False,
            "can_execute": False,
        })
    refreshed_events = _ncaab_events("c" * 64)
    incoming_rows, incoming_meta, _ = training.build_dynamic_binary_rows(
        refreshed_events, expected_season_games=31,
    )
    assert [row.source_manifest_sha256 for row in incoming_rows] != [
        row.source_manifest_sha256 for row in persisted_rows
    ]
    canonical_rows, _ = canonicalize_fit_rows_to_persisted_ledger(
        ledger,
        incoming_rows,
        incoming_meta,
        sport="NCAAB",
        league="NCAAB",
        schema="NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2",
        model_family=DYNAMIC_FAMILY,
    )
    assert [row.source_manifest_sha256 for row in canonical_rows] == [
        row.source_manifest_sha256 for row in persisted_rows
    ]

    captured = []

    def fitted(rows, *, model_family, feature_names, min_rows):
        captured.append(list(rows))
        return SimpleNamespace(
            artifact_payload={"candidate_only": True},
            dataset_hash=lifecycle._dataset_hash(rows, tuple(feature_names), model_family),
            calibrator_payload={"method": "TEST"},
            metrics=lifecycle.BinaryCandidateMetrics(
                train_n=len(rows),
                calibration_n=1,
                test_n=1,
                raw_brier=0.21,
                calibrated_brier=0.20,
                baseline_brier=0.25,
                raw_log_loss=0.61,
                calibrated_log_loss=0.60,
                baseline_log_loss=0.69,
                ece=0.03,
            ),
            research_screen_pass=True,
        )

    monkeypatch.setattr(lifecycle, "train_binary_candidate", fitted)
    db = _TrainDB(ledger)
    training.train_binary_challenger(
        db,
        sport="NCAAB",
        league="NCAAB",
        events=refreshed_events,
        expected_season_games=31,
        training_code_sha="a" * 40,
        min_rows=1,
    )
    assert captured
    fit_hash = lifecycle._dataset_hash(captured[0], names, DYNAMIC_FAMILY)
    replay_rows = [
        BinaryTrainingRow(
            row.event_id,
            row.event_start_time,
            row.feature_as_of,
            row.positive_outcome,
            dict(row.features),
            row.source_manifest_sha256,
        )
        for row in persisted_rows
    ]
    replay_hash = lifecycle._dataset_hash(replay_rows, names, DYNAMIC_FAMILY)
    assert fit_hash == replay_hash
    assert db.upserts == []
    assert db.candidates
    assert db.candidates[0]["training_dataset_hash"] == replay_hash
    assert db.candidates[0]["can_execute"] is False


def test_identity_fail_closed_paths_reject_unsupported_or_incomplete_rows():
    row = _result_form_row(created_at="2026-10-09T21:35:47+00:00", source_sha="a" * 64, manifest_sha="b" * 64)
    row["event_start_time"] = "2021-12-04T02:00:00"
    row["feature_as_of"] = "2021-12-04T01:59:59"
    identity = fitted_identity(row)
    assert identity["event_start_time"].endswith("+00:00")
    assert identity["feature_as_of"].endswith("+00:00")

    bad_family = dict(row)
    bad_family["model_family"] = "OTHER"
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        fitted_identity(bad_family)
    assert caught.value.code == "NCAAB_TRAINING_ROW_FAMILY_UNSUPPORTED"
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        classify_event_versions([bad_family])
    assert caught.value.code == "NCAAB_TRAINING_ROW_FAMILY_UNSUPPORTED"

    missing_event = dict(row)
    missing_event["official_event_id"] = ""
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        classify_event_versions([missing_event])
    assert caught.value.code == "NCAAB_TRAINING_ROW_EVENT_ID_MISSING"

    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        _manifest({"source_manifest": "bad"})
    assert caught.value.code == "NCAAB_TRAINING_ROW_MANIFEST_INVALID"
    nested = _manifest({"source_manifest": {"source_manifest": {"sha256": "a" * 64}}})
    assert nested["sha256"] == "a" * 64
    flat = _manifest({"source_manifest": {"sha256": "b" * 64}})
    assert flat["sha256"] == "b" * 64

    dynamic = _dynamic_row(created_at="2026-09-17T21:51:24+00:00", source_sha="a" * 64, manifest_sha="e" * 64)
    dynamic["features"] = {"home_win_rate_l5": 1.0}
    report = classify_event_versions([dynamic])
    assert report["rows_missing_home_or_away_features"] == 1

    assert_prior_events_precede_target(dynamic, {})
    missing_priors = deepcopy(row)
    missing_priors["source_manifest"] = dict(missing_priors["source_manifest"])
    missing_priors["source_manifest"]["home_prior_event_ids"] = []
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        assert_prior_events_precede_target(missing_priors, {})
    assert caught.value.code == "NCAAB_PRIOR_EVENT_LIST_MISSING"
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        assert_prior_events_precede_target(row, {})
    assert caught.value.code == "NCAAB_PRIOR_EVENT_START_MISSING"


def test_existing_family_row_scan_reads_past_the_first_thousand_row_page():
    fillers = []
    for index in range(1000):
        filler = _dynamic_row(created_at="2026-09-17T21:51:24+00:00", source_sha="a" * 64, manifest_sha="e" * 64)
        filler["official_event_id"] = f"NCAAB:FILLER-{index}"
        fillers.append(filler)
    existing = _dynamic_row(created_at="2026-09-17T21:51:24+00:00", source_sha="a" * 64, manifest_sha="e" * 64)
    refresh = _dynamic_row(created_at="2026-12-12T07:19:06+00:00", source_sha="c" * 64, manifest_sha="f" * 64)
    db = _Ledger(fillers + [existing])
    scanned = training._existing_family_rows(
        db,
        sport="NCAAB",
        schema="NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2",
        model_family=DYNAMIC_FAMILY,
    )
    assert len(scanned) == 1001
    row = BinaryTrainingRow(
        refresh["official_event_id"],
        refresh["event_start_time"],
        refresh["feature_as_of"],
        True,
        refresh["features"],
        refresh["source_manifest_sha256"],
    )
    training._persist_rows(
        db,
        sport="NCAAB",
        league="NCAAB",
        schema="NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2",
        model_family=DYNAMIC_FAMILY,
        rows=[row],
        metadata=[{"source_manifest": refresh["source_manifest"]}],
        multiclass=False,
    )
    assert db.upserts == []
    assert any(item["official_event_id"] == existing["official_event_id"] for item in db.rows)
