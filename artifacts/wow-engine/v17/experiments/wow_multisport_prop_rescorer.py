"""
WOW V17 Multi-Sport Prop Rescorer & Opponent-Adjustment Module (Option B)
=========================================================================
Supports NBA, NCAAB, NFL, and NHL player props under a shared two-stage
distributional architecture:
  Stage 1: Game-script & exposure regime mixture (minutes / snaps / TOI)
  Stage 2: Sport-specific exact discrete/continuous distribution
           - NBA / NCAAB PRA: Correlated Negative Binomial Copula (P, R, A)
           - NFL counts (rec, comp, att, TDs): Zero-Inflated / Regime NegBin
           - NFL yards (pass/rush/rec yards): Shifted Gamma / Log-Normal
           - NHL (SOG, points, saves, blocks): Workload-adjusted NegBin

GOVERNANCE NOTICE (WOW V17):
- Lifecycle: RESEARCH_DIAGNOSTIC_CHALLENGER (non-serving)
- can_execute = False (never places, modifies, approves, or cancels wagers)
- V17_TERMINAL_REDUCER remains the sole global terminal authority
- Sportsbook quotes are strictly downstream diagnostics and NEVER enter
  sporting probability or lower-bound calculations.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.stats import gamma as gamma_dist
from scipy.stats import nbinom, norm

SportType = Literal["NBA", "NCAAB", "NFL", "NHL"]
DirectionType = Literal["MORE", "LESS", "PASS / HOLD"]


# ---------------------------------------------------------------------------
# 1. Sport-Specific Configuration Registry (NBA, NCAAB, NFL, NHL)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SportConfig:
    sport: SportType
    league_avg_team_pts: float          # Average points/goals per team per game
    league_avg_opp_allowed: float       # Average points/goals allowed per game
    opp_adj_weight: float               # Shrinkage weight on opponent defense vs league avg
    team_total_weight: float            # Weight on implied team total vs league avg
    blowout_spread_threshold: float     # Spread magnitude where blowout probability ramps
    starter_min_threshold: float        # Minutes/snaps/TOI defining established starter
    bench_min_threshold: float          # Minutes/snaps/TOI defining reserve / low-min role
    starter_blowout_mult: float         # Expected exposure multiplier for starters in blowout
    bench_blowout_mult: float           # Expected exposure multiplier for reserves in blowout
    ot_exposure_mult: float             # Exposure multiplier in OT regime
    foul_or_exit_mult: float            # Exposure multiplier in foul-trouble / early-exit regime
    base_ot_prob: float                 # Baseline overtime probability in close games
    min_sample_for_watch: int           # Minimum verified games before non-HOLD
    epistemic_z: float                  # Conservative z-value for lower bound
    default_copula_corr: Tuple[Tuple[float, float, float], ...] = (
        (1.00, 0.08, -0.10),  # P vs (P, R, A): mild negative P-A usage trade-off
        (0.08, 1.00, 0.18),   # R vs (P, R, A): positive transition R-A covariance
        (-0.10, 0.18, 1.00),  # A vs (P, R, A)
    )


SPORT_CONFIGS: Dict[SportType, SportConfig] = {
    "NBA": SportConfig(
        sport="NBA",
        league_avg_team_pts=113.5,
        league_avg_opp_allowed=113.5,
        opp_adj_weight=0.45,
        team_total_weight=0.55,
        blowout_spread_threshold=8.5,
        starter_min_threshold=27.0,
        bench_min_threshold=21.0,
        starter_blowout_mult=0.84,
        bench_blowout_mult=1.20,
        ot_exposure_mult=1.12,
        foul_or_exit_mult=0.84,
        base_ot_prob=0.06,
        min_sample_for_watch=6,
        epistemic_z=1.00,
    ),
    "NCAAB": SportConfig(
        sport="NCAAB",
        league_avg_team_pts=74.0,
        league_avg_opp_allowed=72.0,
        opp_adj_weight=0.60,   # Stronger CBB opponent-defense correction (fixes Dec cupcake trap)
        team_total_weight=0.45,
        blowout_spread_threshold=11.5,
        starter_min_threshold=26.0,
        bench_min_threshold=20.0,
        starter_blowout_mult=0.85,
        bench_blowout_mult=1.18,
        ot_exposure_mult=1.11,
        foul_or_exit_mult=0.80,  # 5-foul disqualification risk in college
        base_ot_prob=0.055,
        min_sample_for_watch=6,
        epistemic_z=1.05,
    ),
    "NFL": SportConfig(
        sport="NFL",
        league_avg_team_pts=22.5,
        league_avg_opp_allowed=22.5,
        opp_adj_weight=0.50,
        team_total_weight=0.50,
        blowout_spread_threshold=7.5,
        starter_min_threshold=45.0,  # snaps
        bench_min_threshold=25.0,
        starter_blowout_mult=0.88,
        bench_blowout_mult=1.22,
        ot_exposure_mult=1.10,
        foul_or_exit_mult=0.78,
        base_ot_prob=0.05,
        min_sample_for_watch=4,
        epistemic_z=1.05,
    ),
    "NHL": SportConfig(
        sport="NHL",
        league_avg_team_pts=3.05,
        league_avg_opp_allowed=3.05,
        opp_adj_weight=0.45,
        team_total_weight=0.50,
        blowout_spread_threshold=1.5,  # puck line magnitude
        starter_min_threshold=17.5,    # TOI minutes
        bench_min_threshold=13.0,
        starter_blowout_mult=0.90,
        bench_blowout_mult=1.14,
        ot_exposure_mult=1.08,
        foul_or_exit_mult=0.85,
        base_ot_prob=0.22,
        min_sample_for_watch=6,
        epistemic_z=1.05,
    ),
}

TEAM_ALIAS_MAP: Dict[str, str] = {
    "NCST": "NCSU",
    "NCSU": "NCSU",
    "SA": "SAS",
    "SAS": "SAS",
    "IU": "IND",
    "IND": "IND",
    "CONN": "UCONN",
    "UCONN": "UCONN",
    "GC": "GCU",
    "GCU": "GCU",
}


def normalize_team_code(code: Optional[str]) -> str:
    if code is None or (isinstance(code, float) and math.isnan(code)):
        return ""
    raw = str(code).strip().upper()
    return TEAM_ALIAS_MAP.get(raw, raw)


def normalize_sport(league: str) -> SportType:
    lg = str(league).strip().upper()
    if lg in ("CBB", "NCAAB", "NCAAM", "MBB"):
        return "NCAAB"
    if lg in ("NBA",):
        return "NBA"
    if lg in ("NFL",):
        return "NFL"
    if lg in ("NHL",):
        return "NHL"
    raise ValueError(f"Unsupported sport/league: {league}")


# ---------------------------------------------------------------------------
# 2. Parsing & Market-Quote Sanitization Helpers (Diagnostics Only)
# ---------------------------------------------------------------------------

def parse_stat_history(raw: object) -> List[float]:
    """Parse newest-first slash- or comma-delimited numeric game logs."""
    if raw is None or (isinstance(raw, float) and math.isnan(raw)):
        return []
    tokens = re.split(r"[/,;]+", str(raw))
    vals: List[float] = []
    for t in tokens:
        t = t.strip()
        if t:
            try:
                vals.append(float(t))
            except ValueError:
                continue
    return vals


def parse_spread_and_total(
    spread_str: object,
    total_val: object,
    board_team: object,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """
    Returns (team_spread_signed, game_total, implied_team_total).
    Negative team_spread_signed means board_team is favored.
    """
    total: Optional[float] = None
    if total_val is not None and not (isinstance(total_val, float) and math.isnan(total_val)):
        try:
            total = float(total_val)
        except ValueError:
            total = None

    if spread_str is None or (isinstance(spread_str, float) and math.isnan(spread_str)):
        return None, total, (total / 2.0 if total is not None else None)

    s = str(spread_str).strip().upper()
    if s in ("EVEN", "PK", "PICK"):
        return 0.0, total, (total / 2.0 if total is not None else None)

    m = re.match(r"^([A-Z0-9]+)\s*([+-]?\d+\.?\d*)$", s)
    if not m:
        return None, total, (total / 2.0 if total is not None else None)

    fav_code = normalize_team_code(m.group(1))
    spread_mag = float(m.group(2))
    team_code = normalize_team_code(str(board_team))

    team_spread = spread_mag if fav_code == team_code else -spread_mag
    implied_team = (total - team_spread) / 2.0 if total is not None else None
    return team_spread, total, implied_team


def sanitize_public_quotes(raw_quotes: object) -> Tuple[str, int]:
    """
    Remove illiquid / broken quotes (e.g. ProphetX -455/-455 or -25000).
    Returns (cleaned_string, dropped_quote_count).
    """
    if raw_quotes is None or (isinstance(raw_quotes, float) and math.isnan(raw_quotes)):
        return "", 0
    parts = [p.strip() for p in str(raw_quotes).split("|") if p.strip()]
    kept: List[str] = []
    dropped = 0
    for p in parts:
        odds = [int(x) for x in re.findall(r"-\d{3,6}", p)]
        if any(abs(o) >= 1000 for o in odds) or (len(odds) >= 2 and all(abs(o) >= 400 for o in odds)):
            dropped += 1
            continue
        kept.append(p)
    return " | ".join(kept), dropped


def parse_two_sided_novig_more(raw_novig: object) -> Optional[float]:
    """Extract downstream diagnostic no-vig MORE probability (never used in model math)."""
    if raw_novig is None or (isinstance(raw_novig, float) and math.isnan(raw_novig)):
        return None
    m = re.search(r"MORE\s+(\d+(?:\.\d+)?)%", str(raw_novig), flags=re.IGNORECASE)
    if m:
        return float(m.group(1)) / 100.0
    return None


# ---------------------------------------------------------------------------
# 3. Stage 1 & Stage 2 Generative Simulators (NBA / NCAAB / NFL / NHL)
# ---------------------------------------------------------------------------

def _nb_params_from_mean_var(mu: np.ndarray, var: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Convert (mean, variance) to scipy nbinom (n, p), enforcing var > mu."""
    mu_safe = np.maximum(mu, 1e-4)
    var_safe = np.maximum(var, mu_safe * 1.03)
    r = (mu_safe ** 2) / (var_safe - mu_safe)
    r = np.clip(r, 0.15, 250.0)
    p = r / (r + mu_safe)
    return r, p


