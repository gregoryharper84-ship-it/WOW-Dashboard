from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import numpy as np
from scipy.stats import nbinom

from v17 import nhl_player_box_outcome_research as existing_nhl_box
from v17 import nhl_starter_goalie_confirmation as existing_nhl_goalie
from v17.nba_chunk2.chronological_validator import (
    CAN_EXECUTE,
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

MODEL_FAMILY = "NHL_PLAYER_PROP_6MARKET_WORKLOAD_CHALLENGER_V1"
REUSED_NHL_GOALIE_AUTHORITY = existing_nhl_goalie.OFFICIAL_AUTHORITY
REUSED_NHL_SKATER_STATS = existing_nhl_box.SKATER_STATS
REUSED_NHL_GOALIE_STATS = existing_nhl_box.GOALIE_STATS

NHL_6_MARKETS: Tuple[str, ...] = ("ASSISTS", "BLOCKED_SHOTS", "GOALIE_SAVES", "GOALS", "POINTS", "SHOTS_ON_GOAL")
FORBIDDEN_NONCOMMERCIAL_SOURCES = frozenset({"MONEYPUCK_FREE", "MONEYPUCK"})


@dataclass(frozen=True)
class NHLPregamePlayerEvidence:
    event_id: str
    player_id: str
    team_id: str
    opponent_team_id: str
    position_group: str
    captured_at_utc: str
    event_start_time_utc: str
    data_source_id: str
    availability_verified: bool
    line_combo_verified: bool
    starting_goalie_confirmed: bool
    opposing_starting_goalie_id: str
    team_starting_goalie_id: str
    ev_toi_proj: float
    pp_toi_proj: float
    pp_unit: int
    sog_per_60: float
    goal_conv_rate: float
    assists_per_60: float
    blocks_per_60: float
    opp_shots_against_factor: float
    opp_goalie_sv_pct: float
    goalie_expected_shots_faced: float = 0.0
    goalie_expected_sv_pct: float = 0.908

    def material_state_digest(self) -> str:
        return canonical_sha256({
            "event_id": self.event_id, "player_id": self.player_id, "pp_unit": self.pp_unit,
            "opp_goalie": self.opposing_starting_goalie_id, "team_goalie": self.team_starting_goalie_id,
        })

    def validate(self, stat_type: str) -> datetime:
        src = self.data_source_id.strip().upper()
        if src in FORBIDDEN_NONCOMMERCIAL_SOURCES:
            raise ChronologicalValidationError("NONCOMMERCIAL_SOURCE_FORBIDDEN", f"Source {src} cannot be used for commercial/production NHL training")
        _, sdt = assert_pregame_chronology(self.captured_at_utc, self.event_start_time_utc)
        if not self.availability_verified:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "NHL player availability unverified")
        if not self.starting_goalie_confirmed or not self.opposing_starting_goalie_id.strip() or not self.team_starting_goalie_id.strip():
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Verified starting goalies required for NHL props")
        if stat_type != "GOALIE_SAVES" and not self.line_combo_verified:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Verified NHL line combinations required for skater props")
        return sdt


@dataclass(frozen=True)
class NHLPropObservation:
    evidence: NHLPregamePlayerEvidence
    stat_type: str
    line: float
    direction: str
    actual_value: float


@dataclass(frozen=True)
class NHL6MarketFittedArtifact:
    artifact_id: str
    artifact_sha256: str
    model_family: str
    supported_markets: Tuple[str, ...]
    dispersion_by_market: Dict[str, float]
    calibrators: Dict[str, PlattCalibratorArtifact]
    data_provenance_tag: str
    can_execute: bool = CAN_EXECUTE
    probability_publishable: bool = PROBABILITY_PUBLISHABLE
    terminal_authority: str = TERMINAL_AUTHORITY


