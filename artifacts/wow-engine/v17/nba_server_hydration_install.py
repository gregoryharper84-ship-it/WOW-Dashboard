"""Register the server-owned NBA hydration producer on the production event_api (#1950).

Dormant unless the server environment sets ``WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED``
to exactly ``true``: the owner's source-use grant for the ESPN NBA scoreboard
capture. Unset, nothing is registered and NBA requests keep holding with
``NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE``. Set, the producer returns a
raw-capture-bound, DB-attested feature package with lineup evidence marked
UNAVAILABLE, so requests hold on the lineup veto instead. No lineup source,
probability, calibration, certification or publication change.
``nba_lineup_source_authorized`` is never set here. can_execute=false.

Process-local install state is recorded so /health and readiness overlays can
report the real producer binding instead of hardcoding NBA as hydration-blocked
forever after the owner grant is activated. The bound callable is stamped and
tied to the event_api instance so a foreign hydrate on a second API cannot
inherit a prior installed=True flag.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Mapping

from v17.nba_personnel_hydration_loader import load_nba_personnel_capture
from v17.nba_scoreboard_capture_loader import load_nba_scoreboard_capture
from v17.nba_server_hydration import hydrate_nba_features

AUTHORIZATION_ENV = "WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED"
PERSONNEL_AUTHORIZATION_ENV = "WOW_NBA_PERSONNEL_CAPTURE_AUTHORIZED"
_PRODUCER_MARK = "_wow_nba_server_hydration_producer"

_INSTALL_STATE: dict[str, Any] = {
    "installed": False,
    "personnel_authorized": False,
    "reason": "NBA_SERVER_HYDRATION_NOT_INSTALLED",
    "can_execute": False,
}
# Strong process-local handle to the event_api that received our stamped producer.
# Production keeps one long-lived event_api; tests reset this via _INSTALL_STATE fixture.
_BOUND_EVENT_API: Any | None = None


def nba_scoreboard_capture_authorized(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(AUTHORIZATION_ENV) == "true"


def nba_personnel_capture_authorized(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(PERSONNEL_AUTHORIZATION_ENV) == "true"


def _is_our_producer(value: Any) -> bool:
    return callable(value) and getattr(value, _PRODUCER_MARK, False) is True


def _stamp_producer(hydrate: Callable[..., Any]) -> Callable[..., Any]:
    setattr(hydrate, _PRODUCER_MARK, True)
    return hydrate


def _producer_identity_alive() -> bool:
    api = _BOUND_EVENT_API
    if api is None:
        return False
    return _is_our_producer(getattr(api, "hydrate_nba_features", None))


def nba_server_hydration_install_state() -> dict[str, Any]:
    """Fail-closed snapshot of whether this process still owns the NBA producer."""
    flagged = _INSTALL_STATE.get("installed") is True
    alive = _producer_identity_alive()
    installed = bool(flagged and alive)
    reason = str(_INSTALL_STATE.get("reason") or "NBA_SERVER_HYDRATION_NOT_INSTALLED")
    if flagged and not alive:
        reason = "NBA_HYDRATION_PRODUCER_IDENTITY_LOST"
    return {
        "installed": installed,
        "personnel_authorized": bool(
            installed and _INSTALL_STATE.get("personnel_authorized") is True
        ),
        "reason": reason,
        "can_execute": False,
    }


def nba_server_hydration_installed() -> bool:
    return nba_server_hydration_install_state()["installed"] is True


def _record_install_state(
    *,
    installed: bool,
    reason: str,
    personnel_authorized: bool = False,
    event_api: Any | None = None,
) -> dict[str, Any]:
    global _BOUND_EVENT_API
    _INSTALL_STATE["installed"] = installed is True
    _INSTALL_STATE["personnel_authorized"] = personnel_authorized is True
    _INSTALL_STATE["reason"] = reason
    _INSTALL_STATE["can_execute"] = False
    _BOUND_EVENT_API = event_api if installed is True else None
    return nba_server_hydration_install_state()


def install_nba_server_hydration(
    event_api: Any,
    *,
    db_client_fn: Callable[[], Any],
    authorized: Callable[[], bool] = nba_scoreboard_capture_authorized,
    load_capture: Callable[..., Mapping[str, Any]] = load_nba_scoreboard_capture,
    personnel_authorized: Callable[[], bool] = nba_personnel_capture_authorized,
    load_personnel: Callable[..., Mapping[str, Any]] = load_nba_personnel_capture,
) -> dict[str, Any]:
    if authorized() is not True:
        state = _record_install_state(
            installed=False,
            reason="NBA_SCOREBOARD_CAPTURE_NOT_AUTHORIZED",
        )
        return {"installed": False, "reason": state["reason"], "can_execute": False}
    if event_api is None:
        state = _record_install_state(
            installed=False,
            reason="NBA_HYDRATION_PRODUCER_ALREADY_BOUND_OR_NO_EVENT_API",
        )
        return {"installed": False, "reason": state["reason"], "can_execute": False}

    existing = getattr(event_api, "hydrate_nba_features", None)
    if existing is not None:
        if _is_our_producer(existing):
            personnel_enabled = getattr(event_api, "nba_lineup_source_authorized", False) is True
            state = _record_install_state(
                installed=True,
                reason="NBA_HYDRATION_PRODUCER_ALREADY_INSTALLED",
                personnel_authorized=personnel_enabled,
                event_api=event_api,
            )
            return {
                "installed": True,
                "reason": state["reason"],
                "producer": "v17.nba_server_hydration.hydrate_nba_features",
                "personnel_authorized": state["personnel_authorized"],
                "can_execute": False,
            }
        # A process-local installed=True must never make a foreign callable look
        # like our producer on a different event_api instance.
        if _INSTALL_STATE.get("installed") is True and _producer_identity_alive():
            return {
                "installed": False,
                "reason": "NBA_HYDRATION_PRODUCER_IDENTITY_MISMATCH",
                "can_execute": False,
            }
        state = _record_install_state(
            installed=False,
            reason="NBA_HYDRATION_PRODUCER_ALREADY_BOUND_OR_NO_EVENT_API",
        )
        return {"installed": False, "reason": state["reason"], "can_execute": False}

    personnel_enabled = personnel_authorized() is True

    if personnel_enabled:
        def hydrate(req: Any) -> Any:
            source_ok = authorized() is True
            personnel_ok = source_ok and (personnel_authorized() is True)
            return hydrate_nba_features(
                db_client_fn(),
                req,
                source_authorized=source_ok,
                load_capture=load_capture,
                personnel_authorized=personnel_ok,
                load_personnel=load_personnel,
            )

        _stamp_producer(hydrate)
        setattr(event_api, "hydrate_nba_features", hydrate)
        setattr(event_api, "nba_lineup_source_authorized", True)
        _record_install_state(
            installed=True,
            reason="NBA_SERVER_HYDRATION_INSTALLED",
            personnel_authorized=True,
            event_api=event_api,
        )
        return {
            "installed": True,
            "producer": "v17.nba_server_hydration.hydrate_nba_features",
            "personnel_authorized": True,
            "can_execute": False,
        }

    def hydrate(req: Any) -> Any:
        return hydrate_nba_features(db_client_fn(), req, source_authorized=authorized() is True,
                                    load_capture=load_capture)

    _stamp_producer(hydrate)
    setattr(event_api, "hydrate_nba_features", hydrate)
    _record_install_state(
        installed=True,
        reason="NBA_SERVER_HYDRATION_INSTALLED",
        personnel_authorized=False,
        event_api=event_api,
    )
    return {"installed": True, "producer": "v17.nba_server_hydration.hydrate_nba_features", "can_execute": False}


__all__ = [
    "AUTHORIZATION_ENV",
    "PERSONNEL_AUTHORIZATION_ENV",
    "install_nba_server_hydration",
    "nba_personnel_capture_authorized",
    "nba_scoreboard_capture_authorized",
    "nba_server_hydration_install_state",
    "nba_server_hydration_installed",
]
