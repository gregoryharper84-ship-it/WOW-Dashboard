"""NFL did-not-play void (owner decision 2026-12-07, #487, option b): void only on
positive not-active evidence in the official weekly roster; everything else holds."""
from __future__ import annotations

import pytest

import v17.nfl_prop_settlement_overlay as nfl_overlay
from v17.test_nfl_prop_exact_route_settlement import (
    NOW, _Response, _csv, _prediction, _scoreboard, _snapshot,
)

# Canonical game in the shared fixtures: 2026_04_ARI_SF (week 4; SF home, ARI away).
ROSTER_HEADER = "season,team,position,status,full_name,week,game_type\n"


def _roster(*rows):
    return ROSTER_HEADER + "".join(f"2026,{team},WR,{status},{name},{week},REG\n" for team, status, name, week in rows)


def _get(*, roster_text=None, roster_status=200, stats_player="Different Player", calls=None):
    def get(url, **_kwargs):
        if calls is not None:
            calls.append(url)
        if "scoreboard" in url:
            return _Response(payload=_scoreboard())
        if "weekly_rosters" in url:
            return _Response(text=roster_text or "", status_code=roster_status)
        return _Response(text=_csv(player=stats_player))
    return get


def _settle(get, stat="RECEIVING_YARDS"):
    return nfl_overlay.settle_nfl_scalar(_prediction(stat, line=0.5), _snapshot(), http_get=get, now=NOW)


@pytest.mark.parametrize("status", sorted(nfl_overlay.NFL_ROSTER_NOT_ACTIVE_STATUSES))
def test_not_active_roster_status_voids_as_dnp(status):
    out = _settle(_get(roster_text=_roster(("SF", status, "Test Player", 4), ("SF", "ACT", "Other Guy", 4))))
    assert out["status"] == "SETTLED_VOID_DNP" and out["roster_status"] == status
    outcome = out["outcome"]
    assert outcome["void"] is True and outcome["hit"] is None and outcome["actual_stat"] is None
    assert outcome["official_result"] == "VOID_PLAYER_DNP"
    assert "weekly_rosters" in outcome["settlement_source"] and f"status={status}" in outcome["settlement_source"]
    assert "#sha256=" in outcome["settlement_source"] and out["can_execute"] is False