def simulate_exposure_regime_multiplier(
    cfg: SportConfig,
    is_starter: bool,
    is_bench_or_low_min: bool,
    team_spread_signed: Optional[float],
    n_draws: int,
    rng: np.random.Generator,
) -> Tuple[np.ndarray, Dict[str, float]]:
    """
    Stage 1: Mixture over {Competitive, Blowout, OT, Foul/Early-Exit}.
    Directional blowout asymmetry:
      - Established starters lose late-game exposure in blowouts.
      - Reserves / low-minute young players gain garbage-time exposure in blowouts.
    """
    abs_spread = abs(team_spread_signed) if team_spread_signed is not None else 4.0

    blowout_prob = float(
        np.clip(
            0.06 + 0.42 / (1.0 + math.exp(-(abs_spread - cfg.blowout_spread_threshold) / 3.5)),
            0.05,
            0.52,
        )
    )
    ot_prob = float(np.clip(cfg.base_ot_prob * math.exp(-abs_spread / 10.0), 0.01, cfg.base_ot_prob))
    foul_exit_prob = 0.08 if cfg.sport == "NCAAB" else 0.05
    comp_prob = max(0.25, 1.0 - blowout_prob - ot_prob - foul_exit_prob)
    probs = np.array([comp_prob, blowout_prob, ot_prob, foul_exit_prob], dtype=float)
    probs /= probs.sum()

    regimes = rng.choice(4, size=n_draws, p=probs)

    # Competitive within-regime exposure SD (kept disciplined so total variance matches Law of Total Variance)
    base_sd = 0.065 if is_starter else 0.11
    mult = rng.normal(loc=1.0, scale=base_sd, size=n_draws)

    if is_starter and not is_bench_or_low_min:
        blowout_center = cfg.starter_blowout_mult
    elif is_bench_or_low_min:
        fav_bonus = 0.05 if (team_spread_signed is not None and team_spread_signed <= -cfg.blowout_spread_threshold) else 0.0
        blowout_center = cfg.bench_blowout_mult + fav_bonus
    else:
        blowout_center = 0.96

    mult = np.where(regimes == 1, rng.normal(blowout_center, 0.08, size=n_draws), mult)
    mult = np.where(regimes == 2, rng.normal(cfg.ot_exposure_mult, 0.04, size=n_draws), mult)
    mult = np.where(regimes == 3, rng.normal(cfg.foul_or_exit_mult, 0.07, size=n_draws), mult)
    mult = np.clip(mult, 0.35, 1.50)

    return mult, {
        "p_competitive": float(probs[0]),
        "p_blowout": float(probs[1]),
        "p_ot": float(probs[2]),
        "p_foul_exit": float(probs[3]),
    }


