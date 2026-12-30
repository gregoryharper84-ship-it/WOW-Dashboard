"""Execute the actual two runner bodies with isolated fake dependencies.

No database, credentials, network, or publishable outcome. This tests the
dispatch, snapshot extension, canonical settlement, and write-time gate.
"""
import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import httpx
from v17 import nba_propline_final_settlement as propline
from test_nba_propline_final_settlement import fixture
import test_nba_propline_final_settlement as fixture_module

HERE = Path(__file__).resolve().parent
ROUTE = ("NBA", "PRA")


def load_functions(filename, names, env):
    path = HERE / "v17" / filename
    parsed = ast.parse(path.read_text())
    nodes = [n for n in parsed.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == set(names)
    mod = ast.Module(body=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)] + nodes, type_ignores=[])
    ast.fix_missing_locations(mod)
    exec(compile(mod, str(path), "exec"), env)
    return env


class TestRunnerIntegration(TestCase):
    def run_route(self, *, nfl, approved, revoke=False):
        pred, snapshot, payload = fixture()
        # Only the canonical hydration read supplies the extra pregame fields.
        abbreviated = {k:v for k,v in snapshot.items()
                       if k not in ("captured_at","hydration_status","blockers","can_execute")}
        persisted, reads, requests = [], [], []
        now = datetime(2026,12,12,6,tzinfo=timezone.utc)

        class Query:
            def select(self, columns):
                reads.append(columns)
                return self
            def in_(self, column, ids):
                assert column == "source_snapshot_id" and ids == [snapshot["source_snapshot_id"]]
                return self

        db = SimpleNamespace(table=lambda name: Query())
        def eligible(db, *, requested_routes, now):
            return [pred] if ROUTE in requested_routes else []
        def canonical(**kw):
            if revoke:
                propline._REVIEWED_FINAL_STATS_PERMIT = None
            line=kw["prediction"]["line"]; actual=kw["actual_stat"]
            return dict(prediction_id=pred["prediction_id"],actual_stat=actual,hit=actual>line,
                        push=actual==line,void=False,settlement_source=kw["source"])
        def get(url, **kwargs):
            requests.append(url)
            return SimpleNamespace(status_code=200,json=lambda:payload)
        def unexpected(*args,**kwargs):
            self.fail("the direct NBA route must not be called")

        sut = SimpleNamespace(
            SUPPORTED_SETTLEMENT_ROUTES={ROUTE,("NBA","POINTS")},
            NBA_SUPPORTED={ROUTE,("NBA","POINTS")}, MLB_SUPPORTED=set(), WNBA_SUPPORTED=set(),
            NFL_SUPPORTED=set(), SETTLEMENT_READY="READY",
            _parse_routes=lambda routes:[ROUTE],
            _existing_outcomes=lambda db, ids:set(),
            _snapshots=lambda db, ids:{snapshot["source_snapshot_id"]:abbreviated},
            _chunks=lambda ids:[ids] if ids else [],
            _paginate=lambda boundary, build:(build(),[snapshot])[1],
            _settlement_result=canonical, _persist_outcome=lambda db,outcome:persisted.append(outcome),
            build_settlement_inventory=lambda:[], settle_nba_scalar=unexpected,
        )
        env=dict(datetime=datetime,timezone=timezone,httpx=httpx,propline=propline,
                 NBA_SUPPORTED=sut.NBA_SUPPORTED,settlement=sut,scope_guard=SimpleNamespace(
                     _eligible_predictions=eligible,settlement_scope=lambda rows:{}),
                 nba_final_boxscore_ready=lambda:False, _GAME_ID_RE=__import__("re").compile(r"[0-9]{10}"),
                 BOX_BASE="blocked://",_final_boxscore_url_allowed=lambda url:False,
                 NBA_SOURCE_UNAVAILABLE_BLOCKER="BLOCKED",OFFICIAL_SOURCE="DIRECT",
                 route_key=lambda sport,stat:(sport,stat),route_token=lambda *key:":".join(key))
        load_functions("nba_prop_settlement_overlay.py",
            ["nba_settlement_route_ready","propline_batch","hydrate_propline_snapshots",
             "settle_propline_pra","nba_final_boxscore_outcome_allowed",
             "nba_final_boxscore_source_hold","_route_status","run_exact_route_settlement"],env)
        sut._route_status=env["_route_status"]
        env["settle_nba_scalar"]=unexpected
        fn=env["run_exact_route_settlement"]
        if nfl:
            ne=dict(env,sys=SimpleNamespace(modules={"v17.nba_prop_settlement_overlay":SimpleNamespace(**env)}),
                    NFL_SUPPORTED=set(),_settleable_first=lambda rows,**kw:rows)
            fn=load_functions("nfl_prop_settlement_overlay.py",["run_exact_route_settlement"],ne)["run_exact_route_settlement"]
        with patch.object(propline,"_REVIEWED_FINAL_STATS_PERMIT",fixture_module.TestBatch.permit if approved else None), patch.dict("os.environ",{"PROPLINE_API_KEY":"synthetic-key"}):
            result=fn(SimpleNamespace(routes=["NBA:PRA"],limit=2),db=db,http_get=get,now=now)
        self.assertFalse(result["can_execute"])
        self.assertFalse(result["calibration_performed"])
        if not approved:
            self.assertEqual((reads,requests,persisted),([],[],[]))
            self.assertEqual(result["supported_settlement_routes_requested"],0)
        elif revoke:
            self.assertEqual(len(requests),1)
            self.assertEqual(persisted,[])
            self.assertEqual(result["settled_or_voided"],0)
        else:
            self.assertEqual(len(reads),1)
            self.assertEqual(requests,[propline.BASE+"999/stats"])
            self.assertEqual(len(persisted),1)
            self.assertEqual(persisted[0]["actual_stat"],24)
            self.assertEqual(result["settled_or_voided"],1)
            self.assertFalse(result["certification_performed"])

    def test_nba_runner_default_deny(self): self.run_route(nfl=False,approved=False)
    def test_combined_runner_default_deny(self): self.run_route(nfl=True,approved=False)
    def test_nba_runner_reviewed_dispatch(self): self.run_route(nfl=False,approved=True)
    def test_combined_runner_reviewed_dispatch(self): self.run_route(nfl=True,approved=True)
    def test_nba_runner_revocation(self): self.run_route(nfl=False,approved=True,revoke=True)
    def test_combined_runner_revocation(self): self.run_route(nfl=True,approved=True,revoke=True)
