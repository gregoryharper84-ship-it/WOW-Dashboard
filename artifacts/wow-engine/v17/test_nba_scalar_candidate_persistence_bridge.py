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
