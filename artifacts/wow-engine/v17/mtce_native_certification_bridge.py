"""Bind native ``nba_team_event_certification_replay`` to CERT-002 (WOW-MTCE-001).

Invokes the real replay path when a DB handle is supplied, normalizes the
native return shape into the independent certification runner's positive
allowlist fields, and binds the result to the candidate under evaluation.

Research pass ≠ eligibility. Fail-closed. can_execute=false.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Mapping

# Keep status tokens identical to independent_certification_runner without
# importing that module at load time (avoids circular imports).
REPLAY_READY = "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW"
REPLAY_INCOMPLETE = "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
REPLAY_BLOCKED = "NUMERICAL_REPLAY_BLOCKED"

CAN_EXECUTE = False
ROUTE_KEY_DEFAULT = "NBA.TEAM_EVENT.WINNER"
BRIDGE_VERSION = "V17_MTCE_NATIVE_CERT_BRIDGE_V2"
NATIVE_STATUS_MAP = {
    "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW": REPLAY_READY,
    "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE": REPLAY_INCOMPLETE,
    "NUMERICAL_REPLAY_BLOCKED": REPLAY_BLOCKED,
}


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def _route_key(candidate: Mapping[str, Any] | None) -> str:
    if not isinstance(candidate, Mapping):
        return ROUTE_KEY_DEFAULT
    route = candidate.get("route")
    if isinstance(route, Mapping):
        sport = str(route.get("sport") or "").strip().upper()
        surface = str(route.get("surface") or "").strip().upper()
        market = str(route.get("market") or "").strip().upper()
        if sport and surface and market:
            return f"{sport}.{surface}.{market}"
    key = str(candidate.get("route_key") or "").strip()
    return key or ROUTE_KEY_DEFAULT


def _candidate_version(candidate: Mapping[str, Any] | None) -> str:
    if not isinstance(candidate, Mapping):
        return ""
    artifact = dict(candidate.get("artifact") or {})
    evidence = dict(candidate.get("evidence") or {})
    return str(
        artifact.get("model_artifact_version")
        or (artifact.get("artifact_payload") or {}).get("model_artifact_version")
        or evidence.get("model_artifact_version")
        or ""
    ).strip()


def _candidate_intent(candidate: Mapping[str, Any] | None) -> bool:
    """True when a candidate object is present and must not fall back to incumbent."""
    return isinstance(candidate, Mapping) and bool(candidate)


def extract_candidate_binding(candidate: Mapping[str, Any] | None) -> dict[str, Any]:
    """Immutable candidate identity for candidate-scoped native replay.

    Empty binding is returned only when no candidate intent exists (incumbent
    path). When a candidate is present, every required identity field is
    extracted — including empty strings for missing values — so incomplete
    bindings fail closed instead of silently selecting the registered pair.
    Optional nested ``certification_notes`` / holdout evidence travel with the
    candidate so replay never borrows the sport-wide incumbent notes.
    """
    if not _candidate_intent(candidate):
        return {}
    assert isinstance(candidate, Mapping)
    artifact = dict(candidate.get("artifact") or {})
    evidence = dict(candidate.get("evidence") or {})
    payload = dict(artifact.get("artifact_payload") or {})
    version = _candidate_version(candidate)
    binding: dict[str, Any] = {
        "model_artifact_id": str(
            artifact.get("artifact_id")
            or artifact.get("model_artifact_id")
            or evidence.get("model_artifact_id")
            or payload.get("artifact_id")
            or ""
        ).strip(),
        "model_artifact_version": version,
        "artifact_checksum": str(
            artifact.get("artifact_sha256")
            or artifact.get("artifact_checksum")
            or payload.get("artifact_checksum")
            or ""
        ).strip().lower(),
        "calibrator_id": str(
            artifact.get("calibrator_id")
            or evidence.get("calibrator_id")
            or payload.get("calibrator_id")
            or ""
        ).strip(),
        "calibrator_version": str(
            artifact.get("calibrator_version")
            or evidence.get("calibrator_version")
            or payload.get("calibrator_version")
            or ""
        ).strip(),
        "calibrator_digest": str(
            artifact.get("calibrator_digest")
            or artifact.get("calibrator_sha256")
            or evidence.get("calibrator_digest")
            or evidence.get("calibrator_sha256")
            or ""
        ).strip().lower(),
        "feature_schema_version": str(
            artifact.get("feature_schema_version")
            or evidence.get("feature_schema_version")
            or payload.get("feature_schema_version")
            or ""
        ).strip(),
        "dataset_hash": str(
            artifact.get("dataset_hash")
            or evidence.get("dataset_hash")
            or payload.get("training_dataset_hash")
            or ""
        ).strip().lower(),
        "code_hash": str(
            artifact.get("code_hash")
            or evidence.get("code_hash")
            or evidence.get("code_pin_sha256")
            or payload.get("training_code_sha")
            or ""
        ).strip().lower(),
        "ordered_corpus_manifest_sha256": str(
            artifact.get("ordered_corpus_manifest_sha256")
            or evidence.get("ordered_corpus_manifest_sha256")
            or evidence.get("corpus_manifest_sha256")
            or payload.get("ordered_corpus_manifest_sha256")
            or ""
        ).strip().lower(),
    }
    notes = (
        candidate.get("certification_notes")
        if isinstance(candidate.get("certification_notes"), Mapping)
        else evidence.get("certification_notes")
        if isinstance(evidence.get("certification_notes"), Mapping)
        else artifact.get("certification_notes")
        if isinstance(artifact.get("certification_notes"), Mapping)
        else payload.get("certification_notes")
        if isinstance(payload.get("certification_notes"), Mapping)
        else None
    )
    if isinstance(notes, Mapping):
        binding["certification_notes"] = dict(notes)
    holdout = (
        candidate.get("untouched_holdout_evidence")
        if isinstance(candidate.get("untouched_holdout_evidence"), Mapping)
        else evidence.get("untouched_holdout_evidence")
        if isinstance(evidence.get("untouched_holdout_evidence"), Mapping)
        else None
    )
    if isinstance(holdout, Mapping):
        binding["untouched_holdout_evidence"] = dict(holdout)
        for key in (
            "calibration_training_cutoff",
            "calibration_training_rows",
            "calibration_holdout_overlap_rows",
        ):
            if key in candidate:
                binding[key] = candidate.get(key)
            elif key in evidence:
                binding[key] = evidence.get(key)
    return binding


def normalize_native_replay_for_cert(
    native: Mapping[str, Any] | None,
    *,
    candidate: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Map native replay output → CERT-002 replay binding fields.

    Never invents numerical PASS or exact_bundle_match. Preserves native
    blockers and adds typed binding blockers when identity fields are absent.
    """
    if native is None:
        return {
            "status": REPLAY_BLOCKED,
            "code": "CERT_INDEPENDENT_REPLAY_REQUIRED",
            "numerical_replay_status": None,
            "exact_bundle_match": False,
            "runner_invocation": "nba_team_event_certification_replay",
            "bridge_version": BRIDGE_VERSION,
            "blockers": ["CERT_INDEPENDENT_REPLAY_REQUIRED"],
            "automatic_certification": False,
            "automatic_promotion": False,
            "can_execute": False,
        }

    native_status = str(native.get("status") or "").strip()
    mapped_status = NATIVE_STATUS_MAP.get(native_status, native_status or REPLAY_BLOCKED)
    if mapped_status not in {REPLAY_READY, REPLAY_INCOMPLETE, REPLAY_BLOCKED}:
        # Unknown native statuses fail closed as blocked.
        mapped_status = REPLAY_BLOCKED

    numerical = str(native.get("numerical_replay_status") or "").strip().upper() or None
    corpus = native.get("pregame_corpus") if isinstance(native.get("pregame_corpus"), Mapping) else {}
    training_dataset_hash = str(
        native.get("training_dataset_hash")
        or corpus.get("observed_corpus_manifest_sha256")
        or corpus.get("digest")
        or ""
    ).strip().lower()
    training_code_sha = str(native.get("training_code_sha") or "").strip().lower()
    calibrator_digest = str(
        native.get("calibrator_digest")
        or native.get("calibrator_sha256_observed")
        or native.get("calibration_artifact_sha256_observed")
        or ""
    ).strip().lower()
    independent_receipt = str(
        native.get("independent_receipt_sha256")
        or native.get("replay_evidence_sha256")
        or ""
    ).strip().lower()
    feature_schema = str(
        native.get("feature_schema_version")
        or corpus.get("feature_schema_version")
        or ""
    ).strip()
    if not feature_schema:
        # Prefer candidate schema only as a declared expectation; never claim
        # native replay proved it unless the native payload carried it.
        artifact = dict((candidate or {}).get("artifact") or {}) if candidate else {}
        feature_schema = str(
            artifact.get("feature_schema_version")
            or (artifact.get("artifact_payload") or {}).get("feature_schema_version")
            or ""
        ).strip()

    route_key = str(native.get("route_key") or "").strip() or _route_key(candidate)
    uses_final = bool(
        native.get("uses_existing_final_certification") is True
        or str(native.get("independent_verification_status") or "").upper()
        in {"FINAL_CERTIFIED", "CERTIFIED", "PRODUCTION_ACCEPTED"}
    )

    normalized = {
        "status": mapped_status,
        "native_status": native_status,
        "numerical_replay_status": numerical,
        "exact_bundle_match": native.get("exact_bundle_match") is True,
        "model_artifact_version": str(native.get("model_artifact_version") or "").strip(),
        "model_artifact_id": native.get("model_artifact_id") or native.get("artifact_id"),
        "artifact_checksum": str(native.get("artifact_checksum") or "").strip().lower(),
        "training_dataset_hash": training_dataset_hash,
        "training_code_sha": training_code_sha,
        "calibrator_version": str(native.get("calibrator_version") or "").strip(),
        "calibrator_digest": calibrator_digest,
        "calibrator_sha256_observed": str(native.get("calibrator_sha256_observed") or "").strip().lower(),
        "route_key": route_key,
        "feature_schema_version": feature_schema,
        "independent_receipt_sha256": independent_receipt,
        "replay_evidence_sha256": str(native.get("replay_evidence_sha256") or "").strip().lower(),
        "replay_evidence_identity": native.get("replay_evidence_identity"),
        "raw_source_proof_kind": native.get("raw_source_proof_kind"),
        "raw_source_release_evidence": native.get("raw_source_release_evidence"),
        "raw_source_release_evidence_sha256": native.get("raw_source_release_evidence_sha256"),
        "uses_existing_final_certification": uses_final,
        "independent_verification_status": native.get("independent_verification_status"),
        "immutable_certification_record_present": native.get("immutable_certification_record_present"),
        "certification_binding_valid": native.get("certification_binding_valid"),
        "artifact_ready": native.get("artifact_ready"),
        "calibrator_ready": native.get("calibrator_ready"),
        "pregame_corpus_ready": native.get("pregame_corpus_ready"),
        "raw_holdout_metrics": native.get("raw_holdout_metrics"),
        "calibrated_holdout_metrics": native.get("calibrated_holdout_metrics"),
        "native_blockers": list(native.get("blockers") or []),
        "runner_invocation": "nba_team_event_certification_replay",
        "bridge_version": BRIDGE_VERSION,
        "candidate_under_evaluation": _candidate_version(candidate) or None,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    # Binding is attested only when native replay was candidate-scoped and the
    # returned identity matches the candidate under evaluation. Candidate-supplied
    # boolean flags alone never satisfy this check.
    cand_version = _candidate_version(candidate)
    native_version = str(normalized.get("model_artifact_version") or "").strip()
    cand_checksum = ""
    if isinstance(candidate, Mapping):
        artifact = dict(candidate.get("artifact") or {})
        cand_checksum = str(
            artifact.get("artifact_sha256")
            or artifact.get("artifact_checksum")
            or (artifact.get("artifact_payload") or {}).get("artifact_checksum")
            or ""
        ).strip().lower()
    native_checksum = str(normalized.get("artifact_checksum") or "").strip().lower()
    normalized["candidate_scoped_replay"] = native.get("candidate_scoped_replay") is True
    normalized["replay_scope"] = str(native.get("replay_scope") or "").strip() or None
    binding = extract_candidate_binding(candidate) if _candidate_intent(candidate) else {}
    from v17.nba_team_event_certification_replay import candidate_binding_complete

    normalized["candidate_binding_attested"] = bool(
        native.get("candidate_scoped_replay") is True
        and candidate_binding_complete(binding)
        and cand_version
        and native_version
        and cand_version == native_version
        and cand_checksum
        and cand_checksum == native_checksum
        and native.get("candidate_binding_attested") is True
    )
    return normalized


def run_bound_native_replay(
    db: Any | None,
    *,
    candidate: Mapping[str, Any] | None = None,
    sport: str = "NBA",
) -> dict[str, Any]:
    """Invoke native NBA team-event certification replay and bind to candidate."""
    now = datetime.now(timezone.utc).isoformat()
    from v17.independent_certification_runner import bind_independent_replay
    from v17.nba_team_event_certification_replay import (
        candidate_binding_complete,
        run_nba_team_event_certification_replay,
    )

    if db is None:
        normalized = normalize_native_replay_for_cert(None, candidate=candidate)
        bind = bind_independent_replay(candidate=candidate, replay=normalized)
        return {
            "bridge_version": BRIDGE_VERSION,
            "invoked_at_utc": now,
            "sport": sport,
            "native_invocation": "SKIPPED_NO_DB",
            "code": "SUPABASE_SERVICE_CLIENT_UNAVAILABLE",
            "normalized_replay": normalized,
            "replay_bind": bind,
            "automatic_certification": False,
            "automatic_promotion": False,
            "can_execute": False,
            "receipt_sha256": None,
        }

    binding = extract_candidate_binding(candidate)
    try:
        if _candidate_intent(candidate):
            # Incomplete identity must not select the registered incumbent.
            native = dict(
                run_nba_team_event_certification_replay(
                    db,
                    candidate_binding=binding,
                )
            )
            invocation = (
                "nba_team_event_certification_replay_CANDIDATE_BOUND"
                if candidate_binding_complete(binding)
                else "nba_team_event_certification_replay_CANDIDATE_BINDING_INCOMPLETE"
            )
        else:
            native = dict(run_nba_team_event_certification_replay(db))
            invocation = "nba_team_event_certification_replay"
        code = None
    except Exception as exc:  # noqa: BLE001 - preserve typed failure, no secrets
        native = {
            "status": REPLAY_BLOCKED,
            "numerical_replay_status": "FAILED",
            "exact_bundle_match": False,
            "blockers": ["CERT_NBA_REPLAY_EXCEPTION"],
            "error_type": type(exc).__name__,
        }
        invocation = "nba_team_event_certification_replay_EXCEPTION"
        code = "CERT_NBA_REPLAY_EXCEPTION"

    normalized = normalize_native_replay_for_cert(native, candidate=candidate)
    bind = bind_independent_replay(candidate=candidate, replay=normalized)
    body = {
        "bridge_version": BRIDGE_VERSION,
        "invoked_at_utc": now,
        "sport": sport,
        "native_invocation": invocation,
        "code": code,
        "candidate_binding": binding or None,
        "native_replay": {
            "status": native.get("status"),
            "numerical_replay_status": native.get("numerical_replay_status"),
            "exact_bundle_match": native.get("exact_bundle_match"),
            "model_artifact_version": native.get("model_artifact_version"),
            "artifact_checksum": native.get("artifact_checksum"),
            "calibrator_version": native.get("calibrator_version"),
            "candidate_scoped_replay": native.get("candidate_scoped_replay"),
            "replay_scope": native.get("replay_scope"),
            "candidate_binding_attested": native.get("candidate_binding_attested"),
            "blockers": list(native.get("blockers") or []),
            "replay_evidence_sha256": native.get("replay_evidence_sha256"),
            "raw_source_proof_kind": native.get("raw_source_proof_kind"),
            "raw_source_release_evidence_sha256": native.get("raw_source_release_evidence_sha256"),
            "can_execute": native.get("can_execute"),
        },
        "normalized_replay": normalized,
        "replay_bind": bind,
        "research_pass_is_not_eligibility": True,
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
    }
    body["receipt_sha256"] = _sha256(body)
    return body


class RegistrySeededReplayDB:
    """Minimal PostgREST-shaped DB for registry-only native replay invocation.

    Empty corpus tables intentionally produce authentic incomplete/blocked
    native statuses — never stub READY/PASS.
    """

    def __init__(self, tables: Mapping[str, list[Mapping[str, Any]]]):
        self._tables = {name: [dict(row) for row in rows] for name, rows in tables.items()}

    def table(self, name: str) -> "_Query":
        return _Query(self._tables.get(name, []))


class _Query:
    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = list(rows)
        self._eq: list[tuple[str, Any]] = []
        self._order: list[tuple[str, bool]] = []
        self._limit: int | None = None
        self._range: tuple[int, int] | None = None

    def select(self, *_args: Any, **_kwargs: Any) -> "_Query":
        return self

    def eq(self, field: str, value: Any) -> "_Query":
        self._eq.append((field, value))
        return self

    def order(self, field: str, desc: bool = False, **_kwargs: Any) -> "_Query":
        self._order.append((field, bool(desc)))
        return self

    def limit(self, n: int) -> "_Query":
        self._limit = int(n)
        return self

    def range(self, start: int, end: int) -> "_Query":
        self._range = (int(start), int(end))
        return self

    def execute(self) -> Any:
        from types import SimpleNamespace

        rows = list(self._rows)
        for field, value in self._eq:
            rows = [r for r in rows if r.get(field) == value]
        for field, desc in reversed(self._order):
            rows.sort(key=lambda r, f=field: (r.get(f) is None, str(r.get(f) or "")), reverse=desc)
        if self._range is not None:
            start, end = self._range
            rows = rows[start : end + 1]
        elif self._limit is not None:
            rows = rows[: self._limit]
        return SimpleNamespace(data=rows)


__all__ = [
    "BRIDGE_VERSION",
    "CAN_EXECUTE",
    "RegistrySeededReplayDB",
    "extract_candidate_binding",
    "normalize_native_replay_for_cert",
    "run_bound_native_replay",
]
