"""Fail-closed runtime database binding identity for the web and worker services.

Git source, green CI, a mounted route, or a healthy process does not prove which
Supabase project a service is actually bound to. The reported V17 P0 defect is
exactly that gap: the worker was observed writing to ``wow-engine-validation``
while no production persistence identity had been established.

This module derives one sanitized receipt from the configured ``SUPABASE_URL``.
The observed and expected project refs are published only as SHA-256 digests so
a log line can be compared across services without printing a credential-bearing
connection string. A receipt says ``PRODUCTION_IDENTITY_VERIFIED`` only when the
runtime is explicitly configured for production, the owner has declared an
expected production project ref, that ref is not the known
validation project, and the observed binding matches it.

It never connects to Supabase, writes a row, scores a sport, certifies a model,
or authorizes a deployment. ``production_persistence_verified`` stays false: a
read-only binding attestation is not a governed write/read acceptance receipt.
``can_execute`` is always false.
"""
from __future__ import annotations

import hashlib
import logging
import os
from typing import Any

from v17.database_project_identity import (
    VALIDATION_DATABASE_PROJECT_NAME,
    VALIDATION_DATABASE_PROJECT_REF,
)
from v17.production_release_admission import project_ref_from_supabase_url

TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "wow.v17.runtime_binding_identity.v1"

EXPECTED_PROJECT_REF_ENV = "WOW_EXPECTED_APPLICATION_DATABASE_PROJECT_REF"
ENVIRONMENT_ENV = "WOW_ENVIRONMENT"

STATUS_VERIFIED = "PRODUCTION_IDENTITY_VERIFIED"
STATUS_EXPECTED_UNSET = "PRODUCTION_EXPECTED_BINDING_UNSET"
STATUS_EXPECTED_IS_VALIDATION = "PRODUCTION_EXPECTED_BINDING_IS_VALIDATION"
STATUS_VALIDATION = "RUNTIME_BOUND_TO_VALIDATION_PROJECT"
STATUS_MISMATCH = "RUNTIME_BINDING_MISMATCH"
STATUS_UNREADABLE = "RUNTIME_BINDING_UNREADABLE"
STATUS_NON_PRODUCTION = "RUNTIME_ENVIRONMENT_NOT_PRODUCTION"

LOGGER = logging.getLogger("wow.v17.runtime_binding_identity")


def _digest(project_ref: str) -> str:
    """Stable, non-secret comparison key for a Supabase project ref."""
    if not project_ref:
        return ""
    return hashlib.sha256(project_ref.encode("utf-8")).hexdigest()[:16]


def _text(value: Any) -> str:
    return str(value or "").strip()


