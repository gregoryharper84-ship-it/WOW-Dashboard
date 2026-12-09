"""Focused tests for the NBA exact-route official-stat settlement overlay."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

import v17.wnba_composite_settlement_overlay  # noqa: F401
import v17.nfl_prop_settlement_overlay as nfl_overlay  # noqa: F401
import v17.nba_prop_settlement_overlay as nba_overlay
import v17.prop_exact_route_settlement as settlement
from v17 import nba_official_source_rights as source_rights


@pytest.fixture(autouse=True)
def _fixture_source_rights(monkeypatch: pytest.MonkeyPatch) -> None:
    # Authorize only injected fake responses in this file.
    monkeypatch.setattr(source_rights, "nba_official_source_ready", lambda *purposes: True)
    monkeypatch.setattr(source_rights, "nba_official_source_url_allowed", lambda purpose, url: True)


class _FakeResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._payload


_OPPONENT_PLAYER: dict[str, Any] = {
    "personId": 1629029,
    "played": "1",
    "statistics": {"points": 31, "reboundsTotal": 8, "assists": 10},
}


def _boxscore(
    *,
    game_id: str = "0022600123",
    game_status: int = 3,
    players: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if players is None:
        players = [
            {
                "personId": 203999,
                "played": "1",
                "statistics": {"points": 28, "reboundsTotal": 12, "assists": 9},
            }
        ]
    return {
        "game": {
            "gameId": game_id,
            "gameStatus": game_status,
            "homeTeam": {"players": players},
            "awayTeam": {"players": [_OPPONENT_PLAYER]},
        }
    }


def _prediction(stat_type: str, *, line: float, direction: str = "MORE") -> dict[str, Any]:
    return {
        "prediction_id": f"pred-{stat_type.lower()}",
        "sport": "NBA",
        "stat_type": stat_type,
        "line": line,
        "direction": direction,
        "event_id": "NBA:0022600123",
        "event_start_time": "2026-11-30T01:00:00+00:00",
        "source_snapshot_id": "snap-1",
    }


def _snapshot(*, game_id: str = "0022600123", player_id: str = "203999") -> dict[str, Any]:
    return {
        "source_snapshot_id": "snap-1",
        "role_status": {"official_game_id": game_id, "player_id": player_id},
    }


@pytest.mark.parametrize(
    ("stat_type", "line", "expected_actual", "expected_hit", "is_composite"),
    [
        ("POINTS", 25.5, 28.0, True, False),
        ("REBOUNDS", 12.5, 12.0, False, False),
        ("ASSISTS", 8.5, 9.0, True, False),
        ("PRA", 48.5, 49.0, True, True),
        ("POINTS_REBOUNDS", 39.5, 40.0, True, True),
        ("POINTS_ASSISTS", 37.5, 37.0, False, True),
        ("REBOUNDS_ASSISTS", 20.5, 21.0, True, True),
    ],
)
def test_nba_scalar_and_composite_routes_settle_from_official_boxscore(
    stat_type: str,
    line: float,
    expected_actual: float,
    expected_hit: bool,
    is_composite: bool,
) -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    result = nba_overlay.settle_nba_scalar(
        _prediction(stat_type, line=line),
        _snapshot(),
        http_get=lambda url, **kw: _FakeResponse(_boxscore()),
        now=now,
    )
    assert result["status"] == "SETTLED"
    assert result["can_execute"] is False
    outcome = result["outcome"]
    assert outcome["actual_stat"] == expected_actual
    assert outcome["hit"] is expected_hit
    assert outcome["push"] is False
    assert outcome["void"] is False
    assert "boxscore_0022600123.json" in outcome["settlement_source"]
    if is_composite:
        assert result["composite_method"] == "EXACT_SAME_OFFICIAL_PLAYER_EVENT_ROW_SUM"
        assert "settlement_components" in result


def test_nba_inventory_keeps_threes_and_fantasy_fail_closed_and_preserves_other_sports() -> None:
    assert nba_overlay.NBA_SUPPORTED.issubset(settlement.SUPPORTED_SETTLEMENT_ROUTES)
    assert nfl_overlay.NFL_SUPPORTED.issubset(settlement.SUPPORTED_SETTLEMENT_ROUTES)
    assert settlement.MLB_SUPPORTED.issubset(settlement.SUPPORTED_SETTLEMENT_ROUTES)
    assert settlement.WNBA_SUPPORTED.issubset(settlement.SUPPORTED_SETTLEMENT_ROUTES)

    inventory = {
        (row["sport"], row["stat_type"]): row
        for row in settlement.build_settlement_inventory()
    }
    for key in nba_overlay.NBA_SUPPORTED:
        assert inventory[key]["status"] == settlement.SETTLEMENT_READY
        assert inventory[key]["official_source"] == nba_overlay.OFFICIAL_SOURCE
        assert inventory[key]["blocker"] is None
        assert inventory[key]["can_execute"] is False

    threes = inventory[("NBA", "THREE_POINTERS_MADE")]
    assert threes["status"] == settlement.EXACT_SETTLEMENT_ADAPTER_REQUIRED
    assert threes["blocker"] == "CERTIFIED_OFFICIAL_OUTCOME_ADAPTER_NOT_WIRED"

    fantasy = inventory[("NBA", "FANTASY_SCORE")]
    assert fantasy["status"] == settlement.FANTASY_COMPONENT_SETTLEMENT_REQUIRED
    assert fantasy["blocker"] == "EXACT_FANTASY_SCORING_PROFILE_COMPONENT_SETTLEMENT_REQUIRED"


def test_nba_settlement_fails_closed_on_non_final_missing_identity_dnp_and_ambiguous() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    non_final = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5),
        _snapshot(),
        http_get=lambda url, **kw: _FakeResponse(_boxscore(game_status=2)),
        now=now,
    )
    assert non_final["status"] == "NOT_FINAL"
    assert "outcome" not in non_final

    missing_id = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5),
        {"source_snapshot_id": "snap-1", "role_status": {}},
        http_get=lambda url, **kw: _FakeResponse(_boxscore()),
        now=now,
    )
    assert missing_id["status"] == "IDENTITY_UNRESOLVED"
    assert missing_id["blocker"] == "NBA_OFFICIAL_GAME_AND_PLAYER_ID_REQUIRED"

    mismatch = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5),
        _snapshot(game_id="0022600123"),
        http_get=lambda url, **kw: _FakeResponse(_boxscore(game_id="0022600999")),
        now=now,
    )
    assert mismatch["status"] == "OFFICIAL_EVENT_ID_MISMATCH"

    dnp_flag = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5),
        _snapshot(),
        http_get=lambda url, **kw: _FakeResponse(
            _boxscore(players=[{"personId": 203999, "played": "0", "statistics": {"points": 0}}])
        ),
        now=now,
    )
    assert dnp_flag["status"] == "SETTLED_VOID_DNP"
    assert dnp_flag["outcome"]["void"] is True
    assert dnp_flag["outcome"]["hit"] is None

    ambiguous = nba_overlay.settle_nba_scalar(
        _prediction("PRA", line=40.5),
        _snapshot(),
        http_get=lambda url, **kw: _FakeResponse(
            _boxscore(
                players=[
                    {"personId": 203999, "played": "1", "statistics": {"points": 20, "reboundsTotal": 5, "assists": 5}},
                    {"personId": 203999, "played": "1", "statistics": {"points": 20, "reboundsTotal": 5, "assists": 5}},
                ]
            )
        ),
        now=now,
    )
    assert ambiguous["status"] == "OFFICIAL_PLAYER_EVENT_IDENTITY_AMBIGUOUS"

    unsupported = nba_overlay.settle_nba_scalar(
        _prediction("THREE_POINTERS_MADE", line=2.5),
        _snapshot(),
        http_get=lambda url, **kw: _FakeResponse(_boxscore()),
        now=now,
    )
    assert unsupported["status"] == "MODEL_OR_IDENTITY_UNSUPPORTED"
    assert unsupported["blocker"] == "NBA_STAT_SETTLEMENT_UNSUPPORTED"


def test_nba_absent_player_on_complete_final_roster_holds() -> None:
    absent = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5),
        _snapshot(player_id="1111111"),
        http_get=lambda url, **kw: _FakeResponse(_boxscore()),
        now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
    )
    assert absent["status"] == "IDENTITY_UNRESOLVED"
    assert absent["blocker"] == "NBA_FINAL_BOXSCORE_PLAYER_MISSING"
    assert "outcome" not in absent


@pytest.mark.parametrize(
    "game_patch",
    [
        {"homeTeam": None, "awayTeam": None},
        {"awayTeam": None},
        {"awayTeam": {"players": []}},
        {"homeTeam": {"players": "not-a-list"}},
        {"awayTeam": {"players": [None, "x"]}},
    ],
)
def test_nba_incomplete_final_roster_holds_instead_of_voiding_as_dnp(game_patch: dict[str, Any]) -> None:
    payload = _boxscore()
    for side, value in game_patch.items():
        if value is None:
            payload["game"].pop(side, None)
        else:
            payload["game"][side] = value

    result = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5),
        _snapshot(player_id="1111111"),
        http_get=lambda url, **kw: _FakeResponse(payload),
        now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
    )
    assert result["status"] == "OFFICIAL_SOURCE_INVALID"
    assert result["blocker"] == "NBA_FINAL_BOXSCORE_ROSTER_INCOMPLETE"
    assert "outcome" not in result

_RIGHTS_BLOCKER = "NBA_OFFICIAL_SOURCE_RIGHTS_NOT_APPROVED"


def test_missing_exact_url_rights_do_not_call_http(monkeypatch: pytest.MonkeyPatch) -> None:
    checks = []
    calls = []

    def deny(purpose: str, url: str) -> bool:
        checks.append((purpose, url))
        return False

    monkeypatch.setattr(source_rights, "nba_official_source_url_allowed", deny)
    result = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5), _snapshot(),
        http_get=lambda *a, **kw: calls.append(a) or _FakeResponse(_boxscore()),
    )
    assert calls == []
    assert checks == [("FINAL_BOXSCORE", f"{nba_overlay.BOX_BASE}boxscore_0022600123.json")]
    assert result["blocker"] == _RIGHTS_BLOCKER
    assert "outcome" not in result


@pytest.mark.parametrize("runner", [
    nba_overlay.run_exact_route_settlement, nfl_overlay.run_exact_route_settlement,
])
def test_denied_nba_does_not_enter_cohort_or_use_other_sport_budget(monkeypatch, runner) -> None:
    monkeypatch.setattr(source_rights, "nba_official_source_ready", lambda *purposes: False)
    reads = []
    nba = _prediction("POINTS", line=25.5)
    nfl = {**nba, "sport": "NFL", "stat_type": "PASSING_YARDS", "prediction_id": "nfl-1"}

    def read(db, *, requested_routes, now):
        reads.append(requested_routes)
        return [x for x in [nba, nfl] if (x["sport"], x["stat_type"]) in requested_routes]

    monkeypatch.setattr(nba_overlay.scope_guard, "_eligible_forward_predictions", read)
    monkeypatch.setattr(settlement, "_existing_outcomes", lambda db, ids: set())
    monkeypatch.setattr(settlement, "_snapshots", lambda db, ids: {"snap-1": _snapshot()})
    monkeypatch.setattr(nfl_overlay, "settle_nfl_scalar", lambda *a, **kw: {"status": "NOT_FINAL"})
    monkeypatch.setattr(settlement, "settle_nfl_scalar", nfl_overlay.settle_nfl_scalar)
    calls = []
    writes = []
    monkeypatch.setattr(settlement, "_persist_outcome", lambda db, row: writes.append(row))
    kwargs = dict(db=object(), http_get=lambda *a, **kw: calls.append(a) or _FakeResponse(_boxscore()))
    blocked = runner(settlement.ExactRouteSettlementRequest(routes=["NBA:POINTS"]), **kwargs)
    assert reads == []
    assert writes == []
    assert blocked["route_dispositions"][0]["blocker"] == _RIGHTS_BLOCKER
    assert blocked["route_dispositions"][0]["official_source"] is None
    result = runner(
        settlement.ExactRouteSettlementRequest(routes=["NBA:POINTS", "NFL:PASSING_YARDS"], limit=1),
        **kwargs,
    )
    assert reads == [{("NFL", "PASSING_YARDS")}]
    assert [x["prediction_id"] for x in result["results"]] == ["nfl-1"]
    assert calls == []


@pytest.mark.parametrize("runner", [
    nba_overlay.run_exact_route_settlement, nfl_overlay.run_exact_route_settlement,
])
def test_nba_rights_revoked_during_fetch_prevent_outcome_persist(monkeypatch, runner) -> None:
    active = True
    writes = []
    calls = []
    monkeypatch.setattr(source_rights, "nba_official_source_ready", lambda *purposes: active)
    monkeypatch.setattr(source_rights, "nba_official_source_url_allowed", lambda purpose, url: active)
    monkeypatch.setattr(nba_overlay.scope_guard, "_eligible_forward_predictions",
                        lambda db, **kw: [_prediction("POINTS", line=25.5)])
    monkeypatch.setattr(settlement, "_existing_outcomes", lambda db, ids: set())
    monkeypatch.setattr(settlement, "_snapshots", lambda db, ids: {"snap-1": _snapshot()})
    monkeypatch.setattr(settlement, "_persist_outcome", lambda db, row: writes.append(row))

    def fetch(url, **kwargs):
        nonlocal active
        calls.append((url, kwargs["follow_redirects"]))
        active = False
        return _FakeResponse(_boxscore())

    result = runner(settlement.ExactRouteSettlementRequest(routes=["NBA:POINTS"]),
                    db=object(), http_get=fetch)
    assert len(calls) == 1
    assert calls[0][1] is False
    assert writes == []
    assert result["settled_or_voided"] == 0
    assert result["results"][0]["blocker"] == _RIGHTS_BLOCKER
    assert "outcome" not in result["results"][0]


def test_nba_boxscore_does_not_follow_or_accept_redirects() -> None:
    calls = []

    def fetch(url, **kwargs):
        calls.append(kwargs["follow_redirects"])
        return _FakeResponse(_boxscore(), status_code=302)

    result = nba_overlay.settle_nba_scalar(
        _prediction("POINTS", line=25.5), _snapshot(), http_get=fetch,
    )
    assert calls == [False]
    assert result["status"] == "OFFICIAL_SOURCE_UNAVAILABLE"
    assert "outcome" not in result


@pytest.mark.parametrize("flag", ["0", 0])
def test_explicit_player_dnp_flag_voids_both_encodings(flag):
    result = nba_overlay.settle_nba_scalar(
        _prediction("PRA", line=24.5), _snapshot(),
        http_get=lambda *a, **kw: _FakeResponse(
            _boxscore(players=[{"personId": 203999, "played": flag}])
        ),
        now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
    )
    assert result["status"] == "SETTLED_VOID_DNP"
    assert result["outcome"]["void"] is True
    assert result["outcome"]["hit"] is None
    assert result["outcome"]["push"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize("flag", [None, True, False, "", "unknown", "2", [], 1.0])
def test_missing_or_invalid_participation_never_grades_even_with_stats(flag):
    player = {"personId": 203999, "played": flag,
              "statistics": {"points": 28, "reboundsTotal": 12, "assists": 9}}
    result = nba_overlay.settle_nba_scalar(
        _prediction("PRA", line=24.5), _snapshot(),
        http_get=lambda *a, **kw: _FakeResponse(_boxscore(players=[player])),
    )
    assert result["blocker"] == "NBA_FINAL_BOXSCORE_PARTICIPATION_UNVERIFIED"
    assert "outcome" not in result
    assert result["can_execute"] is False


@pytest.mark.parametrize("stats", [{"points": 1}, {"reboundsTotal": 2}, {"assists": -1}, {"points": "bad"}])
def test_explicit_dnp_with_conflicting_statistics_holds(stats):
    player = {"personId": 203999, "played": "0", "statistics": stats}
    result = nba_overlay.settle_nba_scalar(
        _prediction("PRA", line=24.5), _snapshot(),
        http_get=lambda *a, **kw: _FakeResponse(_boxscore(players=[player])),
    )
    assert result["blocker"] == "NBA_FINAL_BOXSCORE_PARTICIPATION_CONFLICT"
    assert "outcome" not in result


@pytest.mark.parametrize(("direction", "line", "hit", "push"),
                         [("MORE", 48.5, True, False), ("LESS", 48.5, False, False),
                          ("MORE", 49, None, True), ("LESS", 49, None, True)])
def test_pra_exact_side_and_push_are_not_dnp(direction, line, hit, push):
    result = nba_overlay.settle_nba_scalar(
        _prediction("PRA", line=line, direction=direction), _snapshot(),
        http_get=lambda *a, **kw: _FakeResponse(_boxscore()),
    )
    assert result["status"] == "SETTLED"
    assert result["outcome"]["actual_stat"] == 49
    assert result["outcome"]["hit"] is hit
    assert result["outcome"]["push"] is push
    assert result["outcome"]["void"] is False
