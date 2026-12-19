"""Runtime database binding identity: fail-closed, sanitized, web/worker comparable."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from v17.runtime_binding_identity import (
    EXPECTED_PROJECT_REF_ENV,
    STATUS_EXPECTED_IS_VALIDATION,
    STATUS_EXPECTED_UNSET,
    STATUS_MISMATCH,
    STATUS_UNREADABLE,
    STATUS_VALIDATION,
    STATUS_VERIFIED,
    VALIDATION_DATABASE_PROJECT_REF,
    install_runtime_binding_identity_route,
    log_runtime_binding_identity,
    runtime_binding_identity,
)

PRODUCTION_REF = "abcdefghijklmnopqrst"
PRODUCTION_URL = f"https://{PRODUCTION_REF}.supabase.co"
VALIDATION_URL = f"https://{VALIDATION_DATABASE_PROJECT_REF}.supabase.co"


def _receipt(url: str, expected: str | None, *, service: str = "web") -> dict:
    return runtime_binding_identity(
        service=service, supabase_url=url, expected_project_ref=expected,
        environment="production",
    )


def test_validation_identity_is_owned_canonically_not_aliased_to_release(monkeypatch):
    """Pointing release admission at production must not invert this verdict."""
    from v17 import database_project_identity as neutral
    from v17 import production_release_admission as release
    from v17 import runtime_binding_identity as identity

    assert identity.VALIDATION_DATABASE_PROJECT_REF == neutral.VALIDATION_DATABASE_PROJECT_REF
    assert release.COMMITTED_APPLICATION_DATABASE_PROJECT_REF == neutral.VALIDATION_DATABASE_PROJECT_REF
    monkeypatch.setattr(release, "COMMITTED_APPLICATION_DATABASE_PROJECT_REF", PRODUCTION_REF)
    receipt = _receipt(VALIDATION_URL, PRODUCTION_REF)
    assert receipt["status"] == STATUS_VALIDATION
    assert receipt["observed_project_is_validation"] is True


def test_validation_binding_is_never_production_identity():
    receipt = _receipt(VALIDATION_URL, PRODUCTION_REF)
    assert receipt["status"] == STATUS_VALIDATION
    assert "APPLICATION_DATABASE_BOUND_TO_VALIDATION_PROJECT" in receipt["blockers"]
    assert receipt["observed_project_is_validation"] is True
    assert receipt["production_persistence_verified"] is False
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert receipt["observed_project_ref_digest"] != receipt["expected_project_ref_digest"]


def test_missing_expected_binding_is_unproven_not_verified():
    receipt = _receipt(PRODUCTION_URL, None)
    assert receipt["status"] == STATUS_EXPECTED_UNSET
    assert "PRODUCTION_EXPECTED_BINDING_UNSET" in receipt["blockers"]
    assert receipt["production_persistence_verified"] is False


def test_validation_binding_is_reported_even_without_an_expected_ref():
    receipt = _receipt(VALIDATION_URL, None)
    assert receipt["status"] == STATUS_VALIDATION
    assert receipt["observed_project_is_validation"] is True
    assert "APPLICATION_DATABASE_BOUND_TO_VALIDATION_PROJECT" in receipt["blockers"]
    assert "PRODUCTION_EXPECTED_BINDING_UNSET" in receipt["blockers"]


def test_validation_cannot_be_declared_as_the_expected_production_binding():
    receipt = _receipt(VALIDATION_URL, VALIDATION_DATABASE_PROJECT_REF)
    assert receipt["status"] == STATUS_EXPECTED_IS_VALIDATION
    assert "PRODUCTION_EXPECTED_BINDING_IS_VALIDATION_PROJECT" in receipt["blockers"]


def test_matching_production_binding_is_verified_but_not_persistence():
    receipt = _receipt(PRODUCTION_URL, PRODUCTION_REF)
    assert receipt["status"] == STATUS_VERIFIED
    assert receipt["blockers"] == []
    assert receipt["observed_project_ref_digest"] == receipt["expected_project_ref_digest"]
    # A read-only binding attestation is not a governed write/read receipt.
    assert receipt["production_persistence_verified"] is False


def test_matching_database_does_not_verify_nonproduction_runtime():
    for env in ("", "staging", "preview", "prod"):
        receipt = runtime_binding_identity(
            service="web",
            supabase_url=PRODUCTION_URL,
            expected_project_ref=PRODUCTION_REF,
            environment=env,
            storage_read_status="READABLE",
        )
        assert receipt["status"] == "RUNTIME_ENVIRONMENT_NOT_PRODUCTION"
        assert "RUNTIME_ENVIRONMENT_NOT_PRODUCTION" in receipt["blockers"]
        assert receipt["production_persistence_verified"] is False
        assert receipt["can_execute"] is False


def test_mismatch_and_unreadable_bindings_fail_closed():
    mismatch = _receipt(PRODUCTION_URL, "zyxwvutsrqponmlkjihg")
    unreadable = _receipt("", PRODUCTION_REF)
    assert mismatch["status"] == STATUS_MISMATCH
    assert "RUNTIME_BINDING_PROJECT_MISMATCH" in mismatch["blockers"]
    assert unreadable["status"] == STATUS_UNREADABLE
    assert "RUNTIME_SUPABASE_BINDING_UNREADABLE" in unreadable["blockers"]


def test_receipt_never_contains_a_connection_string_or_raw_project_ref():
    for receipt in (
        _receipt(VALIDATION_URL, PRODUCTION_REF),
        _receipt(PRODUCTION_URL, PRODUCTION_REF),
    ):
        encoded = json.dumps(receipt, sort_keys=True)
        assert VALIDATION_DATABASE_PROJECT_REF not in encoded
        assert PRODUCTION_REF not in encoded
        assert "supabase.co" not in encoded
        assert "SUPABASE_URL" not in encoded


def test_log_line_is_comparable_across_services_and_carries_no_url(caplog):
    logger = logging.getLogger("wow.test.runtime_binding_identity")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        receipt = log_runtime_binding_identity(
            service="wow-agent-worker",
            supabase_url=VALIDATION_URL,
            expected_project_ref=PRODUCTION_REF,
            logger=logger,
        )
    line = caplog.text
    assert "WOW_RUNTIME_BINDING_IDENTITY" in line
    assert "service=wow-agent-worker" in line
    assert f"status={STATUS_VALIDATION}" in line
    assert receipt["observed_project_ref_digest"] in line
    assert VALIDATION_DATABASE_PROJECT_REF not in line
    assert "supabase.co" not in line


def test_authenticated_route_returns_receipt_and_rejects_anonymous(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", VALIDATION_URL)
    monkeypatch.setenv(EXPECTED_PROJECT_REF_ENV, PRODUCTION_REF)

    def require_key(x_wow_action_key: str | None = Header(default=None)) -> None:
        if x_wow_action_key != "test-key":
            raise HTTPException(status_code=401, detail={"code": "UNAUTHORIZED"})

    app = FastAPI()
    auth = Depends(require_key)
    install_runtime_binding_identity_route(
        app, auth_dependency=auth, service="wow-governed-probability-engine",
    )
    install_runtime_binding_identity_route(
        app, auth_dependency=auth, service="duplicate",
    )
    paths = [route.path for route in app.router.routes]
    assert paths.count("/internal/runtime-binding-identity") == 1

    client = TestClient(app)
    assert client.get("/internal/runtime-binding-identity").status_code == 401
    response = client.get(
        "/internal/runtime-binding-identity",
        headers={"X-WOW-Action-Key": "test-key"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == STATUS_VALIDATION
    assert payload["production_persistence_verified"] is False
    assert payload["can_execute"] is False
    assert VALIDATION_DATABASE_PROJECT_REF not in response.text


def test_route_read_probe_uses_the_canonical_prediction_ledger_column(monkeypatch):
    """A wrong column silently turned every production read probe into UNAVAILABLE."""
    monkeypatch.setenv("SUPABASE_URL", PRODUCTION_URL)
    monkeypatch.setenv(EXPECTED_PROJECT_REF_ENV, PRODUCTION_REF)
    monkeypatch.setenv("WOW_ENVIRONMENT", "production")
    calls: list[tuple[str, object]] = []

    class FakeQuery:
        def table(self, name: str) -> "FakeQuery":
            calls.append(("table", name))
            return self

        def select(self, columns: str) -> "FakeQuery":
            calls.append(("select", columns))
            return self

        def limit(self, count: int) -> "FakeQuery":
            calls.append(("limit", count))
            return self

        def execute(self) -> object:
            return type("Result", (), {"data": []})()

    app = FastAPI()
    install_runtime_binding_identity_route(
        app,
        auth_dependency=Depends(lambda: None),
        service="web",
        db_client_fn=FakeQuery,
    )
    payload = TestClient(app).get("/internal/runtime-binding-identity").json()
    assert payload["storage_read_status"] == "READABLE"
    assert ("table", "wow_predictions") in calls
    assert ("select", "prediction_id") in calls
    assert payload["status"] == STATUS_VERIFIED


def test_storage_read_probe_result_cannot_upgrade_identity():
    receipt = runtime_binding_identity(
        service="web",
        supabase_url=VALIDATION_URL,
        expected_project_ref=PRODUCTION_REF,
        storage_read_status="READABLE",
    )
    assert receipt["storage_read_status"] == "READABLE"
    assert receipt["status"] == STATUS_VALIDATION
    assert receipt["production_persistence_verified"] is False


def test_production_entrypoint_mounts_the_identity_route():
    """Import the real entrypoint in a clean process.

    An in-process import is order-dependent: another test can leave the `v17/`
    directory on `sys.path`, where a same-named module shadows the root ingress
    module. The subprocess exercises the actual deployment import path.
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import api_ncaaf_acceptance as entrypoint;"
        "print('/internal/runtime-binding-identity' in "
        "{getattr(route, 'path', None) for route in entrypoint.app.router.routes})"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env={**os.environ, "PYTHONPATH": ""},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"
