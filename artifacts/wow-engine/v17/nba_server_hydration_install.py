"""Register the server-owned NBA hydration producer on the production event_api (#1950).

Dormant unless the server environment sets ``WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED``
to exactly ``true``: the owner's source-use grant for the ESPN NBA scoreboard
capture. Unset, nothing is registered and NBA requests keep holding with
``NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE``. Set, the producer returns a
raw-capture-bound, DB-attested feature package with lineup evidence marked
UNAVAILABLE, so requests hold on the lineup veto instead. No lineup source,
probability, calibration, certification or publication change.
``nba_lineup_source_authorized`` is never set here. can_execute=false.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Mapping

from v17.nba_personnel_hydration_loader import load_nba_personnel_capture
from v17.nba_scoreboard_capture_loader import load_nba_scoreboard_capture
from v17.nba_server_hydration import hydrate_nba_features

AUTHORIZATION_ENV = "WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED"
PERSONNEL_AUTHORIZATION_ENV = "WOW_NBA_PERSONNEL_CAPTURE_AUTHORIZED"

# Health must report the actual producer state, not assume NBA is blocked
# forever merely because the bridge is registered. This state is observational
# only: it grants no authority and never enables execution.
_INSTALL_STATE: dict[str, Any] = {
    "installed": False,
    "already_bound": False,
    "reason": "NBA_HYDRATION_PRODUCER_NOT_INSTALLED",
    "producer": None,
    "last_error_type": None,
}


def nba_scoreboard_capture_authorized(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(AUTHORIZATION_ENV) == "true"


def nba_personnel_capture_authorized(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(PERSONNEL_AUTHORIZATION_ENV) == "true"


def reset_nba_hydration_install_state() -> None:
    """Clear observational install state. Intended for isolated tests only."""
    _INSTALL_STATE.update(
        {
            "installed": False,
            "already_bound": False,
            "reason": "NBA_HYDRATION_PRODUCER_NOT_INSTALLED",
            "producer": None,
            "last_error_type": None,
        }
    )


def record_nba_hydration_install_failure(exc: BaseException) -> dict[str, Any]:
    """Record a startup install failure so /health reports the truthful hold."""
    _INSTALL_STATE.update(
        {
            "installed": False,
            "already_bound": False,
            "reason": "NBA_HYDRATION_INSTALL_FAILED",
            "producer": None,
            "last_error_type": type(exc).__name__,
        }
    )
    return nba_hydration_producer_status()


def nba_hydration_producer_status(
    environ: Mapping[str, str] = os.environ,
) -> dict[str, Any]:
    """Report whether the canonical NBA hydration producer is actually usable.

    A prior install is necessary but not sufficient: the owner grant is
    re-read here because the producer itself re-reads it on every request.
    """
    authorized = nba_scoreboard_capture_authorized(environ)
    producer_bound = bool(
        _INSTALL_STATE.get("installed") or _INSTALL_STATE.get("already_bound")
    )
    available = bool(
        authorized
        and producer_bound
        and _INSTALL_STATE.get("last_error_type") is None
    )
    reason = _INSTALL_STATE.get("reason")
    if not authorized:
        reason = "NBA_SCOREBOARD_CAPTURE_NOT_AUTHORIZED"
    elif not producer_bound:
        reason = reason or "NBA_HYDRATION_PRODUCER_NOT_INSTALLED"
    elif available:
        reason = None
    return {
        "installed": bool(_INSTALL_STATE.get("installed")),
        "already_bound": bool(_INSTALL_STATE.get("already_bound")),
        "authorized": authorized,
        "personnel_authorized": nba_personnel_capture_authorized(environ),
        "producer_bound": producer_bound,
        "available": available,
        "reason": reason,
        "producer": _INSTALL_STATE.get("producer"),
        "last_error_type": _INSTALL_STATE.get("last_error_type"),
        "can_execute": False,
    }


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
        _INSTALL_STATE.update(
            {
                "installed": False,
                "already_bound": False,
                "reason": "NBA_SCOREBOARD_CAPTURE_NOT_AUTHORIZED",
                "producer": None,
                "last_error_type": None,
            }
        )
        return {"installed": False, "reason": "NBA_SCOREBOARD_CAPTURE_NOT_AUTHORIZED", "can_execute": False}
    existing = getattr(event_api, "hydrate_nba_features", None) if event_api is not None else None
    if event_api is None or existing is not None:
        _INSTALL_STATE.update(
            {
                "installed": False,
                "already_bound": callable(existing),
                "reason": "NBA_HYDRATION_PRODUCER_ALREADY_BOUND_OR_NO_EVENT_API",
                "producer": "event_api.hydrate_nba_features" if callable(existing) else None,
                "last_error_type": None,
            }
        )
        return {"installed": False, "reason": "NBA_HYDRATION_PRODUCER_ALREADY_BOUND_OR_NO_EVENT_API",
                "can_execute": False}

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
        _INSTALL_STATE.update(
            {
                "installed": True,
                "already_bound": False,
                "reason": None,
                "producer": "v17.nba_server_hydration.hydrate_nba_features",
                "last_error_type": None,
            }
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
    _INSTALL_STATE.update(
        {
            "installed": True,
            "already_bound": False,
            "reason": None,
            "producer": "v17.nba_server_hydration.hydrate_nba_features",
            "last_error_type": None,
        }
    )
    return {"installed": True, "producer": "v17.nba_server_hydration.hydrate_nba_features", "can_execute": False}


__all__ = [
    "AUTHORIZATION_ENV",
    "PERSONNEL_AUTHORIZATION_ENV",
    "install_nba_server_hydration",
    "nba_hydration_producer_status",
    "nba_personnel_capture_authorized",
    "nba_scoreboard_capture_authorized",
    "record_nba_hydration_install_failure",
    "reset_nba_hydration_install_state",
]
