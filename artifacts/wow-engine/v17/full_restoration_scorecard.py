"""Frozen V17 full-restoration inventory and two-track scorecard.

Program of record: WOW-V17-FULL-RESTORATION-20261012 section 13.

This module freezes the measurement frame *before* progress is reported:

* the scored denominator is every declared exact route in
  ``v17.prop_capability_manifest.DECLARED_PROP_LANES`` (player props) plus every
  declared team/event market family in
  ``v17.universal_sport_market_audit.MARKET_APPLICABILITY`` except the generic
  ``PLAYER_PROP`` family, which the exact prop lanes already own. Counting both
  would credit one route twice;
* each capability carries the section 13 weight, and every route belongs to
  exactly one weight bucket;
* engineering restoration progress and verified production coverage are
  computed separately. A route earns production credit only when the supplied
  status is stage 6 *and* carries ``production_verified: true`` with a
  non-empty ``verification_reference``. A declaration, a fitted candidate, a
  merge, a CI pass, or a deployment never earns it;
* declared target scope that has no machine-readable route yet is reported as
  an uncovered gap and caps the verdict. It is never added to the denominator
  as an invented route, and it is never dropped from the report;
* missing, unknown, or malformed evidence is reported and never silently
  dropped or promoted. A route with no evidence stays at its declared baseline
  stage; a supplied status supersedes that baseline in both directions, so a
  revoked certification lowers the score.

The report is measurement only. It does not score a probability, certify a
model, register an artifact, verify a deployment, or change any gate.
``can_execute`` is always false.

Freeze discipline
-----------------
``INVENTORY_DIGEST`` is the SHA-256 of the canonical inventory payload, which
includes the target-scope declarations. If a manifest legitimately adds or
removes a route, this digest changes and
``tests/test_full_restoration_scorecard.py`` fails until a reviewer records the
scope change, bumps ``INVENTORY_VERSION``, and updates the digest. That is the
only supported way to move the denominator: never exclude a blocked route to
raise the percentage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, get_args

from v17.cross_sport_certification_inventory import CertificationStatus
from v17.prop_capability_manifest import DECLARED_PROP_LANES
from v17.team_event_capability_manifest import (
    CERTIFIED_TEAM_EVENT_SPORTS,
    EXPECTED_TEAM_EVENT_SPORTS,
)
from v17.universal_sport_market_audit import MARKET_APPLICABILITY

CAN_EXECUTE = False
DRY_RUN_ONLY = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCORECARD_VERSION = "WOW_V17_FULL_RESTORATION_SCORECARD_V1"
INVENTORY_VERSION = "WOW_V17_FULL_RESTORATION_INVENTORY_V4"
INVENTORY_DIGEST = "db38f0e5669006f3082596f670e7e556e8596ee3abe634c3af2e39df7be4c386"

PROP = "PLAYER_PROP"
TEAM_EVENT = "TEAM_EVENT"
PROP_BUCKET = "ALL_SPORT_PLAYER_PROP_MODELS"
TEAM_EVENT_BUCKET = "ALL_SPORT_TEAM_EVENT_MODELS"
TEAM_EVENT_FAMILIES = ("WINNER", "HANDICAP", "TOTAL")

# Ordered capability milestones shared by both route surfaces. A route earns at
# most one stage, and the stage is the highest one its evidence supports.
STAGE_LABELS = (
    "DECLARED_ONLY",
    "FITTED_CANDIDATE",
    "CALIBRATION_EVIDENCE_REQUIRED",
    "CALIBRATION_CERTIFIED",
    "INDEPENDENTLY_CERTIFIED",
    "PRODUCTION_REGISTERED",
)
MAX_STAGE = len(STAGE_LABELS)

# Exact prop lifecycle vocabulary mapped onto the shared ladder. This mirrors
# v17.prop_route_lifecycle.LIFECYCLE_STATUSES and the prop lane statuses. It is
# copied rather than imported because that module imports the live numerical
# runtime (numpy and model adapters), and a read-only measurement tool must not
# load or depend on the model runtime to report on it.
PROP_STATUS_STAGE: dict[str, int] = {
    "NO_CURRENT_PROP_CATEGORY_DECLARED": 1,
    "NOT_DECLARED": 1,
    "MODEL_BUILD_REQUIRED": 1,
    "BUILD_REQUIRED": 1,
    "TEST_ONLY": 1,
    "CANDIDATE_ONLY": 2,
    "SUPPORTED_HOLD_ONLY": 3,
    "CALIBRATION_EVIDENCE_REQUIRED": 3,
    "CALIBRATION_CERTIFIED_PASS": 4,
    "CERTIFICATION_REVIEW_REQUIRED": 4,
    "GOVERNED_PROMOTION_REQUIRED": 5,
    "HYDRATION_OR_RUNTIME_ADAPTER_REQUIRED": 5,
    "CERTIFIED_PRODUCTION": 5,
    "PRODUCTION_REGISTERED": 6,
}

# Exact vocabulary from v17.cross_sport_certification_inventory. Imported from
# the owning module below; the import-time check rejects silent drift.
TEAM_EVENT_STATUS_STAGE: dict[str, int] = {
    "MODEL_UNAVAILABLE": 1,
    "MODEL_BUILD_REQUIRED": 1,
    "DATA_REFRESH_REQUIRED": 2,
    "CANDIDATE_ONLY": 2,
    # ``assess()`` emits this for a replay-ready candidate with a calibrator.
    # It is not independent certification, so it stays pre-certification.
    "READY_FOR_LIFECYCLE_REVIEW": 3,
    "CERTIFIED_ROUTE": 6,
}
if not set(get_args(CertificationStatus)) <= set(TEAM_EVENT_STATUS_STAGE):
    raise ValueError("team/event certification status vocabulary is not fully mapped")

# Repository declaration baseline. A manifest declaration is engineering
# evidence only and is capped at CALIBRATION_EVIDENCE_REQUIRED: "declaration is
# not capability", so no lane starts as certified or production registered.
PROP_BASELINE_STAGE: dict[str, int] = {
    "BUILD_REQUIRED": 1,
    "TEST_ONLY": 1,
    "CANDIDATE_ONLY": 2,
    "SUPPORTED_HOLD_ONLY": 3,
    "CERTIFIED_PRODUCTION": 3,
}

# Section 4 target scope per sport. A family that has no declared lane is an
# uncovered gap: it stays out of the denominator (no invented route) but caps
# the verdict, so the scorecard can never declare full restoration while
# declared program scope is unaccounted for.
TARGET_PROP_SCOPE: dict[str, tuple[str, ...]] = {
    "NFL": (
        "PASSING_YARDS", "COMPLETIONS", "PASS_ATTEMPTS", "PASSING_TOUCHDOWNS",
        "RUSHING_YARDS", "RUSH_ATTEMPTS", "RECEIVING_YARDS", "RECEPTIONS",
        "TARGETS", "ANYTIME_TD", "KICKING", "LONGEST_PLAYS", "COMBINATIONS",
        "FANTASY_SCORE",
    ),
    "NBA": (
        "POINTS", "REBOUNDS", "ASSISTS", "PRA", "POINTS_REBOUNDS",
        "POINTS_ASSISTS", "REBOUNDS_ASSISTS", "THREE_POINTERS_MADE", "STEALS",
        "BLOCKS", "TURNOVERS", "FANTASY_SCORE", "FIRST_QUARTER", "FIRST_HALF",
    ),
    "NHL": (
        "SHOTS_ON_GOAL", "SAVES", "GOALS", "ASSISTS", "POINTS", "BLOCKED_SHOTS",
        "POWER_PLAY_PRODUCTION", "PERIOD_MARKETS",
    ),
    "NCAAF": (
        "PASSING_YARDS", "PASSING_TOUCHDOWNS", "PASS_ATTEMPTS", "COMPLETIONS",
        "RUSHING_YARDS", "RUSH_ATTEMPTS", "RECEIVING_YARDS", "RECEPTIONS",
        "TOUCHDOWNS", "KICKING", "LONGEST_PLAYS", "COMBINATIONS",
    ),
    "NCAAB": (
        "POINTS", "REBOUNDS", "ASSISTS", "PRA", "COMBINATIONS",
        "THREE_POINTERS_MADE", "FANTASY_SCORE", "SEGMENT_MARKETS",
    ),
    "MLB": (
        "PITCHER_STRIKEOUTS", "PITCHING_OUTS", "HITS_ALLOWED", "EARNED_RUNS",
        "BALLS_THROWN", "STRIKES_THROWN", "TOTAL_PITCHES",
        "1ST_INNING_PITCHES_THROWN", "PLATE_APPEARANCES", "HITS", "TOTAL_BASES",
        "HITS_RUNS_RBI",
    ),
    "WNBA": (
        "POINTS", "REBOUNDS", "ASSISTS", "PRA", "POINTS_REBOUNDS",
        "POINTS_ASSISTS", "REBOUNDS_ASSISTS", "THREE_POINTERS_MADE", "STEALS",
        "BLOCKS", "FANTASY_SCORE",
    ),
    "SOCCER": (
        "CLEARANCES", "TACKLES", "INTERCEPTIONS", "PASSES_ATTEMPTED", "SHOTS",
        "SHOTS_ON_TARGET", "GOALS", "ASSISTS", "SAVES", "FANTASY_SCORE",
    ),
    "TENNIS": ("ACES", "DOUBLE_FAULTS", "GAMES_WON", "TOTAL_GAMES", "BREAKS"),
    "PGA": ("STROKES", "BIRDIES", "BOGEYS", "ROUND_SCORE"),
    "MMA": ("SIGNIFICANT_STRIKES", "TAKEDOWNS", "FIGHT_TIME"),
    "BOXING": ("PUNCHES_LANDED", "FIGHT_TIME"),
    "CRICKET": ("BATTER_RUNS", "BOWLER_WICKETS"),
}

# Section 5 team/event families that have no machine-readable per-sport
# declaration yet. Applicability differs by sport, so these are reported as
# global gaps instead of asserting an inapposite family for a given sport.
TARGET_TEAM_EVENT_SCOPE = (
    "TEAM_TOTAL",
    "PERIOD_SEGMENTS",
    "ALTERNATE_LINES",
    "HEAD_TO_HEAD_TOURNAMENT",
)

# Declared sports surface in section 4 but absent from the canonical sport
# manifest. Recording the gap is not a scope expansion.
SPORTS_WITHOUT_DECLARED_ROUTE = ("LPGA",)


@dataclass(frozen=True)
class Capability:
    name: str
    weight: float
    kind: str  # "ROUTE" | "OPERATIONAL"
    milestones: tuple[str, ...] = ()
    acceptance: tuple[str, ...] = ()


# Section 13 weights, exact and total 1.00. Route buckets are scored from route
# evidence; operational capabilities are scored from named milestone and
# acceptance evidence supplied by the caller. No item credits two capabilities.
CAPABILITIES: tuple[Capability, ...] = (
    Capability(PROP_BUCKET, 0.35, "ROUTE"),
    Capability(TEAM_EVENT_BUCKET, 0.25, "ROUTE"),
    Capability(
        "ENGINEERING_AND_BACKEND_RELIABILITY", 0.10, "OPERATIONAL",
        milestones=(
            "quota_aware_scheduler_implemented",
            "writer_fence_lease_recovery_implemented",
            "duplicate_callback_coalescing_implemented",
        ),
        acceptance=(
            "dispatcher_and_writer_admission_receipts",
            "render_web_worker_revision_parity",
            "production_migration_readback",
        ),
    ),
    Capability(
        "DATA_AND_CONTEXTUAL_INTELLIGENCE", 0.10, "OPERATIONAL",
        milestones=(
            "point_in_time_evidence_layer",
            "contextual_feature_hydration",
            "feature_consumption_audit",
        ),
        acceptance=(
            "timestamped_provenance_readback",
            "no_double_counted_risk_review",
            "contextual_features_consumed_live",
        ),
    ),
    Capability(
        "CALIBRATION_AND_INDEPENDENT_CERTIFICATION", 0.08, "OPERATIONAL",
        milestones=(
            "artifact_calibrator_binding",
            "chronological_replay_harness",
            "calibration_metrics_reporting",
        ),
        acceptance=(
            "independent_scientific_acceptance",
            "probability_and_lower_bound_validity",
            "governed_registration_receipt",
        ),
    ),
    Capability(
        "SCOUT_AND_EXTERNAL_INTELLIGENCE", 0.04, "OPERATIONAL",
        milestones=(
            "scout_candidate_reconciliation",
            "elite_and_jaysmoke_extraction",
            "external_capper_research_boundary",
        ),
        acceptance=(
            "incremental_research_lift_measured",
            "evidence_settlement_reconciled",
            "no_external_probability_promotion",
        ),
    ),
    Capability(
        "POSTMORTEM_AND_CONTINUOUS_LEARNING", 0.04, "OPERATIONAL",
        milestones=(
            "immutable_grading_pipeline",
            "learning_ledger",
            "challenger_evaluation_loop",
        ),
        acceptance=(
            "exact_forecast_to_settlement_grading",
            "regression_checked_patch",
            "forward_cohort_completeness",
        ),
    ),
    Capability(
        "SLIP_OPTIMIZATION_AND_EXPOSURE_INTELLIGENCE", 0.02, "OPERATIONAL",
        milestones=("dependence_analysis", "weakest_leg_elimination"),
        acceptance=("valid_underlying_probabilities", "no_forced_leg_count"),
    ),
    Capability(
        "PLATFORM_INTEGRATION_AND_USER_DELIVERY", 0.02, "OPERATIONAL",
        milestones=(
            "canonical_action_route",
            "immutable_prediction_persistence",
            "terminal_reducer_delivery",
        ),
        acceptance=(
            "authenticated_action_receipt",
            "independent_database_readback",
            "user_facing_rank_eligibility",
        ),
    ),
)

CAPABILITY_BY_NAME = {capability.name: capability for capability in CAPABILITIES}


@dataclass(frozen=True)
class RestorationRoute:
    route_id: str
    sport: str
    surface: str
    market_family: str
    stat_type: str | None
    weight_bucket: str
    baseline_stage: int


def _canonical_inventory() -> tuple[RestorationRoute, ...]:
    rows: list[RestorationRoute] = []
    for (sport, stat_type), capability in DECLARED_PROP_LANES.items():
        baseline = PROP_BASELINE_STAGE.get(capability.lane_status)
        if baseline is None:
            raise ValueError(
                f"unmapped prop lane status {capability.lane_status!r} for {sport}/{stat_type}"
            )
        rows.append(RestorationRoute(
            route_id=f"{PROP}:{sport}:{stat_type}",
            sport=sport,
            surface=PROP,
            market_family=stat_type,
            stat_type=stat_type,
            weight_bucket=PROP_BUCKET,
            baseline_stage=baseline,
        ))
    for sport in EXPECTED_TEAM_EVENT_SPORTS:
        for family in TEAM_EVENT_FAMILIES:
            if family not in MARKET_APPLICABILITY[sport]:
                raise ValueError(f"declared team/event family {family} removed for {sport}")
            # Only a certified moneyline declaration exists in the repository.
            # Spread and total distributions are separate models and start at
            # DECLARED_ONLY; a winner probability never certifies them.
            baseline = 5 if family == "WINNER" and sport in CERTIFIED_TEAM_EVENT_SPORTS else 1
            rows.append(RestorationRoute(
                route_id=f"{TEAM_EVENT}:{sport}:{family}",
                sport=sport,
                surface=TEAM_EVENT,
                market_family=family,
                stat_type=None,
                weight_bucket=TEAM_EVENT_BUCKET,
                baseline_stage=baseline,
            ))
    rows.sort(key=lambda row: row.route_id)
    if len({row.route_id for row in rows}) != len(rows):
        raise ValueError("duplicate route identity in canonical inventory")
    expected = len(DECLARED_PROP_LANES) + len(EXPECTED_TEAM_EVENT_SPORTS) * len(TEAM_EVENT_FAMILIES)
    if len(rows) != expected:
        raise ValueError("canonical inventory route count mismatch")
    return tuple(rows)


ROUTES = _canonical_inventory()
_ROUTE_INDEX = {row.route_id: row for row in ROUTES}


def target_scope_gaps() -> dict[str, Any]:
    """Report declared program scope that has no machine-readable route."""
    prop_gaps: dict[str, list[str]] = {}
    for sport, families in TARGET_PROP_SCOPE.items():
        declared = {
            stat_type for (lane_sport, stat_type) in DECLARED_PROP_LANES if lane_sport == sport
        }
        missing = [family for family in families if family not in declared]
        if missing:
            prop_gaps[sport] = missing
    declared_team_families = set(TEAM_EVENT_FAMILIES)
    team_gaps = [family for family in TARGET_TEAM_EVENT_SCOPE if family not in declared_team_families]
    prop_gap_count = sum(len(families) for families in prop_gaps.values())
    return {
        "prop_target_scope_gaps": prop_gaps,
        "prop_gap_count": prop_gap_count,
        "team_event_target_scope_gaps": team_gaps,
        "team_event_gap_count": len(team_gaps),
        "sports_without_declared_route": list(SPORTS_WITHOUT_DECLARED_ROUTE),
        "total_gap_count": prop_gap_count + len(team_gaps) + len(SPORTS_WITHOUT_DECLARED_ROUTE),
    }


def inventory_payload() -> dict[str, Any]:
    return {
        "inventory_version": INVENTORY_VERSION,
        "routes": [
            {
                "route_id": row.route_id,
                "sport": row.sport,
                "surface": row.surface,
                "market_family": row.market_family,
                "stat_type": row.stat_type,
                "weight_bucket": row.weight_bucket,
                "baseline_stage": row.baseline_stage,
            }
            for row in ROUTES
        ],
        "target_prop_scope": {sport: list(families) for sport, families in TARGET_PROP_SCOPE.items()},
        "target_team_event_scope": list(TARGET_TEAM_EVENT_SCOPE),
        "sports_without_declared_route": list(SPORTS_WITHOUT_DECLARED_ROUTE),
        "scope_notes": (
            "Scored routes: every declared exact prop lane plus WINNER, HANDICAP and TOTAL "
            "for every declared sport. Generic PLAYER_PROP applicability is excluded because "
            "the exact prop lanes own it; counting it would double-credit one route. Declared "
            "section 4/5 target families with no declared route are reported as uncovered gaps "
            "and are not added to the scored denominator as invented routes."
        ),
    }


def inventory_digest(payload: Mapping[str, Any] | None = None) -> str:
    payload = inventory_payload() if payload is None else payload
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def verify_inventory_freeze(digest: str | None = None) -> None:
    """Fail closed when the denominator moves without a recorded scope change."""
    actual = INVENTORY_DIGEST if digest is None else digest
    if actual != inventory_digest():
        raise ValueError(
            "restoration inventory digest mismatch; record the scope change, bump "
            "INVENTORY_VERSION and update INVENTORY_DIGEST"
        )


def _text(value: Any) -> str:
    return str(value or "").strip()


def _stage_label(stage: int) -> str:
    return STAGE_LABELS[stage - 1]


def _parse_route_evidence(
    route: RestorationRoute,
    value: Any,
    *,
    status_stages: Mapping[str, int],
    invalid: list[dict[str, Any]],
) -> tuple[int, bool, str | None, str | None]:
    """Return (stage, production_verified, evidence_status, verification_reference)."""
    if value is None:
        return route.baseline_stage, False, None, None
    verified_flag = False
    reference: str | None = None
    if isinstance(value, Mapping):
        if value.get("can_execute") is True:
            raise ValueError("execution authority forbidden in restoration evidence")
        status = _text(value.get("status")).upper()
        verified_flag = value.get("production_verified") is True
        raw_reference = value.get("verification_reference")
        reference = (raw_reference.strip() or None) if isinstance(raw_reference, str) else None
    elif isinstance(value, str):
        status = value.strip().upper()
    else:
        invalid.append({"route_id": route.route_id, "reason": "UNSUPPORTED_EVIDENCE_SHAPE"})
        return route.baseline_stage, False, None, None

    stage = status_stages.get(status)
    if stage is None:
        invalid.append({
            "route_id": route.route_id,
            "reason": "UNKNOWN_STATUS",
            "status": status or None,
        })
        return route.baseline_stage, False, status or None, None

    production_verified = False
    if verified_flag:
        if stage != MAX_STAGE:
            invalid.append({
                "route_id": route.route_id,
                "reason": "PRODUCTION_VERIFICATION_REQUIRES_STAGE_6",
                "status": status,
            })
        elif reference is None:
            invalid.append({
                "route_id": route.route_id,
                "reason": "PRODUCTION_VERIFICATION_REFERENCE_REQUIRED",
                "status": status,
            })
        else:
            production_verified = True
    return stage, production_verified, status, reference


def _fraction(credited: float, total: int) -> float:
    return round(credited / total, 4) if total else 0.0


def _normalize_capability_evidence(
    evidence: Any, invalid: list[dict[str, Any]],
) -> dict[str, set[str]]:
    """Accept exact string keys only; malformed collections earn no credit."""
    if evidence is None:
        return {}
    if not isinstance(evidence, Mapping):
        invalid.append({
            "source": "capability_evidence",
            "reason": "UNSUPPORTED_EVIDENCE_SHAPE",
        })
        return {}
    result: dict[str, set[str]] = {}
    for name, items in evidence.items():
        if not isinstance(name, str) or not name.strip():
            invalid.append({
                "source": "capability_evidence",
                "reason": "INVALID_CAPABILITY_NAME",
            })
            continue
        if isinstance(items, str):
            items = (items,)
        if isinstance(items, (Mapping, bytes, bytearray)) or not isinstance(items, Iterable):
            invalid.append({
                "source": "capability_evidence",
                "key": name,
                "reason": "UNSUPPORTED_EVIDENCE_SHAPE",
            })
            continue
        values = list(items)
        if any(not isinstance(item, str) or not item.strip() for item in values):
            invalid.append({
                "source": "capability_evidence",
                "key": name,
                "reason": "INVALID_CAPABILITY_ITEM",
            })
            continue
        result[name] = set(values)
    return result


def score_restoration(
    *,
    prop_evidence: Mapping[str, Any] | None = None,
    team_event_evidence: Mapping[str, Any] | None = None,
    capability_evidence: Any = None,
    scope_changes: Iterable[str] = (),
) -> dict[str, Any]:
    """Score the frozen inventory; never raise a capability from evidence alone.

    Evidence keys:

    * ``prop_evidence``: ``PLAYER_PROP:<SPORT>:<STAT>`` -> status string, or
      ``{"status": ..., "production_verified": true, "verification_reference": ...}``.
    * ``team_event_evidence``: ``TEAM_EVENT:<SPORT>:<FAMILY>`` -> same shape.
    * ``capability_evidence``: operational capability name -> supplied item keys.
      Milestone keys score engineering progress; acceptance keys score verified
      production coverage. Unknown names and unknown keys are reported. A single
      string is one exact item; malformed collections are reported as invalid
      and earn no credit.

    A supplied status replaces the declared baseline, so revoked or downgraded
    certification is visible. ``production_verified`` additionally requires a
    stage-6 status and a non-empty ``verification_reference``; the reference is
    caller-supplied and must be independently re-read before it is trusted.
    """
    prop_evidence = dict(prop_evidence or {})
    team_event_evidence = dict(team_event_evidence or {})
    invalid: list[dict[str, Any]] = []
    capability_evidence = _normalize_capability_evidence(capability_evidence, invalid)
    scope_changes = [_text(change) for change in scope_changes]
    if any(not change for change in scope_changes):
        raise ValueError("scope_changes entries must be non-empty strings")

    unregistered: list[dict[str, str]] = []
    supplied: dict[str, Any] = {}
    for source_name, evidence, surface in (
        ("prop_evidence", prop_evidence, PROP),
        ("team_event_evidence", team_event_evidence, TEAM_EVENT),
    ):
        for route_id, value in evidence.items():
            row = _ROUTE_INDEX.get(str(route_id))
            if row is None or row.surface != surface:
                unregistered.append({"source": source_name, "key": str(route_id)})
                continue
            supplied[str(route_id)] = value

    route_rows: list[dict[str, Any]] = []
    for row in ROUTES:
        statuses = PROP_STATUS_STAGE if row.surface == PROP else TEAM_EVENT_STATUS_STAGE
        stage, production_verified, evidence_status, reference = _parse_route_evidence(
            row,
            supplied.get(row.route_id),
            status_stages=statuses,
            invalid=invalid,
        )
        route_rows.append({
            "route_id": row.route_id,
            "sport": row.sport,
            "surface": row.surface,
            "market_family": row.market_family,
            "stat_type": row.stat_type,
            "weight_bucket": row.weight_bucket,
            "stage": stage,
            "stage_label": _stage_label(stage),
            "baseline_stage": row.baseline_stage,
            "evidence_status": evidence_status,
            "production_verified": production_verified,
            "verification_reference": reference,
            "can_execute": False,
        })

    capability_rows: list[dict[str, Any]] = []
    engineering_total = 0.0
    verified_total = 0.0
    for capability in CAPABILITIES:
        if capability.kind == "ROUTE":
            rows = [row for row in route_rows if row["weight_bucket"] == capability.name]
            if not rows:
                raise ValueError(f"route bucket {capability.name} has no frozen routes")
            engineering = _fraction(
                sum((row["stage"] - 1) / (MAX_STAGE - 1) for row in rows), len(rows)
            )
            verified = _fraction(
                sum(1 for row in rows if row["production_verified"]), len(rows)
            )
            remaining = sorted({
                row["stage_label"] for row in rows if not row["production_verified"]
            })
            row_payload: dict[str, Any] = {
                "capability": capability.name,
                "kind": capability.kind,
                "weight": capability.weight,
                "route_count": len(rows),
                "engineering_progress": engineering,
                "verified_production_coverage": verified,
                "stage_counts": {
                    label: sum(1 for row in rows if row["stage_label"] == label)
                    for label in STAGE_LABELS
                },
                "remaining_stages": remaining,
                "can_execute": False,
            }
        else:
            supplied_items = capability_evidence.get(capability.name, set())
            known = set(capability.milestones) | set(capability.acceptance)
            for item in sorted(supplied_items - known):
                unregistered.append({
                    "source": f"capability_evidence:{capability.name}",
                    "key": item,
                })
            engineering = _fraction(
                sum(1 for item in capability.milestones if item in supplied_items),
                len(capability.milestones),
            )
            verified = _fraction(
                sum(1 for item in capability.acceptance if item in supplied_items),
                len(capability.acceptance),
            )
            row_payload = {
                "capability": capability.name,
                "kind": capability.kind,
                "weight": capability.weight,
                "engineering_progress": engineering,
                "verified_production_coverage": verified,
                "remaining_milestones": [
                    item for item in capability.milestones if item not in supplied_items
                ],
                "remaining_acceptance": [
                    item for item in capability.acceptance if item not in supplied_items
                ],
                "can_execute": False,
            }
        capability_rows.append(row_payload)
        engineering_total += capability.weight * engineering
        verified_total += capability.weight * verified

    for name in sorted(set(capability_evidence) - set(CAPABILITY_BY_NAME)):
        unregistered.append({"source": "capability_evidence", "key": name})

    gaps = target_scope_gaps()
    engineering_total = round(engineering_total, 4)
    verified_total = round(verified_total, 4)
    verdict_blockers: list[str] = []
    if verified_total < 1.0:
        verdict_blockers.append("UNVERIFIED_PRODUCTION_ROUTES")
    if unregistered:
        verdict_blockers.append("UNREGISTERED_EVIDENCE")
    if invalid:
        verdict_blockers.append("INVALID_EVIDENCE")
    if scope_changes:
        verdict_blockers.append("SCOPE_CHANGES_PENDING_REVIEW")
    if gaps["total_gap_count"]:
        verdict_blockers.append("UNCOVERED_TARGET_SCOPE")
    if engineering_total == 0.0:
        overall_status = "BLOCKED"
    elif verdict_blockers:
        overall_status = "WORKING_NOT_COMPLETE"
    else:
        overall_status = "COMPLETE"

    prop_count = sum(1 for row in ROUTES if row.surface == PROP)
    team_count = sum(1 for row in ROUTES if row.surface == TEAM_EVENT)
    return {
        "schema_version": SCORECARD_VERSION,
        "inventory": {
            "inventory_version": INVENTORY_VERSION,
            "inventory_digest": inventory_digest(),
            "route_count": len(ROUTES),
            "prop_route_count": prop_count,
            "team_event_route_count": team_count,
            "sport_count": len(EXPECTED_TEAM_EVENT_SPORTS),
            "sports": list(EXPECTED_TEAM_EVENT_SPORTS),
            "scope_changes": scope_changes,
            "scope_notes": inventory_payload()["scope_notes"],
            "target_scope_gaps": gaps,
        },
        "measurement_rules": {
            "weights": {capability.name: capability.weight for capability in CAPABILITIES},
            "weight_total": round(sum(capability.weight for capability in CAPABILITIES), 4),
            "stage_ladder": list(STAGE_LABELS),
            "stage_credit": "highest supported stage only; no duplicated milestone credit",
            "declaration_credit": (
                "manifest declarations are capped at CALIBRATION_EVIDENCE_REQUIRED; only "
                "supplied lifecycle evidence can raise a route"
            ),
            "production_credit": (
                "stage 6 plus production_verified and a non-empty verification_reference; a "
                "declaration, candidate, merge, CI pass or deployment never earns it"
            ),
            "denominator_policy": (
                "frozen from declared routes; blocked, held, failed and unsupported routes stay "
                "in the denominator; uncovered declared target scope caps the verdict; scope "
                "changes require a versioned digest update"
            ),
            "evidence_provenance": "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED",
        },
        "engineering_restoration_progress": engineering_total,
        "independently_verified_production_coverage": verified_total,
        "overall_status": overall_status,
        "verdict_blockers": verdict_blockers,
        "capabilities": capability_rows,
        "route_stage_counts": {
            label: sum(1 for row in route_rows if row["stage_label"] == label)
            for label in STAGE_LABELS
        },
        "verified_route_count": sum(1 for row in route_rows if row["production_verified"]),
        "unregistered_evidence": unregistered,
        "invalid_evidence": invalid,
        "routes": route_rows,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": CAN_EXECUTE,
        "dry_run_only": DRY_RUN_ONLY,
    }


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only WOW V17 full-restoration scorecard")
    parser.add_argument("--prop-evidence")
    parser.add_argument("--team-event-evidence")
    parser.add_argument("--capability-evidence")
    parser.add_argument("--scope-change", action="append", default=[])
    parser.add_argument("--verify-freeze", action="store_true")
    args = parser.parse_args()
    if args.verify_freeze:
        verify_inventory_freeze()
    report = score_restoration(
        prop_evidence=_load(args.prop_evidence) if args.prop_evidence else None,
        team_event_evidence=_load(args.team_event_evidence) if args.team_event_evidence else None,
        capability_evidence=_load(args.capability_evidence) if args.capability_evidence else None,
        scope_changes=args.scope_change,
    )
    print(json.dumps(report, indent=2, sort_keys=True))


__all__ = [
    "CAN_EXECUTE",
    "CAPABILITIES",
    "CAPABILITY_BY_NAME",
    "DRY_RUN_ONLY",
    "INVENTORY_DIGEST",
    "INVENTORY_VERSION",
    "MAX_STAGE",
    "PROP",
    "PROP_BUCKET",
    "PROP_STATUS_STAGE",
    "ROUTES",
    "RestorationRoute",
    "SCORECARD_VERSION",
    "SPORTS_WITHOUT_DECLARED_ROUTE",
    "STAGE_LABELS",
    "TARGET_PROP_SCOPE",
    "TARGET_TEAM_EVENT_SCOPE",
    "TEAM_EVENT",
    "TEAM_EVENT_BUCKET",
    "TEAM_EVENT_STATUS_STAGE",
    "TERMINAL_AUTHORITY",
    "inventory_digest",
    "inventory_payload",
    "score_restoration",
    "target_scope_gaps",
    "verify_inventory_freeze",
]


if __name__ == "__main__":
    main()
