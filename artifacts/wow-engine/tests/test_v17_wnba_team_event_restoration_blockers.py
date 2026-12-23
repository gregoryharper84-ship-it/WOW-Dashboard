"""WNBA team-event restoration stays fail-closed.

Binding is left to shared basketball infrastructure. These tests lock typed
HOLDs for unbound artifacts, missing tip times, midnight ``as_of`` pretip
proof, and preservation of low-history outcomes. They never bind, refit, or
write production.
"""
from datetime import date, timedelta

from basketball_team_event_specialist import MIN_PRIOR_GAMES, TrainingGame, build_pregame_features
from basketball_training_replay import persist_feature_replay
from v17.nba_candidate_binding_producer import persist_candidate_corpus_binding
from v17.wnba_team_event_restoration_blockers import (
    BINDING_LEFT_TO_SHARED_INFRASTRUCTURE,
    CALIBRATOR_UNBOUND,
    CORPUS_MANIFEST_NOT_PERSISTED,
    LOW_HISTORY_FEATURES_FABRICATED,
    PRETIP_ASOF_UNPROVEN,
    SCHEDULED_START_MISSING,
    evaluate_wnba_artifact_binding,
    evaluate_wnba_low_history_outcomes,
    evaluate_wnba_pretip_proof,
    evaluate_wnba_team_event_restoration,
    midnight_utc_as_of,
)


def _unbound_artifact(index: int = 0) -> dict:
    return {
        "artifact_id": f"wnba-{index:03d}",
        "sport": "WNBA",
        "model_artifact_version": f"WNBA_TEAM_EVENT_LOGISTIC_V1_{index:03d}",
        "artifact_checksum": "a" * 64,
        "calibrator_id": None,
        "ordered_corpus_manifest_sha256": None,
        "promoted": False,
        "active": False,
    }


def _game(game_id: str, game_date: str, home: str, away: str, **extra):
    row = {
        "game_id": game_id,
        "sport": "WNBA",
        "season": 2024,
        "game_date": game_date,
        "home_team_id": home,
        "away_team_id": away,
        "home_score": 80,
        "away_score": 70,
        "scheduled_start_utc": None,
        "settled": True,
    }
    row.update(extra)
    return row


