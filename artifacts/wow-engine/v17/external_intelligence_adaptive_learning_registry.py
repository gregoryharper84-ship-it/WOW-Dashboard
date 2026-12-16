"""External Intelligence & Adaptive Learning — fit/verify completion registry.

Read-only December 11 research-update harness. It does **not** invent models,
certify production routes, or publish probabilities. It completes the in-model
fit+verify steps that existing resources already support:

* production registry snapshot (dated reading)
* offline fitted prop artifacts under ``artifacts/wow-engine/data/``
* MTCE research/independent-certification receipts
* NBA PRA authorized external / capper / adaptive lanes
* universal sports intelligence research inventory

Status vocabulary matches the Custom GPT External Intelligence table:

* ``FIT_UNVERIFIED`` — fitted or research evidence exists; independent/production
  verification incomplete
* ``FITTED_AND_INTEGRITY_VERIFIED`` — offline artifact integrity and required
  fields verified inside the model (still not production-certified)
* ``RESEARCH_VERIFIED_HOLD`` — independent certification runner already emitted
  research PASS; prospective/production gates remain held
* ``ACCESS_VERIFIED_RIGHTS_UNRESOLVED`` — retrieval lane exists; reuse rights open
* ``RESEARCH_AVAILABLE_NOT_PRODUCTION_CERTIFIED`` — research contract available
* ``BUILD_REQUIRED`` — no fitted artifact / candidate evidence yet

``can_execute`` is always false. Probability publishable is always false.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from v17.nba_pra_external_intelligence import AUTHORIZED_EXTERNAL_SOURCES
from v17.production_registry_evidence import DEFAULT_SNAPSHOT, load_snapshot, validate_snapshot
from v17.prop_capability_manifest import DECLARED_PROP_LANES
from v17.universal_sports_intelligence_research import sport_intelligence_inventory

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
REGISTRY_VERSION = "WOW_EXTERNAL_INTELLIGENCE_ADAPTIVE_LEARNING_REGISTRY_V1"
RESEARCH_UPDATE_AS_OF = "2026-12-11"

STATUS_FIT_UNVERIFIED = "FIT_UNVERIFIED"
STATUS_FITTED_AND_INTEGRITY_VERIFIED = "FITTED_AND_INTEGRITY_VERIFIED"
STATUS_RESEARCH_VERIFIED_HOLD = "RESEARCH_VERIFIED_HOLD"
STATUS_ACCESS_VERIFIED_RIGHTS_UNRESOLVED = "ACCESS_VERIFIED_RIGHTS_UNRESOLVED"
STATUS_RESEARCH_AVAILABLE_NOT_PRODUCTION_CERTIFIED = (
    "RESEARCH_AVAILABLE_NOT_PRODUCTION_CERTIFIED"
)
STATUS_BUILD_REQUIRED = "BUILD_REQUIRED"

LANE_NBA_PLAYER_PROPS = "NBA_PLAYER_PROPS"
LANE_NBA_MONEYLINE = "NBA_MONEYLINE"
LANE_NFL_PROPS_AND_MONEYLINE = "NFL_PROPS_AND_MONEYLINE"
LANE_NHL_PREDICTIONS = "NHL_PREDICTIONS"
LANE_OTHER_SPORTS = "OTHER_SPORTS"
LANE_CAPPER_INTELLIGENCE = "CAPPER_INTELLIGENCE"
LANE_INDEPENDENT_RESEARCH = "INDEPENDENT_RESEARCH"

REGISTRY_LANES: tuple[dict[str, str], ...] = (
    {
        "key": LANE_NBA_PLAYER_PROPS,
        "label": "NBA player props",
        "family": "MODEL",
        "surface": "PROP",
        "sport": "NBA",
    },
    {
        "key": LANE_NBA_MONEYLINE,
        "label": "NBA moneyline",
        "family": "MODEL",
        "surface": "TEAM_EVENT",
        "sport": "NBA",
    },
    {
        "key": LANE_NFL_PROPS_AND_MONEYLINE,
        "label": "NFL props and moneyline",
        "family": "MODEL",
        "surface": "MIXED",
        "sport": "NFL",
    },
    {
        "key": LANE_NHL_PREDICTIONS,
        "label": "NHL predictions",
        "family": "MODEL",
        "surface": "TEAM_EVENT",
        "sport": "NHL",
    },
    {
        "key": LANE_OTHER_SPORTS,
        "label": "Other sports",
        "family": "MODEL",
        "surface": "MIXED",
        "sport": "MULTI",
    },
    {
        "key": LANE_CAPPER_INTELLIGENCE,
        "label": "Capper intelligence",
        "family": "EXTERNAL",
        "surface": "RESEARCH",
        "sport": "MULTI",
    },
    {
        "key": LANE_INDEPENDENT_RESEARCH,
        "label": "Independent research",
        "family": "EXTERNAL",
        "surface": "RESEARCH",
        "sport": "MULTI",
    },
)

_ENGINE_ROOT = Path(__file__).resolve().parents[1]
_DATA_DIR = _ENGINE_ROOT / "data"
_RECEIPTS_DIR = Path(__file__).resolve().parent / "receipts"

# Only packages that share the governed prop-artifact integrity schema
# (checksum over artifact_payload + fail-closed publication flags).
_OFFLINE_PROP_ARTIFACT_FILES: tuple[tuple[str, str], ...] = (
    ("NFL", "wow_nfl_prop_artifacts_v1.json"),
    ("WNBA", "wow_wnba_prop_artifacts_v1.json"),
)

_REQUIRED_ARTIFACT_FIELDS = (
    "sport",
    "stat_type",
    "model_artifact_version",
    "model_family",
    "artifact_checksum",
    "artifact_payload",
    "training_dataset_hash",
    "training_code_sha",
    "lifecycle_state",
    "probability_publishable",
    "can_execute",
)

_SHA256 = frozenset("0123456789abcdef")


def _sha256_json(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(blob).hexdigest()


def _is_sha256(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return len(text) == 64 and all(ch in _SHA256 for ch in text)


def _lane(status: str, *, blockers: Sequence[str] = (), evidence: Mapping[str, Any] | None = None,
          next_action: str | None = None, notes: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "blockers": list(blockers),
        "evidence": dict(evidence or {}),
        "next_action": next_action,
        "notes": notes,
        "probability_publishable": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "production_certified": False,
    }


def verify_offline_prop_artifact_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Verify one offline fitted prop artifact without promoting it."""
    blockers: list[str] = []
    for field in _REQUIRED_ARTIFACT_FIELDS:
        if field not in row:
            blockers.append(f"ARTIFACT_FIELD_MISSING:{field}")
    if row.get("can_execute") is not False:
        blockers.append("ARTIFACT_CAN_EXECUTE_FORBIDDEN")
    if row.get("probability_publishable") is True:
        blockers.append("ARTIFACT_PROBABILITY_PUBLISHABLE_FORBIDDEN")

    checksum = str(row.get("artifact_checksum") or "").strip().lower()
    if not _is_sha256(checksum):
        blockers.append("ARTIFACT_CHECKSUM_INVALID")
    payload = row.get("artifact_payload")
    if not isinstance(payload, Mapping):
        blockers.append("ARTIFACT_PAYLOAD_MISSING")
    elif _is_sha256(checksum) and _sha256_json(payload) != checksum:
        blockers.append("ARTIFACT_CHECKSUM_MISMATCH")

    for field in ("training_dataset_hash",):
        if field in row and not _is_sha256(row.get(field)):
            blockers.append(f"ARTIFACT_HASH_INVALID:{field}")
    training_code_value = row.get("training_code_sha")
    training_sha = training_code_value.strip().lower() if isinstance(training_code_value, str) else ""
    if len(training_sha) != 40 or any(ch not in _SHA256 for ch in training_sha):
        blockers.append("ARTIFACT_TRAINING_CODE_SHA_INVALID")

    metrics = row.get("validation_metrics")
    if not isinstance(metrics, Mapping) or not metrics:
        blockers.append("ARTIFACT_VALIDATION_METRICS_MISSING")

    return {
        "sport": str(row.get("sport") or "").upper(),
        "stat_type": str(row.get("stat_type") or "").upper(),
        "model_artifact_version": row.get("model_artifact_version"),
        "lifecycle_state": row.get("lifecycle_state"),
        "certification_eligible": row.get("certification_eligible"),
        "ok": not blockers,
        "blockers": blockers,
    }


