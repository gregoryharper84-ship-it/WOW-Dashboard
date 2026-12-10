"""Map a dated production registry snapshot into frozen V17 scorecard evidence.

This module is the reproducible bridge between the live production registry and
``v17.full_restoration_scorecard``. It reads a JSON snapshot that was captured
read-only from the governed project, validates it, and emits scorecard evidence
under fixed rules:

* the scored population is the frozen scorecard inventory. A registry route
  that is not a declared exact prop lane is reported as
  ``outside_frozen_inventory`` and is never added to the denominator;
* a prop route's status comes only from the newest ``ROUTE_STATUS`` lifecycle
  snapshot for that exact sport/stat. Artifact ``lifecycle_state`` values such
  as ``PROSPECTIVE_CERTIFIED`` are self-reported readiness and are deliberately
  not mapped to a scorecard status;
* a declared route with no route status stays at its frozen baseline stage and
  is reported as ``missing_route_status``;
* production credit needs ``probability_publishable: true``, a stage-6 status
  and an explicit ``verification_reference`` in the snapshot. A publishable flag
  alone never earns it;
* the team/event table is scored only from rows in the snapshot. An empty table
  produces no evidence, so those routes stay on their declared baselines.

The snapshot records the artifact row count per route, so the stored totals can
be recomputed from the snapshot alone. The capture SQL lives at
``scripts/capture_production_registry_snapshot.sql``.

The snapshot digest is frozen in ``EXPECTED_SNAPSHOT_DIGEST``. A new or changed
snapshot fails ``build_reading`` until a reviewer records the change and updates
the constant. This CLI therefore verifies a dated snapshot; it does not capture
a new one. ``can_execute`` is always false.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from v17.full_restoration_scorecard import (
    MAX_STAGE,
    PROP,
    PROP_STATUS_STAGE,
    TEAM_EVENT,
    TEAM_EVENT_STATUS_STAGE,
    score_restoration,
)
from v17.prop_capability_manifest import DECLARED_PROP_LANES
from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS

SNAPSHOT_VERSION = "WOW_PRODUCTION_REGISTRY_SNAPSHOT_V1"
EXPECTED_SNAPSHOT_DIGEST = "af2427bab8e158391e9a9e6a05131dfb510d6782a0acf52956031139db39a86d"
DEFAULT_SNAPSHOT = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "wow_production_registry_snapshot_2026-12-10.json"
)
TEAM_EVENT_FAMILIES = ("WINNER", "HANDICAP", "TOTAL")
CAN_EXECUTE = False

# Explicit reviewed allowlist. The registry may contain other lifecycle words;
# they are reported as unmapped instead of being coerced. The import-time check
# rejects drift from the frozen scorecard vocabulary.
ACCEPTED_ROUTE_STATUSES = frozenset({
    "NO_CURRENT_PROP_CATEGORY_DECLARED",
    "NOT_DECLARED",
    "MODEL_BUILD_REQUIRED",
    "BUILD_REQUIRED",
    "TEST_ONLY",
    "CANDIDATE_ONLY",
    "SUPPORTED_HOLD_ONLY",
    "CALIBRATION_EVIDENCE_REQUIRED",
    "CALIBRATION_CERTIFIED_PASS",
    "CERTIFICATION_REVIEW_REQUIRED",
    "GOVERNED_PROMOTION_REQUIRED",
    "HYDRATION_OR_RUNTIME_ADAPTER_REQUIRED",
    "CERTIFIED_PRODUCTION",
    "PRODUCTION_REGISTERED",
})
if ACCEPTED_ROUTE_STATUSES - set(PROP_STATUS_STAGE):
    raise ValueError("accepted registry status is not a frozen scorecard status")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _timestamp(value: Any, field: str) -> datetime:
    text = _text(value)
    if not text:
        raise ValueError(f"{field} is required")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} is not an ISO-8601 timestamp: {text}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone: {text}")
    return parsed


def snapshot_digest(snapshot: Mapping[str, Any]) -> str:
    blob = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def load_snapshot(path: str | Path = DEFAULT_SNAPSHOT) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        snapshot = json.load(handle)
    _require(isinstance(snapshot, dict), "snapshot root must be an object")
    return snapshot


def validate_snapshot(snapshot: Mapping[str, Any]) -> None:
    """Reject a snapshot that cannot be scored without guessing."""
    _require(isinstance(snapshot, Mapping), "snapshot root must be an object")
    _require(
        snapshot.get("snapshot_version") == SNAPSHOT_VERSION,
        f"unsupported snapshot version: {snapshot.get('snapshot_version')!r}",
    )
    _require(snapshot.get("can_execute") is False, "execution authority forbidden in snapshot")
    source = snapshot.get("source")
    _require(isinstance(source, Mapping), "source is required")
    _require(bool(_text(source.get("project_ref"))), "source.project_ref is required")
    _require(
        isinstance(source.get("tables"), list) and source["tables"],
        "source.tables must be a non-empty list",
    )
    _require(bool(_text(source.get("capture_script"))), "source.capture_script is required")
    _require(
        isinstance(snapshot.get("verification_references"), Mapping),
        "verification_references must be an object",
    )
    as_of = _timestamp(snapshot.get("as_of"), "as_of")

    registry = snapshot.get("prop_registry")
    _require(isinstance(registry, Mapping), "prop_registry is required")
    rows = registry.get("rows")
    _require(isinstance(rows, list) and rows, "prop_registry.rows must be a non-empty list")
    _require(
        registry.get("distinct_routes") == len(rows),
        "prop_registry.distinct_routes does not match rows",
    )
    _require(
        registry.get("sports") == len({_text(row.get("sport")).upper() for row in rows}),
        "prop_registry.sports does not match rows",
    )
    publishable = sum(1 for row in rows if row.get("probability_publishable") is True)
    _require(
        registry.get("publishable_rows") == publishable,
        "prop_registry.publishable_rows does not match rows",
    )

    seen: set[tuple[str, str]] = set()
    captured: list[datetime] = []
    counts: list[int] = []
    for index, row in enumerate(rows):
        _require(isinstance(row, Mapping), f"prop_registry.rows[{index}] must be an object")
        _require(row.get("can_execute") is not True, "execution authority forbidden in snapshot")
        sport = _text(row.get("sport")).upper()
        stat = _text(row.get("stat_type")).upper()
        _require(bool(sport and stat), f"prop_registry.rows[{index}] lacks sport or stat_type")
        key = (sport, stat)
        _require(key not in seen, f"duplicate prop route in snapshot: {sport}/{stat}")
        seen.add(key)
        _require(
            isinstance(row.get("probability_publishable"), bool),
            f"probability_publishable must be a bool for {sport}/{stat}",
        )
        count = row.get("artifact_row_count")
        _require(
            isinstance(count, int) and not isinstance(count, bool) and count >= 1,
            f"artifact_row_count must be a positive integer for {sport}/{stat}",
        )
        counts.append(count)
        status = _text(row.get("route_lifecycle_status"))
        if status:
            _require(
                _text(row.get("route_status_captured_at")),
                f"route_status_captured_at is required for {sport}/{stat}",
            )
            captured.append(_timestamp(
                row.get("route_status_captured_at"),
                f"route_status_captured_at for {sport}/{stat}",
            ))
        else:
            _require(
                not _text(row.get("route_status_captured_at")),
                f"route status capture without status for {sport}/{stat}",
            )
    _require(
        registry.get("artifact_rows") == sum(counts),
        "prop_registry.artifact_rows does not match per-route counts",
    )

    team = snapshot.get("team_event_certification")
    _require(isinstance(team, Mapping), "team_event_certification is required")
    team_rows = team.get("rows")
    _require(isinstance(team_rows, list), "team_event_certification.rows must be a list")
    _require(
        team.get("row_count") == len(team_rows),
        "team_event_certification.row_count does not match rows",
    )
    team_seen: set[tuple[str, str]] = set()
    for index, row in enumerate(team_rows):
        _require(isinstance(row, Mapping), f"team_event_certification.rows[{index}] must be an object")
        _require(row.get("can_execute") is not True, "execution authority forbidden in snapshot")
        team_sport = _text(row.get("sport")).upper()
        team_family = _text(row.get("market_family")).upper()
        _require(
            bool(team_sport and team_family),
            f"team_event_certification.rows[{index}] lacks sport or market_family",
        )
        team_key = (team_sport, team_family)
        _require(
            team_key not in team_seen,
            f"duplicate team/event route in snapshot: {team_sport}/{team_family}",
        )
        team_seen.add(team_key)
        _require(
            isinstance(row.get("probability_publishable"), bool),
            f"probability_publishable must be a bool for team_event_certification.rows[{index}]",
        )
        _require(
            bool(_text(row.get("status"))),
            f"status is required for team_event_certification.rows[{index}]",
        )

    canary = snapshot.get("action_canary_receipts")
    _require(isinstance(canary, Mapping), "action_canary_receipts is required")
    _require(
        isinstance(canary.get("row_count"), int) and canary["row_count"] >= 0,
        "action_canary_receipts.row_count must be a non-negative integer",
    )
    if captured:
        _require(
            max(captured) <= as_of,
            "as_of precedes a route status capture",
        )


def _verified_reference(snapshot: Mapping[str, Any], route_id: str) -> str:
    raw_reference = snapshot["verification_references"].get(route_id)
    return raw_reference.strip() if isinstance(raw_reference, str) else ""


def _route_evidence(
    *,
    route_id: str,
    status: str,
    stage: int,
    publishable: Any,
    reference: str,
    wrong_stage: list[dict[str, Any]],
    needs_reference: list[str],
    verified: list[str],
) -> Any:
    """Apply the single production-credit rule used by both surfaces."""
    if publishable is not True:
        return status
    if stage != MAX_STAGE:
        wrong_stage.append({"route_id": route_id, "status": status})
        return status
    if not reference:
        needs_reference.append(route_id)
        return status
    verified.append(route_id)
    return {
        "status": status,
        "production_verified": True,
        "verification_reference": reference,
    }


def build_evidence(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Return scorecard evidence plus every fact that was not scored."""
    validate_snapshot(snapshot)
    prop_evidence: dict[str, Any] = {}
    team_event_evidence: dict[str, Any] = {}
    outside: list[str] = []
    missing: list[str] = []
    unmapped: list[dict[str, Any]] = []
    wrong_stage: list[dict[str, Any]] = []
    needs_reference: list[str] = []
    verified: list[str] = []

    for row in snapshot["prop_registry"]["rows"]:
        sport = _text(row.get("sport")).upper()
        stat = _text(row.get("stat_type")).upper()
        route_id = f"{PROP}:{sport}:{stat}"
        if (sport, stat) not in DECLARED_PROP_LANES:
            outside.append(route_id)
            continue
        status = _text(row.get("route_lifecycle_status")).upper()
        if not status:
            missing.append(route_id)
            continue
        if status not in ACCEPTED_ROUTE_STATUSES:
            unmapped.append({"route_id": route_id, "status": status})
            continue
        prop_evidence[route_id] = _route_evidence(
            route_id=route_id,
            status=status,
            stage=PROP_STATUS_STAGE[status],
            publishable=row.get("probability_publishable"),
            reference=_verified_reference(snapshot, route_id),
            wrong_stage=wrong_stage,
            needs_reference=needs_reference,
            verified=verified,
        )

    for row in snapshot["team_event_certification"]["rows"]:
        sport = _text(row.get("sport")).upper()
        family = _text(row.get("market_family")).upper()
        route_id = f"{TEAM_EVENT}:{sport}:{family}"
        if sport not in EXPECTED_TEAM_EVENT_SPORTS or family not in TEAM_EVENT_FAMILIES:
            outside.append(route_id)
            continue
        status = _text(row.get("status")).upper()
        mapped = TEAM_EVENT_STATUS_STAGE.get(status)
        if mapped is None:
            unmapped.append({"route_id": route_id, "status": status})
            continue
        team_event_evidence[route_id] = _route_evidence(
            route_id=route_id,
            status=status,
            stage=mapped,
            publishable=row.get("probability_publishable"),
            reference=_verified_reference(snapshot, route_id),
            wrong_stage=wrong_stage,
            needs_reference=needs_reference,
            verified=verified,
        )

    return {
        "snapshot_version": snapshot["snapshot_version"],
        "as_of": snapshot["as_of"],
        "snapshot_digest": snapshot_digest(snapshot),
        "prop_evidence": prop_evidence,
        "team_event_evidence": team_event_evidence,
        "mapped_prop_routes": len(prop_evidence),
        "mapped_team_event_routes": len(team_event_evidence),
        "outside_frozen_inventory": outside,
        "missing_route_status": missing,
        "unmapped_statuses": unmapped,
        "publishable_wrong_stage": wrong_stage,
        "publishable_without_reference": needs_reference,
        "production_verified_routes": verified,
        "team_event_certification_row_count": snapshot["team_event_certification"]["row_count"],
        "action_canary_receipt_row_count": snapshot["action_canary_receipts"]["row_count"],
        "can_execute": False,
    }


