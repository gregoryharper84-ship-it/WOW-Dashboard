"""Shared basketball artifact/calibrator/corpus binding after a new fit.

``fit_and_persist`` inserts an immutable SHADOW artifact and its calibrator, but
historically left ``calibrator_id`` and ``ordered_corpus_manifest_sha256`` NULL.
A later producer could bind one NBA row, yet a direct fit never produced that
identity. This module is the persist-time step for NEW rows only:

* NBA: prove checksum + model-version identity, then one-way bind the just
  inserted artifact to its calibrator and ordered corpus manifest.
* WNBA: no governed candidate-replay binding contract exists here, so the lane
  stays fail-closed. NBA coefficients are never reused.
* Existing bound or unbound rows are never rewritten or backfilled.

Binding is not certification, promotion, or publication. ``can_execute`` stays
false. Missing evidence is a typed HOLD.
"""
from __future__ import annotations

from typing import Any, Mapping

CAN_EXECUTE = False
ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
CALIBRATOR_TABLE = "wow_basketball_team_event_calibrators"
NBA_SPORT = "NBA"
WNBA_SPORT = "WNBA"
WNBA_BINDING_BLOCKER = "WNBA_CANDIDATE_REPLAY_CONTRACT_UNAVAILABLE"
SPORT_UNSUPPORTED = "CANDIDATE_BINDING_SPORT_UNSUPPORTED"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _is_sha256(value: Any) -> bool:
    token = _text(value).lower()
    return len(token) == 64 and all(char in "0123456789abcdef" for char in token)


