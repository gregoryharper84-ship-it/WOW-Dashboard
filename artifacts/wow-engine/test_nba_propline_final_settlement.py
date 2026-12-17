import copy
import unittest
from v17 import nba_propline_final_settlement as adapter
from v17.nba_propline_final_settlement import evaluate
from datetime import datetime, timezone
from unittest.mock import patch
from types import SimpleNamespace

STAMP = "2026-12-12T00:40:00Z"
START = "2026-12-12T01:10:00Z"
AFTER = "2026-12-12T06:00:00Z"

def fixture():
    p = dict(prediction_id="synthetic-pred",source_snapshot_id="synthetic-snap",
             event_id="NBA:0000000001",event_start_time=START, sport="NBA",
             stat_type="PRA",player="Test Player",line=23.5,direction="MORE",
             model_timestamp="2026-12-12T00:45:00Z",locked_at="2026-12-12T00:46:00Z",
             evidence_source_kind="IMMUTABLE_PREGAME_SETTLED")
    s = dict(source_snapshot_id="synthetic-snap",event_id=p["event_id"],event_start_time=START,
             sport="NBA",stat_type="PRA",player=p["player"],line=p["line"],captured_at=STAMP,
             hydration_status="PASS",blockers=[],can_execute=False,
             role_status=dict(official_game_id="0000000001",player_id="123",propline_event_id="999",
                              team="AAA",opponent="BBB",official_game_start_utc=START,availability=dict(basis="CONFIRMED_STARTER",
                                athlete_id="123",event_id="0000000001",team="AAA",
                                source="PROPLINE_NBA_LINEUPS_V1",fresh=True,captured_at=STAMP)),
             opportunity_ledger=dict(quoted_offer=dict(provider="PROPLINE",propline_event_id="999",
                 market_key="player_points_rebounds_assists",line=23.5,book="testbook",market_last_update=STAMP,
                 over=dict(player_id="nba:123",price_american=-110),under=dict(player_id="nba:123",price_american=-110),
                 settlement="OFFICIAL_NBA_FULL_GAME_PTS_REB_AST_SUM",push_rule="EXACT_LINE_PUSH")))
    data=dict(id="999",sport_key="basketball_nba",status="final",home_team="Team A",away_team="Team B",
              commence_time=START,stats=[dict(player_id="nba:123",team_abbr="AAA",
                 stat_type=k,stat_value=v) for k,v in (("points",15),("rebounds",6),("assists",3),("minutes",32))])
    return p,s,data

