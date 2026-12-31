"""Research only (#491): can database insert time prove an NFL prop was pregame?

Compares the live chronology rule with a proposed one on exported rows. Nothing
in the runtime imports this file. It reads files, writes one report, and never
touches the database, the quarantine, a threshold or a stored row.

Live rule (v17/prop_evidence_chronology.py, unchanged):
    captured_at <= model_timestamp <= locked_at < event_start_time
Proposed rule, for review only:
    captured_at <= model_timestamp <= created_at < event_start_time, where the
    snapshot states the same kickoff AND transaction order backs created_at.

``created_at`` alone is not enough. It defaults to PostgreSQL ``now()``, which is
when the transaction STARTED, and a privileged writer could supply any value.
can_execute=false.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

ENGINE = Path(__file__).resolve().parents[1]
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import nfl_prop_model_adapter as adapter  # noqa: E402
from v17.prop_evidence_chronology import (  # noqa: E402
    CAPTURE_UNPROVEN,
    SCORED_BEFORE_CAPTURE,
    _aware,
    lock_order_blocker,
)

CREATED_UNPROVEN = "INSERT_TIME_UNPROVEN"
SCORED_AFTER_INSERT = "MODEL_SCORED_AFTER_INSERT"
INSERT_NOT_PREGAME = "INSERT_NOT_PREGAME"
KICKOFF_MISMATCH = "SNAPSHOT_KICKOFF_MISMATCH"
ORDER_UNPROVEN = "TRANSACTION_ORDER_UNPROVEN"
REPLAY_TOLERANCE = 1e-9


def live_rule(row: Mapping[str, Any]) -> str | None:
    """The deployed rule, applied to one exported row."""
    reason = lock_order_blocker(row)
    if reason is not None:
        return reason
    captured = _aware(row.get("captured_at"))
    if captured is None:
        return CAPTURE_UNPROVEN
    return SCORED_BEFORE_CAPTURE if captured > _aware(row["model_timestamp"]) else None


class WitnessIndex:
    """Earliest start time among other transactions that took a higher id."""

    def __init__(self, witnesses: Iterable[Mapping[str, Any]]) -> None:
        pairs = sorted((int(w["xid"]), _aware(w["created_at"])) for w in witnesses)
        # An UPDATE gives an old row a new, high id. Such a row would vouch for
        # a time it did not witness, so drop anything out of step with the rows
        # that took lower ids.
        self.dropped = 0
        kept: list[tuple[int, datetime]] = []
        newest: datetime | None = None
        for xid, created in pairs:
            if created is None or (newest is not None and created < newest):
                self.dropped += 1
                continue
            kept.append((xid, created))
            newest = created
        self._ids = [xid for xid, _ in kept]
        self._times = [created for _, created in kept]

    def next_after(self, xid: int) -> datetime | None:
        index = bisect_right(self._ids, xid)
        return self._times[index] if index < len(self._ids) else None


def proposed_rule(row: Mapping[str, Any], witnesses: WitnessIndex) -> str | None:
    captured, scored = _aware(row.get("captured_at")), _aware(row.get("model_timestamp"))
    created, start = _aware(row.get("created_at")), _aware(row.get("event_start_time"))
    if captured is None:
        return CAPTURE_UNPROVEN
    if scored is None or created is None or start is None:
        return CREATED_UNPROVEN
    if _aware(row.get("snapshot_event_start_time")) != start:
        return KICKOFF_MISMATCH
    if captured > scored:
        return SCORED_BEFORE_CAPTURE
    if scored > created:
        return SCORED_AFTER_INSERT
    if created >= start:
        return INSERT_NOT_PREGAME
    try:
        witness = witnesses.next_after(int(row["prediction_xid"]))
    except (KeyError, TypeError, ValueError):
        return ORDER_UNPROVEN
    # The witness took its id after this row did, and it began before kickoff.
    return None if witness is not None and witness < start else ORDER_UNPROVEN


def thesis(row: Mapping[str, Any]) -> tuple[str, str, str, float]:
    return (str(row["event_id"]), " ".join(str(row["player"]).split()).casefold(),
            str(row["stat_type"]), float(row["line"]))


def settled(row: Mapping[str, Any]) -> bool:
    return row.get("actual_stat") is not None and row.get("void") is not True \
        and row.get("settlement_timestamp") is not None


def replay_probability(row: Mapping[str, Any], snapshot: Mapping[str, Any],
                       payload: Mapping[str, Any]) -> float:
    """Recompute the raw probability from the stored snapshot and nothing else."""
    support, _ = adapter.distribution_for_vector(payload, adapter.feature_vector(snapshot))
    line, more = float(row["line"]), row["direction"] == "MORE"
    return sum(p for k, p in support.items() if (k > line if more else k < line))


def _season_week(game_id: str) -> tuple[int, int]:
    season, week = game_id.split("_")[:2]
    return int(season), int(week)


def leakage(rows: Sequence[Mapping[str, Any]], snapshots: Mapping[str, Mapping[str, Any]],
            artifacts: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    found: Counter[str] = Counter()
    worst = 0.0
    for row in rows:
        snapshot, artifact = snapshots[row["source_snapshot_id"]], artifacts[row["model_artifact_version"]]
        captured = _aware(row["captured_at"])
        games = snapshot["box_score_log"]
        found["own_game_in_history"] += any(g["game_id"] == row["event_id"] for g in games)
        found["game_not_from_an_earlier_week"] += any(
            _season_week(g["game_id"]) >= _season_week(row["event_id"]) for g in games)
        # Early snapshots store "2026-W02" instead of a date; the week check covers them.
        dates = [_aware(g["date"]) for g in games if "W" not in str(g["date"])]
        found["game_dated_at_or_after_capture"] += any(d is None or d >= captured for d in dates)
        found["source_time_after_capture"] += any(
            (_aware(v) or captured) > captured for v in (snapshot["source_timestamps"] or {}).values())
        found["snapshot_written_after_prediction"] += int(row["snapshot_xid"]) >= int(row["prediction_xid"])
        found["outcome_written_before_prediction"] += int(row["outcome_xid"]) <= int(row["prediction_xid"])
        found["outcome_written_before_kickoff"] += _aware(row["outcome_created_at"]) <= _aware(row["event_start_time"])
        found["artifact_newer_than_score"] += _aware(artifact["created_at"]) > _aware(row["model_timestamp"])
        found["artifact_checksum_differs"] += artifact["artifact_checksum"] != row["model_artifact_checksum"]
        gap = abs(replay_probability(row, snapshot, artifact["artifact_payload"]) - float(row["raw_model_probability"]))
        worst = max(worst, gap)
        found["score_not_reproduced_from_snapshot"] += gap > REPLAY_TOLERANCE
    keys = ("own_game_in_history", "game_not_from_an_earlier_week", "game_dated_at_or_after_capture",
            "source_time_after_capture", "snapshot_written_after_prediction",
            "outcome_written_before_prediction", "outcome_written_before_kickoff",
            "artifact_newer_than_score", "artifact_checksum_differs", "score_not_reproduced_from_snapshot")
    return {"rows_checked": len(rows), "violations": {k: int(found[k]) for k in keys},
            "largest_replay_difference": worst}


def kickoffs(path: Path) -> dict[str, datetime]:
    eastern = ZoneInfo("America/New_York")
    with path.open(newline="") as handle:
        return {
            game["game_id"]: datetime.fromisoformat(f"{game['gameday']}T{game['gametime']}")
            .replace(tzinfo=eastern).astimezone(timezone.utc)
            for game in csv.DictReader(handle) if game["season"] == "2026" and game["gametime"]
        }


def reconcile(rows: Sequence[Mapping[str, Any]], live: Mapping[str, str | None],
              proposed: Mapping[str, str | None]) -> dict[str, Any]:
    """Count settled props. A prop passes when at least one stored row passes."""
    groups: dict[tuple[str, str, str, float], list[str]] = defaultdict(list)
    for row in rows:
        if settled(row):
            groups[thesis(row)].append(row["prediction_id"])
    out: dict[str, Counter[str]] = defaultdict(Counter)
    for key, ids in groups.items():
        a, b = any(live[i] is None for i in ids), any(proposed[i] is None for i in ids)
        cell = {(True, True): "pass_both", (True, False): "live_only",
                (False, True): "proposed_only", (False, False): "pass_neither"}[(a, b)]
        for market in (key[2], "ALL"):
            out[market]["settled_props"] += 1
            out[market][cell] += 1
    names = ("settled_props", "pass_both", "proposed_only", "live_only", "pass_neither")
    return {market: {name: counts[name] for name in names} for market, counts in sorted(out.items())}


def build_report(predictions: Sequence[dict[str, Any]], snapshots: Sequence[dict[str, Any]],
                 artifacts: Sequence[dict[str, Any]], witnesses: Sequence[dict[str, Any]],
                 schedule: Mapping[str, datetime]) -> dict[str, Any]:
    index = WitnessIndex(witnesses)
    live = {r["prediction_id"]: live_rule(r) for r in predictions}
    proposed = {r["prediction_id"]: proposed_rule(r, index) for r in predictions}
    graded = [r for r in predictions if settled(r)]
    order = sorted(predictions, key=lambda r: int(r["prediction_xid"]))
    margins = [(_aware(r["event_start_time"]) - _aware(r["created_at"])).total_seconds() for r in graded]
    return {
        "scope": "NFL forward rows, WOW_PROP_FITTED_MODEL_V1, kickoff before 2026-12-31",
        "rows": {"exported": len(predictions), "settled": len(graded),
                 "void": sum(r.get("void") is True for r in predictions),
                 "no_outcome": sum(r.get("outcome_xid") is None for r in predictions)},
        "settled_props": reconcile(predictions, live, proposed),
        "settled_rows_by_reason": {
            "live": dict(sorted(Counter(str(live[r["prediction_id"]] or "PASS") for r in graded).items())),
            "proposed": dict(sorted(Counter(str(proposed[r["prediction_id"]] or "PASS") for r in graded).items())),
        },
        "transaction_order": {
            "created_at_out_of_order_with_transaction_id": sum(
                _aware(a["created_at"]) > _aware(b["created_at"]) for a, b in zip(order, order[1:])),
            "witnesses_used": len(index._ids), "witnesses_dropped_as_out_of_step": index.dropped,
        },
        "seconds_from_insert_to_kickoff": {"smallest": min(margins)},
        "kickoff_against_nflverse": {
            "rows_checked": len(graded),
            "no_schedule_row": sum(r["event_id"] not in schedule for r in graded),
            "different_kickoff": sum(schedule.get(r["event_id"]) != _aware(r["event_start_time"]) for r in graded),
        },
        "leakage": leakage(graded, {s["source_snapshot_id"]: s for s in snapshots},
                           {a["model_artifact_version"]: a for a in artifacts}),
        "eligibility_changed": False,
        "certification_performed": False,
        "can_execute": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="folder with the exports named in the .sql file")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    names = ("predictions", "snapshots", "artifacts", "witnesses")
    loaded = [json.loads((args.inputs / f"{name}.json").read_text()) for name in names]
    report = build_report(*loaded, kickoffs(args.inputs / "games.csv"))
    report["input_sha256"] = {
        name: hashlib.sha256((args.inputs / name).read_bytes()).hexdigest()
        for name in [f"{n}.json" for n in names] + ["games.csv"]
    }
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
