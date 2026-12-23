"""NBA fit-corpus window and standings-only selection (#1950, Class C).

Owner decision 2026-12-03: NBA trains on the last 3 complete seasons only.
The same opt-in fit path drops stored non-standings rows (postseason, play-in,
All-Star, NBA Cup Championship) by a hash-pinned ESPN event-id manifest.
load_games() default output, forward features and WNBA must not change.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import basketball_specialist_pipeline as pipeline
from basketball_specialist_pipeline import load_games
from basketball_team_event_specialist import TrainingGame
from nba_fit_corpus_window import (
    NBA_SEASON_RESET_LAST3_SEASONS,
    NBA_STD_LAST3_SEASONS,
    NbaFitCorpusError,
    apply_fit_corpus_regime,
    bare_event_id,
    load_nonstandings_event_ids,
)

ENGINE = Path(__file__).resolve().parents[1]


def _game(gid, season, day=0, sport="NBA"):
    return TrainingGame(
        game_id=gid, sport=sport, season=season,
        game_date=date(season - 1, 11, 1) + timedelta(days=day),
        home_team_id="espn-1", away_team_id="espn-2", home_score=101, away_score=99,
        source_provider="SPORTSDATAVERSE_ESPN",
    )


def _regime(tmp_path, excluded, *, max_games=1230, seasons=(2024, 2025, 2026)):
    body = {"schema": "WOW_NBA_NONSTANDINGS_EVENT_IDS_V1", "seasons": {
        str(s): {"excluded_event_ids": sorted(excluded.get(s, []))} for s in seasons}}
    path = tmp_path / "nonstandings.json"
    path.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return replace(NBA_STD_LAST3_SEASONS, manifest_path=path, manifest_sha256=digest,
                   max_games_per_season=max_games)


# ---- regime definition and pinned manifest --------------------------------

def test_regime_is_three_complete_seasons_excluding_in_progress_2027():
    r = NBA_STD_LAST3_SEASONS
    assert r.sport == "NBA"
    assert r.seasons == (2024, 2025, 2026)
    assert 2027 not in r.seasons
    assert r.max_games_per_season == 1230
    assert r.tag == "W3STD_2024_2026"


def test_committed_manifest_matches_pinned_digest_and_counts():
    r = NBA_STD_LAST3_SEASONS
    assert r.manifest_path == ENGINE / "data" / "nba_nonstandings_event_ids_2024_2026.json"
    assert hashlib.sha256(r.manifest_path.read_bytes()).hexdigest() == r.manifest_sha256
    body = json.loads(r.manifest_path.read_text(encoding="utf-8"))
    counts = {s: (e["completed_games"], e["standings_games"], e["excluded_count"])
              for s, e in body["seasons"].items()}
    # VERIFIED against stored wow_nba_training_games rows 2026-12-03.
    assert counts == {"2024": (1320, 1230, 90), "2025": (1324, 1230, 94), "2026": (1326, 1230, 96)}
    ids = load_nonstandings_event_ids(r)
    assert {s: len(v) for s, v in ids.items()} == {2024: 90, 2025: 94, 2026: 96}
    assert all(i.isdigit() for v in ids.values() for i in v)


def test_manifest_digest_mismatch_fails_closed(tmp_path):
    r = _regime(tmp_path, {2024: ["900"]})
    r.manifest_path.write_text(r.manifest_path.read_text() + " ", encoding="utf-8")
    with pytest.raises(NbaFitCorpusError) as caught:
        apply_fit_corpus_regime([_game("espn-1", 2024)], r)
    assert caught.value.code == "NBA_FIT_CORPUS_MANIFEST_DIGEST_MISMATCH"


def test_manifest_missing_a_window_season_fails_closed(tmp_path):
    r = _regime(tmp_path, {}, seasons=(2024, 2025))
    with pytest.raises(NbaFitCorpusError) as caught:
        apply_fit_corpus_regime([_game("espn-1", 2024)], r)
    assert caught.value.code == "NBA_FIT_CORPUS_MANIFEST_SEASON_MISSING"


def test_missing_manifest_file_fails_closed(tmp_path):
    r = replace(NBA_STD_LAST3_SEASONS, manifest_path=tmp_path / "absent.json")
    with pytest.raises(NbaFitCorpusError) as caught:
        apply_fit_corpus_regime([_game("espn-1", 2024)], r)
    assert caught.value.code == "NBA_FIT_CORPUS_MANIFEST_UNAVAILABLE"


# ---- selection ---------------------------------------------------------------

def test_bare_event_id_strips_only_the_espn_prefix():
    assert bare_event_id("espn-401654655") == "401654655"
    assert bare_event_id("401654655") == "401654655"
    assert bare_event_id(" espn-7 ") == "7"


def test_manifest_excludes_ids_with_and_without_espn_prefix(tmp_path):
    r = _regime(tmp_path, {2024: ["900", "901"], 2025: ["902"]})
    games = [
        _game("espn-900", 2024, 1), _game("901", 2024, 2), _game("espn-10", 2024, 3), _game("11", 2024, 4),
        _game("espn-902", 2025, 1), _game("espn-12", 2025, 2),
        _game("902", 2026, 3), _game("espn-13", 2026, 1),
    ]
    kept = apply_fit_corpus_regime(games, r)
    assert [g.game_id for g in kept] == ["espn-10", "11", "espn-12", "espn-13"]


def test_window_drops_seasons_outside_2024_2026(tmp_path):
    r = _regime(tmp_path, {})
    games = [_game("espn-1", 2023), _game("espn-2", 2024), _game("espn-3", 2025),
             _game("espn-4", 2026), _game("espn-5", 2027)]
    assert [g.season for g in apply_fit_corpus_regime(games, r)] == [2024, 2025, 2026]


def test_season_overflow_after_exclusion_raises_typed_error(tmp_path):
    r = _regime(tmp_path, {2024: ["900"]}, max_games=2)
    games = [_game("espn-900", 2024), _game("espn-1", 2024), _game("espn-2", 2024),
             _game("espn-3", 2025), _game("espn-4", 2026)]
    assert len(apply_fit_corpus_regime(games, r)) == 4  # exactly 2 retained: allowed
    games.append(_game("espn-5", 2024))
    with pytest.raises(NbaFitCorpusError) as caught:
        apply_fit_corpus_regime(games, r)
    assert caught.value.code == "NBA_FIT_CORPUS_SEASON_OVERFLOW"
    assert "2024" in str(caught.value)


def test_real_regime_rejects_1231_retained_games_in_a_complete_season():
    games = [_game(f"espn-{i}", 2024, i % 150) for i in range(1, 1232)]
    games += [_game("espn-5000001", 2025), _game("espn-5000002", 2026)]
    with pytest.raises(NbaFitCorpusError) as caught:
        apply_fit_corpus_regime(games, NBA_STD_LAST3_SEASONS)
    assert caught.value.code == "NBA_FIT_CORPUS_SEASON_OVERFLOW"
    assert isinstance(caught.value, ValueError)


def test_window_season_with_no_rows_fails_closed(tmp_path):
    r = _regime(tmp_path, {})
    with pytest.raises(NbaFitCorpusError) as caught:
        apply_fit_corpus_regime([_game("espn-1", 2024), _game("espn-2", 2026)], r)
    assert caught.value.code == "NBA_FIT_CORPUS_SEASON_ABSENT"


def test_regime_rejects_other_sports(tmp_path):
    r = _regime(tmp_path, {})
    with pytest.raises(NbaFitCorpusError) as caught:
        apply_fit_corpus_regime([_game("espn-1", 2024, sport="WNBA")], r)
    assert caught.value.code == "NBA_FIT_CORPUS_SPORT_MISMATCH"


# ---- load_games default is unchanged ----------------------------------------

class _Query:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self._range = (0, 999)

    def select(self, *a, **k):
        self.calls.append(("select", a))
        return self

    def eq(self, *a, **k):
        self.calls.append(("eq", a))
        return self

    def order(self, *a, **k):
        self.calls.append(("order", a))
        return self

    def range(self, start, end):
        self._range = (start, end)
        self.calls.append(("range", (start, end)))
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows[self._range[0]:self._range[1] + 1])


class _Client:
    def __init__(self, rows):
        self.query = _Query(rows)
        self.tables = []

    def table(self, name):
        self.tables.append(name)
        return self.query


def _stored(gid, season, day):
    return {"game_id": gid, "season": season, "game_date": (date(season - 1, 11, 1) + timedelta(days=day)).isoformat(),
            "home_team_id": "espn-1", "away_team_id": "espn-2", "home_score": 100, "away_score": 90,
            "source_provider": "SPORTSDATAVERSE_ESPN"}


# One real non-standings id per window season, with and without the prefix,
# plus raw-id history (2022), mixed 2023 and the in-progress 2027 season.
_REAL_EXCLUDED = {2024: "401654655", 2025: "401752955", 2026: "401838140"}
_STORED = [
    _stored("401360001", 2022, 1), _stored("401500001", 2023, 1), _stored("espn-401500002", 2023, 2),
    _stored("espn-401600001", 2024, 1), _stored("espn-" + _REAL_EXCLUDED[2024], 2024, 2),
    _stored("espn-401700001", 2025, 1), _stored(_REAL_EXCLUDED[2025], 2025, 2),
    _stored("espn-401800001", 2026, 1), _stored("espn-" + _REAL_EXCLUDED[2026], 2026, 2),
    _stored("espn-401900001", 2027, 1),
]


def test_real_manifest_contains_the_fixture_ids():
    ids = load_nonstandings_event_ids(NBA_STD_LAST3_SEASONS)
    assert all(_REAL_EXCLUDED[s] in ids[s] for s in _REAL_EXCLUDED)


def test_load_games_default_output_is_unchanged():
    client = _Client(list(_STORED))
    games = load_games(client, "NBA")
    assert [g.game_id for g in games] == [r["game_id"] for r in _STORED]
    assert [g.season for g in games] == [r["season"] for r in _STORED]
    assert all(g.sport == "NBA" and g.source_provider == "SPORTSDATAVERSE_ESPN" for g in games)
    assert client.tables == ["wow_nba_training_games"]
    assert ("eq", ("settled", True)) in client.query.calls
    assert [c for c in client.query.calls if c[0] == "order"] == [("order", ("game_date",)), ("order", ("game_id",))]


def test_load_games_with_regime_returns_standings_rows_in_window_only():
    games = load_games(_Client(list(_STORED)), "NBA", NBA_STD_LAST3_SEASONS)
    assert [g.game_id for g in games] == ["espn-401600001", "espn-401700001", "espn-401800001"]


def test_load_games_wnba_default_is_unchanged_and_rejects_nba_regime():
    rows = [dict(r) for r in _STORED]
    client = _Client(rows)
    games = load_games(client, "WNBA")
    assert client.tables == ["wow_wnba_training_games"]
    assert [g.game_id for g in games] == [r["game_id"] for r in rows]
    with pytest.raises(NbaFitCorpusError) as caught:
        load_games(_Client(rows), "WNBA", NBA_STD_LAST3_SEASONS)
    assert caught.value.code == "NBA_FIT_CORPUS_SPORT_MISMATCH"


# ---- fit_and_persist wiring ---------------------------------------------------

def _run_fit(monkeypatch, sport, *, registered=None, clear_fit_regimes=False, regime=None):
    writes, upserts, load_calls = {}, [], []
    decision_kwargs = []

    class FakeTable:
        def __init__(self, name):
            self.name = name

        def insert(self, row):
            writes[self.name] = row
            return self

        def upsert(self, row, **_kw):
            upserts.append((self.name, row))
            return self

        def select(self, *_a, **_k):
            return self

        def eq(self, *_a):
            return self

        def limit(self, *_a):
            return self

        def execute(self):
            if self.name == "wow_basketball_team_event_certification":
                return SimpleNamespace(data=[] if registered is None else [registered])
            return SimpleNamespace(data=[])

    class FakeDb:
        def table(self, name):
            return FakeTable(name)

    feature_names = tuple(pipeline.FEATURE_NAMES)
    checksum_body = {
        "sport": sport,
        "model_family": pipeline.MODEL_FAMILY,
        "model_artifact_version": "PENDING",
        "feature_schema_version": pipeline.FEATURE_SCHEMA_VERSION,
        "feature_names": feature_names,
        "intercept": 0.1,
        "coefficients": tuple(0.01 for _ in feature_names),
        "means": tuple(0.0 for _ in feature_names),
        "scales": tuple(1.0 for _ in feature_names),
    }

    def fake_asdict(obj):
        payload = dict(vars(obj))
        payload.update(checksum_body)
        payload["model_artifact_version"] = getattr(
            obj, "model_artifact_version", checksum_body["model_artifact_version"]
        )
        return payload

    artifact = SimpleNamespace(
        sport=sport,
        model_family=pipeline.MODEL_FAMILY,
        model_artifact_version="PENDING",
        feature_schema_version=pipeline.FEATURE_SCHEMA_VERSION,
        feature_names=feature_names,
        intercept=0.1,
        coefficients=tuple(0.01 for _ in feature_names),
        means=tuple(0.0 for _ in feature_names),
        scales=tuple(1.0 for _ in feature_names),
        training_row_count=300, holdout_row_count=80, train_start_date="2024-01-01",
        train_end_date="2026-01-01", holdout_brier=0.24, holdout_log_loss=0.67, holdout_accuracy=0.6,
        artifact_checksum="",
    )
    decision = SimpleNamespace(capability_status="SHADOW", reason_code="CERTIFICATION_REPLAY_REQUIRED")
    calibration = SimpleNamespace(
        result=None, coefficients=SimpleNamespace(a=0.1, b=0.9),
        metrics=SimpleNamespace(brier=0.24, log_loss=0.65, ece=0.05, calibration_bias=0.01),
    )
    trained_versions = []

    def fake_load(*args):
        load_calls.append(args)
        return [object()]

    def fake_train(*_a, **kw):
        trained_versions.append(kw["model_artifact_version"])
        artifact.model_artifact_version = kw["model_artifact_version"]
        body = fake_asdict(artifact)
        checksum_fields = (
            "sport", "model_family", "model_artifact_version", "feature_schema_version",
            "feature_names", "intercept", "coefficients", "means", "scales",
        )
        artifact.artifact_checksum = pipeline._canonical_sha256(
            {field: body[field] for field in checksum_fields}
        )
        return artifact

    def fake_decision(*_a, **kw):
        decision_kwargs.append(kw)
        return decision

    if clear_fit_regimes:
        monkeypatch.setattr(pipeline, "FIT_CORPUS_REGIMES", {})
    if regime is not None:
        monkeypatch.setattr(pipeline, "FIT_CORPUS_REGIMES", {"NBA": regime})

    monkeypatch.setattr(pipeline, "load_games", fake_load)
    monkeypatch.setattr(pipeline, "build_fit_features", lambda *_a: [object()])
    monkeypatch.setattr(pipeline, "train_specialist", fake_train)
    monkeypatch.setattr(
        pipeline,
        "_training_dataset_identity",
        lambda sport_name, games, features, *, provenance_complete, fit_regime: {
            "training_dataset_hash": "7" * 64 if provenance_complete else None,
            "training_dataset_hash_scope": pipeline.TRAINING_DATASET_HASH_SCOPE,
            "training_event_ids_sha256": "6" * 64,
            "training_event_ids_hash_scope": pipeline.TRAINING_EVENT_IDS_HASH_SCOPE,
            "training_corpus_row_count": len(games),
            "training_feature_row_count": len(features),
        },
    )
    monkeypatch.setattr(
        pipeline,
        "_training_code_identity",
        lambda _regime: ("8" * 64, [{"path": "test-fixture.py", "sha256": "9" * 64}]),
    )
    monkeypatch.setattr(pipeline, "disjoint_calibration_and_holdout", lambda *_a: ([object()], [object()]))
    monkeypatch.setattr(pipeline, "_walk_forward_raw",
                        lambda *_a: ([0.4] * 240, [0, 1] * 120, [i // 40 for i in range(240)],
                                     ["2025-01-01T00:00:00+00:00"] * 240))
    monkeypatch.setattr(pipeline, "phase_b_platt", lambda *_a: calibration)
    monkeypatch.setattr(pipeline, "evaluate_untouched_calibrated_holdout", lambda *_a: {"holdout_rows": 80})
    monkeypatch.setattr(pipeline, "certification_decision", fake_decision)
    monkeypatch.setattr(pipeline, "asdict", fake_asdict)
    monkeypatch.setattr(pipeline, "build_shadow_binary_calibration_artifact",
                        lambda **_kw: ({"certification_status": "SHADOW"}, "c" * 64))
    result = pipeline.fit_and_persist(sport, client=FakeDb(), provenance_complete=True)
    return result, writes, upserts, load_calls, trained_versions, decision_kwargs


@pytest.mark.parametrize("override, regime_used, design", [
    (None, NBA_SEASON_RESET_LAST3_SEASONS, {"feature_design": "SEASON_RESET_FORM"}),  # the daily default
    (NBA_STD_LAST3_SEASONS, NBA_STD_LAST3_SEASONS, {}),
])
def test_nba_fit_uses_the_regime_and_tags_every_version(monkeypatch, override, regime_used, design):
    tag = regime_used.tag
    result, writes, upserts, load_calls, trained, decision_kwargs = _run_fit(monkeypatch, "NBA", regime=override)
    assert len(load_calls) == 1
    assert load_calls[0][1:] == ("NBA", regime_used)
    model = writes["wow_basketball_team_event_model_artifacts"]
    calibrator = writes["wow_basketball_team_event_calibrators"]
    assert re.fullmatch(rf"NBA_TEAM_EVENT_LOGISTIC_V1_{tag}_\d{{8}}T\d{{6}}Z", model["model_artifact_version"])
    assert trained == [model["model_artifact_version"]]
    assert re.fullmatch(rf"NBA_TEAM_EVENT_PLATT_V1_{tag}_\d{{8}}T\d{{6}}Z", calibrator["calibrator_version"])
    assert calibrator["model_artifact_version"] == model["model_artifact_version"]
    regime = result["fit_corpus_regime"]
    assert regime == {
        "tag": tag, **design, "seasons": [2024, 2025, 2026], "max_games_per_season": 1230,
        "nonstandings_manifest": "data/nba_nonstandings_event_ids_2024_2026.json",
        "nonstandings_manifest_sha256": NBA_STD_LAST3_SEASONS.manifest_sha256,
        "forward_features_regime_matched": False,
    }
    # Owner hold: fixed-regime fits stay SHADOW and never replace the shared pointer.
    assert upserts == []
    assert result["persisted_status"] == "SHADOW"
    assert result["persisted_reason"] == "NBA_FIXED_WINDOW_FORWARD_FEATURE_REGIME_UNVERIFIED"
    assert result["registered_candidate_version"] is None
    assert result["registered_candidate_frozen"] is False
    assert decision_kwargs[0]["provenance_complete"] is False
    assert result["provenance_complete"] is False
    assert model["active"] is False and model["promoted"] is False
    assert calibrator["active"] is False and calibrator["promoted"] is False
    assert result["promotion_attempted"] is False and result["can_execute"] is False

    payload = model["artifact_payload"]
    notes = payload["certification_notes"]
    assert notes["model_artifact_version"] == model["model_artifact_version"]
    assert notes["calibration_training_cutoff"] == "2026-01-01"
    assert notes["calibration_training_rows"] == 1
    assert notes["calibration_holdout_overlap_rows"] == 0
    assert notes["fit_corpus_regime"] == regime
    assert notes["promotion_attempted"] is False and notes["can_execute"] is False
    assert notes["untouched_holdout_evidence"] == {
        "holdout_rows": 80,
        "model_artifact_version": model["model_artifact_version"],
    }


def test_nba_fixed_regime_artifact_payload_evidence_is_replay_resolvable(monkeypatch):
    from v17.nba_team_event_certification_replay import _resolve_candidate_replay_evidence

    _result, writes, *_ = _run_fit(monkeypatch, "NBA")
    model = writes["wow_basketball_team_event_model_artifacts"]
    payload = model["artifact_payload"]
    notes, bound = _resolve_candidate_replay_evidence(
        candidate_scoped=True,
        binding={},
        certification_row=None,
        artifact_row={
            "artifact_payload": payload,
            "model_artifact_version": model["model_artifact_version"],
        },
    )
    assert bound is True
    assert notes["model_artifact_version"] == model["model_artifact_version"]
    assert notes["calibration_training_cutoff"] == "2026-01-01"
    assert notes["calibration_training_rows"] == 1
    assert notes["calibration_holdout_overlap_rows"] == 0
    assert notes["untouched_holdout_evidence"]["holdout_rows"] == 80
    assert notes["untouched_holdout_evidence"]["model_artifact_version"] == model["model_artifact_version"]



def test_nba_fixed_regime_fit_returns_known_frozen_pointer_only(monkeypatch):
    frozen = {
        "capability_status": "SHADOW",
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
    }
    result, writes, upserts, _load, _trained, decision_kwargs = _run_fit(
        monkeypatch, "NBA", registered=frozen,
    )
    assert upserts == []
    assert result["persisted_status"] == "SHADOW"
    assert result["persisted_reason"] == "NBA_FIXED_WINDOW_FORWARD_FEATURE_REGIME_UNVERIFIED"
    assert result["registered_candidate_frozen"] is True
    assert result["registered_candidate_version"] == frozen["model_artifact_version"]
    assert result["registered_candidate_version"] != writes[
        "wow_basketball_team_event_model_artifacts"
    ]["model_artifact_version"]
    assert decision_kwargs[0]["provenance_complete"] is False
    assert result["can_execute"] is False


def test_nba_no_regime_path_still_upserts_shared_certification_pointer(monkeypatch):
    result, writes, upserts, load_calls, _trained, decision_kwargs = _run_fit(
        monkeypatch, "NBA", clear_fit_regimes=True,
    )
    assert len(load_calls) == 1 and load_calls[0][1:] == ("NBA",)
    assert [name for name, _row in upserts] == ["wow_basketball_team_event_certification"]
    assert "fit_corpus_regime" not in result
    assert "fit_corpus_regime" not in upserts[0][1]["certification_notes"]
    assert result["persisted_status"] == "SHADOW"
    assert result["persisted_reason"] == "CERTIFICATION_REPLAY_REQUIRED"
    assert result["registered_candidate_version"] == writes[
        "wow_basketball_team_event_model_artifacts"
    ]["model_artifact_version"]
    assert decision_kwargs[0]["provenance_complete"] is True
    assert result["provenance_complete"] is True
    assert result["can_execute"] is False
    payload = writes["wow_basketball_team_event_model_artifacts"]["artifact_payload"]
    assert "certification_notes" not in payload
    assert "untouched_holdout_evidence" not in payload


def test_wnba_fit_path_is_unchanged(monkeypatch):
    result, writes, upserts, load_calls, _, decision_kwargs = _run_fit(monkeypatch, "WNBA")
    assert len(load_calls) == 1 and load_calls[0][1:] == ("WNBA",)
    assert re.fullmatch(r"WNBA_TEAM_EVENT_LOGISTIC_V1_\d{8}T\d{6}Z",
                        writes["wow_basketball_team_event_model_artifacts"]["model_artifact_version"])
    assert re.fullmatch(r"WNBA_TEAM_EVENT_PLATT_V1_\d{8}T\d{6}Z",
                        writes["wow_basketball_team_event_calibrators"]["calibrator_version"])
    assert "fit_corpus_regime" not in result
    assert "fit_corpus_regime" not in upserts[0][1]["certification_notes"]
    assert decision_kwargs[0]["provenance_complete"] is True
    assert result["provenance_complete"] is True
    assert result["can_execute"] is False
    payload = writes["wow_basketball_team_event_model_artifacts"]["artifact_payload"]
    assert "certification_notes" not in payload
    assert "untouched_holdout_evidence" not in payload


def test_forward_feature_and_replay_callers_keep_the_default_loader():
    for rel in ("v17/basketball_team_event_forward_features.py", "v17/spread_forward_shadow_leagues.py",
                "basketball_training_replay.py", "v17/team_state_challenger_maintenance.py"):
        text = (ENGINE / rel).read_text(encoding="utf-8")
        assert "NBA_STD_LAST3_SEASONS" not in text and "fit_corpus_regime" not in text, rel

