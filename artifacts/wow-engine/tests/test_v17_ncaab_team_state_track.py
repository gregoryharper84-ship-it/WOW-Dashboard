"""NCAAB team-state V3 second forward-evidence track: parity, isolation, inertness."""
from __future__ import annotations

import copy
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.test_v17_forward_evidence_lifecycle import FakeDB, ncaab_candidate, ncaab_games, ncaab_schedule
from v17 import forward_bound_calibrator as fbc
from v17 import forward_evidence as fe
from v17 import ncaab_team_state_track as track
from v17 import team_state_challenger_training as team_state
from v17.forward_evidence_adapters import NCAABResultFormAdapter

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "20261223_v17_ncaab_team_state_v3_challenger.sql"
NOW = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)
FALSE_FLAGS = dict.fromkeys(("active", "promoted", "probability_publishable", "can_execute",
                             "automatic_certification", "automatic_promotion"), False)


def corpus():
    """Six teams over six seasons, so all-time counts and two-season windows both differ."""
    rng, games = random.Random(7), []
    for season in range(2022, 2028):
        for day in range(24 if season < 2027 else 5):
            teams = ["2250", "2", "9", "52", "77", "88"]
            rng.shuffle(teams)
            for home, away in zip(teams[::2], teams[1::2]):
                hs = rng.randint(55, 95)
                games.append({"game_id": f"{season}-{day}-{home}", "season": season,
                              "event_start": datetime(season - 1, 11, 4, 18, tzinfo=timezone.utc) + timedelta(days=4 * day),
                              "home_team_id": home, "away_team_id": away, "home_score": hs,
                              "away_score": hs + rng.choice([-17, -9, -4, -1, 2, 6, 13])})
    return games


def by_season(games, calls=None):
    def fetch(seasons):
        if calls is not None:
            calls.append(tuple(seasons))
        return [dict(g) for g in games if g["season"] in seasons]
    return fetch


def make_db(*, seeded=True):
    db = FakeDB(lambda: NOW)
    db.tables["wow_d1_candidate_artifacts"] = [ncaab_candidate()]
    db.tables[fe.BOUND_CALIBRATOR_TABLE] = []
    if seeded:
        doc, bound = track.frozen(), fbc.load_frozen(track.BOUND_CALIBRATOR_ID)
        db.tables["wow_d1_candidate_artifacts"].append(
            {**copy.deepcopy(doc["candidate"]), **FALSE_FLAGS, "created_at": "2026-11-20T00:00:00+00:00"})
        db.tables[fe.REGISTRATION_TABLE].append({**doc["registration"], "created_at": "2026-11-20T00:00:00+00:00"})
        db.tables[fe.BOUND_CALIBRATOR_TABLE].append(
            {"bound_calibrator_id": track.BOUND_CALIBRATOR_ID, "registration_id": track.REGISTRATION_ID,
             "artifact_checksum": doc["candidate"]["artifact_checksum"], "bins": bound["bins"]})
    return db


def adapter(calls=None):
    return track.NCAABTeamStateChallengerAdapter(fetch_schedule=ncaab_schedule, fetch_games=by_season(corpus(), calls))


def test_live_scorer_reproduces_the_training_features_exactly():
    """The defect this track exists to avoid: live inputs that differ from training."""
    games = corpus()
    rows, names = track.training_rows(track.events_from_games(games))
    expected = {row.event_id: row for row in rows}
    live = adapter()
    candidate = track.frozen()["candidate"]
    checked = 0
    for game in [g for g in games if g["season"] == 2027]:
        live._history_cache = None
        context = live.load_context(None, game["event_start"])
        event = fe.EventIdentity(game["game_id"], game["event_start"], game["home_team_id"], game["away_team_id"], "X")
        forecast = live.score(event, context, candidate, game["event_start"])
        assert dict(forecast.features) == pytest.approx(
            {k: expected[f"NCAAB:{game['game_id']}"].features[k] for k in names}, abs=1e-12)
        assert tuple(sorted(forecast.features)) == names
        checked += 1
    assert checked == 15


def test_full_history_is_loaded_one_season_at_a_time():
    calls = []
    receipt = fe.run_forward_evidence(make_db(), adapter(calls), now=NOW)
    assert receipt["status"] == "FORWARD_EVIDENCE_UPDATED", receipt
    assert calls == [(s,) for s in range(2022, 2028)]  # each season once, none twice