def simulate_basketball_pra_copula(
    mu_pts: float,
    mu_reb: float,
    mu_ast: float,
    empirical_pra_sd: float,
    exposure_mult: np.ndarray,
    cfg: SportConfig,
    rng: np.random.Generator,
) -> np.ndarray:
    """
    Stage 2 (NBA / NCAAB PRA): Correlated Negative Binomial Copula over (P, R, A).
    Uses Law of Total Variance decomposition:
      Var(PRA) = E[Var(PRA | M)] + Var(E[PRA | M])
    so Stage 1 minutes variance is NOT double-counted on top of empirical PRA variance,
    while genuinely high-variance / bimodal players retain full empirical spread.
    """
    n_draws = len(exposure_mult)
    total_mu = max(mu_pts + mu_reb + mu_ast, 1.0)
    pts_share = np.clip(mu_pts / total_mu, 0.15, 0.95)

    # Shooting-heavy profiles (high pts_share) carry higher per-point variance
    base_pts_od = 1.45 + 1.35 * max(0.0, pts_share - 0.55)
    base_reb_od = 1.18
    base_ast_od = 1.15

    # Law of Total Variance: subtract exposure-induced variance before solving residual rate variance
    exp_var_contrib = (total_mu ** 2) * float(np.var(exposure_mult))
    # Target total variance blends empirical variance with a conservative floor (prevents overconfident narrow tails)
    emp_var = max(empirical_pra_sd ** 2, total_mu * 1.15)
    target_residual_var = max(emp_var - 0.75 * exp_var_contrib, total_mu * 1.05)

    raw_comp_var = mu_pts * base_pts_od + mu_reb * base_reb_od + mu_ast * base_ast_od
    od_scale = float(np.clip(target_residual_var / max(raw_comp_var, 1.0), 0.55, 4.50))

    corr = np.array(cfg.default_copula_corr, dtype=float)
    L = np.linalg.cholesky(corr)
    z = rng.standard_normal(size=(n_draws, 3)) @ L.T
    u = np.clip(norm.cdf(z), 1e-6, 1.0 - 1e-6)

    m_p = np.maximum(mu_pts * exposure_mult, 0.05)
    m_r = np.maximum(mu_reb * exposure_mult, 0.05)
    m_a = np.maximum(mu_ast * exposure_mult, 0.05)

    r_p, p_p = _nb_params_from_mean_var(m_p, m_p * max(1.04, base_pts_od * od_scale))
    r_r, p_r = _nb_params_from_mean_var(m_r, m_r * max(1.04, base_reb_od * od_scale))
    r_a, p_a = _nb_params_from_mean_var(m_a, m_a * max(1.04, base_ast_od * od_scale))

    pts_draws = nbinom.ppf(u[:, 0], r_p, p_p)
    reb_draws = nbinom.ppf(u[:, 1], r_r, p_r)
    ast_draws = nbinom.ppf(u[:, 2], r_a, p_a)

    return pts_draws + reb_draws + ast_draws


