"""Fail-closed runtime database identity for production web and worker services.

A verified receipt requires production environment, expected and observed refs
equal to the owner-designated canonical application project, and a successful
bounded read of a governed application table. The legacy display name is
informational only. A read-only receipt never proves durable persistence,
release-control certification, or deployment authorization.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from typing import Any, Callable
from urllib.parse import urlsplit

from v17.database_project_identity import (
    CANONICAL_APPLICATION_DATABASE_PROJECT_NAME,
    CANONICAL_APPLICATION_DATABASE_PROJECT_REF,
)

TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "wow.v17.runtime_binding_identity.v2"
EXPECTED_PROJECT_REF_ENV = "WOW_EXPECTED_APPLICATION_DATABASE_PROJECT_REF"
ENVIRONMENT_ENV = "WOW_ENVIRONMENT"
_PROJECT_REF_RE = re.compile(r"^[a-z0-9]{20}$")
_SAFE_SERVICE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_SAFE_READ_STATUS_RE = re.compile(r"^(?:READABLE|NOT_PERFORMED|UNAVAILABLE:[A-Za-z0-9_]{1,80})$")

STATUS_VERIFIED = "PRODUCTION_IDENTITY_VERIFIED"
STATUS_EXPECTED_UNSET = "PRODUCTION_EXPECTED_BINDING_UNSET"
STATUS_EXPECTED_MISMATCH = "PRODUCTION_EXPECTED_BINDING_NOT_CANONICAL"
STATUS_OBSERVED_MISMATCH = "RUNTIME_OBSERVED_BINDING_NOT_CANONICAL"
STATUS_MISMATCH = "RUNTIME_BINDING_PROJECT_MISMATCH"
STATUS_UNREADABLE = "RUNTIME_BINDING_UNREADABLE"
STATUS_NON_PRODUCTION = "RUNTIME_ENVIRONMENT_NOT_PRODUCTION"
STATUS_SCHEMA_UNREADABLE = "GOVERNED_SCHEMA_READ_NOT_VERIFIED"

# Compatibility aliases: the legacy project name is not a negative verdict.
STATUS_EXPECTED_IS_VALIDATION = STATUS_EXPECTED_MISMATCH
STATUS_VALIDATION = STATUS_OBSERVED_MISMATCH
VALIDATION_DATABASE_PROJECT_REF = CANONICAL_APPLICATION_DATABASE_PROJECT_REF
LOGGER = logging.getLogger("wow.v17.runtime_binding_identity")


def _digest(ref: str) -> str:
    return hashlib.sha256(ref.encode("utf-8")).hexdigest()[:16] if ref else ""


def _safe_service(value: Any) -> str:
    value = str(value or "").strip()
    return value if _SAFE_SERVICE_RE.fullmatch(value) else "UNNAMED_SERVICE"


def _safe_read_status(value: Any) -> str:
    value = str(value or "NOT_PERFORMED").strip()
    return value if _SAFE_READ_STATUS_RE.fullmatch(value) else "UNAVAILABLE:InvalidStatus"


def project_ref_from_supabase_url(url: str) -> str:
    """Parse only a well-formed HTTPS Supabase project URL."""
    try:
        parsed = urlsplit(str(url or "").strip())
        host = (parsed.hostname or "").lower()
        if (parsed.scheme.lower() != "https" or parsed.username is not None
                or parsed.password is not None or parsed.port is not None
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")
                or not host.endswith(".supabase.co")):
            return ""
        ref = host[:-len(".supabase.co")]
        return ref if _PROJECT_REF_RE.fullmatch(ref) else ""
    except (TypeError, ValueError):
        return ""


def runtime_binding_identity(
    *, service: str, supabase_url: str | None = None,
    expected_project_ref: str | None = None, environment: str | None = None,
    storage_read_status: str = "NOT_PERFORMED",
) -> dict[str, Any]:
    """Return a sanitized receipt; raw refs, URLs and credentials never escape."""
    url = supabase_url if supabase_url is not None else os.getenv("SUPABASE_URL", "")
    expected = str(expected_project_ref if expected_project_ref is not None
                   else os.getenv(EXPECTED_PROJECT_REF_ENV, "")).strip().lower()
    observed = project_ref_from_supabase_url(url)
    env = str(environment if environment is not None
               else os.getenv(ENVIRONMENT_ENV, "")).strip().lower()
    read_status = _safe_read_status(storage_read_status)
    blockers: list[str] = []

    if env != "production":
        status = STATUS_NON_PRODUCTION
        blockers.append(STATUS_NON_PRODUCTION)
    elif not observed:
        status = STATUS_UNREADABLE
        blockers.append("RUNTIME_SUPABASE_BINDING_UNREADABLE")
    elif not expected:
        status = STATUS_EXPECTED_UNSET
        blockers.append(STATUS_EXPECTED_UNSET)
    elif not _PROJECT_REF_RE.fullmatch(expected) or expected != CANONICAL_APPLICATION_DATABASE_PROJECT_REF:
        status = STATUS_EXPECTED_MISMATCH
        blockers.append(STATUS_EXPECTED_MISMATCH)
    elif observed != CANONICAL_APPLICATION_DATABASE_PROJECT_REF:
        status = STATUS_OBSERVED_MISMATCH
        blockers.append(STATUS_OBSERVED_MISMATCH)
    elif observed != expected:
        status = STATUS_MISMATCH
        blockers.append(STATUS_MISMATCH)
    elif read_status != "READABLE":
        status = STATUS_SCHEMA_UNREADABLE
        blockers.append(STATUS_SCHEMA_UNREADABLE)
    else:
        status = STATUS_VERIFIED

    return {
        "schema_version": SCHEMA_VERSION,
        "service": _safe_service(service),
        "environment": env if env in {"production", "staging", "preview", "development", "test"} else "UNSPECIFIED",
        "status": status,
        "blockers": blockers,
        "observed_project_ref_digest": _digest(observed),
        "expected_project_ref_digest": _digest(expected),
        "observed_project_is_validation": observed == CANONICAL_APPLICATION_DATABASE_PROJECT_REF if observed else None,
        "legacy_project_display_name": CANONICAL_APPLICATION_DATABASE_PROJECT_NAME,
        "storage_read_status": read_status,
        "production_persistence_verified": False,
        "persistence_verification_note": "A bounded read proves schema reachability only; governed write/read acceptance requires a separate immutable receipt.",
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def _read_probe(client: Any) -> str:
    """One bounded governed read; discard data and never publish exception text."""
    try:
        client.table("wow_predictions").select("prediction_id").limit(1).execute()
    except Exception as exc:  # noqa: BLE001
        return "UNAVAILABLE:" + type(exc).__name__
    return "READABLE"


def log_runtime_binding_identity(
    *, service: str, supabase_url: str | None = None,
    expected_project_ref: str | None = None, environment: str | None = None,
    db_client_fn: Callable[[], Any] | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Emit a sanitized service receipt, including a bounded read when provided."""
    read_status = "NOT_PERFORMED"
    if db_client_fn is not None:
        try:
            read_status = _read_probe(db_client_fn())
        except Exception as exc:  # noqa: BLE001
            read_status = "UNAVAILABLE:" + type(exc).__name__
    receipt = runtime_binding_identity(
        service=service, supabase_url=supabase_url,
        expected_project_ref=expected_project_ref, environment=environment,
        storage_read_status=read_status,
    )
    (logger or LOGGER).warning(
        "WOW_RUNTIME_BINDING_IDENTITY service=%s environment=%s status=%s "
        "observed_digest=%s expected_digest=%s legacy_validation_label=%s "
        "blockers=%s storage_read_status=%s production_persistence_verified=false can_execute=false",
        receipt["service"], receipt["environment"], receipt["status"],
        receipt["observed_project_ref_digest"] or "NONE",
        receipt["expected_project_ref_digest"] or "NONE",
        receipt["observed_project_is_validation"],
        ",".join(receipt["blockers"]) or "NONE", receipt["storage_read_status"],
    )
    return receipt


