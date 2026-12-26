"""A reused snapshot must keep its identity through /score-pick-request (#718)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import api_prod_market as market_api
import pick_request_runtime as runtime
import pick_request_runtime_core as core
import v17.interactive_pick_hydration as hydration
from v17.reused_snapshot_binding import stored_snapshot_for_reuse
from prop_evidence_repair import repair_prop_evidence

PLAYER, EVENT = "Test Pitcher", "MLB:TEST:REUSE"


class _Query:
    def __init__(self, store, payload=None):
        self.store, self.payload, self.filters, self.before = store, payload, {}, None
        self.descending, self.cap = False, None

    def select(self, *_a, **_k):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def lt(self, key, value):
        self.before = (key, value)
        return self

    def order(self, _key, desc=False):
        self.descending = desc
        return self

    def limit(self, n):
        self.cap = n
        return self

    def execute(self):
        if self.payload is not None:
            self.store.writes += 1
            self.store.rows[self.payload["source_snapshot_id"]] = deepcopy(self.payload)
            return SimpleNamespace(data=[self.payload])
        rows = [r for r in self.store.rows.values() if all(r.get(k) == v for k, v in self.filters.items())]
        if self.before:
            rows = [r for r in rows if r[self.before[0]] < self.before[1]]
        rows.sort(key=lambda r: r["captured_at"], reverse=self.descending)
        return SimpleNamespace(data=deepcopy(rows[: self.cap]))


class _Store:
    def __init__(self):
        self.rows, self.writes = {}, 0

    def table(self, name):
        assert name == "wow_prop_evidence_snapshots"
        store = self
        return SimpleNamespace(
            select=lambda *_a, **_k: _Query(store),
            upsert=lambda payload, on_conflict=None: _Query(store, payload),
        )


def _raw(captured, provenance="OFFICIAL_L10"):
    ts = captured.isoformat()
    return {
        "captured_at": ts,
        "game_log": [float(i) for i in range(1, 11)],
        "box_score_log": [{"stat": i, "outs": 15.0} for i in range(10)],
        "role_status": {"status": "ACTIVE", "role": "STARTER", "availability": {
            "status": "AVAILABLE", "designation": None, "source": "TEST_OFFICIAL_INJURY_REPORT",
            "captured_at": ts, "evidence_status": "RETRIEVED", "fresh": True,
            "athlete_id": "a", "event_id": "e", "team": "TEST"}},
        "role_timestamp": ts,
        "opportunity_ledger": {"status": "PASS"},
        "source_timestamps": {"official": ts},
        "rate_provenance": provenance,
    }


@pytest.fixture
def lane(monkeypatch):
    store, calls = _Store(), SimpleNamespace(hydrated=0, scored=[])
    start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    monkeypatch.setenv("WOW_INTERACTIVE_PROP_EVIDENCE_MAX_AGE_SECONDS", "300")
    prod = market_api.prod
    monkeypatch.setattr(prod.base_api, "_controlling_specialist_provider",
                        lambda s, t: {"controlling_specialist": "wow.test-specialist"})
    monkeypatch.setattr(prod, "_runtime_capability",
                        lambda _k: {"capability_status": "AVAILABLE", "evidence": {}, "can_execute": False})
    monkeypatch.setattr(market_api, "_prop_route_artifact", lambda s, t: {
        "ok": True, "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY",
        "specialist_version": "wow.test-specialist@1", "can_execute": False})
    monkeypatch.setattr(prod, "get_client", lambda: store)
    monkeypatch.setattr(hydration, "_observe_player_identity", lambda *_a, **_k: None)

    def fresh(_row):
        calls.hydrated += 1
        return core.RawPropEvidence(**_raw(datetime.now(timezone.utc)))

    monkeypatch.setattr(hydration, "_hydrate", fresh)

    def score(req, x_wow_model_identity=None):
        # The production authority check, unmodified, over the same store.
        evidence = repair_prop_evidence(
            req, client=store,
            primary_fetch=lambda r: {"ok": True, "code": "PROP_EVIDENCE_READY",
                                     "source_snapshot_id": r.source_snapshot_id})
        calls.scored.append((req.source_snapshot_id, evidence["acquisition_repair_status"]))
        return {"ok": False, "code": evidence["code"], "can_execute": False}

    monkeypatch.setattr(market_api, "score_prop", score)
    app = FastAPI()
    runtime.install_pick_request_routes(app, market_api=market_api, auth_dependency=Depends(lambda: None))
    assert hydration.install_interactive_pick_hydration_wrapper(app, market_api=market_api)
    client = TestClient(app)

    def post(evidence=None, **extra):
        rows = [{"row_key": side, "event_id": EVENT, "event_start_time": start, "sport": "MLB",
                 "player": PLAYER, "stat_type": "PITCHER_STRIKEOUTS", "line": 5.5, "direction": side,
                 "source_type": "NORMALIZED", **({"evidence": evidence} if evidence else {}), **extra}
                for side in ("MORE", "LESS")]
        response = client.post("/score-pick-request", json={"rows": rows},
                               headers={"X-WOW-Model-Identity": "WOW_BETTING_ENGINE"})
        assert response.status_code == 200, response.text
        return response.json()

    return SimpleNamespace(store=store, calls=calls, post=post, start=start)


def test_second_request_inside_the_reuse_window_keeps_one_snapshot(lane):
    lane.post()
    (original,) = lane.store.rows
    before, writes = deepcopy(lane.store.rows), lane.store.writes
    lane.calls.scored.clear()

    body = lane.post()

    assert lane.calls.hydrated == 1, "the second request must be served from the cache"
    assert lane.store.rows == before and lane.store.writes == writes
    assert lane.calls.scored == [(original, "NOT_NEEDED")] * 2
    for row in body["rows"]:
        assert row["acquisition"]["source_snapshot_id"] == original
        assert row["acquisition"]["snapshot_reuse"] == "STORED_SNAPSHOT"
    assert body["can_execute"] is False


@pytest.mark.parametrize("change", ["game_log", "captured_at", "unknown_id"])
def test_marker_with_different_evidence_never_borrows_the_stored_identity(lane, change):
    lane.post()
    (original,) = lane.store.rows
    stored = lane.store.rows[original]
    claim = original if change != "unknown_id" else "00000000-0000-5000-8000-000000000000"
    forged = _raw(datetime.fromisoformat(stored["captured_at"]), f"REUSED_IMMUTABLE_SNAPSHOT:{claim}")
    if change == "game_log":
        forged["game_log"][0] = 99.0
    elif change == "captured_at":
        forged["captured_at"] = (datetime.fromisoformat(stored["captured_at"]) - timedelta(seconds=1)).isoformat()
    lane.calls.scored.clear()

    lane.post(evidence=forged)

    assert len(lane.store.rows) == 2
    assert lane.store.rows[original] == stored
    assert original not in {snapshot_id for snapshot_id, _ in lane.calls.scored}


def test_genuine_same_instant_conflict_still_holds(lane):
    lane.post()
    (original,) = lane.store.rows
    conflict = deepcopy(lane.store.rows[original])
    conflict["source_snapshot_id"] = "11111111-1111-5111-8111-111111111111"
    conflict["game_log"][0] = 42.0
    lane.store.rows[conflict["source_snapshot_id"]] = conflict
    lane.calls.scored.clear()

    lane.post()

    assert {status for _, status in lane.calls.scored} == {"LATEST_AUTHORITY_AMBIGUOUS"}


def test_kalshi_contract_row_captures_fresh_evidence(monkeypatch):
    """Contract identity is part of the snapshot, so a plain row cannot supply it."""
    monkeypatch.setenv("WOW_INTERACTIVE_PROP_EVIDENCE_MAX_AGE_SECONDS", "300")
    now = datetime.now(timezone.utc)
    start = (now + timedelta(days=1)).isoformat()
    store = _Store()
    store.rows["s"] = {**_raw(now), "source_snapshot_id": "s", "event_id": EVENT, "sport": "MLB",
                       "player": PLAYER, "stat_type": "PITCHER_STRIKEOUTS", "line": 5.5,
                       "hydration_status": "PASS", "blockers": [], "event_start_time": start}
    market = SimpleNamespace(prod=SimpleNamespace(get_client=lambda: store))
    row = core.PickRequestRow(row_key="k", event_id=EVENT, event_start_time=start, sport="MLB", player=PLAYER,
                              stat_type="PITCHER_STRIKEOUTS", line=5.5, direction="MORE", source_type="NORMALIZED")
    assert hydration._cached_evidence(row, market_api=market) is not None
    contract = core.KalshiContractIdentity(ticker="T", series_ticker="S", event_ticker="E",
                                           source_captured_at=now.isoformat())
    assert hydration._cached_evidence(
        row.model_copy(update={"kalshi_contract_identity": contract}), market_api=market) is None


def test_detailed_evidence_fingerprint_is_part_of_reuse_equality(lane):
    lane.post()
    (snapshot_id,) = lane.store.rows
    stored = deepcopy(lane.store.rows[snapshot_id])
    stored["detailed_evidence_fingerprint"] = "a" * 64
    lane.store.rows[snapshot_id] = stored
    candidate = deepcopy(stored)
    candidate["rate_provenance"] = f"REUSED_IMMUTABLE_SNAPSHOT:{snapshot_id}"

    candidate.pop("detailed_evidence_fingerprint")
    assert stored_snapshot_for_reuse(
        lane.store, rate_provenance=candidate["rate_provenance"], snapshot=candidate
    ) is None

    candidate["detailed_evidence_fingerprint"] = "a" * 64
    assert stored_snapshot_for_reuse(
        lane.store, rate_provenance=candidate["rate_provenance"], snapshot=candidate
    ) is not None

    candidate["detailed_evidence_fingerprint"] = "b" * 64
    assert stored_snapshot_for_reuse(
        lane.store, rate_provenance=candidate["rate_provenance"], snapshot=candidate
    ) is None


def test_absent_and_null_detailed_fingerprints_remain_compatible(lane):
    lane.post()
    (snapshot_id,) = lane.store.rows
    stored = deepcopy(lane.store.rows[snapshot_id])
    candidate = deepcopy(stored)
    candidate["rate_provenance"] = f"REUSED_IMMUTABLE_SNAPSHOT:{snapshot_id}"

    stored.pop("detailed_evidence_fingerprint", None)
    candidate.pop("detailed_evidence_fingerprint", None)
    lane.store.rows[snapshot_id] = stored
    assert stored_snapshot_for_reuse(
        lane.store, rate_provenance=candidate["rate_provenance"], snapshot=candidate
    ) is not None

    stored["detailed_evidence_fingerprint"] = None
    lane.store.rows[snapshot_id] = stored
    assert stored_snapshot_for_reuse(
        lane.store, rate_provenance=candidate["rate_provenance"], snapshot=candidate
    ) is not None