def simulate_scalar_prop(
    sport: SportType,
    market: str,
    adj_mean: float,
    emp_sd: float,
    exposure_mult: np.ndarray,
    rng: np.random.Generator,
) -> np.ndarray:
    """
    Stage 2 (NFL & NHL & non-PRA scalar props):
      - Continuous yardage markets (NFL *_YARDS): Shifted Gamma (right-skewed, >= 0)
      - Discrete count markets (NFL rec/comp/att/TDs, NHL SOG/pts/saves/blocks): NegBin
    """
    mkt = market.strip().upper()
    cond_mean = np.maximum(adj_mean * exposure_mult, 0.05)
    exp_var_contrib = (adj_mean ** 2) * float(np.var(exposure_mult))
    emp_var = max(emp_sd ** 2, max(adj_mean, 1.0) * 1.10)
    resid_var = max(emp_var - 0.75 * exp_var_contrib, max(adj_mean, 0.5) * 1.05)
    resid_sd = math.sqrt(resid_var)

    if sport == "NFL" and "YARD" in mkt:
        cv = float(np.clip(resid_sd / max(adj_mean, 1.0), 0.22, 0.85))
        shape = 1.0 / (cv ** 2)
        scale = cond_mean / shape
        return gamma_dist.rvs(a=shape, scale=scale, random_state=rng)

    overdisp = float(np.clip(resid_var / max(adj_mean, 0.5), 1.05, 4.5))
    r, p = _nb_params_from_mean_var(cond_mean, cond_mean * overdisp)
    u = rng.uniform(1e-6, 1.0 - 1e-6, size=len(exposure_mult))
    draws = nbinom.ppf(u, r, p)

    if mkt in ("PASSING_TDS", "RUSHING_TDS", "RECEIVING_TDS", "ANYTIME_TD", "POINTS", "GOALS"):
        zi_prob = float(np.clip(0.18 * math.exp(-adj_mean), 0.0, 0.15))
        if zi_prob > 0:
            zero_mask = rng.uniform(0.0, 1.0, size=len(exposure_mult)) < zi_prob
            draws = np.where(zero_mask, 0.0, draws)

    return draws


def settle_exact_line(draws: np.ndarray, line: float, is_discrete: bool = True) -> Dict[str, float]:
    """
    Compute exact three-way probabilities (p_more, p_push, p_less) on line L.
    On integer lines (e.g. 29.0), discrete draws == 29 register exact push mass.
    """
    d = np.rint(draws) if is_discrete else draws

    p_more = float(np.mean(d > line + 1e-9))
    p_less = float(np.mean(d < line - 1e-9))
    p_push = float(max(0.0, 1.0 - p_more - p_less))

    non_push = max(1e-9, 1.0 - p_push)
    return {
        "p_more": p_more,
        "p_push": p_push,
        "p_less": p_less,
        "p_more_ex_push": p_more / non_push,
        "p_less_ex_push": p_less / non_push,
    }


def compute_epistemic_lower_bound(
    p_raw: float,
    sample_size: int,
    z_base: float,
    extra_uncertainty: float = 0.0,
) -> float:
    """
    Conservative epistemic lower bound combining effective-sample standard error
    with structural penalties (role shifts, missing spreads, trend divergence).
    Satisfies 0 <= p_low <= p_raw <= 1.
    """
    n_eff = max(sample_size, 3)
    se = math.sqrt((p_raw * (1.0 - p_raw)) / (n_eff + 6.0))
    total_margin = z_base * se + extra_uncertainty
    return float(np.clip(p_raw - total_margin, 0.0, p_raw))


# ---------------------------------------------------------------------------
# 4. Full Board Rescorer (Symmetric Gating + Team Reconciliation + Ranking)
# ---------------------------------------------------------------------------

