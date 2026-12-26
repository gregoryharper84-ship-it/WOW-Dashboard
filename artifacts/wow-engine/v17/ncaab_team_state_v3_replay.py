"""NCAAB team-state V3 certification replay (#1391; V3 track from #3338).

V3's training rows are not stored in ``wow_d1_training_rows``: the candidate was
fitted from five pinned public season files and frozen in
``data/ncaab_team_state_v3/candidate.json``. This replay therefore:

1. checks the stored candidate row against the frozen record, field by field;
2. downloads the same season files and refuses to refit unless every file's
   SHA-256 equals its pin (a re-released file is a hold, never a pass);
3. rebuilds the rows with the unchanged V3 feature code and refits in the
   pinned numerical runtime (``v17.ncaab_replay_runtime``);
4. compares dataset hash, artifact checksum, calibrator, splits and metrics
   exactly as stored.

It is research evidence only: it never certifies, promotes or publishes, and a
reproduced replay still carries ``SOURCE_REVIEW_REQUIRED`` until the governed
source review passes. The 200-game forward gate is separate and unaffected.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping

from v17 import ncaab_team_state_track as track
from v17 import team_state_challenger_training as team_state
from v17.ncaab_moneyline_replay import _finite_number

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
RECEIPT_VERSION = "NCAAB_TEAM_STATE_V3_SOURCE_PINNED_REPLAY_V1"
EVIDENCE_VERIFIER_VERSION = "V17_NCAAB_TEAM_STATE_V3_CERTIFICATION_EVIDENCE_V1"
REGISTRY_SOURCE_ID = "SPORTSDATAVERSE_ESPN"
METRIC_TOLERANCE = 1e-12
IDENTITY_FIELDS = (
    "candidate_id", "sport", "league", "market_family", "model_family", "model_artifact_version",
    "feature_schema_version", "source_policy_id", "training_dataset_hash", "training_code_sha",
    "artifact_checksum", "training_rows", "calibration_rows", "test_rows", "lifecycle_state",
)
METRIC_KEYS = ("calibrated_brier", "calibrated_log_loss", "raw_brier", "raw_log_loss",
               "baseline_brier", "baseline_log_loss", "ece")


def _hash(value: Any) -> str:
    return team_state._hash(value)


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    return value


def verifier_code_revision() -> str:
    try:
        return sha256(Path(__file__).read_bytes()).hexdigest()[:40]
    except OSError:
        return ""


def verify_v3_replay(candidate: Mapping[str, Any], *, fetch_games: Callable[..., Any] | None = None,
                     refit: Callable[..., Mapping[str, Any]] | None = None) -> Mapping[str, Any]:
    """Return an immutable typed receipt; REPRODUCED only if every comparison is exact."""
    from v17 import ncaab_sportsdataverse_candidate as ncaab
    from v17.ncaab_replay_runtime import PROFILE_ID, ReplayRuntimeUnsupported, refit_in_pinned_runtime

    mismatches: list[dict[str, str]] = []
    observed: dict[str, Any] = {"numeric_runtime_profile": PROFILE_ID if refit is None else "INJECTED_FOR_TEST"}
    frozen_doc = track.frozen()
    frozen = frozen_doc["candidate"]
    for key in IDENTITY_FIELDS:
        if candidate.get(key) != frozen.get(key):
            mismatches.append({"code": "NCAAB_V3_CANDIDATE_IDENTITY_MISMATCH", "detail": key})
    for key in ("promoted", "active", "probability_publishable", "can_execute", "automatic_certification",
                "automatic_promotion"):
        if bool(candidate.get(key)):
            mismatches.append({"code": "NCAAB_V3_CANDIDATE_GOVERNANCE_VIOLATION", "detail": key})
    stored_artifact = candidate.get("artifact_payload")
    if not isinstance(stored_artifact, Mapping) or _hash(dict(stored_artifact)) != frozen["artifact_checksum"]:
        mismatches.append({"code": "NCAAB_V3_STORED_ARTIFACT_TAMPERED", "detail": "artifact_payload"})
    stored_calibrator = candidate.get("calibrator_payload")
    if not isinstance(stored_calibrator, Mapping) or _hash(dict(stored_calibrator)) != _hash(frozen["calibrator_payload"]):
        mismatches.append({"code": "NCAAB_V3_STORED_CALIBRATOR_TAMPERED", "detail": "calibrator_payload"})

    expected_sources = sorted(({k: s[k] for k in ("season", "url", "sha256", "license")} for s in frozen_doc["sources"]),
                              key=lambda s: s["season"])
    done: Mapping[str, Any] | None = None
    try:
        games, sources = (fetch_games or ncaab.fetch_games)(seasons=track.TRAINING_SEASONS)
        got_sources = sorted(({k: s.get(k) for k in ("season", "url", "sha256", "license")} for s in sources),
                             key=lambda s: s["season"] or 0)
        observed["source_hashes"] = {str(s["season"]): s["sha256"] for s in got_sources}
        if got_sources != expected_sources:
            mismatches.append({"code": "NCAAB_V3_SOURCE_PIN_MISMATCH",
                               "detail": ",".join(str(g["season"]) for g, e in zip(got_sources, expected_sources) if g != e)
                               or f"count={len(got_sources)}"})
        else:
            rows, names = track.training_rows(track.events_from_games(games, sources))
            observed["training_rows"] = len(rows)
            done = (refit or refit_in_pinned_runtime)(rows, model_family=track.MODEL_FAMILY, feature_names=names,
                                                      min_rows=500)
    except ReplayRuntimeUnsupported as exc:
        code = "NCAAB_V3_REFIT_FAILED" if exc.code.startswith("REFIT_FAILED:") else exc.code
        mismatches.append({"code": code, "detail": json.dumps(exc.detail, default=str)[:500]})
    except Exception as exc:  # noqa: BLE001 - typed hold; never a pass
        mismatches.append({"code": str(getattr(exc, "code", "") or "NCAAB_V3_SOURCE_OR_REBUILD_FAILED"),
                           "detail": type(exc).__name__})

    if done is not None:
        metrics = dict(done["metrics"])
        checksum = _hash(done["artifact_payload"])
        observed.update(dataset_hash=done["dataset_hash"], artifact_checksum=checksum,
                        calibrator_sha256=_hash(done["calibrator_payload"]),
                        splits={k: metrics.get(k) for k in ("train_n", "calibration_n", "test_n")},
                        test_metrics={k: metrics.get(k) for k in METRIC_KEYS},
                        numeric_runtime=done.get("runtime"))
        if done["dataset_hash"] != frozen["training_dataset_hash"]:
            mismatches.append({"code": "NCAAB_V3_DATASET_HASH_MISMATCH", "detail": done["dataset_hash"]})
        if checksum != frozen["artifact_checksum"]:
            mismatches.append({"code": "NCAAB_V3_ARTIFACT_CHECKSUM_MISMATCH", "detail": checksum})
        if _hash(done["calibrator_payload"]) != _hash(frozen["calibrator_payload"]):
            mismatches.append({"code": "NCAAB_V3_CALIBRATOR_MISMATCH", "detail": observed["calibrator_sha256"]})
        for key, col in (("train_n", "training_rows"), ("calibration_n", "calibration_rows"), ("test_n", "test_rows")):
            if metrics.get(key) != frozen[col]:
                mismatches.append({"code": "NCAAB_V3_SPLIT_MISMATCH", "detail": key})
        stored_metrics = frozen.get("validation_metrics") or {}
        for key in METRIC_KEYS:
            if key not in stored_metrics:
                mismatches.append({"code": "NCAAB_V3_METRIC_MISMATCH", "detail": key})
                continue
            want, got = _finite_number(stored_metrics[key]), _finite_number(metrics.get(key))
            # NaN never compares greater than a tolerance, so validity is checked first.
            if want is None or got is None:
                mismatches.append({"code": "NCAAB_V3_METRIC_INVALID", "detail": key})
            elif abs(want - got) > METRIC_TOLERANCE:
                mismatches.append({"code": "NCAAB_V3_METRIC_MISMATCH", "detail": key})
    elif not mismatches:
        mismatches.append({"code": "NCAAB_V3_REFIT_NOT_RUN", "detail": "no refit result"})

    body = {
        "receipt_version": RECEIPT_VERSION, "issue": 1391, "verifier_sha": verifier_code_revision(),
        "candidate_id": candidate.get("candidate_id"), "model_artifact_version": candidate.get("model_artifact_version"),
        "expected": {"dataset_hash": frozen["training_dataset_hash"], "artifact_checksum": frozen["artifact_checksum"],
                     "calibrator_sha256": _hash(frozen["calibrator_payload"]),
                     "source_hashes": {str(s["season"]): s["sha256"] for s in expected_sources}},
        "observed": observed, "mismatches": mismatches,
        "status": "SOURCE_PINNED_REPLAY_REPRODUCED" if not mismatches else "SOURCE_PINNED_REPLAY_MISMATCH_HOLD",
        "research_only": True, "certification": False, "promotion": False,
        "probability_publishable": False, "can_execute": False,
    }
    body["receipt_sha256"] = _hash(body)
    return _freeze(body)


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def verify_v3_candidate_certification_evidence(db: Any, candidate_id: str, *,
                                               fetch_games: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Certification-evidence adapter for the exact V3 candidate; never certifies or publishes."""
    from v17.candidate_certification_evidence import _identity
    from v17.model_source_entitlements import source_readiness
    from v17.ncaab_moneyline_replay import _persist_certification_receipt

    found = db.table("wow_d1_candidate_artifacts").select("*").eq("candidate_id", str(candidate_id)).limit(2).execute()
    rows = [dict(row) for row in (getattr(found, "data", None) or [])]
    if len(rows) != 1:
        return {"status": "CERTIFICATION_EVIDENCE_BLOCKED", "code": "CANDIDATE_ARTIFACT_NOT_FOUND",
                "candidate_id": str(candidate_id), "probability_publishable": False, "can_execute": False}
    candidate = rows[0]
    receipt = verify_v3_replay(candidate, fetch_games=fetch_games)
    mismatches = sorted({str(m.get("code")) for m in receipt.get("mismatches", [])})
    readiness = source_readiness(REGISTRY_SOURCE_ID)
    source_blockers = sorted(set(readiness.blockers or ()))
    if not readiness.ready_for_candidate_training and not source_blockers:
        source_blockers = ["MODEL_SOURCE_UNCLASSIFIED"]
    # Same states as the forward lane (track.SOURCE_REVIEW_STATES); exact values only.
    governed_review = candidate.get("source_review_status")
    if not isinstance(governed_review, str) or governed_review not in track.SOURCE_REVIEW_STATES:
        review_blockers = ["SOURCE_REVIEW_STATE_INVALID"]
    else:
        review_blockers = {"PASS": [], "FAIL": ["SOURCE_REVIEW_FAILED"]}.get(governed_review, ["SOURCE_REVIEW_REQUIRED"])
    replay_pass = receipt.get("status") == "SOURCE_PINNED_REPLAY_REPRODUCED" and not source_blockers
    source_pass = replay_pass and governed_review == "PASS"
    blockers = sorted(set(mismatches + source_blockers + review_blockers))
    payload = {
        "verifier_version": EVIDENCE_VERIFIER_VERSION, "candidate_identity": _identity(candidate),
        "canonical_receipt_version": RECEIPT_VERSION, "canonical_receipt_sha256": receipt.get("receipt_sha256"),
        "canonical_replay_status": receipt.get("status"), "canonical_receipt": _plain(receipt),
        "source_ids": [REGISTRY_SOURCE_ID], "blockers": blockers, "replay_blockers": mismatches,
        "forward_gate_not_evaluated": True,
        "automatic_certification": False, "automatic_promotion": False,
        "probability_publishable": False, "can_execute": False,
    }
    stored = _persist_certification_receipt(db, candidate, source_pass, replay_pass, payload,
                                            verifier_version=EVIDENCE_VERIFIER_VERSION)
    return {
        "status": "CERTIFICATION_EVIDENCE_PASS" if source_pass and replay_pass else "CERTIFICATION_EVIDENCE_FAILED",
        "candidate_id": str(candidate["candidate_id"]), "source_review_status": stored.get("source_review_status"),
        "replay_status": stored.get("replay_status"), "receipt_id": stored.get("receipt_id"),
        "evidence_sha256": stored.get("evidence_sha256"), "blockers": blockers,
        "canonical_replay_status": receipt.get("status"), "replay_receipt_sha256": receipt.get("receipt_sha256"),
        "automatic_certification": False, "automatic_promotion": False,
        "probability_publishable": False, "can_execute": False,
    }


__all__ = ["CAN_EXECUTE", "PROBABILITY_PUBLISHABLE", "RECEIPT_VERSION", "verify_v3_candidate_certification_evidence",
           "verify_v3_replay"]
