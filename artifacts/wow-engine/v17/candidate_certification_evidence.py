"""Candidate-bound source review and deterministic replay evidence. Evidence only."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isclose
from typing import Any, Mapping

from fastapi import FastAPI
from github_actions_oidc import scout_route_auth_dependency
from v17.model_source_entitlements import SOURCES, source_readiness

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
VERIFIER_VERSION = "V17_CANDIDATE_BOUND_BINARY_REPLAY_V2"
RECEIPT_TABLE = "wow_d1_certification_evidence_receipts"

# Exact candidate-family + source-policy contracts. A model-family match alone
# never grants replay entitlement.
NCAAF_RESULT_FORM_SOURCE_POLICY = "NCAAF_SETTLED_PRIOR_RESULTS_RECONSTRUCTION_V1"
TENNIS_MAIN_TOUR_SOURCE_POLICY = "VALUEBETENNIS_CC_BY_4_SETTLED_MAIN_TOUR_SINGLES_V1"
NCAAB_RESULT_FORM_MODEL_FAMILY = "NCAAB_RESULT_FORM_LOGIT_V1"
NCAAB_TEAM_BOX_SOURCE_POLICY = "SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1"


def _hash(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _hex64(value: Any) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(ch in "0123456789abcdef" for ch in text)


def _iso(value: Any) -> str:
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _all_rows(db: Any, candidate: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the candidate's frozen training corpus, not the live, growing ledger.

    ``wow_d1_training_rows`` is append-only: later maintenance runs add new
    seasons and re-materialized rows for events already trained on.  Replay must
    rebuild exactly what the candidate was fitted on, so the corpus is bounded to
    rows that existed when the candidate artifact was persisted.  The dataset-hash
    and artifact-checksum comparisons below remain the integrity proof: if this
    bound ever selects the wrong rows, replay fails closed rather than passing.
    """
    created_at = candidate.get("created_at")
    if not created_at:
        raise ValueError("CANDIDATE_CREATED_AT_REQUIRED_FOR_FROZEN_CORPUS")
    corpus_bound = _iso(created_at)
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = (
            db.table("wow_d1_training_rows")
            .select("training_row_id,created_at,official_event_id,event_start_time,feature_as_of,features,outcome_json,source_manifest,source_manifest_sha256,market_features_used,can_execute")
            .eq("sport", candidate["sport"])
            .eq("league", candidate["league"])
            .eq("model_family", candidate["model_family"])
            .eq("feature_schema_version", candidate["feature_schema_version"])
            .lte("created_at", corpus_bound)
            .order("training_row_id")
            .range(offset, offset + 999)
            .execute()
        )
        batch = [dict(row) for row in (getattr(page, "data", None) or [])]
        rows.extend(batch)
        if len(batch) < 1000:
            break
        offset += 1000
    # The append-only ledger retains multiple source versions of an event.
    # Reconstruct the last version that was present when this fitted
    # candidate was saved. Source/dataset/model/calibrator/metric hash checks
    # below remain mandatory: choosing the wrong version fails replay.
    latest_by_event: dict[str, dict[str, Any]] = {}
    for row in rows:
        event_id = str(row.get("official_event_id") or "").strip()
        if not event_id:
            raise ValueError("CANDIDATE_CORPUS_OFFICIAL_EVENT_ID_MISSING")
        if not row.get("created_at"):
            raise ValueError("CANDIDATE_CORPUS_ROW_CREATED_AT_MISSING")
        timestamp = _iso(row["created_at"])
        previous = latest_by_event.get(event_id)
        if previous is None:
            latest_by_event[event_id] = row
            continue
        earlier = _iso(previous["created_at"])
        if timestamp > earlier:
            latest_by_event[event_id] = row
        elif timestamp == earlier:
            # A same-instant fork is not resolved by an arbitrary UUID sort.
            comparable = (
                "source_manifest_sha256", "features", "outcome_json",
                "event_start_time", "feature_as_of", "market_features_used",
                "can_execute",
            )
            if any(row.get(field) != previous.get(field) for field in comparable):
                raise ValueError("CANDIDATE_CORPUS_LATEST_VERSION_AMBIGUOUS")
    unique_rows = list(latest_by_event.values())
    unique_rows.sort(key=lambda row: (_iso(row["event_start_time"]), str(row["official_event_id"])))
    return unique_rows


