"""WOW V17 Read-Only Cross-Sport 7-Layer Data-Recovery Inventory & Audit Engine.

Evaluates every sport + lane snapshot against the 7 mandatory V17 data layers:
  1. raw_source_bytes
  2. event_participant_identity
  3. pregame_feature_snapshots
  4. training_corpus
  5. calibration_corpus
  6. predictive_bounds
  7. official_settlement

Strictly read-only. Never fabricates evidence, never mutates models/DBs,
preserves can_execute=False and V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

LayerStatus = Literal["PASS", "BLOCKED", "AUDIT_NEEDED"]
LaneType = Literal["LLP_TEAM_BETTING_ENGINE", "WOW_PROP_LANE"]
PriorityLevel = Literal["P0", "P1", "P2"]

FORBIDDEN_IDENTITY_CALIBRATORS = frozenset(
    {
        "",
        "NONE",
        "IDENTITY",
        "IDENTITY_RAW_PROBABILITY_V1",
        "UNAVAILABLE_CANDIDATE_ONLY",
    }
)


def _sha256_json(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class SportLayerEvidenceInput(BaseModel):
    """Read-only telemetry exported from Supabase / storage manifests / artifact registries."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sport: str = Field(..., min_length=2)
    lane: LaneType
    priority: PriorityLevel
    owner: str = Field(..., min_length=1)

    # Layer 1: Official raw-source data
    raw_bytes_archived: StrictBool
    raw_archive_sha256_verified: StrictBool
    source_rights_approved: StrictBool

    # Layer 2: Event and participant identity
    canonical_ids_reconciled: StrictBool
    event_clock_timezone_normalized: StrictBool

    # Layer 3: Pregame feature snapshots
    pregame_snapshot_count: StrictInt = Field(..., ge=0)
    stale_or_post_start_snapshot_count: StrictInt = Field(..., ge=0)
    required_lineup_or_role_fields_present: StrictBool

    # Layer 4: Training corpus
    training_rows: StrictInt = Field(..., ge=0)
    immutable_training_manifest_sha256: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    fitted_artifact_persisted: StrictBool

    # Layer 5: Calibration corpus
    calibrator_method: str
    calibrator_bound_to_model_sha: StrictBool
    db_calibration_method_supported: StrictBool

    # Layer 6: Predictive bounds
    untouched_holdout_verified: StrictBool
    lower_bound_reliability_passed: StrictBool
    quarantined_cohorts: Tuple[str, ...] = ()

    # Layer 7: Official settlement & immutable receipts
    official_settlement_reconciled: StrictBool
    void_dnp_retirement_rules_verified: StrictBool
    immutable_prediction_receipts_operational: StrictBool
    sirt_certified: StrictBool

    @field_validator("sport")
    @classmethod
    def _norm_sport(cls, v: str) -> str:
        sport = v.strip().upper()
        if len(sport) < 2:
            raise ValueError("SPORT_EMPTY_OR_INVALID")
        return sport


class LayerAuditResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    layer: str
    status: LayerStatus
    blockers: Tuple[str, ...]


class SportInventoryRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sport: str
    lane: LaneType
    priority: PriorityLevel
    owner: str
    overall_status: Literal["AUDIT_NEEDED", "BLOCKED"]
    layers: Tuple[LayerAuditResult, ...]
    all_blockers: Tuple[str, ...]


