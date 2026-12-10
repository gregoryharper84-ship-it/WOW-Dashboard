"""Research-only NBA PRA Full Model mathematical intelligence utilization.

Scores directional PRA candidates through the existing joint residual research
simulator when a candidate payload is supplied. Quantifies failure-path,
tail-risk, and disagreement research metrics from simulations.

Dynamic Calibration, calibrated probability, calibrated lower bound, and
governed model qualification remain explicitly BLOCKED until certified artifacts
exist. This module never publishes, ranks by calibrated lower bound, or sets
can_execute=true.

can_execute=false unconditionally.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from v17.nba_scalar_fitted_candidate import (
    CONTROLLING_SPECIALIST,
    MIN_STANDARD_SIMULATIONS,
    MODEL_FAMILY,
    NBAScalarCandidateError,
    simulate_exact_line,
)

CAN_EXECUTE = False
VERSION = "WOW_NBA_PRA_MODEL_INTELLIGENCE_V1"
PROBABILITY_AUTHORITY = "CONTROLLING_SPECIALIST_ONLY"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

STATUS_COMPLETE = "COMPLETE"
STATUS_PARTIAL = "PARTIAL"
STATUS_NOT_COMPLETED = "NOT_COMPLETED"
STATUS_NOT_VERIFIED = "NOT_VERIFIED"
STATUS_BLOCKED = "BLOCKED"

CALIBRATION_BLOCKERS = (
    "NBA_SCALAR_CANDIDATE_UNCALIBRATED",
    "NBA_SCALAR_FORWARD_CERTIFICATION_REQUIRED",
    "NBA_SCALAR_CANDIDATE_NOT_PROMOTED",
)


class NBAPraModelIntelligenceError(ValueError):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _f(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _layer(
    name: str,
    status: str,
    *,
    evidence: Mapping[str, Any] | None = None,
    blocker: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    return {
        "intelligence": name,
        "status": status,
        "evidence": dict(evidence or {}),
        "blocker": blocker,
        "notes": notes,
        "governed_probability": None,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": False,
    }


def _blocked_calibration_layers() -> dict[str, dict[str, Any]]:
    shared = {
        "blockers": list(CALIBRATION_BLOCKERS),
        "probability_publishable": False,
        "rank_eligible": False,
    }
    return {
        "dynamic_calibration": _layer(
            "Dynamic calibration",
            STATUS_BLOCKED,
            evidence=shared,
            blocker="NBA_SCALAR_CANDIDATE_UNCALIBRATED",
            notes="Exact-line Dynamic Calibration artifact is not certified for NBA PRA.",
        ),
        "calibrated_probability": _layer(
            "Calibrated probability",
            STATUS_BLOCKED,
            evidence=shared,
            blocker="NBA_SCALAR_CANDIDATE_UNCALIBRATED",
        ),
        "calibrated_lower_bound": _layer(
            "Calibrated lower bound",
            STATUS_BLOCKED,
            evidence=shared,
            blocker="NBA_SCALAR_CANDIDATE_UNCALIBRATED",
        ),
        "governed_model_qualification": _layer(
            "Governed model qualification",
            STATUS_BLOCKED,
            evidence=shared,
            blocker="NBA_SCALAR_CANDIDATE_NOT_PROMOTED",
            notes="Lane remains CANDIDATE_ONLY; high-confidence props cannot qualify.",
        ),
    }


def score_directional_candidate(
    candidate_payload: Mapping[str, Any],
    *,
    player: str,
    exact_line: float,
    direction: str,
    simulation_count: int = MIN_STANDARD_SIMULATIONS,
    seed: int = 17,
) -> dict[str, Any]:
    """Score one directional PRA candidate as research-only raw output."""
    try:
        raw = simulate_exact_line(
            candidate_payload,
            player=player,
            stat_type="PRA",
            exact_line=exact_line,
            side=direction,
            simulation_count=simulation_count,
            seed=seed,
        )
    except NBAScalarCandidateError as exc:
        raise NBAPraModelIntelligenceError("PRA_MODEL_CANDIDATE_SCORE_FAILED", str(exc)) from exc

    p10 = _f(raw.get("simulated_p10"))
    p90 = _f(raw.get("simulated_p90"))
    mean_v = _f(raw.get("simulated_mean"))
    line = float(exact_line)
    side = str(direction).strip().upper()
    # Failure-path / tail research metrics from the joint simulation envelope.
    if side == "MORE":
        failure_mass = _f(raw.get("P(LESS)"))
        tail_gap = None if p10 is None else max(0.0, line - p10)
    else:
        failure_mass = _f(raw.get("P(MORE)"))
        tail_gap = None if p90 is None else max(0.0, p90 - line)
    push_mass = _f(raw.get("P(PUSH)"))

    return {
        "player": player,
        "stat_type": "PRA",
        "exact_line": line,
        "direction": side,
        "raw_candidate_probability": raw.get("raw_candidate_probability"),
        "P(MORE)": raw.get("P(MORE)"),
        "P(LESS)": raw.get("P(LESS)"),
        "P(PUSH)": push_mass,
        "simulated_mean": mean_v,
        "simulated_median": raw.get("simulated_median"),
        "simulated_std": raw.get("simulated_std"),
        "simulated_p10": p10,
        "simulated_p90": p90,
        "component_means": raw.get("component_means"),
        "failure_path_mass": failure_mass,
        "tail_risk_gap_to_line": tail_gap,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "calibrated_upper_bound": None,
        "probability_claim_status": "RESEARCH_ONLY_CANDIDATE",
        "terminal_status": "CALIBRATION_BLOCKED_NO_PUBLISH",
        "blockers": list(raw.get("blockers") or list(CALIBRATION_BLOCKERS)),
        "controlling_specialist": CONTROLLING_SPECIALIST,
        "model_family": MODEL_FAMILY,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def _validate_candidate_payload_leakage_contract(candidate_payload: Mapping[str, Any]) -> None:
    """Reject research payloads that do not preserve the fitted leakage contract.

    ``derive_candidate_payload`` already enforces these flags for artifact
    derivation; this entry point must not accept arbitrary mappings that flip
    them off and still mark scoring COMPLETE.
    """
    fit_contract = candidate_payload.get("fit_contract")
    if not isinstance(fit_contract, Mapping):
        raise NBAPraModelIntelligenceError("PRA_MODEL_FIT_CONTRACT_MISSING")
    if fit_contract.get("whole_event_chronological_split") is not True:
        raise NBAPraModelIntelligenceError("PRA_MODEL_FIT_CONTRACT_CHRONOLOGY_INVALID")
    if fit_contract.get("strictly_prior_residuals") is not True:
        raise NBAPraModelIntelligenceError("PRA_MODEL_FIT_CONTRACT_PRIOR_RESIDUALS_INVALID")
    if fit_contract.get("untouched_test_required") is not True:
        raise NBAPraModelIntelligenceError("PRA_MODEL_FIT_CONTRACT_HOLDOUT_INVALID")


def score_all_directional_candidates(
    candidates: Sequence[Mapping[str, Any]],
    *,
    candidate_payload: Mapping[str, Any] | None,
    simulation_count: int = MIN_STANDARD_SIMULATIONS,
    seed: int = 17,
) -> dict[str, Any]:
    """Score every directional PRA board candidate through the research simulator."""
    rows = [dict(row) for row in candidates if isinstance(row, Mapping)]
    if candidate_payload is None:
        return {
            "status": STATUS_BLOCKED,
            "blocker": "NBA_SCALAR_CANDIDATE_ARTIFACT_NOT_FOUND",
            "fitted_model_candidates_scored": 0,
            "fitted_model_candidates_requested": len(rows),
            "scores": [],
            "failure_class": "MODEL_UNAVAILABLE",
            "calibrated_probability": None,
            "calibrated_lower_bound": None,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }

    try:
        _validate_candidate_payload_leakage_contract(candidate_payload)
    except NBAPraModelIntelligenceError as exc:
        return {
            "status": STATUS_NOT_COMPLETED,
            "blocker": exc.code,
            "fitted_model_candidates_scored": 0,
            "fitted_model_candidates_requested": len(rows),
            "scores": [],
            "errors": [{"blocker": exc.code, "message": str(exc)}],
            "failure_class": "MODEL_INPUTS_INSUFFICIENT",
            "calibrated_probability": None,
            "calibrated_lower_bound": None,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }

    scores: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        player = str(row.get("player") or "").strip()
        direction = str(row.get("direction") or row.get("side") or "").strip().upper()
        line = _f(row.get("exact_line", row.get("line")))
        if not player or direction not in {"MORE", "LESS"} or line is None:
            errors.append(
                {
                    "index": index,
                    "blocker": "PRA_CANDIDATE_IDENTITY_INVALID",
                    "player": player or None,
                    "direction": direction or None,
                    "line": line,
                }
            )
            continue
        try:
            scored = score_directional_candidate(
                candidate_payload,
                player=player,
                exact_line=line,
                direction=direction,
                simulation_count=simulation_count,
                seed=seed + index,
            )
            # Preserve candidate matchup identity for per-player opponent adjustment.
            opponent_id = str(row.get("opponent_id") or "").strip() or None
            event_id = str(row.get("event_id") or "").strip() or None
            if opponent_id:
                scored["opponent_id"] = opponent_id
            if event_id:
                scored["event_id"] = event_id
            if isinstance(row.get("opponent_adjustment"), Mapping):
                scored["opponent_adjustment"] = dict(row["opponent_adjustment"])
            scores.append(scored)
        except NBAPraModelIntelligenceError as exc:
            errors.append(
                {
                    "index": index,
                    "blocker": exc.code,
                    "message": str(exc),
                    "player": player,
                    "direction": direction,
                    "line": line,
                }
            )

    return {
        "status": STATUS_COMPLETE if scores and not errors else (STATUS_PARTIAL if scores else STATUS_NOT_COMPLETED),
        "blocker": None if scores and not errors else ("PRA_CANDIDATE_BATCH_PARTIAL" if scores else "PRA_CANDIDATE_BATCH_FAILED"),
        "fitted_model_candidates_scored": len(scores),
        "fitted_model_candidates_requested": len(rows),
        "scores": scores,
        "errors": errors,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def _opponent_adjustment_factor(adjustment: Mapping[str, Any] | None) -> tuple[float | None, dict[str, Any]]:
    """Deterministic research-only opponent factor; never a probability claim."""
    if not isinstance(adjustment, Mapping):
        return None, {}
    allowed = _f(adjustment.get("opponent_allowed_pra"))
    baseline = _f(adjustment.get("baseline_pra"))
    opp_def = _f(adjustment.get("opponent_defensive_rating"))
    league_def = _f(adjustment.get("league_average_defensive_rating"))
    evidence = {
        "opponent_allowed_pra": allowed,
        "baseline_pra": baseline,
        "opponent_defensive_rating": opp_def,
        "league_average_defensive_rating": league_def,
    }
    if allowed is not None and baseline is not None and baseline > 0:
        factor = allowed / baseline
        evidence["adjustment_basis"] = "OPPONENT_ALLOWED_PRA_VS_BASELINE"
        return factor, evidence
    if opp_def is not None and league_def is not None and league_def > 0:
        # Higher opponent defensive rating (points allowed) => higher PRA opportunity.
        factor = opp_def / league_def
        evidence["adjustment_basis"] = "OPPONENT_DEFENSIVE_RATING_VS_LEAGUE"
        return factor, evidence
    return None, evidence


def _resolve_row_opponent_adjustment(
    row: Mapping[str, Any],
    *,
    opponent_adjustment: Mapping[str, Any] | None,
    opponent_adjustments: Mapping[str, Any] | None,
    unique_players: set[str],
) -> tuple[float | None, dict[str, Any]]:
    """Bind opponent evidence to the candidate's own matchup identity only."""
    player = str(row.get("player") or "").strip()
    if isinstance(row.get("opponent_adjustment"), Mapping):
        return _opponent_adjustment_factor(row.get("opponent_adjustment"))
    if isinstance(opponent_adjustments, Mapping) and player:
        keyed = opponent_adjustments.get(player)
        if isinstance(keyed, Mapping):
            return _opponent_adjustment_factor(keyed)
        # Optional composite key player|opponent_id or player|event_id.
        opponent_id = str(row.get("opponent_id") or "").strip()
        event_id = str(row.get("event_id") or "").strip()
        for key in (
            f"{player}|{opponent_id}" if opponent_id else None,
            f"{player}|{event_id}" if event_id else None,
        ):
            if key and isinstance(opponent_adjustments.get(key), Mapping):
                return _opponent_adjustment_factor(opponent_adjustments[key])
    # Singular slate-wide adjustment is only valid when every scored player matches.
    if isinstance(opponent_adjustment, Mapping) and len(unique_players) == 1 and player in unique_players:
        return _opponent_adjustment_factor(opponent_adjustment)
    return None, {}