@pytest.mark.parametrize("rows, blocker, roster_status", [
    ((("SF", "ACT", "Test Player", 4),), None, "ACT"),                     # active: may have played for 0
    ((("SF", "TRD", "Test Player", 4),), None, "TRD"),                     # trade code: not positive evidence
    ((("SF", "INA", "Test Player", 3),), "NFL_WEEKLY_ROSTER_PLAYER_ABSENT", None),     # other week
    ((("KC", "INA", "Test Player", 4),), "NFL_WEEKLY_ROSTER_PLAYER_ABSENT", None),     # team not in game
    ((("SF", "INA", "Someone Else", 4),), "NFL_WEEKLY_ROSTER_PLAYER_ABSENT", None),   # absent (could be a name mismatch)
    ((("SF", "INA", "Test Player", 4), ("ARI", "ACT", "Test Player", 4)),
     "NFL_WEEKLY_ROSTER_PLAYER_AMBIGUOUS", None),
])
def test_everything_without_positive_not_active_evidence_holds(rows, blocker, roster_status):
    out = _settle(_get(roster_text=_roster(*rows)))
    assert out["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING" and "outcome" not in out
    assert out.get("roster_blocker") == blocker and out.get("roster_status") == roster_status


@pytest.mark.parametrize("kwargs", [{"roster_status": 404}, {"roster_text": "garbage\n"}, {"roster_text": ROSTER_HEADER}])
def test_roster_source_failure_keeps_the_hold(kwargs):
    out = _settle(_get(**kwargs))
    assert out["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING"
    assert out["roster_blocker"] == "NFL_WEEKLY_ROSTER_SOURCE_UNAVAILABLE" and "outcome" not in out


def test_player_with_a_stat_row_settles_normally_and_skips_the_roster():
    calls = []
    out = _settle(_get(roster_text=_roster(("SF", "INA", "Test Player", 4)), stats_player="Test Player",
                       calls=calls))
    assert out["status"] == "SETTLED" and out["outcome"]["void"] is False
    assert not any("weekly_rosters" in url for url in calls)


def test_not_final_game_never_reaches_the_roster():
    calls = []

    def get(url, **_kw):
        calls.append(url)
        if "scoreboard" in url:
            return _Response(payload=_scoreboard(final=False))
        return _Response(text=_roster(("SF", "INA", "Test Player", 4)))
    out = nfl_overlay.settle_nfl_scalar(_prediction("RECEIVING_YARDS"), _snapshot(), http_get=get, now=NOW)
    assert out["status"] == "NOT_FINAL" and not any("weekly_rosters" in url for url in calls)


def test_name_key_matches_suffix_variants_the_same_way_as_stats():
    out = _settle(_get(roster_text=_roster(("SF", "INA", "Test Player Jr.", 4))))
    expected = ("SETTLED_VOID_DNP" if nfl_overlay.nfl_hydration._name_key("Test Player Jr.")
                == nfl_overlay.nfl_hydration._name_key("Test Player") else "OFFICIAL_PLAYER_STAT_ROW_MISSING")
    assert out["status"] == expected


def test_void_counts_as_settled_or_voided_in_the_batch(monkeypatch):
    import v17.prop_exact_route_settlement as settlement
    import v17.prop_exact_route_settlement_scope_guard as scope_guard

    prediction = {**_prediction("RECEIVING_YARDS", line=0.5), "source_snapshot_id": "snap-1"}
    written = []
    monkeypatch.setattr(scope_guard, "_eligible_forward_predictions", lambda db, **kw: [prediction])
    monkeypatch.setattr(settlement, "_existing_outcomes", lambda db, ids: set())
    monkeypatch.setattr(settlement, "_snapshots", lambda db, ids: {"snap-1": _snapshot()})
    monkeypatch.setattr(settlement, "_persist_outcome", lambda db, outcome: written.append(outcome))
    result = nfl_overlay.run_exact_route_settlement(
        settlement.ExactRouteSettlementRequest(routes=["NFL:RECEIVING_YARDS"], limit=5),
        db=object(), http_get=_get(roster_text=_roster(("SF", "INA", "Test Player", 4))), now=NOW)
    assert result["settled_or_voided"] == 1 and result["held"] == 0
    assert len(written) == 1 and written[0]["void"] is True


def _priority_row(name, **overrides):
    return {**_prediction("RECEIVING_YARDS"), "prediction_id": name,
            "player": name, **overrides}


def test_queue_prioritizes_stat_then_positive_dnp_without_reclassifying_holds():
    rows = [_priority_row("Active Player"), _priority_row("Unknown", event_id="401872947"),
            _priority_row("Ambiguous"), _priority_row("Absent"), _priority_row("Wrong Week"),
            _priority_row("Wrong Team"), _priority_row("Inactive"), _priority_row("Stat Player")]
    roster = _roster(("SF", "ACT", "Active Player", 4),
                     ("SF", "INA", "Ambiguous", 4), ("ARI", "ACT", "Ambiguous", 4),
                     ("SF", "INA", "Wrong Week", 3), ("KC", "INA", "Wrong Team", 4),
                     ("SF", "INA", "Inactive", 4))
    calls = []
    ordered = nfl_overlay._settleable_first(rows, http_get=_get(
        roster_text=roster, stats_player="Stat Player", calls=calls), now=NOW)
    assert [row["player"] for row in ordered] == [
        "Stat Player", "Inactive", "Unknown", "Active Player", "Ambiguous",
        "Absent", "Wrong Week", "Wrong Team"]
    assert sum("weekly_rosters" in url for url in calls) == 1


@pytest.mark.parametrize("roster_status", [404, 503])
def test_queue_roster_failure_is_bounded_and_preserves_existing_order(monkeypatch, roster_status):
    rows = [_priority_row("Active Player"), _priority_row("Inactive"),
            _priority_row("Unknown", event_id="401872947")]
    calls = []
    roster_loads = []
    original_loader = nfl_overlay._cached_weekly_roster

    def counted_loader(season, **kwargs):
        roster_loads.append(season)
        return original_loader(season, **kwargs)

    monkeypatch.setattr(nfl_overlay, "_cached_weekly_roster", counted_loader)
    ordered = nfl_overlay._settleable_first(rows, http_get=_get(
        roster_status=roster_status, calls=calls), now=NOW)
    assert [row["player"] for row in ordered] == ["Unknown", "Active Player", "Inactive"]
    assert roster_loads == [2026]
    assert nfl_overlay.nfl_hydration.HTTP_ATTEMPTS == 2
    assert sum("weekly_rosters" in url for url in calls) == 2


def test_queue_stat_only_never_fetches_roster():
    calls = []
    rows = [_priority_row("Stat Player")]
    assert nfl_overlay._settleable_first(rows, http_get=_get(
        stats_player="Stat Player", calls=calls), now=NOW) == rows
    assert not any("weekly_rosters" in url for url in calls)


def test_positive_dnp_no_longer_starved_by_earlier_holds(monkeypatch):
    import v17.prop_exact_route_settlement as settlement
    import v17.prop_exact_route_settlement_scope_guard as scope_guard

    rows = [_priority_row("Active Player"), _priority_row("Unknown", event_id="401872947"),
            _priority_row("Inactive")]
    snapshots = {}
    for row in rows:
        row["source_snapshot_id"] = row["prediction_id"]
        snap = _snapshot()
        snap["role_status"] = dict(snap["role_status"], player=row["player"])
        snapshots[row["prediction_id"]] = snap
    written = []
    monkeypatch.setattr(scope_guard, "_eligible_forward_predictions", lambda db, **kw: rows)
    monkeypatch.setattr(settlement, "_existing_outcomes", lambda db, ids: set())
    monkeypatch.setattr(settlement, "_snapshots", lambda db, ids: {i: snapshots[i] for i in ids})
    monkeypatch.setattr(settlement, "_persist_outcome", lambda db, outcome: written.append(outcome))
    result = nfl_overlay.run_exact_route_settlement(
        settlement.ExactRouteSettlementRequest(routes=["NFL:RECEIVING_YARDS"], limit=1),
        db=object(), http_get=_get(roster_text=_roster(
            ("SF", "ACT", "Active Player", 4), ("SF", "INA", "Inactive", 4))), now=NOW)
    assert result["pending_predictions_considered"] == 1
    assert result["settled_or_voided"] == 1 and result["held"] == 0
    assert result["results"][0]["prediction_id"] == "Inactive"
    assert len(written) == 1 and written[0]["void"] is True
    assert result["can_execute"] is False