def _hold(
    *,
    sport: str,
    code: str,
    model_artifact_version: str | None = None,
    blockers: list[str] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    typed = list(blockers or [code])
    return {
        "status": "HOLD",
        "code": code,
        "sport": sport,
        "model_artifact_version": model_artifact_version,
        "persisted": False,
        "runtime_ready": False,
        "blockers": typed,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        **extra,
    }


def artifact_binding_is_complete(row: Mapping[str, Any] | None) -> bool:
    """True only when both immutable binding columns are present and well-formed."""
    if not isinstance(row, Mapping):
        return False
    return bool(_text(row.get("calibrator_id")) and _is_sha256(row.get("ordered_corpus_manifest_sha256")))


def evaluate_artifact_runtime_readiness(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """Shared readiness: unbound artifacts are never treated as runtime-ready."""
    sport = _text((row or {}).get("sport")).upper() if isinstance(row, Mapping) else ""
    version = _text((row or {}).get("model_artifact_version")) if isinstance(row, Mapping) else ""
    checksum = _text((row or {}).get("artifact_checksum")).lower() if isinstance(row, Mapping) else ""
    blockers: list[str] = []
    if not isinstance(row, Mapping):
        blockers.append("CANDIDATE_ARTIFACT_NOT_FOUND")
    else:
        if sport == WNBA_SPORT:
            blockers.append(WNBA_BINDING_BLOCKER)
        elif sport != NBA_SPORT:
            blockers.append(SPORT_UNSUPPORTED)
        if not _text(row.get("artifact_id")):
            blockers.append("CANDIDATE_ARTIFACT_ID_MISSING")
        if not version:
            blockers.append("CANDIDATE_ARTIFACT_VERSION_MISSING")
        if not _is_sha256(checksum):
            blockers.append("CANDIDATE_ARTIFACT_CHECKSUM_MISSING_OR_MALFORMED")
        if not _text(row.get("calibrator_id")):
            blockers.append("ARTIFACT_CALIBRATOR_UNBOUND")
        manifest = _text(row.get("ordered_corpus_manifest_sha256")).lower()
        if not manifest:
            blockers.append("CANDIDATE_CORPUS_MANIFEST_NOT_PERSISTED")
        elif not _is_sha256(manifest):
            blockers.append("ARTIFACT_ORDERED_CORPUS_MANIFEST_MALFORMED")
        if row.get("promoted") is True or row.get("active") is True:
            # Readiness here is bind identity only; promotion is a separate gate.
            pass
    ready = not blockers
    return {
        "status": "READY" if ready else "HOLD",
        "code": None if ready else blockers[0],
        "sport": sport or None,
        "model_artifact_version": version or None,
        "artifact_checksum": checksum or None,
        "runtime_ready": ready,
        "bindings_complete": artifact_binding_is_complete(row if isinstance(row, Mapping) else None),
        "blockers": blockers,
        "can_execute": False,
        "probability_publishable": False,
    }


def inventory_binding_state(rows: list[Mapping[str, Any]] | None) -> dict[str, Any]:
    """Count bound vs unbound artifacts. NULL binding columns stay unbound."""
    items = [row for row in (rows or []) if isinstance(row, Mapping)]
    bound = [row for row in items if artifact_binding_is_complete(row)]
    unbound = [row for row in items if not artifact_binding_is_complete(row)]
    silently_treated_as_bound = [
        row
        for row in unbound
        if row.get("runtime_ready") is True or row.get("bindings_complete") is True
    ]
    return {
        "rows_in": len(items),
        "bound": len(bound),
        "unbound": len(unbound),
        "unbound_treated_as_bound": len(silently_treated_as_bound),
        "can_execute": False,
    }


def _read_exact_artifact(
    client: Any,
    *,
    sport: str,
    model_artifact_version: str,
    artifact_checksum: str,
) -> dict[str, Any] | None:
    result = (
        client.table(ARTIFACT_TABLE)
        .select(
            "artifact_id,sport,model_artifact_version,artifact_checksum,"
            "calibrator_id,ordered_corpus_manifest_sha256,promoted,active,created_at"
        )
        .eq("sport", sport)
        .eq("model_artifact_version", model_artifact_version)
        .eq("artifact_checksum", artifact_checksum)
        .order("created_at", desc=True)
        .limit(2)
        .execute()
    )
    rows = getattr(result, "data", None)
    if not isinstance(rows, list):
        raise ValueError("CANDIDATE_BINDING_SCHEMA_UNAVAILABLE")
    matches = [dict(row) for row in rows if isinstance(row, Mapping)]
    if len(matches) > 1:
        raise ValueError("CANDIDATE_ARTIFACT_IDENTITY_AMBIGUOUS")
    return matches[0] if matches else None


def bind_fitted_candidate_identity(
    client: Any,
    *,
    sport: str,
    model_artifact_version: str,
    artifact_checksum: str,
) -> dict[str, Any]:
    """Bind the just-fitted artifact. Never rewrites any other row."""
    normalized = _text(sport).upper()
    version = _text(model_artifact_version)
    checksum = _text(artifact_checksum).lower()

    if normalized == WNBA_SPORT:
        return _hold(
            sport=WNBA_SPORT,
            code=WNBA_BINDING_BLOCKER,
            model_artifact_version=version or None,
            blockers=[WNBA_BINDING_BLOCKER, SPORT_UNSUPPORTED],
            nba_coefficients_reused=False,
        )
    if normalized != NBA_SPORT:
        return _hold(
            sport=normalized,
            code=SPORT_UNSUPPORTED,
            model_artifact_version=version or None,
        )
    if not version:
        return _hold(sport=NBA_SPORT, code="CANDIDATE_ARTIFACT_VERSION_MISSING")
    if not _is_sha256(checksum):
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_ARTIFACT_CHECKSUM_MISSING_OR_MALFORMED",
            model_artifact_version=version,
        )

    try:
        artifact_row = _read_exact_artifact(
            client,
            sport=NBA_SPORT,
            model_artifact_version=version,
            artifact_checksum=checksum,
        )
    except Exception as exc:  # noqa: BLE001 - unreadable registry fails closed
        native = str(exc).strip()
        code = native if native.startswith("CANDIDATE_") else "CANDIDATE_BINDING_READ_FAILED"
        return _hold(
            sport=NBA_SPORT,
            code=code,
            model_artifact_version=version,
            error_type=type(exc).__name__,
        )
    if artifact_row is None:
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_ARTIFACT_NOT_FOUND",
            model_artifact_version=version,
            artifact_checksum=checksum,
        )
    if _text(artifact_row.get("artifact_checksum")).lower() != checksum:
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_ARTIFACT_CHECKSUM_MISMATCH",
            model_artifact_version=version,
        )
    if _text(artifact_row.get("model_artifact_version")) != version:
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_BOUND_REPLAY_IDENTITY_MISMATCH",
            model_artifact_version=version,
        )

    from v17.nba_candidate_binding_producer import persist_candidate_corpus_binding

    try:
        persist_receipt = persist_candidate_corpus_binding(client, version, sport=NBA_SPORT)
    except Exception as exc:  # noqa: BLE001 - persist evidence, never fail the fit
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_BINDING_PRODUCER_EXCEPTION",
            model_artifact_version=version,
            error_type=type(exc).__name__,
        )
    if not isinstance(persist_receipt, Mapping):
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_BINDING_OUTPUT_INVALID",
            model_artifact_version=version,
        )

    try:
        verified = _read_exact_artifact(
            client,
            sport=NBA_SPORT,
            model_artifact_version=version,
            artifact_checksum=checksum,
        )
    except Exception as exc:  # noqa: BLE001
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_BINDING_PERSIST_VERIFY_FAILED",
            model_artifact_version=version,
            error_type=type(exc).__name__,
            persist_receipt=dict(persist_receipt),
        )

    readiness = evaluate_artifact_runtime_readiness(verified)
    persist_status = _text(persist_receipt.get("status"))
    bound = persist_status in {"BINDING_PERSISTED", "BINDING_ALREADY_PERSISTED"} and readiness["runtime_ready"]
    if persist_status in {"BINDING_PERSISTED", "BINDING_ALREADY_PERSISTED"} and not readiness["runtime_ready"]:
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_BINDING_PERSIST_VERIFY_FAILED",
            model_artifact_version=version,
            persist_receipt=dict(persist_receipt),
            readiness=readiness,
        )
    return {
        "status": persist_status or "HOLD",
        "code": None if bound else (persist_receipt.get("code") or readiness.get("code")),
        "sport": NBA_SPORT,
        "model_artifact_version": version,
        "artifact_id": (verified or {}).get("artifact_id"),
        "artifact_checksum": checksum,
        "calibrator_id": (verified or {}).get("calibrator_id"),
        "ordered_corpus_manifest_sha256": (verified or {}).get("ordered_corpus_manifest_sha256"),
        "persisted": persist_status == "BINDING_PERSISTED",
        "runtime_ready": bool(bound),
        "bindings_complete": bool(bound),
        "blockers": list(persist_receipt.get("blockers") or readiness.get("blockers") or []),
        "persist_receipt": dict(persist_receipt),
        "readiness": readiness,
        "rewrote_existing_rows": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def read_candidate_certification_receipt(
    client: Any,
    *,
    sport: str,
    model_artifact_version: str,
    artifact_checksum: str,
) -> dict[str, Any]:
    """Read back the bound candidate identity and candidate-scoped replay receipt.

    Authentication or transport failure stays a typed HOLD. There is no
    anonymous, incumbent, or qualitative fallback.
    """
    normalized = _text(sport).upper()
    version = _text(model_artifact_version)
    checksum = _text(artifact_checksum).lower()
    if normalized == WNBA_SPORT:
        return {
            **_hold(
                sport=WNBA_SPORT,
                code=WNBA_BINDING_BLOCKER,
                model_artifact_version=version or None,
                blockers=[WNBA_BINDING_BLOCKER, SPORT_UNSUPPORTED],
                nba_coefficients_reused=False,
            ),
            "candidate": None,
            "replay": None,
            "receipt_readback": False,
        }
    if normalized != NBA_SPORT:
        return {
            **_hold(
                sport=normalized,
                code=SPORT_UNSUPPORTED,
                model_artifact_version=version or None,
            ),
            "candidate": None,
            "replay": None,
            "receipt_readback": False,
        }

    try:
        artifact_row = _read_exact_artifact(
            client,
            sport=NBA_SPORT,
            model_artifact_version=version,
            artifact_checksum=checksum,
        )
    except Exception as exc:  # noqa: BLE001 - auth/transport stays fail-closed
        return {
            **_hold(
                sport=NBA_SPORT,
                code="CANDIDATE_BINDING_READ_FAILED",
                model_artifact_version=version,
                error_type=type(exc).__name__,
            ),
            "candidate": None,
            "replay": None,
            "receipt_readback": False,
        }
    readiness = evaluate_artifact_runtime_readiness(artifact_row)
    bind_receipt = {
        "status": "BINDING_ALREADY_PERSISTED" if readiness["runtime_ready"] else "HOLD",
        "code": readiness.get("code"),
        "runtime_ready": readiness["runtime_ready"],
        "readiness": readiness,
        "can_execute": False,
    }

    from v17.nba_candidate_binding_producer import build_candidate_binding_payload
    from v17.nba_team_event_certification_replay import run_nba_team_event_certification_replay

    try:
        surface = build_candidate_binding_payload(client, model_artifact_version, sport=NBA_SPORT)
    except Exception as exc:  # noqa: BLE001
        return _hold(
            sport=NBA_SPORT,
            code=str(getattr(exc, "code", "") or "CANDIDATE_BINDING_READ_FAILED"),
            model_artifact_version=model_artifact_version,
            error_type=type(exc).__name__,
            candidate=None,
            replay=None,
            receipt_readback=False,
        )
    if not isinstance(surface, Mapping) or surface.get("can_execute") is not False:
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_BINDING_EXECUTION_FLAG_INVALID",
            model_artifact_version=model_artifact_version,
            candidate=None,
            replay=None,
            receipt_readback=False,
        )
    # The producer surfaces a nested runner envelope plus a flat identity
    # binding. Candidate-scoped replay consumes the flat binding, which is the
    # same object the existing W3STD e2e path already attests.
    candidate = surface.get("candidate") if surface.get("bindings_complete") is True else None
    binding = surface.get("binding") if surface.get("bindings_complete") is True else None
    if not isinstance(candidate, Mapping) or not isinstance(binding, Mapping):
        return {
            **_hold(
                sport=NBA_SPORT,
                code=str(surface.get("code") or "CANDIDATE_BINDING_INCOMPLETE"),
                model_artifact_version=model_artifact_version,
                blockers=list(surface.get("blockers") or ["CANDIDATE_BINDING_INCOMPLETE"]),
            ),
            "candidate": None,
            "replay": None,
            "surface": dict(surface),
            "bind_receipt": bind_receipt,
            "receipt_readback": False,
        }

    try:
        replay = run_nba_team_event_certification_replay(client, candidate_binding=dict(binding))
    except Exception as exc:  # noqa: BLE001 - no incumbent fallback
        return _hold(
            sport=NBA_SPORT,
            code=str(getattr(exc, "code", "") or "CANDIDATE_BOUND_REPLAY_FAILED"),
            model_artifact_version=model_artifact_version,
            error_type=type(exc).__name__,
            candidate=dict(candidate),
            replay=None,
            receipt_readback=False,
        )
    if not isinstance(replay, Mapping):
        return _hold(
            sport=NBA_SPORT,
            code="CANDIDATE_BOUND_REPLAY_OUTPUT_INVALID",
            model_artifact_version=model_artifact_version,
            candidate=dict(candidate),
            replay=None,
            receipt_readback=False,
        )

    identity_ok = (
        _text(binding.get("model_artifact_version")) == _text(model_artifact_version)
        and _text(binding.get("artifact_checksum")).lower() == _text(artifact_checksum).lower()
        and replay.get("candidate_scoped_replay") is True
        and replay.get("candidate_binding_attested") is True
        and replay.get("can_execute") is False
        and surface.get("can_execute") is False
    )
    return {
        "status": "RECEIPT_READBACK" if identity_ok else "HOLD",
        "code": None if identity_ok else "CANDIDATE_BOUND_REPLAY_IDENTITY_MISMATCH",
        "sport": NBA_SPORT,
        "model_artifact_version": model_artifact_version,
        "artifact_checksum": _text(artifact_checksum).lower(),
        "candidate": dict(candidate),
        "binding": dict(binding),
        "surface": dict(surface),
        "replay": dict(replay),
        "bind_receipt": bind_receipt,
        "receipt_readback": bool(identity_ok),
        "runtime_ready": bool(bind_receipt.get("runtime_ready")),
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


__all__ = [
    "ARTIFACT_TABLE",
    "CAN_EXECUTE",
    "WNBA_BINDING_BLOCKER",
    "artifact_binding_is_complete",
    "bind_fitted_candidate_identity",
    "evaluate_artifact_runtime_readiness",
    "inventory_binding_state",
    "read_candidate_certification_receipt",
]
