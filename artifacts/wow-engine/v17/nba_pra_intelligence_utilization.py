"""WOW V17 NBA PRA Intelligence Utilization orchestrator.

Runs sporting, external/market/capper, and Full Model research packs so a PRA
board assessment cannot stop at PrizePicks-to-sportsbook discrepancies.

Overall qualification remains fail-closed:
- research layers must be completed/verified where evidence exists
- calibrated/governed high-confidence props stay 0 while model calibration is blocked
- research outputs never become governing probability

can_execute=false unconditionally.
"""
from __future__ import annotations

from typing import Any, Mapping

from v17.nba_pra_external_intelligence import build_external_intelligence_pack
from v17.nba_pra_model_intelligence import build_model_intelligence_pack
from v17.nba_pra_sporting_intelligence import build_sporting_intelligence_pack

CAN_EXECUTE = False
VERSION = "WOW_NBA_PRA_INTELLIGENCE_UTILIZATION_V1"
PROBABILITY_AUTHORITY = "CONTROLLING_SPECIALIST_ONLY"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

VERDICT_FULLY_QUALIFIED = "FULLY_QUALIFIED"
VERDICT_NOT_FULLY_QUALIFIED = "NOT_FULLY_QUALIFIED"

PASSING_STATUSES = frozenset({"COMPLETE"})
SUPPORTING_OK = frozenset({"COMPLETE", "PARTIAL"})


