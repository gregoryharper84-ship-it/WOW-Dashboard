"""Proposed non-serving guards for existing wow_postslate_grader.

Descriptive legacy CSV joins are NOT canonical official-event attribution.
No scoring, certification, IO, or authority is granted by this module.
"""
from __future__ import annotations

import math
import pandas as pd

KEYS = ("Player", "Matchup", "Market")
ACTUAL_COLUMNS = ("Actual_Value", "Actual_Minutes", "Actual_PTS", "Actual_REB", "Actual_AST")


def merge_research_actuals(forecasts: pd.DataFrame, actuals: pd.DataFrame):
    """Return descriptive matches and complete forecast-row reconciliation.

    Exact explicit market required. Refuse ambiguity rather than multiplying
    rows or guessing a market. Identical actual records may be collapsed.
    Missing official IDs means output remains descriptive, not a model join.
    """
    if not isinstance(forecasts, pd.DataFrame) or not isinstance(actuals, pd.DataFrame):
        raise TypeError("expected DataFrames")
    left, right = forecasts.copy(), actuals.copy()
    # Never use forecast-side actual values for an unmatched settlement.
    left = left.drop(columns=list(ACTUAL_COLUMNS), errors="ignore")
    # Use internal names unlikely to collide; reject collisions explicitly.
    internal = ["_retro_row"] + ["_retro_" + k.lower() for k in KEYS]
    if any(k in left.columns or k in right.columns for k in internal):
        raise ValueError("reserved retro column collision")
    left["_retro_row"] = range(len(left))
    keys = internal[1:]
    for frame in (left, right):
        for key, name in zip(keys, KEYS):
            frame[key] = (frame[name].astype("string").str.strip().str.casefold()
                          .replace("", pd.NA) if name in frame else pd.NA)
    valid_l = left[keys].notna().all(axis=1)
    valid_r = right[keys].notna().all(axis=1)
    actual_cols = [k for k in ACTUAL_COLUMNS if k in right]
    if "Actual_Value" not in actual_cols:
        right["Actual_Value"] = float("nan")
        actual_cols.insert(0, "Actual_Value")
    right = right.loc[valid_r, keys + actual_cols].copy()
    right["Actual_Value"] = pd.to_numeric(right["Actual_Value"], errors="coerce")
    right = right.loc[right["Actual_Value"].map(lambda x: pd.notna(x) and math.isfinite(x) and x >= 0)]
    raw_valid_actuals = len(right)
    right = right.drop_duplicates()
    collapsed = raw_valid_actuals - len(right)
    ambiguous = right.loc[right.duplicated(keys, keep=False), keys].drop_duplicates()
    unique = right.loc[~right.duplicated(keys, keep=False)]
    result = left.loc[valid_l].merge(unique, how="left", on=keys, validate="many_to_one", indicator="_retro_merge")
    matched = result.loc[result["_retro_merge"] == "both"].copy()
    ambiguous_ids = set(map(tuple, ambiguous.itertuples(index=False, name=None)))
    matched_rows = set(matched["_retro_row"])
    statuses = []
    for _, row in left.iterrows():
        idx = int(row["_retro_row"])
        if not valid_l.iloc[idx]:
            status = "missing_explicit_descriptive_identity"
        elif tuple(row[k] for k in keys) in ambiguous_ids:
            status = "ambiguous_descriptive_actual"
        elif idx in matched_rows:
            status = "descriptive_match"
        else:
            status = "unmatched_actual"
        statuses.append({"forecast_row_index": idx, "status": status})
    matched = matched.drop(columns=internal + ["_retro_merge"])
    return matched, {"identity_basis": "DESCRIPTIVE_PLAYER_MATCHUP_MARKET_NOT_OFFICIAL_ID",
                     "forecast_rows": len(left), "matched_forecast_rows": len(matched),
                     "unmatched_forecast_rows": len(left) - len(matched),
                     "identical_actual_rows_collapsed": collapsed,
                     "ambiguous_actual_keys": len(ambiguous), "rows": statuses,
                     "model_attribution_verified": False, "can_execute": False}


def research_probability_fields(row, side: str, *, original: bool):
    """Never substitute challenger probabilities/distribution for original.

    Challenger fields are diagnostics from an unverified supplied CSV only.
    Explicit push probability and normalized masses are required; no fallback.
    """
    empty = {"p": math.nan, "mu": math.nan, "sd": math.nan, "lb": math.nan}
    if original:
        return empty
    try:
        more, push, less = (float(row[k]) for k in ("P_More", "P_Push", "P_Less"))
    except (TypeError, ValueError, KeyError):
        return empty
    if (side not in ("MORE", "LESS") or not all(math.isfinite(x) and 0 <= x <= 1 for x in (more, push, less))
            or abs(more + push + less - 1) > 0.00016 or push >= 1 or more + less <= 0):
        return empty
    p = (more if side == "MORE" else less) / (more + less)
    def finite(key):
        try:
            x = float(row[key]); return x if math.isfinite(x) else math.nan
        except (TypeError, ValueError, KeyError):
            return math.nan
    mu, sd = finite("Sim_Mean"), finite("Sim_SD")
    if not (mu >= 0 and sd > 0):
        mu = sd = math.nan
    lb = finite("Epistemic_Lower_Bound")
    best_side = row.get("Best_Sim_Side")
    if not isinstance(best_side, str) or best_side != side or not 0 <= lb <= p:
        lb = math.nan
    return {"p": p, "mu": mu, "sd": sd, "lb": lb}
