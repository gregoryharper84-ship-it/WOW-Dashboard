"""WOW V17 Package C — Weighted M1–M12 Cross-Sport Scorecard (Chunk 6).

Strictly separates:
  - framework_completion_pct (code & regression contracts implemented)
  - empirical_predictive_acceptance_pct (actual measured M7-M9 pass on qualified evidence)
  - production_readiness_pct (authentic prospective shadow M10 + live drift M11 + governance M12)

Never marks a milestone empirically complete merely because validation code exists.
can_execute=False. probability_publishable=False. automatic_promotion=False.
promotion_authorized=False. DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=True.
terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
import json
from typing import Any

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
PROMOTION_AUTHORIZED = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_C_M1_M12_SCORECARD_V1"

M1_M12_WEIGHTS: dict[str, int] = {
    "M1": 10,  # Structural integrity
    "M2": 10,  # Opportunity sensitivity
    "M3": 5,   # Cross-sport contract
    "M4": 10,  # Immutable corpus
    "M5": 15,  # Trainer integration
    "M6": 5,   # Postmortem bridge
    "M7": 10,  # Frozen incumbent
    "M8": 10,  # Ablation
    "M9": 10,  # Paired predictive acceptance
    "M10": 5,  # Prospective shadow
    "M11": 5,  # Drift monitoring
    "M12": 5,  # Governance
}

assert sum(M1_M12_WEIGHTS.values()) == 100


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _weighted_pct(status_map: Mapping[str, bool], keys: tuple[str, ...] | None = None) -> float:
    selected = keys if keys is not None else tuple(M1_M12_WEIGHTS.keys())
    total_w = sum(M1_M12_WEIGHTS[k] for k in selected)
    if total_w <= 0:
        return 0.0
    earned = sum(M1_M12_WEIGHTS[k] for k in selected if bool(status_map.get(k)))
    return round(100.0 * earned / total_w, 2)


def compute_sport_m1_m12_scorecard(
    sport: str,
    *,
    framework_flags: Mapping[str, bool],
    empirical_flags: Mapping[str, bool],
    prospective_verified: bool = False,
) -> dict[str, Any]:
    """Compute separated framework, empirical predictive acceptance, and production readiness scores.

    Enforces that M10 (prospective shadow) and M12 (release governance) cannot be credited as
    production-ready without authentic prospective verification.
    """
    norm_sport = str(sport or "").strip().upper()
    fw = {k: bool(framework_flags.get(k, False)) for k in M1_M12_WEIGHTS}
    emp = {k: bool(empirical_flags.get(k, False)) for k in M1_M12_WEIGHTS}

    # Guardrail: M10 cannot be credited empirically without authentic prospective shadow
    if not prospective_verified:
        emp["M10"] = False
        emp["M12"] = False

    fw_pct = _weighted_pct(fw)
    emp_total_pct = _weighted_pct(emp)
    pred_accept_pct = _weighted_pct(emp, ("M7", "M8", "M9"))
    prod_readiness_pct = _weighted_pct(emp, ("M10", "M11", "M12")) if prospective_verified else 0.0

    out = {
        "schema_version": SCHEMA_VERSION,
        "sport": norm_sport,
        "weights": dict(M1_M12_WEIGHTS),
        "framework_milestones": fw,
        "empirical_milestones": emp,
        "prospective_shadow_verified": bool(prospective_verified),
        "framework_completion_pct": fw_pct,
        "empirical_overall_pct": emp_total_pct,
        "predictive_acceptance_pct": pred_accept_pct,
        "production_readiness_pct": prod_readiness_pct,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["scorecard_sha256"] = _digest(out)
    return out


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS",
    "M1_M12_WEIGHTS",
    "PROBABILITY_PUBLISHABLE",
    "PROMOTION_AUTHORIZED",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "compute_sport_m1_m12_scorecard",
]
