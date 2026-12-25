"""NBA scalar research scoring must persist non-publishable forward rows."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from v17 import nba_scalar_candidate_persistence_bridge as persistence


def _db_for(snapshot):
    return SimpleNamespace(
        table=lambda *_args, **_kwargs: SimpleNamespace(
            select=lambda *_a, **_k: SimpleNamespace(
                eq=lambda *_a, **_k: SimpleNamespace(
                    limit=lambda *_a, **_k: SimpleNamespace(
                        execute=lambda: SimpleNamespace(data=[snapshot])
                    )
                )
            )
        )
    )


def test_candidate_scoring_persists_forward_prediction(monkeypatch):
    snapshot_id = "00000000-0000-0000-0000-0000000000a1"
    now = datetime.now(timezone.utc)
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "captured_at": (now - timedelta(hours=1)).isoformat(),
        "event_id": "NBA:0022600001",
        "event_start_time": (now + timedelta(hours=3)).isoformat(),
        "sport": "NBA",
        "player": "Test Player",
        "stat_type": "PRA",
        "line": 22.5,
        "hydration_status": "PASS",
        "blockers": [],
        "can_execute": False,
    }
    market_api = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: _db_for(snapshot)))
    req = SimpleNamespace(
        sport="NBA",
        stat_type="PTS+REB+AST",
        direction="MORE",
        source_snapshot_id=snapshot_id,
    )

    monkeypatch.setattr(
        persistence,
        "_score_nba_scalar_candidate_research",
        lambda *args, **kwargs: {
            "research_only": True,
            "candidate_model_output": {
                "raw_candidate_probability": 0.61,
                "P(MORE)": 0.61,
                "P(LESS)": 0.36,
                "P(PUSH)": 0.03,
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            },
            "requested_scope": {"sport": "NBA", "stat_type": "PRA"},
            "effective_source_snapshot_id": snapshot_id,
            "backend_traversal": {},
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        },
    )
    seen = {}

    def _fake_payload(**kwargs):
        seen.update(kwargs)
        return (
            {
                "prediction_id": "pred-nba-1",
                "evidence_source_kind": "IMMUTABLE_PREGAME_SETTLED",
                "calibration_status": "CANDIDATE_UNCALIBRATED",
                "probability_publishable": False,
                "model_timestamp": (now - timedelta(minutes=5)).isoformat(),
            },
            (),
        )

    monkeypatch.setattr(persistence, "_prediction_payload", _fake_payload)
    persisted = []
    monkeypatch.setattr(persistence, "_persist_prediction", lambda _db, payload: persisted.append(payload))

    scored = persistence.score_nba_scalar_candidate_research(
        market_api,
        req,
        model_identity="WOW_BETTING_ENGINE",
    )

    assert seen["stat_type"] == "PRA"
    assert persisted[0]["prediction_id"] == "pred-nba-1"
    assert scored["backend_traversal"]["prediction_ledger_write"] == "PASS"
    assert scored["forward_evidence"]["status"] == "CAPTURED_FORWARD"
    assert scored["probability_publishable"] is not True
    assert scored["can_execute"] is False


def test_probable_snapshot_does_not_persist(monkeypatch):
    snapshot_id = "00000000-0000-0000-0000-0000000000a2"
    now = datetime.now(timezone.utc)
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "captured_at": (now - timedelta(hours=1)).isoformat(),
        "event_id": "NBA:0022600002",
        "event_start_time": (now + timedelta(hours=3)).isoformat(),
        "sport": "NBA",
        "player": "Test Player",
        "stat_type": "PRA",
        "line": 22.5,
        "hydration_status": "PASS",
        "blockers": ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"],
        "can_execute": False,
    }
    market_api = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: _db_for(snapshot)))
    req = SimpleNamespace(
        sport="NBA",
        stat_type="PRA",
        direction="MORE",
        source_snapshot_id=snapshot_id,
    )
    monkeypatch.setattr(
        persistence,
        "_score_nba_scalar_candidate_research",
        lambda *args, **kwargs: {
            "research_only": True,
            "candidate_model_output": {"raw_candidate_probability": 0.55},
            "requested_scope": {"sport": "NBA", "stat_type": "PRA"},
            "effective_source_snapshot_id": snapshot_id,
            "backend_traversal": {},
            "probability_publishable": False,
            "can_execute": False,
        },
    )
    persisted = []
    monkeypatch.setattr(persistence, "_persist_prediction", lambda *_a, **_k: persisted.append(True))

    scored = persistence.score_nba_scalar_candidate_research(
        market_api, req, model_identity="WOW_BETTING_ENGINE"
    )
    assert persisted == []
    assert scored["backend_traversal"]["prediction_ledger_write"] == "HELD_SNAPSHOT_NOT_FORWARD_ELIGIBLE"
    assert scored["probability_publishable"] is not True


def test_pra_cutoff_blocks_persistence(monkeypatch):
    snapshot_id = "00000000-0000-0000-0000-0000000000a3"
    now = datetime.now(timezone.utc)
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "captured_at": (now - timedelta(minutes=5)).isoformat(),
        "event_id": "NBA:0022600003",
        "event_start_time": (now + timedelta(minutes=10)).isoformat(),
        "sport": "NBA",
        "player": "Test Player",
        "stat_type": "PRA",
        "line": 22.5,
        "hydration_status": "PASS",
        "blockers": [],
        "can_execute": False,
    }
    market_api = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: _db_for(snapshot)))
    req = SimpleNamespace(sport="NBA", stat_type="PRA", direction="MORE", source_snapshot_id=snapshot_id)
    monkeypatch.setattr(
        persistence,
        "_score_nba_scalar_candidate_research",
        lambda *args, **kwargs: {
            "research_only": True,
            "candidate_model_output": {"raw_candidate_probability": 0.55},
            "requested_scope": {"sport": "NBA", "stat_type": "PRA"},
            "effective_source_snapshot_id": snapshot_id,
            "backend_traversal": {},
            "probability_publishable": False,
            "can_execute": False,
        },
    )
    persisted = []
    monkeypatch.setattr(persistence, "_persist_prediction", lambda *_a, **_k: persisted.append(True))
    scored = persistence.score_nba_scalar_candidate_research(
        market_api, req, model_identity="WOW_BETTING_ENGINE"
    )
    assert persisted == []
    assert scored["forward_evidence"]["blockers"] == ["NBA_PRA_FORWARD_PREGAME_CUTOFF"]


def test_effective_snapshot_id_is_preferred(monkeypatch):
    requested = "00000000-0000-0000-0000-0000000000b1"
    effective = "00000000-0000-0000-0000-0000000000b2"
    now = datetime.now(timezone.utc)
    snapshot = {
        "source_snapshot_id": effective,
        "captured_at": (now - timedelta(hours=1)).isoformat(),
        "event_id": "NBA:0022600004",
        "event_start_time": (now + timedelta(hours=3)).isoformat(),
        "sport": "NBA",
        "player": "Test Player",
        "stat_type": "POINTS",
        "line": 22.5,
        "hydration_status": "PASS",
        "blockers": [],
        "can_execute": False,
    }
    looked_up = []

    def _lookup(_db, source_snapshot_id):
        looked_up.append(source_snapshot_id)
        return snapshot if source_snapshot_id == effective else None

    monkeypatch.setattr(persistence, "_snapshot_for_prediction", _lookup)
    monkeypatch.setattr(
        persistence,
        "_score_nba_scalar_candidate_research",
        lambda *args, **kwargs: {
            "research_only": True,
            "candidate_model_output": {"raw_candidate_probability": 0.55},
            "requested_scope": {"sport": "NBA", "stat_type": "POINTS"},
            "effective_source_snapshot_id": effective,
            "backend_traversal": {},
            "probability_publishable": False,
            "can_execute": False,
        },
    )
    monkeypatch.setattr(
        persistence,
        "_prediction_payload",
        lambda **kwargs: (
            {
                "prediction_id": "pred-nba-2",
                "evidence_source_kind": "IMMUTABLE_PREGAME_SETTLED",
                "model_timestamp": (now - timedelta(minutes=5)).isoformat(),
                "probability_publishable": False,
            },
            (),
        ),
    )
    persisted = []
    monkeypatch.setattr(persistence, "_persist_prediction", lambda *_a, **_k: persisted.append(True))
    market_api = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: object()))
    req = SimpleNamespace(sport="NBA", stat_type="POINTS", direction="MORE", source_snapshot_id=requested)
    scored = persistence.score_nba_scalar_candidate_research(
        market_api, req, model_identity="WOW_BETTING_ENGINE"
    )
    assert looked_up == [effective]
    assert scored["backend_traversal"]["prediction_ledger_write"] == "PASS"
    assert scored["forward_evidence"]["source_snapshot_id"] == effective



def test_same_pass_pra_bridge_and_collector_share_artifact_pinned_identity(monkeypatch):
    """Exercise production import order and both real persistence payload builders."""
    from v17 import prop_universal_forward_evidence as runtime
    from v17 import prop_universal_forward_schema_repair as schema

    now = datetime.now(timezone.utc)
    snapshot_id = "00000000-0000-0000-0000-0000000000c1"
    event_id = "0022600005"
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "captured_at": (now - timedelta(minutes=2)).isoformat(),
        "event_id": f"NBA:{event_id}",
        "event_start_time": (now + timedelta(hours=1)).isoformat(),
        "sport": "NBA", "player": "Test Player", "stat_type": "PRA",
        "line": 22.5, "hydration_status": "PASS", "blockers": [],
        "can_execute": False,
        "role_status": {"team": "MIN", "player_id": "123", "availability": {
            "basis": "CONFIRMED_STARTER", "fresh": True, "lineup_status": "confirmed",
            "source": "PROPLINE_NBA_LINEUPS_V1", "event_id": event_id,
            "athlete_id": "123", "team": "MIN",
            "captured_at": (now - timedelta(minutes=3)).isoformat(),
            "lineup_since": (now - timedelta(minutes=4)).isoformat(),
        }},
    }

    class Query:
        def select(self, *_a, **_k): return self
        def eq(self, *_a, **_k): return self
        def limit(self, *_a, **_k): return self
        def execute(self): return SimpleNamespace(data=[snapshot])

    db = SimpleNamespace(table=lambda *_a, **_k: Query())
    model_version = "PRA_CANDIDATE_A"
    def score(_market, req, **_kwargs):
        return {
            "research_only": True, "probability_publishable": False,
            "effective_source_snapshot_id": snapshot_id,
            "requested_scope": {"sport": "NBA", "stat_type": "PRA"},
            "candidate_model_output": {
                "raw_candidate_probability": 0.6 if req.direction == "MORE" else 0.4,
                "model_timestamp": now.isoformat(),
                "model_provider_identity": runtime.PROVIDER,
                "model_family": "NBA_PLAYER_PROP_EMPIRICAL_RESIDUAL_JOINT_V1",
                "model_artifact_version": model_version,
                "model_artifact_checksum": "a" * 64,
                "feature_schema_version": "PROP_FEATURES_V1",
            },
        }

    market_api = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: db),
        ScorePropRequest=lambda **kw: SimpleNamespace(**kw))
    market_api.score_prop = lambda req, identity: persistence.score_nba_scalar_candidate_research(
        market_api, req, model_identity=identity)
    stored = {}
    writes = []
    def persist(_db, payload):
        writes.append(payload.copy())
        stored.setdefault(payload["prediction_id"], payload.copy())

    monkeypatch.setattr(persistence, "_score_nba_scalar_candidate_research", score)
    monkeypatch.setattr(runtime, "_prediction_payload", schema._prediction_payload_live_schema)
    monkeypatch.setattr(runtime, "_existing_thesis_directions", schema._existing_thesis_directions)
    monkeypatch.setattr(runtime, "_route_readiness", lambda *_a: {})
    monkeypatch.setattr(runtime, "_persist_prediction", persist)
    monkeypatch.setattr(persistence, "_persist_prediction", persist)

    def run():
        return runtime.run_generic_forward_route(
            sport="NBA", stat_type="PRA", max_snapshots=1, db=db,
            market_api=market_api, now=now, source_snapshot_id=snapshot_id)
    result = run()
    assert result["captured_forward_predictions"] == 2
    assert result["row_reconciliation"]["balanced"]
    assert len(stored) == 2, f"duplicate immutable identities: {list(stored)}"
    assert {r["direction"] for r in stored.values()} == {"MORE", "LESS"}
    assert all(r["source_snapshot_id"] == snapshot_id and
               r["calibration_version"] == "UNAVAILABLE_FORWARD_EVIDENCE" and
               r["probability_publishable"] is False for r in stored.values())
    assert all(len({r["prediction_id"] for r in writes if r["direction"] == direction}) == 1
               for direction in ("MORE", "LESS"))
    run()
    assert len(stored) == 2
    model_version = "PRA_CANDIDATE_B"
    run()
    assert len(stored) == 4
