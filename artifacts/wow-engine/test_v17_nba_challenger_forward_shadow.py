"""NBA challenger forward shadow: frozen model, parity, pre-tipoff capture, pairing."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path

import pytest

from basketball_team_event_specialist import FEATURE_NAMES, TrainingGame
from nba_season_isolated_features import build_season_isolated_features
from scripts import fit_nba_season_isolated_challenger as fitter
from test_v17_nba_candidate_forward_shadow import _DB, _sched
from v17 import basketball_model_maintenance as maintenance
from v17 import nba_candidate_forward_shadow as incumbent
from v17 import nba_challenger_forward_shadow as lane

NOW = datetime(2026, 11, 21, 19, 30, tzinfo=timezone.utc)
STORED = datetime(2026, 11, 1, tzinfo=timezone.utc)
MIGRATIONS = Path(__file__).parent / "migrations"
SQL = (MIGRATIONS / "20261215_nba_challenger_forward_shadow.sql").read_text()


def _final(gid, day, home, away, hs, as_, *, stored=STORED, season=2027):
    return {"game_id": gid, "season": season, "game_date": day, "home_team_id": home, "away_team_id": away,
            "home_score": hs, "away_score": as_, "source_provider": "SPORTSDATAVERSE_ESPN",
            "created_at": stored.isoformat(), "settled": True}


def _finals():
    return [
        _final("espn-900", "2026-10-21", "espn-1", "espn-3", 120, 100),
        _final("espn-901", "2026-10-22", "espn-2", "espn-4", 90, 111),
        _final("espn-902", "2026-11-20", "espn-1", "espn-5", 99, 101),
    ]


def _db(**extra):
    rows = {"wow_nba_training_games": _finals(), lane.TABLE: [], lane.GRADES_VIEW: [], incumbent.VERIFIED_VIEW: []}
    rows.update(extra)
    return _DB(rows)


def _capture(db, *, schedule=None, clock=lambda: NOW):
    return lane.capture(db, schedule_rows_fn=lambda year: schedule if schedule is not None else [_sched()], clock=clock)


def _game(row):
    return TrainingGame(
        game_id=row["game_id"], sport="NBA", season=row["season"], game_date=date.fromisoformat(row["game_date"]),
        home_team_id=row["home_team_id"], away_team_id=row["away_team_id"],
        home_score=row["home_score"], away_score=row["away_score"], source_provider="X")


def test_pinned_artifact_rebuilds_from_the_pinned_corpus():
    pinned = json.loads(lane.ARTIFACT_PATH.read_text())
    games = fitter.corpus_games()
    assert {g.season for g in games} == {2024, 2025, 2026}
    assert fitter.prior_games_text(games) == lane.PRIOR_GAMES_PATH.read_text()
    rebuilt = fitter.build(games)
    assert set(rebuilt) == set(pinned)
    for key, value in pinned.items():
        if isinstance(value, float) or (isinstance(value, list) and isinstance(value[0], float)):
            assert rebuilt[key] == pytest.approx(value, abs=1e-9), key
        else:
            assert rebuilt[key] == value, key
    assert (pinned["fit_rows"], pinned["calibration_rows"]) == (1230, 1230)


def test_runtime_files_are_committed_and_cover_last_season_only():
    # The full corpus is not in git, so capture must not need it.
    for path in (lane.ARTIFACT_PATH, lane.PRIOR_GAMES_PATH):
        assert path.parent.name == "data" and path.is_file()
    games = lane._prior_season_games()
    assert len(games) == 1230 and {g.season for g in games} == {lane.CURRENT_SEASON - 1}
    assert len({t for g in games for t in (g.home_team_id, g.away_team_id)}) == 30
    source = Path(lane.__file__).read_text()
    assert "datasets" not in source and "ensure_corpus" not in source


def test_tampered_or_missing_artifact_never_scores(tmp_path):
    body = json.loads(lane.ARTIFACT_PATH.read_text())
    body["intercept"] += 1e-9
    changed = tmp_path / "a.json"
    changed.write_text(json.dumps(body))
    with pytest.raises(lane.ShadowError) as exc:
        lane.load_challenger(changed)
    assert (exc.value.code, exc.value.typed_failure) == ("NBA_CHALLENGER_ARTIFACT_DIGEST_MISMATCH", "MODEL_SCORER_FAILED")
    with pytest.raises(lane.ShadowError) as exc:
        lane.load_challenger(tmp_path / "missing.json")
    assert (exc.value.code, exc.value.typed_failure) == ("NBA_CHALLENGER_ARTIFACT_UNAVAILABLE", "MODEL_UNAVAILABLE")


@pytest.mark.parametrize("change", [
    {"challenger_id": "OTHER"}, {"feature_schema_version": "OTHER"}, {"corpus_sha256": "0" * 64}, {"prior_games_sha256": "0" * 64},
    {"can_execute": True}, {"scales": [0.0] * 8}, {"means": [0.0] * 7}, {"platt_a": float("nan")},
    {"feature_names": list(reversed(FEATURE_NAMES))},
])
def test_wrong_artifact_body_is_rejected_even_with_a_matching_digest(tmp_path, change):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({**json.loads(lane.ARTIFACT_PATH.read_text()), **change}))
    with pytest.raises(lane.ShadowError) as exc:
        lane.load_challenger(path, hashlib.sha256(path.read_bytes()).hexdigest())
    assert exc.value.code == "NBA_CHALLENGER_ARTIFACT_INVALID"


def test_score_standardizes_then_applies_platt():
    m = lane.load_challenger()

    def sigmoid(z):
        return 1 / (1 + math.exp(-z))

    raw, p = lane.score(m, m.means)
    assert raw == pytest.approx(sigmoid(m.intercept), abs=1e-12)
    assert p == pytest.approx(sigmoid(m.platt_a + m.platt_b * m.intercept), abs=1e-12)
    assert abs(p - raw) > 1e-3
    for i, weight in enumerate(m.coefficients):
        moved = [v + (m.scales[i] if j == i else 0.0) for j, v in enumerate(m.means)]
        assert lane.score(m, moved)[0] == pytest.approx(sigmoid(m.intercept + weight), abs=1e-12)
    with pytest.raises(lane.ShadowError, match="NBA_CHALLENGER_FEATURES_INVALID"):
        lane.score(m, [float("nan"), *m.means[1:]])


def test_live_features_equal_the_training_builder_on_a_whole_season():
    last = lane._prior_season_games()
    this = [replace(g, game_id=f"{g.game_id}9", season=lane.CURRENT_SEASON, game_date=g.game_date + timedelta(days=364))
            for g in last]
    trained = [r for r in build_season_isolated_features([*last, *this], "NBA") if r.game_id.endswith("9") and len(r.game_id) == 15]
    assert len(trained) == 1230
    by_id = {g.game_id: g for g in this}
    for row in trained[::31]:
        g = by_id[row.game_id]
        event = {"official_event_id": g.game_id, "event_game_date": g.game_date,
                 "home_team_id": g.home_team_id, "away_team_id": g.away_team_id}
        unplayed = [x for x in (*last, *this) if x.game_id != g.game_id]
        assert lane.event_feature_values(unplayed, event) == row.values


def test_same_day_and_later_finals_never_change_the_pick():
    history = [*lane._prior_season_games(), *map(_game, _finals())]
    event = {"official_event_id": "espn-1", "event_game_date": date(2026, 11, 21),
             "home_team_id": "espn-1", "away_team_id": "espn-2"}
    base = lane.event_feature_values(history, event)
    late = [_game(_final("espn-x", "2026-11-21", "espn-1", "espn-9", 150, 90)),
            _game(_final("espn-y", "2026-11-22", "espn-2", "espn-9", 150, 90))]
    assert base is not None and lane.event_feature_values([*history, *late], event) == base
    earlier = _game(_final("espn-z", "2026-11-19", "espn-2", "espn-9", 150, 90))
    assert lane.event_feature_values([*history, earlier], event) != base


def test_capture_is_pregame_idempotent_and_never_publishable():
    db = _db()
    first, second = _capture(db), _capture(db)
    assert (first["rows_inserted"], second["rows_inserted"], second["rows_already_captured"]) == (1, 0, 1)
    row = db.rows[lane.TABLE][0]
    assert row["source_observed_at"] <= row["knowledge_cutoff"] < row["event_start_time_utc"]
    assert (row["challenger_id"], row["artifact_sha256"]) == (lane.CHALLENGER_ID, lane.ARTIFACT_SHA256)
    assert row["probability_publishable"] is row["rank_eligible"] is row["can_execute"] is False
    raw, p = lane.score(lane.load_challenger(), [row["features"][n] for n in FEATURE_NAMES])
    assert (row["raw_home_win_probability"], row["home_win_probability"]) == (raw, p)


def test_finals_stored_after_the_cutoff_are_not_used():
    early, late = _db(), _db()
    late.rows["wow_nba_training_games"].append(
        _final("espn-990", "2026-11-19", "espn-1", "espn-6", 150, 80, stored=NOW + timedelta(minutes=1)))
    _capture(early), _capture(late)
    assert early.rows[lane.TABLE][0]["dataset_id"] == late.rows[lane.TABLE][0]["dataset_id"]


def test_other_seasons_unknown_teams_and_started_games_hold_typed():
    model = lane.load_challenger()
    events, _ = incumbent.upcoming_events([_sched()], now=NOW)
    next_season = [{**events[0], "event_start_time_utc": datetime(2027, 11, 1, tzinfo=timezone.utc)}]
    assert lane.build_rows(model, next_season, [], knowledge_cutoff=NOW) == ([], {"CHALLENGER_SEASON_NOT_COVERED": 1})
    unknown = [{**events[0], "home_team_id": "espn-999999"}]
    assert lane.build_rows(model, unknown, [], knowledge_cutoff=NOW) == ([], {"MODEL_INPUTS_INSUFFICIENT": 1})
    started = events[0]["event_start_time_utc"]
    assert lane.build_rows(model, events, [], knowledge_cutoff=started) == ([], {"NOT_PRE_TIPOFF": 1})


def _grades(n, *, mine, theirs, outcome=1):
    start = date(2026, 12, 16)
    a = [{"official_event_id": f"espn-{i:04d}", "event_game_date": (start + timedelta(days=i // 8)).isoformat(),
          "home_win_probability": mine, "outcome": outcome} for i in range(n)]
    b = [{"official_event_id": r["official_event_id"], "model_artifact_version": "V",
          "home_win_probability": theirs, "outcome": outcome} for r in a]
    return _db(**{lane.GRADES_VIEW: a, incumbent.VERIFIED_VIEW: b})


@pytest.mark.parametrize("n,mine,theirs,verdict", [
    (0, 0.6, 0.5, "COLLECTING"),
    (299, 0.9, 0.5, "COLLECTING"),       # a big lead is still not read early
    (300, 0.9, 0.5, "SUPPORTED_FOR_REVIEW"),
    (300, 0.505, 0.5, "NOT_SUPPORTED"),  # better, but by less than 0.01
    (300, 0.5, 0.9, "NOT_SUPPORTED"),
])
def test_review_rule_is_fixed_at_300_paired_games(n, mine, theirs, verdict):
    card = lane.paired_scorecard(_grades(n, mine=mine, theirs=theirs))
    assert (card["paired_n"], card["verdict"]) == (n, verdict)
    assert ("brier_diff_95ci" in card) is (n >= 300)


def test_only_shared_games_are_paired_and_outcomes_must_agree():
    db = _grades(3, mine=0.6, theirs=0.5)
    db.rows[incumbent.VERIFIED_VIEW].pop()
    card = lane.paired_scorecard(db)
    assert (card["graded_n"], card["paired_n"]) == (3, 2)
    db.rows[incumbent.VERIFIED_VIEW][0]["outcome"] = 0
    with pytest.raises(lane.ShadowError, match="NBA_CHALLENGER_PAIRED_OUTCOME_CONFLICT"):
        lane.paired_scorecard(db)


def test_missing_table_fails_typed_without_touching_the_registered_lane():
    db = _db()
    del db.rows[lane.TABLE], db.rows[lane.GRADES_VIEW]
    out = lane.run_nba_challenger_forward_shadow(db, schedule_rows_fn=lambda y: [_sched()], clock=lambda: NOW)
    assert out["capture"]["reason_code"] == "NBA_CHALLENGER_CAPTURE_RUNTIMEERROR"
    assert out["scorecard"]["status"] == "FAILED"
    assert out["can_execute"] is out["probability_publishable"] is out["automatic_promotion"] is False


def test_maintenance_hook_follows_the_registered_lanes_corpus_check(monkeypatch):
    calls = []
    monkeypatch.setattr(lane, "run_nba_challenger_forward_shadow", lambda db: calls.append(db) or {"status": "X"})
    hook = maintenance.nba_challenger_forward_shadow_after_candidate
    assert hook("db", None) is None
    for receipt in ({}, {"capture_corpus_verified": False}, {"capture_corpus_verified": "true"}):
        assert hook("db", receipt)["reason_code"] == "NBA_CANDIDATE_CAPTURE_NOT_RUN"
    assert calls == []
    assert hook("db", {"capture_corpus_verified": True}) == {"status": "X"} and calls == ["db"]
    monkeypatch.setattr(lane, "run_nba_challenger_forward_shadow", lambda db: (_ for _ in ()).throw(ValueError("x")))
    failed = hook("db", {"capture_corpus_verified": True})
    assert failed["reason_code"] == "NBA_CHALLENGER_FORWARD_SHADOW_VALUEERROR" and failed["can_execute"] is False
    out = maintenance.run_basketball_model_maintenance(object(), sports=["NBA"], now=NOW)
    assert out["nba_challenger_forward_shadow"]["status"] == "SKIPPED"


def test_migration_only_adds_new_private_objects():
    sql = SQL.lower()
    for needle in (
        "enable row level security",
        "revoke all on public.wow_nba_ml_challenger_forward_shadow from public, anon, authenticated, service_role",
        "grant select, insert on public.wow_nba_ml_challenger_forward_shadow to service_role",
        "with (security_invoker = true, security_barrier = true)",
        "check (probability_publishable = false)", "check (can_execute = false)",
    ):
        assert needle in sql, needle
    for forbidden in ("wow_nba_candidate_forward_shadow", "update public.", "delete from", "drop table", "to anon", "to authenticated"):
        assert forbidden not in sql, forbidden
    assert f"'{lane.CHALLENGER_ID}'" in SQL and f"'{lane.SCHEMA_VERSION}'" in SQL