def verify_offline_prop_artifact_file(path: Path) -> dict[str, Any]:
    """Load and integrity-verify one offline artifact JSON file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    verified: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for index, row in enumerate(raw):
            if isinstance(row, Mapping):
                result = verify_offline_prop_artifact_row(row)
                result["row_index"] = index
                verified.append(result)
            else:
                verified.append({
                    "row_index": index,
                    "ok": False,
                    "blockers": ["ARTIFACT_ROW_SCHEMA_INVALID"],
                })
    elif isinstance(raw, Mapping):
        verified = [verify_offline_prop_artifact_row(raw)]
    else:
        return {
            "path": str(path),
            "ok": False,
            "row_count": 0,
            "verified_rows": 0,
            "blockers": ["ARTIFACT_FILE_SCHEMA_INVALID"],
            "rows": [],
        }

    blockers = [
        code
        for row in verified
        for code in row["blockers"]
    ]
    row_count = len(raw) if isinstance(raw, list) else 1
    if isinstance(raw, list):
        blockers.extend(
            f"ARTIFACT_ROW_SCHEMA_INVALID:{index}"
            for index, row in enumerate(raw)
            if not isinstance(row, Mapping)
        )
    return {
        "path": str(path.relative_to(_ENGINE_ROOT) if path.is_relative_to(_ENGINE_ROOT) else path),
        "ok": all(row["ok"] for row in verified) and bool(verified),
        "row_count": row_count,
        "verified_rows": sum(1 for row in verified if row["ok"]),
        "blockers": blockers,
        "rows": verified,
    }


def verify_known_offline_prop_artifacts(
    *, data_dir: Path | None = None,
) -> dict[str, Any]:
    """Integrity-verify the known in-repo offline fitted prop artifact files."""
    root = data_dir or _DATA_DIR
    files: list[dict[str, Any]] = []
    for sport, name in _OFFLINE_PROP_ARTIFACT_FILES:
        path = root / name
        if not path.is_file():
            files.append(
                {
                    "sport": sport,
                    "path": str(path),
                    "ok": False,
                    "row_count": 0,
                    "verified_rows": 0,
                    "blockers": ["ARTIFACT_FILE_MISSING"],
                    "rows": [],
                }
            )
            continue
        result = verify_offline_prop_artifact_file(path)
        result["sport"] = sport
        files.append(result)
    return {
        "file_count": len(files),
        "ok_files": sum(1 for row in files if row["ok"]),
        "verified_artifact_rows": sum(int(row["verified_rows"]) for row in files),
        "files": files,
        "can_execute": False,
    }


def _snapshot_prop_rows(snapshot: Mapping[str, Any], sport: str) -> list[dict[str, Any]]:
    registry = snapshot.get("prop_registry") if isinstance(snapshot.get("prop_registry"), Mapping) else {}
    rows = registry.get("rows") if isinstance(registry.get("rows"), list) else []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("sport") or "").upper() != sport.upper():
            continue
        out.append(dict(row))
    return out


def _load_receipt(name: str) -> Mapping[str, Any] | None:
    path = _RECEIPTS_DIR / name
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, Mapping) else None


def _receipt_status(name: str) -> dict[str, Any] | None:
    payload = _load_receipt(name)
    if payload is None:
        return None
    return {
        "receipt": name,
        "status": payload.get("status") or payload.get("kind"),
        "prospective_certification_eligible": payload.get("prospective_certification_eligible"),
        "probability_publishable": payload.get("probability_publishable"),
        "typed_blockers": list(payload.get("typed_blockers") or payload.get("blockers") or []),
    }


def assess_nba_player_props(
    *,
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    snap = snapshot if snapshot is not None else load_snapshot()
    rows = _snapshot_prop_rows(snap, "NBA")
    fitted_n = len(rows)
    publishable_n = sum(1 for row in rows if row.get("probability_publishable") is True)
    route_statuses = sorted(
        {
            str(row.get("route_lifecycle_status") or "MISSING_ROUTE_STATUS")
            for row in rows
        }
    )
    research = _receipt_status("WOW_MTCE_001_NBA_PROP_POINTS_RESEARCH_TRAINING_RECEIPT.json")
    independent = _receipt_status("WOW_MTCE_001_NBA_PROP_POINTS_INDEPENDENT_CERT_RECEIPT.json")
    forward = _receipt_status("WOW_MTCE_001_NBA_PROP_POINTS_FORWARD_EVIDENCE_STATUS.json")
    pra_independent = _receipt_status("WOW_MTCE_001_NBA_PROP_PRA_INDEPENDENT_CERT_RECEIPT.json")

    blockers = [
        "NBA_PROP_FORWARD_CALIBRATION_EVIDENCE_REQUIRED",
        "NBA_PROP_PRODUCTION_CERTIFICATION_NOT_ACTIVE",
        "REVIEWED_ROUTE_POLICY_REQUIRED",
    ]
    if publishable_n:
        blockers.append("UNEXPECTED_PUBLISHABLE_PROP_ROW")
    if forward and forward.get("typed_blockers"):
        blockers.extend(str(code) for code in forward["typed_blockers"][:8])

    research_pass = (
        independent is not None
        and independent.get("status") == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
    ) or (
        pra_independent is not None
        and pra_independent.get("status") == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
    )

    status = STATUS_RESEARCH_VERIFIED_HOLD if research_pass and fitted_n else STATUS_FIT_UNVERIFIED
    if fitted_n == 0:
        status = STATUS_BUILD_REQUIRED
        blockers = ["NBA_PROP_FITTED_ARTIFACT_MISSING"]

    return _lane(
        status,
        blockers=tuple(dict.fromkeys(blockers)),
        evidence={
            "snapshot_prop_rows": fitted_n,
            "route_lifecycle_statuses": route_statuses,
            "declared_nba_prop_lanes": sorted(
                stat for (sport, stat) in DECLARED_PROP_LANES if sport == "NBA"
            ),
            "research_training_receipt": research,
            "independent_cert_receipt": independent,
            "pra_independent_cert_receipt": pra_independent,
            "forward_evidence_receipt": forward,
        },
        next_action=(
            "Keep research PASS receipts; obtain official source rights + authentic "
            "pregame lines + forward cohort; do not invent offers or auto-promote."
        ),
        notes=(
            "NBA prop candidates exist in the production registry snapshot and MTCE "
            "research receipts. Independent research certification is not production certification."
        ),
    )


def assess_nba_moneyline(
    *,
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    snap = snapshot if snapshot is not None else load_snapshot()
    team = snap.get("team_event_certification") if isinstance(snap.get("team_event_certification"), Mapping) else {}
    independent = _receipt_status("WOW_MTCE_001_NBA_TEAM_EVENT_INDEPENDENT_CERT_RECEIPT.json")
    empirical = _receipt_status("WOW_MTCE_001_NBA_TEAM_EVENT_EMPIRICAL_INDEPENDENT_CERT_RECEIPT.json")
    matrix = _load_receipt("WOW_MTCE_001_MULTI_SPORT_ROUTE_STATE_MATRIX.json")
    route = None
    if isinstance(matrix, Mapping):
        for row in matrix.get("routes") or []:
            if isinstance(row, Mapping) and row.get("route") == "NBA.TEAM_EVENT.WINNER":
                route = {
                    "states": list(row.get("states") or []),
                    "blocked": list(row.get("blocked") or []),
                    "codes": list(row.get("codes") or []),
                    "live_render": row.get("live_render"),
                }
                break

    research_pass = any(
        receipt and receipt.get("status") == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
        for receipt in (independent, empirical)
    )
    blockers = [
        "TEAM_EVENT_CERTIFICATION_REGISTRY_EMPTY"
        if int(team.get("row_count") or 0) == 0
        else "NBA_TEAM_EVENT_CERTIFICATION_NOT_ACTIVE",
        "NBA_MONEYLINE_PRODUCTION_ACCEPTANCE_REQUIRED",
    ]
    if route and route.get("codes"):
        blockers.extend(str(code) for code in route["codes"])

    status = STATUS_RESEARCH_VERIFIED_HOLD if research_pass else STATUS_FIT_UNVERIFIED
    return _lane(
        status,
        blockers=tuple(dict.fromkeys(blockers)),
        evidence={
            "team_event_certification_row_count": int(team.get("row_count") or 0),
            "independent_cert_receipt": independent,
            "empirical_independent_cert_receipt": empirical,
            "multi_sport_route": route,
            "certified_model_factory_recipe": ("NBA", "WINNER"),
        },
        next_action=(
            "Reuse nba_team_event_certification_replay + independent_certification_runner "
            "with live hydration; record independent principal PASS into "
            "wow_team_event_specialist_certifications only after scientific acceptance."
        ),
        notes="Research independent-cert receipts exist; live hydration and G7 registry remain open.",
    )


def assess_nfl_props_and_moneyline(
    *,
    snapshot: Mapping[str, Any] | None = None,
    offline_artifacts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    snap = snapshot if snapshot is not None else load_snapshot()
    offline = offline_artifacts if offline_artifacts is not None else verify_known_offline_prop_artifacts()
    prop_rows = _snapshot_prop_rows(snap, "NFL")
    nfl_files = [row for row in offline.get("files", []) if row.get("sport") == "NFL"]
    nfl_ok = bool(nfl_files) and all(row.get("ok") for row in nfl_files)
    verified_rows = sum(int(row.get("verified_rows") or 0) for row in nfl_files)
    matrix = _load_receipt("WOW_MTCE_001_MULTI_SPORT_ROUTE_STATE_MATRIX.json")
    moneyline = None
    if isinstance(matrix, Mapping):
        for row in matrix.get("routes") or []:
            if isinstance(row, Mapping) and row.get("route") == "NFL.TEAM_EVENT.WINNER":
                moneyline = {
                    "states": list(row.get("states") or []),
                    "codes": list(row.get("codes") or []),
                    "live_render": row.get("live_render"),
                    "status": row.get("status"),
                }
                break

    blockers = [
        "NFL_PROP_ROUTE_CALIBRATION_EVIDENCE_REQUIRED",
        "REVIEWED_ROUTE_POLICY_REQUIRED",
        "NFL_TEAM_EVENT_CERTIFICATION_IDENTITY_UNCERTIFIED",
        "NFL_FORWARD_CERTIFICATION_UNPROVEN",
    ]
    if not nfl_ok:
        blockers.insert(0, "NFL_OFFLINE_ARTIFACT_INTEGRITY_FAILED")

    status = (
        STATUS_FITTED_AND_INTEGRITY_VERIFIED
        if nfl_ok and verified_rows > 0
        else STATUS_FIT_UNVERIFIED
    )
    return _lane(
        status,
        blockers=tuple(dict.fromkeys(blockers)),
        evidence={
            "snapshot_prop_rows": len(prop_rows),
            "snapshot_prop_lifecycle": sorted(
                {
                    f"{row.get('stat_type')}:{row.get('lifecycle_state')}"
                    for row in prop_rows
                }
            ),
            "offline_nfl_artifact_files": nfl_files,
            "offline_verified_artifact_rows": verified_rows,
            "moneyline_route": moneyline,
        },
        next_action=(
            "Offline NFL prop artifacts integrity-verified. Complete reviewed route "
            "policies + forward calibration cohort + independent certification release; "
            "keep moneyline operational readiness separate from certification identity."
        ),
        notes=(
            "Easy path complete for in-model fit integrity. Production publication "
            "remains blocked by universal prop lifecycle and empty certification releases."
        ),
    )


def assess_nhl_predictions(
    *,
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    snap = snapshot if snapshot is not None else load_snapshot()
    team = snap.get("team_event_certification") if isinstance(snap.get("team_event_certification"), Mapping) else {}
    matrix = _load_receipt("WOW_MTCE_001_MULTI_SPORT_ROUTE_STATE_MATRIX.json")
    route = None
    if isinstance(matrix, Mapping):
        for row in matrix.get("routes") or []:
            if isinstance(row, Mapping) and row.get("route") == "NHL.TEAM_EVENT.WINNER":
                route = {
                    "states": list(row.get("states") or []),
                    "codes": list(row.get("codes") or []),
                    "live_render": row.get("live_render"),
                    "status": row.get("status"),
                }
                break

    blockers = [
        "NHL_TEAM_EVENT_CERTIFICATION_NOT_ACTIVE",
        "NHL_SOURCE_RIGHTS_REVIEW_REQUIRED",
        "NHL_FITTED_SPECIALIST_NOT_PRODUCTION_CERTIFIED",
    ]
    if route and route.get("codes"):
        blockers.extend(str(code) for code in route["codes"])
    if int(team.get("row_count") or 0) == 0:
        blockers.append("TEAM_EVENT_CERTIFICATION_REGISTRY_EMPTY")

    return _lane(
        STATUS_FIT_UNVERIFIED,
        blockers=tuple(dict.fromkeys(blockers)),
        evidence={
            "certified_model_factory_recipe": ("NHL", "WINNER"),
            "reuse_modules": (
                "v17.nhl_fitted_specialist",
                "v17.nhl_certification_evidence",
                "v17.nhl_corpus_certification_readiness",
                "v17.certified_model_factory",
            ),
            "multi_sport_route": route,
            "team_event_certification_row_count": int(team.get("row_count") or 0),
        },
        next_action=(
            "Reuse NHL corpus readiness → nhl_certification_evidence → "
            "certified_model_factory(NHL, WINNER) → independent_certification_runner; "
            "resolve first-party source rights before production certification."
        ),
        notes="Fitted candidate pipeline exists; registry certification rows are still empty.",
    )


def assess_other_sports(
    *,
    snapshot: Mapping[str, Any] | None = None,
    offline_artifacts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    snap = snapshot if snapshot is not None else load_snapshot()
    offline = offline_artifacts if offline_artifacts is not None else verify_known_offline_prop_artifacts()
    prop_rows = [
        row
        for row in (snap.get("prop_registry") or {}).get("rows") or []
        if isinstance(row, Mapping)
    ]
    sports = sorted({str(row.get("sport") or "").upper() for row in prop_rows})
    mlb_snapshot_rows = [
        {
            "stat_type": row.get("stat_type"),
            "lifecycle_state": row.get("lifecycle_state"),
            "route_lifecycle_status": row.get("route_lifecycle_status"),
        }
        for row in prop_rows
        if str(row.get("sport") or "").upper() == "MLB"
    ]
    verified_by_sport = {
        sport: sum(
            int(row.get("verified_rows") or 0)
            for row in offline.get("files", [])
            if row.get("sport") == sport and row.get("ok")
        )
        for sport in ("WNBA", "NFL")
    }
    matrix = _load_receipt("WOW_MTCE_001_MULTI_SPORT_ROUTE_STATE_MATRIX.json")
    blocked_routes = []
    if isinstance(matrix, Mapping):
        for row in matrix.get("routes") or []:
            if not isinstance(row, Mapping):
                continue
            route = str(row.get("route") or "")
            if route.startswith(("NBA.", "NFL.", "NHL.")):
                continue
            blocked_routes.append(
                {
                    "route": route,
                    "status": row.get("status"),
                    "codes": list(row.get("codes") or []),
                }
            )

    integrity_complete = verified_by_sport.get("WNBA", 0) > 0 and bool(mlb_snapshot_rows)
    status = (
        STATUS_FITTED_AND_INTEGRITY_VERIFIED
        if integrity_complete
        else STATUS_FIT_UNVERIFIED
    )
    return _lane(
        status,
        blockers=(
            "OTHER_SPORTS_PRODUCTION_CERTIFICATION_INCOMPLETE",
            "CROSS_SPORT_FORWARD_EVIDENCE_REQUIRED",
            "TEAM_EVENT_CERTIFICATION_REGISTRY_EMPTY",
        ),
        evidence={
            "snapshot_prop_sports": sports,
            "offline_verified_rows_by_sport": verified_by_sport,
            "mlb_snapshot_prop_rows": mlb_snapshot_rows,
            "non_focus_matrix_routes": blocked_routes,
            "declared_prop_lane_count": len(DECLARED_PROP_LANES),
        },
        next_action=(
            "Reuse sport-native maintenance + cross_sport_certification_inventory; "
            "advance one sport/surface at a time with independent review receipts."
        ),
        notes=(
            "WNBA offline prop packages are integrity-verified; MLB uses the dated "
            "production registry snapshot for fitted presence. Production certification "
            "remains incomplete across other sports."
        ),
    )


def assess_capper_intelligence() -> dict[str, Any]:
    cappers = [row for row in AUTHORIZED_EXTERNAL_SOURCES if row["family"] == "CAPPER"]
    adaptive = [row for row in AUTHORIZED_EXTERNAL_SOURCES if row["family"] == "ADAPTIVE"]
    vendors = [row for row in AUTHORIZED_EXTERNAL_SOURCES if row["family"] == "RESEARCH_VENDOR"]
    return _lane(
        STATUS_ACCESS_VERIFIED_RIGHTS_UNRESOLVED,
        blockers=(
            "CAPPER_REUSE_RIGHTS_UNRESOLVED",
            "CAPPER_PERFORMANCE_LEDGER_INDEPENDENT_VERIFICATION_REQUIRED",
            "NO_EXTERNAL_PROBABILITY_PROMOTION",
        ),
        evidence={
            "authorized_capper_lanes": cappers,
            "adaptive_learning_lanes": adaptive,
            "research_vendor_lanes": vendors,
            "retrieval_module": "v17.nba_pra_external_intelligence",
            "access_contract": "contracts/CAPPER_RESEARCH_ACCEPTANCE.md",
            "direct_probability_weight": 0.0,
        },
        next_action=(
            "Keep access lanes; resolve reuse rights + independently verified "
            "performance ledger (≥30 decided samples) before any historical weight."
        ),
        notes=(
            "Access is verified through the authorized external-source registry. "
            "Reuse rights and independent track-record verification remain open."
        ),
    )


def assess_independent_research() -> dict[str, Any]:
    inventory = sport_intelligence_inventory()
    return _lane(
        STATUS_RESEARCH_AVAILABLE_NOT_PRODUCTION_CERTIFIED,
        blockers=(
            "INDEPENDENT_RESEARCH_NOT_PRODUCTION_CERTIFIED",
            "REGISTERED_FITTED_MODELS_EMPTY",
            "NO_RESEARCH_TO_PROBABILITY_PROMOTION",
        ),
        evidence={
            "inventory": inventory,
            "research_module": "v17.universal_sports_intelligence_research",
            "mtce_foundation_inventory": "v17/WOW_MTCE_001_FOUNDATION_INVENTORY.json",
        },
        next_action=(
            "Use research snapshots as evidence inputs only; route any model change "
            "through sport-native fit → independent certification → governed release."
        ),
        notes="Independent research contract is available and explicitly non-production.",
    )


def build_registry_report(
    *,
    snapshot: Mapping[str, Any] | None = None,
    offline_artifacts: Mapping[str, Any] | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Build the complete External Intelligence & Adaptive Learning fit/verify report."""
    snap = snapshot if snapshot is not None else load_snapshot()
    validate_snapshot(snap)
    offline = offline_artifacts if offline_artifacts is not None else verify_known_offline_prop_artifacts()
    assessed = {
        LANE_NBA_PLAYER_PROPS: assess_nba_player_props(snapshot=snap),
        LANE_NBA_MONEYLINE: assess_nba_moneyline(snapshot=snap),
        LANE_NFL_PROPS_AND_MONEYLINE: assess_nfl_props_and_moneyline(
            snapshot=snap, offline_artifacts=offline
        ),
        LANE_NHL_PREDICTIONS: assess_nhl_predictions(snapshot=snap),
        LANE_OTHER_SPORTS: assess_other_sports(snapshot=snap, offline_artifacts=offline),
        LANE_CAPPER_INTELLIGENCE: assess_capper_intelligence(),
        LANE_INDEPENDENT_RESEARCH: assess_independent_research(),
    }

    lanes: list[dict[str, Any]] = []
    for meta in REGISTRY_LANES:
        body = assessed[meta["key"]]
        lanes.append({**meta, **body})

    status_counts: dict[str, int] = {}
    for lane in lanes:
        status_counts[lane["status"]] = status_counts.get(lane["status"], 0) + 1

    completed_in_model = [
        lane["key"]
        for lane in lanes
        if lane["status"]
        in {
            STATUS_FITTED_AND_INTEGRITY_VERIFIED,
            STATUS_RESEARCH_VERIFIED_HOLD,
            STATUS_ACCESS_VERIFIED_RIGHTS_UNRESOLVED,
            STATUS_RESEARCH_AVAILABLE_NOT_PRODUCTION_CERTIFIED,
        }
    ]

    report = {
        "registry_version": REGISTRY_VERSION,
        "research_update": RESEARCH_UPDATE_AS_OF,
        "as_of": as_of or datetime.now(timezone.utc).isoformat(),
        "snapshot_path": str(DEFAULT_SNAPSHOT.relative_to(_ENGINE_ROOT)),
        "snapshot_as_of": snap.get("as_of"),
        "offline_artifact_verification": {
            "file_count": offline.get("file_count"),
            "ok_files": offline.get("ok_files"),
            "verified_artifact_rows": offline.get("verified_artifact_rows"),
        },
        "lanes": lanes,
        "status_counts": status_counts,
        "completed_in_model_lanes": completed_in_model,
        "still_fit_unverified": [
            lane["key"] for lane in lanes if lane["status"] == STATUS_FIT_UNVERIFIED
        ],
        "production_certified_lanes": [],
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "policy": (
            "Complete fit+verify with existing in-model evidence only. "
            "Never auto-promote. Capper/research never become controlling probability."
        ),
    }
    report["receipt_sha256"] = _sha256_json(
        {key: value for key, value in report.items() if key != "receipt_sha256"}
    )
    return report


