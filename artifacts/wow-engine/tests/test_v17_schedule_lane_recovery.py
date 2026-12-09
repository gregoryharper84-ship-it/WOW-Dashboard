"""Off-GitHub replay of missed hourly product-lane slots (#2744 cron)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from v17 import engineering_dispatch_slot_recovery as dispatcher
from v17 import schedule_lane_recovery as lanes

ROOT = Path(__file__).resolve().parents[3]
PROP = "wow-v17-production-source-heavy-prop-evidence"
LIFECYCLE, MLB, NFL = ("wow-v17-priority-prop-lifecycle.yml", "wow-v17-mlb-prop-forward-evidence.yml",
                       "wow-v17-nfl-prop-forward-evidence.yml")
TEAM, CLOSURE = "wow-v17-team-event-recoverable-refresh.yml", "wow-v17-terminal-closure-controller.yml"
NBA_DAILY = "wow-v17-basketball-model-maintenance.yml"
NHL_DAILY = "wow-v17-nhl-model-maintenance.yml"
NOW = datetime(2026, 11, 20, 4, 45, tzinfo=timezone.utc)  # :07 and :17 slots due; :23 waiting; :37 too close


def _run(at, status="completed", event="schedule"):
    return {"created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": status, "event": event}


class FakeLanes:
    def __init__(self, runs=None, states=None, fail=None, dispatch_status=204):
        self.runs = runs or {}
        self.states = states or {}
        self.fail = fail or set()
        self.dispatch_status = dispatch_status
        self.calls = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        wf = path.split("/actions/workflows/")[1].split("/")[0]
        if wf in self.fail:
            raise OSError("down")
        if method == "GET" and path.endswith(wf):
            return 200, {"state": self.states.get(wf, "active")}
        if method == "GET" and "/runs?branch=main&per_page=30" in path:
            return 200, {"workflow_runs": self.runs.get(wf, [])}
        if method == "POST" and path.endswith("/dispatches"):
            return self.dispatch_status, None
        raise AssertionError((method, path))

    def dispatched(self):
        return [c[1].split("/actions/workflows/")[1].split("/")[0] for c in self.calls if c[0] == "POST"]


def _by_wf(results):
    return {r["workflow"]: r for r in results}


def test_missed_slots_dispatch_due_lanes_only():
    gh = FakeLanes(runs={w: [_run(NOW - timedelta(hours=3))] for w, _, _ in lanes.LANE_TARGETS})
    out = _by_wf(lanes.recover("t", now=NOW, http=gh))
    assert sorted(gh.dispatched()) == sorted([LIFECYCLE, TEAM, CLOSURE])
    assert out[MLB]["reason"] == "WAITING_FOR_NATIVE_SCHEDULE"  # 04:23 slot, 22 min old
    assert out[NFL]["reason"] == "WAITING_FOR_NATIVE_SCHEDULE"  # 04:37 slot, 8 min old
    assert all(r["can_execute"] is False for r in out.values())
    # No inputs are ever passed; only main.
    assert all(c[2] == {"ref": "main"} for c in gh.calls if c[0] == "POST")


def test_one_dispatch_per_shared_concurrency_group_per_tick():
    now = NOW.replace(minute=50)  # :07 (43 min) and :23 (27 min) both due
    gh = FakeLanes()
    out = _by_wf(lanes.recover("t", now=now, http=gh))
    assert [w for w in gh.dispatched() if w in (LIFECYCLE, MLB, NFL)] == [LIFECYCLE]
    assert out[MLB]["status"] == "GROUP_DISPATCHED_THIS_TICK"


@pytest.mark.parametrize("status", sorted(dispatcher.ACTIVE_STATUSES))
def test_busy_group_is_never_displaced(status):
    gh = FakeLanes(runs={NFL: [_run(NOW - timedelta(minutes=5), status=status)]})
    out = _by_wf(lanes.recover("t", now=NOW, http=gh))
    assert LIFECYCLE not in gh.dispatched()
    assert {out[w]["status"] for w in (LIFECYCLE, MLB, NFL)} == {"LANE_GROUP_BUSY"}
    assert TEAM in gh.dispatched()  # other groups unaffected


def test_run_since_slot_serves_it_and_run_before_does_not():
    slot = lanes.lane_slot(NOW, 17)
    gh = FakeLanes(runs={TEAM: [_run(slot + timedelta(minutes=1))], CLOSURE: [_run(slot - timedelta(minutes=1))]})
    out = _by_wf(lanes.recover("t", now=NOW, http=gh))
    assert out[TEAM]["reason"] == "SLOT_ALREADY_SERVED"
    assert out[CLOSURE]["status"] == "DISPATCHED"


@pytest.mark.parametrize("state", ["disabled_manually", "disabled_inactivity"])
def test_inactive_lane_stays_stopped(state):
    gh = FakeLanes(states={TEAM: state})
    out = _by_wf(lanes.recover("t", now=NOW, http=gh))
    assert out[TEAM]["status"] == "LANE_NOT_ACTIVE" and TEAM not in gh.dispatched()


def test_unreadable_member_fails_its_group_closed():
    gh = FakeLanes(fail={MLB})
    out = _by_wf(lanes.recover("t", now=NOW, http=gh))
    assert out[MLB]["status"] == "GITHUB_UNAVAILABLE"
    assert out[LIFECYCLE]["status"] == "LANE_GROUP_EVIDENCE_INCOMPLETE"
    assert LIFECYCLE not in gh.dispatched() and TEAM in gh.dispatched()


def test_malformed_runs_fail_closed():
    gh = FakeLanes(runs={TEAM: [{"status": "completed"}]})
    out = _by_wf(lanes.recover("t", now=NOW, http=gh))
    assert out[TEAM]["status"] == "GITHUB_EVIDENCE_INVALID" and TEAM not in gh.dispatched()


def test_rejected_dispatch_is_reported():
    out = _by_wf(lanes.recover("t", now=NOW, http=FakeLanes(dispatch_status=422)))
    assert out[TEAM]["status"] == "DISPATCH_REJECTED" and out[TEAM]["http_status"] == 422


def test_daily_nba_maintenance_recovers_one_missed_slot_without_duplicate_dispatch():
    now = datetime(2026, 11, 23, 13, 30, tzinfo=timezone.utc)
    native = lanes.daily_slot(now, 13, 5)
    assert native == now.replace(minute=5)
    gh = FakeLanes(runs={NBA_DAILY: [_run(native - timedelta(days=1))]})
    result = _by_wf(lanes.recover("t", now=now, http=gh))[NBA_DAILY]
    assert result["status"] == "DISPATCHED"
    assert result["slot"] == native.isoformat()
    assert result["can_execute"] is False
    assert NBA_DAILY in gh.dispatched()
    assert [body for method, path, body in gh.calls if method == "POST" and NBA_DAILY in path] == [{"ref": "main"}]

    already_ran = FakeLanes(runs={NBA_DAILY: [_run(native + timedelta(minutes=2))]})
    result = _by_wf(lanes.recover("t", now=now, http=already_ran))[NBA_DAILY]
    assert result["status"] == "SLOT_NOT_DUE" and result["reason"] == "SLOT_ALREADY_SERVED"
    assert NBA_DAILY not in already_ran.dispatched()


def test_verification_only_push_never_satisfies_daily_maintenance_slot():
    now = datetime(2026, 11, 23, 13, 30, tzinfo=timezone.utc)
    push_only = FakeLanes(runs={NBA_DAILY: [_run(now - timedelta(minutes=2), event="push")]})
    outcome = _by_wf(lanes.recover("t", now=now, http=push_only))[NBA_DAILY]
    assert outcome["status"] == "DISPATCHED" and NBA_DAILY in push_only.dispatched()
    # An active verification-only run still occupies the workflow's live group.
    active_push = FakeLanes(runs={NBA_DAILY: [_run(now - timedelta(minutes=2), "in_progress", "push")]})
    outcome = _by_wf(lanes.recover("t", now=now, http=active_push))[NBA_DAILY]
    assert outcome["status"] == "LANE_GROUP_BUSY" and NBA_DAILY not in active_push.dispatched()
    # Do not dispatch on an API response that cannot identify the run's trigger.
    unknown = FakeLanes(runs={NBA_DAILY: [{"created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "completed"}]})
    outcome = _by_wf(lanes.recover("t", now=now, http=unknown))[NBA_DAILY]
    assert outcome["status"] == "GITHUB_EVIDENCE_INVALID" and NBA_DAILY not in unknown.dispatched()


def test_daily_nba_owner_stop_busy_and_deadline_fail_closed():
    now = datetime(2026, 11, 23, 13, 45, tzinfo=timezone.utc)
    inactive = FakeLanes(states={NBA_DAILY: "disabled_manually"})
    assert _by_wf(lanes.recover("t", now=now, http=inactive))[NBA_DAILY]["status"] == "LANE_NOT_ACTIVE"
    assert NBA_DAILY not in inactive.dispatched()
    busy = FakeLanes(runs={NBA_DAILY: [_run(now - timedelta(minutes=5), status="in_progress")]})
    assert _by_wf(lanes.recover("t", now=now, http=busy))[NBA_DAILY]["status"] == "LANE_GROUP_BUSY"
    assert NBA_DAILY not in busy.dispatched()
    expired = FakeLanes()
    late = now.replace(minute=55)
    assert _by_wf(lanes.recover("t", now=late, http=expired))[NBA_DAILY]["reason"] == "NEXT_NATIVE_SLOT_TOO_CLOSE"
    assert NBA_DAILY not in expired.dispatched()


def test_daily_slots_match_native_cron_and_existing_tick_windows():
    assert {w for w, _, _, _ in lanes.DAILY_TARGETS} == {NBA_DAILY, NHL_DAILY}
    render = yaml.safe_load((ROOT / "render.yaml").read_text())
    cron = [s for s in render["services"] if s.get("name") == "wow-v17-dispatcher-slot-recovery"]
    assert [s["schedule"] for s in cron] == ["*/15 * * * *"]
    for workflow, hour, minute, group in lanes.DAILY_TARGETS:
        wf = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
        on = wf[True]
        crons = [c["cron"] for c in on["schedule"]]
        assert f"{minute} {hour} * * *" in crons, workflow
        if workflow == NBA_DAILY:
            assert crons == [f"{minute} {hour} * * *"]
        assert "workflow_dispatch" in on, workflow
        inputs = (on["workflow_dispatch"] or {}).get("inputs") or {}
        assert not [k for k, v in inputs.items() if (v or {}).get("required") in (True, "true")], workflow
        assert wf["concurrency"]["group"].startswith(group + "-"), workflow
        slot = datetime(2026, 11, 23, hour, minute, tzinfo=timezone.utc)
        ticks = [slot.replace(minute=0) + timedelta(minutes=m) for m in range(0, 120, 15)]
        due = [t for t in ticks
               if lanes.SLOT_GRACE <= t - lanes.daily_slot(t, hour, minute) <= lanes.SLOT_RECOVERY_DEADLINE]
        assert len(due) >= 2, workflow


def test_nhl_serving_events_match_the_jobs_that_capture_forward_evidence():
    assert lanes.DAILY_SERVING_EVENTS[NHL_DAILY] == {"workflow_dispatch", "push"}
    wf = yaml.safe_load((ROOT / ".github/workflows" / NHL_DAILY).read_text())
    maintain = wf["jobs"]["maintain"]
    assert "refresh-timeline" in maintain["needs"]
    condition = maintain["if"]
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main'" in condition
    # If the daily cron ever runs maintain, "schedule" must become a serving event.
    assert "15 11 * * *" not in condition
    assert "30 22 * * *" not in condition


def test_nhl_has_morning_and_evening_slots_on_one_lane():
    nhl = [(hour, minute, group) for wf, hour, minute, group in lanes.DAILY_TARGETS if wf == NHL_DAILY]
    assert nhl == [(11, 15, "wow-v17-nhl-model-maintenance"), (22, 30, "wow-v17-nhl-model-maintenance")]
    # One lane, one result per tick: the group never dispatches the same workflow twice.
    now = datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc)
    results = lanes.recover("t", now=now, http=FakeLanes())
    assert [r["workflow"] for r in results].count(NHL_DAILY) == 1


def test_evening_nhl_slot_dispatches_after_the_morning_run_once():
    morning_dispatch = _run(datetime(2026, 12, 7, 11, 45, 46, tzinfo=timezone.utc), event="workflow_dispatch")
    now = datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc)
    gh = FakeLanes(runs={NHL_DAILY: [morning_dispatch]})
    result = _by_wf(lanes.recover("t", now=now, http=gh))[NHL_DAILY]
    assert result["status"] == "DISPATCHED"
    assert result["slot"] == datetime(2026, 12, 7, 22, 30, tzinfo=timezone.utc).isoformat()
    assert NHL_DAILY in gh.dispatched()
    # The 23:15 tick sees the 23:00 dispatch and does not dispatch again.
    served = FakeLanes(runs={NHL_DAILY: [_run(now, event="workflow_dispatch"), morning_dispatch]})
    out = _by_wf(lanes.recover("t", now=now.replace(minute=15), http=served))[NHL_DAILY]
    assert out["reason"] == "SLOT_ALREADY_SERVED" and NHL_DAILY not in served.dispatched()
    # A refresh-only native evening schedule does not serve the slot.
    native_only = FakeLanes(runs={NHL_DAILY: [_run(now - timedelta(minutes=25)), morning_dispatch]})
    assert _by_wf(lanes.recover("t", now=now, http=native_only))[NHL_DAILY]["status"] == "DISPATCHED"
    # Past 23:15 the evening slot is left alone (the 00:00 UTC puck drops are close).
    late = FakeLanes(runs={NHL_DAILY: [morning_dispatch]})
    out = _by_wf(lanes.recover("t", now=now.replace(minute=16), http=late))[NHL_DAILY]
    assert out["reason"] == "NEXT_NATIVE_SLOT_TOO_CLOSE" and NHL_DAILY not in late.dispatched()


def test_next_morning_nhl_slot_is_judged_against_11_15_not_the_evening_run():
    evening_dispatch = _run(datetime(2026, 12, 7, 23, 0, 5, tzinfo=timezone.utc), event="workflow_dispatch")
    now = datetime(2026, 12, 8, 11, 45, tzinfo=timezone.utc)
    gh = FakeLanes(runs={NHL_DAILY: [evening_dispatch]})
    result = _by_wf(lanes.recover("t", now=now, http=gh))[NHL_DAILY]
    assert result["status"] == "DISPATCHED"
    assert result["slot"] == datetime(2026, 12, 8, 11, 15, tzinfo=timezone.utc).isoformat()
    # Between the slots (e.g. 18:00) nothing is due.
    midday = FakeLanes(runs={NHL_DAILY: [_run(datetime(2026, 12, 8, 11, 45, 30, tzinfo=timezone.utc),
                                              event="workflow_dispatch")]})
    out = _by_wf(lanes.recover("t", now=datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc), http=midday))[NHL_DAILY]
    assert out["status"] == "SLOT_NOT_DUE" and NHL_DAILY not in midday.dispatched()


def test_daily_nhl_maintenance_recovers_missed_slot_once():
    now = datetime(2026, 12, 2, 11, 45, tzinfo=timezone.utc)
    native = lanes.daily_slot(now, 11, 15)
    assert native == now.replace(minute=15)
    # Monday's 14:20 cron fired 14 h late, before today's slot: not served.
    gh = FakeLanes(runs={NHL_DAILY: [_run(datetime(2026, 12, 2, 4, 44, tzinfo=timezone.utc))]})
    result = _by_wf(lanes.recover("t", now=now, http=gh))[NHL_DAILY]
    assert result["status"] == "DISPATCHED" and result["slot"] == native.isoformat()
    assert result["can_execute"] is False
    assert [body for method, path, body in gh.calls if method == "POST" and NHL_DAILY in path] == [{"ref": "main"}]
    # The 12:00 tick (45 min) is still inside the window; 12:01 is not.
    at_deadline = FakeLanes()
    assert _by_wf(lanes.recover("t", now=now.replace(hour=12, minute=0), http=at_deadline))[NHL_DAILY]["status"] == "DISPATCHED"
    late = FakeLanes()
    out = _by_wf(lanes.recover("t", now=now.replace(hour=12, minute=1), http=late))[NHL_DAILY]
    assert out["reason"] == "NEXT_NATIVE_SLOT_TOO_CLOSE" and NHL_DAILY not in late.dispatched()


@pytest.mark.parametrize("event", ["workflow_dispatch", "push"])
def test_nhl_dispatch_or_main_push_after_slot_serves_it(event):
    now = datetime(2026, 12, 2, 11, 45, tzinfo=timezone.utc)
    gh = FakeLanes(runs={NHL_DAILY: [_run(now - timedelta(minutes=20), event=event)]})
    result = _by_wf(lanes.recover("t", now=now, http=gh))[NHL_DAILY]
    assert result["status"] == "SLOT_NOT_DUE" and result["reason"] == "SLOT_ALREADY_SERVED"
    assert NHL_DAILY not in gh.dispatched()


def test_nhl_refresh_only_daily_schedule_never_satisfies_slot():
    now = datetime(2026, 12, 2, 11, 45, tzinfo=timezone.utc)
    on_time = FakeLanes(runs={NHL_DAILY: [_run(now - timedelta(minutes=29), event="schedule")]})
    outcome = _by_wf(lanes.recover("t", now=now, http=on_time))[NHL_DAILY]
    assert outcome["status"] == "DISPATCHED" and NHL_DAILY in on_time.dispatched()
    # A running refresh-only schedule still occupies the live group: wait for the next tick.
    running = FakeLanes(runs={NHL_DAILY: [_run(now - timedelta(minutes=29), "in_progress", "schedule")]})
    outcome = _by_wf(lanes.recover("t", now=now, http=running))[NHL_DAILY]
    assert outcome["status"] == "LANE_GROUP_BUSY" and NHL_DAILY not in running.dispatched()


def test_targets_match_workflow_cron_group_and_dispatch_contract():
    for workflow, minute, group in lanes.LANE_TARGETS:
        wf = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
        on = wf[True]
        assert [c["cron"] for c in on["schedule"]] == [f"{minute} * * * *"], workflow
        assert "workflow_dispatch" in on, workflow
        inputs = (on["workflow_dispatch"] or {}).get("inputs") or {}
        assert not [k for k, v in inputs.items() if (v or {}).get("required") in (True, "true")], workflow
        assert wf["concurrency"]["group"] == group, workflow
        assert wf["concurrency"]["cancel-in-progress"] is False, workflow


def test_render_cron_ticks_land_in_every_lane_window():
    for _, minute, _ in lanes.LANE_TARGETS:
        start = NOW.replace(minute=0)
        ticks = [start + timedelta(minutes=m) for m in range(0, 120, 15)]
        due = [t for t in ticks if lanes.SLOT_GRACE <= t - lanes.lane_slot(t, minute) <= lanes.SLOT_RECOVERY_DEADLINE]
        assert len(due) >= 2, minute  # at least once per hour over two hours


def test_main_runs_dispatcher_then_lanes_without_printing_token(monkeypatch, capsys):
    monkeypatch.setenv(dispatcher.TOKEN_ENV, "secret-token-value")
    monkeypatch.setenv("WOW_CAN_EXECUTE", "false")
    lane_gh = FakeLanes()

    def http(method, path, body=None):
        if dispatcher.DISPATCHER_WORKFLOW in path:
            if method == "GET" and path.endswith(dispatcher.DISPATCHER_WORKFLOW):
                return 200, {"state": "active"}
            if method == "GET":
                return 200, {"workflow_runs": []}
            return 204, None
        return lane_gh(method, path, body)

    assert dispatcher.main(http=http, now=NOW) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["job"] == "wow-v17-dispatcher-slot-recovery"
    assert {line["workflow"] for line in lines[1:]} == (
        {w for w, _, _ in lanes.LANE_TARGETS} | {w for w, _, _, _ in lanes.DAILY_TARGETS}
    )
    assert all(line["can_execute"] is False for line in lines)
    assert "secret-token-value" not in json.dumps(lines)
    lane_gh.dispatch_status = 500
    assert dispatcher.main(http=http, now=NOW) == 1


def test_slot_past_the_deadline_is_left_for_the_next_native_slot():
    now = NOW.replace(minute=58)  # 04:07 slot is 51 min old
    gh = FakeLanes()
    out = _by_wf(lanes.recover("t", now=now, http=gh))
    assert out[LIFECYCLE]["reason"] == "NEXT_NATIVE_SLOT_TOO_CLOSE" and LIFECYCLE not in gh.dispatched()
