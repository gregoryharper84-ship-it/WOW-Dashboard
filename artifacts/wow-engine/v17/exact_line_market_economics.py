"""V17 exact-line market economics and provenance gate.

This module is downstream of the LLP sporting-probability lane. It evaluates
the exact available American price against an already-completed calibrated
probability package. It never scores a sporting event, never mutates model
probability or rank, and never authorizes publication or execution.

Required separation:
  LLP_TEAM_BETTING_ENGINE -> sporting probability only
  EXACT_LINE_MARKET_ECONOMICS -> price and lower-bound economic qualification
  V17_TERMINAL_REDUCER -> sole terminal authority
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Mapping

from v17.nfl_home_away_identity_diagnostic import diagnose_nfl_home_away_identity
from v17.rundown_market_value import american_implied_probability

CAN_EXECUTE = False
DEFAULT_SAFETY_BUFFER = 0.015
DEFAULT_MAX_PRICE_AGE_MINUTES = 15.0
SPORTING_OWNER = "LLP_TEAM_BETTING_ENGINE"
ECONOMICS_OWNER = "EXACT_LINE_MARKET_ECONOMICS"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"


def _norm(value: Any) -> str:
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


def _text(value: Any) -> str:
    return str(value or "").strip()


def _prob(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not isfinite(number) or number < 0.0 or number > 1.0:
        return None
    return number


def _aware(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def american_breakeven_probability(odds: Any) -> float | None:
    """Convert American odds to raw break-even probability.

    This is a price threshold, not a sporting probability.
    """
    return american_implied_probability(odds)


def probability_interval_valid(
    lower: float | None,
    calibrated: float | None,
    upper: float | None,
) -> bool:
    if lower is None or calibrated is None or upper is None:
        return False
    return 0.0 <= lower <= calibrated <= upper <= 1.0


@dataclass(frozen=True)
class ExactLineEconomicsDecision:
    official_event_id: str
    selection: str
    american_odds: float | None
    break_even_probability: float | None
    calibrated_probability: float | None
    calibrated_lower_bound: float | None
    calibrated_upper_bound: float | None
    epistemic_uncertainty: float | None
    point_estimate_edge: float | None
    lower_bound_edge: float | None
    lower_bound_edge_after_buffer: float | None
    safety_buffer: float
    price_age_minutes: float | None
    economic_pass: bool
    decision: str
    economic_gate_status: str
    publishable_pick: bool
    sporting_probability_preserved: bool
    probability_mutated_by_market: bool
    sporting_owner: str
    economics_owner: str
    terminal_authority: str
    nfl_home_away_diagnostic: dict[str, Any] | None
    blockers: tuple[str, ...]
    can_execute: bool = CAN_EXECUTE

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _mapping(value: Mapping[str, Any] | None) -> dict[str, Any]:
    return dict(value or {})


def evaluate_exact_line_economics(
    sporting_package: Mapping[str, Any] | None,
    market: Mapping[str, Any] | None,
    receipt: Mapping[str, Any] | None,
    identity: Mapping[str, Any] | None,
    *,
    as_of: datetime | None = None,
    safety_buffer: float = DEFAULT_SAFETY_BUFFER,
    max_price_age_minutes: float = DEFAULT_MAX_PRICE_AGE_MINUTES,
) -> ExactLineEconomicsDecision:
    """Qualify one exact selection against provenance and lower-bound edge."""
    now = as_of.astimezone(timezone.utc) if as_of else datetime.now(timezone.utc)
    sporting = _mapping(sporting_package)
    market_row = _mapping(market)
    receipt_row = _mapping(receipt)
    identity_row = _mapping(identity)
    blockers: list[str] = []

    event_id = _text(identity_row.get("official_event_id"))
    selection = _text(identity_row.get("selection") or market_row.get("selection"))
    request_home = identity_row.get("home_team")
    request_away = identity_row.get("away_team")
    settlement = _text(identity_row.get("settlement_basis"))
    event_start = _aware(identity_row.get("event_start_time_utc"))
    sport = _text(identity_row.get("sport") or identity_row.get("league")).upper()
    league = _text(identity_row.get("league") or identity_row.get("sport")).upper()

    calibrated = _prob(
        sporting.get("calibrated_probability", sporting.get("selected_calibrated_probability"))
    )
    lower = _prob(
        sporting.get(
            "calibrated_lower_bound",
            sporting.get("selected_calibrated_lower_bound"),
        )
    )
    upper = _prob(
        sporting.get(
            "calibrated_upper_bound",
            sporting.get("selected_calibrated_upper_bound"),
        )
    )
    epistemic = sporting.get("epistemic_uncertainty")
    if isinstance(epistemic, bool) or not isinstance(epistemic, (int, float)) or not isfinite(float(epistemic)):
        epistemic_value = None
    else:
        epistemic_value = float(epistemic)

    sporting_preserved = any(value is not None for value in (calibrated, lower, upper))

    if not event_id:
        blockers.append("EVENT_ID_UNRESOLVED")
    if not selection:
        blockers.append("SELECTION_UNRESOLVED")
    if not _norm(request_home) or not _norm(request_away) or _norm(request_home) == _norm(request_away):
        blockers.append("HOME_AWAY_IDENTITY_UNRESOLVED")
    if selection and _norm(selection) not in {_norm(request_home), _norm(request_away)}:
        blockers.append("SELECTION_IDENTITY_MISMATCH")
    if not settlement:
        blockers.append("SETTLEMENT_BASIS_UNRESOLVED")
    if event_start is None:
        blockers.append("EVENT_START_UNRESOLVED")

    if calibrated is None:
        blockers.append("CALIBRATED_PROBABILITY_UNAVAILABLE")
    if lower is None:
        blockers.append("CALIBRATED_LOWER_BOUND_UNAVAILABLE")
    if upper is None:
        blockers.append("CALIBRATED_UPPER_BOUND_UNAVAILABLE")
    if (
        lower is not None
        and calibrated is not None
        and upper is not None
        and not probability_interval_valid(lower, calibrated, upper)
    ):
        blockers.append("PROBABILITY_INTERVAL_INVALID")

    prediction_id = _text(
        receipt_row.get("prediction_id") or receipt_row.get("event_prediction_id")
    )
    receipt_immutable = receipt_row.get("immutable") is True or receipt_row.get(
        "immutable_pregame_receipt"
    ) is True
    if not prediction_id or not receipt_immutable:
        blockers.append("MISSING_PREDICTION_RECEIPT")
    receipt_event = _text(receipt_row.get("official_event_id"))
    if receipt_event and event_id and receipt_event != event_id:
        blockers.append("EVENT_ID_MISMATCH")
    if not receipt_event:
        blockers.append("MISSING_PREDICTION_RECEIPT")
    if receipt_row and (
        _norm(receipt_row.get("home_team")) != _norm(request_home)
        or _norm(receipt_row.get("away_team")) != _norm(request_away)
    ):
        blockers.append("HOME_AWAY_ORIENTATION_MISMATCH")
    receipt_settlement = _text(receipt_row.get("settlement_basis"))
    if receipt_settlement and settlement and receipt_settlement != settlement:
        blockers.append("SETTLEMENT_RULES_CHANGED")
    frozen_at = _aware(receipt_row.get("frozen_at") or receipt_row.get("immutable_model_timestamp"))
    if prediction_id and frozen_at is None:
        blockers.append("PREDICTION_RECEIPT_TIMESTAMP_UNRESOLVED")
    elif frozen_at is not None and event_start is not None and frozen_at >= event_start:
        blockers.append("PREDICTION_RECEIPT_NOT_PREGAME")
    receipt_odds = receipt_row.get("american_odds")
    market_odds = market_row.get("american_odds") if market_row else None
    if receipt_odds not in (None, "") and market_odds not in (None, ""):
        try:
            if float(receipt_odds) != float(market_odds):
                blockers.append("RECEIPT_PRICE_MISMATCH")
        except (TypeError, ValueError):
            blockers.append("RECEIPT_PRICE_MISMATCH")

    if not market_row:
        blockers.append("EXACT_MARKET_PRICE_UNAVAILABLE")
    market_event = _text(market_row.get("official_event_id"))
    if market_row and market_event and event_id and market_event != event_id:
        blockers.append("EVENT_ID_MISMATCH")
    if market_row and not market_event:
        blockers.append("EVENT_ID_MISMATCH")
    if market_row and (
        _norm(market_row.get("home_team")) != _norm(request_home)
        or _norm(market_row.get("away_team")) != _norm(request_away)
    ):
        blockers.append("HOME_AWAY_ORIENTATION_MISMATCH")
    market_selection = _text(market_row.get("selection"))
    if market_row and market_selection and selection and _norm(market_selection) != _norm(selection):
        blockers.append("SELECTION_IDENTITY_MISMATCH")
    market_settlement = _text(market_row.get("settlement_basis"))
    if market_row and (not market_settlement or (settlement and market_settlement != settlement)):
        blockers.append("SETTLEMENT_RULES_CHANGED")

    odds = None
    if market_odds not in (None, ""):
        try:
            odds = float(market_odds)
        except (TypeError, ValueError):
            odds = None
    break_even = american_breakeven_probability(odds) if odds is not None else None
    if market_row and break_even is None:
        blockers.append("AMERICAN_ODDS_INVALID")

    captured_at = _aware(market_row.get("captured_at") or market_row.get("timestamp"))
    price_age = None
    if market_row:
        if captured_at is None:
            blockers.append("PRICE_TIMESTAMP_UNRESOLVED")
        else:
            price_age = max(0.0, (now - captured_at).total_seconds() / 60.0)
            if price_age > max_price_age_minutes:
                blockers.append("STALE_PRICE")
            if event_start is not None and captured_at >= event_start:
                blockers.append("PRICE_NOT_PREGAME")

    point_edge = (
        None if calibrated is None or break_even is None else calibrated - break_even
    )
    lower_edge = None if lower is None or break_even is None else lower - break_even
    edge_after_buffer = None if lower_edge is None else lower_edge - safety_buffer
    if lower_edge is not None and edge_after_buffer is not None and edge_after_buffer < 0:
        blockers.append("INSUFFICIENT_LOWER_BOUND_EDGE")

    diagnostic = None
    if sport == "NFL" or league == "NFL":
        diagnostic = diagnose_nfl_home_away_identity(
            request_home=request_home,
            request_away=request_away,
            receipt_home=receipt_row.get("home_team"),
            receipt_away=receipt_row.get("away_team"),
            market_home=market_row.get("home_team"),
            market_away=market_row.get("away_team"),
            official_event_id=event_id,
        )
        if diagnostic["status"] == "ORIENTATION_MISMATCH":
            blockers.append("HOME_AWAY_ORIENTATION_MISMATCH")
        elif diagnostic["status"] != "ORIENTATION_MATCH":
            blockers.append("NFL_HOME_AWAY_IDENTITY_INCOMPLETE")

    unique_blockers = tuple(dict.fromkeys(blockers))
    economic_pass = not unique_blockers
    if economic_pass:
        decision = "ECONOMIC_PASS"
        status = "PASS"
    elif "INSUFFICIENT_LOWER_BOUND_EDGE" in unique_blockers and all(
        blocker == "INSUFFICIENT_LOWER_BOUND_EDGE" for blocker in unique_blockers
    ):
        decision = "REJECT"
        status = "REJECTED"
    else:
        decision = "REJECT"
        status = "BLOCKED" if any(
            blocker != "INSUFFICIENT_LOWER_BOUND_EDGE" for blocker in unique_blockers
        ) else "REJECTED"

    return ExactLineEconomicsDecision(
        official_event_id=event_id,
        selection=selection,
        american_odds=odds,
        break_even_probability=break_even,
        calibrated_probability=calibrated,
        calibrated_lower_bound=lower,
        calibrated_upper_bound=upper,
        epistemic_uncertainty=epistemic_value,
        point_estimate_edge=point_edge,
        lower_bound_edge=lower_edge,
        lower_bound_edge_after_buffer=edge_after_buffer,
        safety_buffer=float(safety_buffer),
        price_age_minutes=price_age,
        economic_pass=economic_pass,
        decision=decision,
        economic_gate_status=status,
        publishable_pick=False,
        sporting_probability_preserved=sporting_preserved,
        probability_mutated_by_market=False,
        sporting_owner=SPORTING_OWNER,
        economics_owner=ECONOMICS_OWNER,
        terminal_authority=TERMINAL_AUTHORITY,
        nfl_home_away_diagnostic=diagnostic,
        blockers=unique_blockers,
        can_execute=False,
    )


__all__ = [
    "CAN_EXECUTE",
    "DEFAULT_MAX_PRICE_AGE_MINUTES",
    "DEFAULT_SAFETY_BUFFER",
    "ECONOMICS_OWNER",
    "SPORTING_OWNER",
    "TERMINAL_AUTHORITY",
    "ExactLineEconomicsDecision",
    "american_breakeven_probability",
    "evaluate_exact_line_economics",
    "probability_interval_valid",
]