def test_unbound_wnba_artifacts_are_never_treated_as_bound_or_nba_ready():
    report = evaluate_wnba_artifact_binding(_unbound_artifact())
    assert report["status"] == "HOLD"
    assert BINDING_LEFT_TO_SHARED_INFRASTRUCTURE in report["blockers"]
    assert CALIBRATOR_UNBOUND in report["blockers"]
    assert CORPUS_MANIFEST_NOT_PERSISTED in report["blockers"]
    assert report["runtime_ready"] is False
    assert report["binding_attempted"] is False
    assert report["nba_coefficients_reused"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_binding_producer_refuses_wnba_and_does_not_write():
    class Forbidden:
        def table(self, _name):
            raise AssertionError("WNBA binding must not read or write through the NBA producer")

    receipt = persist_candidate_corpus_binding(Forbidden(), "WNBA_TEAM_EVENT_LOGISTIC_V1_TEST", sport="WNBA")
    assert receipt["code"] == "CANDIDATE_BINDING_SPORT_UNSUPPORTED"
    assert receipt["persisted"] is False
    assert receipt["can_execute"] is False


def test_null_scheduled_start_and_midnight_as_of_cannot_prove_pretip():
    games = [_game("g1", "2024-06-01", "H", "A")]
    features = [{
        "game_id": "g1",
        "game_date": "2024-06-01",
        "as_of": midnight_utc_as_of("2024-06-01").isoformat(),
        "home_games_prior": 5,
        "away_games_prior": 5,
    }]
    report = evaluate_wnba_pretip_proof(games, features)
    assert report["status"] == "HOLD"
    assert SCHEDULED_START_MISSING in report["blockers"]
    assert PRETIP_ASOF_UNPROVEN in report["blockers"]
    assert report["scheduled_start_missing"] == 1
    assert report["midnight_utc_as_of_rows"] == 1
    assert report["can_execute"] is False


def test_even_a_populated_start_does_not_treat_midnight_as_of_as_pretip_proof():
    games = [_game("g1", "2024-06-01", "H", "A", scheduled_start_utc="2024-06-01T23:00:00+00:00")]
    features = [{
        "game_id": "g1",
        "game_date": "2024-06-01",
        "as_of": midnight_utc_as_of("2024-06-01").isoformat(),
    }]
    report = evaluate_wnba_pretip_proof(games, features)
    assert PRETIP_ASOF_UNPROVEN in report["blockers"]
    assert SCHEDULED_START_MISSING not in report["blockers"]


def test_low_history_games_remain_outcomes_without_fabricated_features():
    games = []
    start = date(2024, 5, 1)
    # Five prior games for each club, then a sixth that can receive features.
    for offset in range(MIN_PRIOR_GAMES):
        day = (start + timedelta(days=offset)).isoformat()
        games.append(TrainingGame(
            game_id=f"home-{offset}", sport="WNBA", season=2024,
            game_date=start + timedelta(days=offset),
            home_team_id="HOME", away_team_id=f"HX{offset}",
            home_score=80, away_score=70,
        ))
        games.append(TrainingGame(
            game_id=f"away-{offset}", sport="WNBA", season=2024,
            game_date=start + timedelta(days=offset),
            home_team_id=f"AX{offset}", away_team_id="AWAY",
            home_score=75, away_score=70,
        ))
    target = TrainingGame(
        game_id="target", sport="WNBA", season=2024,
        game_date=start + timedelta(days=MIN_PRIOR_GAMES),
        home_team_id="HOME", away_team_id="AWAY",
        home_score=82, away_score=79,
    )
    games.append(target)
    features = build_pregame_features(games, "WNBA")
    feature_ids = {row.game_id for row in features}
    assert "target" in feature_ids
    assert all(row.home_games_prior >= MIN_PRIOR_GAMES and row.away_games_prior >= MIN_PRIOR_GAMES for row in features)
    low_history_ids = {game.game_id for game in games} - feature_ids
    assert low_history_ids
    inventory = evaluate_wnba_low_history_outcomes(
        [{"game_id": game.game_id} for game in games],
        [{"game_id": row.game_id, "home_games_prior": row.home_games_prior, "away_games_prior": row.away_games_prior} for row in features],
    )
    assert inventory["games_without_features"] == len(low_history_ids)
    assert inventory["fabricated_feature_rows"] == 0
    assert LOW_HISTORY_FEATURES_FABRICATED not in inventory["blockers"]
    assert inventory["can_execute"] is False


def test_fabricated_low_history_features_are_a_typed_hold():
    report = evaluate_wnba_low_history_outcomes(
        [{"game_id": "early"}],
        [{"game_id": "early", "home_games_prior": 1, "away_games_prior": 1, "feature_payload": {"fabricated": True}}],
    )
    assert LOW_HISTORY_FEATURES_FABRICATED in report["blockers"]
    assert report["fabricated_feature_rows"] == 1
    assert report["status"] == "HOLD"


def test_restoration_aggregate_keeps_binding_and_publication_closed():
    games = [_game(f"g{i}", "2024-06-01", "H", "A") for i in range(3)]
    features = [{
        "game_id": "g2",
        "game_date": "2024-06-01",
        "as_of": midnight_utc_as_of("2024-06-01").isoformat(),
        "home_games_prior": 5,
        "away_games_prior": 5,
    }]
    artifacts = [_unbound_artifact(i) for i in range(3)]
    report = evaluate_wnba_team_event_restoration(games=games, features=features, artifacts=artifacts)
    assert report["status"] == "HOLD"
    assert report["unbound_artifacts"] == 3
    assert BINDING_LEFT_TO_SHARED_INFRASTRUCTURE in report["blockers"]
    assert CALIBRATOR_UNBOUND in report["blockers"]
    assert SCHEDULED_START_MISSING in report["blockers"]
    assert PRETIP_ASOF_UNPROVEN in report["blockers"]
    assert report["low_history"]["games_without_features"] == 2
    assert report["binding_persisted"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_restoration_aggregate_materializes_iterators_and_keeps_artifact_blockers():
    games = [_game("g1", "2024-06-01", "H", "A")]
    features = [{
        "game_id": "g1",
        "game_date": "2024-06-01",
        "as_of": midnight_utc_as_of("2024-06-01").isoformat(),
        "home_games_prior": 1,
        "away_games_prior": 1,
        "feature_payload": {"fabricated": True},
    }]
    artifacts = [{
        **_unbound_artifact(),
        "sport": "NBA",
        "ordered_corpus_manifest_sha256": "not-a-digest",
    }]
    report = evaluate_wnba_team_event_restoration(
        games=(row for row in games),
        features=(row for row in features),
        artifacts=artifacts,
    )
    assert report["status"] == "HOLD"
    assert LOW_HISTORY_FEATURES_FABRICATED in report["blockers"]
    assert "CANDIDATE_BINDING_SPORT_UNSUPPORTED" in report["blockers"]
    assert "ARTIFACT_ORDERED_CORPUS_MANIFEST_MALFORMED" in report["blockers"]
    assert report["low_history"]["fabricated_feature_rows"] == 1
    assert report["can_execute"] is False


def test_persist_feature_replay_as_of_is_midnight_utc_of_game_date(monkeypatch):
    captured = {}

    class Table:
        def upsert(self, payloads, on_conflict):
            captured["payloads"] = payloads
            captured["on_conflict"] = on_conflict
            return self

        def execute(self):
            return type("R", (), {"data": captured["payloads"]})()

    class Client:
        def table(self, name):
            assert name == "wow_wnba_pregame_feature_rows"
            return Table()

    games = []
    start = date(2024, 5, 1)
    for offset in range(MIN_PRIOR_GAMES + 1):
        games.append(TrainingGame(
            game_id=f"h{offset}", sport="WNBA", season=2024,
            game_date=start + timedelta(days=offset),
            home_team_id="HOME", away_team_id=f"HX{offset}",
            home_score=80, away_score=70,
        ))
        games.append(TrainingGame(
            game_id=f"a{offset}", sport="WNBA", season=2024,
            game_date=start + timedelta(days=offset),
            home_team_id=f"AX{offset}", away_team_id="AWAY",
            home_score=75, away_score=70,
        ))
    games.append(TrainingGame(
        game_id="target", sport="WNBA", season=2024,
        game_date=start + timedelta(days=MIN_PRIOR_GAMES + 1),
        home_team_id="HOME", away_team_id="AWAY",
        home_score=82, away_score=79,
    ))
    monkeypatch.setattr("basketball_training_replay.load_games", lambda _client, _sport: games)
    persist_feature_replay(Client(), "WNBA")
    assert captured["payloads"]
    for payload in captured["payloads"]:
        game = next(row for row in games if row.game_id == payload["game_id"])
        assert payload["as_of"] == midnight_utc_as_of(game.game_date).isoformat()
        assert payload["as_of"].endswith("+00:00")
