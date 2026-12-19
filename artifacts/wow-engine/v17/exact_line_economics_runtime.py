"""Post-score installer for the V17 exact-line economics gate.

The sporting scorer returns first. This wrapper then evaluates exact American
prices and immutable pregame receipts. It does not change calibrated
probability, rank eligibility, blockers, terminal labels, or execution state.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from v17.exact_line_market_economics import evaluate_exact_line_economics
from v17.nfl_home_away_identity_diagnostic import diagnose_nfl_home_away_identity

CAN_EXECUTE = False
_PRESERVED_FIELDS = (
    "calibrated_home_probability",
    "calibrated_away_probability",
    "calibrated_home_lower_bound",
    "calibrated_away_lower_bound",
    "calibrated_home_upper_bound",
    "calibrated_away_upper_bound",
    "calibrated_probability",
    "calibrated_lower_bound",
    "calibrated_upper_bound",
    "probability_publishable",
    "rank_eligible",
    "terminal_label",
    "terminal_ceiling",
    "blockers",
)


def _present(primary: Any, fallback: Any) -> Any:
    return fallback if primary is None else primary


def _norm_selection(value: Any) -> str:
    return str(value or "").strip().casefold()


def _side_package(result: dict[str, Any], side: str) -> dict[str, Any]:
    prefix = "home" if side == "home" else "away"
    return {
        "calibrated_probability": _present(
            result.get(f"calibrated_{prefix}_probability"),
            result.get("calibrated_probability"),
        ),
        "calibrated_lower_bound": _present(
            result.get(f"calibrated_{prefix}_lower_bound"),
            result.get("calibrated_lower_bound"),
        ),
        "calibrated_upper_bound": _present(
            result.get(f"calibrated_{prefix}_upper_bound"),
            result.get("calibrated_upper_bound"),
        ),
        "epistemic_uncertainty": result.get("epistemic_uncertainty"),
        "probability_publishable": result.get("probability_publishable"),
        "rank_eligible": result.get("rank_eligible"),
    }


def _prediction_receipt(req: Any, result: dict[str, Any]) -> dict[str, Any]:
    governance = result.get("llp_governance") if isinstance(result.get("llp_governance"), dict) else {}
    envelope = result.get("candidate_envelope") if isinstance(result.get("candidate_envelope"), dict) else {}
    prediction_id = (
        result.get("event_prediction_id")
        or result.get("prediction_id")
        or governance.get("event_prediction_id")
        or governance.get("prediction_id")
    )
    frozen_at = (
        result.get("immutable_model_timestamp")
        or result.get("model_timestamp")
        or envelope.get("source_snapshot_timestamp")
    )
    immutable = bool(prediction_id) and bool(frozen_at)
    return {
        "prediction_id": prediction_id,
        "official_event_id": result.get("official_event_id")
        or envelope.get("official_event_id")
        or getattr(req, "official_event_id", None),
        "home_team": envelope.get("home_team") or getattr(req, "home_team", None),
        "away_team": envelope.get("away_team") or getattr(req, "away_team", None),
        "frozen_at": frozen_at,
        "settlement_basis": getattr(req, "settlement_basis", None)
        or envelope.get("settlement_basis"),
        "immutable": immutable,
    }


def _identity(req: Any, result: dict[str, Any], selection: str) -> dict[str, Any]:
    envelope = result.get("candidate_envelope") if isinstance(result.get("candidate_envelope"), dict) else {}
    return {
        "official_event_id": getattr(req, "official_event_id", None)
        or result.get("official_event_id")
        or envelope.get("official_event_id"),
        "home_team": getattr(req, "home_team", None) or envelope.get("home_team"),
        "away_team": getattr(req, "away_team", None) or envelope.get("away_team"),
        "selection": selection,
        "settlement_basis": getattr(req, "settlement_basis", None)
        or envelope.get("settlement_basis"),
        "event_start_time_utc": getattr(req, "event_start_time_utc", None)
        or envelope.get("event_start_time_utc"),
        "sport": getattr(req, "sport", None) or envelope.get("sport"),
        "league": getattr(req, "league", None) or envelope.get("league"),
    }


def _market_rows(req: Any, result: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    home = getattr(req, "home_team", None)
    away = getattr(req, "away_team", None)
    event_id = getattr(req, "official_event_id", None)
    settlement = getattr(req, "settlement_basis", None)
    market_input = getattr(req, "market_input", None)
    if isinstance(market_input, dict) and market_input.get("american_odds") not in (None, ""):
        rows.append(
            {
                "official_event_id": event_id,
                "home_team": home,
                "away_team": away,
                "selection": market_input.get("selection"),
                "american_odds": market_input.get("american_odds"),
                "captured_at": market_input.get("captured_at") or market_input.get("timestamp"),
                "settlement_basis": market_input.get("settlement_basis") or settlement,
            }
        )
        return rows

    evidence = result.get("llp_rundown_market_evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    if evidence.get("american_odds") not in (None, "") and evidence.get("selection"):
        rows.append(
            {
                "official_event_id": evidence.get("official_event_id") or event_id,
                "home_team": evidence.get("home_team") or home,
                "away_team": evidence.get("away_team") or away,
                "selection": evidence.get("selection"),
                "american_odds": evidence.get("american_odds"),
                "captured_at": evidence.get("timestamp") or evidence.get("captured_at"),
                "settlement_basis": evidence.get("settlement_basis") or settlement,
            }
        )
        return rows

    features = result.get("llp_market_features_shadow")
    current = features.get("current") if isinstance(features, dict) else None
    best = current.get("best_price") if isinstance(current, dict) else None
    if isinstance(best, dict):
        timestamp = current.get("timestamp") or evidence.get("timestamp")
        for side, team in (("home", home), ("away", away)):
            quote = best.get(side)
            odds = quote.get("american_odds") if isinstance(quote, dict) else None
            if odds in (None, ""):
                continue
            captured = quote.get("updated_at") if isinstance(quote, dict) else None
            rows.append(
                {
                    "official_event_id": event_id,
                    "home_team": home,
                    "away_team": away,
                    "selection": team,
                    "american_odds": odds,
                    "captured_at": captured or timestamp,
                    "settlement_basis": settlement,
                }
            )
    return rows


def attach_exact_line_economics(
    req: Any,
    result: dict[str, Any],
    *,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Attach economics receipts without mutating sporting or terminal fields."""
    out = dict(result)
    preserved = {field: out.get(field) for field in _PRESERVED_FIELDS}
    receipt = _prediction_receipt(req, out)
    markets = _market_rows(req, out)
    now = as_of or datetime.now(timezone.utc)

    decisions: list[dict[str, Any]] = []
    if not markets:
        selection = str(getattr(req, "home_team", "") or "")
        decision = evaluate_exact_line_economics(
            _side_package(out, "home"),
            None,
            receipt,
            _identity(req, out, selection),
            as_of=now,
        )
        decisions.append(decision.as_dict())
    else:
        home = str(getattr(req, "home_team", "") or "")
        for market in markets:
            selection = str(market.get("selection") or "")
            side = "away" if selection and selection.casefold() != home.casefold() else "home"
            if selection and selection.casefold() == str(getattr(req, "away_team", "") or "").casefold():
                side = "away"
            decision = evaluate_exact_line_economics(
                _side_package(out, side),
                market,
                {**receipt, "selection": selection, "american_odds": market.get("american_odds")},
                _identity(req, out, selection),
                as_of=now,
            )
            decisions.append(decision.as_dict())

    nfl_diagnostic = None
    sport = str(getattr(req, "sport", "") or getattr(req, "league", "") or "").upper()
    league = str(getattr(req, "league", "") or "").upper()
    if sport == "NFL" or league == "NFL":
        evidence = out.get("llp_rundown_market_evidence")
        evidence = evidence if isinstance(evidence, dict) else {}
        nfl_diagnostic = diagnose_nfl_home_away_identity(
            request_home=getattr(req, "home_team", None),
            request_away=getattr(req, "away_team", None),
            receipt_home=receipt.get("home_team"),
            receipt_away=receipt.get("away_team"),
            market_home=evidence.get("home_team"),
            market_away=evidence.get("away_team"),
            official_event_id=getattr(req, "official_event_id", None),
        )

    requested_selection = None
    market_input = getattr(req, "market_input", None)
    if isinstance(market_input, dict) and market_input.get("selection"):
        requested_selection = market_input.get("selection")
    elif len(markets) == 1:
        requested_selection = markets[0].get("selection")
    # Two complementary sides cannot both clear a vigged lower-bound hurdle.
    # Top-level economic_pass is therefore bound to the requested selection only.
    economic_pass = bool(requested_selection) and any(
        row.get("economic_pass") is True
        and _norm_selection(row.get("selection")) == _norm_selection(requested_selection)
        for row in decisions
    )
    out["exact_line_market_economics"] = {
        "owner": "EXACT_LINE_MARKET_ECONOMICS",
        "sporting_owner": "LLP_TEAM_BETTING_ENGINE",
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "economic_pass": economic_pass,
        "publishable_pick": False,
        "decisions": decisions,
        "nfl_home_away_identity_diagnostic": nfl_diagnostic,
        "sporting_probability_preserved": True,
        "probability_mutated_by_market": False,
        "probability_rank_mutated": False,
        "can_execute": False,
    }
    if nfl_diagnostic is not None:
        out["nfl_home_away_identity_diagnostic"] = nfl_diagnostic

    for field, value in preserved.items():
        if field in result:
            out[field] = value
    out["can_execute"] = False
    return out


def install_exact_line_market_economics(team_event_module: Any) -> bool:
    if getattr(team_event_module, "_v17_exact_line_market_economics_installed", False):
        return True
    original = getattr(team_event_module, "score_team_event_request", None)
    if not callable(original):
        return False

    def score_with_exact_line_economics(
        req: Any, *, event_api: Any, canonical_hydration_required: bool = False
    ):
        result = original(
            req,
            event_api=event_api,
            canonical_hydration_required=canonical_hydration_required,
        )
        if not isinstance(result, dict):
            return result
        return attach_exact_line_economics(req, result)

    team_event_module.score_team_event_request = score_with_exact_line_economics
    team_event_module._v17_exact_line_market_economics_original = original
    team_event_module._v17_exact_line_market_economics_installed = True
    return True


__all__ = [
    "CAN_EXECUTE",
    "attach_exact_line_economics",
    "install_exact_line_market_economics",
]
