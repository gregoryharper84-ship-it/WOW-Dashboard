"""Frozen season-reset forward record (#1950): selection, capture, grading, scheduling.

Owner decision 2026-12-21: freeze the first season-reset model and track it on
its own; later daily fits are listed but never pooled.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
import logging
from pathlib import Path
import re
from types import SimpleNamespace

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from basketball_team_event_specialist import TrainingGame
import basketball_specialist_pipeline as pipeline
from nba_season_isolated_features import FEATURE_SCHEMA_VERSION as RESET_SCHEMA
from tests import test_nba_season_reset_training as reset
from tests import test_nba_w3std_model_link_e2e as link
from v17 import basketball_model_maintenance as maintenance
from v17 import nba_candidate_binding_producer as producer
from v17 import nba_candidate_forward_shadow as incumbent
from v17 import nba_challenger_forward_shadow as challenger
from v17 import nba_season_reset_frozen_forward_shadow as frozen

ENGINE = Path(__file__).resolve().parents[1]
STORED = datetime(2026, 12, 1, tzinfo=timezone.utc)
TIP = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _longer_seasons(monkeypatch):
    monkeypatch.setattr(link, "SEASON_DAYS", 90)


class _Query(link._FakeQuery):
    """The shared fake plus ``in_`` and list inserts, as the capture lanes use."""

    def __init__(self, db, name):
        super().__init__(db, name)
        self._in = []
        self._many = None

    def in_(self, field, values):
        self._in.append((field, {str(v) for v in values}))
        return self

    def insert(self, values):
        if isinstance(values, list):
            self._many = copy.deepcopy(values)
            return self
        return super().insert(values)

    def execute(self):
        if self._many is not None:
            rows = self.db.tables.setdefault(self.table_name, [])
            for value in self._many:
                self.db.seq += 1
                rows.append({"capture_id": f"cap-{self.db.seq:04d}",
                             "created_at": self.db.clock.isoformat(), **value})
            return SimpleNamespace(data=self._many)
        if not self._in:
            return super().execute()
        window, limit = self._range, self._limit
        self._range = self._limit = None
        rows = super().execute().data
        rows = [r for r in rows if all(str(r.get(f)) in allowed for f, allowed in self._in)]
        if window is not None:
            rows = rows[window[0]: window[1] + 1]
        elif limit is not None:
            rows = rows[:limit]
        return SimpleNamespace(data=rows)


class _DB(link._FakeDB):
    def __init__(self, tables):
        super().__init__(tables)
        self.seq = 0
        self.clock = datetime(2026, 12, 4, 18, tzinfo=timezone.utc)

    def table(self, name):
        return _Query(self, name)


def _fitted_db():
    db = reset._db()
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    assert version.startswith(frozen.VERSION_PREFIX)
    assert fit["candidate_corpus_binding"]["status"] == "BINDING_PERSISTED", fit
    assert producer.persist_candidate_corpus_binding(db, version)["status"] == "BINDING_ALREADY_PERSISTED"
    out = _DB(db.tables)
    out.tables[challenger.TABLE] = []
    out.tables[frozen.BOUND_TABLE] = []
    return out, version


def _later_fit(db, version, *, created_at="2026-12-23T13:00:00+00:00"):
    row = copy.deepcopy(link._artifact_row(db, version))
    row.update({"model_artifact_version": frozen.VERSION_PREFIX + "20261223T130000Z", "created_at": created_at,
                "artifact_id": "later"})
    db.tables[link.ARTIFACT_TABLE].append(row)
    return row["model_artifact_version"]


def _event(event_id="espn-1", start=TIP):
    return {"official_event_id": event_id, "event_game_date": date(2026, 12, 4), "event_start_time_utc": start,
            "home_team_id": "t0", "away_team_id": "t3", "source_snapshot_id": "a" * 64,
            "source_observed_at": STORED}


def _settled(db):
    window = [g for g in db.tables["wow_nba_training_games"] if g["season"] >= 2024]
    return [(g, STORED) for g in [*link._training_games(window), *reset._current_season(20)]]


def _wire_capture(monkeypatch, db, events):
    monkeypatch.setattr(incumbent, "upcoming_events", lambda rows, now: (list(events), {}))
    monkeypatch.setattr(incumbent, "load_settled_games", lambda _db: _settled(db))


def _capture(db):
    return frozen.capture(db, schedule_rows_fn=lambda year: [], clock=lambda: STORED)


# ---- selection and lock ---------------------------------------------------------

def test_earliest_season_reset_fit_is_frozen_and_later_fits_are_only_listed(monkeypatch):
    db, version = _fitted_db()
    later = _later_fit(db, version)
    candidate, freeze = frozen.load_frozen(db)
    assert freeze["model_artifact_version"] == version != later
    assert freeze["feature_schema_version"] == RESET_SCHEMA
    assert freeze["identity_sha256"] == frozen.identity_sha256(candidate)
    for key in ("model_artifact_checksum", "calibrator_version", "train_start_date", "train_end_date",
                "training_dataset_hash", "artifact_created_at"):
        assert freeze[key], key
    assert freeze["locked_since"] is None
    lineage = frozen.scorecard(db, freeze=freeze)["lineage"]
    assert lineage["season_reset_fits_n"] == 2 and lineage["pooled_into_record"] is False
    assert [f["frozen"] for f in lineage["fits"]] == [False, True]


def test_no_season_reset_fit_yet_holds_as_unavailable():
    db = _DB({link.ARTIFACT_TABLE: [link._existing_artifact_sentinel()], challenger.TABLE: []})
    out = frozen.run_nba_season_reset_frozen_forward_shadow(db)
    assert out["freeze"]["status"] == "HELD"
    assert out["freeze"]["reason_code"] == "NBA_SEASON_RESET_FROZEN_MODEL_NOT_YET_FIT"
    assert out["freeze"]["typed_failure"] == "MODEL_UNAVAILABLE"
    assert "capture" not in out and out["scorecard"]["captures_n"] == 0
    assert out["can_execute"] is False and out["probability_publishable"] is False


@pytest.mark.parametrize("break_it, code", [
    (lambda row: row.update(calibrator_id=None), "NBA_SEASON_RESET_FROZEN_CALIBRATOR_NOT_LINKED"),
    (lambda row: row.update(artifact_checksum="0" * 64), "NBA_CANDIDATE_ARTIFACT_INTEGRITY_FAILED"),
    (lambda row: row.update(feature_schema_version="NBA_PREGAME_FEATURES_V1"),
     "NBA_CANDIDATE_ARTIFACT_INTEGRITY_FAILED"),
])
def test_invalid_first_fit_holds_and_never_falls_back(monkeypatch, break_it, code):
    db, version = _fitted_db()
    _later_fit(db, version)
    break_it(link._artifact_row(db, version))
    _wire_capture(monkeypatch, db, [_event()])
    out = frozen.run_nba_season_reset_frozen_forward_shadow(db)
    assert out["freeze"]["status"] == "HELD" and out["freeze"]["reason_code"] == code
    assert "capture" not in out and db.tables[challenger.TABLE] == []


def test_first_capture_locks_the_identity(monkeypatch):
    db, version = _fitted_db()
    _wire_capture(monkeypatch, db, [_event()])
    assert _capture(db)["rows_inserted"] == 1
    db.tables[challenger.TABLE][0]["artifact_sha256"] = "f" * 64
    with pytest.raises(incumbent.NBACandidateForwardShadowError) as exc:
        frozen.load_frozen(db)
    assert exc.value.code == "NBA_SEASON_RESET_FROZEN_IDENTITY_CHANGED"


# ---- capture -----------------------------------------------------------------------

def test_capture_scores_exactly_like_the_candidate_lane_and_writes_its_own_id(monkeypatch):
    db, version = _fitted_db()
    _wire_capture(monkeypatch, db, [_event(), _event("espn-2", STORED - timedelta(minutes=1))])
    receipt = _capture(db)
    assert receipt["rows_inserted"] == 1 and receipt["holds"] == {"NOT_PRE_TIPOFF": 1}
    candidate, freeze = frozen.load_frozen(db)
    window = incumbent._verified_window_for_capture(db, candidate, _settled(db), STORED)
    expected, _ = incumbent.build_capture_rows(
        candidate, [_event()], _settled(db), knowledge_cutoff=STORED, verified_window=window)
    row = db.tables[challenger.TABLE][0]
    assert row["challenger_id"] == frozen.LANE_ID != challenger.CHALLENGER_ID
    assert row["schema_version"] == challenger.SCHEMA_VERSION
    assert row["artifact_sha256"] == freeze["identity_sha256"]
    assert row["feature_schema_version"] == RESET_SCHEMA
    for key in ("features", "raw_home_win_probability", "home_win_probability", "dataset_id",
                "feature_payload_sha256", "knowledge_cutoff"):
        assert row[key] == expected[0][key], key
    assert row["can_execute"] is False and row["probability_publishable"] is False
    assert row["rank_eligible"] is False
    assert _capture(db)["rows_inserted"] == 0  # same inputs are not stored twice


def test_rows_fit_the_challenger_table_exactly(monkeypatch):
    db, _version = _fitted_db()
    _wire_capture(monkeypatch, db, [_event()])
    _capture(db)
    sql = (ENGINE / "migrations" / "20261215_nba_challenger_forward_shadow.sql").read_text()
    body = sql.split("create table if not exists public.wow_nba_ml_challenger_forward_shadow (")[1].split(");")[0]
    columns = set(re.findall(r"^\s{2}([a-z_0-9]+) (?:uuid|text|date|timestamptz|double|jsonb|boolean)", body, re.M))
    written = set(db.tables[challenger.TABLE][0]) - {"capture_id", "created_at"}
    assert written == columns - {"capture_id", "created_at"}


def test_shared_table_names_match_the_challenger_lane():
    assert (frozen.TABLE, frozen.SCHEMA_VERSION, frozen.CHALLENGER_GRADES_VIEW) == (
        challenger.TABLE, challenger.SCHEMA_VERSION, challenger.GRADES_VIEW)


def test_challenger_grading_view_only_reads_its_own_id():
    sql = (ENGINE / "migrations" / "20261215_nba_challenger_forward_shadow.sql").read_text()
    view = sql.split("create or replace view public.wow_nba_ml_challenger_forward_grades")[1]
    assert f"s.challenger_id = '{challenger.CHALLENGER_ID}'" in view
    assert frozen.LANE_ID != challenger.CHALLENGER_ID


# ---- grading and scorecard ------------------------------------------------------------

def _game(gid, day, home_win=True, *, scheduled=None, settled=True, tie=False):
    hs, as_ = (100, 100) if tie else ((110, 100) if home_win else (100, 110))
    return {"game_id": gid, "season": 2027, "game_date": day.isoformat(),
            "scheduled_start_utc": scheduled or f"{day.isoformat()}T23:00:00+00:00",
            "home_team_id": "espn-1", "away_team_id": "espn-2", "home_score": hs, "away_score": as_,
            "home_win": hs > as_, "settled": settled}


def _cap(gid, day, p, *, created, sha="a" * 64, cid=None):
    return {"capture_id": cid or f"c-{gid}-{created}", "challenger_id": frozen.LANE_ID, "artifact_sha256": sha,
            "official_event_id": gid, "event_game_date": day.isoformat(),
            "event_start_time_utc": f"{day.isoformat()}T23:00:00+00:00", "home_team_id": "espn-1",
            "away_team_id": "espn-2", "home_win_probability": p, "can_execute": False, "created_at": created}


def test_grading_keeps_the_latest_pre_tip_capture_on_official_finals():
    d = date(2026, 12, 23)
    outcomes = {g["game_id"]: g for g in [
        _game("espn-1", d), _game("espn-2", d, False), _game("espn-3", d, tie=True),
        _game("espn-4", d, settled=False), _game("espn-5", d, scheduled=f"{d}T20:00:00+00:00"),
    ]}
    caps = [
        _cap("espn-1", d, 0.60, created=f"{d}T13:00:00+00:00"),
        _cap("espn-1", d, 0.70, created=f"{d}T17:00:00+00:00"),
        _cap("espn-1", d, 0.99, created=f"{d}T23:30:00+00:00"),  # after tipoff
        _cap("espn-2", d, 0.40, created=f"{d}T13:00:00+00:00"),
        _cap("espn-3", d, 0.50, created=f"{d}T13:00:00+00:00"),
        _cap("espn-4", d, 0.50, created=f"{d}T13:00:00+00:00"),
        _cap("espn-5", d, 0.50, created=f"{d}T21:00:00+00:00"),  # after the official start
    ]
    graded = frozen.grade(caps, outcomes)
    assert sorted(graded) == ["espn-1", "espn-2"]
    assert graded["espn-1"]["home_win_probability"] == 0.70 and graded["espn-1"]["outcome"] == 1
    assert graded["espn-2"]["outcome"] == 0


def _scorecard_db(captures, games, registered, challenger_rows=()):
    return _DB({
        challenger.TABLE: captures, "wow_nba_training_games": games,
        incumbent.VERIFIED_VIEW: registered, challenger.GRADES_VIEW: list(challenger_rows),
        link.ARTIFACT_TABLE: [], frozen.BOUND_TABLE: [],
    })


def test_scorecard_reports_metrics_pairing_harm_and_missing_games():
    d = date(2026, 12, 23)
    games = [_game("espn-1", d), _game("espn-2", d, False), _game("espn-3", d), _game("espn-4", d)]
    caps = [_cap("espn-1", d, 0.8, created="2026-12-22T14:00:00+00:00"),
            _cap("espn-2", d, 0.3, created="2026-12-22T14:00:00+00:00"),
            _cap("espn-3", d, 0.4, created="2026-12-22T14:00:00+00:00")]
    registered = [{"official_event_id": g, "model_artifact_version": "R", "home_win_probability": p, "outcome": o}
                  for g, p, o in (("espn-1", 0.6, 1), ("espn-2", 0.6, 0), ("espn-3", 0.7, 1))]
    card = frozen.scorecard(_scorecard_db(caps, games, registered),
                            freeze={"model_artifact_version": "F", "identity_sha256": "a" * 64,
                                    "model_artifact_checksum": "b" * 64})
    assert card["graded_n"] == 3
    m = card["metrics"]
    assert m["brier"] == pytest.approx((0.2**2 + 0.3**2 + 0.6**2) / 3)
    assert m["bias"] == pytest.approx((0.8 - 1 + 0.3 - 0 + 0.4 - 1) / 3)
    assert m["accuracy"] == pytest.approx(2 / 3)
    paired = card["vs_registered_candidate"]
    assert paired["paired_n"] == 3 and paired["verdict"] == "COLLECTING"
    assert paired["other_right_frozen_wrong"] == 1 and paired["frozen_right_other_wrong"] == 1
    assert paired["largest_losses"][0]["official_event_id"] == "espn-3"
    assert card["coverage"]["missing_n"] == 1
    assert card["coverage"]["missing"] == [{"official_event_id": "espn-4", "game_date": d.isoformat()}]
    assert card["lower_bound"]["status"] == "NOT_APPLICABLE"
    assert [(c["pick_probability"], c["n"], c["win_rate"]) for c in card["forecast_vs_actual"]] == [
        ("0.6-0.7", 1, 0.0), ("0.7-0.8", 1, 1.0), ("0.8-0.9", 1, 1.0)]
    assert card["cohorts"]["home_pick"]["n"] == 1 and card["cohorts"]["away_pick"]["n"] == 2


def test_verdict_uses_the_preregistered_rule_only_from_300_paired_games():
    start = date(2026, 12, 23)
    games, caps, registered = [], [], []
    for i in range(300):
        day = start + timedelta(days=i // 6)
        gid = f"espn-{1000 + i}"
        home_win = i % 3 != 0
        games.append(_game(gid, day, home_win))
        caps.append(_cap(gid, day, 0.8 if home_win else 0.2, created=f"{day}T14:00:00+00:00"))
        registered.append({"official_event_id": gid, "model_artifact_version": "R",
                           "home_win_probability": 0.55, "outcome": int(home_win)})
    paired = frozen.scorecard(_scorecard_db(caps, games, registered))["vs_registered_candidate"]
    assert paired["paired_n"] == 300 and paired["verdict"] == "SUPPORTED_FOR_REVIEW"
    assert paired["brier_diff_95ci"][1] < 0
    paired = frozen.scorecard(_scorecard_db(caps[:299], games, registered))["vs_registered_candidate"]
    assert paired["verdict"] == "COLLECTING" and "brier_diff_95ci" not in paired


def test_two_identities_in_the_record_fail_the_scorecard_typed():
    d = date(2026, 12, 23)
    caps = [_cap("espn-1", d, 0.6, created="2026-12-22T14:00:00+00:00"),
            _cap("espn-2", d, 0.6, created="2026-12-22T15:00:00+00:00", sha="c" * 64)]
    db = _scorecard_db(caps, [_game("espn-1", d), _game("espn-2", d)], [])
    db.tables[link.ARTIFACT_TABLE] = []
    out = frozen.run_nba_season_reset_frozen_forward_shadow(db)
    assert out["scorecard"]["reason_code"] == "NBA_SEASON_RESET_FROZEN_IDENTITY_CHANGED"
    assert out["scorecard"]["typed_failure"] == "MODEL_SCORER_FAILED"


# ---- scheduling after the maintenance response ------------------------------------------

class _Tasks:
    def __init__(self, fail=False):
        self.tasks, self.fail = [], fail

    def add_task(self, fn, *args):
        if self.fail:
            raise RuntimeError("queue down")
        self.tasks.append((fn, args))


def test_scheduling_follows_the_candidate_corpus_gate():
    db = object()
    assert frozen.schedule_after_maintenance(_Tasks(), db, None) is None
    skipped = frozen.schedule_after_maintenance(_Tasks(), db, {"capture_corpus_verified": False})
    assert skipped["status"] == "SKIPPED" and skipped["can_execute"] is False
    tasks = _Tasks()
    queued = frozen.schedule_after_maintenance(tasks, db, {"capture_corpus_verified": True})
    assert queued["status"] == "SCHEDULED_AFTER_RESPONSE" and tasks.tasks == [(frozen._run_and_log, (db,))]
    failed = frozen.schedule_after_maintenance(_Tasks(fail=True), db, {"capture_corpus_verified": True})
    assert failed["status"] == "FAILED" and failed["can_execute"] is False


def test_post_response_run_logs_its_receipt_and_never_raises(monkeypatch, caplog):
    monkeypatch.setattr(frozen, "run_nba_season_reset_frozen_forward_shadow",
                        lambda db: (_ for _ in ()).throw(RuntimeError("boom")))
    with caplog.at_level(logging.WARNING, logger="wow.v17.nba_season_reset_frozen_forward_shadow"):
        frozen._run_and_log(object())
    line = caplog.records[-1].getMessage()
    assert line.startswith(frozen.LOG_PREFIX + " ")
    assert '"can_execute": false' in line and "NBA_SEASON_RESET_FROZEN_RUN_RUNTIMEERROR" in line


def test_maintenance_route_runs_the_record_after_responding(monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(maintenance, "scout_route_auth_dependency", lambda dep: dep)
    base = {"status": "COMPLETE", "rows": [], "can_execute": False, "probability_publishable": False,
            "nba_candidate_forward_shadow": {"capture_corpus_verified": True}}
    monkeypatch.setattr(maintenance, "run_basketball_model_maintenance", lambda db: dict(base))
    monkeypatch.setattr("v17.native_research.runner.nba_lineup_research_after_maintenance",
                        lambda *a, **k: {"status": "SKIPPED"})
    ran = []
    monkeypatch.setattr(frozen, "_run_and_log", lambda db: ran.append(db))
    db = SimpleNamespace()
    maintenance.install_basketball_model_maintenance_route(
        app, auth_dependency=Depends(lambda: None), db_client_fn=lambda: db)
    response = TestClient(app).post("/internal/v17/basketball-model-maintenance")
    assert response.status_code == 200
    body = response.json()
    assert body["nba_season_reset_frozen_forward_shadow"]["status"] == "SCHEDULED_AFTER_RESPONSE"
    assert body["can_execute"] is False and ran == [db]


def test_a_broken_record_module_cannot_fail_maintenance(monkeypatch):
    monkeypatch.setattr(frozen, "schedule_after_maintenance",
                        lambda *a: (_ for _ in ()).throw(ImportError("x")))
    out = maintenance.nba_season_reset_frozen_after_maintenance(_Tasks(), object(), {})
    assert out["status"] == "FAILED" and out["can_execute"] is False
