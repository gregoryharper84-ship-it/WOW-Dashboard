"""NBA scalar research scoring must persist non-publishable forward rows."""
from __future__ import annotations

from types import SimpleNamespace

from v17 import nba_scalar_candidate_persistence_bridge as persistence


def test_candidate_scoring_persists_forward_prediction(monkeypatch):
    snapshot_id = "00000000-0000-0000-0000-0000000000a1"
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "captured_at": "2026-09-16T12:00:00+00:00",
        "event_id": "NBA:0022600001",
        "event_start_time": "2026-09-16T18:00:00+00:00",
        "sport": "NBA",
        "player": "Test Player",
        "stat_type": "PRA",
        "line": 22.5,
        "hydration_status": "PASS",
        "blockers": [],
        "can_execute": False,
    }
    db = SimpleNamespace(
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
    market_api = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: db))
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
            "candidate_model_output": {
                "raw_candidate_probability": 0.61,
                "P(MORE)": 0.61,
                "P(LESS)": 0.36,
                "P(PUSH)": 0.03,
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            },
            "backend_traversal": {},
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        },
    )
    monkeypatch.setattr(
        persistence,
        "_prediction_payload",
        lambda **kwargs: (
            {
                "prediction_id": "pred-nba-1",
                "evidence_source_kind": "IMMUTABLE_PREGAME_SETTLED",
                "calibration_status": "CANDIDATE_UNCALIBRATED",
                "probability_publishable": False,
            },
            (),
        ),
    )
    persisted = []
    monkeypatch.setattr(persistence, "_persist_prediction", lambda _db, payload: persisted.append(payload))

    scored = persistence.score_nba_scalar_candidate_research(
        market_api,
        req,
        model_identity="WOW_BETTING_ENGINE",
    )

    assert persisted == [
        {
            "prediction_id": "pred-nba-1",
            "evidence_source_kind": "IMMUTABLE_PREGAME_SETTLED",
            "calibration_status": "CANDIDATE_UNCALIBRATED",
            "probability_publishable": False,
        }
    ]
    assert scored["backend_traversal"]["prediction_ledger_write"] == "PASS"
    assert scored["forward_evidence"]["status"] == "CAPTURED_FORWARD"
    assert scored["probability_publishable"] is not True
    assert scored["can_execute"] is False


def test_probable_snapshot_does_not_persist(monkeypatch):
    snapshot_id = "00000000-0000-0000-0000-0000000000a2"
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "captured_at": "2026-09-16T12:00:00+00:00",
        "event_id": "NBA:0022600002",
        "event_start_time": "2026-09-16T18:00:00+00:00",
        "sport": "NBA",
        "player": "Test Player",
        "stat_type": "PRA",
        "line": 22.5,
        "hydration_status": "PASS",
        "blockers": ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"],
        "can_execute": False,
    }
    db = SimpleNamespace(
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
    market_api = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: db))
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
