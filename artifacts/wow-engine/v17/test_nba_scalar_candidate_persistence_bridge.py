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

    payload_builds = []

    def build_payload(**kwargs):
        payload_builds.append(kwargs["direction"])
        return schema._prediction_payload_live_schema(**kwargs)

    monkeypatch.setattr(persistence, "_score_nba_scalar_candidate_research", score)
    monkeypatch.setattr(runtime, "_prediction_payload", build_payload)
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
    # The collector reuses the bridge receipt: one persisted write per direction
    # and no second payload build or upsert by the outer collector.
    assert len(writes) == 2
    assert sorted(row["direction"] for row in writes) == ["LESS", "MORE"]
    assert sorted(payload_builds) == ["LESS", "MORE"]
    assert {row["prediction_id"] for row in result["rows"]} == set(stored)
    assert all(len({r["prediction_id"] for r in writes if r["direction"] == direction}) == 1
               for direction in ("MORE", "LESS"))
    run()
    assert len(stored) == 2
    assert len(writes) == 4
    assert sorted(row["direction"] for row in writes) == ["LESS", "LESS", "MORE", "MORE"]
    model_version = "PRA_CANDIDATE_B"
    run()
    assert len(stored) == 4
    assert len(writes) == 6


def test_persisted_forward_receipt_requires_exact_identity_and_cutoff():
    from v17 import prop_universal_forward_evidence as runtime

    now = datetime.now(timezone.utc)
    snapshot_id = "00000000-0000-0000-0000-0000000000d1"
    thesis = ("NBA:00226000d1", "test player", "PRA", "22.5")
    artifact = (
        "PROP_FEATURES_V1",
        "NBA_PLAYER_PROP_EMPIRICAL_RESIDUAL_JOINT_V1",
        "PRA_CANDIDATE_A",
        "a" * 64,
        "UNAVAILABLE_FORWARD_EVIDENCE",
    )
    event_start = now + timedelta(hours=1)
    cutoff = event_start - timedelta(minutes=20)
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "event_id": thesis[0],
        "player": "Test Player",
        "stat_type": "PRA",
        "line": 22.5,
        "captured_at": (now - timedelta(minutes=2)).isoformat(),
        "event_start_time": event_start.isoformat(),
    }
    receipt = {
        "status": "CAPTURED_FORWARD",
        "prediction_id": runtime._artifact_pinned_prediction_id(
            "NBA", "PRA", thesis, "MORE", artifact
        ),
        "source_snapshot_id": snapshot_id,
        "direction": "MORE",
        "event_id": thesis[0],
        "player": "Test Player",
        "stat_type": "PRA",
        "line": 22.5,
        "model_timestamp": now.isoformat(),
        "locked_at": (now + timedelta(seconds=1)).isoformat(),
        "feature_schema_version": artifact[0],
        "model_family": artifact[1],
        "model_artifact_version": artifact[2],
        "model_artifact_checksum": artifact[3],
        "calibration_version": artifact[4],
        "evidence_source_kind": runtime.EVIDENCE_SOURCE_KIND,
        "probability_publishable": False,
        "can_execute": False,
    }
    args = {
        "sport": "NBA",
        "stat_type": "PRA",
        "snapshot": snapshot,
        "direction": "MORE",
        "cutoff": cutoff,
    }
    assert runtime._persisted_forward_receipt({"forward_evidence": receipt}, **args) == receipt
    assert runtime._persisted_forward_receipt({}, **args) is None
    assert runtime._persisted_forward_receipt(
        {"forward_evidence": receipt}, **dict(args, direction="LESS")
    ) is None
    invalid = [
        ("prediction_id", "legacy-id"),
        ("source_snapshot_id", "other-snapshot"),
        ("direction", "LESS"),
        ("status", "HELD_FORWARD_PACKAGE_INVALID"),
        ("event_id", "NBA:other"),
        ("line", 23.5),
        ("model_artifact_checksum", "b" * 64),
        ("calibration_version", ""),
        ("evidence_source_kind", "OTHER"),
        ("probability_publishable", True),
        ("can_execute", True),
        ("model_timestamp", (now - timedelta(minutes=3)).isoformat()),
        ("locked_at", cutoff.isoformat()),
        ("locked_at", event_start.isoformat()),
    ]
    for key, value in invalid:
        candidate = dict(receipt, **{key: value})
        assert runtime._persisted_forward_receipt(
            {"forward_evidence": candidate}, **args
        ) is None, key