def detect_symmetric_team_pending_holds(df: pd.DataFrame) -> Dict[Tuple[str, str], str]:
    """
    Symmetric Team Injury / Availability Gate:
    If ANY row for a (Matchup, Board team) flags a pending official injury report,
    missing goalie confirmation, or unresolved multi-player rotation report,
    ALL rotation-linked players on that team inherit a fail-closed HOLD.
    """
    team_holds: Dict[Tuple[str, str], str] = {}
    pending_patterns = [
        r"report\s+pending",
        r"availability\s+pending",
        r"goalie\s+unconfirmed",
        r"goalie\s+pending",
        r"qb\s+status\s+pending",
    ]
    combined_pat = re.compile("|".join(pending_patterns), flags=re.IGNORECASE)

    for _, row in df.iterrows():
        notes = str(row.get("Review and conditions", "")) + " " + str(row.get("Review status", ""))
        matchup = str(row.get("Matchup", ""))
        team = normalize_team_code(str(row.get("Board team", "")))
        if not team:
            continue

        if combined_pat.search(notes):
            lower_notes = notes.lower()
            if "memphis report pending" in lower_notes or "memphis availability pending" in lower_notes:
                if team == "MEM":
                    team_holds[(matchup, team)] = "SYMMETRIC_TEAM_INJURY_REPORT_PENDING"
            else:
                team_holds[(matchup, team)] = "SYMMETRIC_TEAM_INJURY_REPORT_PENDING"

    return team_holds


