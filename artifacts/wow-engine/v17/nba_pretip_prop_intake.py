"""Run the existing NBA prop intakes once lineups are confirmed, shortly before tip (#1988).

The hourly Daily passes finish at about minute 20-30. Lineups are confirmed
about 19-45 minutes before tip. POINTS stops 10 minutes before the official tip
and PRA 20 minutes before the book time, so a game that tips at :30 may never
get an hourly pass with a confirmed lineup. This check runs
in the web process and calls the same two Daily functions, with their own
permit, identity, quota, chronology, capture and scoring rules. It adds no
probability, availability or publication rule.

Cost: the events list is read once per EVENTS_TTL. Outside a pre-tip window
nothing else is called. Inside one, each check reads the lineup slate, and the
intakes run only for a game in the window with a confirmed starter, one game at
a time, at most MAX_RUNS_PER_EVENT times per game. The runs hold the shared
heavyweight permit; a deferred run is not counted. can_execute is always false.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from typing import Any, Callable, Mapping

from v17 import memory_admission
from v17 import nba_propline_lineup_probe as _probe
from v17 import nba_propline_points_offer_intake as _points

CAN_EXECUTE = False
LOG_PREFIX = "WOW_NBA_PRETIP_PROP_INTAKE"
DISABLE_ENV = "WOW_NBA_PRETIP_PROP_INTAKE_ENABLED"  # "0" turns it off
INTERVAL_SECONDS = 240
INITIAL_DELAY_SECONDS = 90
WINDOW = timedelta(minutes=45)
EVENTS_TTL = timedelta(hours=3)
EVENTS_RETRY = timedelta(minutes=15)
MAX_RUNS_PER_EVENT = 3
MAX_EVENTS_PER_CHECK = 3
PERMIT_WAIT_SECONDS = 60.0
_STATE_KEY = "wow_nba_pretip_prop_intake_installed"

_log = logging.getLogger("wow.v17.nba_pretip_prop_intake")


class PretipIntake:
    """One process-local checker. ``tick`` never raises and returns its receipt."""

    def __init__(self, *, run_intakes: Callable[[str], None], fetch: _probe.Fetch = _probe._http_fetch,
                 environ: Mapping[str, str] = os.environ,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._run_intakes, self._fetch, self._environ, self._clock = run_intakes, fetch, environ, clock
        self._events: list[tuple[datetime, str]] = []
        self._refresh_at: datetime | None = None
        self._runs: dict[str, int] = {}

    def _refresh_events(self, key: str, now: datetime) -> None:
        if self._refresh_at is not None and now < self._refresh_at:
            return
        self._refresh_at = now + EVENTS_RETRY
        data, _receipt = _points._get_json(_points.EVENTS_URL, {}, key, self._fetch, self._clock, "EVENTS")
        self._events = [(tip, event_id) for tip, event_id, _event in _points._upcoming_events(data, now)]
        self._refresh_at = now + EVENTS_TTL
        self._runs = {event_id: n for event_id, n in self._runs.items()
                      if event_id in {listed for _tip, listed in self._events}}

    def _confirmed_events(self, key: str, event_ids: set[str]) -> set[str]:
        slate = _probe._fetch_slate(key, self._fetch, self._clock)
        if slate.get("status") != 200:
            raise _points._Hold(f"PROPLINE_LINEUPS_HTTP_{slate.get('status')}")
        data = json.loads(slate["body"])
        games = data.get("games") if isinstance(data, Mapping) else None
        confirmed = set()
        for game in games if isinstance(games, list) else []:
            if not isinstance(game, Mapping) or str(game.get("event_id") or "") not in event_ids:
                continue
            players = [p for team in game.get("teams") or [] if isinstance(team, Mapping)
                       for p in team.get("players") or [] if isinstance(p, Mapping)]
            if any(str(p.get("role") or "").strip().lower() == "starter"
                   and str(p.get("status") or "").strip().lower() == "confirmed" for p in players):
                confirmed.add(str(game["event_id"]))
        return confirmed

    def tick(self) -> dict[str, Any]:
        out: dict[str, Any] = {"can_execute": False}
        try:
            key = str(self._environ.get(_probe.KEY_ENV) or "").strip()
            if not key:
                return {**out, "status": "KEY_MISSING"}
            if not _points.source_use_authorized(_points.SOURCE_USE_PERMIT):
                return {**out, "status": "PROPLINE_NBA_PROP_SOURCE_USE_NOT_AUTHORIZED"}
            now = self._clock().astimezone(timezone.utc)
            self._refresh_events(key, now)
            window = [(tip, event_id) for tip, event_id in self._events
                      if now + _points.MIN_LEAD < tip <= now + WINDOW]
            window = [(tip, event_id) for tip, event_id in window
                      if self._runs.get(event_id, 0) < MAX_RUNS_PER_EVENT]
            if not window:
                return {**out, "status": "NO_GAME_IN_WINDOW"}
            if not _probe._quota_allows():
                return {**out, "status": "QUOTA_FLOOR_REACHED"}
            out["events_in_window"] = [event_id for _tip, event_id in window]
            confirmed = self._confirmed_events(key, set(out["events_in_window"]))
            if not confirmed:
                return {**out, "status": "LINEUPS_NOT_CONFIRMED"}
            out["events_confirmed"] = sorted(confirmed)
            # Fewest runs first, then the earliest tip, so overlapping games share the checks.
            due = sorted((self._runs.get(event_id, 0), tip, event_id)
                         for tip, event_id in window if event_id in confirmed)[:MAX_EVENTS_PER_CHECK]
            out["events_run"] = []
            permit = memory_admission.acquire_heavy_job("NBA_PRETIP_PROP_INTAKE", wait_seconds=PERMIT_WAIT_SECONDS)
            try:
                for _runs, _tip, event_id in due:
                    self._runs[event_id] = self._runs.get(event_id, 0) + 1
                    self._run_intakes(event_id)
                    out["events_run"].append(event_id)
            finally:
                permit.release()
            return {**out, "status": "INTAKES_RUN"}
        except memory_admission.HeavyJobDeferred as deferred:
            return {**out, "status": deferred.code}
        except _points._Hold as hold:
            return {**out, "status": hold.code}
        except Exception as exc:  # never reaches the loop
            return {**out, "status": f"CHECK_ERROR_{type(exc).__name__}"}


async def run_loop(checker: PretipIntake, *, sleep: Callable[[float], Any] = asyncio.sleep) -> None:
    await sleep(INITIAL_DELAY_SECONDS)
    while True:
        receipt = await asyncio.to_thread(checker.tick)
        if receipt["status"] != "NO_GAME_IN_WINDOW":
            _log.warning("%s %s", LOG_PREFIX, json.dumps(receipt, sort_keys=True))
        await sleep(INTERVAL_SECONDS)


def install_nba_pretip_prop_intake(app: Any, *, db_client_fn: Callable[[], Any], market_api: Any) -> bool:
    """Install once per app. Without a PropLine key nothing is started."""
    if (os.getenv(DISABLE_ENV, "1") == "0" or not str(os.getenv(_probe.KEY_ENV) or "").strip()
            or getattr(app.state, _STATE_KEY, False)):
        return False
    setattr(app.state, _STATE_KEY, True)

    def run_intakes(event_id: str) -> None:
        from v17.daily_snapshot_runtime import _run_nba_points_offer_intake, _run_nba_pra_offer_intake

        db, only = db_client_fn(), frozenset({event_id})
        _run_nba_points_offer_intake(db, market_api, event_ids=only)
        _run_nba_pra_offer_intake(db, market_api, event_ids=only)

    @app.on_event("startup")
    async def schedule_nba_pretip_prop_intake() -> None:
        app.state.wow_nba_pretip_prop_intake_task = asyncio.create_task(
            run_loop(PretipIntake(run_intakes=run_intakes)))

    return True


__all__ = ["CAN_EXECUTE", "LOG_PREFIX", "PretipIntake", "install_nba_pretip_prop_intake", "run_loop"]