class TestPRA(unittest.TestCase):
    def run_case(self, change=lambda p,s,d: None):
        p,s,d=fixture(); change(p,s,d); return evaluate(p,s,d,observed_at=AFTER)
    def check_hold(self, change):
        r=self.run_case(change);self.assertEqual(r["status"],"HOLD",r)
        self.assertNotIn("actual_stat",r);self.assertFalse(r["can_execute"])
    def test_more(self):
        r=self.run_case();self.assertEqual(r["status"],"RESEARCH_RESULT")
        self.assertEqual(r["actual_stat"],24);self.assertEqual(r["grade"],"WIN")
        self.assertEqual(r["signed_margin"],"0.5"); self.assertFalse(r["probability_publishable"])
    def test_less(self):
        r=self.run_case(lambda p,s,d:p.update(direction="LESS"));self.assertEqual(r["grade"],"LOSS");self.assertEqual(r["signed_margin"],"-0.5")
    def test_push(self):
        def change(p,s,d): p["line"]=s["line"]=s["opportunity_ledger"]["quoted_offer"]["line"]=24
        r=self.run_case(change);self.assertEqual(r["grade"],"PUSH")
    def test_wrong_event(self): self.check_hold(lambda p,s,d:d.update(id="998"))
    def test_wrong_sport(self): self.check_hold(lambda p,s,d:d.update(sport_key="basketball_wnba"))
    def test_nonfinal(self): self.check_hold(lambda p,s,d:d.update(status="in_progress"))
    def test_changed_start(self): self.check_hold(lambda p,s,d:d.update(commence_time="2026-12-12T01:15:00Z"))
    def test_missing_identity(self): self.check_hold(lambda p,s,d:s["role_status"].pop("propline_event_id"))
    def test_quote_id_conflict(self): self.check_hold(lambda p,s,d:s["opportunity_ledger"]["quoted_offer"].update(propline_event_id="998"))
    def test_wrong_team(self): self.check_hold(lambda p,s,d:d["stats"][0].update(team_abbr="BBB"))
    def test_missing_stat(self): self.check_hold(lambda p,s,d:d["stats"].pop(0))
    def test_duplicate(self): self.check_hold(lambda p,s,d:d["stats"].append(copy.deepcopy(d["stats"][0])))
    def test_bool(self): self.check_hold(lambda p,s,d:d["stats"][0].update(stat_value=True))
    def test_fraction_count(self): self.check_hold(lambda p,s,d:d["stats"][0].update(stat_value=15.5))
    def test_wrong_player_namespace(self): self.check_hold(lambda p,s,d:d["stats"][0].update(player_id="espn:123"))
    def test_missing_player(self): self.check_hold(lambda p,s,d:d.update(stats=[]))
    def test_zero_minutes(self): self.check_hold(lambda p,s,d:d["stats"][3].update(stat_value=0))
    def test_conflicting_sum(self): self.check_hold(lambda p,s,d:d["stats"].append(dict(player_id="nba:123",team_abbr="AAA",stat_type="points_rebounds_assists",stat_value=25)))
    def test_snapshot_post_start(self): self.check_hold(lambda p,s,d:s.update(captured_at=AFTER))
    def test_model_before_snapshot(self): self.check_hold(lambda p,s,d:p.update(model_timestamp="2026-12-12T00:30:00Z"))
    def test_wrong_line(self): self.check_hold(lambda p,s,d:s.update(line=24.5))
    def test_held_snapshot(self): self.check_hold(lambda p,s,d:s.update(blockers=["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]))
    def test_wrong_stat(self): self.check_hold(lambda p,s,d:p.update(stat_type="POINTS"))
    def test_missing_role(self): self.check_hold(lambda p,s,d:s.update(role_status=None))
    def test_wrong_market_rules(self): self.check_hold(lambda p,s,d:s["opportunity_ledger"]["quoted_offer"].update(push_rule="UNKNOWN"))
    def test_empty_observed_time(self):
        p,s,d=fixture();self.assertEqual(evaluate(p,s,d,observed_at=None)["status"],"HOLD")
    def test_observed_before_tip(self):
        p,s,d=fixture();self.assertEqual(evaluate(p,s,d,observed_at=STAMP)["status"],"HOLD")
    def test_malformed_payload(self): self.check_hold(lambda p,s,d:d.update(stats=[None]))
    def test_nonfinite_line(self): self.check_hold(lambda p,s,d:p.update(line=float("nan")))
    def test_wrong_availability(self): self.check_hold(lambda p,s,d:s["role_status"]["availability"].update(basis="PROBABLE_STARTER"))
    def test_wrong_prediction_marker(self): self.check_hold(lambda p,s,d:p.update(evidence_source_kind="OTHER"))
    def test_model_lock_inverted(self): self.check_hold(lambda p,s,d:p.update(locked_at=STAMP))

    def test_db_decimal_string_line(self):
        r=self.run_case(lambda p,s,d:(p.update(line="23.5"),s.update(line="23.5")))
        self.assertEqual(r["grade"],"WIN")
    def test_quote_after_capture(self):
        self.check_hold(lambda p,s,d:s["opportunity_ledger"]["quoted_offer"].update(market_last_update=AFTER))
    def test_quote_wrong_player(self):
        self.check_hold(lambda p,s,d:s["opportunity_ledger"]["quoted_offer"]["under"].update(player_id="nba:999"))
    def test_missing_quote_side(self):
        self.check_hold(lambda p,s,d:s["opportunity_ledger"]["quoted_offer"].pop("under"))
    def test_availability_after_capture(self):
        self.check_hold(lambda p,s,d:s["role_status"]["availability"].update(captured_at=AFTER))


class TestBatch(unittest.TestCase):
    now = datetime(2026, 12, 12, 6, tzinfo=timezone.utc)
    permit = adapter.FinalStatsPermit("synthetic-owner", "synthetic-sirt",
                    datetime(2026, 12, 1, tzinfo=timezone.utc), True, True, True, False)

    @staticmethod
    def settlement_result(**kw):
        return dict(settlement_source=kw["source"], actual_stat=kw["actual_stat"],
                    void=False, prediction_id=kw["prediction"]["prediction_id"])

    def test_default_deny_no_network_no_canonical_row(self):
        p,s,d=fixture()
        def unexpected(*a,**kw): self.fail("unapproved source fetched")
        batch=adapter.Batch(http_get=unexpected)
        self.assertFalse(adapter.ready())
        result=batch.grade(p,s,now=self.now,settlement_result=unexpected)
        self.assertEqual(result["blocker"],adapter.BLOCKER)
        self.assertFalse(adapter.outcome_allowed(s,dict(settlement_source=adapter.source_url(s),actual_stat=24,void=False)))

    def test_reviewed_gate_still_rejects_incomplete_permission(self):
        from dataclasses import replace
        for kwargs in (dict(sirt_receipt=""),dict(automated_fetch=False),dict(retention=False),
                       dict(derived_modeling=False),dict(republication=True)):
            with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",replace(self.permit,**kwargs)):
                self.assertFalse(adapter.ready())

    def test_same_event_one_request_exact_url_and_no_secret_in_source(self):
        p,s,d=fixture(); requests=[]
        def get(url,**kwargs):
            requests.append((url,kwargs))
            return SimpleNamespace(status_code=200,json=lambda:d)
        with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",self.permit), patch.dict("os.environ",{"PROPLINE_API_KEY":"synthetic-secret"}):
            batch=adapter.Batch(http_get=get)
            for direction in ("MORE","LESS"):
                p["direction"]=direction
                result=batch.grade(p,s,now=self.now,settlement_result=self.settlement_result)
                self.assertEqual(result["status"],"SETTLED",result)
                self.assertTrue(adapter.outcome_allowed(s,result["outcome"]))
                self.assertNotIn("synthetic-secret",str(result))
                self.assertFalse(result["can_execute"])
            self.assertEqual(len(requests),1)
            self.assertEqual(requests[0][0],adapter.BASE+"999/stats")
            self.assertFalse(requests[0][1]["follow_redirects"])
            self.assertEqual(requests[0][1]["headers"]["X-API-Key"],"synthetic-secret")

    def test_identity_invalid_before_network(self):
        p,s,d=fixture(); s["role_status"]["propline_event_id"]="../bad"
        def unexpected(*a,**kw): self.fail("bad identity fetched")
        with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",self.permit):
            r=adapter.Batch(http_get=unexpected).grade(p,s,now=self.now,settlement_result=unexpected)
            self.assertEqual(r["status"],"HOLD")

    def test_429_no_retry_or_second_event(self):
        p,s,d=fixture(); requests=[]
        def get(url,**kwargs):
            requests.append(url); return SimpleNamespace(status_code=429)
        with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",self.permit), patch.dict("os.environ",{"PROPLINE_API_KEY":"synthetic-secret"}):
            batch=adapter.Batch(http_get=get)
            for event in ("999","998","999"):
                s["role_status"]["propline_event_id"]=event
                s["opportunity_ledger"]["quoted_offer"]["propline_event_id"]=event
                r=batch.grade(p,s,now=self.now,settlement_result=self.settlement_result)
                self.assertEqual(r["status"],"HOLD")
            self.assertEqual(len(requests),1)

    def test_revocation_before_persist(self):
        p,s,d=fixture()
        with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",self.permit):
            outcome=dict(settlement_source=adapter.source_url(s),actual_stat=24,void=False)
            self.assertTrue(adapter.outcome_allowed(s,outcome))
        self.assertFalse(adapter.outcome_allowed(s,outcome))

    def test_exact_source_recheck_rejects_different_event_and_host(self):
        p,s,d=fixture()
        with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",self.permit):
            for bad in (adapter.BASE+"998/stats", "https://nba.com/stats", adapter.source_url(s)+"?apiKey=never"):
                self.assertFalse(adapter.outcome_allowed(s,dict(settlement_source=bad,actual_stat=24,void=False)))

    def test_two_event_batch_limit(self):
        p,s,d=fixture(); requests=[]
        def get(url,**kwargs):
            requests.append(url); event=url.split("/")[-2]
            return SimpleNamespace(status_code=200,json=lambda:dict(d,id=event))
        with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",self.permit), patch.dict("os.environ",{"PROPLINE_API_KEY":"synthetic-secret"}):
            batch=adapter.Batch(http_get=get)
            for event in ("999","998","997"):
                s["role_status"]["propline_event_id"]=event
                s["opportunity_ledger"]["quoted_offer"]["propline_event_id"]=event
                r=batch.grade(p,s,now=self.now,settlement_result=self.settlement_result)
                self.assertEqual(r["status"],"HOLD" if event=="997" else "SETTLED",r)
            self.assertEqual(len(requests),2)

    def test_redirect_never_accepted(self):
        p,s,d=fixture()
        with patch.object(adapter,"_REVIEWED_FINAL_STATS_PERMIT",self.permit), patch.dict("os.environ",{"PROPLINE_API_KEY":"synthetic-secret"}):
            batch=adapter.Batch(http_get=lambda *a,**kw:SimpleNamespace(status_code=302))
            self.assertEqual(batch.grade(p,s,now=self.now,settlement_result=self.settlement_result)["status"],"HOLD")


if __name__ == "__main__": unittest.main()
