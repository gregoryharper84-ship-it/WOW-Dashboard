"""Read-only, receipt-backed model slip proposal route for a completed Daily run."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fastapi import HTTPException

from .daily_response_contract import DETAIL_PAGE_MAX_LIMIT, read_row_detail_page
from .prediction_receipt_lookup_runtime import (
    PredictionReceiptLookupBatch,
    PredictionReceiptLookupRow,
    lookup_prediction_receipts,
)
from .propsmadness_slip_builder import build_model_slip_proposals

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
MAX_DETAIL_PAGES = 20


def _same_instant(left: Any, right: Any) -> bool:
    try:
        a = datetime.fromisoformat(str(left).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(right).replace("Z", "+00:00"))
        return a.tzinfo is not None and b.tzinfo is not None and a.astimezone(timezone.utc) == b.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return False


def _scored_directions(detail_row: dict[str, Any]) -> list[dict[str, Any]]:
    if detail_row.get("lane") != "PROPS" or detail_row.get("row_status") != "COMPLETED":
        return []
    detail = detail_row.get("detail")
    if not isinstance(detail, dict):
        return []
    identity = detail.get("identity")
    result = detail.get("result")
    if not isinstance(identity, dict) or not isinstance(result, dict):
        return []
    outcomes = result.get("outcomes")
    if not isinstance(outcomes, list):
        return []
    out = []
    for outcome in outcomes:
        if not isinstance(outcome, dict) or (outcome.get("status") or outcome.get("stage_status")) != "COMPLETED":
            continue
        payload = outcome.get("payload") if isinstance(outcome.get("payload"), dict) else outcome
        model = payload.get("model_evidence") if isinstance(payload.get("model_evidence"), dict) else payload
        qualification = payload.get("probability_qualification") if isinstance(payload.get("probability_qualification"), dict) else {}
        traversal = payload.get("backend_traversal") if isinstance(payload.get("backend_traversal"), dict) else {}
        evidence = payload.get("evidence") if isinstance(payload.get("evidence"), dict) else {}
        prediction = payload.get("prediction") if isinstance(payload.get("prediction"), dict) else {}
        prediction_id = prediction.get("prediction_id") or outcome.get("prediction_id")
        direction = outcome.get("direction") or payload.get("direction")
        event_start = identity.get("event_start_time")
        try:
            event_start_at = datetime.fromisoformat(str(event_start).replace("Z", "+00:00"))
            event_is_future = event_start_at.tzinfo is not None and event_start_at.astimezone(timezone.utc) > datetime.now(timezone.utc)
        except (TypeError, ValueError):
            event_is_future = False
        if not event_is_future:
            continue
        if not (
            payload.get("can_execute") is False
            and payload.get("probability_publishable") is True
            and payload.get("pick_rejected") is False
            and qualification.get("model_evaluated") is True
            and qualification.get("rank_eligible") is True
            and qualification.get("pick_rejected") is False
            and traversal.get("supabase_evidence") == "PASS"
            and traversal.get("governed_model") == "PASS"
            and traversal.get("controlling_specialist") == "PASS"
            and traversal.get("exact_route_artifact") == "PASS"
            and traversal.get("prediction_ledger_write") == "PASS"
            and evidence.get("ok") is True
            and evidence.get("hydration_status") == "PASS"
            and isinstance(prediction_id, str)
            and prediction_id.strip()
            and direction in {"MORE", "LESS"}
            and isinstance(identity.get("line"), (int, float))
            and identity.get("event_id")
            and identity.get("player")
            and identity.get("sport")
            and identity.get("stat_type")
        ):
            continue
        out.append({
            "prediction_id": prediction_id,
            "event_id": identity["event_id"],
            "sport": identity["sport"],
            "player": identity["player"],
            "stat_type": identity["stat_type"],
            "line": identity["line"],
            "direction": direction,
            "model_probability": model.get("calibrated_probability", payload.get("calibrated_probability")),
            "calibrated_probability": model.get("calibrated_probability", payload.get("calibrated_probability")),
            "calibrated_lower_bound": model.get("calibrated_probability_lower_bound", payload.get("calibrated_probability_lower_bound", payload.get("calibrated_lower_bound"))),
            "model_timestamp": prediction.get("model_timestamp") or payload.get("model_timestamp"),
            "period": identity.get("period") or "FULL_GAME",
            "event_start_time": event_start,
        })
    return out


def build_proposals_from_daily_run(db: Any, *, run_id: str) -> dict[str, Any]:
    """Read one completed run, resolve immutable receipts, and optimize proposals."""
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        return {"status": "HELD", "slips": [], "held": [{"reason": "RUN_ID_INVALID"}], "can_execute": False}
    details: list[dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_DETAIL_PAGES):
        page = read_row_detail_page(db, run_id=run_id, offset=offset, limit=DETAIL_PAGE_MAX_LIMIT)
        if not isinstance(page, dict) or page.get("run_id") != run_id or page.get("status") not in {"OK", "NO_ROWS_FOR_PAGE"} or page.get("terminal") is not True or page.get("can_execute") is not False:
            return {"status": "HELD", "slips": [], "held": [{"reason": "DAILY_DETAIL_READBACK_UNAVAILABLE"}], "can_execute": False}
        rows = page.get("rows")
        if not isinstance(rows, list):
            return {"status": "HELD", "slips": [], "held": [{"reason": "DAILY_DETAIL_PAGE_INVALID"}], "can_execute": False}
        for local_index, item in enumerate(rows):
            if (not isinstance(item, dict) or item.get("run_id") != run_id or item.get("row_index") != len(details) + local_index
                or not isinstance(item.get("detail"), dict)
                or item["detail"].get("identity") != item.get("identity")
                or item["detail"].get("lane") != item.get("lane")
                or item["detail"].get("row_status") != item.get("row_status")):
                return {"status": "HELD", "slips": [], "held": [{"reason": "DAILY_DETAIL_IDENTITY_OR_GAP"}], "can_execute": False}
        details.extend(rows)
        next_offset = page.get("next_offset")
        if next_offset is None:
            break
        if not isinstance(next_offset, int) or next_offset <= offset:
            return {"status": "HELD", "slips": [], "held": [{"reason": "DAILY_DETAIL_PAGINATION_INVALID"}], "can_execute": False}
        offset = next_offset
    else:
        return {"status": "HELD", "slips": [], "held": [{"reason": "DAILY_DETAIL_PAGE_LIMIT"}], "can_execute": False}

    candidates = [candidate for row in details for candidate in _scored_directions(row)]
    if not candidates:
        return {"status": "HELD", "run_id": run_id, "slips": [], "held": [{"reason": "NO_CERTIFIED_PROP_CANDIDATES"}], "can_execute": False}

    requests = [
        PredictionReceiptLookupRow(
            row_key=row["prediction_id"],
            prediction_id=row["prediction_id"],
            event_id=row["event_id"],
            sport=row["sport"],
            player=row["player"],
            stat_type=row["stat_type"],
            line=row["line"],
            direction=row["direction"],
        )
        for row in candidates
    ]
    lookup_rows: list[dict[str, Any]] = []
    for offset in range(0, len(requests), 50):
        batch = PredictionReceiptLookupBatch(rows=requests[offset:offset + 50])
        lookup = lookup_prediction_receipts(db, batch)
        batch_rows = lookup.get("rows") or []
        if lookup.get("reconciliation_pass") is not True or len(batch_rows) != len(batch.rows):
            return {"status": "HELD", "run_id": run_id, "slips": [], "held": [{"reason": "PREDICTION_RECEIPT_RECONCILIATION_FAILED"}], "can_execute": False}
        lookup_rows.extend(batch_rows)
    if len(lookup_rows) != len(candidates):
        return {"status": "HELD", "run_id": run_id, "slips": [], "held": [{"reason": "PREDICTION_RECEIPT_RECONCILIATION_FAILED"}], "can_execute": False}

    verified: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    for candidate, receipt in zip(candidates, lookup_rows, strict=True):
        if not isinstance(receipt, dict):
            held.append({"candidate_id": candidate["prediction_id"], "reasons": ["RECEIPT_ROW_INVALID"]})
            continue
        matches = receipt.get("matches") or []
        if receipt.get("status") != "MATCHED" or receipt.get("match_count") != 1 or not isinstance(matches, list) or len(matches) != 1 or not isinstance(matches[0], dict):
            held.append({"candidate_id": candidate["prediction_id"], "reasons": [receipt.get("code") or "RECEIPT_NOT_MATCHED"]})
            continue
        match = matches[0]
        prediction = match.get("prediction") or {}
        hash_fields = ("model_artifact_checksum", "model_bundle_fingerprint", "feature_snapshot_hash", "training_dataset_hash")
        provenance_ok = (
            prediction.get("model_provider_identity") == "WOW_PROP_FITTED_MODEL_V1"
            and bool(prediction.get("model_family"))
            and bool(prediction.get("model_artifact_version"))
            and all(isinstance(prediction.get(key), str) and len(prediction[key]) == 64 for key in hash_fields)
            and isinstance(prediction.get("training_code_sha"), str)
            and len(prediction["training_code_sha"]) == 40
            and bool(prediction.get("feature_schema_version"))
            and bool(prediction.get("feature_transform_version"))
            and bool(prediction.get("specialist_version"))
            and prediction.get("controlling_specialist") == prediction.get("specialist_version")
            and bool(prediction.get("certification_id"))
            and prediction.get("model_artifact_lifecycle_state") in {"PROSPECTIVE_CERTIFIED", "CERTIFIED"}
        )
        if not match.get("is_immutable_pregame") or not match.get("probability_publishable") or not provenance_ok:
            held.append({"candidate_id": candidate["prediction_id"], "reasons": ["IMMUTABLE_CERTIFIED_MODEL_RECEIPT_REQUIRED"]})
            continue
        if (
            prediction.get("event_id") != candidate["event_id"]
            or prediction.get("sport") != candidate["sport"]
            or prediction.get("player") != candidate["player"]
            or prediction.get("stat_type") != candidate["stat_type"]
            or prediction.get("line") != candidate["line"]
            or prediction.get("direction") != candidate["direction"]
            or prediction.get("calibrated_probability") != candidate["calibrated_probability"]
            or prediction.get("calibrated_probability_lower_bound") != candidate["calibrated_lower_bound"]
            or not _same_instant(prediction.get("event_start_time"), candidate.get("event_start_time"))
        ):
            held.append({"candidate_id": candidate["prediction_id"], "reasons": ["DAILY_AND_IMMUTABLE_RECEIPT_CONFLICT"]})
            continue
        verified.append({
            "candidate_id": candidate["prediction_id"],
            "receipt_id": candidate["prediction_id"],
            "event_id": candidate["event_id"],
            "sport": candidate["sport"],
            "player": candidate["player"],
            "market": candidate["stat_type"],
            "line": candidate["line"],
            "direction": candidate["direction"],
            "period": candidate["period"],
            "event_start_time": candidate["event_start_time"],
            "model_probability": prediction.get("raw_model_probability", candidate["model_probability"]),
            "calibrated_probability": candidate["calibrated_probability"],
            "calibrated_lower_bound": candidate["calibrated_lower_bound"],
            "model_timestamp": prediction.get("model_timestamp"),
            "model_artifact_version": prediction.get("model_artifact_version"),
            "model_artifact_lifecycle_state": prediction.get("model_artifact_lifecycle_state"),
            "model_artifact_checksum": prediction.get("model_artifact_checksum"),
            "model_bundle_fingerprint": prediction.get("model_bundle_fingerprint"),
            "training_dataset_hash": prediction.get("training_dataset_hash"),
            "training_code_sha": prediction.get("training_code_sha"),
            "feature_schema_version": prediction.get("feature_schema_version"),
            "feature_transform_version": prediction.get("feature_transform_version"),
            "feature_snapshot_hash": prediction.get("feature_snapshot_hash"),
            "specialist_version": prediction.get("specialist_version"),
            "model_provider_identity": prediction.get("model_provider_identity"),
            "certification_id": prediction.get("certification_id"),
            "immutable_pregame_receipt": True,
            "model_certified": True,
            "propsmadness_supported": prediction.get("sport") in {"NFL", "NBA", "WNBA", "MLB"},
            "rank_eligible": True,
            "display_authorized": True,
            "can_execute": False,
        })
    result = build_model_slip_proposals(verified, run_id=run_id)
    result["held"].extend(held)
    # Receipt identity proves a subset of model rows, not that the source board
    # was fully acquired. Keep this route explicitly research-only; the extension
    # separately enforces current acquisition/full-board admission before use.
    if result.get("status") == "COMPLETE":
        result["status"] = "SUBSET_RESEARCH_ONLY"
    result["proposal_scope"] = "SUBSET_RESEARCH_ONLY"
    result["full_board_claim_allowed"] = False
    result["optimizer_admission"] = "HELD_CURRENT_ACQUISITION_AND_FULL_BOARD_CONFIDENCE_REQUIRED"
    result["receipt_verified_candidates"] = verified
    result["receipt_verified_candidate_count"] = len(verified)
    result["can_execute"] = False
    result["terminal_authority"] = TERMINAL_AUTHORITY
    return result



class SlipProposalBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_ids: list[str] = Field(min_length=1, max_length=32)


def build_proposals_from_daily_runs(db: Any, *, run_ids: list[str]) -> dict[str, Any]:
    """Aggregate receipt-verified candidates from completed per-sport Daily pages."""
    if (not isinstance(run_ids, list) or not run_ids or len(run_ids) > 32
        or any(not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id) for run_id in run_ids)
        or len(set(run_ids)) != len(run_ids)):
        return {"status": "HELD", "slips": [], "held": [{"reason": "DAILY_RUN_SET_INVALID"}], "can_execute": False}
    candidates: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    for run_id in run_ids:
        if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
            held.append({"run_id": str(run_id)[:128], "reasons": ["DAILY_RUN_ID_INVALID"]})
            continue
        result = build_proposals_from_daily_run(db, run_id=run_id)
        if result.get("status") == "HELD" and not result.get("receipt_verified_candidates"):
            held.append({"run_id": run_id, "reasons": ["DAILY_RUN_PROPOSAL_READBACK_HELD"]})
        run_candidates = result.get("receipt_verified_candidates") or []
        candidates.extend(run_candidates)
        verified_ids = {item.get("candidate_id") for item in run_candidates}
        held.extend(item for item in (result.get("held") or []) if item.get("candidate_id") not in verified_ids)
    aggregate_id = "scope-" + __import__("hashlib").sha256("|".join(run_ids).encode()).hexdigest()[:24]
    result = build_model_slip_proposals(candidates, run_id=aggregate_id)
    result["held"].extend(held)
    if result.get("status") == "COMPLETE":
        result["status"] = "PARTIAL_SUBSET_RESEARCH_ONLY" if held else "SUBSET_RESEARCH_ONLY"
    result["proposal_scope"] = "SUBSET_RESEARCH_ONLY"
    result["full_board_claim_allowed"] = False
    result["optimizer_admission"] = "HELD_CURRENT_ACQUISITION_AND_FULL_BOARD_CONFIDENCE_REQUIRED"
    result["source_run_ids"] = list(run_ids)
    result["receipt_verified_candidate_count"] = len(candidates)
    result["can_execute"] = False
    result["terminal_authority"] = TERMINAL_AUTHORITY
    return result

def install_slip_proposal_route(app: Any, *, auth_dependency: Any, db_client_fn: Any) -> None:
    path = "/v17/daily-snapshot-run/{run_id}/slip-proposals"
    if any(getattr(route, "path", None) == path for route in app.router.routes):
        return

    @app.get(path, dependencies=[auth_dependency], operation_id="readWowV17DailySlipProposals")
    def daily_slip_proposals(run_id: str) -> dict[str, Any]:
        try:
            db = db_client_fn()
        except Exception as exc:
            raise HTTPException(status_code=503, detail={"code": "SLIP_PROPOSAL_READBACK_UNAVAILABLE", "can_execute": False}) from exc
        return build_proposals_from_daily_run(db, run_id=run_id)

    @app.post("/v17/daily-snapshot-slip-proposals", dependencies=[auth_dependency], operation_id="buildWowV17DailySlipProposals")
    def daily_slip_proposals_batch(request: SlipProposalBatchRequest) -> dict[str, Any]:
        try:
            db = db_client_fn()
        except Exception as exc:
            raise HTTPException(status_code=503, detail={"code": "SLIP_PROPOSAL_READBACK_UNAVAILABLE", "can_execute": False}) from exc
        return build_proposals_from_daily_runs(db, run_ids=request.run_ids)
