"""
WOW V17 Post-Slate Settlement, CRPS, Stratified Calibration & Fragile-Win Grader
================================================================================
Destination in repo:
    artifacts/wow-engine/v17/experiments/wow_postslate_grader.py

Benchmarks your Original Top 10 (`PrizePicks_PRA_Review_*.csv`) head-to-head
against the Rescored Top 10 (`PrizePicks_PRA_Rescored_*.csv`) after official
games settle, enforcing WOW V17 Patch 01 numerical settlement integrity:
  1. Pregame Timing Integrity: Quarantines retroactive rows (`recorded_at_utc >= event_start_utc`).
  2. Numerical Box-Score Integrity: Detects contradictory component sums
     (`actual_pts + actual_reb + actual_ast != actual_pra`), negative stats,
     and duplicate conflicting settlement rows—quarantining them before calibration.
  3. Exact 3-Way Settlement (`WIN`, `PUSH`, `LOSS`) on `.5` and integer lines.
  4. Proper Scoring Rules (strictly stratified by `MORE` vs `LESS` — never pooled):
     - Brier Score & Log Loss (ex-push directional binary outcomes)
     - Gaussian Closed-Form CRPS from `(Sim_Mean, Sim_SD)` against realized actuals
     - Randomized Discrete PIT (uniformity & tail-miss diagnostic)
     - `lower_bound_empirical_gap = empirical_win_rate - mean(Epistemic_Lower_Bound)`
  5. Fragile-Win & Root-Cause Telemetry:
     - Flags every Fragile Win (`WIN` with `signed_margin <= max(1.0, 0.15 * Sim_SD)`)
     - Classifies Losses & Fragile Wins into structured root-cause buckets
  6. Avoided-Trap Counterfactuals: Grades the 6 Original Top-10 picks cut by the
     rescorer so you see exact win/loss outcomes on avoided traps.
  7. Optional Official ESPN Final Box-Score Fetcher (`--fetch-espn-actuals`)
     reading `ESPN target event ID` already embedded in your CSV.

GOVERNANCE INVARIANTS (WOW V17):
- custom_gpt_identity = WOW_BETTING_ENGINE
- runtime_generation = V17_ACTIVE
- terminal_authority = V17_TERMINAL_REDUCER
- can_execute = False
- DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
- RESEARCH DIAGNOSTIC ONLY: Grading receipts never overwrite immutable pregame
  records or certify models without independent SIRT / QA / Release sign-off.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Literal, Optional, Protocol, Sequence, Tuple

import numpy as np
import pandas as pd
from scipy.stats import norm

ALLOWED_BOXSCORE_HOSTS = frozenset({"site.api.espn.com"})
ESPN_SPORT_PATHS: Dict[str, str] = {
    "NBA": "basketball/nba",
    "NCAAB": "basketball/mens-college-basketball",
    "CBB": "basketball/mens-college-basketball",
    "NFL": "football/nfl",
    "NHL": "hockey/nhl",
}


class HttpClient(Protocol):
    def get_bytes(self, url: str, timeout: float = 15.0) -> Tuple[int, bytes]:
        ...


class _StdlibEspnClient:
    def get_bytes(self, url: str, timeout: float = 15.0) -> Tuple[int, bytes]:
        parsed = urllib.parse.urlparse(url.strip())
        if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in ALLOWED_BOXSCORE_HOSTS:
            raise ValueError(f"UNTRUSTED_BOXSCORE_URL_BLOCKED: {url!r}")
        req = urllib.request.Request(url.strip(), headers={"User-Agent": "WOW-V17-PostSlateGrader/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(resp.status), resp.read()
        except (urllib.error.HTTPError, urllib.error.URLError):
            return 0, b""


# ---------------------------------------------------------------------------
# 1. Exact Mathematical Scoring Rules (CRPS, Brier, Log Loss, Discrete PIT)
# ---------------------------------------------------------------------------

def gaussian_crps(y: float, mu: float, sigma: float) -> float:
    """
    Exact closed-form Continuous Ranked Probability Score (CRPS) for N(mu, sigma^2):
      CRPS(N(mu, sigma^2), y) = sigma * [ z*(2*Phi(z)-1) + 2*phi(z) - 1/sqrt(pi) ]
    Lower is strictly better (0 = perfect deterministic forecast).
    """
    s = max(float(sigma), 1e-6)
    z = (float(y) - float(mu)) / s
    return float(s * (z * (2.0 * norm.cdf(z) - 1.0) + 2.0 * norm.pdf(z) - 1.0 / math.sqrt(math.pi)))


def randomized_discrete_pit(y: float, mu: float, sigma: float, rng: np.random.Generator) -> float:
    """
    Czado et al. (2009) randomized discrete Probability Integral Transform:
      U ~ Uniform(F(y - 0.5), F(y + 0.5))
    Well-calibrated discrete distributions produce PIT values ~ Uniform(0, 1).
    """
    s = max(float(sigma), 1e-6)
    f_lo = float(norm.cdf((float(y) - 0.5 - float(mu)) / s))
    f_hi = float(norm.cdf((float(y) + 0.5 - float(mu)) / s))
    return float(rng.uniform(f_lo, max(f_lo, f_hi)))


def binary_brier(y_win: int, p_win: float) -> float:
    p = float(np.clip(p_win, 1e-6, 1.0 - 1e-6))
    return float((p - float(y_win)) ** 2)


def binary_log_loss(y_win: int, p_win: float) -> float:
    p = float(np.clip(p_win, 1e-6, 1.0 - 1e-6))
    return float(-(y_win * math.log(p) + (1 - y_win) * math.log(1.0 - p)))


def settle_prop_outcome(side: str, line: float, actual: float) -> Tuple[Literal["WIN", "LOSS", "PUSH"], float]:
    """
    Exact 3-way settlement and signed margin (positive = cleared cushion, negative = miss).
    """
    s = str(side).strip().upper()
    diff = float(actual) - float(line)
    if abs(diff) < 1e-9:
        return "PUSH", 0.0
    if s == "MORE":
        return ("WIN" if diff > 0 else "LOSS"), diff
    if s == "LESS":
        return ("WIN" if diff < 0 else "LOSS"), -diff
    raise ValueError(f"Unsupported side for settlement: {side!r}")


# ---------------------------------------------------------------------------
# 2. Patch-01 Numerical Settlement & Pregame Timing Integrity Validator
# ---------------------------------------------------------------------------

def validate_actuals_integrity(
    actuals_df: pd.DataFrame,
) -> Tuple[pd.DataFrame, List[Dict[str, object]]]:
    """
    Enforces WOW V17 Patch 01 numerical settlement & timing integrity BEFORE grading:
      1. Quarantines duplicate `(Player, Matchup)` rows with contradictory actuals.
      2. Quarantines negative stats or contradictory PRA component sums
         (`actual_pts + actual_reb + actual_ast != actual_pra`).
      3. Quarantines retroactive rows (`recorded_at_utc >= event_start_utc`) when
         timestamps are present (`calibration_eligible = False`).
    Returns (cleaned_actuals_df, quarantine_records).
    """
    df = actuals_df.copy().reset_index(drop=True)
    quarantine: List[Dict[str, object]] = []
    valid_mask = pd.Series(True, index=df.index)

    # 1. Detect duplicate contradictory settlement rows (even if same WIN/LOSS direction!)
    key_cols = [c for c in ("Matchup", "Player", "Market") if c in df.columns]
    if len(key_cols) >= 2:
        for keys, grp in df.groupby(key_cols, dropna=False):
            if len(grp) > 1:
                vals = grp["Actual_Value"].dropna().unique()
                if len(vals) > 1:
                    for idx in grp.index:
                        valid_mask.loc[idx] = False
                    quarantine.append({
                        "keys": str(keys),
                        "code": "SETTLEMENT_CONTRADICTORY_DUPLICATE_STATS",
                        "values": [float(v) for v in vals],
                        "calibration_eligible": False,
                    })

    # 2. Validate per-row numerical & temporal invariants
    for idx, row in df.iterrows():
        if not valid_mask.loc[idx]:
            continue
        player = str(row.get("Player", ""))
        val = row.get("Actual_Value")
        if pd.isna(val):
            valid_mask.loc[idx] = False
            quarantine.append({
                "player": player,
                "code": "SETTLEMENT_MISSING_ACTUAL_VALUE",
                "calibration_eligible": False,
            })
            continue
        actual_v = float(val)
        if actual_v < 0.0:
            valid_mask.loc[idx] = False
            quarantine.append({
                "player": player,
                "code": "SETTLEMENT_NEGATIVE_STAT_INVALID",
                "actual_value": actual_v,
                "calibration_eligible": False,
            })
            continue

        # PRA numerical component reconciliation (Patch 01)
        mkt = str(row.get("Market", "PRA")).strip().upper()
        if mkt == "PRA" and all(c in df.columns and pd.notna(row.get(c)) for c in ("Actual_PTS", "Actual_REB", "Actual_AST")):
            comp_sum = float(row["Actual_PTS"]) + float(row["Actual_REB"]) + float(row["Actual_AST"])
            if abs(comp_sum - actual_v) > 1e-6:
                valid_mask.loc[idx] = False
                quarantine.append({
                    "player": player,
                    "code": "SETTLEMENT_CONTRADICTORY_PRA_COMPONENTS",
                    "actual_value": actual_v,
                    "component_sum": comp_sum,
                    "calibration_eligible": False,
                })
                continue

        # Pregame timestamp check (recorded_at_utc strictly before event_start_utc)
        rec_ts = row.get("Recorded_At_UTC")
        start_ts = row.get("Event_Start_UTC")
        if pd.notna(rec_ts) and pd.notna(start_ts):
            try:
                t_rec = datetime.fromisoformat(str(rec_ts).replace("Z", "+00:00")).astimezone(timezone.utc)
                t_start = datetime.fromisoformat(str(start_ts).replace("Z", "+00:00")).astimezone(timezone.utc)
                if t_rec >= t_start:
                    valid_mask.loc[idx] = False
                    quarantine.append({
                        "player": player,
                        "code": "POST_EVENT_RETROACTIVE_RECORD",
                        "recorded_at_utc": t_rec.isoformat(),
                        "event_start_utc": t_start.isoformat(),
                        "calibration_eligible": False,
                    })
                    continue
            except ValueError:
                valid_mask.loc[idx] = False
                quarantine.append({
                    "player": player,
                    "code": "SETTLEMENT_INVALID_TIMESTAMP",
                    "calibration_eligible": False,
                })
                continue

    # Preserve non-identical actual rows so the market-aware merge can reject ambiguity.
    cleaned = df[valid_mask].drop_duplicates()
    return cleaned, quarantine


# ---------------------------------------------------------------------------
# 3. Root-Cause Classifier (6-Bucket Postmortem Taxonomy)
# ---------------------------------------------------------------------------

def classify_root_cause(
    outcome: str,
    is_fragile_win: bool,
    side: str,
    signed_margin: float,
    actual_min: Optional[float],
    expected_min: Optional[float],
    spread_abs: Optional[float],
    env_adj_factor: Optional[float],
    role_regime: str,
    stale_line_flag: bool,
) -> str:
    if outcome == "PUSH":
        return "EXACT_INTEGER_PUSH"
    if outcome == "WIN" and not is_fragile_win:
        return "CLEAN_WIN"
    if stale_line_flag:
        return "STALE_LINE_DRIFT"
    if actual_min is not None and expected_min is not None:
        min_diff = actual_min - expected_min
        if (side == "MORE" and min_diff <= -5.0) or (side == "LESS" and min_diff >= 5.0):
            if spread_abs is not None and spread_abs >= 12.0:
                return "BLOWOUT_MINUTES_TRUNCATION"
            return "ROLE_OR_MINUTES_REGIME_SHIFT"
    if role_regime in ("ROLE_EXPANSION_SHIFT", "CONDITIONAL_BENCH_ROLE", "MIXED_ROLE_SHIFT"):
        return "ROLE_OR_MINUTES_REGIME_SHIFT"
    if env_adj_factor is not None and ((side == "MORE" and env_adj_factor < 0.97) or (side == "LESS" and env_adj_factor > 1.03)):
        return "OPPONENT_ENVIRONMENT_MISPRICING"
    return "FRAGILE_MARGIN_VARIANCE" if is_fragile_win else "SHOOTING_OR_RATE_VARIANCE_TAIL"


# ---------------------------------------------------------------------------
# 4. Head-to-Head Cohort Grader (Original Top 10 vs. Rescored Top 10)
# ---------------------------------------------------------------------------

def _summarize_cohort(graded_df: pd.DataFrame, prob_col: str, lb_col: Optional[str]) -> Dict[str, object]:
    if graded_df.empty:
        return {
            "n_total": 0, "wins": 0, "losses": 0, "pushes": 0,
            "hit_rate_ex_push": None, "brier": None, "log_loss": None,
            "mean_crps": None, "fragile_wins": 0, "fragile_win_rate": None,
            "mean_epistemic_lb": None, "lower_bound_empirical_gap": None,
            "stratified": {},
            "n_probability_scored": 0, "n_distribution_scored": 0,
        }

    wins = int((graded_df["Outcome"] == "WIN").sum())
    losses = int((graded_df["Outcome"] == "LOSS").sum())
    pushes = int((graded_df["Outcome"] == "PUSH").sum())
    non_push = graded_df[graded_df["Outcome"] != "PUSH"]
    n_np = len(non_push)
    hit_rate = float(wins / n_np) if n_np > 0 else None

    brier_val = float(non_push["Brier"].mean()) if n_np > 0 and "Brier" in non_push and non_push["Brier"].notna().any() else None
    ll_val = float(non_push["Log_Loss"].mean()) if n_np > 0 and "Log_Loss" in non_push and non_push["Log_Loss"].notna().any() else None
    crps_val = float(graded_df["CRPS"].mean()) if "CRPS" in graded_df and graded_df["CRPS"].notna().any() else None
    pit_mean = float(graded_df["Discrete_PIT"].mean()) if "Discrete_PIT" in graded_df and graded_df["Discrete_PIT"].notna().any() else None

    known_fragility = graded_df["Is_Fragile_Win"].notna()
    frag_wins = int(graded_df.loc[known_fragility, "Is_Fragile_Win"].sum()) if known_fragility.any() else None
    known_wins = int(((graded_df["Outcome"] == "WIN") & known_fragility).sum())
    frag_rate = float(frag_wins / known_wins) if known_wins > 0 else None

    mean_lb = None
    lb_gap = None
    if lb_col and lb_col in non_push.columns and n_np > 0 and non_push[lb_col].notna().any():
        bound_rows = non_push[non_push[lb_col].notna()]
        mean_lb = float(bound_rows[lb_col].mean())
        lb_gap = float((bound_rows["Outcome"] == "WIN").mean() - mean_lb)

    # Strict stratification by MORE vs LESS (never pool directional calibration!)
    strat: Dict[str, Dict[str, object]] = {}
    for side in ("MORE", "LESS"):
        sub = graded_df[graded_df["Graded_Side"] == side]
        sub_np = sub[sub["Outcome"] != "PUSH"]
        if len(sub) == 0:
            continue
        s_w = int((sub["Outcome"] == "WIN").sum())
        s_l = int((sub["Outcome"] == "LOSS").sum())
        s_p = int((sub["Outcome"] == "PUSH").sum())
        s_hr = float(s_w / len(sub_np)) if len(sub_np) > 0 else None
        s_lb = float(sub_np[lb_col].mean()) if (lb_col and lb_col in sub_np and len(sub_np) > 0 and sub_np[lb_col].notna().any()) else None
        s_bound_rows = sub_np[sub_np[lb_col].notna()] if lb_col and lb_col in sub_np else sub_np.iloc[0:0]
        s_bound_hr = float((s_bound_rows["Outcome"] == "WIN").mean()) if len(s_bound_rows) else None
        strat[side] = {
            "n_total": int(len(sub)),
            "wins": s_w,
            "losses": s_l,
            "pushes": s_p,
            "hit_rate_ex_push": round(s_hr, 4) if s_hr is not None else None,
            "brier": round(float(sub_np["Brier"].mean()), 4) if len(sub_np) > 0 and sub_np["Brier"].notna().any() else None,
            "log_loss": round(float(sub_np["Log_Loss"].mean()), 4) if len(sub_np) > 0 and sub_np["Log_Loss"].notna().any() else None,
            "mean_crps": round(float(sub["CRPS"].mean()), 4) if sub["CRPS"].notna().any() else None,
            "mean_epistemic_lb": round(s_lb, 4) if s_lb is not None else None,
            "lower_bound_empirical_gap": round(s_bound_hr - s_lb, 4) if (s_bound_hr is not None and s_lb is not None) else None,
            "fragile_wins": int(sub["Is_Fragile_Win"].sum()) if sub["Is_Fragile_Win"].notna().any() else None,
            "n_probability_scored": int(sub_np["Brier"].notna().sum()),
        }

    return {
        "n_total": int(len(graded_df)),
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "hit_rate_ex_push": round(hit_rate, 4) if hit_rate is not None else None,
        "brier": round(brier_val, 4) if brier_val is not None else None,
        "log_loss": round(ll_val, 4) if ll_val is not None else None,
        "mean_crps": round(crps_val, 4) if crps_val is not None else None,
        "mean_discrete_pit": round(pit_mean, 4) if pit_mean is not None else None,
        "fragile_wins": frag_wins,
        "fragile_win_rate": round(frag_rate, 4) if frag_rate is not None else None,
        "n_probability_scored": int(non_push["Brier"].notna().sum()),
        "n_distribution_scored": int(graded_df["CRPS"].notna().sum()),
        "mean_epistemic_lb": round(mean_lb, 4) if mean_lb is not None else None,
        "lower_bound_empirical_gap": round(lb_gap, 4) if lb_gap is not None else None,
        "stratified": strat,
    }


def grade_original_vs_rescored(
    rescored_df: pd.DataFrame,
    actuals_df: pd.DataFrame,
    *,
    seed: int = 20261212,
) -> Tuple[pd.DataFrame, Dict[str, object]]:
    """
    Grade both Original Top 10 and Rescored Top 10 (plus full qualified board and
    the 6 avoided Original Top-10 cuts) against validated actual box scores.
    """
    rng = np.random.default_rng(seed)
    clean_actuals, quarantine = validate_actuals_integrity(actuals_df)

    # Contract-only consumers load this file via importlib to read ESPN_SPORT_PATHS.
    # Resolve the grading helper only when grading is invoked, and fail closed
    # if it is missing. Do not require it for supported-league discovery.
    if __package__:
        from .postslate_attribution_guards import merge_research_actuals, research_probability_fields
    else:
        from postslate_attribution_guards import merge_research_actuals, research_probability_fields

    merged, join_audit = merge_research_actuals(rescored_df, clean_actuals)

    def _grade_subset(sub: pd.DataFrame, side_col: str, cohort_label: str) -> pd.DataFrame:
        rows: List[Dict[str, object]] = []
        for _, row in sub.iterrows():
            side = str(row[side_col]).strip().upper()
            if side not in ("MORE", "LESS"):
                continue
            line = float(row["Uploaded_Line"])
            actual = float(row["Actual_Value"])
            outcome, signed_margin = settle_prop_outcome(side, line, actual)

            # The input CSV contains only the rescored distribution. Do not
            # assign it to the historical original recommendation.
            original = cohort_label in ("ORIGINAL_TOP_10", "AVOIDED_ORIG_TOP_10_CUTS")
            fields = research_probability_fields(row, side, original=original)
            p_non_push, sim_mean, sim_sd = fields["p"], fields["mu"], fields["sd"]
            distribution_available = math.isfinite(sim_mean) and math.isfinite(sim_sd)
            fragile_thresh = max(1.0, 0.15 * sim_sd) if distribution_available else None
            is_fragile = ((outcome == "WIN") and (signed_margin <= fragile_thresh + 1e-9)) if distribution_available else np.nan
            brier = binary_brier(1 if outcome == "WIN" else 0, p_non_push) if outcome != "PUSH" and math.isfinite(p_non_push) else np.nan
            ll = binary_log_loss(1 if outcome == "WIN" else 0, p_non_push) if outcome != "PUSH" and math.isfinite(p_non_push) else np.nan
            crps = gaussian_crps(actual, sim_mean, sim_sd) if distribution_available else np.nan
            pit = randomized_discrete_pit(actual, sim_mean, sim_sd, rng=rng) if distribution_available else np.nan

            act_min = float(row["Actual_Minutes"]) if ("Actual_Minutes" in row and pd.notna(row.get("Actual_Minutes"))) else None
            exp_min = None
            sp_abs = abs(float(row["Team_Spread_Signed"])) if pd.notna(row.get("Team_Spread_Signed")) else None
            env_f = float(row["Env_Adj_Factor"]) if pd.notna(row.get("Env_Adj_Factor")) else None

            rc = None if not distribution_available else classify_root_cause(
                outcome=outcome,
                is_fragile_win=is_fragile,
                side=side,
                signed_margin=signed_margin,
                actual_min=act_min,
                expected_min=exp_min,
                spread_abs=sp_abs,
                env_adj_factor=env_f,
                role_regime=str(row.get("Role_Regime", "")),
                stale_line_flag=bool(row.get("Stale_Line_Invalidated", False)),
            )

            rows.append({
                "Cohort": cohort_label,
                "Orig_Top10_Rank": row.get("Orig_Top10_Rank"),
                "Rescored_Top10_Rank": row.get("Rescored_Top10_Rank"),
                "Sport": row.get("Sport"),
                "Matchup": row.get("Matchup"),
                "Player": row.get("Player"),
                "Market": row.get("Market"),
                "Uploaded_Line": line,
                "Graded_Side": side,
                "Actual_Value": actual,
                "Outcome": outcome,
                "Signed_Margin": round(signed_margin, 2),
                "Is_Fragile_Win": is_fragile,
                "Sim_Mean": round(sim_mean, 2),
                "Sim_SD": round(sim_sd, 2),
                "P_Side_Ex_Push": round(p_non_push, 4),
                "Epistemic_Lower_Bound": fields["lb"],
                "Brier": round(brier, 4) if pd.notna(brier) else np.nan,
                "Log_Loss": round(ll, 4) if pd.notna(ll) else np.nan,
                "CRPS": round(crps, 4),
                "Discrete_PIT": round(pit, 4),
                "Root_Cause": rc,
                "Hold_Reasons": row.get("Hold_Reasons", ""),
                "can_execute": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
            })
        return pd.DataFrame(rows)

    orig_top10_sub = merged[merged["Orig_Top10_Rank"].notna()].sort_values("Orig_Top10_Rank")
    resc_top10_sub = merged[merged["Rescored_Top10_Rank"].notna()].sort_values("Rescored_Top10_Rank")
    avoided_sub = merged[merged["Orig_Top10_Rank"].notna() & (merged["New_Status"] == "HOLD")].sort_values("Orig_Top10_Rank")
    all_qual_sub = merged[merged["New_Status"] != "HOLD"].sort_values("Uncapped_Rank")

    g_orig = _grade_subset(orig_top10_sub, "Orig_Side", "ORIGINAL_TOP_10")
    g_resc = _grade_subset(resc_top10_sub, "New_Side", "RESCORED_TOP_10")
    g_avoid = _grade_subset(avoided_sub, "Orig_Side", "AVOIDED_ORIG_TOP_10_CUTS")
    g_qual = _grade_subset(all_qual_sub, "New_Side", "ALL_RESCORED_QUALIFIERS")

    combined_rows = pd.concat([g_orig, g_resc, g_avoid], ignore_index=True)

    summary: Dict[str, object] = {
        "quarantined_settlement_rows": len(quarantine),
        "quarantine_details": quarantine,
        "descriptive_join_audit": join_audit,
        "original_probability_attribution": "UNAVAILABLE_IN_SOURCE_CSV",
        "challenger_metrics_scope": "UNVERIFIED_RESEARCH_DIAGNOSTICS_NOT_FITTED_MODEL_ACCEPTANCE",
        "model_attribution_verified": False,
        "original_top10": _summarize_cohort(g_orig, "P_Side_Ex_Push", None),
        "rescored_top10": _summarize_cohort(g_resc, "P_Side_Ex_Push", "Epistemic_Lower_Bound"),
        "avoided_orig_top10_cuts": _summarize_cohort(g_avoid, "P_Side_Ex_Push", None),
        "all_rescored_qualifiers": _summarize_cohort(g_qual, "P_Side_Ex_Push", "Epistemic_Lower_Bound"),
        "governance_class": "RESEARCH_POSTMORTEM_DIAGNOSTIC",
        "runtime_generation": "V17_ACTIVE",
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "can_execute": False,
    }
    return combined_rows, summary


# ---------------------------------------------------------------------------
# 5. Optional Official ESPN Final Box-Score Fetcher (Zero Manual Entry!)
# ---------------------------------------------------------------------------

def fetch_espn_final_pra_actuals(
    raw_board_df: pd.DataFrame,
    *,
    http_client: Optional[HttpClient] = None,
) -> pd.DataFrame:
    """
    Pull official completed box scores from `site.api.espn.com` for every unique
    `(League, ESPN target event ID)` in the uploaded CSV, returning an `actuals_df`
    ready for `grade_original_vs_rescored()` with `Actual_PTS`, `Actual_REB`,
    `Actual_AST`, `Actual_Value` (PRA), and `Actual_Minutes`.
    Only includes games explicitly marked `completed == True`.
    """
    client = http_client or _StdlibEspnClient()
    if "ESPN target event ID" not in raw_board_df.columns:
        raise ValueError("Board CSV missing 'ESPN target event ID' column")

    records: List[Dict[str, object]] = []
    cols = ["League", "Matchup", "ESPN target event ID"] + (["ESPN game summary"] if "ESPN game summary" in raw_board_df.columns else [])
    for _, erow in raw_board_df[cols].drop_duplicates(subset=["League", "ESPN target event ID"]).iterrows():
        lg = str(erow["League"]).strip().upper()
        ev_id = str(erow["ESPN target event ID"]).strip()
        if not ev_id or ev_id.lower() == "nan" or lg not in ESPN_SPORT_PATHS:
            continue
        url = (
            str(erow["ESPN game summary"]).strip()
            if "ESPN game summary" in erow and pd.notna(erow["ESPN game summary"])
            else f"https://site.api.espn.com/apis/site/v2/sports/{ESPN_SPORT_PATHS[lg]}/summary?event={ev_id}"
        )
        status, body = client.get_bytes(url)
        if status != 200 or not body:
            continue
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            continue

        # Only grade games explicitly marked completed!
        comps = (data.get("header") or {}).get("competitions", [])
        completed = bool(comps and ((comps[0].get("status") or {}).get("type") or {}).get("completed") is True)
        if not completed:
            continue

        event_start = comps[0].get("date") if comps else None
        players_blocks = (data.get("boxscore") or {}).get("players", [])
        for team_block in players_blocks:
            for stat_group in team_block.get("statistics", []):
                labels = [str(x).upper() for x in stat_group.get("labels", [])]
                if not all(k in labels for k in ("PTS", "REB", "AST")):
                    continue
                i_pts, i_reb, i_ast = labels.index("PTS"), labels.index("REB"), labels.index("AST")
                i_min = labels.index("MIN") if "MIN" in labels else None
                for ath_entry in stat_group.get("athletes", []):
                    name = str((ath_entry.get("athlete") or {}).get("displayName", "")).strip()
                    stats = ath_entry.get("stats", [])
                    if not name or len(stats) <= max(i_pts, i_reb, i_ast):
                        continue
                    try:
                        pts = float(stats[i_pts])
                        reb = float(stats[i_reb])
                        ast = float(stats[i_ast])
                        mins = float(stats[i_min]) if (i_min is not None and stats[i_min] not in ("", "--")) else np.nan
                    except (TypeError, ValueError):
                        continue
                    records.append({
                        "Matchup": erow["Matchup"],
                        "Player": name,
                        "Market": "PRA",
                        "Actual_PTS": pts,
                        "Actual_REB": reb,
                        "Actual_AST": ast,
                        "Actual_Value": pts + reb + ast,
                        "Actual_Minutes": mins,
                        "Event_Start_UTC": event_start,
                    })

    return pd.DataFrame(records)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="WOW V17 Post-Slate CRPS / Fragile-Win Grader")
    parser.add_argument("--rescored", required=True, help="Path to PrizePicks_PRA_Rescored_*.csv")
    parser.add_argument("--actuals", default="", help="Path to settled actuals CSV (optional if --fetch-espn-actuals)")
    parser.add_argument("--raw-board", default="", help="Original CSV with ESPN event IDs (required with --fetch-espn-actuals)")
    parser.add_argument("--fetch-espn-actuals", action="store_true", help="Pull completed final box scores from ESPN API")
    parser.add_argument("--out-rows", default="postslate_graded_rows.csv")
    parser.add_argument("--out-summary", default="postslate_benchmark_summary.json")
    args = parser.parse_args(argv)

    rescored_df = pd.read_csv(args.rescored)
    if args.fetch_espn_actuals:
        if not args.raw_board:
            raise SystemExit("--raw-board is required when using --fetch-espn-actuals")
        actuals_df = fetch_espn_final_pra_actuals(pd.read_csv(args.raw_board))
    else:
        if not args.actuals:
            raise SystemExit("Provide either --actuals <csv> or --fetch-espn-actuals --raw-board <csv>")
        actuals_df = pd.read_csv(args.actuals)

    graded_rows, summary = grade_original_vs_rescored(rescored_df, actuals_df)
    graded_rows.to_csv(args.out_rows, index=False)
    Path(args.out_summary).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
