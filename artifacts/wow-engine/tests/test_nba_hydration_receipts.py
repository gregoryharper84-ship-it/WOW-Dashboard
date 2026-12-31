"""NBA hydration receipts: bound to the requested game, typed, correctly attributed (#1988)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import api_prod_market as market_api
import pick_request_runtime as runtime
import prop_auto_hydration_router as router
import v17.interactive_pick_hydration as interactive
from tests.test_nba_prop_pregame_hydration import (
    EVENT_START, EVENT_START_DT, GAME_ID, NOW, OTHER_GAME_ID, PLAYER_NAME, _FakeResponse, _hydrate,
    _reviewed_offline_fixture_entitlement, _schedule_payload, _two_game_http_get,  # noqa: F401
)
from v17.test_reused_snapshot_binding import _Store


class _BadJson(_FakeResponse):
    def json(self):
        raise ValueError("not json")


def _boxscore(outcome, seen):
    """Two games at one tip; every boxscore request ends in ``outcome``."""
    healthy = _two_game_http_get(other_boxscore_status=200)

    def get(url, **kwargs):
        if "boxscore_" not in url:
            return healthy(url, **kwargs)
        seen.append(url)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    return get


FAILURES = [
    (_FakeResponse({}, status_code=403), "HTTP_403"),
    (_FakeResponse({}, status_code=429), "HTTP_429"),
    (_FakeResponse({}, status_code=503), "HTTP_5XX"),
    (_FakeResponse({}, status_code=404), "HTTP_OTHER"),
    (httpx.ReadTimeout("slow"), "TIMEOUT"),
    (httpx.ConnectError("down"), "TRANSPORT_ERROR"),
    (_BadJson({}), "MALFORMED_PAYLOAD"),
    (_FakeResponse([]), "MALFORMED_PAYLOAD"),
]


@pytest.mark.parametrize("binding", [
    {"opponent": "LAL"}, {"opponent": "Los Angeles Lakers"},
    {"canonical_event_id": GAME_ID}, {"canonical_event_id": f"NBA:{GAME_ID}"},
])
@pytest.mark.parametrize("outcome,kind", FAILURES)
def test_failure_names_only_the_requested_game(outcome, kind, binding):
    seen: list[str] = []
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_boxscore(outcome, seen), **binding)
    detail = exc.value.detail
    assert exc.value.code == "NBA_BOXSCORE_UNAVAILABLE"
    assert detail["failure_kind"] == kind and detail["event_bound"] is True
    assert detail["game_id"] == GAME_ID and GAME_ID in detail["url"]
    assert len(seen) == 1 and GAME_ID in seen[0], "no other game may be requested"
    assert ("likely_cause" in detail) is (kind == "HTTP_403")


def test_early_403_says_when_to_retry_and_a_late_403_does_not():
    get = _boxscore(_FakeResponse({}, status_code=403), [])
    with pytest.raises(router.PropAutoHydrationError) as early:
        _hydrate(get, opponent="LAL")
    assert early.value.detail["likely_cause"] == "PREGAME_BOXSCORE_NOT_PUBLISHED_YET"
    assert early.value.detail["retry_not_before"] == (EVENT_START_DT - timedelta(minutes=30)).isoformat()
    with pytest.raises(router.PropAutoHydrationError) as late:
        _hydrate(get, opponent="LAL", now=EVENT_START_DT - timedelta(minutes=10))
    assert "likely_cause" not in late.value.detail


def test_unbound_failure_lists_attempts_and_names_no_single_game():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_boxscore(_FakeResponse({}, status_code=403), []))
    detail = exc.value.detail
    assert detail["event_bound"] is False and "url" not in detail and "game_id" not in detail
    assert {a["game_id"] for a in detail["attempts"]} == {GAME_ID, OTHER_GAME_ID}


@pytest.mark.parametrize("identity", [
    {"opponent": "MIA"}, {"canonical_event_id": "NBA:0022609999"},
    {"opponent": "BOS", "canonical_event_id": f"NBA:{GAME_ID}"},
])
def test_identity_mismatch_requests_no_boxscore(identity):
    seen: list[str] = []
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_boxscore(_FakeResponse({}, status_code=403), seen), **identity)
    assert exc.value.code == "PROP_EVENT_IDENTITY_CONFLICT" and seen == []


# --- through /score-pick-request -------------------------------------------------

@pytest.fixture
def lane(monkeypatch):
    store, scored, fetched = _Store(), [], []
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
    monkeypatch.setattr(interactive, "_observe_player_identity", lambda *_a, **_k: None)

    def score(req, x_wow_model_identity=None):
        scored.append(req)
        return {"ok": False, "code": "MODEL_INPUTS_INSUFFICIENT", "can_execute": False}

    monkeypatch.setattr(market_api, "score_prop", score)
    state = SimpleNamespace(store=store, scored=scored, fetched=fetched, error=None)

    def hydrate(**kwargs):
        fetched.append(kwargs)
        raise state.error or router.PropAutoHydrationError("NBA_BOXSCORE_UNAVAILABLE", "403", detail={"failure_kind": "HTTP_403"})

    monkeypatch.setattr(runtime, "auto_hydrate_prop_evidence", hydrate)
    monkeypatch.setattr(runtime._core, "auto_hydrate_prop_evidence", hydrate)
    monkeypatch.setattr(interactive, "_hydrate", lambda row: hydrate(row=row))
    app = FastAPI()
    runtime.install_pick_request_routes(app, market_api=market_api, auth_dependency=Depends(lambda: None))
    assert interactive.install_interactive_pick_hydration_wrapper(app, market_api=market_api)
    client = TestClient(app)

    def post(mode="FULL", **over):
        row = {"row_key": "r", "event_id": GAME_ID, "event_start_time": EVENT_START, "sport": "NBA",
               "player": PLAYER_NAME, "opponent": "Los Angeles Lakers", "stat_type": "POINTS", "line": 26.5,
               "direction": "MORE", "source_type": "NORMALIZED", **over}
        res = client.post("/score-pick-request", json={"rows": [row], "response_mode": mode},
                          headers={"X-WOW-Model-Identity": "WOW_BETTING_ENGINE"})
        assert res.status_code == 200, res.text
        assert res.json()["can_execute"] is False
        return res.json()["rows"][0]

    state.post = post
    return state


@pytest.mark.parametrize("sport,stat", [("NBA", "POINTS"), ("NFL", "PASSING_YARDS"), ("WNBA", "POINTS"),
                                        ("MLB", "PITCHER_STRIKEOUTS")])
def test_core_row_carries_the_real_provider_and_an_input_label(lane, monkeypatch, sport, stat):
    outcomes: list[dict] = []
    real = runtime._core._terminal

    def capture(*args, **kwargs):
        row = real(*args, **kwargs)
        outcomes.append(deepcopy(row))  # the FULL response later edits the same object
        return row

    monkeypatch.setattr(runtime._core, "_terminal", capture)
    code = f"{sport}_TEST_SOURCE_UNAVAILABLE"
    lane.error = router.PropAutoHydrationError(code, "down", detail={"failure_kind": "HTTP_5XX"})
    lane.post(sport=sport, stat_type=stat, event_id=f"{sport}:E1")
    (row,) = outcomes  # the row as persisted, before the FULL-response correction
    assert row["acquisition"]["provider"] == router.provider_for_sport(sport, stat)
    assert row["code"] == code and row["terminal_label"] == "MODEL_INPUTS_INSUFFICIENT"
    assert row["detail"]["failure_kind"] == "HTTP_5XX" and lane.scored == []


@pytest.mark.parametrize("mode", ["FULL", "COMPACT"])
def test_response_keeps_the_original_failure(lane, mode):
    row = lane.post(mode)
    assert row["code"] == "NBA_BOXSCORE_UNAVAILABLE"
    assert row["terminal_label"] == "MODEL_INPUTS_INSUFFICIENT"
    assert row["probability_publishable"] is False


def test_ruled_out_player_is_not_reported_as_missing_input(lane):
    lane.error = router.PropAutoHydrationError("NBA_PLAYER_RULED_OUT_OR_INACTIVE", "out")
    row = lane.post()
    assert row["code"] == "NBA_PLAYER_RULED_OUT_OR_INACTIVE"
    assert row["terminal_label"] not in {"MODEL_UNAVAILABLE", "MODEL_INPUTS_INSUFFICIENT"}


def _store_propline_row(lane, **over):
    now = datetime.now(timezone.utc)
    ts = (now - timedelta(seconds=30)).isoformat()
    record = {
        "source_snapshot_id": "11111111-1111-5111-8111-111111111111", "captured_at": ts,
        "event_id": f"NBA:{GAME_ID}", "event_start_time": EVENT_START, "sport": "NBA", "player": PLAYER_NAME,
        "stat_type": "POINTS", "line": 26.5, "game_log": [26.0] * 10,
        "box_score_log": [{"minutes": 34.0, "game_id": str(i)} for i in range(10)],
        "role_status": {"status": "PROPLINE_LINEUP_CONFIRMED_STARTER", "role": "C", "official_game_id": GAME_ID,
                        "opponent": "LAL", "opponent_tricode": "LAL",
                        "availability": {"basis": "CONFIRMED_STARTER", "source": "PROPLINE_NBA_LINEUPS_V1",
                                         "captured_at": ts, "fresh": True, "athlete_id": "203999",
                                         "event_id": GAME_ID, "team": "DEN"}},
        "role_timestamp": ts, "opportunity_ledger": {"status": "READY"}, "source_timestamps": {"PROPLINE": ts},
        "opponent_context": None, "evidence_version": "PROPLINE_NBA_POINTS_OFFER_INTAKE_V1",
        "hydration_status": "PASS", "blockers": [], "can_execute": False,
    }
    record.update(over)
    lane.store.rows[record["source_snapshot_id"]] = record
    return record


@pytest.mark.parametrize("event_id", [GAME_ID, f"NBA:{GAME_ID}"])
@pytest.mark.parametrize("role_event", [None, f"NBA:{GAME_ID}"])
def test_exact_stored_snapshot_is_reused_without_a_fetch_or_a_second_row(lane, event_id, role_event):
    record = _store_propline_row(lane)
    if role_event:
        record["role_status"]["canonical_event_id"] = role_event
    before = deepcopy(lane.store.rows)
    row = lane.post(event_id=event_id)
    assert lane.fetched == [] and lane.store.rows == before and lane.store.writes == 0
    assert [r.source_snapshot_id for r in lane.scored] == [record["source_snapshot_id"]]
    assert row["acquisition"]["snapshot_reuse"] == "STORED_SNAPSHOT"


def _availability(**change):
    def apply(record):
        record["role_status"]["availability"].update(change)
    return apply


@pytest.mark.parametrize("request_over,stored_over", [
    ({"event_id": "0022609999"}, {}), ({"player": "Jamal Murray"}, {}), ({"stat_type": "PRA"}, {}),
    ({"line": 27.5}, {}), ({"opponent": "Miami Heat"}, {}),
    ({"event_start_time": (EVENT_START_DT + timedelta(minutes=5)).isoformat()}, {}),
    ({}, {"captured_at": (NOW - timedelta(hours=1)).isoformat()}),
    ({}, {"evidence_version": "UNKNOWN_SOURCE"}), ({}, {"blockers": ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]}),
    ({}, _availability(basis="PROBABLE_STARTER")), ({}, _availability(fresh=False)),
    ({}, _availability(designation="OUT")),
])
def test_any_inexact_snapshot_is_fetched_live_instead(lane, request_over, stored_over):
    record = _store_propline_row(lane)
    stored_over(record) if callable(stored_over) else record.update(stored_over)
    row = lane.post(**request_over)
    assert lane.fetched and lane.scored == []
    assert row["code"] == "NBA_BOXSCORE_UNAVAILABLE"