def _source_id(manifest: Mapping[str, Any]) -> str:
    nested = manifest.get("source_manifest") if isinstance(manifest.get("source_manifest"), Mapping) else manifest
    raw = str((nested or {}).get("source") or (nested or {}).get("source_id") or (nested or {}).get("provider") or "")
    return raw.split(":", 1)[0].strip().upper()


def _identity(candidate: Mapping[str, Any]) -> dict[str, str]:
    return {
        "candidate_id": str(candidate["candidate_id"]),
        "sport": str(candidate["sport"]).upper(),
        "league": str(candidate["league"]).upper(),
        "model_family": str(candidate["model_family"]),
        "model_artifact_version": str(candidate["model_artifact_version"]),
        "training_dataset_hash": str(candidate["training_dataset_hash"]).lower(),
        "artifact_checksum": str(candidate["artifact_checksum"]).lower(),
    }


def _persist(db: Any, candidate: Mapping[str, Any], source_pass: bool, replay_pass: bool, payload: Mapping[str, Any]) -> dict[str, Any]:
    ident = _identity(candidate)
    evidence_sha = _hash(payload)
    found = (
        db.table(RECEIPT_TABLE).select("*")
        .eq("candidate_id", ident["candidate_id"])
        .eq("model_artifact_version", ident["model_artifact_version"])
        .eq("training_dataset_hash", ident["training_dataset_hash"])
        .eq("artifact_checksum", ident["artifact_checksum"])
        .eq("evidence_sha256", evidence_sha).limit(1).execute()
    )
    data = list(getattr(found, "data", None) or [])
    if data:
        return dict(data[0])
    record = {
        **ident,
        "source_review_status": "PASS" if source_pass else "FAIL",
        "replay_status": "PASS" if replay_pass else "FAIL",
        "verifier_version": VERIFIER_VERSION,
        "verification_payload": dict(payload),
        "evidence_sha256": evidence_sha,
        "probability_publishable": False,
        "can_execute": False,
    }
    result = db.table(RECEIPT_TABLE).insert(record).execute()
    inserted = list(getattr(result, "data", None) or [])
    return dict(inserted[0]) if inserted else record


