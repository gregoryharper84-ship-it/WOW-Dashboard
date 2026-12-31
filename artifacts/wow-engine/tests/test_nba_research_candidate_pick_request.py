"""End-to-end regression tests for research-candidate specialist routes and caller-supplied NBA prop evidence."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict
import pytest

import pick_request_runtime
from v17 import nba_official_source_rights
from v17 import nba_prop_auto_hydration
from v17 import nba_scalar_candidate_bridge
import prop_auto_hydration_router
from v17.fantasy_score_forward_cohort_route import install_fantasy_score_candidate_runtime_bridge
from v17.nba_scalar_candidate_registry import build_candidate_rows as build_nba_rows


MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261204_research_candidate_specialist_routes.sql"
)


def _source_nba_artifact() -> dict[str, Any]:
    return {
        "artifact_id": "00000000-0000-0000-0000-0000000000a1",
        "provider_identity": "WOW_PROP_FITTED_MODEL_V1",
        "model_family": "NBA_FANTASY_SCORE_EMPIRICAL_RESIDUAL_V1",
        "model_artifact_version": "NBA_FANTASY_SOURCE_V1",
        "artifact_checksum": "a" * 64,
        "training_dataset_hash": "b" * 64,
        "training_code_sha": "c" * 40,
        "feature_schema_version": "PROP_FEATURES_V1",
        "feature_transform_version": "NBA_SOURCE_V1",
        "training_rows": 120,
        "validation_metrics": {
            "train_rows": 80,
            "calibration_rows": 20,
            "untouched_test_rows": 20,
        },
        "artifact_payload": {
            "lane": "NBA",
            "fit_contract": {
                "whole_event_chronological_split": True,
                "strictly_prior_residuals": True,
                "untouched_test_required": True,
            },
            "player_means": {
                "Shai Gilgeous-Alexander": {
                    "points": 31.0,
                    "rebounds": 5.5,
                    "assists": 6.5,
                    "steals": 1.8,
                    "blocks": 0.9,
                    "turnovers": 2.4,
                }
            },
            "cohort_means": {
                "NBA": {
                    "points": 18.0,
                    "rebounds": 6.0,
                    "assists": 4.5,
                    "steals": 1.0,
                    "blocks": 0.7,
                    "turnovers": 1.8,
                }
            },
            "residual_vectors": {
                "NBA": [
                    {"points": 5.0, "rebounds": 2.0, "assists": 2.0},
                    {"points": -5.0, "rebounds": -2.0, "assists": -2.0},
                    {"points": 2.0, "rebounds": 1.0, "assists": 0.0},
                    {"points": -2.0, "rebounds": 0.0, "assists": -1.0},
                    {"points": 0.0, "rebounds": 0.0, "assists": 1.0},
                ]
            },
        },
    }


def _controlling_specialist_from_migration(sport: str, prop_type: str) -> dict[str, Any]:
    s = str(sport or "").strip().upper()
    k = str(prop_type or "").strip().upper()
    routes: dict[tuple[str, str], str] = {
        ("NBA", "POINTS"): "wow.nba-player-prop-probability-expert",
        ("NBA", "REBOUNDS"): "wow.nba-player-prop-probability-expert",
        ("NBA", "ASSISTS"): "wow.nba-player-prop-probability-expert",
        ("NBA", "PRA"): "wow.nba-player-prop-probability-expert",
        ("NBA", "POINTS_REBOUNDS"): "wow.nba-player-prop-probability-expert",
        ("NBA", "POINTS_ASSISTS"): "wow.nba-player-prop-probability-expert",
        ("NBA", "REBOUNDS_ASSISTS"): "wow.nba-player-prop-probability-expert",
        ("NBA", "FANTASY_SCORE"): "wow.nba-dfs-fantasy-score-expert",
        ("WNBA", "POINTS"): "wow.wnba-player-prop-probability-expert",
        ("WNBA", "REBOUNDS"): "wow.wnba-player-prop-probability-expert",
        ("WNBA", "ASSISTS"): "wow.wnba-player-prop-probability-expert",
        ("WNBA", "THREE_POINTERS_MADE"): "wow.wnba-player-prop-probability-expert",
        ("WNBA", "PRA"): "wow.wnba-composite-prop-expert",
        ("WNBA", "POINTS_REBOUNDS"): "wow.wnba-composite-prop-expert",
        ("WNBA", "POINTS_ASSISTS"): "wow.wnba-composite-prop-expert",
        ("WNBA", "REBOUNDS_ASSISTS"): "wow.wnba-composite-prop-expert",
        ("WNBA", "FANTASY_SCORE"): "wow.wnba-dfs-fantasy-score-expert",
        ("NFL", "PASSING_YARDS"): "wow.nfl-player-prop-probability-expert",
        ("NFL", "RUSHING_YARDS"): "wow.nfl-player-prop-probability-expert",
        ("NFL", "RECEIVING_YARDS"): "wow.nfl-player-prop-probability-expert",
        ("NFL", "ANYTIME_TD"): "wow.nfl-player-prop-probability-expert",
        ("NFL", "FANTASY_SCORE"): "wow.nfl-dfs-fantasy-score-expert",
        ("MLB", "PITCHER_FANTASY_SCORE"): "wow.mlb-pitcher-fantasy-score-expert",
        ("MLB", "HITTER_FANTASY_SCORE"): "wow.mlb-hitter-fantasy-score-expert",
    }
    return {
        "sport": s,
        "canonical_prop_type": k,
        "controlling_specialist": routes.get((s, k), "MODEL_UNAVAILABLE"),
        "supporting_specialists": [],
        "min_event_tree_simulations": None,
        "can_execute": False,
    }


class _FakeResult:
    def __init__(self, data: Any) -> None:
        self.data = data


class _FakeTableQuery:
    def __init__(self, store: dict[str, list[dict[str, Any]]], table: str) -> None:
        self._store = store
        self._table = table
        self._filters: list[tuple[str, Any]] = []
        self._limit: int | None = None
        self._upsert_row: dict[str, Any] | None = None

    def select(self, *_args: Any, **_kwargs: Any) -> "_FakeTableQuery":
        return self

    def eq(self, column: str, value: Any) -> "_FakeTableQuery":
        self._filters.append((column, value))
        return self

    def limit(self, n: int) -> "_FakeTableQuery":
        self._limit = n
        return self

    def upsert(self, row: dict[str, Any], **_kwargs: Any) -> "_FakeTableQuery":
        self._upsert_row = dict(row)
        return self

    def execute(self) -> _FakeResult:
        rows = self._store.setdefault(self._table, [])
        if self._upsert_row is not None:
            key = self._upsert_row.get("source_snapshot_id")
            if key is not None:
                rows[:] = [r for r in rows if r.get("source_snapshot_id") != key]
            rows.append(self._upsert_row)
            return _FakeResult([self._upsert_row])
        matched = [
            dict(r)
            for r in rows
            if all(r.get(col) == val for col, val in self._filters)
        ]
        if self._limit is not None:
            matched = matched[: self._limit]
        return _FakeResult(matched)


class _FakeDb:
    def __init__(self, artifacts: list[dict[str, Any]], *, publication_allowed: bool = True) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            "wow_prop_fitted_model_artifacts": [dict(a) for a in artifacts],
            "wow_prop_evidence_snapshots": [],
        }
        self._publication_allowed = publication_allowed

    def table(self, name: str) -> _FakeTableQuery:
        return _FakeTableQuery(self.tables, name)

    def rpc(self, name: str, _params: dict[str, Any]) -> Any:
        if name == "wow_governed_probability_preflight":
            payload = {
                "ok": True,
                "governed_probability_capability": "AVAILABLE" if self._publication_allowed else "UNAVAILABLE",
                "governed_publication_capability": "AVAILABLE" if self._publication_allowed else "UNAVAILABLE",
                "specialist_model_capability": "AVAILABLE",
                "probability_publishable": self._publication_allowed,
                "governed_publishable": self._publication_allowed,
                "failed_contract_scope": [] if self._publication_allowed else ["CALIBRATION", "PUBLICATION"],
                "blockers": [] if self._publication_allowed else ["FORWARD_SHADOW_COHORT_UNDER_MIN_SAMPLE"],
                "can_execute": False,
            }
            return SimpleNamespace(execute=lambda: _FakeResult(payload))
        raise AssertionError(f"Unexpected RPC in test: {name}")


class _ScorePropRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    event_id: str
    event_start_time: str
    sport: str
    player: str
    stat_type: str
    line: float
    direction: str
    source_snapshot_id: str
    seed: int = 17
    money_lane_status: str | None = None
    settlement_provider: str | None = None


def _build_test_app(*, publication_allowed: bool) -> tuple[FastAPI, _FakeDb, list[str]]:
    artifacts = build_nba_rows(_source_nba_artifact())
    for idx, art in enumerate(artifacts, start=1):
        art.setdefault("artifact_id", f"00000000-0000-0000-0000-00000000010{idx}")
    db = _FakeDb(artifacts, publication_allowed=publication_allowed)
    certified_scorer_calls: list[str] = []

    def _prop_evidence(_client: Any, req: Any) -> dict[str, Any]:
        sid = str(getattr(req, "source_snapshot_id", "") or "")
        rows = [
            r
            for r in db.tables["wow_prop_evidence_snapshots"]
            if r.get("source_snapshot_id") == sid
        ]
        if len(rows) != 1:
            return {"ok": False, "code": "PROP_EVIDENCE_SNAPSHOT_NOT_FOUND"}
        snap = rows[0]
        return {
            "ok": True,
            "code": "PROP_EVIDENCE_READY",
            "source_snapshot_id": sid,
            "sport": snap["sport"],
            "player": snap["player"],
            "stat_type": snap["stat_type"],
            "game_log": snap["game_log"],
            "role_status": snap.get("role_status") or {},
            "context": snap.get("context") or {},
        }

    def _repair_prop_evidence(req: Any, *, primary_fetch: Any, client: Any) -> dict[str, Any]:
        return primary_fetch(client, req)

    def _certified_score_prop(req: Any, x_wow_model_identity: str | None = None) -> dict[str, Any]:
        certified_scorer_calls.append(f"{req.sport}:{req.stat_type}")
        raise AssertionError("Certified production scorer must NOT run for uncertified research candidates")

    def _prop_route_artifact(_sport: str, _stat_type: str) -> dict[str, Any]:
        return {
            "ok": False,
            "code": "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
            "probability_publishable": False,
            "can_execute": False,
        }

    base_api = SimpleNamespace(
        _controlling_specialist_provider=_controlling_specialist_from_migration,
    )
    prod = SimpleNamespace(
        base_api=base_api,
        PROP_CAPABILITY_KEY="PROP_PROBABILITY",
        get_client=lambda: db,
        _prop_evidence=_prop_evidence,
        _reject_llp_prop_identity=lambda identity: identity or "test-model",
        _runtime_capability=lambda _key: (
            {"capability_status": "AVAILABLE", "evidence": {}, "can_execute": False}
            if publication_allowed
            else {
                "capability_status": "UNAVAILABLE",
                "evidence": {
                    "blockers": ["FORWARD_SHADOW_COHORT_UNDER_MIN_SAMPLE"],
                    "failed_contract_scope": ["CALIBRATION", "PUBLICATION"],
                },
                "can_execute": False,
            }
        ),
        _governed_probability_preflight=lambda **_kwargs: {
            "ok": True,
            "governed_probability_capability": "AVAILABLE" if publication_allowed else "UNAVAILABLE",
            "governed_publication_capability": "AVAILABLE" if publication_allowed else "UNAVAILABLE",
            "specialist_model_capability": "AVAILABLE",
            "probability_publishable": publication_allowed,
            "governed_publishable": publication_allowed,
            "failed_contract_scope": [] if publication_allowed else ["CALIBRATION", "PUBLICATION"],
            "blockers": [] if publication_allowed else ["PROP_CALIBRATION_COHORT_UNDER_MIN_SAMPLE"],
            "can_execute": False,
        },
    )

    market_api = SimpleNamespace(
        prod=prod,
        ScorePropRequest=_ScorePropRequest,
        score_prop=_certified_score_prop,
        _prop_route_artifact=_prop_route_artifact,
        _prop_period=lambda _stat: "FULL_GAME",
        repair_prop_evidence=_repair_prop_evidence,
        controlling_specialist=_controlling_specialist_from_migration,
    )

    app = FastAPI()
    auth_dep = Depends(lambda: None)
    install_fantasy_score_candidate_runtime_bridge(app, auth_dependency=auth_dep, market_api=market_api)
    pick_request_runtime.install_pick_request_routes(
        app,
        auth_dependency=auth_dep,
        market_api=market_api,
    )
    return app, db, certified_scorer_calls


def _caller_supplied_nba_evidence(now: datetime, game_log: list[float]) -> dict[str, Any]:
    ts = (now - timedelta(minutes=2)).isoformat()
    box_score_log = [
        {
            "game_date": (now - timedelta(days=idx + 1)).date().isoformat(),
            "minutes": 34.0,
            "value": val,
        }
        for idx, val in enumerate(game_log)
    ]
    return {
        "captured_at": ts,
        "game_log": game_log,
        "box_score_log": box_score_log,
        "role_status": {
            "status": "ACTIVE",
            "position": "PG",
            "availability_status": "VERIFIED_ACTIVE",
            "starter_status": "STARTER_CONFIRMED",
        },
        "role_timestamp": ts,
        "opportunity_ledger": {
            "status": "PASS",
            "avg_minutes": 34.0,
            "sample_games": len(game_log),
            "usage_role": "PRIMARY_CREATOR",
        },
        "source_timestamps": {
            "CALLER_SUPPLIED_EVIDENCE": ts,
            "BOARD_CAPTURE": ts,
        },
        "evidence_version": "CALLER_SUPPLIED_NBA_V1",
        "rate_provenance": "CALLER_SUPPLIED_PREGAME_BOXSCORE_LOG_V1",
    }


def test_migration_declares_all_active_research_candidate_routes_fail_closed():
    sql = MIGRATION_PATH.read_text(encoding="utf-8")
    assert "create or replace function public.wow_controlling_specialist" in sql
    assert "set search_path to ''" in sql
    assert "'can_execute', false" in sql
    assert "v_controller := 'MODEL_UNAVAILABLE'" in sql
    assert "grant " not in sql.lower()

    # Every declared research candidate route must map to its exact specialist.
    for token in (
        "'HITTER_FANTASY_SCORE'",
        "'wow.mlb-hitter-fantasy-score-expert'",
        "'PITCHER_FANTASY_SCORE'",
        "'wow.mlb-pitcher-fantasy-score-expert'",
        "'wow.nba-player-prop-probability-expert'",
        "'wow.nba-dfs-fantasy-score-expert'",
        "'wow.wnba-composite-prop-expert'",
        "'wow.wnba-dfs-fantasy-score-expert'",
        "'wow.nfl-dfs-fantasy-score-expert'",
        # Preserved certified routes.
        "'wow.mlb-first-inning-pitch-count-expert'",
        "'wow.mlb-pitcher-outs-workload-expert'",
        "'wow.mlb-pitcher-pitch-composition-expert'",
        "'wow.mlb-batter-plate-appearances-expert'",
        "'wow.mlb-pitcher-failure-path-expert'",
        "'wow.wnba-player-prop-probability-expert'",
        "'wow.nfl-player-prop-probability-expert'",
    ):
        assert token in sql, f"Missing expected route token in migration: {token}"


@pytest.mark.parametrize("publication_allowed", [True, False])
@pytest.mark.parametrize(
    ("input_stat", "expected_canonical", "line", "game_log"),
    [
        ("PLAYER_POINTS", "POINTS", 30.5, [28.0, 32.0, 29.0, 34.0, 31.0, 33.0, 27.0, 35.0, 30.0, 31.0]),
        ("POINTS", "POINTS", 30.5, [28.0, 32.0, 29.0, 34.0, 31.0, 33.0, 27.0, 35.0, 30.0, 31.0]),
        ("PRA", "PRA", 42.5, [40.0, 44.0, 41.0, 46.0, 43.0, 45.0, 39.0, 47.0, 42.0, 43.0]),
    ],
)
def test_score_pick_request_caller_supplied_nba_evidence_reaches_candidate_scorer(
    monkeypatch: pytest.MonkeyPatch,
    publication_allowed: bool,
    input_stat: str,
    expected_canonical: str,
    line: float,
    game_log: list[float],
):
    assert nba_official_source_rights._REVIEWED_PERMITS == ()
    # The live model is held (#1988, tests/test_nba_scalar_scoring_hold.py). Lift the
    # hold here to keep covering the score path that a replacement will use.
    monkeypatch.setattr(nba_scalar_candidate_bridge, "SCORING_HELD_FAMILIES", frozenset())

    # Prove auto-hydration / NBA official CDN fetch is NEVER invoked for caller-supplied evidence.
    def _forbid_auto_hydrate(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("auto_hydrate_prop_evidence must NOT run when row.evidence is supplied")

    monkeypatch.setattr(pick_request_runtime._core, "auto_hydrate_prop_evidence", _forbid_auto_hydrate)
    monkeypatch.setattr(
        pick_request_runtime._core,
        "_run_mandatory_scout_research",
        lambda **_kwargs: (True, {"stage": "SCOUT_RESEARCH_BARRIER", "status": "PASS", "blockers": []}),
    )

    app, db, certified_calls = _build_test_app(publication_allowed=publication_allowed)
    client = TestClient(app)

    now = datetime.now(timezone.utc)
    event_start = (now + timedelta(hours=4)).isoformat()
    capture_ts = (now - timedelta(minutes=1)).isoformat()

    resp = client.post(
        "/score-pick-request",
        headers={"X-WOW-Model-Identity": "gpt-5-research-test"},
        json={
            "request_id": f"nba-caller-evidence-{input_stat}-{publication_allowed}",
            "rows": [
                {
                    "row_key": "nba-row-1",
                    "event_id": "NBA:0022600101",
                    "event_start_time": event_start,
                    "sport": "NBA",
                    "player": "Shai Gilgeous-Alexander",
                    "opponent": "DAL",
                    "stat_type": input_stat,
                    "line": line,
                    "direction": "MORE",
                    "source_type": "SCREENSHOT",
                    "platform": "PRIZEPICKS",
                    "source_capture_timestamp": capture_ts,
                    "evidence": _caller_supplied_nba_evidence(now, game_log),
                }
            ],
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["can_execute"] is False
    assert body["rows_in"] == 1
    assert body["rows_held"] == 1
    assert body["rows_completed"] == 0
    assert body["rows_rejected"] == 0

    outcome = body["rows"][0]
    assert outcome["code"] == "CALIBRATION_BLOCKED_NO_PUBLISH"
    assert outcome["terminal_label"] == "CALIBRATION_BLOCKED_NO_PUBLISH"
    assert outcome["terminal_status"] == "HELD"
    assert outcome["model_evaluated"] is True
    assert outcome["model_supported"] is True
    assert outcome["probability_publishable"] is False
    assert outcome["rank_eligible"] is False
    assert outcome["can_execute"] is False
    assert outcome["terminal_cause"] == "NBA_SCALAR_CANDIDATE_UNCALIBRATED"
    assert "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING" not in outcome["blockers"]

    # Immutable snapshot was persisted with canonical stat normalization.
    assert len(db.tables["wow_prop_evidence_snapshots"]) == 1
    persisted = db.tables["wow_prop_evidence_snapshots"][0]
    assert persisted["sport"] == "NBA"
    assert persisted["stat_type"] == expected_canonical
    assert persisted["source_snapshot_id"] == outcome["source_snapshot_id"]

    # Candidate scorer output carries valid raw probability and non-publishable guards.
    cand_out = outcome["result"]["candidate_model_output"]
    assert cand_out["candidate_family"] == "NBA_SCALAR"
    assert cand_out["stat_type"] == expected_canonical
    assert cand_out["controlling_specialist"] == "wow.nba-player-prop-probability-expert"
    assert 0.0 < cand_out["raw_candidate_probability"] < 1.0
    assert cand_out["probability_publishable"] is False
    assert cand_out["rank_eligible"] is False
    assert cand_out["can_execute"] is False
    assert certified_calls == []


def test_score_pick_request_nba_auto_hydration_reports_provider_failure_without_permit_gate(
    monkeypatch: pytest.MonkeyPatch,
):
    assert nba_official_source_rights._REVIEWED_PERMITS == ()
    def unavailable(**_kwargs):
        raise nba_prop_auto_hydration.NBAPropHydrationError(
            "NBA_SCHEDULE_UNAVAILABLE", "provider unavailable fixture",
        )
    monkeypatch.setattr(prop_auto_hydration_router, "_hydrate_nba", unavailable)
    monkeypatch.setattr(
        pick_request_runtime._core,
        "_run_mandatory_scout_research",
        lambda **_kwargs: (True, {"stage": "SCOUT_RESEARCH_BARRIER", "status": "PASS", "blockers": []}),
    )

    app, db, certified_calls = _build_test_app(publication_allowed=True)
    client = TestClient(app)

    now = datetime.now(timezone.utc)
    event_start = (now + timedelta(hours=4)).isoformat()
    capture_ts = (now - timedelta(minutes=1)).isoformat()

    resp = client.post(
        "/score-pick-request",
        headers={"X-WOW-Model-Identity": "gpt-5-research-test"},
        json={
            "request_id": "nba-auto-hydrate-provider-unavailable",
            "rows": [
                {
                    "row_key": "nba-auto-1",
                    "event_id": "NBA:0022600102",
                    "event_start_time": event_start,
                    "sport": "NBA",
                    "player": "Shai Gilgeous-Alexander",
                    "opponent": "DAL",
                    "stat_type": "PLAYER_POINTS",
                    "line": 30.5,
                    "direction": "MORE",
                    "source_type": "SCREENSHOT",
                    "platform": "PRIZEPICKS",
                    "source_capture_timestamp": capture_ts,
                    "evidence": None,
                }
            ],
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["can_execute"] is False
    assert body["rows_in"] == 1
    assert body["rows_held"] == 1
    outcome = body["rows"][0]
    assert outcome["code"] == "NBA_SCHEDULE_UNAVAILABLE"
    assert outcome["terminal_status"] == "HELD"
    assert outcome["probability_publishable"] is False
    assert outcome["can_execute"] is False
    assert db.tables["wow_prop_evidence_snapshots"] == []
    assert certified_calls == []


def test_score_pick_request_unsupported_nba_stat_remains_model_unavailable(
    monkeypatch: pytest.MonkeyPatch,
):
    app, db, certified_calls = _build_test_app(publication_allowed=True)
    client = TestClient(app)

    now = datetime.now(timezone.utc)
    event_start = (now + timedelta(hours=4)).isoformat()
    capture_ts = (now - timedelta(minutes=1)).isoformat()

    resp = client.post(
        "/score-pick-request",
        headers={"X-WOW-Model-Identity": "gpt-5-research-test"},
        json={
            "request_id": "nba-unsupported-threes",
            "rows": [
                {
                    "row_key": "nba-3pm-1",
                    "event_id": "NBA:0022600103",
                    "event_start_time": event_start,
                    "sport": "NBA",
                    "player": "Shai Gilgeous-Alexander",
                    "opponent": "DAL",
                    "stat_type": "PLAYER_MADE_THREES",
                    "line": 2.5,
                    "direction": "MORE",
                    "source_type": "SCREENSHOT",
                    "platform": "PRIZEPICKS",
                    "source_capture_timestamp": capture_ts,
                    "evidence": _caller_supplied_nba_evidence(
                        now, [2.0, 3.0, 1.0, 2.0, 4.0, 2.0, 3.0, 1.0, 2.0, 3.0]
                    ),
                }
            ],
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    outcome = body["rows"][0]
    assert outcome["code"] == "MODEL_UNAVAILABLE"
    assert outcome["terminal_status"] == "HELD"
    assert outcome["probability_publishable"] is False
    assert outcome["can_execute"] is False
    assert db.tables["wow_prop_evidence_snapshots"] == []
    assert certified_calls == []
