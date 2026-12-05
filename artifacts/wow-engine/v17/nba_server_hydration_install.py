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
forever after the owner grant is activated.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Mapping

from v17.nba_personnel_hydration_loader import load_nba_personnel_capture
from v17.nba_scoreboard_capture_loader import load_nba_scoreboard_capture
from v17.nba_server_hydration import hydrate_nba_features

AUTHORIZATION_ENV = "WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED"
PERSONNEL_AUTHORIZATION_ENV = "WOW_NBA_PERSONNEL_CAPTURE_AUTHORIZED"

_INSTALL_STATE: dict[str, Any] = {
    "installed": False,
    "personnel_authorized": False,
    "reason": "NBA_SERVER_HYDRATION_NOT_INSTALLED",
    "can_execute": False,
}


def nba_scoreboard_capture_authorized(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(AUTHORIZATION_ENV) == "true"


def nba_personnel_capture_authorized(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(PERSONNEL_AUTHORIZATION_ENV) == "true"


def nba_server_hydration_install_state() -> dict[str, Any]:
    """Fail-closed snapshot of whether this process bound the NBA producer."""
    return {
        "installed": bool(_INSTALL_STATE.get("installed") is True),
        "personnel_authorized": bool(_INSTALL_STATE.get("personnel_authorized") is True),
        "reason": str(_INSTALL_STATE.get("reason") or "NBA_SERVER_HYDRATION_NOT_INSTALLED"),
        "can_execute": False,
    }


def nba_server_hydration_installed() -> bool:
    return nba_server_hydration_install_state()["installed"] is True


def _record_install_state(
    *,
    installed: bool,
    reason: str,
    personnel_authorized: bool = False,
) -> dict[str, Any]:
    _INSTALL_STATE["installed"] = installed is True
    _INSTALL_STATE["personnel_authorized"] = personnel_authorized is True
    _INSTALL_STATE["reason"] = reason
    _INSTALL_STATE["can_execute"] = False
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
        # Idempotent re-entry after a successful bind in this process.
        if nba_server_hydration_installed() and callable(existing):
            state = nba_server_hydration_install_state()
            return {
                "installed": True,
                "reason": "NBA_HYDRATION_PRODUCER_ALREADY_INSTALLED",
                "producer": "v17.nba_server_hydration.hydrate_nba_features",
                "personnel_authorized": state["personnel_authorized"],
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

        setattr(event_api, "hydrate_nba_features", hydrate)
        setattr(event_api, "nba_lineup_source_authorized", True)
        _record_install_state(
            installed=True,
            reason="NBA_SERVER_HYDRATION_INSTALLED",
            personnel_authorized=True,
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

    setattr(event_api, "hydrate_nba_features", hydrate)
    _record_install_state(
        installed=True,
        reason="NBA_SERVER_HYDRATION_INSTALLED",
        personnel_authorized=False,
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
