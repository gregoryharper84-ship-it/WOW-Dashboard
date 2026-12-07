from datetime import datetime, timedelta, timezone

import v17.wnba_composite_settlement_overlay  # noqa: F401 - production overlay order
import v17.nfl_prop_settlement_overlay as nfl_overlay
import v17.prop_exact_route_settlement as settlement


NOW = datetime(2026, 9, 28, 16, 0, tzinfo=timezone.utc)
EVENT_START = NOW - timedelta(hours=4)
ESPN_EVENT_ID = "401872948"
CANONICAL_GAME_ID = "2026_04_ARI_SF"


class _Response:
    def __init__(self, *, payload=None, text="", status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.content = text.encode("utf-8")
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def _scoreboard(*, final=True, home="SF", away="ARI"):
    return {
        "events": [
            {
                "id": ESPN_EVENT_ID,
                "status": {
                    "type": {
                        "completed": final,
                        "state": "post" if final else "in",
                    }
                },
                "competitions": [
                    {
                        "competitors": [
                            {"homeAway": "home", "team": {"abbreviation": home}},
                            {"homeAway": "away", "team": {"abbreviation": away}},
                        ]
                    }
                ],
            }
        ]
    }


def _csv(*, player="Test Player", game_id=CANONICAL_GAME_ID):
    return (
        "player_display_name,game_id,season,week,passing_yards,rushing_yards,"
        "receiving_yards,rushing_tds,receiving_tds,special_teams_tds\n"
        f"{player},{game_id},2026,4,287,12,64,1,1,0\n"
    )


def _snapshot():
    return {
        "role_status": {
            "player": "Test Player",
            "event_id": ESPN_EVENT_ID,
            "verified_canonical_event_id": CANONICAL_GAME_ID,
            "provider_season": 2026,
            "provider_week": 4,
            "provider_home_team": "SF",
            "provider_away_team": "ARI",
        }
    }


def _prediction(stat_type, *, line=100.5, direction="MORE"):
    return {
        "prediction_id": "00000000-0000-0000-0000-000000000001",
        "event_id": CANONICAL_GAME_ID,
        "event_start_time": EVENT_START.isoformat(),
        "player": "Test Player",
        "sport": "NFL",
        "stat_type": stat_type,
        "line": line,
        "direction": direction,
        "primary_failure_path": "TEST_FAILURE_PATH",
    }


def _get_factory(*, final=True, csv_text=None, calls=None, home="SF", away="ARI"):
    def get(url, **_kwargs):
        if calls is not None:
            calls.append(url)
        if "scoreboard" in url:
            return _Response(payload=_scoreboard(final=final, home=home, away=away))
        return _Response(text=csv_text if csv_text is not None else _csv())
    return get


def test_inventory_marks_only_fitted_nfl_routes_settlement_ready():
    rows = settlement.build_settlement_inventory()
    by_key = {(row["sport"], row["stat_type"]): row for row in rows}

    for key in nfl_overlay.NFL_SUPPORTED:
        row = by_key[key]
        assert row["status"] == settlement.SETTLEMENT_READY
        assert row["official_source"] == nfl_overlay.NFL_SETTLEMENT_SOURCE
        assert row["blocker"] is None
        assert row["can_execute"] is False

    if ("NFL", "COMPLETIONS") in by_key:
        unsupported = by_key[("NFL", "COMPLETIONS")]
        assert unsupported["status"] == settlement.EXACT_SETTLEMENT_ADAPTER_REQUIRED
        assert unsupported["blocker"] == "CERTIFIED_OFFICIAL_OUTCOME_ADAPTER_NOT_WIRED"


def test_nfl_exact_fitted_routes_extract_canonical_postgame_stats():
    cases = {
        "PASSING_YARDS": (287.0, 250.5),
        "RUSHING_YARDS": (12.0, 10.5),
        "RECEIVING_YARDS": (64.0, 60.5),
        "ANYTIME_TD": (1.0, 0.5),
    }
    for stat_type, (expected, line) in cases.items():
        result = nfl_overlay.settle_nfl_scalar(
            _prediction(stat_type, line=line),
            _snapshot(),
            http_get=_get_factory(),
            now=NOW,
        )
        assert result["status"] == "SETTLED"
        assert result["outcome"]["actual_stat"] == expected
        assert result["outcome"]["official_result"] == "HIT"
        assert result["outcome"]["void"] is False
        assert result["can_execute"] is False
        assert "sha256=" in result["outcome"]["settlement_source"]
        assert f"game_id={CANONICAL_GAME_ID}" in result["outcome"]["settlement_source"]

    td = nfl_overlay.settle_nfl_scalar(
        _prediction("ANYTIME_TD", line=0.5),
        _snapshot(),
        http_get=_get_factory(),
        now=NOW,
    )
    assert td["settlement_components"] == {
        "rushing_tds": 1.0,
        "receiving_tds": 1.0,
        "special_teams_tds": 0.0,
    }
    assert td["outcome"]["actual_stat"] == 1.0
    assert td["touchdown_settlement_method"] == (
        "BERNOULLI_ANY_TOUCHDOWN_FROM_CANONICAL_TD_COMPONENTS"
    )


def test_nfl_does_not_settle_until_exact_espn_event_is_final():
    calls = []
    result = nfl_overlay.settle_nfl_scalar(
        _prediction("PASSING_YARDS"),
        _snapshot(),
        http_get=_get_factory(final=False, calls=calls),
        now=NOW,
    )
    assert result["status"] == "NOT_FINAL"
    assert "outcome" not in result
    assert all("stats_player_week" not in url for url in calls)
    assert result["can_execute"] is False


def test_nfl_event_id_cannot_cross_grade_different_teams():
    result = nfl_overlay.settle_nfl_scalar(
        _prediction("PASSING_YARDS"),
        _snapshot(),
        http_get=_get_factory(home="TB", away="MIN"),
        now=NOW,
    )
    assert result["status"] == "OFFICIAL_EVENT_ID_MISMATCH"
    assert result["blocker"] == "NFL_PROVIDER_EVENT_TEAM_IDENTITY_CONFLICT"
    assert result["expected_sides"] == {"home": "SF", "away": "ARI"}
    assert result["observed_sides"] == {"home": "TB", "away": "MIN"}
    assert "outcome" not in result
    assert result["can_execute"] is False


def test_nfl_missing_canonical_game_row_holds_instead_of_inventing_result():
    result = nfl_overlay.settle_nfl_scalar(
        _prediction("PASSING_YARDS"),
        _snapshot(),
        http_get=_get_factory(csv_text=_csv(game_id="2026_04_OTHER_GAME")),
        now=NOW,
    )
    assert result["status"] == "OFFICIAL_STAT_SOURCE_NOT_YET_UPDATED"
    assert result["blocker"] == "NFL_CANONICAL_GAME_ROW_MISSING"
    assert "outcome" not in result
    assert result["can_execute"] is False


def test_nfl_missing_player_row_holds_instead_of_zero_or_dnp_void():
    result = nfl_overlay.settle_nfl_scalar(
        _prediction("RECEIVING_YARDS", line=0.5),
        _snapshot(),
        http_get=_get_factory(csv_text=_csv(player="Different Player")),
        now=NOW,
    )
    assert result["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING"
    assert result["blocker"] == "NFL_CANONICAL_PLAYER_GAME_ROW_REQUIRED"
    assert "outcome" not in result
    assert result["can_execute"] is False


def test_overlay_preserves_governance_flags_and_support_registration():
    assert nfl_overlay.NFL_SUPPORTED.issubset(settlement.SUPPORTED_SETTLEMENT_ROUTES)
    assert settlement.settle_nfl_scalar is nfl_overlay.settle_nfl_scalar
    assert settlement.run_exact_route_settlement is nfl_overlay.run_exact_route_settlement


def test_rows_that_cannot_settle_do_not_starve_the_bounded_batch(monkeypatch):
    # Production 12-04 (#487): rows whose player has no official stat row for
    # a final game stay held forever. Ordered only by kickoff, they refilled
    # every 20-row batch and starved every later settleable row and game.
    absent = [
        dict(_prediction("RECEIVING_YARDS"), prediction_id=f"absent-{i}", player=f"Inactive Player {i}")
        for i in range(3)
    ]
    present = dict(_prediction("RECEIVING_YARDS"), prediction_id="present-1")
    rows = absent + [present]
    snapshots = {}
    for row in rows:
        snap = _snapshot()
        snap["role_status"] = dict(snap["role_status"], player=row["player"])
        snapshots[row["prediction_id"]] = snap
        row["source_snapshot_id"] = row["prediction_id"]
    persisted = []
    monkeypatch.setattr(nfl_overlay.scope_guard, "_eligible_forward_predictions",
                        lambda *_a, **_k: [dict(r) for r in rows])
    monkeypatch.setattr(settlement, "_existing_outcomes", lambda *_a, **_k: set())
    monkeypatch.setattr(settlement, "_snapshots", lambda _db, ids: {i: snapshots[i] for i in ids})
    monkeypatch.setattr(settlement, "_persist_outcome", lambda _db, outcome: persisted.append(outcome))

    out = nfl_overlay.run_exact_route_settlement(
        settlement.ExactRouteSettlementRequest(routes=["NFL:RECEIVING_YARDS"], limit=1),
        db=object(), http_get=_get_factory(), now=NOW,
    )

    assert out["pending_predictions_considered"] == 1
    assert out["settled_or_voided"] == 1
    assert [r["prediction_id"] for r in out["results"]] == ["present-1"]
    assert len(persisted) == 1 and persisted[0]["prediction_id"] == "present-1"
    assert out["can_execute"] is False


def test_queue_order_falls_back_when_official_stats_are_unavailable(monkeypatch):
    rows = [dict(_prediction("RECEIVING_YARDS"), prediction_id=f"row-{i}") for i in range(3)]

    def failing_get(url, **_kwargs):
        raise RuntimeError("source down")

    ordered = nfl_overlay._settleable_first(rows, http_get=failing_get, now=NOW)
    assert [r["prediction_id"] for r in ordered] == ["row-0", "row-1", "row-2"]


def test_non_canonical_event_id_does_not_disable_queue_order():
    # Production 12-04 04:45 UTC: an eligible row with an ESPN event id
    # ("401872947") made the season token "4018"; that download failed and
    # the whole batch fell back to kickoff order (held 20, settled 0).
    junk = [
        dict(_prediction("RECEIVING_YARDS"), prediction_id="espn-id", event_id="401872947", player="X"),
        dict(_prediction("RECEIVING_YARDS"), prediction_id="probe", event_id="SYNTHETIC-NFL-PROBE", player="Y"),
        dict(_prediction("RECEIVING_YARDS"), prediction_id="absent", player="Inactive Player"),
    ]
    present = dict(_prediction("RECEIVING_YARDS"), prediction_id="present")
    seasons_fetched = []

    def get(url, **_kwargs):
        if "stats_player_week_" in url:
            seasons_fetched.append(url.rsplit("_", 1)[-1])
            if not url.endswith("_2026.csv"):
                raise RuntimeError("404")
        return _get_factory()(url)

    ordered = nfl_overlay._settleable_first(junk + [present], http_get=get, now=NOW)
    assert ordered[0]["prediction_id"] == "present"
    assert ordered[-1]["prediction_id"] == "absent"
    assert seasons_fetched == ["2026.csv"]


# --- #487 option b (owner decision 12-07): void a missing player row only on
# positive not-active evidence from the official nflverse weekly roster.

def _roster(*rows):
    header = "season,team,position,status,full_name,week,game_type,gsis_id\n"
    body = "".join(
        f"2026,{team},WR,{status},{name},{week},REG,00-{i:07d}\n"
        for i, (name, team, status, week) in enumerate(rows)
    )
    return header + body


def _get_with_roster(roster_text, *, calls=None, stats_player="Different Player", roster_status=200):
    base = _get_factory(csv_text=_csv(player=stats_player), calls=calls)

    def get(url, **kwargs):
        if "roster_weekly_" in url:
            if calls is not None:
                calls.append(url)
            if roster_status != 200:
                return _Response(text="", status_code=roster_status)
            return _Response(text=roster_text)
        return base(url, **kwargs)
    return get


def _settle(get, stat_type="RECEIVING_YARDS", line=0.5):
    return nfl_overlay.settle_nfl_scalar(
        _prediction(stat_type, line=line), _snapshot(), http_get=get, now=NOW
    )


def test_not_active_roster_status_voids_missing_player_row_as_dnp():
    for status in ("INA", "RES", "DEV", "CUT"):
        result = _settle(_get_with_roster(_roster(("Test Player", "SF", status, 4))))
        assert result["status"] == "SETTLED_VOID_DNP", status
        outcome = result["outcome"]
        assert outcome["void"] is True
        assert outcome["hit"] is None and outcome["actual_stat"] is None
        assert outcome["push"] is False
        assert outcome["official_result"] == "VOID_PLAYER_DNP"
        assert outcome["failure_category"] == "PLAYER_DNP"
        source = outcome["settlement_source"]
        assert f"game_id={CANONICAL_GAME_ID}" in source
        assert "roster_weekly_2026.csv#sha256=" in source
        assert f"week=4;team=SF;status={status}" in source
        assert result["roster_status"] == status
        assert result["can_execute"] is False


def test_active_or_unknown_roster_status_keeps_the_hold():
    # An active player with no stat row may have played and recorded zero.
    for status in ("ACT", "SUS", "PUP", ""):
        result = _settle(_get_with_roster(_roster(("Test Player", "ARI", status, 4))))
        assert result["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING", status
        assert result["blocker"] == "NFL_CANONICAL_PLAYER_GAME_ROW_REQUIRED"
        assert result["roster_check"] == "NOT_PROVEN_INACTIVE"
        assert result["roster_status"] == (status or "BLANK")
        assert "outcome" not in result
        assert result["can_execute"] is False


def test_roster_row_must_be_same_week_and_a_game_team():
    cases = {
        "other team": _roster(("Test Player", "KC", "INA", 4)),
        "other week": _roster(("Test Player", "SF", "INA", 5)),
        "other player": _roster(("Someone Else", "SF", "INA", 4)),
    }
    for label, roster in cases.items():
        result = _settle(_get_with_roster(roster))
        assert result["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING", label
        assert result["roster_check"] == "NOT_ON_GAME_TEAM_ROSTER", label
        assert "outcome" not in result


def test_ambiguous_roster_identity_keeps_the_hold():
    roster = _roster(("Test Player", "SF", "INA", 4), ("Test Player", "ARI", "ACT", 4))
    result = _settle(_get_with_roster(roster))
    assert result["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING"
    assert result["roster_check"] == "ROSTER_IDENTITY_AMBIGUOUS"
    assert result["roster_match_n"] == 2
    assert "outcome" not in result


def test_unreadable_roster_keeps_the_hold():
    result = _settle(_get_with_roster("", roster_status=503))
    assert result["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING"
    assert result["roster_check"] == "ROSTER_SOURCE_UNAVAILABLE"
    assert "outcome" not in result
    assert result["can_execute"] is False


def test_stat_row_settles_and_roster_is_never_consulted():
    # A not-active roster row can never override an official stat row.
    calls = []
    get = _get_with_roster(_roster(("Test Player", "SF", "INA", 4)), calls=calls, stats_player="Test Player")
    result = _settle(get, line=60.5)
    assert result["status"] == "SETTLED"
    assert result["outcome"]["actual_stat"] == 64.0
    assert result["outcome"]["void"] is False
    assert not any("roster_weekly_" in url for url in calls)


def test_roster_check_runs_only_after_final_and_game_rows_exist():
    calls = []
    get = _get_with_roster(_roster(("Test Player", "SF", "INA", 4)), calls=calls)
    not_final = nfl_overlay.settle_nfl_scalar(
        _prediction("RECEIVING_YARDS"), _snapshot(),
        http_get=lambda url, **kw: (_Response(payload=_scoreboard(final=False)) if "scoreboard" in url else get(url, **kw)),
        now=NOW,
    )
    assert not_final["status"] == "NOT_FINAL"
    missing_game = nfl_overlay.settle_nfl_scalar(
        _prediction("RECEIVING_YARDS"), _snapshot(),
        http_get=lambda url, **kw: (_Response(text=_csv(game_id="2026_04_OTHER_GAME")) if "stats_player_week_" in url else get(url, **kw)),
        now=NOW,
    )
    assert missing_game["status"] == "OFFICIAL_STAT_SOURCE_NOT_YET_UPDATED"
    assert not any("roster_weekly_" in url for url in calls)


def test_batch_persists_not_active_void_and_keeps_active_hold(monkeypatch):
    rows = [
        dict(_prediction("RECEIVING_YARDS"), prediction_id="inactive", player="Inactive Player"),
        dict(_prediction("RECEIVING_YARDS"), prediction_id="active", player="Active Backup"),
    ]
    snapshots = {}
    for row in rows:
        snap = _snapshot()
        snap["role_status"] = dict(snap["role_status"], player=row["player"])
        snapshots[row["prediction_id"]] = snap
        row["source_snapshot_id"] = row["prediction_id"]
    persisted = []
    monkeypatch.setattr(nfl_overlay.scope_guard, "_eligible_forward_predictions",
                        lambda *_a, **_k: [dict(r) for r in rows])
    monkeypatch.setattr(settlement, "_existing_outcomes", lambda *_a, **_k: set())
    monkeypatch.setattr(settlement, "_snapshots", lambda _db, ids: {i: snapshots[i] for i in ids})
    monkeypatch.setattr(settlement, "_persist_outcome", lambda _db, outcome: persisted.append(outcome))
    roster = _roster(("Inactive Player", "SF", "INA", 4), ("Active Backup", "ARI", "ACT", 4))

    out = nfl_overlay.run_exact_route_settlement(
        settlement.ExactRouteSettlementRequest(routes=["NFL:RECEIVING_YARDS"], limit=10),
        db=object(), http_get=_get_with_roster(roster), now=NOW,
    )

    by_id = {r["prediction_id"]: r for r in out["results"]}
    assert by_id["inactive"]["status"] == "SETTLED_VOID_DNP"
    assert by_id["active"]["status"] == "OFFICIAL_PLAYER_STAT_ROW_MISSING"
    assert out["settled_or_voided"] == 1 and out["held"] == 1
    assert [o["prediction_id"] for o in persisted] == ["inactive"]
    assert persisted[0]["void"] is True
    assert out["can_execute"] is False


def test_roster_lookup_rejects_non_canonical_or_cross_season_game_ids():
    get = _get_with_roster(_roster(("Test Player", "SF", "INA", 4)))
    for game_id in ("2025_04_ARI_SF", "401872947", "SYNTHETIC-NFL-PROBE"):
        check = nfl_overlay._roster_not_active(
            canonical_game_id=game_id, season=2026, player_name="Test Player", http_get=get, now=NOW,
        )
        assert check == {"roster_check": "GAME_ID_NOT_CANONICAL"}, game_id
