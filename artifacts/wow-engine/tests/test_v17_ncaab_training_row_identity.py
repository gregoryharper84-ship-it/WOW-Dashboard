"""NCAAB identical result-form duplicates, team-side semantics, prior-event lists."""
from __future__ import annotations

from copy import deepcopy

import pytest

from v17.binary_candidate_lifecycle import BinaryTrainingRow
from v17.ncaab_training_row_identity import (
    DYNAMIC_FAMILY,
    RESULT_FORM_FAMILY,
    NCAABTrainingRowIdentityError,
    assert_prior_events_precede_target,
    classify_event_versions,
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
