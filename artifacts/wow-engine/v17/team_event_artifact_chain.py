"""Runtime artifact-chain state for every V17 team/event sport.

One boolean previously answered three different questions. They are separated:

* ``DECLARED`` - the repository names a fitted module and its artifact resolver
  (``fitted_artifact_backed``).  Nothing has been loaded or resolved.
* ``RESOLVED_AT_RUNTIME`` - the sport's own resolver returned an artifact for
  this capability, but it is not the promoted champion.
* ``PROMOTION_PROVEN`` - the resolver returned the active champion (for NBA, an
  artifact that matches the certified identity).
* ``NOT_DECLARED`` - the sport has no fitted chain at all.

Probe cost is bounded on purpose.  Resolvers run only from
``artifact_chain_snapshot(refresh=True)``, which the HTTP ``/health`` endpoint
calls.  One database client is acquired per refresh and at most one resolver
call per sport is made; the result is cached for a TTL (default 300s,
``WOW_V17_ARTIFACT_CHAIN_TTL_SECONDS``, clamped to 3600; 0 disables probing),
behind a single lock so concurrent requests cannot multiply calls.  Health that
runs on the scoring path (health -> readiness -> parity, evaluated per score
request) reads the cache and performs no IO.

A refresh is also bounded by wall-clock time
(``WOW_V17_ARTIFACT_CHAIN_PROBE_BUDGET_SECONDS``, default 2.5s, clamped
0.1-30).  Probes execute in one daemon worker and ``/health`` waits at most the
budget.  If the budget expires, probing stops, the last good snapshot is kept,
and the affected sports report ``probe_state="BUDGET_EXHAUSTED"`` (with
``stale=True`` when a previous resolution was reused).  A hung registry can
therefore delay health by at most the budget, not by the client library's
timeout across four resolvers.

A budget expiry is transient; a resolver call that never returns is not.  A
worker still alive after ``WOW_V17_ARTIFACT_CHAIN_STUCK_AFTER_SECONDS`` (default
60s) is reported as ``probe_state="WORKER_STUCK"`` with its age, so a process
that can never probe again is distinguishable from one that merely overran a
budget.  The stuck worker is then abandoned and replaced so probing recovers;
live workers are capped (``MAX_LIVE_PROBE_WORKERS``) so a permanently hung
registry cannot accumulate threads.

``WOW_V17_ARTIFACT_CHAIN_PROBE=0`` disables probing entirely.

Freshness rule.  A row is fresh only when ``probe_state == "PROBED"`` and its
``probed_at`` falls inside the TTL window.  ``stale=False`` alone does **not**
prove a fresh resolution: it is the default for a row that was never probed
(``NOT_PROBED``, ``DISABLED``, ``CLIENT_UNAVAILABLE``), for a failed probe, and
for a carried-forward sport that had no prior row to reuse when the budget
expired (``BUDGET_EXHAUSTED`` with ``stale=False``).  ``stale=True`` marks a
prior resolution that was reused.  Consumers that need freshness must read
``probe_state`` (and ``probed_at``) and treat ``stale`` only as the
carry-forward marker — never as the inverse of freshness.  Rows therefore
carry the derived ``fresh`` flag and ``probe_age_seconds`` so a consumer never
has to recombine ``probe_state``, ``probed_at`` and ``stale`` itself, and
``artifact_chain_probe_summary()`` gives ``/health`` one small aggregate.

Nothing here changes probability, publication, ranking or execution: every row
carries ``can_execute=False``, and no readiness gate consumes the resolved
state.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from v17.team_event_capability_manifest import (
    EXPECTED_TEAM_EVENT_SPORTS,
    normalize_team_event_sport,
)
from v17.team_event_model_registry_audit import (
    CapabilityProbe,
    fitted_artifact_backed,
    probe_sport,
)

CAN_EXECUTE = False
CONTRACT_VERSION = "V17_TEAM_EVENT_ARTIFACT_CHAIN_V1"

NOT_DECLARED = "NOT_DECLARED"
DECLARED = "DECLARED"
RESOLVED_AT_RUNTIME = "RESOLVED_AT_RUNTIME"
PROMOTION_PROVEN = "PROMOTION_PROVEN"
CHAIN_STATES = (NOT_DECLARED, DECLARED, RESOLVED_AT_RUNTIME, PROMOTION_PROVEN)

PROBE_NOT_PROBED = "NOT_PROBED"
PROBE_PROBED = "PROBED"
PROBE_DISABLED = "DISABLED"
PROBE_CLIENT_UNAVAILABLE = "CLIENT_UNAVAILABLE"
PROBE_FAILED = "FAILED"
PROBE_BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
# A worker that outlived the stuck threshold is not a transient budget expiry:
# it may never return, so probing would stay skipped for the process lifetime.
PROBE_WORKER_STUCK = "WORKER_STUCK"
PROBE_STATES = (
    PROBE_NOT_PROBED,
    PROBE_PROBED,
    PROBE_DISABLED,
    PROBE_CLIENT_UNAVAILABLE,
    PROBE_FAILED,
    PROBE_BUDGET_EXHAUSTED,
    PROBE_WORKER_STUCK,
)

PROBED_SPORTS = ("MLB", "NFL", "NBA", "NCAAF")
RESOLVER_SYMBOLS = {
    "MLB": "v17.mlb_event_bridge_repair:resolve_mlb_certified_artifact",
    "NFL": "nfl_event_model_v17:load_champion_model",
    "NBA": "v17.nba_current_pregame_scorer:resolve_nba_champion_artifact",
    "NCAAF": "ncaaf_fitted_provider:resolve_certified_artifact",
}
ENV_TTL_SECONDS = "WOW_V17_ARTIFACT_CHAIN_TTL_SECONDS"
ENV_PROBE_ENABLED = "WOW_V17_ARTIFACT_CHAIN_PROBE"
ENV_PROBE_BUDGET_SECONDS = "WOW_V17_ARTIFACT_CHAIN_PROBE_BUDGET_SECONDS"
ENV_STUCK_AFTER_SECONDS = "WOW_V17_ARTIFACT_CHAIN_STUCK_AFTER_SECONDS"
DEFAULT_TTL_SECONDS = 300
MAX_TTL_SECONDS = 3600
DEFAULT_PROBE_BUDGET_SECONDS = 2.5
MIN_PROBE_BUDGET_SECONDS = 0.1
MAX_PROBE_BUDGET_SECONDS = 30.0
DEFAULT_STUCK_AFTER_SECONDS = 60.0
MIN_STUCK_AFTER_SECONDS = 0.5
MAX_STUCK_AFTER_SECONDS = 3600.0
# One worker may be in flight, plus one abandoned worker from a previous hang.
# Past that a permanently hung registry must not accumulate threads.
MAX_LIVE_PROBE_WORKERS = 2
# An unavailable database client is cached briefly: long enough to stop a
# polling loop from retrying, short enough to recover without a restart.
CLIENT_UNAVAILABLE_TTL_SECONDS = 30
# Same reasoning for an exhausted budget: do not re-probe a hanging registry
# on every poll, but recover promptly once it responds again.
BUDGET_EXHAUSTED_TTL_SECONDS = 30


def _evidence(
    status: str,
    probe_state: str,
    *,
    resolver: str | None = None,
    artifact_version: str | None = None,
    lifecycle_state: str | None = None,
    probe_error: str | None = None,
    probed_at: str | None = None,
    probe_worker_age_seconds: float | None = None,
) -> dict[str, Any]:
    return {
        "contract_version": CONTRACT_VERSION,
        "status": status,
        "probe_state": probe_state,
        "resolver": resolver,
        "artifact_version": artifact_version,
        "lifecycle_state": lifecycle_state,
        "probe_error": probe_error,
        "probed_at": probed_at,
        # Only set when a stuck worker's age explains the probe state.
        "probe_worker_age_seconds": probe_worker_age_seconds,
        "stale": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def _promotion_state(lifecycle_state: object) -> str:
    """Promotion is the champion lifecycle, not merely a resolved row."""
    return (
        PROMOTION_PROVEN
        if str(lifecycle_state or "").upper() == "CHAMPION"
        else RESOLVED_AT_RUNTIME
    )


def _probe_mlb(client: Any) -> dict[str, Any]:
    """MLB's in-process specialist reads this same governed artifact registry."""
    from v17.mlb_event_bridge_repair import resolve_mlb_certified_artifact

    resolver = RESOLVER_SYMBOLS["MLB"]
    artifact = resolve_mlb_certified_artifact(client)
    if artifact is None:
        return _evidence(DECLARED, PROBE_PROBED, resolver=resolver)
    lifecycle = artifact.get("lifecycle_state")
    return _evidence(
        _promotion_state(lifecycle),
        PROBE_PROBED,
        resolver=resolver,
        artifact_version=str(artifact.get("model_artifact_version") or "") or None,
        lifecycle_state=str(lifecycle or "") or None,
    )