def _exercise_bridge_collector(monkeypatch, *, stat_type: str, exact: bool, corrupt_receipt: bool = False):
    from v17 import prop_universal_forward_evidence as runtime
    from v17 import prop_universal_forward_schema_repair as schema

    now = datetime.now(timezone.utc)
    snapshot_id = "00000000-0000-0000-0000-0000000000e1"
    event_id = "00226000e1"
    snapshot = {
        "source_snapshot_id": snapshot_id,
        "captured_at": (now - timedelta(minutes=2)).isoformat(),
        "event_id": f"NBA:{event_id}",
        "event_start_time": (now + timedelta(hours=1)).isoformat(),
        "sport": "NBA", "player": "Test Player", "stat_type": stat_type,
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
        def __init__(self, rows):
            self.rows = list(rows)
            self._limit = None

        def select(self, *_a, **_k): return self

        def eq(self, field, value):
            self.rows = [row for row in self.rows if row.get(field) == value]
            return self

        def gt(self, field, value):
            self.rows = [row for row in self.rows if str(row.get(field) or "") > str(value)]
            return self

        def order(self, field):
            self.rows.sort(key=lambda row: str(row.get(field) or ""))
            return self

        def limit(self, value):
            self._limit = value
            return self

        def execute(self):
            data = self.rows if self._limit is None else self.rows[: self._limit]
            return SimpleNamespace(data=list(data))

    db = SimpleNamespace(table=lambda *_a, **_k: Query([snapshot]))

    def score(_market, req, **_kwargs):
        return {
            "research_only": True, "probability_publishable": False,
            "effective_source_snapshot_id": snapshot_id,
            "requested_scope": {"sport": "NBA", "stat_type": stat_type},
            "candidate_model_output": {
                "raw_candidate_probability": 0.6 if req.direction == "MORE" else 0.4,
                "model_timestamp": now.isoformat(),
                "model_provider_identity": runtime.PROVIDER,
                "model_family": "NBA_PLAYER_PROP_EMPIRICAL_RESIDUAL_JOINT_V1",
                "model_artifact_version": f"{stat_type}_CANDIDATE_A",
                "model_artifact_checksum": "a" * 64,
                "feature_schema_version": "PROP_FEATURES_V1",
            },
        }

    payload_builds = []

    def build_payload(**kwargs):
        payload_builds.append(kwargs["direction"])
        return schema._prediction_payload_live_schema(**kwargs)

    market_api = SimpleNamespace(
        prod=SimpleNamespace(get_client=lambda: db),
        ScorePropRequest=lambda **kw: SimpleNamespace(**kw),
    )

    def score_prop(req, identity):
        scored = persistence.score_nba_scalar_candidate_research(
            market_api, req, model_identity=identity)
        if corrupt_receipt:
            scored["forward_evidence"] = dict(
                scored["forward_evidence"], prediction_id="unvalidated-receipt-id")
        return scored

    market_api.score_prop = score_prop
    stored = {}
    writes = []

    def persist(_db, payload):
        writes.append(payload.copy())
        stored.setdefault(payload["prediction_id"], payload.copy())

    monkeypatch.setattr(persistence, "_score_nba_scalar_candidate_research", score)
    monkeypatch.setattr(runtime, "_prediction_payload", build_payload)
    monkeypatch.setattr(runtime, "_existing_thesis_directions", schema._existing_thesis_directions)
    monkeypatch.setattr(runtime, "_route_readiness", lambda *_a: {})
    monkeypatch.setattr(runtime, "_persist_prediction", persist)
    monkeypatch.setattr(persistence, "_persist_prediction", persist)

    kwargs = {"source_snapshot_id": snapshot_id} if exact else {}
    result = runtime.run_generic_forward_route(
        sport="NBA", stat_type=stat_type, max_snapshots=1, db=db,
        market_api=market_api, now=now, **kwargs)
    return result, writes, stored, payload_builds


def test_generic_collector_reuses_bridge_receipt_for_non_pra_route(monkeypatch):
    result, writes, stored, payload_builds = _exercise_bridge_collector(
        monkeypatch, stat_type="POINTS", exact=False)
    assert result["captured_forward_predictions"] == 2
    assert result["row_reconciliation"]["balanced"]
    assert len(writes) == 2
    assert sorted(row["direction"] for row in writes) == ["LESS", "MORE"]
    assert sorted(payload_builds) == ["LESS", "MORE"]
    assert len(stored) == 2
    assert {row["prediction_id"] for row in result["rows"]} == set(stored)
    assert all(row["stat_type"] == "POINTS" and row["source_snapshot_id"] == "00000000-0000-0000-0000-0000000000e1"
               for row in stored.values())
    assert all(
        row["status"] == "CAPTURED_FORWARD"
        and row["probability_publishable"] is False
        and row["can_execute"] is False
        and stored[row["prediction_id"]]["direction"] == row["direction"]
        for row in result["rows"]
    )


def test_generic_collector_falls_back_to_direct_persistence_for_invalid_receipt(monkeypatch):
    result, writes, stored, payload_builds = _exercise_bridge_collector(
        monkeypatch, stat_type="PRA", exact=True, corrupt_receipt=True)
    assert result["captured_forward_predictions"] == 2
    assert result["row_reconciliation"]["balanced"]
    # The invalid receipt is not reused: the collector rebuilds and persists
    # directly. Both writes still use the same artifact-pinned identity.
    assert len(writes) == 4
    assert sorted(row["direction"] for row in writes) == ["LESS", "LESS", "MORE", "MORE"]
    assert sorted(payload_builds) == ["LESS", "LESS", "MORE", "MORE"]
    assert len(stored) == 2
    assert {row["prediction_id"] for row in result["rows"]} == set(stored)
    assert "unvalidated-receipt-id" not in stored
    assert all(row["probability_publishable"] is False for row in writes)
    assert all(
        row["status"] == "CAPTURED_FORWARD"
        and row["probability_publishable"] is False
        and row["can_execute"] is False
        and stored[row["prediction_id"]]["direction"] == row["direction"]
        for row in result["rows"]
    )
