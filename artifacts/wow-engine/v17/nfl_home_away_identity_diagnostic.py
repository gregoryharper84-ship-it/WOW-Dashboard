"""NFL home/away identity diagnostic.

Orientation conflicts are a data-integrity investigation. They never authorize
model retraining, never rewrite sporting probability, and never execute.
"""
from __future__ import annotations

from typing import Any

CAN_EXECUTE = False
INVESTIGATION_LANE = "DATA_INTEGRITY"


def _norm(value: Any) -> str:
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


def diagnose_nfl_home_away_identity(
    *,
    request_home: Any,
    request_away: Any,
    receipt_home: Any = None,
    receipt_away: Any = None,
    market_home: Any = None,
    market_away: Any = None,
    official_event_id: Any = None,
) -> dict[str, Any]:
    """Compare request, receipt, and market home/away orientation.

    A mismatch is recorded as unresolved data integrity. Cause is not inferred,
    and the diagnostic cannot trigger retraining.
    """
    request = (_norm(request_home), _norm(request_away))
    sources = {
        "request": request,
        "receipt": (_norm(receipt_home), _norm(receipt_away)),
        "market": (_norm(market_home), _norm(market_away)),
    }
    blockers: list[str] = []
    if not request[0] or not request[1] or request[0] == request[1]:
        blockers.append("REQUEST_HOME_AWAY_UNRESOLVED")

    compared = 0
    mismatched = False
    incomplete = False
    for name, pair in sources.items():
        if name == "request":
            continue
        if not pair[0] and not pair[1]:
            incomplete = True
            continue
        compared += 1
        if not pair[0] or not pair[1] or pair[0] == pair[1]:
            blockers.append(f"{name.upper()}_HOME_AWAY_UNRESOLVED")
            incomplete = True
            continue
        if pair != request:
            mismatched = True
            blockers.append(f"{name.upper()}_HOME_AWAY_ORIENTATION_MISMATCH")

    if mismatched:
        status = "ORIENTATION_MISMATCH"
    elif blockers or incomplete or compared == 0:
        status = "ORIENTATION_INCOMPLETE"
    else:
        status = "ORIENTATION_MATCH"

    return {
        "status": status,
        "official_event_id": str(official_event_id or "").strip() or None,
        "request_home": str(request_home or "").strip() or None,
        "request_away": str(request_away or "").strip() or None,
        "receipt_home": str(receipt_home or "").strip() or None,
        "receipt_away": str(receipt_away or "").strip() or None,
        "market_home": str(market_home or "").strip() or None,
        "market_away": str(market_away or "").strip() or None,
        "blockers": tuple(dict.fromkeys(blockers)),
        "investigation_lane": INVESTIGATION_LANE,
        "cause_established": False,
        "model_retrain_authorized": False,
        "sporting_probability_mutated": False,
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "INVESTIGATION_LANE",
    "diagnose_nfl_home_away_identity",
]