def simulate_nhl_joint_draws(ev: NHLPregamePlayerEvidence, dispersion: Mapping[str, float], n_sims: int = 2000, seed: int = 42) -> Dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    pp_boost = 1.18 if ev.pp_unit == 1 else (1.06 if ev.pp_unit == 2 else 1.0)
    toi = np.clip(rng.normal(ev.ev_toi_proj + ev.pp_toi_proj * pp_boost, 2.1, size=n_sims), 3.0, 30.0)
    mu_sog = np.clip((toi / 60.0) * ev.sog_per_60 * ev.opp_shots_against_factor, 0.05, None)
    r_sog = 1.0 / max(dispersion["SHOTS_ON_GOAL"], 0.03)
    sog = nbinom.rvs(r_sog, r_sog / (r_sog + mu_sog), random_state=rng).astype(float)

    # Physically coherent skater scoring: GOALS <= SHOTS_ON_GOAL, POINTS == GOALS + ASSISTS
    p_goal = float(np.clip(ev.goal_conv_rate * (1.0 - ev.opp_goalie_sv_pct) / 0.095, 0.01, 0.45))
    goals = rng.binomial(sog.astype(int), p_goal).astype(float)
    mu_ast = np.clip((toi / 60.0) * ev.assists_per_60 * ev.opp_shots_against_factor, 0.02, None)
    r_ast = 1.0 / max(dispersion["ASSISTS"], 0.05)
    assists = nbinom.rvs(r_ast, r_ast / (r_ast + mu_ast), random_state=rng).astype(float)
    points = goals + assists

    mu_blk = np.clip((toi / 60.0) * ev.blocks_per_60, 0.03, None)
    r_blk = 1.0 / max(dispersion["BLOCKED_SHOTS"], 0.04)
    blocks = nbinom.rvs(r_blk, r_blk / (r_blk + mu_blk), random_state=rng).astype(float)

    # Goalie workload-adjusted saves: shots_faced ~ NB, saves ~ Binomial(shots_faced, sv_pct)
    mu_sf = max(5.0, ev.goalie_expected_shots_faced * ev.opp_shots_against_factor)
    r_sf = 1.0 / max(dispersion["GOALIE_SAVES"], 0.02)
    shots_faced = nbinom.rvs(r_sf, r_sf / (r_sf + mu_sf), size=n_sims, random_state=rng)
    saves = rng.binomial(shots_faced, float(np.clip(ev.goalie_expected_sv_pct, 0.80, 0.96))).astype(float)

    return {
        "SHOTS_ON_GOAL": sog, "GOALS": goals, "ASSISTS": assists,
        "POINTS": points, "BLOCKED_SHOTS": blocks, "GOALIE_SAVES": saves,
    }


def fit_nhl_6market_specialist(
    observations: Sequence[NHLPropObservation],
    data_provenance_tag: str = "FIXTURE_CONTRACT_VALIDATION_ONLY",
    n_sims: int = 1500,
    seed: int = 42,
) -> Tuple[NHL6MarketFittedArtifact, Dict[str, HoldoutMetrics]]:
    times: Dict[int, datetime] = {}
    for o in observations:
        mkt = o.stat_type.strip().upper()
        if mkt not in NHL_6_MARKETS:
            raise ChronologicalValidationError("NHL_PROP_UNSUPPORTED_MARKET", f"Unsupported {o.stat_type!r}")
        times[id(o)] = o.evidence.validate(mkt)

    tr, cal, ho, _ = split_chronological_with_embargo(observations, lambda o: times[id(o)], 0.55, 0.25, 6)
    disp: Dict[str, float] = {}
    for mkt in NHL_6_MARKETS:
        vals = np.array([o.actual_value for o in tr if o.stat_type.upper() == mkt], dtype=float)
        mv = max(float(np.mean(vals)), 0.25) if vals.size else 1.0
        disp[mkt] = round(float(np.clip((float(np.var(vals)) - mv) / (mv ** 2), 0.03, 0.35)), 6) if vals.size >= 3 else 0.08

    buckets: Dict[str, Tuple[List[float], List[float]]] = {}
    for idx, o in enumerate(cal):
        if abs(o.actual_value - o.line) < 1e-9:
            continue
        mkt, side = o.stat_type.upper(), o.direction.upper()
        draws = simulate_nhl_joint_draws(o.evidence, disp, n_sims, seed + idx)[mkt]
        raw_p = float(np.mean(draws > o.line)) if side == "MORE" else float(np.mean(draws < o.line))
        y = 1.0 if ((side == "MORE" and o.actual_value > o.line) or (side == "LESS" and o.actual_value < o.line)) else 0.0
        buckets.setdefault(f"NHL_{mkt}__{side}", ([], []))
        buckets[f"NHL_{mkt}__{side}"][0].append(raw_p)
        buckets[f"NHL_{mkt}__{side}"][1].append(y)

    cals = {k: fit_platt_calibrator(k, ps, ys) for k, (ps, ys) in sorted(buckets.items())}
    body = {"family": MODEL_FAMILY, "markets": list(NHL_6_MARKETS), "disp": disp, "cals": {k: v.calibrator_sha256 for k, v in cals.items()}}
    sha = canonical_sha256(body)
    art = NHL6MarketFittedArtifact(
        artifact_id=f"{MODEL_FAMILY}_{sha[:12]}", artifact_sha256=sha, model_family=MODEL_FAMILY,
        supported_markets=NHL_6_MARKETS, dispersion_by_market=disp, calibrators=cals, data_provenance_tag=data_provenance_tag,
    )

    ho_b: Dict[str, List[Dict[str, Any]]] = {}
    for idx, o in enumerate(ho):
        pred = score_nhl_6market_prop(art, o.evidence, o.stat_type, o.line, o.direction, n_sims, seed + 8000 + idx)
        side = o.direction.upper()
        ho_b.setdefault(f"NHL_{o.stat_type.upper()}__{side}", []).append({
            "calibrated_probability": pred["calibrated_probability"],
            "calibrated_lower_bound": pred["calibrated_probability_lower_bound"],
            "outcome": 1.0 if ((side == "MORE" and o.actual_value > o.line) or (side == "LESS" and o.actual_value < o.line)) else 0.0,
            "is_push": abs(o.actual_value - o.line) < 1e-9, "abstained": False,
            "sim_draws": pred["_sim_draws"], "actual_value": o.actual_value,
        })
    return art, {k: evaluate_holdout_predictions(k, v) for k, v in sorted(ho_b.items())}