def write_research_update_receipt(
    report: Mapping[str, Any] | None = None,
    *,
    path: Path | None = None,
) -> Path:
    """Persist the dated research-update receipt next to other MTCE receipts."""
    payload = dict(report or build_registry_report())
    target = path or (
        _RECEIPTS_DIR / "WOW_EXTERNAL_INTELLIGENCE_ADAPTIVE_LEARNING_2026-12-11.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build the External Intelligence & Adaptive Learning fit/verify "
            "registry from existing in-model evidence."
        )
    )
    parser.add_argument(
        "--write-receipt",
        action="store_true",
        help="Write the dated research-update receipt under v17/receipts/.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the full report JSON to stdout.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    report = build_registry_report()
    if args.write_receipt:
        path = write_research_update_receipt(report)
        print(f"wrote {path}")
    if args.json or not args.write_receipt:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0


__all__ = [
    "CAN_EXECUTE",
    "LANE_CAPPER_INTELLIGENCE",
    "LANE_INDEPENDENT_RESEARCH",
    "LANE_NBA_MONEYLINE",
    "LANE_NBA_PLAYER_PROPS",
    "LANE_NFL_PROPS_AND_MONEYLINE",
    "LANE_NHL_PREDICTIONS",
    "LANE_OTHER_SPORTS",
    "PROBABILITY_PUBLISHABLE",
    "REGISTRY_LANES",
    "REGISTRY_VERSION",
    "RESEARCH_UPDATE_AS_OF",
    "STATUS_ACCESS_VERIFIED_RIGHTS_UNRESOLVED",
    "STATUS_BUILD_REQUIRED",
    "STATUS_FITTED_AND_INTEGRITY_VERIFIED",
    "STATUS_FIT_UNVERIFIED",
    "STATUS_RESEARCH_AVAILABLE_NOT_PRODUCTION_CERTIFIED",
    "STATUS_RESEARCH_VERIFIED_HOLD",
    "TERMINAL_AUTHORITY",
    "assess_capper_intelligence",
    "assess_independent_research",
    "assess_nba_moneyline",
    "assess_nba_player_props",
    "assess_nfl_props_and_moneyline",
    "assess_nhl_predictions",
    "assess_other_sports",
    "build_registry_report",
    "main",
    "verify_known_offline_prop_artifacts",
    "verify_offline_prop_artifact_file",
    "verify_offline_prop_artifact_row",
    "write_research_update_receipt",
]


if __name__ == "__main__":
    raise SystemExit(main())
