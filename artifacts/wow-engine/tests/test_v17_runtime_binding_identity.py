"""Runtime database identity: owner designation, read proof, authentication and redaction."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from v17.database_project_identity import CANONICAL_APPLICATION_DATABASE_PROJECT_REF
from v17.runtime_binding_identity import (
    EXPECTED_PROJECT_REF_ENV, STATUS_EXPECTED_MISMATCH, STATUS_EXPECTED_UNSET,
    STATUS_NON_PRODUCTION, STATUS_OBSERVED_MISMATCH, STATUS_SCHEMA_UNREADABLE,
    STATUS_UNREADABLE, STATUS_VERIFIED, install_runtime_binding_identity_route,
    log_runtime_binding_identity, runtime_binding_identity,
)

CANONICAL_REF = CANONICAL_APPLICATION_DATABASE_PROJECT_REF
CANONICAL_URL = f"https://{CANONICAL_REF}.supabase.co"
OTHER_REF = "abcdefghijklmnopqrst"
OTHER_URL = f"https://{OTHER_REF}.supabase.co"


def receipt(url=CANONICAL_URL, expected=CANONICAL_REF, *, env="production", read="READABLE"):
    return runtime_binding_identity(
        service="web", supabase_url=url, expected_project_ref=expected,
        environment=env, storage_read_status=read,
    )


def test_owner_designated_canonical_database_is_production_identity():
    value = receipt()
    assert value["status"] == STATUS_VERIFIED and value["blockers"] == []
    assert value["observed_project_ref_digest"] == value["expected_project_ref_digest"]
    assert value["observed_project_is_validation"] is True  # informational legacy label
    assert value["legacy_project_display_name"] == "wow-engine-validation"
    assert value["production_persistence_verified"] is False
    assert value["can_execute"] is False
    assert value["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_missing_and_wrong_expected_ref_fail_closed(monkeypatch):
    monkeypatch.delenv(EXPECTED_PROJECT_REF_ENV, raising=False)
    assert receipt(expected=None)["status"] == STATUS_EXPECTED_UNSET
    assert receipt(expected=OTHER_REF)["status"] == STATUS_EXPECTED_MISMATCH


def test_wrong_observed_ref_fails_closed():
    assert receipt(url=OTHER_URL)["status"] == STATUS_OBSERVED_MISMATCH


def test_release_admission_keeps_application_identity_separate_from_release_control():
    from v17 import production_release_admission as release

    assert release.COMMITTED_APPLICATION_DATABASE_PROJECT_REF == CANONICAL_REF
    assert release.APPLICATION_DATABASE_PROJECT_NAME == "wow-engine-validation"
    decision = release.database_identity_decision(
        observed_project_ref=CANONICAL_REF,
        sealed_project_ref=CANONICAL_REF,
        database_provider="SUPABASE",
        service_id=release.EXPECTED_RENDER_SERVICE_ID,
    )
    assert decision["application_project_matches"] is True
    assert decision["release_control_schema_certified"] is False
    assert decision["deploy_authorized"] is False
    assert decision["can_execute"] is False


def test_nonproduction_runtime_never_verifies():
    for env in ("", "staging", "preview", "development", "prod"):
        assert receipt(env=env)["status"] == STATUS_NON_PRODUCTION


def test_malformed_or_non_https_supabase_url_is_unreadable():
    for url in ("", "not-a-url", "http://abcdefghijklmnopqrst.supabase.co",
                "https://user:pass@abcdefghijklmnopqrst.supabase.co",
                "https://abcdefghijklmnopqrst.supabase.co.evil.test",
                "https://abcdefghijklmnopqrst.supabase.co:8443"):
        assert receipt(url=url)["status"] == STATUS_UNREADABLE


def test_unreadable_or_unperformed_schema_read_never_verifies():
    for read in ("NOT_PERFORMED", "UNAVAILABLE:TimeoutError"):
        value = receipt(read=read)
        assert value["status"] == STATUS_SCHEMA_UNREADABLE
        assert value["production_persistence_verified"] is False


def test_receipt_redacts_raw_refs_urls_and_query_secrets():
    value = receipt(url=CANONICAL_URL + "/?apikey=do-not-leak")
    encoded = json.dumps(value, sort_keys=True)
    for forbidden in (CANONICAL_REF, OTHER_REF, "supabase.co", "apikey", "do-not-leak"):
        assert forbidden not in encoded


def test_startup_log_performs_bounded_read_and_redacts(caplog):
    class Query:
        def table(self, name):
            assert name == "wow_predictions"
            return self
        def select(self, columns):
            assert columns == "prediction_id"
            return self
        def limit(self, count):
            assert count == 1
            return self
        def execute(self):
            return type("Result", (), {"data": []})()

    logger = logging.getLogger("wow.test.runtime_binding_identity")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        value = log_runtime_binding_identity(
            service="wow-agent-worker", supabase_url=CANONICAL_URL,
            expected_project_ref=CANONICAL_REF, environment="production",
            db_client_fn=Query, logger=logger,
        )
    assert value["status"] == STATUS_VERIFIED
    assert value["storage_read_status"] == "READABLE"
    assert "WOW_RUNTIME_BINDING_IDENTITY" in caplog.text
    assert value["observed_project_ref_digest"] in caplog.text
    assert CANONICAL_REF not in caplog.text and "supabase.co" not in caplog.text


def test_authenticated_route_requires_auth_and_reads_governed_schema(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", CANONICAL_URL)
    monkeypatch.setenv(EXPECTED_PROJECT_REF_ENV, CANONICAL_REF)
    monkeypatch.setenv("WOW_ENVIRONMENT", "production")

    def require_key(x_wow_action_key: str | None = Header(default=None)):
        if x_wow_action_key != "test-key":
            raise HTTPException(status_code=401, detail={"code": "UNAUTHORIZED"})

    class Query:
        def table(self, _name): return self
        def select(self, _columns): return self
        def limit(self, _count): return self
        def execute(self): return type("Result", (), {"data": []})()

    app = FastAPI()
    auth = Depends(require_key)
    install_runtime_binding_identity_route(app, auth_dependency=auth, service="web", db_client_fn=Query)
    install_runtime_binding_identity_route(app, auth_dependency=auth, service="duplicate", db_client_fn=Query)
    assert [r.path for r in app.router.routes].count("/internal/runtime-binding-identity") == 1
    client = TestClient(app)
    assert client.get("/internal/runtime-binding-identity").status_code == 401
    response = client.get("/internal/runtime-binding-identity", headers={"X-WOW-Action-Key": "test-key"})
    assert response.status_code == 200
    assert response.json()["status"] == STATUS_VERIFIED
    assert response.json()["storage_read_status"] == "READABLE"
    assert response.json()["production_persistence_verified"] is False
    assert response.json()["can_execute"] is False
    assert CANONICAL_REF not in response.text


def test_route_fails_closed_if_governed_schema_read_fails(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", CANONICAL_URL)
    monkeypatch.setenv(EXPECTED_PROJECT_REF_ENV, CANONICAL_REF)
    monkeypatch.setenv("WOW_ENVIRONMENT", "production")

    class Broken:
        def table(self, _name):
            raise RuntimeError("secret connection details must not escape")

    app = FastAPI()
    install_runtime_binding_identity_route(
        app, auth_dependency=Depends(lambda: None), service="web", db_client_fn=Broken,
    )
    response = TestClient(app).get("/internal/runtime-binding-identity")
    assert response.json()["status"] == STATUS_SCHEMA_UNREADABLE
    assert "secret connection details" not in response.text


def test_real_production_entrypoint_mounts_route():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import api_ncaaf_acceptance as entrypoint;"
            "print('/internal/runtime-binding-identity' in "
            "{getattr(route, 'path', None) for route in entrypoint.app.router.routes})")
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root,
        env={**os.environ, "PYTHONPATH": ""}, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"
