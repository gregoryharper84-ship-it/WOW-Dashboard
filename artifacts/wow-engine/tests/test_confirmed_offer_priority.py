"""Offline regression for exact intake control flow. No real network, DB or scoring."""
import json
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from v17 import nba_propline_pra_offer_intake as intake

NOW = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
TIP = NOW + timedelta(minutes=40)
EVENT = "972058"
GAME_ID = "0022600373"

def player(name, ident, status):
    return {"player_name": name, "player_id": f"nba:{ident}", "status": status,
            "role": "starter", "since": (NOW-timedelta(minutes=1)).isoformat()}

def offer_sides(name, ident):
    return [{"name": side, "description": name, "player_id": f"nba:{ident}",
             "price": -110, "point": 22.5} for side in ("Over", "Under")]

class PriorityTests(unittest.TestCase):
    def capture(self, a_status="expected", b_status="confirmed", failed=(), duplicate=(),
                second_offer=True, conflict=False, now=NOW):
        a, b = player("A Expected", 123, a_status), player("Z Confirmed", 456, b_status)
        lineup = {"games":[{"event_id":EVENT, "source_game_id":GAME_ID,
            "game_date":intake._probe._eastern_date(TIP).isoformat(),
            "teams":[{"team_abbr":"DAL","home":True,"players":[a]},
                     {"team_abbr":"BKN","home":False,"players":[b]}]}]}
        outcomes = offer_sides("A Expected",123)
        if second_offer:
            outcomes += offer_sides("Z Confirmed",456)
        if conflict:
            outcomes[-1]["player_id"] = "nba:123"
        odds = {"id":EVENT,"commence_time":TIP.isoformat(),"bookmakers":[{"key":"book",
            "markets":[{"key":intake.MARKET_KEY,"last_update":(NOW-timedelta(minutes=1)).isoformat(),
                        "outcomes":outcomes}]}]}
        events = [{"id":EVENT,"commence_time":TIP.isoformat()}]
        receipt={"fetched_at":now.isoformat()}
        visited, frozen, transport=[],[],[]

        def json_fetch(url, params, key, fetch, clock, request_kind):
            transport.append(request_kind)
            if request_kind == "EVENTS": return events, receipt
            if request_kind == "ODDS": return odds, receipt
            if request_kind == "GAME_LOG":
                name="Z Confirmed" if "Z%20Confirmed" in url else "A Expected"
                visited.append(name)
                if name in failed: raise intake._Hold("GAME_LOG_TEST_FAILURE")
                return [{"name":name}], receipt
            raise AssertionError(request_kind)

        def freeze(db, **kw):
            name=kw["offer"]["player"]
            status=kw["player"]["status"]
            frozen.append(name)
            return {"status":"READBACK_VERIFIED","source_snapshot_id":name,
                "lineup_status":status,"availability_basis":intake._STARTER_STATUS_BASIS[status],
                "snapshot_blockers":[] if status in ("confirmed","official") else
                  ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]}

        def dedup(db, event_id, name, line, **kw): return name in duplicate
        def forbidden(*a, **kw): raise AssertionError("network call")
        schedule = {"leagueSchedule": {"gameDates": [{"games": [{
            "gameId": GAME_ID, "gameStatus": 1, "gameDateTimeUTC": TIP.isoformat(),
            "homeTeam": {"teamTricode": "DAL"}, "awayTeam": {"teamTricode": "BKN"},
        }]}]}}

        class Official:
            status_code = 200
            headers = {"Date": "Wed, 16 Dec 2026 23:00:00 GMT"}
            content = json.dumps(schedule).encode()
            def json(self): return schedule

        with patch.object(intake, "_get_json", side_effect=json_fetch), \
             patch.object(intake._probe, "_fetch_slate", return_value={"status":200,
                 "body":json.dumps(lineup).encode(),"fetched_at":now.isoformat()}), \
             patch.object(intake, "_already_frozen", side_effect=dedup), \
             patch.object(intake, "_recent_games", return_value=[1]*10), \
             patch.object(intake, "_freeze", side_effect=freeze):
            out=intake.capture_nba_pra_offer(object(), fetch=forbidden,
                official_http_get=lambda *a, **kw: Official(),
                environ={intake._probe.KEY_ENV:"test"},clock=lambda:now,log=lambda _:None)
        self.assertFalse(out["can_execute"])
        self.assertLessEqual(transport.count("ODDS"),intake.MAX_ODDS_CALLS)
        self.assertLessEqual(transport.count("GAME_LOG"),intake.MAX_GAME_LOG_CALLS)
        return out,visited,frozen

    def test_confirmed_offer_wins_over_earlier_expected(self):
        out,visited,frozen=self.capture()
        self.assertEqual(visited,["Z Confirmed"])
        self.assertEqual(frozen,["Z Confirmed"])
        self.assertEqual(out["capture"]["lineup_status"],"confirmed")
        self.assertEqual(out["capture"]["snapshot_blockers"],[])

    def test_no_confirmation_preserves_original_order_and_hold(self):
        out,visited,frozen=self.capture(b_status="expected")
        self.assertEqual(visited,["A Expected"])
        self.assertEqual(out["capture"]["snapshot_blockers"],["PLAYER_AVAILABILITY_RECHECK_REQUIRED"])

    def test_verified_official_label_does_not_elevate_handoff(self):
        out,visited,frozen=self.capture(b_status="official")
        self.assertEqual(visited,["A Expected"])

    def test_confirmed_history_failure_keeps_provisional_as_hold(self):
        out,visited,frozen=self.capture(failed=("Z Confirmed",))
        self.assertEqual(visited,["Z Confirmed","A Expected"])
        self.assertEqual(out["capture"]["snapshot_blockers"],["PLAYER_AVAILABILITY_RECHECK_REQUIRED"])

    def test_already_frozen_confirmed_is_not_refetched(self):
        out,visited,frozen=self.capture(duplicate=("Z Confirmed",))
        self.assertEqual(visited,["A Expected"])
        self.assertEqual(frozen,["A Expected"])

    def test_conflicting_identity_cannot_jump_queue(self):
        out,visited,frozen=self.capture(conflict=True)
        self.assertEqual(visited,["A Expected"])
        self.assertEqual(out["capture"]["snapshot_blockers"],["PLAYER_AVAILABILITY_RECHECK_REQUIRED"])

    def test_cutoff_is_unchanged(self):
        out,visited,frozen=self.capture(now=TIP-intake.MIN_LEAD)
        self.assertEqual(visited,[])
        self.assertEqual(frozen,[])
        self.assertEqual(out["status"],"NO_UPCOMING_NBA_EVENT")

if __name__=="__main__":unittest.main()