def evaluate_sport_evidence(item: SportLayerEvidenceInput) -> SportInventoryRow:
    layers: List[LayerAuditResult] = []

    # 1. Raw-source data
    b1: List[str] = []
    if not item.raw_bytes_archived:
        b1.append("RAW_SOURCE_BYTES_MISSING")
    if not item.raw_archive_sha256_verified:
        b1.append("RAW_ARCHIVE_SHA256_UNVERIFIED")
    if not item.source_rights_approved:
        b1.append("SOURCE_RIGHTS_APPROVAL_MISSING")
    layers.append(LayerAuditResult(layer="1_raw_source_bytes", status="PASS" if not b1 else "BLOCKED", blockers=tuple(b1)))

    # 2. Event & participant identity
    b2: List[str] = []
    if not item.canonical_ids_reconciled:
        b2.append("CANONICAL_EVENT_PARTICIPANT_ID_UNRECONCILED")
    if not item.event_clock_timezone_normalized:
        b2.append("EVENT_CLOCK_TIMEZONE_UNNORMALIZED")
    layers.append(LayerAuditResult(layer="2_event_participant_identity", status="PASS" if not b2 else "BLOCKED", blockers=tuple(b2)))

    # 3. Pregame feature snapshots
    b3: List[str] = []
    if item.pregame_snapshot_count == 0:
        b3.append("PREGAME_SNAPSHOTS_ABSENT")
    if item.stale_or_post_start_snapshot_count > 0:
        b3.append("PREGAME_SNAPSHOT_STALE_OR_POST_START_LEAKAGE")
    if not item.required_lineup_or_role_fields_present:
        b3.append("PREGAME_LINEUP_OR_ROLE_FIELDS_MISSING")
    layers.append(LayerAuditResult(layer="3_pregame_feature_snapshots", status="PASS" if not b3 else "BLOCKED", blockers=tuple(b3)))

    # 4. Training corpus & artifact persistence
    b4: List[str] = []
    if item.training_rows == 0:
        b4.append("TRAINING_CORPUS_EMPTY")
    if not item.immutable_training_manifest_sha256:
        b4.append("IMMUTABLE_TRAINING_MANIFEST_MISSING")
    if not item.fitted_artifact_persisted:
        b4.append("FITTED_ARTIFACT_NOT_PERSISTED")
    layers.append(LayerAuditResult(layer="4_training_corpus", status="PASS" if not b4 else "BLOCKED", blockers=tuple(b4)))

    # 5. Calibration corpus & binding
    b5: List[str] = []
    norm_cal = item.calibrator_method.strip().upper()
    if norm_cal in FORBIDDEN_IDENTITY_CALIBRATORS or norm_cal.startswith("IDENTITY_"):
        b5.append("IDENTITY_OR_MISSING_CALIBRATOR_FORBIDDEN")
    if not item.calibrator_bound_to_model_sha:
        b5.append("CALIBRATOR_UNBOUND_TO_MODEL_ARTIFACT")
    if not item.db_calibration_method_supported:
        b5.append("DB_CALIBRATION_METHOD_SUPPORT_MISSING")
    layers.append(LayerAuditResult(layer="5_calibration_corpus", status="PASS" if not b5 else "BLOCKED", blockers=tuple(b5)))

    # 6. Predictive bounds
    b6: List[str] = []
    if not item.untouched_holdout_verified:
        b6.append("UNTOUCHED_HOLDOUT_UNVERIFIED")
    if not item.lower_bound_reliability_passed:
        b6.append("CALIBRATED_LOWER_BOUND_RELIABILITY_FAILED")
    if item.quarantined_cohorts:
        b6.append(f"COHORTS_QUARANTINED:{','.join(item.quarantined_cohorts)}")
    layers.append(LayerAuditResult(layer="6_predictive_bounds", status="PASS" if not b6 else "BLOCKED", blockers=tuple(b6)))

    # 7. Official settlement & receipts
    b7: List[str] = []
    if not item.official_settlement_reconciled:
        b7.append("OFFICIAL_SETTLEMENT_UNRECONCILED")
    if not item.void_dnp_retirement_rules_verified:
        b7.append("VOID_DNP_RETIREMENT_HANDLING_UNVERIFIED")
    if not item.immutable_prediction_receipts_operational:
        b7.append("IMMUTABLE_PREDICTION_RECEIPTS_NOT_OPERATIONAL")
    if not item.sirt_certified:
        b7.append("SIRT_INDEPENDENT_CERTIFICATION_PENDING")
    layers.append(LayerAuditResult(layer="7_official_settlement", status="PASS" if not b7 else "BLOCKED", blockers=tuple(b7)))

    all_blockers = tuple(b for lyr in layers for b in lyr.blockers)
    return SportInventoryRow(
        sport=item.sport,
        lane=item.lane,
        priority=item.priority,
        owner=item.owner,
        overall_status="AUDIT_NEEDED" if not all_blockers else "BLOCKED",
        layers=tuple(layers),
        all_blockers=all_blockers,
    )


def build_inventory_report(items: Sequence[SportLayerEvidenceInput]) -> Dict[str, object]:
    if not items:
        raise ValueError("INVENTORY_EMPTY")
    keys = [(item.sport, item.lane) for item in items]
    if len(set(keys)) != len(keys):
        raise ValueError("DUPLICATE_SPORT_LANE")
    rows = [evaluate_sport_evidence(item) for item in items]
    rows.sort(key=lambda r: (r.priority, r.lane, r.sport))

    audit_needed_count = sum(1 for r in rows if r.overall_status == "AUDIT_NEEDED")
    report_body = {
        "schema_version": "WOW_V17_CROSS_SPORT_DATA_INVENTORY_V1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "verification_scope": "SUPPLIED_ROWS_ONLY_UNVERIFIED_TELEMETRY",
        "publication_authority": False,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "summary": {
            "total_evaluated": len(rows),
            "certified_ready": 0,
            "audit_needed": audit_needed_count,
            "blocked": len(rows) - audit_needed_count,
            "p0_blocked": sum(1 for r in rows if r.priority == "P0" and r.overall_status == "BLOCKED"),
        },
        "entries": [r.model_dump(mode="json") for r in rows],
    }
    report_body["inventory_receipt_sha256"] = _sha256_json(report_body)
    return report_body


def render_markdown_dashboard(report: Dict[str, object]) -> str:
    lines = [
        "# WOW V17 Cross-Sport Data-Recovery Inventory (Read-Only)",
        "",
        f"- **Generated UTC:** `{report['generated_at_utc']}`",
        f"- **Receipt SHA-256:** `{report['inventory_receipt_sha256']}`",
        f"- **Reported evidence complete; audit needed:** `{report['summary']['audit_needed']} / {report['summary']['total_evaluated']}`",
        "- Scope: supplied telemetry only; not independent certification or publication authority.",
        f"- **Governance:** `can_execute={report['can_execute']}` | `terminal_authority={report['terminal_authority']}`",
        "",
        "| Priority | Sport | Lane | Owner | Status | All Blockers |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for entry in report["entries"]:
        blockers = ", ".join(entry["all_blockers"])
        lines.append(
            f"| {entry['priority']} | {entry['sport']} | `{entry['lane']}` | {entry['owner']} "
            f"| **{entry['overall_status']}** | `{blockers or 'NONE'}` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="WOW V17 Read-Only Cross-Sport Data Inventory CLI")
    parser.add_argument("--input-json", type=Path, required=True, help="JSON list of SportLayerEvidenceInput records")
    parser.add_argument("--out-json", type=Path, required=True)
    parser.add_argument("--out-md", type=Path, default=None)
    args = parser.parse_args(argv)

    raw_items = json.loads(args.input_json.read_text(encoding="utf-8"))
    parsed = [SportLayerEvidenceInput.model_validate(row) for row in raw_items]
    report = build_inventory_report(parsed)

    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")

    if args.out_md is not None:
        args.out_md.parent.mkdir(parents=True, exist_ok=True)
        args.out_md.write_text(render_markdown_dashboard(report), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

