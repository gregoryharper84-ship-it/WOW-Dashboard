from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import numpy as np
from scipy.stats import nbinom, norm

from v17 import fantasy_score_candidate_bridge as fantasy_bridge
from v17 import nba_scalar_fitted_candidate as existing_scalar
from v17.nba_chunk2.chronological_validator import (
    CAN_EXECUTE,
    DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS,
    PROBABILITY_PUBLISHABLE,
    TERMINAL_AUTHORITY,
    ChronologicalValidationError,
    HoldoutMetrics,
    PlattCalibratorArtifact,
    assert_pregame_chronology,
    canonical_sha256,
    evaluate_holdout_predictions,
    fit_platt_calibrator,
    split_chronological_with_embargo,
)

MODEL_FAMILY = "NBA_PLAYER_PROP_9MARKET_COPULA_CHALLENGER_V1"
PERIOD_SCOPE = "FULL_GAME"
REUSED_SCALAR_SPECIALIST = existing_scalar.CONTROLLING_SPECIALIST
REUSED_SCALAR_MODEL_FAMILY = existing_scalar.MODEL_FAMILY
REUSED_FANTASY_ARTIFACT_FORMAT = fantasy_bridge.ARTIFACT_FORMAT

# Preserve all 7 existing scalar markets and explicitly extend to 3PM and Fantasy Score
NBA_9_MARKETS: Tuple[str, ...] = tuple(
    sorted(set(existing_scalar.COMPONENTS_BY_STAT.keys()) | {"THREE_POINTERS_MADE", "FANTASY_SCORE"})
)

MARKET_ALIASES: Dict[str, str] = {
    **existing_scalar.STAT_ALIASES,
    "3PM": "THREE_POINTERS_MADE",
    "THREE_POINTERS_MADE": "THREE_POINTERS_MADE",
    "THREES_MADE": "THREE_POINTERS_MADE",
    "PLAYER_THREES_MADE": "THREE_POINTERS_MADE",
    "3PTM": "THREE_POINTERS_MADE",
    "FANTASY": "FANTASY_SCORE",
    "FANTASY_SCORE": "FANTASY_SCORE",
    "NBA_FANTASY_SCORE": "FANTASY_SCORE",
    "PLAYER_FANTASY_SCORE": "FANTASY_SCORE",
}

# Canonical PrizePicks / WOW NBA fantasy weights
NBA_FANTASY_WEIGHTS: Dict[str, float] = {
    "points": 1.0,
    "rebounds": 1.2,
    "assists": 1.5,
    "steals": 3.0,
    "blocks": 3.0,
    "turnovers": -1.0,
}

# Strictly positive-definite 7x7 copula correlation over:
# [other_pts, three_pm, rebounds, assists, steals, blocks, turnovers]
BASE_COMPONENT_CORR = np.array(
    [
        [1.00, 0.12, 0.08, -0.06, 0.05, 0.04, 0.16],
        [0.12, 1.00, -0.04, 0.04, 0.03, -0.05, 0.03],
        [0.08, -0.04, 1.00, 0.14, 0.04, 0.20, 0.04],
        [-0.06, 0.04, 0.14, 1.00, 0.10, -0.03, 0.22],
        [0.05, 0.03, 0.04, 0.10, 1.00, 0.06, 0.05],
        [0.04, -0.05, 0.20, -0.03, 0.06, 1.00, 0.02],
        [0.16, 0.03, 0.04, 0.22, 0.05, 0.02, 1.00],
    ],
    dtype=float,
)

SCHEME_MULTIPLIERS: Dict[str, Tuple[float, float, float, float]] = {
    "MIXED": (1.00, 1.00, 1.00, 1.00),
    "DROP": (1.03, 1.06, 0.99, 0.95),
    "SWITCH_HEAVY": (1.04, 0.97, 1.03, 0.92),
    "BLITZ_HEDGE": (0.93, 0.96, 1.01, 1.13),
    "ICE_DOWN": (0.96, 0.94, 1.00, 0.93),
}


def canonical_nba_market(stat_type: str) -> str:
    key = str(stat_type or "").strip().upper().replace(" ", "_")
    resolved = MARKET_ALIASES.get(key)
    if resolved not in NBA_9_MARKETS:
        raise ChronologicalValidationError("NBA_PROP_UNSUPPORTED_MARKET", f"Unsupported NBA prop market: {stat_type!r}")
    return resolved