def verify_candidate_certification_evidence(db: Any, candidate_id: str) -> dict[str, Any]:
    # Deterministic replay imports the binary training lifecycle (and sklearn).
    # Keep that research dependency off the production application import path.
    from v17.binary_candidate_lifecycle import BinaryTrainingRow, train_binary_candidate

    result = db.table("wow_d1_candidate_artifacts").select("*").eq("candidate_id", candidate_id).limit(2).execute()
    candidates = [dict(row) for row in (getattr(result, "data", None) or [])]
    if len(candidates) != 1:
        return {"status": "CERTIFICATION_EVIDENCE_BLOCKED", "code": "CANDIDATE_ARTIFACT_NOT_FOUND", "candidate_id": candidate_id, "probability_publishable": False, "can_execute": False}
    c = candidates[0]
    # The existing authenticated evidence route shares sport-owned replay;
    # a soccer 1X2 candidate cannot be treated as a binary V2 model.
    # Research evidence is never a model promotion or scoring authorization.
    if str(c.get("sport") or "").upper() == "SOCCER" and str(c.get("model_family") or "").startswith("SOCCER_1X2_MULTINOMIAL_LOGIT_V1_"):
        from v17.soccer_multiclass_certification_evidence import verify_soccer_candidate_certification_evidence
        return verify_soccer_candidate_certification_evidence(db, candidate_id)
    # NHL regular-season logistic family is not the dynamic-team-state V2 contract.
    # Sport-owned verifier only; never widen the generic prior-only path silently.
    if str(c.get("sport") or "").upper() == "NHL" and str(c.get("model_family") or "") == "NHL_REGULAR_SEASON_LOGISTIC_V1":
        from v17.nhl_certification_evidence import verify_nhl_candidate_certification_evidence
        return verify_nhl_candidate_certification_evidence(db, candidate_id)
    # NCAAB result-form replay has its own candidate-specific verifier (#1644).
    # Delegate only the exact family + source-policy pair; never widen the
    # generic prior-only path or silently grant a family-only match.
    if (
        str(c.get("sport") or "").upper() == "NCAAB"
        and str(c.get("model_family") or "") == NCAAB_RESULT_FORM_MODEL_FAMILY
        and str(c.get("source_policy_id") or "") == NCAAB_TEAM_BOX_SOURCE_POLICY
    ):
        from v17.ncaab_moneyline_replay import verify_ncaab_candidate_certification_evidence
        return verify_ncaab_candidate_certification_evidence(db, candidate_id)
    blockers: list[str] = []
    for flag in ("promoted", "active", "automatic_certification", "automatic_promotion", "probability_publishable"):
        if bool(c.get(flag)):
            blockers.append(f"CANDIDATE_{flag.upper()}_FORBIDDEN")
    if c.get("can_execute") is not False or str(c.get("lifecycle_state") or "").upper() != "CANDIDATE":
        blockers.append("CANDIDATE_INERTNESS_VIOLATION")
    if c.get("research_screen_pass") is not True:
        blockers.append("RESEARCH_SCREEN_FAILED")
    model_family_str = str(c.get("model_family") or "")
    source_policy_str = str(c.get("source_policy_id") or "")
    is_dynamic_v2 = (
        source_policy_str == "TEAM_STATE_DYNAMIC_PRIOR_ONLY_V1"
        and model_family_str.endswith("_DYNAMIC_TEAM_STATE_LOGIT_V2")
    )
    is_ncaaf_result_form = (
        str(c.get("sport") or "").upper() == "NCAAF"
        and model_family_str == "NCAAF_RESULT_FORM_LOGIT_V1"
        and source_policy_str == NCAAF_RESULT_FORM_SOURCE_POLICY
    )
    tennis_family_to_tour = {
        "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP": "ATP",
        "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_WTA": "WTA",
    }
    expected_tour = tennis_family_to_tour.get(model_family_str)
    is_tennis_main_tour = (
        str(c.get("sport") or "").upper() == "TENNIS"
        and expected_tour is not None
        and source_policy_str == TENNIS_MAIN_TOUR_SOURCE_POLICY
        and str(c.get("league") or "").upper() == expected_tour
    )
    if not (is_dynamic_v2 or is_ncaaf_result_form or is_tennis_main_tour):
        blockers.append("CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED")
    if is_tennis_main_tour:
        vm = c.get("validation_metrics") or {}
        if vm.get("retirement_rows_excluded") is not True or vm.get("training_settlement_scope") != "COMPLETED_MATCHES_ONLY":
            blockers.append("TENNIS_RETIREMENT_FILTER_UNATTESTED")

    try:
        rows = _all_rows(db, c)
    except ValueError as exc:
        blockers.append(str(exc))
        rows = []
    expected = sum(int(c.get(k) or 0) for k in ("training_rows", "calibration_rows", "test_rows"))
    if len(rows) != expected:
        blockers.append("TRAINING_ROW_COUNT_MISMATCH")
    source_ids: set[str] = set()
    feature_names = tuple(str(x) for x in ((c.get("artifact_payload") or {}).get("feature_names") or []))
    replay_rows: list[BinaryTrainingRow] = []

    def _exact_manifest_source(row: Mapping[str, Any], manifest: Mapping[str, Any]) -> tuple[str, list[str]]:
        issues: list[str] = []
        if is_ncaaf_result_form:
            event = str(row.get("official_event_id") or "")
            home_ids = manifest.get("home_prior_event_ids")
            away_ids = manifest.get("away_prior_event_ids")
            if (
                manifest.get("policy") != NCAAF_RESULT_FORM_SOURCE_POLICY
                or manifest.get("event_id") != event
                or manifest.get("result_source") != "CFBD:/games"
                or manifest.get("historical_reconstruction") is not True
                or manifest.get("market_features_used") is not False
                or not isinstance(home_ids, list) or len(home_ids) < 3
                or not isinstance(away_ids, list) or len(away_ids) < 3
                or event in home_ids or event in away_ids
            ):
                issues.append("SOURCE_MANIFEST_INVALID")
            return "CFBD", issues
        if is_tennis_main_tour:
            source_url = str(manifest.get("source_url") or "")
            if (
                manifest.get("policy") != TENNIS_MAIN_TOUR_SOURCE_POLICY
                or manifest.get("license") != "CC-BY-4.0"
                or manifest.get("training_settlement_scope") != "COMPLETED_MATCHES_ONLY"
                or manifest.get("market_columns_present_but_used") is not False
                or not source_url.startswith("https://www.valuebetennis.com/datasets/")
                or not _hex64(manifest.get("source_sha256"))
            ):
                issues.append("SOURCE_MANIFEST_INVALID")
            if manifest.get("training_settlement_scope") != "COMPLETED_MATCHES_ONLY":
                issues.append("TENNIS_RETIREMENT_FILTER_UNATTESTED")
            return "VALUEBETENNIS_CC_BY_4", issues
        return _source_id(manifest), issues

    for row in rows:
        event_id = str(row.get("official_event_id") or "")
        manifest = row.get("source_manifest") or {}
        if not isinstance(manifest, Mapping) or _hash(manifest) != str(row.get("source_manifest_sha256") or "").lower():
            blockers.append("SOURCE_MANIFEST_INVALID")
            continue
        sid, manifest_issues = _exact_manifest_source(row, manifest)
        if manifest_issues:
            blockers.extend(manifest_issues)
            continue
        source_ids.add(sid)
        entitlement = SOURCES.get(sid)
        readiness = source_readiness(sid)
        readiness_blockers = list(readiness.blockers or ())
        if is_ncaaf_result_form:
            # Frozen reconstructed replay reads persisted rows; the CFBD API
            # credential is an acquisition-time training control, not an
            # offline replay input. Keep every other entitlement check intact.
            readiness_blockers = [b for b in readiness_blockers if b != "MODEL_SOURCE_CREDENTIAL_MISSING"]
        readiness_ready = readiness.ready_for_candidate_training or (
            is_ncaaf_result_form and not readiness_blockers
        )
        if entitlement is None or str(c["sport"]).upper() not in entitlement.sports or not readiness_ready:
            blockers.extend(readiness_blockers or ("MODEL_SOURCE_UNCLASSIFIED",))
        if row.get("market_features_used") is not False or row.get("can_execute") is not False:
            blockers.append("TRAINING_ROW_GOVERNANCE_INVALID")
        start, as_of = _iso(row["event_start_time"]), _iso(row["feature_as_of"])
        if as_of >= start:
            blockers.append("BINARY_TEMPORAL_LEAKAGE")
        outcome = row.get("outcome_json") or {}
        try:
            features = {name: float(row["features"][name]) for name in feature_names}
            outcome_key = "player1_win" if is_tennis_main_tour else "home_win"
            positive = outcome[outcome_key]
            if not isinstance(positive, bool):
                raise TypeError(outcome_key)
        except (KeyError, TypeError, ValueError):
            blockers.append("TRAINING_ROW_SHAPE_INVALID")
            continue
        replay_rows.append(BinaryTrainingRow(event_id, start, as_of, positive, features, str(row["source_manifest_sha256"]).lower()))

    replay = None
    replay_blockers: list[str] = []
    if not blockers and len(replay_rows) == expected:
        try:
            replay = train_binary_candidate(replay_rows, model_family=str(c["model_family"]), feature_names=feature_names)
        except Exception as exc:
            replay_blockers.append(f"DETERMINISTIC_REPLAY_FAILED:{type(exc).__name__}")
    else:
        replay_blockers.append("DETERMINISTIC_REPLAY_PREREQUISITES_FAILED")

    replay_metrics: dict[str, Any] = {}
    if replay is not None:
        replay_metrics = asdict(replay.metrics)
        if replay.dataset_hash != str(c["training_dataset_hash"]).lower():
            replay_blockers.append("REPLAY_DATASET_HASH_MISMATCH")
        if _hash(replay.artifact_payload) != str(c["artifact_checksum"]).lower():
            replay_blockers.append("REPLAY_ARTIFACT_CHECKSUM_MISMATCH")
        if _hash(replay.calibrator_payload) != _hash(c.get("calibrator_payload") or {}):
            replay_blockers.append("REPLAY_CALIBRATOR_MISMATCH")
        stored_metrics = c.get("validation_metrics") or {}
        for key, value in replay_metrics.items():
            other = stored_metrics.get(key)
            same = int(other) == value if isinstance(value, int) else isclose(float(other), float(value), rel_tol=0.0, abs_tol=1e-12)
            if not same:
                replay_blockers.append(f"REPLAY_METRIC_MISMATCH:{key}")
        expected_version = f"{c['model_family']}_{str(c['training_dataset_hash'])[:16]}_{str(c['training_code_sha'])[:12]}"
        if expected_version != str(c["model_artifact_version"]):
            replay_blockers.append("MODEL_ARTIFACT_VERSION_IDENTITY_MISMATCH")

    # Technical source readiness is not independent source-rights acceptance.
    # Preserve reproducible mathematical replay while independent review is
    # pending, but never mint a source PASS from a registry lookup alone.
    source_integrity_pass = not blockers
    governed_review = str(c.get("source_review_status") or "REQUIRED").strip().upper()
    if governed_review != "PASS":
        blockers.append("SOURCE_REVIEW_FAILED" if governed_review == "FAIL" else "SOURCE_REVIEW_REQUIRED")
    source_pass = source_integrity_pass and governed_review == "PASS"
    replay_pass = source_integrity_pass and replay is not None and not replay_blockers
    payload = {
        "verifier_version": VERIFIER_VERSION,
        "candidate_identity": _identity(c),
        "source_ids": sorted(source_ids),
        "training_row_count": len(rows),
        "blockers": sorted(set(blockers)),
        "replay_blockers": sorted(set(replay_blockers)),
        "replay_metrics": replay_metrics,
        "probability_publishable": False,
        "can_execute": False,
    }
    receipt = _persist(db, c, source_pass, replay_pass, payload)
    return {
        "status": "CERTIFICATION_EVIDENCE_PASS" if source_pass and replay_pass else "CERTIFICATION_EVIDENCE_FAILED",
        "candidate_id": str(c["candidate_id"]),
        "source_review_status": receipt.get("source_review_status"),
        "replay_status": receipt.get("replay_status"),
        "receipt_id": receipt.get("receipt_id"),
        "evidence_sha256": receipt.get("evidence_sha256"),
        "blockers": sorted(set(blockers + replay_blockers)),
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def install_candidate_certification_evidence_route(app: FastAPI, *, auth_dependency: Any, db_client_fn: Any) -> None:
    path = "/internal/v17/team-event-certification-evidence/{candidate_id}"
    if any(getattr(route, "path", None) == path for route in app.router.routes):
        return

    @app.post(path, dependencies=[scout_route_auth_dependency(auth_dependency)], operation_id="verifyWowV17TeamEventCandidateCertificationEvidence")
    def verify(candidate_id: str) -> dict[str, Any]:
        return verify_candidate_certification_evidence(db_client_fn(), candidate_id)


__all__ = ["CAN_EXECUTE", "PROBABILITY_PUBLISHABLE", "VERIFIER_VERSION", "install_candidate_certification_evidence_route", "verify_candidate_certification_evidence"]