def _probe_nfl(client: Any) -> dict[str, Any]:
    """The NFL loader returns only an active/promoted champion with a PASS calibrator."""
    from nfl_event_model_v17 import load_champion_model

    resolver = RESOLVER_SYMBOLS["NFL"]
    champion = load_champion_model(client)
    return _evidence(
        PROMOTION_PROVEN,
        PROBE_PROBED,
        resolver=resolver,
        artifact_version=str(getattr(champion, "model_artifact_version", "") or "") or None,
        lifecycle_state="CHAMPION",
    )


def _probe_nba(client: Any) -> dict[str, Any]:
    """A certified identity plus the matching champion row proves promotion."""
    from v17.fitted_team_event_certification import resolve_certification
    from v17.nba_current_pregame_scorer import resolve_nba_champion_artifact

    resolver = RESOLVER_SYMBOLS["NBA"]
    certification = resolve_certification(client, sport="NBA")
    row = resolve_nba_champion_artifact(client, certification)
    return _evidence(
        PROMOTION_PROVEN,
        PROBE_PROBED,
        resolver=resolver,
        artifact_version=str(row.get("model_artifact_version") or "") or None,
        lifecycle_state="CHAMPION",
    )


def _probe_ncaaf(client: Any) -> dict[str, Any]:
    """NCAAF distinguishes a certified-but-not-promoted row from the champion."""
    from ncaaf_fitted_provider import resolve_certified_artifact

    resolver = RESOLVER_SYMBOLS["NCAAF"]
    artifact = resolve_certified_artifact(client, feature_schema_version="NCAAF_FEATURES_V1")
    if artifact is None:
        return _evidence(DECLARED, PROBE_PROBED, resolver=resolver)
    lifecycle = getattr(artifact, "lifecycle_state", None)
    return _evidence(
        _promotion_state(lifecycle),
        PROBE_PROBED,
        resolver=resolver,
        artifact_version=str(getattr(artifact, "model_artifact_version", "") or "") or None,
        lifecycle_state=str(lifecycle or "") or None,
    )