@dataclass(frozen=True)
class NBAPregamePlayerEvidence:
    event_id: str
    player_id: str
    team_id: str
    opponent_team_id: str
    captured_at_utc: str
    event_start_time_utc: str
    injury_report_verified: bool
    confirmed_starters_verified: bool
    player_active_status: str
    is_starter: bool
    sample_games: int
    # Minutes & role regime inputs
    season_minutes_avg: float
    l5_minutes_avg: float
    l5_blowout_games: int
    is_elimination_or_cup_final: bool
    expected_team_margin: float
    margin_std: float
    overtime_prob: float
    foul_trouble_prob: float
    # Opportunity & rate inputs (per minute, strictly pregame shifted)
    pts_per_min: float
    three_pm_per_min: float
    reb_per_min: float
    ast_per_min: float
    stl_per_min: float
    blk_per_min: float
    tov_per_min: float
    # Archetype priors for Empirical Bayes shrinkage
    prior_pts_per_min: float
    prior_three_pm_per_min: float
    prior_reb_per_min: float
    prior_ast_per_min: float
    prior_stl_per_min: float
    prior_blk_per_min: float
    prior_tov_per_min: float
    # Usage & opponent adjustments
    on_off_usage_delta: float
    expected_game_pace: float
    opponent_def_rating_z: float
    opponent_pnr_scheme: str = "MIXED"
    period_scope: str = PERIOD_SCOPE

    def validate(self) -> Tuple[datetime, datetime]:
        if not self.event_id.strip() or not self.player_id.strip() or not self.team_id.strip():
            raise ChronologicalValidationError("PLAYER_IDENTITY_UNRESOLVED", "event_id, player_id, team_id are required")
        if self.period_scope != PERIOD_SCOPE:
            raise ChronologicalValidationError(
                "PERIOD_SCOPE_MISMATCH",
                f"Full-game NBA prop specialist cannot accept period_scope={self.period_scope!r}",
            )
        cap_dt, start_dt = assert_pregame_chronology(self.captured_at_utc, self.event_start_time_utc)
        if not self.injury_report_verified:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Official pregame injury report unverified")
        if not self.confirmed_starters_verified:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Confirmed starting lineup unverified")
        status = self.player_active_status.strip().upper()
        if status not in {"ACTIVE", "AVAILABLE", "PROBABLE_CONFIRMED_ACTIVE"}:
            raise ChronologicalValidationError("PLAYER_NOT_ACTIVE", f"Player status {status!r} is not active")
        if self.sample_games < 3:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"Thin sample_games={self.sample_games} (<3)")
        for name, val in (
            ("season_minutes_avg", self.season_minutes_avg),
            ("l5_minutes_avg", self.l5_minutes_avg),
            ("pts_per_min", self.pts_per_min),
            ("three_pm_per_min", self.three_pm_per_min),
            ("expected_game_pace", self.expected_game_pace),
        ):
            if not math.isfinite(val) or val < 0.0:
                raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"Invalid {name}={val!r}")
        return cap_dt, start_dt


@dataclass(frozen=True)
class NBAPropObservation:
    evidence: NBAPregamePlayerEvidence
    stat_type: str
    line: float
    direction: str
    actual_box: Mapping[str, float]

    def actual_stat_value(self) -> float:
        market = canonical_nba_market(self.stat_type)
        if market == "THREE_POINTERS_MADE":
            return float(self.actual_box["three_pointers_made"])
        if market == "FANTASY_SCORE":
            return float(
                sum(float(self.actual_box.get(k, 0.0)) * w for k, w in NBA_FANTASY_WEIGHTS.items())
            )
        comps = existing_scalar.COMPONENTS_BY_STAT[market]
        return float(sum(float(self.actual_box[c]) for c in comps))


@dataclass(frozen=True)
class NBA9MarketFittedArtifact:
    artifact_id: str
    artifact_sha256: str
    model_family: str
    period_scope: str
    reused_scalar_specialist: str
    reused_fantasy_format: str
    data_provenance_tag: str
    eb_shrinkage_k: float
    dispersion_by_component: Dict[str, float]
    pace_elasticity: float
    def_rating_beta: float
    calibrators: Dict[str, PlattCalibratorArtifact]
    supported_markets: Tuple[str, ...]
    can_execute: bool = CAN_EXECUTE
    probability_publishable: bool = PROBABILITY_PUBLISHABLE
    terminal_authority: str = TERMINAL_AUTHORITY