def build_distribution_and_risk_layers(
    batch: Mapping[str, Any],
    *,
    opponent_adjustment: Mapping[str, Any] | None = None,
    opponent_adjustments: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    scores = batch.get("scores") if isinstance(batch.get("scores"), list) else []
    if not scores:
        return {
            "opponent_adjusted_statistical_projections": _layer(
                "Opponent-adjusted statistical projections",
                STATUS_NOT_COMPLETED,
                blocker=str(batch.get("blocker") or "PRA_MODEL_SCORES_MISSING"),
            ),
            "individual_pra_probability_distribution": _layer(
                "Individual PRA probability distribution",
                STATUS_NOT_COMPLETED,
                blocker=str(batch.get("blocker") or "PRA_MODEL_SCORES_MISSING"),
            ),
            "quantified_failure_path_modeling": _layer(
                "Quantified failure-path modeling",
                STATUS_NOT_COMPLETED,
                blocker=str(batch.get("blocker") or "PRA_MODEL_SCORES_MISSING"),
            ),
            "tail_risk_modeling": _layer(
                "Tail-risk modeling",
                STATUS_NOT_COMPLETED,
                blocker=str(batch.get("blocker") or "PRA_MODEL_SCORES_MISSING"),
            ),
            "model_disagreement_analysis": _layer(
                "Model disagreement analysis",
                STATUS_NOT_COMPLETED,
                blocker=str(batch.get("blocker") or "PRA_MODEL_SCORES_MISSING"),
            ),
        }

    unadjusted_projections = []
    adjusted_projections = []
    distributions = []
    failure_paths = []
    tails = []
    unique_players = {
        str(row.get("player") or "").strip()
        for row in scores
        if isinstance(row, Mapping) and str(row.get("player") or "").strip()
    }
    for row in scores:
        if not isinstance(row, Mapping):
            continue
        mean_v = _f(row.get("simulated_mean"))
        factor, adj_evidence = _resolve_row_opponent_adjustment(
            row,
            opponent_adjustment=opponent_adjustment,
            opponent_adjustments=opponent_adjustments,
            unique_players=unique_players,
        )
        unadjusted = {
            "player": row.get("player"),
            "direction": row.get("direction"),
            "exact_line": row.get("exact_line"),
            "event_id": row.get("event_id"),
            "opponent_id": row.get("opponent_id"),
            "simulated_mean": mean_v,
            "component_means": row.get("component_means"),
            "opponent_adjusted": False,
        }
        unadjusted_projections.append(unadjusted)
        if factor is not None and mean_v is not None:
            adjusted_projections.append(
                {
                    **unadjusted,
                    "simulated_mean": mean_v * factor,
                    "opponent_adjustment_factor": factor,
                    "opponent_adjustment": adj_evidence,
                    "opponent_adjusted": True,
                }
            )
        distributions.append(
            {
                "player": row.get("player"),
                "direction": row.get("direction"),
                "exact_line": row.get("exact_line"),
                "P(MORE)": row.get("P(MORE)"),
                "P(LESS)": row.get("P(LESS)"),
                "P(PUSH)": row.get("P(PUSH)"),
                "raw_candidate_probability": row.get("raw_candidate_probability"),
            }
        )
        failure_paths.append(
            {
                "player": row.get("player"),
                "direction": row.get("direction"),
                "exact_line": row.get("exact_line"),
                "failure_path_mass": row.get("failure_path_mass"),
            }
        )
        tails.append(
            {
                "player": row.get("player"),
                "direction": row.get("direction"),
                "exact_line": row.get("exact_line"),
                "tail_risk_gap_to_line": row.get("tail_risk_gap_to_line"),
                "simulated_p10": row.get("simulated_p10"),
                "simulated_p90": row.get("simulated_p90"),
            }
        )

    raw_probs = [float(r["raw_candidate_probability"]) for r in scores if _f(r.get("raw_candidate_probability")) is not None]
    disagreement = None
    if len(raw_probs) >= 2:
        disagreement = max(raw_probs) - min(raw_probs)

    status = STATUS_COMPLETE if batch.get("status") == STATUS_COMPLETE else STATUS_PARTIAL
    scored_count = len(unadjusted_projections)
    if adjusted_projections and len(adjusted_projections) == scored_count:
        opponent_layer = _layer(
            "Opponent-adjusted statistical projections",
            status,
            evidence={
                "projections": adjusted_projections,
                "unadjusted_projections": unadjusted_projections,
                "adjusted_count": len(adjusted_projections),
                "unadjusted_count": scored_count - len(adjusted_projections),
                "research_only_not_probability": True,
            },
            notes="Opponent-adjusted research projections; never calibrated or publishable probability.",
        )
    elif adjusted_projections:
        opponent_layer = _layer(
            "Opponent-adjusted statistical projections",
            STATUS_PARTIAL,
            evidence={
                "projections": adjusted_projections,
                "unadjusted_projections": unadjusted_projections,
                "adjusted_count": len(adjusted_projections),
                "unadjusted_count": scored_count - len(adjusted_projections),
                "research_only_not_probability": True,
            },
            blocker="PRA_OPPONENT_ADJUSTMENT_PARTIAL",
            notes="Only candidates with matching player/event/opponent adjustment evidence are opponent-adjusted.",
        )
    else:
        opponent_layer = _layer(
            "Opponent-adjusted statistical projections",
            STATUS_NOT_COMPLETED,
            evidence={
                "unadjusted_projections": unadjusted_projections,
                "research_only_raw_simulation": True,
            },
            blocker="PRA_OPPONENT_ADJUSTMENT_MISSING",
            notes="Raw joint residual means are unadjusted; opponent-adjusted layer stays incomplete until adjustment evidence is supplied.",
        )

    return {
        "opponent_adjusted_statistical_projections": opponent_layer,
        "individual_pra_probability_distribution": _layer(
            "Individual PRA probability distribution",
            status,
            evidence={"distributions": distributions, "research_only_not_calibrated": True},
        ),
        "quantified_failure_path_modeling": _layer(
            "Quantified failure-path modeling",
            status,
            evidence={"failure_paths": failure_paths},
        ),
        "tail_risk_modeling": _layer(
            "Tail-risk modeling",
            status,
            evidence={"tails": tails},
        ),
        "model_disagreement_analysis": _layer(
            "Model disagreement analysis",
            status if disagreement is not None else STATUS_PARTIAL,
            evidence={
                "raw_probability_range": disagreement,
                "scored_n": len(raw_probs),
                "note": "Disagreement across directional candidates' raw research probabilities; not multi-model blend authority.",
            },
            blocker=None if disagreement is not None else "PRA_MODEL_DISAGREEMENT_INSUFFICIENT_SCORES",
        ),
    }


def build_reliability_and_refresh_layers(
    *,
    reliability: Mapping[str, Any] | None,
    live_board_refresh: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    rel = reliability if isinstance(reliability, Mapping) else {}
    if rel.get("independently_verified") is True and _f(rel.get("historical_ece")) is not None:
        reliability_layer = _layer(
            "Historical model reliability",
            STATUS_COMPLETE,
            evidence=dict(rel),
            notes="Reliability is observational research; it does not unblock calibration.",
        )
    elif rel:
        reliability_layer = _layer(
            "Historical model reliability",
            STATUS_NOT_VERIFIED,
            evidence=dict(rel),
            blocker="PRA_MODEL_RELIABILITY_NOT_VERIFIED",
        )
    else:
        reliability_layer = _layer(
            "Historical model reliability",
            STATUS_NOT_VERIFIED,
            blocker="PRA_MODEL_RELIABILITY_MISSING",
        )

    refresh = live_board_refresh if isinstance(live_board_refresh, Mapping) else {}
    required = (
        "event_status_rechecked",
        "market_status_rechecked",
        "critical_participants_rechecked",
        "settlement_rules_rechecked",
        "price_freshness_rechecked",
        "conflicts_rechecked",
    )
    if refresh and all(refresh.get(key) is True for key in required):
        refresh_evidence = {key: True for key in required}
        refresh_evidence["refreshed_at"] = refresh.get("refreshed_at")
        refresh_layer = _layer(
            "Final live board refresh",
            STATUS_COMPLETE,
            evidence=refresh_evidence,
        )
    elif refresh:
        missing = [key for key in required if refresh.get(key) is not True]
        refresh_layer = _layer(
            "Final live board refresh",
            STATUS_NOT_COMPLETED,
            evidence=dict(refresh),
            blocker="PRA_LIVE_BOARD_REFRESH_INCOMPLETE",
            notes=f"Missing refresh gates: {','.join(missing)}",
        )
    else:
        refresh_layer = _layer(
            "Final live board refresh",
            STATUS_NOT_COMPLETED,
            blocker="PRA_LIVE_BOARD_REFRESH_MISSING",
        )

    return {
        "historical_model_reliability": reliability_layer,
        "final_live_board_refresh": refresh_layer,
    }


def build_model_intelligence_pack(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Full Model utilization pack for NBA PRA board candidates."""
    if not isinstance(bundle, Mapping):
        raise NBAPraModelIntelligenceError("PRA_MODEL_BUNDLE_INVALID")

    candidates = bundle.get("candidates")
    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        candidates = []
    payload = bundle.get("candidate_payload")
    if payload is not None and not isinstance(payload, Mapping):
        raise NBAPraModelIntelligenceError("PRA_MODEL_CANDIDATE_PAYLOAD_INVALID")

    sim_count = int(bundle.get("simulation_count") or MIN_STANDARD_SIMULATIONS)
    if sim_count < MIN_STANDARD_SIMULATIONS:
        sim_count = MIN_STANDARD_SIMULATIONS
    seed = int(bundle.get("seed") or 17)

    batch = score_all_directional_candidates(
        candidates,
        candidate_payload=payload if isinstance(payload, Mapping) else None,
        simulation_count=sim_count,
        seed=seed,
    )

    layers: dict[str, dict[str, Any]] = {}
    if batch["fitted_model_candidates_scored"] > 0:
        layers["nba_pra_fitted_specialist"] = _layer(
            "NBA PRA fitted specialist",
            STATUS_BLOCKED,
            evidence={
                "controlling_specialist": CONTROLLING_SPECIALIST,
                "model_family": MODEL_FAMILY,
                "research_scoring_status": batch["status"],
                "fitted_model_candidates_scored": batch["fitted_model_candidates_scored"],
                "fitted_model_candidates_requested": batch["fitted_model_candidates_requested"],
                "lane_status": "CANDIDATE_ONLY",
                "probability_publishable": False,
            },
            notes=(
                "Research candidate scoring may complete, but the governing NBA PRA "
                "fitted specialist remains blocked until promotion/certification."
            ),
            blocker="NBA_SCALAR_CANDIDATE_NOT_PROMOTED",
        )
    else:
        layers["nba_pra_fitted_specialist"] = _layer(
            "NBA PRA fitted specialist",
            STATUS_BLOCKED,
            evidence={
                "controlling_specialist": CONTROLLING_SPECIALIST,
                "fitted_model_candidates_scored": 0,
                "fitted_model_candidates_requested": batch["fitted_model_candidates_requested"],
                "failure_class": batch.get("failure_class") or "MODEL_UNAVAILABLE",
            },
            blocker=str(batch.get("blocker") or "NBA_SCALAR_CANDIDATE_ARTIFACT_NOT_FOUND"),
        )

    opponent_adjustment = (
        bundle.get("opponent_adjustment")
        if isinstance(bundle.get("opponent_adjustment"), Mapping)
        else None
    )
    opponent_adjustments = (
        bundle.get("opponent_adjustments")
        if isinstance(bundle.get("opponent_adjustments"), Mapping)
        else None
    )
    layers.update(
        build_distribution_and_risk_layers(
            batch,
            opponent_adjustment=opponent_adjustment,
            opponent_adjustments=opponent_adjustments,
        )
    )
    layers.update(_blocked_calibration_layers())
    layers.update(
        build_reliability_and_refresh_layers(
            reliability=bundle.get("reliability") if isinstance(bundle.get("reliability"), Mapping) else None,
            live_board_refresh=bundle.get("live_board_refresh")
            if isinstance(bundle.get("live_board_refresh"), Mapping)
            else None,
        )
    )

    high_confidence_qualified = 0  # impossible while calibration/qualification blocked
    return {
        "version": VERSION,
        "domain": "FULL_MODEL_MATHEMATICAL",
        "layers": layers,
        "scoring_batch": {
            "fitted_model_candidates_scored": batch["fitted_model_candidates_scored"],
            "fitted_model_candidates_requested": batch["fitted_model_candidates_requested"],
            "status": batch["status"],
            "blocker": batch.get("blocker"),
            "errors": batch.get("errors") or [],
            "scores": batch.get("scores") or [],
        },
        "high_confidence_props_qualified": high_confidence_qualified,
        "layer_count": len(layers),
        "complete_count": sum(1 for row in layers.values() if row["status"] == STATUS_COMPLETE),
        "blocked_count": sum(1 for row in layers.values() if row["status"] == STATUS_BLOCKED),
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


__all__ = [
    "CALIBRATION_BLOCKERS",
    "CAN_EXECUTE",
    "NBAPraModelIntelligenceError",
    "STATUS_BLOCKED",
    "STATUS_COMPLETE",
    "STATUS_NOT_COMPLETED",
    "STATUS_NOT_VERIFIED",
    "STATUS_PARTIAL",
    "VERSION",
    "build_model_intelligence_pack",
    "score_all_directional_candidates",
    "score_directional_candidate",
]
