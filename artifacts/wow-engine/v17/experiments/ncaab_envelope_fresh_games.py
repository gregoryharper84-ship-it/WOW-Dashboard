"""Check the NCAAB envelope interval on games played after it was written (#1391).

``envelope_post_hoc`` was added on 2026-12-16 after the V1 result, so the V1 replay
could not support it. This reads the graded live captures committed next to the
report and applies the five V1 checks, unchanged, to games that start at or after
the commit that defined the rule.

    python -m v17.experiments.ncaab_envelope_fresh_games ROWS_AND_REPORT.json

Offline research only: no network, database, registration, publication or execution.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any

import numpy as np

from v17 import forward_bound_calibrator as frozen
from v17.experiments import ncaab_centered_bound_challenger as v1
from v17.forward_evidence import bound_lower_bound

CAN_EXECUTE = False
ARM = "envelope_post_hoc"
PROTOCOL: dict[str, Any] = {
    "version": "NCAAB_ENVELOPE_FRESH_GAMES_V1",
    "change_class": "C",
    "rule": "envelope_post_hoc exactly as committed in 5f812c0e",
    "games": (
        "wow_v17_forward_evidence_graded, registration c11c3aff-0b9c-4247-9eff-48746324bec5, bound "
        "NCAAB_SELECTED_WILSON_LB_V1: latest capture before tip, start at or after fresh_from."),
    "fresh_from": "2026-12-16T15:12:28+00:00",
    "checks": "The five V1 checks, unchanged, with the envelope in the challenger's place.",
    "true_by_construction": ["intervals_contain_their_forecast", "top_bin_not_worse"],
    "prior_exposure": (
        "The rule for this check was written at 2026-12-21T16:23Z, before per-game results were read. The "
        "incumbent's overall live gap (+0.0359 on 494 games) had already been seen that day."),
    "can_execute": False,
    "probability_publishable": False,
}


def evaluate(rows: Sequence[Sequence[Any]], bins: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """rows: [event id, start, home probability, outcome, stored lower bound]."""
    for event_id, _, p_home, outcome, stored in rows:
        if outcome not in ("HOME", "AWAY") or abs(
                bound_lower_bound({"HOME": p_home, "AWAY": 1.0 - p_home}, bins)[1] - stored) > 1e-9:
            raise RuntimeError(f"NCAAB_FRESH_GAME_ROW_INVALID:{event_id}")
    p, hit = v1.selected(np.asarray([row[2] for row in rows]), np.asarray([int(row[3] == "HOME") for row in rows]))
    arms = v1.evaluate(p, hit, np.asarray([row[1][:10] for row in rows]), bins)
    old = np.asarray([v1.incumbent(float(value), bins) for value in p])
    outside, strong = (old[:, 0] > p) | (old[:, 1] < p), old[:, 0] >= 0.65

    def count(mask: np.ndarray) -> dict[str, Any]:
        return {"n": int(mask.sum()), "won": int(hit[mask].sum()), "mean_probability": float(p[mask].mean())}

    return {"dates": len({row[1][:10] for row in rows}), "incumbent": arms["incumbent"], "envelope": arms[ARM],
            "outside_incumbent_interval": count(outside), "lower_bound_065": count(strong),
            "lower_bound_065_and_outside": count(strong & outside),
            "bands_with_minimum_n": sum(b["n"] >= v1.PROTOCOL["band_minimum_n"] for b in arms[ARM]["bands"])}


def build_report(rows: Sequence[Sequence[Any]]) -> dict[str, Any]:
    bins = frozen.load_frozen(frozen.NCAAB_BOUND_CALIBRATOR_ID)["bins"]
    start = datetime.fromisoformat(PROTOCOL["fresh_from"])
    fresh = evaluate([row for row in rows if datetime.fromisoformat(row[1]) >= start], bins)
    # V1's own decision rule, with the envelope in the challenger's place.
    part = {"challenger": fresh["envelope"], "incumbent": fresh["incumbent"]}
    decided = v1.decide({"fresh_games": part}, part)
    return {"protocol": PROTOCOL, "fresh_games": fresh, "all_live_games": evaluate(rows, bins), **decided,
            "can_execute": False, "probability_publishable": False}


if __name__ == "__main__":
    path = Path(sys.argv[1])
    document = json.loads(path.read_text(encoding="utf-8"))
    document["report"] = build_report(document["rows"])
    rows_text = ",\n".join("  " + json.dumps(row) for row in document["rows"])
    path.write_text('{"report": ' + json.dumps(document["report"], indent=1, sort_keys=True)
                    + ',\n"rows": [\n' + rows_text + "\n]}\n", encoding="utf-8")