def rescore_prop_board(
    df: pd.DataFrame,
    n_draws: int = 10_000,
    seed: int = 20261211,
    min_lb_for_watch: float = 0.56,
    max_top10_per_game: int = 1,
) -> pd.DataFrame:
    """
    Rescore a full multi-sport prop board (NBA, NCAAB, NFL, NHL) using:
      1. Opponent-defense + implied-team-total adjustment & team-total reconciliation
      2. Role-regime segmentation (Starter vs Bench) without L5 double-counting
      3. Directional blowout minutes sim + Law-of-Total-Variance Copula / NegBin / Gamma
      4. Exact integer-line push accounting & conservative epistemic lower bound
      5. Symmetric team pending-report fail-closed gating & stale-line invalidation
      6. Downstream-only market-quote sanitization & counter-thesis diagnostics
    """
    rng = np.random.default_rng(seed)
    out = df.copy()

    # Pre-pass 1: Symmetric team pending holds
    team_pending_holds = detect_symmetric_team_pending_holds(out)

    # Pre-pass 2: Parse spreads/totals & compute implied team totals
    parsed_spreads, parsed_totals, parsed_implied = [], [], []
    for _, row in out.iterrows():
        sp, tot, imp = parse_spread_and_total(
            row.get("DraftKings game spread via ESPN"),
            row.get("DraftKings game total via ESPN"),
            row.get("Board team"),
        )
        parsed_spreads.append(sp)
        parsed_totals.append(tot)
        parsed_implied.append(imp)

    out["_team_spread_signed"] = parsed_spreads
    out["_game_total"] = parsed_totals
    out["_implied_team_total"] = parsed_implied

    # Pre-pass 3: Team-total scoring budget reconciliation
    team_scoring_scale: Dict[Tuple[str, str], float] = {}
    if "Last 10 mean points" in out.columns:
        for (matchup, bteam), grp in out.groupby(["Matchup", "Board team"]):
            imp_vals = grp["_implied_team_total"].dropna()
            if len(imp_vals) == 0 or len(grp) < 3:
                continue
            imp_pts = float(imp_vals.iloc[0])
            sum_pts = float(grp["Last 10 mean points"].fillna(0.0).sum())
            budget_cap = imp_pts * 0.82
            if sum_pts > budget_cap and sum_pts > 0:
                team_scoring_scale[(str(matchup), str(bteam))] = float(
                    np.clip(budget_cap / sum_pts, 0.86, 1.00)
                )

    records: List[Dict[str, object]] = []

    for _, row in out.iterrows():
        sport = normalize_sport(str(row["League"]))
        cfg = SPORT_CONFIGS[sport]
        market = str(row.get("Market", "PRA")).strip().upper()
        line = float(row["Uploaded line"])
        is_int_line = (line % 1.0 == 0.0)
        notes = str(row.get("Review and conditions", ""))
        notes_lower = notes.lower()
        orig_status = str(row.get("Review status", ""))
        matchup = str(row.get("Matchup", ""))
        bteam_raw = str(row.get("Board team", ""))
        bteam = normalize_team_code(bteam_raw)

        hist = parse_stat_history(row.get("Last 10 PRA, newest first", row.get("Stat history", "")))
        n_games = int(row.get("Last 10 sample size", len(hist) if hist else 0))
        starts = int(row.get("Last 10 starts", n_games))
        l5_min = float(row.get("Last 5 avg minutes", row.get("L5 exposure", 0.0)) or 0.0)
        l10_min = float(row.get("Last 10 avg minutes", row.get("L10 exposure", 0.0)) or 0.0)
        l10_mean = float(row.get("Last 10 mean PRA", np.mean(hist) if hist else line))
        l10_median = float(row.get("Last 10 median PRA", np.median(hist) if hist else l10_mean))
        emp_sd = float(np.std(hist, ddof=1)) if len(hist) > 1 else max(3.5, l10_mean * 0.25)

        l5_mean = float(np.mean(hist[:5])) if len(hist) >= 5 else l10_mean
        prev5_mean = float(np.mean(hist[5:])) if len(hist) > 5 else l10_mean
        trend_delta = l5_mean - prev5_mean

        team_spread = row["_team_spread_signed"]
        implied_team = row["_implied_team_total"]
        opp_allowed = row.get("Opponent historical points allowed per game (unadjusted)")
        opp_allowed = float(opp_allowed) if pd.notna(opp_allowed) else cfg.league_avg_opp_allowed

        # --- A. Role-Regime Segmentation (Zero Double-Counting of L5 Minutes) ---
        role_flag = "STABLE_STARTER" if (n_games > 0 and starts >= max(1, n_games - 1)) else "MIXED_ROLE"
        role_uncertainty = 0.0
        effective_sd = emp_sd
        # Default pre-environment projection blends L10 mean, L10 median, and L5 mean
        role_base_mean = 0.40 * l10_mean + 0.30 * l10_median + 0.30 * l5_mean

        if starts == 0:
            role_flag = "STABLE_BENCH"
        elif 0 < starts < n_games:
            min_jump = l5_min - l10_min
            if ("reserve" in notes_lower or "bench" in notes_lower) and starts <= 2:
                # Projected reserve whose L10 mean/SD is inflated by 1-2 spot starts
                role_flag = "CONDITIONAL_BENCH_ROLE"
                if len(hist) >= 6:
                    sorted_h = sorted(hist)
                    reserve_slice = sorted_h[:-starts] if starts < len(sorted_h) - 2 else sorted_h
                    role_base_mean = 0.65 * float(np.mean(reserve_slice)) + 0.35 * float(np.median(reserve_slice))
                    effective_sd = max(2.2, float(np.std(reserve_slice, ddof=1)))
                role_uncertainty += 0.025
            elif ("first career start" in notes_lower or "starter cohort" in notes_lower or min_jump >= 2.0):
                # Role expansion: project using L10 per-minute rate * L5 minutes, shrunk with L5 mean
                # (NEVER multiply L5 mean by L5/L10 minutes again!)
                role_flag = "ROLE_EXPANSION_SHIFT"
                min_ratio = float(np.clip(l5_min / max(l10_min, 1.0), 0.90, 1.35)) if l10_min > 0 else 1.0
                if starts <= 2 and "first career start" in notes_lower:
                    # Brand-new starter: lift expected run toward starter tier and widen epistemic uncertainty
                    rate_proj = l10_mean * max(min_ratio, 1.24)
                    role_base_mean = 0.60 * rate_proj + 0.40 * l5_mean
                    role_uncertainty += 0.080
                else:
                    rate_proj = l10_mean * min_ratio
                    role_base_mean = 0.55 * rate_proj + 0.45 * l5_mean
                    # Higher uncertainty if role shift comes from a 1-2 start sample (volatile rotation)
                    role_uncertainty += 0.065 if starts <= 2 else 0.040
            else:
                role_flag = "MIXED_ROLE_SHIFT"
                role_uncertainty += 0.035

        # Gentle minutes trend adjustment ONLY for stable roles (scaled on L10 rate, no double count)
        if role_flag in ("STABLE_STARTER", "STABLE_BENCH") and l10_min > 0:
            raw_min_ratio = float(np.clip(l5_min / l10_min, 0.85, 1.15))
            rate_scaled = l10_mean * (1.0 + 0.35 * (raw_min_ratio - 1.0))
            role_base_mean = 0.45 * rate_scaled + 0.30 * l10_median + 0.25 * l5_mean

        # --- B. Opponent Defense, Tempo & Implied Team Total Adjustment ---
        opp_ratio = opp_allowed / cfg.league_avg_opp_allowed
        opp_factor = 1.0 + cfg.opp_adj_weight * (opp_ratio - 1.0)

        if implied_team is not None and not math.isnan(implied_team):
            tot_ratio = implied_team / cfg.league_avg_team_pts
            tot_factor = 1.0 + cfg.team_total_weight * (tot_ratio - 1.0)
        else:
            tot_factor = 1.0
            role_uncertainty += 0.035

        env_factor = float(np.clip(0.55 * opp_factor + 0.45 * tot_factor, 0.84, 1.16))

        budget_scale = team_scoring_scale.get((matchup, bteam_raw), 1.0)
        if budget_scale < 1.0:
            env_factor = float(np.clip(env_factor * (0.5 + 0.5 * budget_scale), 0.82, 1.16))

        # --- C. Stage 1 Exposure Regime Simulation ---
        is_starter_flag = (role_flag in ("STABLE_STARTER", "ROLE_EXPANSION_SHIFT")) and (l5_min >= cfg.starter_min_threshold - 2.0)
        is_bench_flag = (role_flag in ("STABLE_BENCH", "CONDITIONAL_BENCH_ROLE")) or (l10_min < cfg.bench_min_threshold)

        exp_mult, regime_probs = simulate_exposure_regime_multiplier(
            cfg=cfg,
            is_starter=is_starter_flag,
            is_bench_or_low_min=is_bench_flag,
            team_spread_signed=team_spread if pd.notna(team_spread) else None,
            n_draws=n_draws,
            rng=rng,
        )

        # --- D. Stage 2 Exact Distributional Simulation ---
        if sport in ("NBA", "NCAAB") and market == "PRA" and all(
            c in out.columns for c in ("Last 10 mean points", "Last 10 mean rebounds", "Last 10 mean assists")
        ):
            raw_p = float(row["Last 10 mean points"])
            raw_r = float(row["Last 10 mean rebounds"])
            raw_a = float(row["Last 10 mean assists"])
            comp_sum = max(raw_p + raw_r + raw_a, 1.0)
            base_scaled = max(0.5, role_base_mean * env_factor)
            pts_weight = (raw_p / comp_sum) * (0.65 + 0.35 * env_factor)
            reb_weight = raw_r / comp_sum
            ast_weight = (raw_a / comp_sum) * (0.80 + 0.20 * env_factor)
            w_sum = max(pts_weight + reb_weight + ast_weight, 1e-6)

            mu_p = base_scaled * (pts_weight / w_sum)
            mu_r = base_scaled * (reb_weight / w_sum)
            mu_a = base_scaled * (ast_weight / w_sum)

            draws = simulate_basketball_pra_copula(
                mu_pts=mu_p,
                mu_reb=mu_r,
                mu_ast=mu_a,
                empirical_pra_sd=effective_sd,
                exposure_mult=exp_mult,
                cfg=cfg,
                rng=rng,
            )
            is_discrete = True
        else:
            adj_mean = max(0.1, role_base_mean * env_factor)
            draws = simulate_scalar_prop(
                sport=sport,
                market=market,
                adj_mean=adj_mean,
                emp_sd=effective_sd,
                exposure_mult=exp_mult,
                rng=rng,
            )
            is_discrete = not (sport == "NFL" and "YARD" in market)

        sim_mean = float(np.mean(draws))
        sim_median = float(np.median(draws))
        sim_sd = float(np.std(draws, ddof=1))

        settle = settle_exact_line(draws, line=line, is_discrete=is_discrete)
        if settle["p_more"] >= settle["p_less"]:
            best_side: DirectionType = "MORE"
            p_raw = settle["p_more"]
            p_ex_push = settle["p_more_ex_push"]
            signed_margin = sim_mean - line
        else:
            best_side = "LESS"
            p_raw = settle["p_less"]
            p_ex_push = settle["p_less_ex_push"]
            signed_margin = line - sim_mean

        # Trend-divergence epistemic penalty
        trend_penalty = 0.0
        if best_side == "MORE" and trend_delta <= -3.5:
            trend_penalty = float(np.clip(abs(trend_delta) / max(l10_mean, 10.0) * 0.20, 0.015, 0.06))
        elif best_side == "LESS" and trend_delta >= 3.5 and role_flag != "CONDITIONAL_BENCH_ROLE":
            trend_penalty = float(np.clip(abs(trend_delta) / max(l10_mean, 10.0) * 0.20, 0.015, 0.06))

        # Integer push drag
        push_drag = 0.35 * settle["p_push"] if is_int_line else 0.0

        p_lb = compute_epistemic_lower_bound(
            p_raw=p_raw,
            sample_size=n_games,
            z_base=cfg.epistemic_z,
            extra_uncertainty=role_uncertainty + trend_penalty + push_drag,
        )
        std_z_edge = signed_margin / max(sim_sd, 1.0)

        # --- E. Hard Fail-Closed Governance & Hygiene Gates ---
        hold_reasons: List[str] = []

        if n_games < cfg.min_sample_for_watch:
            hold_reasons.append(f"THIN_SAMPLE_N={n_games}")

        if (matchup, bteam) in team_pending_holds:
            hold_reasons.append(team_pending_holds[(matchup, bteam)])

        if any(
            kw in notes_lower
            for kw in (
                "player availability hold",
                "questionable on the nba",
                "hold for verified availability",
                "hold pending",
                "wait for availability",
                "hold until his role is clearer",
                "needs a lineup update",
            )
        ):
            hold_reasons.append("AVAILABILITY_OR_ROTATION_UNCONFIRMED")

        mirror_line = row.get("Public mirror PrizePicks PRA")
        stale_line_flag = False
        if pd.notna(mirror_line):
            m_val = float(mirror_line)
            if (best_side == "LESS" and m_val < line) or (best_side == "MORE" and m_val > line):
                stale_line_flag = True
                hold_reasons.append(f"STALE_UPLOADED_LINE({line}->{m_val})")

        if pd.isna(team_spread) and p_lb < 0.60:
            hold_reasons.append("MISSING_GAME_SCRIPT_CONTEXT")

        if p_lb < min_lb_for_watch:
            hold_reasons.append(f"LOWER_BOUND_BELOW_GATE({p_lb:.3f}<{min_lb_for_watch:.2f})")

        # --- F. Downstream-Only Market Diagnostics (NEVER alters p_raw or p_lb) ---
        _, dropped_quotes = sanitize_public_quotes(row.get("Other public PRA quotes"))
        novig_more = parse_two_sided_novig_more(
            row.get("Exact-line sportsbook no-vig comparison, when two-sided")
        )
        market_counter_thesis = False
        if novig_more is not None:
            if (best_side == "MORE" and novig_more < 0.495) or (best_side == "LESS" and novig_more > 0.505):
                market_counter_thesis = True

        if hold_reasons:
            new_status = "HOLD"
            new_side: DirectionType = "PASS / HOLD"
        elif role_flag in ("CONDITIONAL_BENCH_ROLE", "ROLE_EXPANSION_SHIFT"):
            new_status = f"QUALIFIED_CONDITIONAL ({role_flag})"
            new_side = best_side
        elif market_counter_thesis:
            new_status = "QUALIFIED_MARKET_COUNTER_CHECK"
            new_side = best_side
        else:
            new_status = "QUALIFIED_WATCH"
            new_side = best_side

        records.append({
            "Orig_Top10_Rank": row.get("Top 10 rank"),
            "Sport": sport,
            "Tip_CT": row.get("Tip CT"),
            "Matchup": matchup,
            "Board_Team": bteam_raw,
            "Player": row.get("Player"),
            "Market": market,
            "Uploaded_Line": line,
            "Is_Integer_Line": is_int_line,
            "Orig_Side": row.get("Recommended side"),
            "Orig_Status": orig_status,
            "Orig_Baseline": row.get("Study baseline PRA"),
            "New_Side": new_side,
            "Best_Sim_Side": best_side,
            "New_Status": new_status,
            "Hold_Reasons": "; ".join(hold_reasons),
            "Role_Regime": role_flag,
            "Env_Adj_Factor": round(env_factor, 4),
            "Implied_Team_Total": round(implied_team, 1) if implied_team is not None else np.nan,
            "Team_Spread_Signed": team_spread if pd.notna(team_spread) else np.nan,
            "Opp_PPG_Allowed": round(opp_allowed, 1),
            "L5_vs_Prev5_Delta": round(trend_delta, 1),
            "Sim_Mean": round(sim_mean, 2),
            "Sim_Median": round(sim_median, 2),
            "Sim_SD": round(sim_sd, 2),
            "Std_Z_Edge": round(std_z_edge, 3),
            "P_More": round(settle["p_more"], 4),
            "P_Push": round(settle["p_push"], 4),
            "P_Less": round(settle["p_less"], 4),
            "P_Side_Raw": round(p_raw, 4),
            "P_Side_Ex_Push": round(p_ex_push, 4),
            "Epistemic_Lower_Bound": round(p_lb, 4),
            "Blowout_Regime_Prob": round(regime_probs["p_blowout"], 3),
            "Stale_Line_Invalidated": stale_line_flag,
            "Dropped_Broken_Quotes": dropped_quotes,
            "Market_Counter_Thesis_Flag": market_counter_thesis,
            "Governance_Class": "RESEARCH_DIAGNOSTIC_CHALLENGER",
            "Terminal_Authority": "V17_TERMINAL_REDUCER",
            "can_execute": False,
        })

    res = pd.DataFrame(records)

    qualified_mask = res["New_Status"] != "HOLD"
    res["Uncapped_Rank"] = np.nan
    qual_idx = (
        res[qualified_mask]
        .sort_values(["Epistemic_Lower_Bound", "P_Side_Raw", "Std_Z_Edge"], ascending=False)
        .index
    )
    for rank_i, r_idx in enumerate(qual_idx, start=1):
        res.loc[r_idx, "Uncapped_Rank"] = rank_i

    res["Rescored_Top10_Rank"] = np.nan
    game_counts: Dict[str, int] = {}
    top_rank = 1
    for r_idx in qual_idx:
        if top_rank > 10:
            break
        m = str(res.loc[r_idx, "Matchup"])
        if game_counts.get(m, 0) >= max_top10_per_game:
            continue
        res.loc[r_idx, "Rescored_Top10_Rank"] = top_rank
        game_counts[m] = game_counts.get(m, 0) + 1
        top_rank += 1

    return res


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="WOW V17 Multi-Sport Prop Rescorer (Research/Diagnostic)")
    parser.add_argument("--input", required=True, help="Path to input prop board CSV")
    parser.add_argument("--output", required=True, help="Path to write rescored output CSV")
    parser.add_argument("--draws", type=int, default=10_000, help="Monte Carlo draws per prop")
    parser.add_argument("--min-lb", type=float, default=0.56, help="Minimum epistemic lower bound")
    parser.add_argument("--max-per-game", type=int, default=1, help="Max Top-10 legs from a single matchup")
    args = parser.parse_args()

    board = pd.read_csv(args.input)
    rescored = rescore_prop_board(
        board,
        n_draws=args.draws,
        min_lb_for_watch=args.min_lb,
        max_top10_per_game=args.max_per_game,
    )
    rescored.to_csv(args.output, index=False)
    print(f"Rescored {len(rescored)} props -> {args.output} (can_execute=False)")
