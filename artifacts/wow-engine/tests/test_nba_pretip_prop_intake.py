"""Pre-tip trigger for the existing NBA prop intakes, and far-game lineup reuse (#1988)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import v17.daily_snapshot_runtime as daily
import v17.nba_pretip_prop_intake as pretip
import v17.nba_propline_lineup_loader as loader
import v17.nba_propline_lineup_probe as probe
import v17.nba_propline_points_offer_intake as points
import v17.nba_propline_pra_offer_intake as pra
from v17 import memory_admission
from v17.interactive_runtime_optimizations import clear_interactive_runtime_caches

TIP = datetime(2026, 12, 26, 20, 30, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _fresh_state():
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)
    yield
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)


class _World:
    def __init__(self, *, tips=(("1", TIP),), confirmed=(), remaining="900", key="k"):
        self.now, self.tips, self.confirmed = TIP - timedelta(hours=5), tips, set(confirmed)
        self.remaining, self.calls, self.ran, self.status = remaining, [], [], 200
        self.checker = pretip.PretipIntake(run_intakes=self._run, fetch=self._fetch,
                                           environ={probe.KEY_ENV: key}, clock=lambda: self.now)

    def _run(self, event_id):
        self.ran.append(event_id)

    @property
    def runs(self):
        return len(self.ran)

    def _fetch(self, url, _timeout):
        kind = urlsplit(url).path.rsplit("/", 1)[-1]
        self.calls.append(kind)
        if kind == "events":
            body = [{"id": i, "commence_time": t.isoformat()} for i, t in self.tips]
        else:
            body = {"games": [{"event_id": i, "teams": [{"players": [{
                "role": "starter", "status": "confirmed" if i in self.confirmed else "expected"}]}]}
                for i, _t in self.tips]}
        return self.status, {"x-daily-remaining": self.remaining}, json.dumps(body).encode()

    def at(self, minutes_before_tip):
        clear_interactive_runtime_caches()
        self.now = TIP - timedelta(minutes=minutes_before_tip)
        return self.checker.tick()["status"]


def test_nothing_but_one_events_read_happens_outside_the_window():
    world = _World(confirmed={"1"})
    assert [world.at(m) for m in (170, 120, 60, 46)] == ["NO_GAME_IN_WINDOW"] * 4
    assert world.calls == ["events"] and world.runs == 0


def test_expected_lineup_never_runs_the_intakes():
    world = _World()
    assert [world.at(m) for m in (44, 40, 30)] == ["LINEUPS_NOT_CONFIRMED"] * 3
    assert world.runs == 0


def test_confirmed_lineup_runs_the_intakes_with_a_cap_per_game():
    world = _World(confirmed={"1"})
    assert [world.at(m) for m in (44, 40, 36, 32)] == ["INTAKES_RUN"] * 3 + ["NO_GAME_IN_WINDOW"]
    assert world.runs == pretip.MAX_RUNS_PER_EVENT


@pytest.mark.parametrize("minutes", [10, 5, 0, -10])
def test_cutoff_is_never_crossed(minutes):
    world = _World(confirmed={"1"})
    assert world.at(minutes) == "NO_GAME_IN_WINDOW" and world.runs == 0


def test_late_confirmation_is_still_run_after_the_old_cutoff():
    world = _World()
    assert [world.at(m) for m in (28, 24)] == ["LINEUPS_NOT_CONFIRMED"] * 2
    world.confirmed.add("1")
    assert [world.at(m) for m in (19, 11)] == ["INTAKES_RUN"] * 2 and world.ran == ["1", "1"]


def test_pra_keeps_the_longer_lead_because_its_tip_is_the_book_time():
    assert pra.MIN_LEAD == timedelta(minutes=20) and points.MIN_LEAD == timedelta(minutes=10)


def test_only_the_game_in_the_window_counts_as_confirmed():
    world = _World(tips=(("1", TIP), ("2", TIP + timedelta(hours=2))), confirmed={"2"})
    assert world.at(30) == "LINEUPS_NOT_CONFIRMED" and world.runs == 0


def test_overlapping_games_each_get_their_own_runs():
    # Codex review of 794056df: a shared counter let the first game use up the second game's runs.
    tips = tuple((str(n), TIP + timedelta(minutes=5 * (n - 1))) for n in range(1, 5))
    world = _World(tips=tips, confirmed={"1", "2", "3", "4"})
    for minutes in (29, 28, 27, 26):
        assert world.at(minutes) == "INTAKES_RUN"
    assert {e: world.ran.count(e) for e in "1234"} == {"1": 3, "2": 3, "3": 3, "4": 3}
    assert world.ran[:3] == ["1", "2", "3"] and world.ran[3] == "4"


def test_busy_heavy_slot_defers_without_using_a_run(monkeypatch):
    monkeypatch.setattr(pretip, "PERMIT_WAIT_SECONDS", 0.0)
    world = _World(confirmed={"1"})
    permit = memory_admission.acquire_heavy_job("TEST", wait_seconds=1)
    try:
        assert [world.at(m) for m in (44, 40, 36)] == ["HEAVY_JOB_BUSY"] * 3 and world.runs == 0
    finally:
        permit.release()
    assert world.at(32) == "INTAKES_RUN" and world.ran == ["1"]


def test_permit_is_held_during_the_run_and_released_after_a_failure():
    world, held = _World(confirmed={"1"}), []

    def run(_event):
        with pytest.raises(memory_admission.HeavyJobDeferred):
            memory_admission.acquire_heavy_job("OTHER", wait_seconds=0)
        held.append(True)
        raise RuntimeError("boom")

    world.checker._run_intakes = run
    assert world.at(30) == "CHECK_ERROR_RuntimeError" and held == [True]
    memory_admission.acquire_heavy_job("AFTER", wait_seconds=0).release()


@pytest.mark.parametrize("module,name", [(points, "capture_nba_points_offer"), (pra, "capture_nba_pra_offer")])
def test_event_filter_limits_the_real_intakes_to_that_game(module, name):
    now = TIP - timedelta(minutes=30)
    events = [{"id": i, "commence_time": TIP.isoformat()} for i in ("1", "2")]

    def fetch(url, _timeout):
        body = events if urlsplit(url).path.endswith("/events") else {"games": []}
        return 200, {}, json.dumps(body).encode()

    kwargs = {"fetch": fetch, "environ": {probe.KEY_ENV: "k"}, "clock": lambda: now, "log": lambda _s: None}
    capture = getattr(module, name)
    only = capture(object(), event_ids=frozenset({"2"}), **kwargs)
    assert [g["propline_event_id"] for g in only["game_outcomes"]] == ["2"]
    assert capture(object(), event_ids=frozenset(), **kwargs)["status"] == "NO_UPCOMING_NBA_EVENT"
    assert len(capture(object(), **kwargs)["game_outcomes"]) == 2


def test_quota_floor_and_missing_key_stop_before_the_lineup_call():
    world = _World(confirmed={"1"})
    assert world.at(60) == "NO_GAME_IN_WINDOW"
    # The quota day is the wall clock's UTC day, as in the probe.
    probe._QUOTA.update(remaining=199, observed_at=datetime.now(timezone.utc).date())
    before = list(world.calls)
    assert world.at(28) == "QUOTA_FLOOR_REACHED" and world.calls == before and world.runs == 0
    assert _World(key="").at(30) == "KEY_MISSING"


def test_provider_failure_is_typed_and_retried():
    world = _World(confirmed={"1"})
    world.status = 503
    assert world.at(44) == "PROPLINE_EVENTS_HTTP_503"
    world.status = 200
    assert world.at(40) == "NO_GAME_IN_WINDOW"  # waits EVENTS_RETRY
    assert world.at(28) == "INTAKES_RUN"


def test_intake_exception_never_escapes():
    world = _World(confirmed={"1"})
    world.checker._run_intakes = lambda _event: 1 / 0
    assert world.at(30) == "CHECK_ERROR_ZeroDivisionError"


def test_install_needs_a_key_runs_both_daily_intakes_and_is_idempotent(monkeypatch):
    seen, hooks = [], []
    app = SimpleNamespace(state=SimpleNamespace(), on_event=lambda _name: (lambda fn: hooks.append(fn) or fn))
    monkeypatch.delenv(probe.KEY_ENV, raising=False)
    assert pretip.install_nba_pretip_prop_intake(app, db_client_fn=object, market_api="M") is False
    monkeypatch.setenv(probe.KEY_ENV, "k")
    monkeypatch.setenv(pretip.DISABLE_ENV, "0")
    assert pretip.install_nba_pretip_prop_intake(app, db_client_fn=object, market_api="M") is False
    monkeypatch.delenv(pretip.DISABLE_ENV)
    monkeypatch.setattr(daily, "_run_nba_points_offer_intake", lambda db, api, event_ids: seen.append(("POINTS", db, api, event_ids)))
    monkeypatch.setattr(daily, "_run_nba_pra_offer_intake", lambda db, api, event_ids: seen.append(("PRA", db, api, event_ids)))
    captured = {}

    async def fake_loop(checker):
        captured["checker"] = checker

    monkeypatch.setattr(pretip, "run_loop", fake_loop)
    assert pretip.install_nba_pretip_prop_intake(app, db_client_fn=lambda: "DB", market_api="M") is True
    assert pretip.install_nba_pretip_prop_intake(app, db_client_fn=lambda: "DB", market_api="M") is False

    async def start():
        await hooks[0]()
        await app.state.wow_nba_pretip_prop_intake_task

    asyncio.run(start())
    captured["checker"]._run_intakes("7")
    assert seen == [("POINTS", "DB", "M", frozenset({"7"})), ("PRA", "DB", "M", frozenset({"7"}))]


# --- far games share one lineup response ------------------------------------

def _slate_fetch(calls):
    def fetch(_url, _timeout):
        calls.append(1)
        return 200, {"date": "Sat, 26 Dec 2026 13:20:49 GMT"}, b'{"games": []}'
    return fetch


def _expire_short_cache():
    from v17 import interactive_runtime_optimizations as cache
    with cache._CACHE_LOCK:
        cache._CACHE.pop((probe.CACHE_NAMESPACE, "basketball_nba"), None)


@pytest.mark.parametrize("hours,expected_calls", [(5, 1), (36, 1), (2, 4)])
def test_far_games_reuse_the_slate_and_near_games_do_not(hours, expected_calls):
    calls, now = [], datetime(2026, 12, 26, 13, 20, 50, tzinfo=timezone.utc)
    for _ in range(4):
        probe._fetch_slate("k", _slate_fetch(calls), lambda: now, tip=now + timedelta(hours=hours))
        _expire_short_cache()
    assert len(calls) == expected_calls


def test_intakes_and_near_games_never_get_the_shared_far_slate():
    calls, now = [], datetime(2026, 12, 26, 13, 20, 50, tzinfo=timezone.utc)
    probe._fetch_slate("k", _slate_fetch(calls), lambda: now, tip=now + timedelta(hours=8))
    _expire_short_cache()
    probe._fetch_slate("k", _slate_fetch(calls), lambda: now)
    assert len(calls) == 2


def test_reused_slate_keeps_its_real_capture_time():
    calls, now = [], datetime(2026, 12, 26, 13, 20, 50, tzinfo=timezone.utc)
    package = {"event_start_time_utc": (now + timedelta(hours=8)).isoformat()}
    kwargs = {"fetch": _slate_fetch(calls), "environ": {probe.KEY_ENV: "k"}}
    first = loader.load_propline_lineups_capture(package, clock=lambda: now, **kwargs)
    _expire_short_cache()
    later = loader.load_propline_lineups_capture(package, clock=lambda: now + timedelta(minutes=5), **kwargs)
    assert len(calls) == 1 and later["capture_time"] == first["capture_time"] == now.isoformat()