def _eb_shrink(observed: float, prior: float, sample_games: int, k: float) -> float:
    return (sample_games * observed + k * prior) / (sample_games + k)


def project_minutes_distribution(
    ev: NBAPregamePlayerEvidence,
    n_sims: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """Two-stage minutes regime mixture with blowout-rest vs role-demotion separation."""
    # Do not treat L5 minute drops caused by winning blowouts as role demotions
    if ev.l5_minutes_avg < ev.season_minutes_avg and ev.l5_blowout_games >= 2:
        effective_l5 = max(ev.l5_minutes_avg, ev.season_minutes_avg * 0.96)
    else:
        effective_l5 = ev.l5_minutes_avg

    base_mu = 0.65 * ev.season_minutes_avg + 0.35 * effective_l5
    if ev.is_elimination_or_cup_final and ev.is_starter:
        base_mu = min(43.0, base_mu + 2.8)
        minutes_std = 2.1
    else:
        minutes_std = 2.8 if ev.is_starter else 4.2

    sim_margin = rng.normal(ev.expected_team_margin, max(ev.margin_std, 4.0), size=n_sims)
    is_blowout = np.abs(sim_margin) >= 17.5
    is_ot = (~is_blowout) & (rng.random(n_sims) < np.clip(ev.overtime_prob, 0.0, 0.25))
    is_foul = rng.random(n_sims) < np.clip(ev.foul_trouble_prob, 0.0, 0.35)

    mins = rng.normal(base_mu, minutes_std, size=n_sims)
    if ev.is_starter:
        mins -= np.where(is_blowout, rng.uniform(4.5, 9.5, size=n_sims), 0.0)
    else:
        # Bench reserves gain garbage-time upside in blowouts
        mins += np.where(is_blowout, rng.uniform(2.0, 6.5, size=n_sims), 0.0)
    mins -= np.where(is_foul, rng.uniform(3.0, 6.5, size=n_sims), 0.0)
    mins += np.where(is_ot, rng.uniform(3.5, 5.0, size=n_sims), 0.0)
    return np.clip(mins, 4.0, 48.0 + np.where(is_ot, 5.0, 0.0))


def _sample_nb(u: np.ndarray, mu: np.ndarray, alpha: float) -> np.ndarray:
    mu_safe = np.clip(mu, 1e-4, None)
    r = 1.0 / max(alpha, 1e-3)
    p = r / (r + mu_safe)
    return nbinom.ppf(np.clip(u, 1e-7, 1.0 - 1e-7), r, p).astype(float)


def simulate_joint_box_draws(
    ev: NBAPregamePlayerEvidence,
    eb_shrinkage_k: float,
    dispersion: Mapping[str, float],
    pace_elasticity: float,
    def_rating_beta: float,
    n_sims: int = 4000,
    seed: int = 42,
) -> Dict[str, np.ndarray]:
    """Simulate coherent 7-component box draws guaranteeing 3 * 3PM <= PTS identically."""
    ev.validate()
    rng = np.random.default_rng(seed)
    mins = project_minutes_distribution(ev, n_sims=n_sims, rng=rng)
    pace_factor = (ev.expected_game_pace / 99.0) ** pace_elasticity
    def_factor = math.exp(-def_rating_beta * ev.opponent_def_rating_z)
    usage_factor = max(0.70, 1.0 + ev.on_off_usage_delta)
    p_m, tpm_m, r_m, a_m = SCHEME_MULTIPLIERS.get(ev.opponent_pnr_scheme.upper(), (1.0, 1.0, 1.0, 1.0))

    pts_r = _eb_shrink(ev.pts_per_min, ev.prior_pts_per_min, ev.sample_games, eb_shrinkage_k) * usage_factor * def_factor * p_m
    tpm_r = _eb_shrink(ev.three_pm_per_min, ev.prior_three_pm_per_min, ev.sample_games, eb_shrinkage_k) * usage_factor * def_factor * tpm_m
    reb_r = _eb_shrink(ev.reb_per_min, ev.prior_reb_per_min, ev.sample_games, eb_shrinkage_k) * r_m
    ast_r = _eb_shrink(ev.ast_per_min, ev.prior_ast_per_min, ev.sample_games, eb_shrinkage_k) * usage_factor * a_m
    stl_r = _eb_shrink(ev.stl_per_min, ev.prior_stl_per_min, ev.sample_games, eb_shrinkage_k)
    blk_r = _eb_shrink(ev.blk_per_min, ev.prior_blk_per_min, ev.sample_games, eb_shrinkage_k)
    tov_r = _eb_shrink(ev.tov_per_min, ev.prior_tov_per_min, ev.sample_games, eb_shrinkage_k) * usage_factor

    mu_tpm = mins * pace_factor * tpm_r
    mu_other_pts = np.maximum(0.05, mins * pace_factor * pts_r - 3.0 * mu_tpm)
    mu_reb = mins * pace_factor * reb_r
    mu_ast = mins * pace_factor * ast_r
    mu_stl = mins * pace_factor * stl_r
    mu_blk = mins * pace_factor * blk_r
    mu_tov = mins * pace_factor * tov_r

    z = rng.multivariate_normal(np.zeros(7), BASE_COMPONENT_CORR, size=n_sims)
    u = norm.cdf(z)

    sim_other = _sample_nb(u[:, 0], mu_other_pts, dispersion["other_pts"])
    sim_3pm = _sample_nb(u[:, 1], mu_tpm, dispersion["three_pointers_made"])
    sim_pts = sim_other + 3.0 * sim_3pm
    sim_reb = _sample_nb(u[:, 2], mu_reb, dispersion["rebounds"])
    sim_ast = _sample_nb(u[:, 3], mu_ast, dispersion["assists"])
    sim_stl = _sample_nb(u[:, 4], mu_stl, dispersion["steals"])
    sim_blk = _sample_nb(u[:, 5], mu_blk, dispersion["blocks"])
    sim_tov = _sample_nb(u[:, 6], mu_tov, dispersion["turnovers"])

    return {
        "points": sim_pts,
        "rebounds": sim_reb,
        "assists": sim_ast,
        "three_pointers_made": sim_3pm,
        "steals": sim_stl,
        "blocks": sim_blk,
        "turnovers": sim_tov,
        "minutes": mins,
    }


def extract_market_draws(joint_draws: Mapping[str, np.ndarray], stat_type: str) -> np.ndarray:
    market = canonical_nba_market(stat_type)
    if market == "THREE_POINTERS_MADE":
        return joint_draws["three_pointers_made"]
    if market == "FANTASY_SCORE":
        total = np.zeros_like(joint_draws["points"], dtype=float)
        for comp, weight in NBA_FANTASY_WEIGHTS.items():
            total = total + weight * joint_draws[comp]
        return total
    comps = existing_scalar.COMPONENTS_BY_STAT[market]
    total = np.zeros_like(joint_draws["points"], dtype=float)
    for comp in comps:
        total = total + joint_draws[comp]
    return total


def fit_nba_9market_specialist(
    observations: Sequence[NBAPropObservation],
    data_provenance_tag: str = "FIXTURE_CONTRACT_VALIDATION_ONLY",
    n_sims: int = 2500,
    seed: int = 42,
) -> Tuple[NBA9MarketFittedArtifact, Dict[str, HoldoutMetrics]]:
    """Chronologically fit, calibrate (unpooled market x direction), and validate all 9 NBA markets."""
    if not observations:
        raise ChronologicalValidationError("EMPTY_DATASET", "No NBA prop observations supplied")

    # Enforce strict pregame chronology across all observations before splitting
    parsed_times: Dict[int, datetime] = {}
    for idx, obs in enumerate(observations):
        _, start_dt = obs.evidence.validate()
        canonical_nba_market(obs.stat_type)
        if obs.direction.upper() not in {"MORE", "LESS"}:
            raise ChronologicalValidationError("INVALID_DIRECTION", f"Invalid direction {obs.direction!r}")
        if not math.isfinite(obs.line) or obs.line <= 0.0:
            raise ChronologicalValidationError("INVALID_LINE", f"Invalid line {obs.line!r}")
        parsed_times[id(obs)] = start_dt

    train_rows, cal_rows, holdout_rows, _ = split_chronological_with_embargo(
        observations,
        event_time_fn=lambda o: parsed_times[id(o)],
        train_frac=0.55,
        cal_frac=0.25,
        embargo_hours=6,
    )

    # Fit dispersion parameters by method-of-moments strictly on Train split
    dispersion: Dict[str, float] = {}
    for comp_key, box_key in (
        ("other_pts", "points"),
        ("three_pointers_made", "three_pointers_made"),
        ("rebounds", "rebounds"),
        ("assists", "assists"),
        ("steals", "steals"),
        ("blocks", "blocks"),
        ("turnovers", "turnovers"),
    ):
        vals = np.array(
            [
                max(0.0, float(r.actual_box["points"]) - 3.0 * float(r.actual_box["three_pointers_made"]))
                if comp_key == "other_pts"
                else float(r.actual_box.get(box_key, 0.0))
                for r in train_rows
            ],
            dtype=float,
        )
        mean_v = max(float(np.mean(vals)), 0.25)
        var_v = float(np.var(vals))
        alpha_hat = max(0.02, min(0.35, (var_v - mean_v) / (mean_v ** 2)))
        dispersion[comp_key] = round(alpha_hat, 6)

    eb_k = 6.0
    pace_el = 0.85
    def_beta = 0.045

    # Fit unpooled Platt calibrators per (market, direction) strictly on Calibrate split
    cal_buckets: Dict[str, Tuple[List[float], List[float]]] = {}
    for idx, obs in enumerate(cal_rows):
        market = canonical_nba_market(obs.stat_type)
        direction = obs.direction.upper()
        draws = extract_market_draws(
            simulate_joint_box_draws(obs.evidence, eb_k, dispersion, pace_el, def_beta, n_sims=n_sims, seed=seed + idx),
            market,
        )
        actual = obs.actual_stat_value()
        if abs(actual - obs.line) < 1e-9:
            continue
        raw_p = float(np.mean(draws > obs.line)) if direction == "MORE" else float(np.mean(draws < obs.line))
        y = 1.0 if ((direction == "MORE" and actual > obs.line) or (direction == "LESS" and actual < obs.line)) else 0.0
        stratum = f"{market}__{direction}"
        cal_buckets.setdefault(stratum, ([], []))
        cal_buckets[stratum][0].append(raw_p)
        cal_buckets[stratum][1].append(y)

    calibrators: Dict[str, PlattCalibratorArtifact] = {
        stratum: fit_platt_calibrator(stratum, ps, ys) for stratum, (ps, ys) in sorted(cal_buckets.items())
    }

    artifact_payload = {
        "model_family": MODEL_FAMILY,
        "period_scope": PERIOD_SCOPE,
        "reused_scalar_specialist": REUSED_SCALAR_SPECIALIST,
        "reused_fantasy_format": REUSED_FANTASY_ARTIFACT_FORMAT,
        "data_provenance_tag": data_provenance_tag,
        "eb_shrinkage_k": eb_k,
        "dispersion_by_component": dispersion,
        "pace_elasticity": pace_el,
        "def_rating_beta": def_beta,
        "calibrator_digests": {k: v.calibrator_sha256 for k, v in calibrators.items()},
        "supported_markets": list(NBA_9_MARKETS),
        "can_execute": CAN_EXECUTE,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    sha = canonical_sha256(artifact_payload)
    artifact = NBA9MarketFittedArtifact(
        artifact_id=f"{MODEL_FAMILY}_{sha[:12]}",
        artifact_sha256=sha,
        model_family=MODEL_FAMILY,
        period_scope=PERIOD_SCOPE,
        reused_scalar_specialist=REUSED_SCALAR_SPECIALIST,
        reused_fantasy_format=REUSED_FANTASY_ARTIFACT_FORMAT,
        data_provenance_tag=data_provenance_tag,
        eb_shrinkage_k=eb_k,
        dispersion_by_component=dispersion,
        pace_elasticity=pace_el,
        def_rating_beta=def_beta,
        calibrators=calibrators,
        supported_markets=NBA_9_MARKETS,
    )

    # Evaluate untouched chronological holdout stratified by market x direction
    holdout_by_stratum: Dict[str, List[Dict[str, Any]]] = {}
    all_holdout_rows: List[Dict[str, Any]] = []
    for idx, obs in enumerate(holdout_rows):
        pred = score_nba_9market_prop(artifact, obs.evidence, obs.stat_type, obs.line, obs.direction, n_sims=n_sims, seed=seed + 10000 + idx)
        actual = obs.actual_stat_value()
        direction = obs.direction.upper()
        is_push = abs(actual - obs.line) < 1e-9
        y = 1.0 if ((direction == "MORE" and actual > obs.line) or (direction == "LESS" and actual < obs.line)) else 0.0
        row = {
            "calibrated_probability": pred["calibrated_probability"],
            "calibrated_lower_bound": pred["calibrated_probability_lower_bound"],
            "outcome": y,
            "is_push": is_push,
            "abstained": False,
            "sim_draws": pred["_sim_draws"],
            "actual_value": actual,
        }
        stratum = f"{canonical_nba_market(obs.stat_type)}__{direction}"
        holdout_by_stratum.setdefault(stratum, []).append(row)
        all_holdout_rows.append(row)

    metrics: Dict[str, HoldoutMetrics] = {
        "ALL": evaluate_holdout_predictions("ALL", all_holdout_rows, seed=seed),
        **{k: evaluate_holdout_predictions(k, v, seed=seed) for k, v in sorted(holdout_by_stratum.items())},
    }
    return artifact, metrics


def score_nba_9market_prop(
    artifact: NBA9MarketFittedArtifact,
    evidence: NBAPregamePlayerEvidence,
    stat_type: str,
    line: float,
    direction: str,
    n_sims: int = 4000,
    seed: int = 42,
) -> Dict[str, Any]:
    if artifact.period_scope != PERIOD_SCOPE:
        raise ChronologicalValidationError("PERIOD_SCOPE_MISMATCH", "Artifact period_scope must be FULL_GAME")
    market = canonical_nba_market(stat_type)
    side = str(direction or "").strip().upper()
    if side not in {"MORE", "LESS"}:
        raise ChronologicalValidationError("INVALID_DIRECTION", f"Direction must be MORE or LESS, got {direction!r}")
    if not math.isfinite(line) or line <= 0.0:
        raise ChronologicalValidationError("INVALID_LINE", f"Line must be finite > 0, got {line!r}")

    stratum = f"{market}__{side}"
    if stratum not in artifact.calibrators:
        raise ChronologicalValidationError(
            "EXACT_STRATUM_CALIBRATOR_MISSING",
            f"Missing unpooled calibrator for {stratum}",
        )

    joint = simulate_joint_box_draws(
        evidence,
        eb_shrinkage_k=artifact.eb_shrinkage_k,
        dispersion=artifact.dispersion_by_component,
        pace_elasticity=artifact.pace_elasticity,
        def_rating_beta=artifact.def_rating_beta,
        n_sims=n_sims,
        seed=seed,
    )
    draws = extract_market_draws(joint, market)
    p_more = float(np.mean(draws > line))
    p_push = float(np.mean(np.abs(draws - line) < 1e-9))
    p_less = float(np.mean(draws < line))
    raw_p = p_more if side == "MORE" else p_less
    epistemic_pen = 0.03 / math.sqrt(max(evidence.sample_games, 1))
    cal_p, lb, ub = artifact.calibrators[stratum].calibrate(raw_p, epistemic_penalty=epistemic_pen)

    return {
        "event_id": evidence.event_id,
        "player_id": evidence.player_id,
        "stat_type": market,
        "period_scope": PERIOD_SCOPE,
        "line": float(line),
        "direction": side,
        "artifact_id": artifact.artifact_id,
        "artifact_sha256": artifact.artifact_sha256,
        "calibrator_id": artifact.calibrators[stratum].calibrator_id,
        "p_more_raw": p_more,
        "p_push_raw": p_push,
        "p_less_raw": p_less,
        "raw_probability": raw_p,
        "calibrated_probability": cal_p,
        "calibrated_probability_lower_bound": lb,
        "calibrated_probability_upper_bound": ub,
        "projected_mean": float(np.mean(draws)),
        "projected_std": float(np.std(draws)),
        "can_execute": CAN_EXECUTE,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
        "_sim_draws": draws,
    }
