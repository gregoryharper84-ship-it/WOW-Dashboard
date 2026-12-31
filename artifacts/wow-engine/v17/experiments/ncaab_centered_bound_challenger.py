"""Does centering the frozen NCAAB bound on each forecast fix it without new fitting? (#1391)

The frozen table gives every forecast in a bin the same interval. A forecast near
a bin edge can then sit outside its own interval, above or below. The challenger
keeps the same bins and applies each bin's margins to the forecast itself:

    lower = p - max(0, raw_mean - wilson_lower)
    upper = min(1, p + max(0, wilson_upper - raw_mean))

    python -m v17.experiments.ncaab_centered_bound_challenger SOURCE_DIR CANDIDATE.json REPORT.json

SOURCE_DIR holds SportsDataverse ``team_box_{2022..2027}.csv``. CANDIDATE.json is
the frozen candidate row (artifact_payload, calibrator_payload, raw_brier). Offline
research only: no network, database, registration, publication or execution, and no
change to any production route, threshold or calibrator.

PROTOCOL was fixed before any result was computed. A changed question needs a new version.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import numpy as np

from v17 import binary_candidate_lifecycle as binary
from v17 import forward_bound_calibrator as frozen
from v17 import ncaab_sportsdataverse_candidate as ncaab

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
YEARS = tuple(range(2022, 2028))
CURRENT = YEARS[-1]
Interval = tuple[float, float]

PROTOCOL: dict[str, Any] = {
    "version": "NCAAB_CENTERED_BOUND_CHALLENGER_V1",
    "change_class": "C",
    "incumbent": "NCAAB_SELECTED_WILSON_LB_V1: the nearest bin's interval, unchanged.",
    "challenger": "The same frozen bins; each bin's margins around its mean forecast are applied to the forecast.",
    "descriptive_only": "CAPPED: the incumbent interval stretched just enough to contain the forecast.",
    "evaluation": {
        "untouched_test_block": "The frozen candidate's own test block (2025-26), features as fitted.",
        "current_season": "2026-27 to date, features from the current and previous season, as the live lane builds them.",
    },
    "bands": "The frozen bin edges, with the top bin split where the incumbent bound equals the forecast.",
    "band_minimum_n": 50,
    "bootstrap": {"unit": "game date", "draws": 2000, "seed": 20261216},
    "gate_floor": -0.03,
    "supported_when_all": [
        "No challenger interval excludes its own forecast, in either slice.",
        "Hit rate minus mean lower bound is at least 0 in both slices.",
        "The date-bootstrap 95% lower limit of that gap is at or above the gate floor in both slices.",
        "Pooled, no band of 50 or more games has a mean lower bound above the 95% Wilson upper limit of its hit rate.",
        "Pooled, the worst gap among the bands of the top bin is no lower than the incumbent's.",
    ],
    "prior_exposure": (
        "The test block was already used to check the incumbent's overall gap, and the defect was found on "
        "2026-27 forecasts. Neither slice is fresh evidence for a certification."
    ),
    "can_execute": False,
    "probability_publishable": False,
}


def _nearest(p: float, bins: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """The capture guard's mapping: nearest raw_mean, ties to the lowest bin index."""
    return min(bins, key=lambda row: (abs(float(row["raw_mean"]) - p), int(row["bin_index"])))


def incumbent(p: float, bins: Sequence[Mapping[str, Any]]) -> Interval:
    row = _nearest(p, bins)
    return float(row["wilson_lower"]), float(row["wilson_upper"])


def centered(p: float, bins: Sequence[Mapping[str, Any]]) -> Interval:
    row = _nearest(p, bins)
    mean = float(row["raw_mean"])
    return (p - max(0.0, mean - float(row["wilson_lower"])),
            min(1.0, p + max(0.0, float(row["wilson_upper"]) - mean)))


def capped(p: float, bins: Sequence[Mapping[str, Any]]) -> Interval:
    lower, upper = incumbent(p, bins)
    return min(lower, p), max(upper, p)


def envelope(p: float, bins: Sequence[Mapping[str, Any]]) -> Interval:
    """POST HOC, added after the V1 result. The wider side of the incumbent and the centered interval."""
    (old_lower, old_upper), (lower, upper) = incumbent(p, bins), centered(p, bins)
    return min(old_lower, lower), max(old_upper, upper)


