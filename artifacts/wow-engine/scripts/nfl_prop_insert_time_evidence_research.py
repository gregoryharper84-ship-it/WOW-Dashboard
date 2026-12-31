"""Research only (#491): what shows that a quarantined NFL prop was pregame?

A sensitivity analysis on exported rows. No row it finds is accepted, eligible or
prospective evidence. Nothing in the runtime imports this file, and it never
touches the database, the quarantine, a threshold or a stored row.

Live rule (v17/prop_evidence_chronology.py, unchanged):
    captured_at <= model_timestamp <= locked_at < event_start_time

Withdrawn: an earlier version trusted another transaction with a higher id that
STARTED before kickoff. That proves nothing. PostgreSQL fixes now() when a
transaction starts but assigns its id at its first write, so both writes can
happen after kickoff (review comment 8257585595, reproduced on PostgreSQL 16).

Two kinds of support are counted instead. Both rest on the order in which one
client sent its requests, which the code shows and the database does not record:
    DIRECT_RECEIPT  the scoring call saved its own receipt, which passes the LIVE
                    rule unchanged, and returned before the collector's row began.
    NEXT_ROW        the collector began its next row of the same run before
                    kickoff, which it does only after this row was saved.
can_execute=false.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

ENGINE = Path(__file__).resolve().parents[1]
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import nfl_prop_model_adapter as adapter  # noqa: E402
from v17.prop_evidence_chronology import (  # noqa: E402
    CAPTURE_UNPROVEN,
    SCORED_AFTER_LOCK,
    SCORED_BEFORE_CAPTURE,
    _aware,
    lock_order_blocker,
)

DIRECT_RECEIPT = "DIRECT_RECEIPT"
NEXT_ROW = "NEXT_ROW"
RECEIPT_MATCH = ("source_snapshot_id", "direction", "model_artifact_checksum", "model_timestamp",
                 "event_start_time")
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


def _times_in_order(row: Mapping[str, Any]) -> bool:
    """Capture, score, insert start, kickoff; the snapshot states the same kickoff."""
    captured, scored = _aware(row.get("captured_at")), _aware(row.get("model_timestamp"))
    created, start = _aware(row.get("created_at")), _aware(row.get("event_start_time"))
    if None in (captured, scored, created, start):
        return False
    return captured <= scored <= created < start and _aware(row.get("snapshot_event_start_time")) == start


def direct_receipt(row: Mapping[str, Any], receipts: Sequence[Mapping[str, Any]]) -> bool:
    """The same score's own receipt passes the live rule and was saved first."""
    if not _times_in_order(row):
        return False
    return any(
        all(receipt.get(k) is not None and receipt.get(k) == row.get(k) for k in RECEIPT_MATCH)
        and float(receipt["raw_model_probability"]) == float(row["raw_model_probability"])
        and _times_in_order(receipt) and live_rule(receipt) is None
        and _aware(receipt["created_at"]) < _aware(row["created_at"])
        and int(receipt["prediction_xid"]) < int(row["prediction_xid"])
        for receipt in receipts
    )


def next_row(row: Mapping[str, Any], following: Mapping[str, Any] | None) -> bool:
    """The next row of the same collector run began before this row's kickoff."""
    if following is None or not _times_in_order(row):
        return False
    began = _aware(following.get("created_at"))
    return (began is not None
            and _aware(row["created_at"]) < began < _aware(row["event_start_time"])
            and int(row["prediction_xid"]) < int(following["prediction_xid"]))


def following_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Each row's successor in its run. The old lock is the run start, so it names
    the run; routes ran in parallel, so the market is part of the name."""
    runs: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        if lock_order_blocker(row) == SCORED_AFTER_LOCK:
            runs[(str(row["stat_type"]), str(row["locked_at"]))].append(row)
    successors: dict[str, Mapping[str, Any]] = {}
    for run in runs.values():
        run.sort(key=lambda r: int(r["prediction_xid"]))
        successors.update({a["prediction_id"]: b for a, b in zip(run, run[1:])})
    return successors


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


def reconcile(rows: Sequence[Mapping[str, Any]], support: Mapping[str, set[str]]) -> dict[str, Any]:
    """Put every settled prop in exactly one cell. One supporting row is enough."""
    groups: dict[tuple[str, str, str, float], set[str]] = defaultdict(set)
    for row in rows:
        if settled(row):
            groups[thesis(row)] |= support[row["prediction_id"]]
    out: dict[str, Counter[str]] = defaultdict(Counter)
    for key, found in groups.items():
        cell = ("passes_live_rule" if "LIVE" in found
                else "quarantined_both" if {DIRECT_RECEIPT, NEXT_ROW} <= found
                else "quarantined_direct_receipt_only" if DIRECT_RECEIPT in found
                else "quarantined_next_row_only" if NEXT_ROW in found
                else "quarantined_no_support")
        for market in (key[2], "ALL"):
            out[market]["settled_props"] += 1
            out[market][cell] += 1
    names = ("settled_props", "passes_live_rule", "quarantined_both", "quarantined_direct_receipt_only",
             "quarantined_next_row_only", "quarantined_no_support")
    return {market: {name: counts[name] for name in names} for market, counts in sorted(out.items())}


def build_report(predictions: Sequence[dict[str, Any]], receipts: Sequence[dict[str, Any]],
                 snapshots: Sequence[dict[str, Any]], artifacts: Sequence[dict[str, Any]],
                 schedule: Mapping[str, datetime]) -> dict[str, Any]:
    by_snapshot: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for receipt in receipts:
        by_snapshot[(receipt["source_snapshot_id"], receipt["direction"])].append(receipt)
    successors = following_rows(predictions)
    support: dict[str, set[str]] = {}
    for row in predictions:
        found = {"LIVE"} if live_rule(row) is None else set()
        if direct_receipt(row, by_snapshot[(row["source_snapshot_id"], row["direction"])]):
            found.add(DIRECT_RECEIPT)
        if next_row(row, successors.get(row["prediction_id"])):
            found.add(NEXT_ROW)
        support[row["prediction_id"]] = found
    graded = [r for r in predictions if settled(r)]
    margins = [(_aware(r["event_start_time"]) - _aware(r["created_at"])).total_seconds() for r in graded]
    return {
        "scope": "NFL forward rows, WOW_PROP_FITTED_MODEL_V1, kickoff before 2026-12-31",
        "status": "SENSITIVITY_ANALYSIS_ONLY",
        "withdrawn_method": "HIGHER_TRANSACTION_ID_WITNESS_IS_NOT_PROOF",
        "rows": {"exported": len(predictions), "direct_receipts": len(receipts), "settled": len(graded),
                 "void": sum(r.get("void") is True for r in predictions),
                 "no_outcome": sum(r.get("outcome_xid") is None for r in predictions)},
        "settled_props": reconcile(predictions, support),
        "settled_rows_live_rule": dict(sorted(Counter(str(live_rule(r) or "PASS") for r in graded).items())),
        "seconds_from_insert_start_to_kickoff": {"smallest": min(margins)},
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
    names = ("predictions", "direct_receipts", "snapshots", "artifacts")
    loaded = [json.loads((args.inputs / f"{name}.json").read_text()) for name in names]
    report = build_report(*loaded, kickoffs(args.inputs / "games.csv"))
    report["input_sha256"] = {
        name: hashlib.sha256((args.inputs / name).read_bytes()).hexdigest()
        for name in [f"{n}.json" for n in names] + ["games.csv"]
    }
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