def score_nhl_6market_prop(
    artifact: NHL6MarketFittedArtifact, ev: NHLPregamePlayerEvidence, stat_type: str, line: float, direction: str,
    n_sims: int = 2000, seed: int = 42,
) -> Dict[str, Any]:
    mkt, side = stat_type.strip().upper(), direction.strip().upper()
    if mkt not in NHL_6_MARKETS:
        raise ChronologicalValidationError("NHL_PROP_UNSUPPORTED_MARKET", f"Unsupported {stat_type!r}")
    if side not in {"MORE", "LESS"}:
        raise ChronologicalValidationError("INVALID_DIRECTION", f"Direction must be MORE or LESS, got {direction!r}")
    try:
        line_f = float(line)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ChronologicalValidationError("INVALID_LINE", f"Line must be finite, got {line!r}") from exc
    if not math.isfinite(line_f):
        raise ChronologicalValidationError("INVALID_LINE", f"Line must be finite, got {line!r}")
    ev.validate(mkt)
    stratum = f"NHL_{mkt}__{side}"
    if stratum not in artifact.calibrators:
        raise ChronologicalValidationError("EXACT_STRATUM_CALIBRATOR_MISSING", f"Missing {stratum}")
    draws = simulate_nhl_joint_draws(ev, artifact.dispersion_by_market, n_sims, seed)[mkt]
    pm = float(np.mean(draws > line_f))
    pp = float(np.mean(np.abs(draws - line_f) < 1e-9))
    pl = float(np.mean(draws < line_f))
    raw_p = pm if side == "MORE" else pl
    cp, lb, ub = artifact.calibrators[stratum].calibrate(raw_p)
    return {
        "sport": "NHL", "event_id": ev.event_id, "player_id": ev.player_id, "stat_type": mkt, "line": line_f, "direction": side,
        "artifact_id": artifact.artifact_id, "material_state_digest": ev.material_state_digest(),
        "raw_probability": raw_p, "p_push_raw": pp, "calibrated_probability": cp,
        "calibrated_probability_lower_bound": lb, "calibrated_probability_upper_bound": ub,
        "can_execute": CAN_EXECUTE, "probability_publishable": PROBABILITY_PUBLISHABLE, "terminal_authority": TERMINAL_AUTHORITY,
        "_sim_draws": draws,
    }