ARMS: dict[str, Callable[[float, Sequence[Mapping[str, Any]]], Interval]] = {
    "incumbent": incumbent, "challenger": centered, "capped": capped,
    "envelope_post_hoc": envelope}


POST_HOC: dict[str, Any] = {
    "arm": "envelope_post_hoc",
    "status": "POST_HOC_NOT_PRE_REGISTERED",
    "definition": "lower = min(incumbent, challenger); upper = max(incumbent, challenger).",
    "why_it_is_safe_by_construction": (
        "Its lower bound is never above the incumbent's and its upper bound is never below, for any forecast. "
        "So it cannot pass a game that the incumbent would stop for a low bound, and any lower-bound gap "
        "measured on the incumbent is a floor for it. That holds without using the results."
    ),
    "does_not_change": "The V1 decision, which is about the challenger arm only.",
}


def band_edges(bins: Sequence[Mapping[str, Any]]) -> list[float]:
    top = bins[-1]
    return [0.5, *(float(row["raw_min"]) for row in bins[1:]), float(top["wilson_lower"]), 1.0]


def selected(home_p: np.ndarray, home_won: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    home = home_p >= 1.0 - home_p
    return np.where(home, home_p, 1.0 - home_p), np.where(home, home_won, 1 - home_won).astype(float)


def evaluate(p: np.ndarray, hit: np.ndarray, dates: np.ndarray, bins: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Every arm on the same games."""
    rule = PROTOCOL["bootstrap"]
    groups = [np.flatnonzero(dates == day) for day in np.unique(dates)]
    edges = band_edges(bins)
    out: dict[str, Any] = {}
    for name, arm in ARMS.items():
        interval = np.asarray([arm(float(value), bins) for value in p])
        lower, upper = interval[:, 0], interval[:, 1]
        delta = hit - lower
        sums = np.asarray([delta[g].sum() for g in groups])
        sizes = np.asarray([len(g) for g in groups])
        rng = np.random.default_rng(rule["seed"])
        picks = rng.integers(0, len(groups), size=(rule["draws"], len(groups)))
        boot = sums[picks].sum(axis=1) / sizes[picks].sum(axis=1)
        bands = []
        for index, (low, high) in enumerate(zip(edges, edges[1:])):
            inside = (p >= low) & ((p < high) if high < 1.0 else True)
            n = int(inside.sum())
            if not n:
                continue
            wins = int(hit[inside].sum())
            limits = binary._wilson(wins, n, frozen.WILSON_Z)
            bands.append({
                "low": low, "high": high, "in_top_bin": index >= len(edges) - 3, "n": n,
                "mean_probability": float(p[inside].mean()), "hit_rate": wins / n,
                "mean_lower_bound": float(lower[inside].mean()), "gap": float(delta[inside].mean()),
                "hit_rate_wilson_upper": float(limits[1]),
                "bound_too_high": bool(n >= PROTOCOL["band_minimum_n"] and lower[inside].mean() > limits[1]),
            })
        out[name] = {
            "n": len(p), "lower_above_forecast": int((lower > p).sum()), "upper_below_forecast": int((upper < p).sum()),
            "mean_probability": float(p.mean()), "hit_rate": float(hit.mean()),
            "mean_lower_bound": float(lower.mean()), "gap": float(delta.mean()),
            "gap_ci95": [float(value) for value in np.quantile(boot, (0.025, 0.975))], "bands": bands,
        }
    return out


def decide(slices: Mapping[str, Mapping[str, Any]], pooled: Mapping[str, Any]) -> dict[str, Any]:
    new = [part["challenger"] for part in slices.values()]

    def worst_top(arm: str) -> float:
        return min((band["gap"] for band in pooled[arm]["bands"] if band["in_top_bin"]), default=0.0)

    checks = {
        "intervals_contain_their_forecast": all(
            part["lower_above_forecast"] == 0 and part["upper_below_forecast"] == 0 for part in new),
        "gap_at_least_zero": all(part["gap"] >= 0.0 for part in new),
        "gap_ci_above_gate_floor": all(part["gap_ci95"][0] >= PROTOCOL["gate_floor"] for part in new),
        "no_band_bound_too_high": not any(band["bound_too_high"] for band in pooled["challenger"]["bands"]),
        "top_bin_not_worse": worst_top("challenger") >= worst_top("incumbent"),
    }
    return {"checks": checks, "decision": "SUPPORTED_FOR_REVIEW" if all(checks.values()) else "NOT_SUPPORTED",
            "promotion_authorized": False}


def run(parts: Mapping[str, tuple[np.ndarray, np.ndarray, np.ndarray]],
        bins: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    slices = {name: evaluate(*part, bins) for name, part in parts.items()}
    pooled = evaluate(*(np.concatenate([part[i] for part in parts.values()]) for i in range(3)), bins)
    return {"protocol": PROTOCOL, "slices": slices, "pooled": pooled, **decide(slices, pooled),
            "post_hoc": POST_HOC,
            "can_execute": False, "probability_publishable": False}


def _home_probability(rows: Sequence[Any], artifact: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    x, y = binary._matrix(rows, tuple(artifact["feature_names"]))
    z = ((x - np.asarray(artifact["scaler_mean"])) / np.asarray(artifact["scaler_scale"])) @ np.asarray(
        artifact["coefficients"]) + float(artifact["intercept"])
    return 1.0 / (1.0 + np.exp(-z)), y


def _games(source: Path) -> list[dict[str, Any]]:
    def read(url: str, timeout: int = 0) -> SimpleNamespace:
        return SimpleNamespace(status_code=200, content=(source / url.rsplit("/", 1)[1]).read_bytes())

    original, ncaab.requests = ncaab.requests, SimpleNamespace(get=read)
    try:
        return ncaab.fetch_games(seasons=YEARS)[0]
    finally:
        ncaab.requests = original


def build_report(source: Path, candidate: Mapping[str, Any]) -> dict[str, Any]:
    document = frozen.load_frozen(frozen.NCAAB_BOUND_CALIBRATOR_ID)
    bins, artifact = document["bins"], candidate["artifact_payload"]
    if candidate["calibrator_payload"]["method"] != binary.IDENTITY_CALIBRATION_METHOD:
        raise RuntimeError("NCAAB_CANDIDATE_CALIBRATOR_UNEXPECTED")
    games = _games(source)
    old = ncaab.build_training_rows([game for game in games if game["season"] < CURRENT])[0]
    home_p, home_won = _home_probability(old, artifact)
    start, end = int(artifact["train_end_index"]), int(artifact["calibration_end_index"])
    brier = float(np.mean((home_p[end:] - home_won[end:]) ** 2))
    refit = frozen.fit_selected_side(home_p[start:end], home_won[start:end])
    if abs(brier - float(candidate["raw_brier"])) > 1e-12 or any(
            (row["n"], row["wins"]) != (kept["n"], kept["wins"])
            or abs(row["raw_mean"] - kept["raw_mean"]) > 1e-12 for row, kept in zip(refit, bins, strict=True)):
        raise RuntimeError("NCAAB_FROZEN_TABLE_NOT_REPRODUCED")

    owner = {f"NCAAB:{game['game_id']}": game["season"] for game in games}
    recent = [game for game in games if game["season"] in (CURRENT - 1, CURRENT)]
    live = [row for row in ncaab.build_training_rows(recent)[0] if owner[row.event_id] == CURRENT]
    live_p, live_won = _home_probability(live, artifact)

    def part(p: np.ndarray, won: np.ndarray, rows: Sequence[Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return *selected(p, won), np.asarray([row.event_start_time[:10] for row in rows])

    report = run({"untouched_test_block": part(home_p[end:], home_won[end:], old[end:]),
                  "current_season": part(live_p, live_won, live)}, bins)
    report["reproduced"] = {"test_raw_brier": brier, "bins_sha256": document["bins_sha256"],
                            "artifact_checksum": document["binding"]["artifact_checksum"]}
    report["current_season_last_event"] = live[-1].event_start_time
    report["sources"] = {f"team_box_{year}.csv": sha256((source / f"team_box_{year}.csv").read_bytes()).hexdigest()
                         for year in YEARS}
    return report


if __name__ == "__main__":
    result = build_report(Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))
    Path(sys.argv[3]).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