def build_reading(
    snapshot: Mapping[str, Any],
    *,
    expected_digest: str | None = EXPECTED_SNAPSHOT_DIGEST,
) -> dict[str, Any]:
    """Map the snapshot and score it. The frozen digest must match by default."""
    verify_snapshot_freeze(snapshot, expected_digest=expected_digest)
    mapping = build_evidence(snapshot)
    reading = score_restoration(
        prop_evidence=mapping["prop_evidence"],
        team_event_evidence=mapping["team_event_evidence"],
    )
    _require(reading["can_execute"] is False, "scorecard granted execution authority")
    return {"mapping": mapping, "reading": reading}


def verify_snapshot_freeze(
    snapshot: Mapping[str, Any] | None = None,
    *,
    expected_digest: str | None = EXPECTED_SNAPSHOT_DIGEST,
) -> str:
    snapshot = load_snapshot() if snapshot is None else snapshot
    actual = snapshot_digest(snapshot)
    if expected_digest is not None and actual != expected_digest:
        raise ValueError(
            "production registry snapshot digest mismatch; record the snapshot change "
            "and update EXPECTED_SNAPSHOT_DIGEST"
        )
    return actual


def _summary(result: Mapping[str, Any]) -> dict[str, Any]:
    mapping = result["mapping"]
    reading = result["reading"]
    summary = {
        key: value
        for key, value in mapping.items()
        if key not in {"prop_evidence", "team_event_evidence"}
    }
    summary.update({
        "engineering_restoration_progress": reading["engineering_restoration_progress"],
        "independently_verified_production_coverage": reading[
            "independently_verified_production_coverage"
        ],
        "overall_status": reading["overall_status"],
        "verdict_blockers": reading["verdict_blockers"],
        "verified_route_count": reading["verified_route_count"],
        "inventory_route_count": reading["inventory"]["route_count"],
        "can_execute": reading["can_execute"],
    })
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify the V17 production registry reading from a dated snapshot"
    )
    parser.add_argument("--snapshot", default=str(DEFAULT_SNAPSHOT))
    parser.add_argument("--full", action="store_true", help="print the complete scorecard report")
    args = parser.parse_args()
    snapshot = load_snapshot(args.snapshot)
    result = build_reading(snapshot)
    print(json.dumps(result if args.full else _summary(result), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()


__all__ = [
    "ACCEPTED_ROUTE_STATUSES",
    "CAN_EXECUTE",
    "DEFAULT_SNAPSHOT",
    "EXPECTED_SNAPSHOT_DIGEST",
    "SNAPSHOT_VERSION",
    "build_evidence",
    "build_reading",
    "load_snapshot",
    "snapshot_digest",
    "validate_snapshot",
    "verify_snapshot_freeze",
]
