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

Counted instead:
    DIRECT_RECEIPT  the scoring call saved its own receipt, which passes the LIVE
                    rule unchanged, and returned before the collector's row began.
    NEXT_ROW        the collector began a later row of the same run before kickoff.
                    Not support for eligibility: the database has no run id.

A direct receipt does not say who asked for the score. The ledger id leaves out
the score time, so scoring a prop again returns the EXISTING receipt, and the
collector then copies that receipt's older score time. Origin is therefore
checked separately, and anything short of every check stays UNKNOWN.
can_execute=false.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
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


def _is_receipt_for(row: Mapping[str, Any], receipt: Mapping[str, Any]) -> bool:
    return (
        all(receipt.get(k) is not None and receipt.get(k) == row.get(k) for k in RECEIPT_MATCH)
        and float(receipt["raw_model_probability"]) == float(row["raw_model_probability"])
        and _times_in_order(receipt) and live_rule(receipt) is None
        and _aware(receipt["created_at"]) < _aware(row["created_at"])
        and int(receipt["prediction_xid"]) < int(row["prediction_xid"])
    )


def direct_receipt(row: Mapping[str, Any], receipts: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The same score's own receipt, if it passes the live rule and was saved first."""
    if not _times_in_order(row):
        return None
    return next((receipt for receipt in receipts if _is_receipt_for(row, receipt)), None)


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


CORROBORATED = "COLLECTOR_CORROBORATED"
OTHER_WRITER = "OTHER_REQUEST_RECORDED"
DISCOVERY_LABEL = "WOW_AUTONOMOUS_DISCOVERY_LINE"
REQUEST_LOOKBACK = timedelta(days=10)
# A direct POST /score-prop leaves no database record. The web request log is the
# only trace, and its oldest entry is this one. Every /score-prop call since then
# was rejected (405, 401, 422, 422), so none saved a receipt.
REQUEST_LOG_BEGINS = datetime(2026, 12, 17, 14, 9, 39, tzinfo=timezone.utc)


def _name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


class OriginEvidence:
    """Records from outside the prediction row that bear on who caused a receipt."""

    def __init__(self, jobs: Sequence[Mapping[str, Any]], requests: Sequence[Mapping[str, Any]],
                 snapshots: Mapping[str, Mapping[str, Any]]) -> None:
        self._jobs = [(_aware(j["started_at"]), _aware(j["completed_at"]), j) for j in jobs]
        self._snapshots = snapshots
        self._receipts = {str(r["prediction_id"]) for r in requests if r.get("prediction_id")}
        self._asked_snapshots = {str(r["source_snapshot_id"]) for r in requests if r.get("source_snapshot_id")}
        self._asked: dict[str, list[datetime]] = defaultdict(list)
        for request in requests:
            when = _aware(request.get("run_created_at")) or _aware(request.get("row_created_at"))
            if when is not None:
                self._asked[_name(request.get("player"))].append(when)

    def job_for(self, row: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """The one collector job whose step contains both the run start and this save.

        Actions reports whole seconds, so the end is allowed one more."""
        began, saved = _aware(row["locked_at"]), _aware(row["created_at"])
        found = [j for start, end, j in self._jobs
                 if start <= began and saved < end + timedelta(seconds=1)]
        return found[0] if len(found) == 1 else None

    def classify(self, row: Mapping[str, Any], receipt: Mapping[str, Any]) -> str:
        if str(receipt["prediction_id"]) in self._receipts:
            return OTHER_WRITER
        saved = _aware(receipt["created_at"])
        if saved < _aware(row["locked_at"]):
            return "UNKNOWN_RECEIPT_OLDER_THAN_RUN"
        if self.job_for(row) is None:
            return "UNKNOWN_NO_SINGLE_COLLECTOR_JOB"
        snapshot = self._snapshots.get(row["source_snapshot_id"]) or {}
        if DISCOVERY_LABEL not in (snapshot.get("source_timestamps") or {}):
            return "UNKNOWN_CANDIDATE_NOT_FROM_SLATE_DISCOVERY"
        if row["source_snapshot_id"] in self._asked_snapshots:
            return "UNKNOWN_SNAPSHOT_IN_A_PERSON_REQUEST"
        # Any market for the same player counts, because request names vary.
        if any(saved - REQUEST_LOOKBACK <= asked <= saved for asked in self._asked[_name(row["player"])]):
            return "UNKNOWN_PLAYER_REQUESTED_EARLIER"
        if saved < REQUEST_LOG_BEGINS:
            return "UNKNOWN_BEFORE_REQUEST_LOGS"
        return CORROBORATED


def saves_in_order(source: str, function: str, first: str, then: str | None) -> bool:
    """In ``function``, ``first`` is called, plainly and before ``then`` or a return.

    A source check of one version, not a record that the version ran."""
    node = next((n for n in ast.walk(ast.parse(source))
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function), None)
    if node is None or isinstance(node, ast.AsyncFunctionDef):
        return False
    calls: dict[str, list[int]] = defaultdict(list)
    returns = [n.lineno for n in ast.walk(node) if isinstance(n, ast.Return)]
    for call in (n for n in ast.walk(node) if isinstance(n, ast.Call)):
        target = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
        calls[target].append(call.lineno)
    if calls["submit"] or calls["Thread"] or calls["run_in_executor"] or not calls[first]:
        return False
    after = calls[then] if then else returns
    return bool(after) and max(calls[first]) <= max(after) and (then is None or max(calls[first]) < min(after))


CODE_CHECKS = {
    "ledger.py": ("insert_prediction", "insert", None),
    "api_prod_market.py": ("score_prop", "_persist_fn", None),
    "v17__prop_universal_forward_evidence.py": ("run_generic_forward_route", "score_prop", "_persist_prediction"),
}


def code_versions(folder: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted(folder.iterdir()):
        name, commit = path.name.split("@")
        out.append({"file": name.replace("__", "/"), "commit": commit,
                    "saves_in_order": saves_in_order(path.read_text(), *CODE_CHECKS[name])})
    return out


def run_contamination(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Signs that one (market, run start) group holds more than one run."""
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[(str(row["stat_type"]), str(row["locked_at"]))].append(row)
    repeated = sum(len({(thesis(r), r["direction"]) for r in group}) < len(group) for group in groups.values())
    split = 0
    for group in groups.values():
        # One run scores MORE then LESS for each prop. Two mixed runs would not.
        order = [(thesis(r), r["direction"]) for r in sorted(group, key=lambda r: int(r["prediction_xid"]))]
        positions = {key: i for i, key in enumerate(order)}
        split += any(d == "MORE" and (k, "LESS") in positions and positions[(k, "LESS")] != i + 1
                     for (k, d), i in positions.items())
    return {"groups": len(groups), "groups_repeating_a_prop_and_side": repeated,
            "groups_with_more_and_less_apart": split}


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


NO_RECEIPT = "UNKNOWN_NO_DIRECT_RECEIPT"


def origins(rows: Sequence[Mapping[str, Any]], receipts: Sequence[Mapping[str, Any]],
            evidence: OriginEvidence) -> list[dict[str, Any]]:
    """One line per settled quarantined prop. The strictest finding wins."""
    by_snapshot: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for receipt in receipts:
        by_snapshot[(receipt["source_snapshot_id"], receipt["direction"])].append(receipt)
    groups: dict[tuple[str, str, str, float], list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        if settled(row):
            groups[thesis(row)].append(row)
    lines = []
    for key, group in groups.items():
        if any(live_rule(row) is None for row in group):
            continue
        found = []
        for row in sorted(group, key=lambda r: int(r["prediction_xid"])):
            receipt = direct_receipt(row, by_snapshot[(row["source_snapshot_id"], row["direction"])])
            if receipt is not None:
                found.append((evidence.classify(row, receipt), row, receipt))
        # Another recorded request on either side marks the whole prop.
        rank = {OTHER_WRITER: 0, CORROBORATED: 1}
        origin, row, receipt = min(found, key=lambda f: rank.get(f[0], 2)) if found else (NO_RECEIPT, group[0], None)
        job = evidence.job_for(row) if receipt is not None else None
        lines.append({"stat_type": key[2], "origin": origin, "prediction_id": row["prediction_id"],
                      "receipt_id": receipt["prediction_id"] if receipt else "",
                      "source_snapshot_id": row["source_snapshot_id"], "direction": row["direction"],
                      "actions_run_id": job["run_id"] if job else "", "actions_job_id": job["job_id"] if job else ""})
    return sorted(lines, key=lambda r: (r["stat_type"], r["prediction_id"]))


def reconcile(rows: Sequence[Mapping[str, Any]], lines: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Every settled prop is in exactly one cell."""
    passing = {thesis(r) for r in rows if settled(r) and live_rule(r) is None}
    out: dict[str, Counter[str]] = defaultdict(Counter)
    for market, cell in [(k[2], "PASSES_LIVE_RULE") for k in passing] + [(r["stat_type"], r["origin"]) for r in lines]:
        for name in (market, "ALL"):
            out[name]["settled_props"] += 1
            out[name][cell] += 1
    return {market: dict(sorted(counts.items())) for market, counts in sorted(out.items())}


def build_report(predictions: Sequence[dict[str, Any]], receipts: Sequence[dict[str, Any]],
                 snapshots: Sequence[dict[str, Any]], artifacts: Sequence[dict[str, Any]],
                 requests: Sequence[dict[str, Any]], jobs: Sequence[dict[str, Any]],
                 schedule: Mapping[str, datetime], versions: Sequence[dict[str, Any]],
                 ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    by_id = {s["source_snapshot_id"]: s for s in snapshots}
    lines = origins(predictions, receipts, OriginEvidence(jobs, requests, by_id))
    graded = [r for r in predictions if settled(r)]
    successors = following_rows(predictions)
    ordered = {thesis(r) for r in graded if next_row(r, successors.get(r["prediction_id"]))}
    margins = [(_aware(r["event_start_time"]) - _aware(r["created_at"])).total_seconds() for r in graded]
    return {
        "scope": "NFL forward rows, WOW_PROP_FITTED_MODEL_V1, kickoff before 2026-12-31",
        "status": "SENSITIVITY_ANALYSIS_ONLY",
        "withdrawn_method": "HIGHER_TRANSACTION_ID_WITNESS_IS_NOT_PROOF",
        "rows": {"exported": len(predictions), "direct_receipts": len(receipts), "settled": len(graded),
                 "void": sum(r.get("void") is True for r in predictions),
                 "no_outcome": sum(r.get("outcome_xid") is None for r in predictions)},
        "settled_props": reconcile(predictions, lines),
        "next_row_order_only_not_support": {"settled_props": len(ordered)},
        "run_contamination": run_contamination(predictions),
        "code_versions": list(versions),
        "settled_rows_live_rule": dict(sorted(Counter(str(live_rule(r) or "PASS") for r in graded).items())),
        "seconds_from_insert_start_to_kickoff": {"smallest": min(margins)},
        "kickoff_against_nflverse": {
            "rows_checked": len(graded),
            "no_schedule_row": sum(r["event_id"] not in schedule for r in graded),
            "different_kickoff": sum(schedule.get(r["event_id"]) != _aware(r["event_start_time"]) for r in graded),
        },
        "leakage": leakage(graded, by_id, {a["model_artifact_version"]: a for a in artifacts}),
        "eligibility_changed": False,
        "certification_performed": False,
        "can_execute": False,
    }, lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="folder with the exports named in the .sql file")
    parser.add_argument("--out", type=Path, required=True, help="folder for report.json and origins.csv")
    args = parser.parse_args()
    names = ("predictions", "direct_receipts", "snapshots", "artifacts", "other_requests", "collector_jobs")
    loaded = [json.loads((args.inputs / f"{name}.json").read_text()) for name in names]
    report, lines = build_report(*loaded, kickoffs(args.inputs / "games.csv"), code_versions(args.inputs / "code"))
    report["input_sha256"] = {
        name: hashlib.sha256((args.inputs / name).read_bytes()).hexdigest()
        for name in [f"{n}.json" for n in names] + ["games.csv"]
    }
    (args.out / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    with (args.out / "origins.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(lines[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(lines)


if __name__ == "__main__":
    main()