class NBAPraIntelligenceUtilizationError(ValueError):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _flatten_layers(*packs: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for pack in packs:
        layers = pack.get("layers")
        if not isinstance(layers, Mapping):
            continue
        for key, layer in layers.items():
            if not isinstance(layer, Mapping):
                continue
            rows.append(
                {
                    "key": key,
                    "domain": pack.get("domain"),
                    "intelligence": layer.get("intelligence"),
                    "status": layer.get("status"),
                    "blocker": layer.get("blocker"),
                    "historical_weight": layer.get("historical_weight"),
                }
            )
    return rows


def _board_extraction_score(external: Mapping[str, Any]) -> dict[str, Any]:
    """Coverage comes only from evidenced extracted/expected board rows.

    A lone PrizePicks line cannot certify a hard-coded 90/90 slate extraction.
    """
    layers = external.get("layers") if isinstance(external.get("layers"), Mapping) else {}
    board = layers.get("prizepicks_board_intelligence") if isinstance(layers, Mapping) else None
    evidence = board.get("evidence") if isinstance(board, Mapping) else None
    evidence = evidence if isinstance(evidence, Mapping) else {}
    extracted = evidence.get("extracted_board_rows")
    expected = evidence.get("expected_board_rows")
    try:
        extracted_n = int(extracted) if extracted is not None else None
        expected_n = int(expected) if expected is not None else None
    except (TypeError, ValueError):
        extracted_n = None
        expected_n = None
    if (
        isinstance(board, Mapping)
        and board.get("status") == "COMPLETE"
        and extracted_n is not None
        and expected_n is not None
        and expected_n > 0
        and 0 <= extracted_n <= expected_n
    ):
        status = "COMPLETE" if extracted_n == expected_n else "PARTIAL"
        return {
            "board_extraction": f"{extracted_n}/{expected_n}",
            "status": status,
            "extracted_board_rows": extracted_n,
            "expected_board_rows": expected_n,
        }
    return {
        "board_extraction": "unknown",
        "status": str((board or {}).get("status") or "NOT_RETRIEVED"),
        "extracted_board_rows": extracted_n,
        "expected_board_rows": expected_n,
        "blocker": "PRA_BOARD_EXTRACTION_COVERAGE_UNEVIDENCED",
    }


def assess_pra_intelligence_utilization(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Comprehensive PRA intelligence utilization assessment for a board slate.

    Expected bundle keys:
      sporting: sporting evidence pack input
      external: market feeds / capper feeds / performance ledger
      model: candidates + optional joint residual candidate_payload + refresh/reliability
    """
    if not isinstance(bundle, Mapping):
        raise NBAPraIntelligenceUtilizationError("PRA_UTILIZATION_BUNDLE_INVALID")

    sporting_in = bundle.get("sporting")
    external_in = bundle.get("external")
    model_in = bundle.get("model")
    if not isinstance(sporting_in, Mapping):
        raise NBAPraIntelligenceUtilizationError("PRA_SPORTING_INPUT_REQUIRED")
    if not isinstance(external_in, Mapping):
        raise NBAPraIntelligenceUtilizationError("PRA_EXTERNAL_INPUT_REQUIRED")
    if not isinstance(model_in, Mapping):
        raise NBAPraIntelligenceUtilizationError("PRA_MODEL_INPUT_REQUIRED")

    sporting = build_sporting_intelligence_pack(sporting_in)
    external = build_external_intelligence_pack(external_in)

    # Pass sporting opponent evidence keyed to the sporting player only so a
    # multi-player scoring batch cannot inherit another matchup's adjustment.
    model_payload = dict(model_in)
    sporting_player = str(sporting_in.get("player") or "").strip()
    sporting_adj = {
        "opponent_allowed_pra": sporting_in.get("opponent_allowed_pra"),
        "baseline_pra": sporting_in.get("baseline_pra"),
        "opponent_defensive_rating": sporting_in.get("opponent_defensive_rating"),
        "league_average_defensive_rating": sporting_in.get("league_average_defensive_rating"),
    }
    if "opponent_adjustments" not in model_payload and sporting_player:
        model_payload["opponent_adjustments"] = {sporting_player: sporting_adj}
    if "opponent_adjustment" not in model_payload and sporting_player:
        # Singular form remains valid only when the scored slate is that one player.
        model_payload["opponent_adjustment"] = sporting_adj
    model = build_model_intelligence_pack(model_payload)

    flat = _flatten_layers(sporting, external, model)
    incomplete = [
        row
        for row in flat
        if row["status"] not in PASSING_STATUSES
    ]
    # Supporting research may be PARTIAL and still count as utilized; BLOCKED
    # calibration gates never count as complete.
    supporting_incomplete = [
        row
        for row in flat
        if row["domain"] != "FULL_MODEL_MATHEMATICAL"
        and row["status"] not in SUPPORTING_OK
    ]
    blocked_model = [
        row
        for row in flat
        if row["domain"] == "FULL_MODEL_MATHEMATICAL" and row["status"] == "BLOCKED"
    ]

    scored = int(model.get("scoring_batch", {}).get("fitted_model_candidates_scored") or 0)
    requested = int(model.get("scoring_batch", {}).get("fitted_model_candidates_requested") or 0)
    high_confidence = int(model.get("high_confidence_props_qualified") or 0)
    board = _board_extraction_score(external)

    # Fully qualified only if every layer is COMPLETE and high-confidence > 0.
    # While Dynamic Calibration remains blocked, verdict stays NOT_FULLY_QUALIFIED.
    fully_qualified = (
        not incomplete
        and high_confidence > 0
        and scored == requested
        and requested > 0
    )
    verdict = VERDICT_FULLY_QUALIFIED if fully_qualified else VERDICT_NOT_FULLY_QUALIFIED

    priorities = [
        "Opponent intelligence: pace-adjusted offensive/defensive efficiency, positional weaknesses, defensive schemes.",
        "Player intelligence: L3/L5/L10 trends, minutes, usage, consistency, role-adjusted performance.",
        "Personnel intelligence: confirmed injuries, starting rotations, opportunity redistribution.",
        "PRA-specific intelligence: joint PTS/REB/AST distribution (no independent multiplication).",
        "Capper intelligence: all authorized external cappers, weighted only by independently verified history.",
        "Adaptive learning: validated postmortem/retrospective findings only.",
        "Market intelligence: exact-line comparison, movement, independent sportsbook consensus/no-vig.",
        "Full Model: score all directional candidates, quantify failure/tail risk, keep calibration blocked until certified.",
    ]

    return {
        "version": VERSION,
        "overall_verdict": verdict,
        "summary": {
            "board_extraction": board["board_extraction"],
            "fitted_model_candidates_scored": f"{scored}/{requested}",
            "high_confidence_props_qualified": f"{high_confidence}/{requested if requested else 0}",
            "supporting_research_incomplete_n": len(supporting_incomplete),
            "blocked_full_model_layers_n": len(blocked_model),
            "incomplete_layers_n": len(incomplete),
        },
        "domains": {
            "sporting_and_player_intelligence": sporting,
            "external_and_market_intelligence": external,
            "full_model_mathematical_intelligence": model,
        },
        "utilization_audit": flat,
        "incomplete_layers": incomplete,
        "priorities_remaining": priorities if not fully_qualified else [],
        "assessment_notes": [
            "Market discrepancy alone is insufficient for PRA Top-N presentation.",
            "Model invocation blockers do not excuse skipping supporting research layers.",
            "Hit rates, no-vig consensus, and capper tips are never governing probability.",
            "Dynamic Calibration / calibrated lower bound / governed qualification remain blocked until certified.",
        ],
        "governed_probability": None,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "probability_publishable": False,
        "rank_eligible": False,
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "NBAPraIntelligenceUtilizationError",
    "VERDICT_FULLY_QUALIFIED",
    "VERDICT_NOT_FULLY_QUALIFIED",
    "VERSION",
    "assess_pra_intelligence_utilization",
]
