"""Build the live WOW engineering dispatch queue from GitHub issue truth plus routing metadata.

The manifest is configuration only: it defines approved active issue IDs, engineering
priority, work-stream membership, and explicit conflict ownership. GitHub remains
authoritative for whether an issue is open. No sporting probability behavior lives here.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

# Issue labels that take an incident out of automatic (AUTO) selection. Same
# set as engineering_24x7_selector.STOP_LABELS (a drift test pins them). A
# standing incident-scoped refusal is recorded as `needs-owner`; the owner
# removing the label is the authorized resolution (#1021, owner 2026-12-14).
#
# Explicit owner holds are owner decisions or permanent dispositions and always
# block selection. Recoverable holds are temporary automation controls; the
# autonomous controller re-evaluates them every cycle so a cleared condition
# never needs the owner to say "proceed" again.
OWNER_HOLD_LABELS = frozenset({
    "needs-owner", "security-hold", "do-not-automate", "duplicate", "wontfix",
})
RECOVERABLE_HOLD_LABELS = frozenset({"blocked", "no-autobuild", "no-auto-build"})
AUTOMATION_HOLD_LABELS = OWNER_HOLD_LABELS | RECOVERABLE_HOLD_LABELS


def _issue_labels(issue: dict[str, Any]) -> list[str] | None:
    """Lower-cased label names, or None when the fetch did not request labels."""
    if "labels" not in issue:
        return None
    raw = issue["labels"]
    if not isinstance(raw, list):
        raise ValueError("ISSUE_LABELS_INVALID")
    names = []
    for label in raw:
        name = label.get("name") if isinstance(label, dict) else label
        if not isinstance(name, str) or not name.strip():
            raise ValueError("ISSUE_LABELS_INVALID")
        names.append(name.strip().lower())
    return sorted(set(names))


AUTOMATION_HOLD_UNVERIFIED = "labels-unverified"


# A worker can only repair one defect. A program spans several, and a VERIFY
# incident already has its repair merged, so neither may cost a coding run.
WORK_TYPE_HOLDS = {
    "REPAIR": None,
    "PROGRAM": "PROGRAM_NOT_SINGLE_DEFECT",
    "VERIFY": "VERIFICATION_ONLY",
}


def work_type_hold(record: dict[str, Any]) -> str | None:
    """Why this manifest entry or queue record is not coding work, if it is not."""
    return WORK_TYPE_HOLDS[str(record.get("work_type") or "REPAIR")]


def _verified_labels(record: dict[str, Any]) -> set[str] | None:
    labels = record.get("labels")
    if record.get("labels_verified") is not True or not isinstance(labels, list):
        return None
    normalized = set()
    for label in labels:
        if not isinstance(label, str) or not label.strip():
            return None
        normalized.add(label.strip().lower())
    return normalized


def _split_hold_labels(record: dict[str, Any]) -> tuple[list[str], list[str]]:
    normalized = _verified_labels(record)
    if normalized is None:
        # Missing label evidence fails closed as an explicit hold.
        return [AUTOMATION_HOLD_UNVERIFIED], []
    return (sorted(OWNER_HOLD_LABELS.intersection(normalized)),
            sorted(RECOVERABLE_HOLD_LABELS.intersection(normalized)))


def explicit_hold_labels(record: dict[str, Any]) -> list[str]:
    """Owner holds and unverified labels: never re-evaluated by automation."""
    return _split_hold_labels(record)[0]


def recoverable_hold_labels(record: dict[str, Any]) -> list[str]:
    """Temporary automation holds that the controller re-evaluates each cycle."""
    return _split_hold_labels(record)[1]


def automation_hold_labels(record: dict[str, Any]) -> list[str]:
    """Known hold labels on a dispatch record; missing label evidence holds."""
    owner, recoverable = _split_hold_labels(record)
    return sorted(set(owner) | set(recoverable))


def _validate_manifest(manifest: dict[str, Any]) -> None:
    if manifest.get("can_execute") is not False:
        raise ValueError("dispatch manifest must preserve can_execute=false")
    if manifest.get("terminal_authority") != "V17_TERMINAL_REDUCER":
        raise ValueError("dispatch manifest must preserve V17_TERMINAL_REDUCER")

    seen: set[int] = set()
    for stream_name in ("restoration", "acceleration"):
        entries = manifest.get(stream_name)
        if not isinstance(entries, list):
            raise ValueError(f"{stream_name} must be a list")
        for entry in entries:
            number = int(entry["issue_number"])
            if number in seen:
                raise ValueError(f"duplicate issue_number in dispatch manifest: {number}")
            seen.add(number)
            if str(entry.get("severity") or "").upper() not in {"P0", "P1", "P2", "P3", "P4"}:
                raise ValueError(f"invalid severity for issue {number}")
            if int(entry.get("priority_rank") or 0) < 1:
                raise ValueError(f"priority_rank must be >= 1 for issue {number}")
            lane = str(entry.get("execution_lane") or "STANDARD").upper()
            if lane not in {"RAPID", "STANDARD"}:
                raise ValueError(f"invalid execution_lane for issue {number}: {lane}")
            if str(entry.get("severity") or "").upper() == "P0" and lane != "RAPID":
                raise ValueError(f"P0 issue {number} must use RAPID execution_lane")
            if str(entry.get("severity") or "").upper() == "P0":
                rapid_stream = str(entry.get("rapid_stream") or "").upper()
                lease_group = str(entry.get("lease_group") or "").upper()
                if not rapid_stream or not lease_group:
                    raise ValueError(f"P0 issue {number} requires rapid_stream and lease_group")
            work_type = str(entry.get("work_type") or "REPAIR")
            if work_type not in WORK_TYPE_HOLDS:
                raise ValueError(f"invalid work_type for issue {number}: {work_type}")
            if (work_type == "VERIFY") != isinstance(entry.get("verification"), dict):
                raise ValueError(f"VERIFY and verification must come together for issue {number}")
            keys = entry.get("conflict_keys")
            if not isinstance(keys, list) or not [k for k in keys if str(k).strip()]:
                raise ValueError(f"explicit conflict_keys required for issue {number}")


def build_queue(manifest: dict[str, Any], issues: list[dict[str, Any]]) -> dict[str, Any]:
    _validate_manifest(manifest)
    open_issues = {
        int(issue["number"]): issue
        for issue in issues
        if str(issue.get("state") or "OPEN").upper() == "OPEN"
    }

    records: list[dict[str, Any]] = []
    for stream_name, work_stream in (("restoration", "RESTORATION"), ("acceleration", "ACCELERATION")):
        for entry in manifest[stream_name]:
            number = int(entry["issue_number"])
            issue = open_issues.get(number)
            if issue is None:
                continue
            labels = _issue_labels(issue)
            records.append(
                {
                    "incident_id": str(number),
                    "issue_number": number,
                    "title": str(issue.get("title") or ""),
                    "body": str(issue.get("body") or ""),
                    "severity": str(entry["severity"]).upper(),
                    "priority_rank": int(entry["priority_rank"]),
                    "execution_lane": str(entry.get("execution_lane") or "STANDARD").upper(),
                    "rapid_stream": str(entry.get("rapid_stream") or "").upper(),
                    "lease_group": str(entry.get("lease_group") or "").upper(),
                    "state": "OPEN",
                    "work_type": str(entry.get("work_type") or "REPAIR"),
                    "work_stream": work_stream,
                    "conflict_keys": [str(k).strip().upper() for k in entry["conflict_keys"] if str(k).strip()],
                    "updated_utc": str(issue.get("updatedAt") or issue.get("updated_at") or ""),
                    "labels": labels or [],
                    "labels_verified": labels is not None,
                    "source": "GITHUB_ISSUE",
                    "can_execute": False,
                    "terminal_authority": "V17_TERMINAL_REDUCER",
                }
            )

    rapid_p0_count = sum(
        1 for record in records
        if record["severity"] == "P0" and record["execution_lane"] == "RAPID"
    )
    return {
        "schema_version": "1.0",
        "source": "GITHUB_ACTIVE_EXECUTION_BOARD",
        "records": records,
        "queue_depth": len(records),
        "rapid_p0_count": rapid_p0_count,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }




def standard_conflicts_with_rapid(
    queue: dict[str, Any], incident_id: str, *,
    rapid_p0_incident_ids: set[str] | frozenset[str] | None = None,
) -> tuple[str, ...]:
    """Return overlap or fail closed if an active P0/standard record is malformed.

    This protects *selection*; shared GitHub Actions concurrency separately
    fences any overlap between jobs started before and after a queue update.
    By default every open P0 owns its conflict keys. Passing
    ``rapid_p0_incident_ids`` restricts ownership to those eligible P0
    incidents, so a held or already-owned P0 cannot block independent work.
    """
    eligible_p0 = (None if rapid_p0_incident_ids is None
                   else {str(value) for value in rapid_p0_incident_ids})
    if queue.get("can_execute") is not False or queue.get("terminal_authority") != "V17_TERMINAL_REDUCER":
        raise ValueError("STANDARD_QUEUE_GOVERNANCE_INVALID")
    records = queue.get("records")
    if not isinstance(records, list):
        raise ValueError("STANDARD_QUEUE_RECORDS_INVALID")
    selected = [r for r in records if isinstance(r, dict) and str(r.get("incident_id")) == str(incident_id)]
    if len(selected) != 1:
        raise ValueError("STANDARD_INCIDENT_NOT_UNIQUE_OR_MISSING")
    row = selected[0]
    if row.get("state") != "OPEN" or row.get("execution_lane") != "STANDARD":
        raise ValueError("STANDARD_INCIDENT_NOT_OPEN_STANDARD")
    keys = row.get("conflict_keys")
    if not isinstance(keys, list) or not keys or any(not isinstance(k, str) or not k.strip() for k in keys):
        raise ValueError("STANDARD_CONFLICT_KEYS_MISSING")
    standard_keys = {k.strip().upper() for k in keys}
    rapid_keys: set[str] = set()
    for p0 in records:
        if not isinstance(p0, dict):
            raise ValueError("STANDARD_QUEUE_ROW_MALFORMED")
        if p0.get("state") != "OPEN" or p0.get("severity") != "P0":
            continue
        if p0.get("execution_lane") != "RAPID":
            raise ValueError("STANDARD_P0_LANE_INVALID")
        p0_keys = p0.get("conflict_keys")
        if not isinstance(p0_keys, list) or not p0_keys or any(not isinstance(k, str) or not k.strip() for k in p0_keys):
            raise ValueError("STANDARD_P0_CONFLICT_KEYS_MISSING")
        if eligible_p0 is not None and str(p0.get("incident_id")) not in eligible_p0:
            continue
        rapid_keys.update(k.strip().upper() for k in p0_keys)
    return tuple(sorted(standard_keys & rapid_keys))


def standard_queue_excluding_rapid_conflicts(queue: dict[str, Any]) -> dict[str, Any]:
    """Preserve live inventory but do not dispatch STANDARD over open P0 keys."""
    records = queue.get("records")
    if not isinstance(records, list):
        raise ValueError("STANDARD_QUEUE_RECORDS_INVALID")
    allowed = []
    deferred = []
    for item in records:
        if not isinstance(item, dict):
            raise ValueError("STANDARD_QUEUE_ROW_MALFORMED")
        if item.get("state") != "OPEN":
            raise ValueError("STANDARD_QUEUE_NONOPEN_RECORD")
        if item.get("severity") == "P0":
            if item.get("execution_lane") != "RAPID":
                raise ValueError("STANDARD_P0_LANE_INVALID")
            continue
        if item.get("execution_lane") != "STANDARD":
            raise ValueError("STANDARD_NON_P0_LANE_INVALID")
        held = automation_hold_labels(item)
        if held:
            deferred.append({"incident_id": item["incident_id"], "reason": "AUTOMATION_HOLD_LABEL", "keys": held})
            continue
        if work_type_hold(item):
            deferred.append({"incident_id": item["incident_id"], "reason": "NOT_CODING_WORK", "keys": [work_type_hold(item)]})
            continue
        overlap = standard_conflicts_with_rapid(queue, str(item.get("incident_id")))
        if overlap:
            deferred.append({"incident_id": item["incident_id"], "reason": "OPEN_P0_CONFLICT_KEYS", "keys": list(overlap)})
        else:
            allowed.append(item)
    return {**queue, "records": allowed, "queue_depth": len(allowed), "rapid_p0_count": 0,
            "deferred_standard": deferred, "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build", "validate", "standard", "check-standard", "check-hold"])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--issues")
    parser.add_argument("--queue")
    parser.add_argument("--incident")
    parser.add_argument("--eligible-p0-incidents")
    parser.add_argument("--output")
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text())
    _validate_manifest(manifest)
    if args.command == "validate":
        print(json.dumps({"valid": True, "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER"}, sort_keys=True))
        return

    if args.command in {"standard", "check-standard", "check-hold"}:
        if not args.queue:
            raise SystemExit("--queue required for standard safety")
        queue = json.loads(Path(args.queue).read_text())
        if args.command == "check-hold":
            if not args.incident:
                raise SystemExit("--incident required for exact target hold check")
            records = queue.get("records")
            if not isinstance(records, list):
                raise SystemExit("QUEUE_RECORDS_INVALID")
            selected = [r for r in records if isinstance(r, dict) and str(r.get("incident_id")) == args.incident]
            if len(selected) != 1:
                raise SystemExit("TARGET_INCIDENT_NOT_UNIQUE_OR_MISSING")
            held = explicit_hold_labels(selected[0])
            recoverable = recoverable_hold_labels(selected[0])
            if held:
                print(json.dumps({"held": True, "keys": held, "can_execute": False}, sort_keys=True))
                raise SystemExit("AUTOMATION_HOLD_LABEL:" + ",".join(held))
            if work_type_hold(selected[0]):
                raise SystemExit("NOT_CODING_WORK:" + work_type_hold(selected[0]))
            print(json.dumps({"held": False, "keys": [],
                              "recoverable_holds_reevaluated": recoverable,
                              "can_execute": False}, sort_keys=True))
            return
        if args.command == "check-standard":
            if not args.incident:
                raise SystemExit("--incident required for exact STANDARD target")
            eligible: set[str] | None = None
            token = args.eligible_p0_incidents
            if token is not None and token != "UNVERIFIED":
                token = token.strip()
                if token in {"", "NONE"}:
                    eligible = set()
                else:
                    parts = {part.strip() for part in token.split(",")}
                    if any(not part.isdigit() or part.startswith("0") for part in parts):
                        raise SystemExit("ELIGIBLE_P0_INCIDENTS_INVALID")
                    records = queue.get("records")
                    if not isinstance(records, list):
                        raise SystemExit("QUEUE_RECORDS_INVALID")
                    open_p0 = {
                        str(row.get("incident_id")): row for row in records
                        if isinstance(row, dict) and row.get("state") == "OPEN"
                        and row.get("severity") == "P0"
                    }
                    for incident_id in sorted(parts):
                        row = open_p0.get(incident_id)
                        if row is None:
                            raise SystemExit("ELIGIBLE_P0_INCIDENTS_UNKNOWN:" + incident_id)
                        # The worker independently rejects a claimed eligible
                        # P0 that its own verified labels show as owner-held.
                        held = explicit_hold_labels(row)
                        if held:
                            raise SystemExit(
                                "ELIGIBLE_P0_INCIDENTS_HELD:" + incident_id + ":" + "+".join(held)
                            )
                    eligible = parts
            overlap = standard_conflicts_with_rapid(
                queue, args.incident, rapid_p0_incident_ids=eligible,
            )
            if overlap:
                raise SystemExit("OPEN_P0_CONFLICT_KEYS:" + ",".join(overlap))
            print(json.dumps({"safe": True, "can_execute": False}))
            return
        result = standard_queue_excluding_rapid_conflicts(queue)
        payload = json.dumps(result, indent=2, sort_keys=True)
        if args.output:
            Path(args.output).write_text(payload + "\n")
        print(payload)
        return

    if not args.issues:
        raise SystemExit("--issues is required for build")
    issues = json.loads(Path(args.issues).read_text())
    queue = build_queue(manifest, issues)
    payload = json.dumps(queue, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(payload + "\n")
    print(payload)


if __name__ == "__main__":
    main()