def test_capture_is_a_separate_challenger_record_with_its_own_bound():
    db = make_db()
    receipt = fe.run_forward_evidence(db, adapter(), now=NOW)
    assert receipt["captured"] == 1 and receipt["bound_calibrator"]["status"] == "ACTIVE", receipt
    assert receipt["blocked_by_code"] == {"NCAAB_PRIOR_SAMPLE_INSUFFICIENT": 1}
    row = db.tables[fe.CAPTURE_TABLE][0]
    assert row["registration_id"] == track.REGISTRATION_ID
    assert row["bound_calibrator_id"] == track.BOUND_CALIBRATOR_ID
    assert not track.UNBOUNDED_COUNT_FEATURES & set(row["features"])
    gate = receipt["scorecard"]["certification_gate"]
    assert gate["minimum_forward_required"] == 200 and gate["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert all(receipt[k] is False for k in ("can_execute", "probability_publishable", "rank_eligible"))


def test_v1_track_is_identical_with_or_without_the_second_track():
    def v1(db):
        return fe.run_forward_evidence(db, NCAABResultFormAdapter(
            fetch_schedule=ncaab_schedule, fetch_games=lambda seasons: ncaab_games()), now=NOW)

    alone, both = make_db(seeded=False), make_db()
    fe.run_forward_evidence(both, adapter(), now=NOW)
    a, b = v1(alone), v1(both)
    drop = ("registration_id",)  # the double numbers its rows
    assert {k: v for k, v in a.items() if k not in drop} == {k: v for k, v in b.items() if k not in drop}
    assert a["model_family"] == "NCAAB_RESULT_FORM_LOGIT_V1" and a["captured"] == 1
    evaluation = [r for r in both.tables[fe.REGISTRATION_TABLE] if r["cohort_role"] == "EVALUATION"]
    assert len(evaluation) == 1 and evaluation[0]["model_family"] == "NCAAB_RESULT_FORM_LOGIT_V1"


def test_unseeded_track_is_blocked_writes_nothing_and_downloads_nothing():
    calls, db = [], make_db(seeded=False)
    receipt = fe.run_forward_evidence(db, adapter(calls), now=NOW)
    assert (receipt["status"], receipt["code"]) == ("BLOCKED", "FORWARD_EVIDENCE_CHALLENGER_NOT_REGISTERED")
    assert calls == [] and db.inserts == {} and db.tables[fe.REGISTRATION_TABLE] == []


@pytest.mark.parametrize("field,value", [("cohort_role", "EVALUATION"), ("model_family", "OTHER_FAMILY")])
def test_mismatched_registration_is_typed(field, value):
    db = make_db()
    db.tables[fe.REGISTRATION_TABLE][0][field] = value
    receipt = fe.run_forward_evidence(db, adapter(), now=NOW)
    assert receipt["code"] == "FORWARD_EVIDENCE_CHALLENGER_REGISTRATION_MISMATCH"


@pytest.mark.parametrize("change,code", [
    (lambda c: c["artifact_payload"].update(intercept=9.0), "NCAAB_TEAM_STATE_V3_CANDIDATE_MISMATCH"),
    (lambda c: c.update(calibrator_payload={"method": "X"}), "NCAAB_TEAM_STATE_V3_CANDIDATE_MISMATCH"),
    (lambda c: c.update(active=True), "NCAAB_TEAM_STATE_V3_LIFECYCLE_INVALID"),
])
def test_altered_candidate_never_scores(change, code):
    db = make_db()
    change(db.tables["wow_d1_candidate_artifacts"][1])
    receipt = fe.run_forward_evidence(db, adapter(), now=NOW)
    assert (receipt["status"], receipt["code"], receipt["captured"]) == ("BLOCKED", code, 0)


def _with_review(state, **changes):
    db = make_db()
    row = db.tables["wow_d1_candidate_artifacts"][1]
    row["source_review_status"] = state
    row.update(changes)
    return db, row


@pytest.mark.parametrize("state", ["REQUIRED", "PASS"])
def test_source_review_state_is_not_frozen_identity(state):
    """A governed review moving REQUIRED to PASS must not stop the same model's capture."""
    db, row = _with_review(state)
    before = copy.deepcopy(row)
    receipt = fe.run_forward_evidence(db, adapter(), now=NOW)
    assert receipt["status"] == "FORWARD_EVIDENCE_UPDATED" and receipt["captured"] == 1, receipt
    assert row == before  # the lane never writes the review state
    assert "wow_d1_candidate_artifacts" not in db.inserts
    assert all(receipt[k] is False for k in ("can_execute", "probability_publishable", "rank_eligible"))


@pytest.mark.parametrize("state,code", [
    ("FAIL", "NCAAB_TEAM_STATE_V3_SOURCE_REVIEW_FAILED"),
    ("pass", "NCAAB_TEAM_STATE_V3_SOURCE_REVIEW_STATE_INVALID"),
    ("APPROVED", "NCAAB_TEAM_STATE_V3_SOURCE_REVIEW_STATE_INVALID"),
    (None, "NCAAB_TEAM_STATE_V3_SOURCE_REVIEW_STATE_INVALID"),
    ({"status": "PASS"}, "NCAAB_TEAM_STATE_V3_SOURCE_REVIEW_STATE_INVALID"),
])
def test_failed_or_invalid_review_state_is_typed(state, code):
    db, _ = _with_review(state)
    receipt = fe.run_forward_evidence(db, adapter(), now=NOW)
    assert (receipt["status"], receipt["code"], receipt["captured"]) == ("BLOCKED", code, 0)


GENERIC_IDENTITY = "FORWARD_EVIDENCE_FROZEN_CANDIDATE_IDENTITY_MISMATCH"  # checked before the adapter


@pytest.mark.parametrize("changes,code", [
    ({"training_dataset_hash": "0" * 64}, "NCAAB_TEAM_STATE_V3_CANDIDATE_MISMATCH"),
    ({"lifecycle_state": "ACTIVE"}, "NCAAB_TEAM_STATE_V3_CANDIDATE_MISMATCH"),
    ({"calibrator_payload": {"method": "X"}}, "NCAAB_TEAM_STATE_V3_CANDIDATE_MISMATCH"),
    ({"training_code_sha": "f" * 40}, "NCAAB_TEAM_STATE_V3_CANDIDATE_MISMATCH"),
    ({"artifact_checksum": "0" * 64}, GENERIC_IDENTITY),
    ({"model_artifact_version": "X"}, GENERIC_IDENTITY),
])
def test_pass_review_never_excuses_an_immutable_change(changes, code):
    db, _ = _with_review("PASS", **changes)
    receipt = fe.run_forward_evidence(db, adapter(), now=NOW)
    assert (receipt["status"], receipt["code"], receipt["captured"]) == ("BLOCKED", code, 0)


def test_pass_review_never_excuses_a_lifecycle_flag():
    db, _ = _with_review("PASS", promoted=True)
    receipt = fe.run_forward_evidence(db, adapter(), now=NOW)
    assert receipt["code"] == "NCAAB_TEAM_STATE_V3_LIFECYCLE_INVALID" and receipt["captured"] == 0


def test_history_failure_is_typed():
    def boom(seasons):
        raise OSError("down")
    receipt = fe.run_forward_evidence(
        make_db(), track.NCAABTeamStateChallengerAdapter(fetch_schedule=ncaab_schedule, fetch_games=boom), now=NOW)
    assert receipt["code"] == "NCAAB_HISTORY_SOURCE_UNAVAILABLE"


def test_frozen_files_agree_and_exclude_forward_data():
    doc, bound = track.frozen(), fbc.load_frozen(track.BOUND_CALIBRATOR_ID)
    candidate = doc["candidate"]
    assert track.NCAABTeamStateChallengerAdapter.bound_calibrator_sha256 == bound["bins_sha256"]
    assert bound["binding"]["registration_id"] == track.REGISTRATION_ID
    assert bound["binding"]["artifact_checksum"] == candidate["artifact_checksum"]
    assert bound["fit"]["test_block_used"] is False and bound["fit"]["forward_rows_used"] is False
    assert bound["fit"]["fit_dataset_hash"] == candidate["training_dataset_hash"]
    assert bound["replay_untouched_test_block"]["last_event_start"] < "2026-05"  # nothing from 2026-27
    assert [s["season"] for s in doc["sources"]] == list(track.TRAINING_SEASONS)
    assert len(candidate["artifact_payload"]["feature_names"]) == 112


def test_migration_is_generated_from_the_frozen_files_and_only_inserts():
    sql = MIGRATION.read_text()
    assert track.seed_sql(track.frozen(), fbc.load_frozen(track.BOUND_CALIBRATOR_ID)) in sql
    body = "\n".join(line for line in sql.splitlines() if not line.startswith("--")).lower()
    assert body.count("insert into") == 3
    assert not any(word in body for word in ("alter ", "drop ", "grant ", "update public", "delete ", "create "))


def test_serving_never_selects_the_challenger():
    from v17 import forward_capture_serving as serving
    assert track.NCAABTeamStateChallengerAdapter not in serving._ADAPTERS.values()
    assert track.MODEL_FAMILY not in serving._MODEL_FAMILIES.values()


def test_maintenance_isolates_the_challenger(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from v17 import first_six_open_data_maintenance as maintenance
    from v17 import forward_evidence_adapters as adapters

    monkeypatch.setattr(maintenance, "_run", lambda *a, **k: {"status": "OK"})
    monkeypatch.setattr(adapters, "ncaab_forward_evidence_after_maintenance", lambda db: {"status": "V1"})
    monkeypatch.setattr(track, "ncaab_challenger_evidence_after_maintenance",
                        lambda db: (_ for _ in ()).throw(RuntimeError("secret detail")))
    app = FastAPI()
    maintenance.install_first_six_open_data_maintenance_routes(app, auth_dependency=lambda: None, db_client_fn=object)
    for route in app.routes:
        for dep in getattr(getattr(route, "dependant", None), "dependencies", []):
            app.dependency_overrides[dep.call] = lambda: None
    body = TestClient(app).post("/internal/v17/ncaab-model-maintenance").json()
    assert body["status"] == "OK" and body["forward_evidence"] == {"status": "V1"}
    assert body["forward_evidence_challenger"] == {
        "status": "FAILED", "code": "FORWARD_EVIDENCE_HOOK_RUNTIMEERROR",
        "probability_publishable": False, "can_execute": False}