def runtime_binding_identity(
    *,
    service: str,
    supabase_url: str | None = None,
    expected_project_ref: str | None = None,
    environment: str | None = None,
    storage_read_status: str = "NOT_PERFORMED",
) -> dict[str, Any]:
    """Return one fail-closed binding receipt; never expose a connection string.

    ``storage_read_status`` is supplied by the caller from an already-authorized
    client. It proves the binding can reach its governed schema; it does not
    prove persistence, and cannot upgrade the status on its own.
    """
    url = _text(supabase_url if supabase_url is not None else os.getenv("SUPABASE_URL"))
    expected = _text(
        expected_project_ref
        if expected_project_ref is not None
        else os.getenv(EXPECTED_PROJECT_REF_ENV)
    ).lower()
    observed = project_ref_from_supabase_url(url)
    env = _text(environment if environment is not None else os.getenv(ENVIRONMENT_ENV))

    blockers: list[str] = []
    if not observed:
        status = STATUS_UNREADABLE
        blockers.append("RUNTIME_SUPABASE_BINDING_UNREADABLE")
    elif expected == VALIDATION_DATABASE_PROJECT_REF:
        status = STATUS_EXPECTED_IS_VALIDATION
        blockers.append("PRODUCTION_EXPECTED_BINDING_IS_VALIDATION_PROJECT")
    elif observed == VALIDATION_DATABASE_PROJECT_REF:
        # Report the observed validation binding even when no production ref is
        # declared yet: that is the current production defect, not merely an
        # unset configuration.
        status = STATUS_VALIDATION
        blockers.append("APPLICATION_DATABASE_BOUND_TO_VALIDATION_PROJECT")
        if not expected:
            blockers.append("PRODUCTION_EXPECTED_BINDING_UNSET")
    elif not expected:
        status = STATUS_EXPECTED_UNSET
        blockers.append("PRODUCTION_EXPECTED_BINDING_UNSET")
    elif observed != expected:
        status = STATUS_MISMATCH
        blockers.append("RUNTIME_BINDING_PROJECT_MISMATCH")
    elif env.lower() != "production":
        status = STATUS_NON_PRODUCTION
        blockers.append(STATUS_NON_PRODUCTION)
    else:
        status = STATUS_VERIFIED

    return {
        "schema_version": SCHEMA_VERSION,
        "service": _text(service) or "UNNAMED_SERVICE",
        "environment": env,
        "status": status,
        "blockers": blockers,
        "observed_project_ref_digest": _digest(observed),
        "expected_project_ref_digest": _digest(expected),
        "observed_project_is_validation": (
            observed == VALIDATION_DATABASE_PROJECT_REF if observed else None
        ),
        "configured_validation_project_name": VALIDATION_DATABASE_PROJECT_NAME,
        "storage_read_status": _text(storage_read_status) or "NOT_PERFORMED",
        "production_persistence_verified": False,
        "persistence_verification_note": (
            "A read-only binding attestation cannot prove persistence. "
            "A governed write/read acceptance receipt must be produced separately."
        ),
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def log_runtime_binding_identity(
    *,
    service: str,
    supabase_url: str | None = None,
    expected_project_ref: str | None = None,
    environment: str | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Emit one structured, non-secret identity line and return its receipt."""
    receipt = runtime_binding_identity(
        service=service,
        supabase_url=supabase_url,
        expected_project_ref=expected_project_ref,
        environment=environment,
    )
    (logger or LOGGER).warning(
        "WOW_RUNTIME_BINDING_IDENTITY service=%s environment=%s status=%s "
        "observed_digest=%s expected_digest=%s validation=%s blockers=%s "
        "storage_read_status=%s production_persistence_verified=false can_execute=false",
        receipt["service"],
        receipt["environment"],
        receipt["status"],
        receipt["observed_project_ref_digest"] or "NONE",
        receipt["expected_project_ref_digest"] or "NONE",
        receipt["observed_project_is_validation"],
        ",".join(receipt["blockers"]) or "NONE",
        receipt["storage_read_status"],
    )
    return receipt


def _read_probe(client: Any, table: str = "wow_predictions") -> str:
    """One bounded governed read; never returns row data or an exception message."""
    try:
        client.table(table).select("prediction_id").limit(1).execute()
    except Exception as exc:  # noqa: BLE001 - only the exception type is published
        return "UNAVAILABLE:" + type(exc).__name__
    return "READABLE"


def install_runtime_binding_identity_route(
    app: Any,
    *,
    auth_dependency: Any,
    service: str,
    db_client_fn: Any | None = None,
) -> None:
    """Expose the attestation on the exact production entrypoint.

    The route is authenticated: a project-ref digest is not a credential, but an
    unauthenticated binding inventory is unnecessary reconnaissance.
    """
    path = "/internal/runtime-binding-identity"
    if any(getattr(route, "path", None) == path for route in app.router.routes):
        return

    @app.get(
        path,
        dependencies=[auth_dependency],
        operation_id="getWowRuntimeBindingIdentity",
    )
    def get_runtime_binding_identity() -> dict[str, Any]:
        read_status = "NOT_PERFORMED"
        if db_client_fn is not None:
            try:
                read_status = _read_probe(db_client_fn())
            except Exception as exc:  # noqa: BLE001 - client/probe errors are not identity
                read_status = "UNAVAILABLE:" + type(exc).__name__
        return runtime_binding_identity(
            service=service,
            storage_read_status=read_status,
        )


__all__ = [
    "EXPECTED_PROJECT_REF_ENV",
    "SCHEMA_VERSION",
    "STATUS_EXPECTED_IS_VALIDATION",
    "STATUS_EXPECTED_UNSET",
    "STATUS_MISMATCH",
    "STATUS_UNREADABLE",
    "STATUS_NON_PRODUCTION",
    "STATUS_VALIDATION",
    "STATUS_VERIFIED",
    "VALIDATION_DATABASE_PROJECT_REF",
    "install_runtime_binding_identity_route",
    "log_runtime_binding_identity",
    "runtime_binding_identity",
]