PROBES: dict[str, Callable[[Any], dict[str, Any]]] = {
    "MLB": _probe_mlb,
    "NFL": _probe_nfl,
    "NBA": _probe_nba,
    "NCAAF": _probe_ncaaf,
}

_CACHE: dict[str, Any] = {"rows": {}, "expires_at": 0.0, "ttl_seconds": None}
# Probe workers are tracked as a list, not one slot: an abandoned stuck worker
# is still alive but must no longer count as "probing in flight".
_PROBE_STATE: dict[str, Any] = {"workers": []}
_LOCK = threading.Lock()


def artifact_chain_ttl_seconds() -> int:
    raw = str(os.getenv(ENV_TTL_SECONDS, "") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_TTL_SECONDS
    except ValueError:
        value = DEFAULT_TTL_SECONDS
    return max(0, min(MAX_TTL_SECONDS, value))


def artifact_chain_probing_enabled() -> bool:
    return os.getenv(ENV_PROBE_ENABLED, "1") != "0"


def artifact_chain_probe_budget_seconds() -> float:
    raw = str(os.getenv(ENV_PROBE_BUDGET_SECONDS, "") or "").strip()
    try:
        value = float(raw) if raw else DEFAULT_PROBE_BUDGET_SECONDS
    except ValueError:
        value = DEFAULT_PROBE_BUDGET_SECONDS
    return max(MIN_PROBE_BUDGET_SECONDS, min(MAX_PROBE_BUDGET_SECONDS, value))


def artifact_chain_stuck_after_seconds() -> float:
    raw = str(os.getenv(ENV_STUCK_AFTER_SECONDS, "") or "").strip()
    try:
        value = float(raw) if raw else DEFAULT_STUCK_AFTER_SECONDS
    except ValueError:
        value = DEFAULT_STUCK_AFTER_SECONDS
    return max(MIN_STUCK_AFTER_SECONDS, min(MAX_STUCK_AFTER_SECONDS, value))


def reset_artifact_chain_cache() -> None:
    """Test/rollback seam: drop the cached snapshot."""
    with _LOCK:
        _CACHE["rows"] = {}
        _CACHE["expires_at"] = 0.0
        _CACHE["ttl_seconds"] = None


def _utcnow() -> datetime:
    """Single clock seam for probe stamps and derived freshness."""
    return datetime.now(timezone.utc)


def _rows_ttl_seconds() -> int:
    """TTL the cached rows were produced under (env default before any probe)."""
    cached = _CACHE.get("ttl_seconds")
    return int(cached) if isinstance(cached, int) else artifact_chain_ttl_seconds()


def _with_freshness(
    row: dict[str, Any], ttl_seconds: int
) -> dict[str, Any]:
    """Derive ``fresh`` and ``probe_age_seconds`` so consumers need not.

    Freshness is ``probe_state == PROBED`` *and* a ``probed_at`` inside the TTL.
    ``stale`` is only the carry-forward marker; a row can be neither fresh nor
    stale (never probed).
    """
    age: float | None = None
    stamp = row.get("probed_at")
    if stamp:
        try:
            moment = datetime.fromisoformat(str(stamp))
        except ValueError:
            moment = None
        if moment is not None:
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            age = max(0.0, (_utcnow() - moment).total_seconds())
    row["fresh"] = bool(
        row.get("probe_state") == PROBE_PROBED
        and age is not None
        and age <= ttl_seconds
    )
    row["probe_age_seconds"] = None if age is None else round(age, 3)
    return row


def artifact_chain_probe_summary(
    rows: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Small top-level probe summary for ``/health``.

    The summary does not restate the rows, it saves the reader a 13-row walk:
    ``probe_counts`` keeps the failure *kind* visible in one key where
    ``all_fresh`` collapses every kind into a single boolean, and
    ``ttl_seconds`` is the one fact no row carries -- what ``fresh`` on a row
    was measured against.  The snapshot size is deliberately absent: it is
    already ``team_event_bridge_summary.cataloged`` in the same payload.

    ``all_fresh`` covers rows that carry a declared chain and are not
    deliberately disabled, so unprobed catalog entries (WNBA, NHL, ...) do not
    make it permanently false; ``fresh_count`` counts fresh rows across the
    whole snapshot. Diagnostic only: never a gate.
    """
    snapshot = dict(rows) if rows is not None else _snapshot()
    counts = {state: 0 for state in PROBE_STATES}
    for row in snapshot.values():
        state = str(row.get("probe_state") or PROBE_NOT_PROBED)
        counts[state] = counts.get(state, 0) + 1
    probeable = [
        row
        for row in snapshot.values()
        if row.get("status") != NOT_DECLARED
        and row.get("probe_state") != PROBE_DISABLED
    ]
    ages = [
        float(row["probe_age_seconds"])
        for row in snapshot.values()
        if row.get("probe_age_seconds") is not None
    ]
    return {
        "contract_version": CONTRACT_VERSION,
        "ttl_seconds": _rows_ttl_seconds(),
        "fresh_count": sum(1 for row in snapshot.values() if row.get("fresh")),
        "all_fresh": bool(probeable)
        and all(bool(row.get("fresh")) for row in probeable),
        "probe_counts": counts,
        "oldest_probe_age_seconds": round(max(ages), 3) if ages else None,
        "can_execute": False,
    }


def _declared(sport: str, probe: CapabilityProbe) -> bool:
    """A chain is declared by the inventory or by a resolver bound here.

    The runtime resolver registry is authoritative for the sports this module
    can actually probe, so a bound resolver keeps the chain ``DECLARED`` even
    before the inventory advertises the fitted module.  This does not feed the
    ``model_artifact_present`` field or any readiness gate.
    """
    return fitted_artifact_backed(probe) or sport in PROBES


def _static_evidence(sport: str, probe: CapabilityProbe) -> dict[str, Any]:
    declared = _declared(sport, probe)
    resolver = (
        probe.model_artifact_loader or RESOLVER_SYMBOLS.get(sport) if declared else None
    )
    return _evidence(
        DECLARED if declared else NOT_DECLARED,
        PROBE_NOT_PROBED,
        resolver=resolver,
    )


def _static_rows() -> dict[str, dict[str, Any]]:
    return {
        sport: _static_evidence(sport, probe_sport(sport))
        for sport in EXPECTED_TEAM_EVENT_SPORTS
    }


def artifact_chain_evidence(
    sport: str,
    *,
    probe: CapabilityProbe | None = None,
) -> dict[str, Any]:
    """Cached chain state for one sport. Never performs IO."""
    normalized = normalize_team_event_sport(sport)
    cached = _CACHE["rows"].get(normalized)
    if cached is not None:
        return _with_freshness(dict(cached), _rows_ttl_seconds())
    return _with_freshness(
        _static_evidence(normalized, probe or probe_sport(normalized)),
        _rows_ttl_seconds(),
    )


def _production_client() -> Any:
    """One service-role client per refresh, or None when it cannot resolve."""
    try:
        import api_prod_market_acceptance as production_base
    except Exception:  # noqa: BLE001 - health must survive an import failure
        return None
    getter = getattr(
        getattr(getattr(production_base, "market_api", None), "prod", None),
        "get_client",
        None,
    )
    if not callable(getter):
        return None
    try:
        return getter()
    except Exception:  # noqa: BLE001 - availability is an answer, not a crash
        return None


def _snapshot() -> dict[str, dict[str, Any]]:
    return {
        sport: artifact_chain_evidence(sport) for sport in EXPECTED_TEAM_EVENT_SPORTS
    }


def _probe_one(
    probe: Callable[[Any], dict[str, Any]],
    db: Any,
    row: Mapping[str, Any],
    stamp: str,
) -> dict[str, Any]:
    try:
        result = dict(probe(db))
    except Exception as exc:  # noqa: BLE001 - a failed probe stays declared
        result = _evidence(
            DECLARED,
            PROBE_FAILED,
            resolver=row.get("resolver"),
            probe_error=type(exc).__name__,
        )
    result["probe_state"] = (
        PROBE_PROBED if result.get("probe_error") is None else PROBE_FAILED
    )
    result["probed_at"] = stamp
    result["stale"] = False
    return result


def _carry_forward(
    rows: dict[str, dict[str, Any]],
    results: Mapping[str, dict[str, Any]],
    previous: Mapping[str, dict[str, Any]],
    probes: Mapping[str, Callable[[Any], dict[str, Any]]],
    *,
    probe_state: str = PROBE_BUDGET_EXHAUSTED,
    worker_age_seconds: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Adopt completed probes; keep the last good row for the rest.

    ``probe_state`` labels what is left over: a transient budget expiry, or a
    probe worker that outlived the stuck threshold.
    """
    for sport, row in rows.items():
        if sport in results:
            rows[sport] = results[sport]
            continue
        if sport not in probes or row["status"] == NOT_DECLARED:
            continue
        prior = previous.get(sport)
        if prior is not None:
            rows[sport] = {
                **prior,
                "probe_state": probe_state,
                "probe_worker_age_seconds": worker_age_seconds,
                "stale": True,
            }
        else:
            # Nothing was reused because there was no last-good row.
            # ``stale=False`` here is not a freshness claim (see the module
            # freshness rule); the probe state is what tells a consumer the
            # probe did not complete.
            rows[sport] = {
                **row,
                "probe_state": probe_state,
                "probe_worker_age_seconds": worker_age_seconds,
                "stale": False,
            }
    return rows


def _probe_worker_state() -> dict[str, Any]:
    """Live probe workers: how many are probing, and the oldest one's age.

    A worker stuck in a resolver call keeps ``is_alive()`` true for the process
    lifetime, so its age is the only honest signal that it will never finish.
    An abandoned worker still occupies a thread but no longer probes.
    """
    now = time.monotonic()
    live = [w for w in _PROBE_STATE["workers"] if w["thread"].is_alive()]
    _PROBE_STATE["workers"] = live
    ages = [
        max(0.0, now - float(worker["started_at"]))
        for worker in live
        if not worker.get("abandoned")
    ]
    return {
        "in_flight": sum(1 for worker in live if not worker.get("abandoned")),
        "live_total": len(live),
        "oldest_age_seconds": max(ages) if ages else None,
    }


def artifact_chain_snapshot(
    *,
    refresh: bool = False,
    client: Any = None,
    probes: Mapping[str, Callable[[Any], dict[str, Any]]] | None = None,
    ttl_seconds: int | None = None,
    probe_budget_seconds: float | None = None,
    stuck_after_seconds: float | None = None,
    clock: Callable[[], float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return chain state for every cataloged sport.

    ``refresh=False`` (the scoring path, readiness overlays) never touches the
    database. ``refresh=True`` probes at most one resolver call per sport and
    only when the cached snapshot has expired, inside a wall-clock budget: when
    it expires the refresh returns with the last good rows and honest
    ``BUDGET_EXHAUSTED`` probe states.

    Rows prove freshness only through ``probe_state == PROBED`` plus a
    ``probed_at`` inside the TTL; ``stale`` marks a reused row and must not be
    read as the inverse of freshness.

    When a probe worker has been alive longer than the stuck threshold, the
    refresh reports ``WORKER_STUCK`` (with the worker's age) instead of the
    transient ``BUDGET_EXHAUSTED``, abandons that worker and starts a
    replacement so probing can recover.  ``stuck_after_seconds`` overrides the
    threshold for tests.
    """
    if not refresh:
        return _snapshot()

    ttl = artifact_chain_ttl_seconds() if ttl_seconds is None else ttl_seconds
    ttl = max(0, min(MAX_TTL_SECONDS, int(ttl)))
    now = (clock or time.monotonic)()

    with _LOCK:
        if _CACHE["rows"] and _CACHE["expires_at"] > now:
            return _snapshot()

        rows = _static_rows()
        if not artifact_chain_probing_enabled() or ttl == 0:
            for row in rows.values():
                row["probe_state"] = PROBE_DISABLED
            _CACHE.update(rows=rows, expires_at=0.0, ttl_seconds=ttl)
            return _snapshot()

        previous = {sport: dict(row) for sport, row in _CACHE["rows"].items()}
        db = client if client is not None else _production_client()
        if db is None:
            for row in rows.values():
                row["probe_state"] = PROBE_CLIENT_UNAVAILABLE
            _CACHE.update(
                rows=rows,
                expires_at=now + min(ttl, CLIENT_UNAVAILABLE_TTL_SECONDS),
                ttl_seconds=ttl,
            )
            return _snapshot()

        probe_map = dict(probes or PROBES)
        budget = (
            artifact_chain_probe_budget_seconds()
            if probe_budget_seconds is None
            else float(probe_budget_seconds)
        )
        budget = max(0.0, budget)
        stuck_after = (
            artifact_chain_stuck_after_seconds()
            if stuck_after_seconds is None
            else max(0.0, float(stuck_after_seconds))
        )
        stamp = _utcnow().isoformat()
        results: dict[str, dict[str, Any]] = {}
        expected = {
            sport
            for sport in probe_map
            if rows.get(sport) is not None
            and rows[sport]["status"] != NOT_DECLARED
        }

        workers = _probe_worker_state()
        oldest = workers["oldest_age_seconds"]
        # Older than the threshold means it will not return in a useful window.
        stuck_age = oldest if oldest is not None and oldest >= stuck_after else None
        # An in-flight worker younger than the threshold is respected. One past
        # it is abandoned and replaced so a permanent hang cannot disable the
        # chain probe for the process lifetime; the cap keeps at most one
        # abandoned thread plus one probing thread, since threads cannot be
        # killed and a hung registry must not accumulate them.
        may_start = workers["live_total"] < MAX_LIVE_PROBE_WORKERS and (
            workers["in_flight"] == 0 or stuck_age is not None
        )

        thread = None
        if budget > 0 and may_start:
            if stuck_age is not None:
                for worker in _PROBE_STATE["workers"]:
                    worker["abandoned"] = True
            deadline = time.monotonic() + budget

            def _work() -> None:
                for sport, probe in probe_map.items():
                    if time.monotonic() >= deadline:
                        return
                    row = rows.get(sport)
                    if row is None or row["status"] == NOT_DECLARED:
                        continue
                    results[sport] = _probe_one(probe, db, row, stamp)

            thread = threading.Thread(
                target=_work,
                name="v17-artifact-chain-probe",
                daemon=True,
            )
            _PROBE_STATE["workers"].append(
                {
                    "thread": thread,
                    "started_at": time.monotonic(),
                    "abandoned": False,
                }
            )
            thread.start()
            thread.join(budget)
        elif budget <= 0:
            # Probing disabled for this call: nothing ran, so no worker can be
            # blamed for the missing evidence.
            stuck_age = None

        rows = _carry_forward(
            rows,
            results,
            previous,
            probe_map,
            probe_state=(
                PROBE_WORKER_STUCK
                if stuck_age is not None
                else PROBE_BUDGET_EXHAUSTED
            ),
            worker_age_seconds=(
                round(stuck_age, 3) if stuck_age is not None else None
            ),
        )
        complete = expected.issubset(results)
        exhausted = not complete or (
            thread is not None and thread.is_alive()
        )
        _CACHE.update(
            rows=rows,
            expires_at=now
            + (min(ttl, BUDGET_EXHAUSTED_TTL_SECONDS) if exhausted else ttl),
            ttl_seconds=ttl,
        )
        return _snapshot()


__all__ = [
    "CAN_EXECUTE",
    "CHAIN_STATES",
    "CONTRACT_VERSION",
    "DECLARED",
    "NOT_DECLARED",
    "PROMOTION_PROVEN",
    "PROBES",
    "PROBED_SPORTS",
    "PROBE_BUDGET_EXHAUSTED",
    "PROBE_CLIENT_UNAVAILABLE",
    "PROBE_WORKER_STUCK",
    "artifact_chain_stuck_after_seconds",
    "PROBE_DISABLED",
    "PROBE_FAILED",
    "PROBE_NOT_PROBED",
    "PROBE_PROBED",
    "PROBE_STATES",
    "RESOLVED_AT_RUNTIME",
    "artifact_chain_evidence",
    "artifact_chain_probe_budget_seconds",
    "artifact_chain_probe_summary",
    "artifact_chain_probing_enabled",
    "artifact_chain_snapshot",
    "artifact_chain_ttl_seconds",
    "reset_artifact_chain_cache",
]