def install_runtime_binding_identity_route(
    app: Any, *, auth_dependency: Any, service: str,
    db_client_fn: Callable[[], Any] | None = None,
) -> None:
    """Expose one authenticated read-only identity endpoint on the real API app."""
    path = "/internal/runtime-binding-identity"
    if any(getattr(route, "path", None) == path for route in app.router.routes):
        return

    @app.get(path, dependencies=[auth_dependency], operation_id="getWowRuntimeBindingIdentity")
    def get_runtime_binding_identity() -> dict[str, Any]:
        read_status = "NOT_PERFORMED"
        if db_client_fn is not None:
            try:
                read_status = _read_probe(db_client_fn())
            except Exception as exc:  # noqa: BLE001
                read_status = "UNAVAILABLE:" + type(exc).__name__
        return runtime_binding_identity(service=service, storage_read_status=read_status)


__all__ = [
    "EXPECTED_PROJECT_REF_ENV", "SCHEMA_VERSION", "STATUS_EXPECTED_IS_VALIDATION",
    "STATUS_EXPECTED_MISMATCH", "STATUS_EXPECTED_UNSET", "STATUS_MISMATCH",
    "STATUS_NON_PRODUCTION", "STATUS_OBSERVED_MISMATCH", "STATUS_SCHEMA_UNREADABLE",
    "STATUS_UNREADABLE", "STATUS_VALIDATION", "STATUS_VERIFIED",
    "VALIDATION_DATABASE_PROJECT_REF", "install_runtime_binding_identity_route",
    "log_runtime_binding_identity", "project_ref_from_supabase_url",
    "runtime_binding_identity",
]
