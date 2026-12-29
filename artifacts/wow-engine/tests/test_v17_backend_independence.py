"""WOW-V17-ARCH-001 Package A: backend independence acceptance tests.

These tests are deterministic and use no network, no interactive ChatGPT
session, no interactive OAuth session, and no AI-provider credential. They
cover the backend scoring path, machine authentication boundaries, identical
frozen inputs, typed persistence failure, and durable queue retry/claim
semantics.
"""
from __future__ import annotations

import ast
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

import api_prod_market as market_api
import github_actions_oidc as oidc
import pick_request_runtime as pick_runtime
import pick_request_runtime_core as core
from mcp_acceptance_auth import ACCEPTANCE_MARKER, build_action_auth_dependency
from v17 import pick_request_durable_job_queue as queue
from v17 import pick_request_state_runtime as state
from v17.interactive_pick_parallel import install_interactive_pick_parallel_wrapper

ENGINE_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Shared fake Supabase-style client (select / upsert / update / eq / limit).
# ---------------------------------------------------------------------------
class _Query:
    def __init__(self, db, table):
        self.db = db
        self.table = table
        self.mode = "select"
        self.payload = None
        self.filters = {}

    def select(self, *_args, **_kwargs):
        self.mode = "select"
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def upsert(self, payload, **_kwargs):
        self.mode = "upsert"
        self.payload = payload
        return self

    def update(self, payload):
        self.mode = "update"
        self.payload = dict(payload)
        return self

    def execute(self):
        if self.mode == "upsert" and self.db.fail_table == self.table:
            raise TimeoutError("forced persistence outage")
        rows = self.db.tables.setdefault(self.table, [])
        if self.mode == "select":
            return SimpleNamespace(
                data=[
                    dict(row)
                    for row in rows
                    if all(row.get(key) == value for key, value in self.filters.items())
                ]
            )
        if self.mode == "update":
            matched = [
                row
                for row in rows
                if all(row.get(key) == value for key, value in self.filters.items())
            ]
            for row in matched:
                row.update(self.payload)
            return SimpleNamespace(data=[dict(row) for row in matched])
        payloads = self.payload if isinstance(self.payload, list) else [self.payload]
        for payload in payloads:
            item = dict(payload)
            if self.table == state.RUN_TABLE:
                key_fields = ("run_id",)
            elif self.table == state.ROW_TABLE:
                key_fields = ("run_id", "row_key")
            elif self.table == queue.JOB_TABLE:
                key_fields = ("request_id",)
            else:
                key_fields = ("transition_id",)
            match = next(
                (
                    row
                    for row in rows
                    if all(row.get(field) == item.get(field) for field in key_fields)
                ),
                None,
            )
            if match is None:
                rows.append(item)
            else:
                match.update(item)
        return SimpleNamespace(data=[dict(item) for item in payloads])


class _DB:
    def __init__(self):
        self.tables = {}
        self.fail_table = None

    def table(self, name):
        return _Query(self, name)


def _future_iso() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()


def _row_payload(index: int) -> dict:
    return {
        "row_key": f"board-row-{index}",
        "event_id": f"NFL:20261220:{index}",
        "event_start_time": _future_iso(),
        "sport": "NFL",
        "player": f"Player {index}",
        "stat_type": "RECEIVING_YARDS",
        "line": float(20 + index),
        "direction": "MORE",
        "source_type": "PASTED_BOARD",
        "platform": "PRIZEPICKS",
    }


def _held(row_key: str, code: str = "TEST_HELD") -> dict:
    return {
        "row_key": row_key,
        "terminal_status": "HELD",
        "code": code,
        "model_evaluated": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "detail": {"blocker_code": code},
        "can_execute": False,
    }


def _parallel_state_app(
    *,
    db: _DB,
    base_handler,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    monkeypatch.setenv("WOW_INTERACTIVE_PROP_SCORE_WORKERS", "2")
    app = FastAPI()

    @app.post("/score-pick-request")
    def base_score(batch: core.PickRequestBatch, x_wow_model_identity: str | None = None):
        return base_handler(batch)

    fake_market_api = SimpleNamespace(
        prod=SimpleNamespace(
            base_api=SimpleNamespace(
                _controlling_specialist_provider=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                    RuntimeError("not eligible")
                )
            )
        )
    )
    assert install_interactive_pick_parallel_wrapper(app, market_api=fake_market_api) is True
    assert state.install_pick_request_state_wrapper(app, db_client_fn=lambda: db) is True
    return app


def test_parallel_compact_scoring_preserves_durable_readiness_context(monkeypatch):
    db = _DB()
    seen_context = []

    def base_handler(batch):
        row = batch.rows[0]
        ctx = state.current_context()
        seen_context.append(ctx is not None)
        # Mirrors the installed state hook inside canonical core scoring.
        state.record_inputs_ready(
            row,
            {
                "event_id": row.event_id,
                "sport": row.sport,
                "player": row.player,
                "captured_at": _future_iso(),
                "source_timestamps": {},
            },
        )
        outcome = _held(str(row.row_key))
        state.record_terminal_outcome(outcome)
        return {"rows": [outcome], "can_execute": False}

    app = _parallel_state_app(db=db, base_handler=base_handler, monkeypatch=monkeypatch)
    response = TestClient(app).post(
        "/score-pick-request",
        json={
            "request_id": "parallel-state-context",
            "response_mode": "COMPACT",
            "rows": [_row_payload(1), _row_payload(2)],
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["can_execute"] is False
    assert body["rows_in"] == 2
    assert seen_context == [True, True]

    persisted_rows = {
        item["row_key"]: item for item in db.tables[state.ROW_TABLE]
    }
    transitions = db.tables[state.TRANSITION_TABLE]
    for row_key in ("board-row-1", "board-row-2"):
        record = persisted_rows[row_key]
        assert record["identity_verified_explicit"] is True
        assert record["model_inputs_ready_explicit"] is True
        assert record["stage_seq"] >= state.STAGE_SEQ["MODEL_INPUTS_READY"]
        readiness = [
            item
            for item in transitions
            if item["row_key"] == row_key and item["to_stage"] in state.READINESS_EVIDENCE_STAGES
        ]
        assert len(readiness) == 2
        assert all(item["metadata"]["readiness_evidence_explicit"] is True for item in readiness)
        assert all("synthetic_gap_fill" not in item["metadata"] for item in readiness)


def test_parallel_compact_scoring_preserves_typed_persistence_failure(monkeypatch):
    db = _DB()

    def base_handler(batch):
        row = batch.rows[0]
        db.fail_table = state.ROW_TABLE
        state.record_inputs_ready(
            row,
            {
                "event_id": row.event_id,
                "sport": row.sport,
                "player": row.player,
                "captured_at": _future_iso(),
                "source_timestamps": {},
            },
        )

    app = _parallel_state_app(db=db, base_handler=base_handler, monkeypatch=monkeypatch)
    response = TestClient(app).post(
        "/score-pick-request",
        json={
            "request_id": "parallel-typed-failure",
            "response_mode": "COMPACT",
            "rows": [_row_payload(1), _row_payload(2)],
        },
    )

    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "RECEIPT_SERVICE_UNREACHABLE"
    assert detail["failure_domain"] == "RECEIPT_SERVICE_UNREACHABLE"
    assert detail["operation"] == "ADVANCE_IDENTITY_VERIFIED"
    assert detail["row_key"] in {"board-row-1", "board-row-2"}
    assert detail["probability_publishable"] is False
    assert detail["rank_eligible"] is False
    assert detail["can_execute"] is False


# ---------------------------------------------------------------------------
# Machine authentication independence and boundaries.
# ---------------------------------------------------------------------------
def _machine_auth_app(monkeypatch):
    monkeypatch.setenv("WOW_ACTION_API_KEY", "action-key")
    monkeypatch.setenv("WOW_MCP_ACCEPTANCE_AUTH_ENABLED", "1")
    monkeypatch.setenv("WOW_MCP_ACCEPTANCE_API_KEY", "acceptance-key")

    def primary(authorization: str | None = None) -> None:
        configured = os.environ.get("WOW_ACTION_API_KEY")
        if configured and authorization == f"Bearer {configured}":
            return
        raise HTTPException(status_code=401, detail="Missing or malformed Authorization header.")

    app = FastAPI()
    machine_auth = oidc.scout_route_auth_dependency(
        Depends(build_action_auth_dependency(primary))
    )

    @app.post("/score-pick-request", dependencies=[machine_auth])
    def score_pick_request():
        return {"ok": True, "probability_objective": "GOVERNED_MODEL_ONLY", "can_execute": False}

    @app.post("/admin/anything", dependencies=[machine_auth])
    def admin_anything():
        return {"ok": True, "can_execute": False}

    return app


@pytest.mark.parametrize(
    "headers,expected_status",
    [
        ({}, 401),
        ({"Authorization": "Bearer expired-user-jwt", "Cookie": "session=expired"}, 401),
        ({"Authorization": "Bearer wrong-action-key"}, 401),
        ({"Authorization": "Bearer acceptance-key"}, 403),
        ({"Authorization": "Bearer wrong-acceptance-key", "X-WOW-MCP-Acceptance": ACCEPTANCE_MARKER}, 401),
        (
            {
                "Authorization": "Bearer action-key",
                "Cookie": "session=expired-interactive-oauth",
                "X-User-Session": "expired",
            },
            200,
        ),
        (
            {
                "Authorization": "Bearer acceptance-key",
                "X-WOW-MCP-Acceptance": ACCEPTANCE_MARKER,
                "Cookie": "session=expired-interactive-oauth",
            },
            200,
        ),
    ],
)
def test_machine_credentials_do_not_depend_on_interactive_session(monkeypatch, headers, expected_status):
    client = TestClient(_machine_auth_app(monkeypatch))
    response = client.post("/score-pick-request", headers=headers)
    assert response.status_code == expected_status
    if expected_status == 200:
        assert response.json()["can_execute"] is False


def test_oidc_valid_invalid_and_expired_machine_credentials_fail_closed(monkeypatch):
    client = TestClient(_machine_auth_app(monkeypatch))
    calls = {"token": None}

    def valid_verify(token):
        calls["token"] = token
        return {"repository": oidc.REPOSITORY}

    monkeypatch.setattr(oidc, "verify_github_actions_oidc", valid_verify)
    ok = client.post(
        "/score-pick-request",
        headers={"Authorization": "Bearer github-oidc-token"},
    )
    assert ok.status_code == 200
    assert calls["token"] == "github-oidc-token"

    def expired_verify(_token):
        raise oidc.GitHubOIDCValidationError("GITHUB_OIDC_SIGNATURE_OR_STANDARD_CLAIMS_INVALID")

    monkeypatch.setattr(oidc, "verify_github_actions_oidc", expired_verify)
    expired = client.post(
        "/score-pick-request",
        headers={"Authorization": "Bearer expired-github-oidc-token"},
    )
    assert expired.status_code == 401
    assert expired.json()["detail"] == "Missing or malformed Authorization header."

    # The scoped acceptance credential never widens to a non-allowlisted path.
    denied = client.post(
        "/admin/anything",
        headers={
            "Authorization": "Bearer acceptance-key",
            "X-WOW-MCP-Acceptance": ACCEPTANCE_MARKER,
        },
    )
    assert denied.status_code == 403


# ---------------------------------------------------------------------------
# Frozen-input client interop (GPT Action / MCP / OIDC -> same canonical API).
# ---------------------------------------------------------------------------
def _frozen_evidence() -> dict:
    now = datetime.now(timezone.utc)
    return {
        "captured_at": now.isoformat(),
        "game_log": list(range(1, 11)),
        "box_score_log": [{"minutes": 30 + i, "stat": i, "outs": 15 + i} for i in range(10)],
        "role_status": {
            "status": "ACTIVE",
            "role": "STARTER",
            "identity_binding_status": "PASS",
            "canonical_event_id": "MLB:TEST:interop",
            "verified_canonical_event_id": "MLB:TEST:interop",
            "availability": {
                "status": "AVAILABLE",
                "designation": None,
                "source": "TEST_OFFICIAL_INJURY_REPORT",
                "captured_at": now.isoformat(),
                "evidence_status": "RETRIEVED",
                "fresh": True,
                "athlete_id": "test-athlete",
                "event_id": "MLB:TEST:interop",
                "team": "TEST",
            },
        },
        "role_timestamp": now.isoformat(),
        "opportunity_ledger": {"status": "PASS", "minutes_projection": 34},
        "source_timestamps": {
            "official_box_scores": now.isoformat(),
            "official_role_status": now.isoformat(),
        },
        "evidence_version": "PROP_EVIDENCE_V1",
        "rate_provenance": "OFFICIAL_BOX_SCORE_L10_V1",
    }


def _frozen_row() -> dict:
    return {
        "row_key": "interop-row",
        "event_id": "MLB:TEST:interop",
        "event_start_time": _future_iso(),
        "sport": "MLB",
        "player": "Test Pitcher",
        "stat_type": "Ks",
        "line": 5.5,
        "direction": "MORE",
        "source_type": "NORMALIZED",
        "evidence": _frozen_evidence(),
    }


@pytest.fixture()
def frozen_scoring_app(monkeypatch):
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "CLAUDE_API_KEY",
        "LITELLM_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WOW_ACTION_API_KEY", "action-key")
    monkeypatch.setenv("WOW_MCP_ACCEPTANCE_AUTH_ENABLED", "1")
    monkeypatch.setenv("WOW_MCP_ACCEPTANCE_API_KEY", "acceptance-key")

    persisted = []

    class _Mutation:
        def __init__(self, payload):
            self.payload = payload

        def execute(self):
            persisted.append(self.payload)
            return SimpleNamespace(data=[self.payload])

    class _SnapshotTable:
        def upsert(self, payload, on_conflict=None):
            assert on_conflict == "source_snapshot_id"
            return _Mutation(payload)

    class _SnapshotClient:
        def table(self, name):
            assert name == "wow_prop_evidence_snapshots"
            return _SnapshotTable()

    monkeypatch.setattr(
        market_api.prod.base_api,
        "_controlling_specialist_provider",
        lambda sport, stat: {
            "sport": sport,
            "canonical_prop_type": stat,
            "controlling_specialist": "wow.test-specialist",
        },
    )
    monkeypatch.setattr(
        market_api.prod,
        "_runtime_capability",
        lambda key: {"capability_status": "AVAILABLE", "evidence": {}, "can_execute": False},
    )
    monkeypatch.setattr(
        market_api,
        "_prop_route_artifact",
        lambda sport, stat: {
            "ok": True,
            "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY",
            "specialist_version": "wow.test-specialist@1",
            "can_execute": False,
        },
    )
    monkeypatch.setattr(market_api.prod, "get_client", lambda: _SnapshotClient())

    def score(req, x_wow_model_identity=None):
        return {
            "ok": True,
            "prediction": {
                "prediction_id": "00000000-0000-0000-0000-000000000001",
                "calibrated_probability": 0.63,
                "calibrated_probability_lower_bound": 0.56,
                "calibration_status": "PRECALIBRATION_SHRINKAGE",
            },
            "model_evidence": {
                "model_family": "TEST_MODEL_FAMILY",
                "specialist_version": "wow.test-specialist@1",
                "raw_model_probability": 0.65,
                "calibration_status": "PRECALIBRATION_SHRINKAGE",
                "calibrated_probability": 0.63,
                "calibrated_probability_lower_bound": 0.56,
            },
            "probability_qualification": {
                "terminal_label": "MODEL_QUALIFIED_HOLD",
                "confidence_tier": "STANDARD",
                "rank_eligible": True,
                "model_supported": True,
                "downstream_money_evaluation_allowed": False,
                "blockers": ["MARKET_DATA_UNAVAILABLE", "PAYOUT_UNRESOLVED"],
            },
            "probability_publishable": True,
            "can_execute": False,
        }

    monkeypatch.setattr(market_api, "score_prop", score)

    def primary(authorization: str | None = None) -> None:
        configured = os.environ.get("WOW_ACTION_API_KEY")
        if configured and authorization == f"Bearer {configured}":
            return
        raise HTTPException(status_code=401, detail="Missing or malformed Authorization header.")

    app = FastAPI()
    pick_runtime.install_pick_request_routes(
        app,
        market_api=market_api,
        auth_dependency=Depends(build_action_auth_dependency(primary)),
    )
    monkeypatch.setattr(
        oidc,
        "verify_github_actions_oidc",
        lambda token: {"repository": oidc.REPOSITORY, "token": token},
    )
    return app


def test_identical_frozen_inputs_return_identical_results_across_machine_clients(
    frozen_scoring_app, monkeypatch
):
    client = TestClient(frozen_scoring_app)
    payload = {"request_id": "frozen-interop", "response_mode": "FULL", "rows": [_frozen_row()]}
    credential_sets = {
        "gpt_action": {"Authorization": "Bearer action-key"},
        "mcp_acceptance": {
            "Authorization": "Bearer acceptance-key",
            "X-WOW-MCP-Acceptance": ACCEPTANCE_MARKER,
        },
        "github_oidc": {"Authorization": "Bearer github-oidc-token"},
    }
    bodies = {}
    for client_name, headers in credential_sets.items():
        response = client.post("/score-pick-request", headers=headers, json=payload)
        assert response.status_code == 200, (client_name, response.text)
        body = response.json()
        assert body["can_execute"] is False
        assert body["rows_completed"] == 1
        assert body["rows"][0]["result"]["prediction"]["calibrated_probability"] == 0.63
        assert (
            body["rows"][0]["result"]["prediction"]["calibrated_probability_lower_bound"]
            == 0.56
        )
        bodies[client_name] = body

    assert bodies["gpt_action"] == bodies["mcp_acceptance"] == bodies["github_oidc"]

    monkeypatch.setattr(
        oidc,
        "verify_github_actions_oidc",
        lambda _token: (_ for _ in ()).throw(
            oidc.GitHubOIDCValidationError(
                "GITHUB_OIDC_SIGNATURE_OR_STANDARD_CLAIMS_INVALID"
            )
        ),
    )
    unauthorized = client.post(
        "/score-pick-request",
        headers={"Authorization": "Bearer expired-user-jwt", "Cookie": "session=expired"},
        json=payload,
    )
    assert unauthorized.status_code == 401


def test_missing_or_uncertified_fitted_artifact_holds_without_probability(
    frozen_scoring_app, monkeypatch
):
    monkeypatch.setattr(
        market_api,
        "_prop_route_artifact",
        lambda _sport, _stat: {
            "ok": False,
            "code": "PROP_CERTIFICATION_NOT_ACTIVE",
            "can_execute": False,
        },
    )
    client = TestClient(frozen_scoring_app)
    response = client.post(
        "/score-pick-request",
        headers={"Authorization": "Bearer action-key"},
        json={"request_id": "missing-artifact", "response_mode": "FULL", "rows": [_frozen_row()]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rows_in"] == 1
    assert body["rows_completed"] == 0
    assert body["rows_held"] == 1
    row = body["rows"][0]
    assert row["code"] == "MODEL_UNAVAILABLE"
    assert row["detail"]["blocker_code"] == "PROP_CERTIFICATION_NOT_ACTIVE"
    assert "result" not in row
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False


def test_stale_input_is_rejected_before_scoring_without_probability(frozen_scoring_app):
    stale_row = _frozen_row()
    stale_row["event_start_time"] = (
        datetime.now(timezone.utc) - timedelta(days=2)
    ).isoformat()
    client = TestClient(frozen_scoring_app)
    response = client.post(
        "/score-pick-request",
        headers={"Authorization": "Bearer action-key"},
        json={"request_id": "stale-input", "response_mode": "FULL", "rows": [stale_row]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rows_in"] == 1
    assert body["rows_completed"] == 0
    assert body["rows_rejected"] == 1
    row = body["rows"][0]
    assert row["code"] == "RUN_INVALID_ACQUISITION_INCOMPLETE"
    assert "EVENT_NOT_PREGAME" in str(row["detail"])
    assert "result" not in row
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False


# ---------------------------------------------------------------------------
# Durable queue bounded retries, lease claim, and restart recovery contract.
# ---------------------------------------------------------------------------
def test_durable_queue_retry_budget_is_bounded_and_leases_are_reclaimable(monkeypatch):
    db = _DB()
    job = {
        "job_id": "job-1",
        "request_id": "durable-retry",
        "status": "RUNNING",
        "consecutive_failures": 0,
        "lease_owner": "worker-1",
        "lease_expires_at": _future_iso(),
    }
    db.tables[queue.JOB_TABLE] = [dict(job)]
    delays = []
    for attempt in range(1, queue.MAX_CONSECUTIVE_FAILURES):
        queue._retry_or_stop(db, job, {"code": "TRANSIENT_FAILURE"})
        stored = db.tables[queue.JOB_TABLE][0]
        job = stored
        assert stored["status"] == "RETRY_WAIT"
        assert stored["consecutive_failures"] == attempt
        assert stored["lease_owner"] is None
        assert stored["lease_expires_at"] is None
        next_attempt = datetime.fromisoformat(stored["next_attempt_at"])
        delays.append((next_attempt - datetime.now(timezone.utc)).total_seconds())
    assert len(delays) == queue.MAX_CONSECUTIVE_FAILURES - 1
    assert delays[0] <= 16 and delays[-1] <= 121

    closed = []
    monkeypatch.setattr(
        queue,
        "_ORIGINAL_CLOSE_RUN",
        lambda _db, request_id, request: closed.append((request_id, request)),
    )
    queue._retry_or_stop(db, job, {"code": "TRANSIENT_FAILURE"})
    stored = db.tables[queue.JOB_TABLE][0]
    assert stored["status"] == "STOPPED"
    assert stored["lease_expires_at"] is None
    assert stored["next_attempt_at"] is None
    assert stored["last_error"]["code"] == "RUN_WORKER_RETRY_BUDGET_EXHAUSTED"
    assert len(closed) == 1
    assert closed[0][0] == "durable-retry"
    assert closed[0][1].closure_reason == "RUN_WORKER_RETRY_BUDGET_EXHAUSTED"

    sql = (
        ENGINE_ROOT / "migrations" / "20260921_pick_request_durable_job_queue.sql"
    ).read_text(encoding="utf-8").lower()
    assert "for update of j skip locked" in sql
    assert "j.status in ('queued','retry_wait','running')" in sql
    assert "j.lease_expires_at <= now()" in sql
    assert "j.next_attempt_at <= now()" in sql


def test_observability_logs_hook_install_failure_and_keeps_fail_open_contract(
    monkeypatch, caplog
):
    import logging

    import v17_observability as observability

    monkeypatch.delenv("SENTRY_DSN", raising=False)

    real_install = observability.install_pick_request_state_hooks

    def fail_hook_install():
        raise RuntimeError("forced hook install failure")

    monkeypatch.setattr(
        observability, "install_pick_request_state_hooks", fail_hook_install
    )
    try:
        with caplog.at_level(logging.ERROR, logger="wow.v17.observability"):
            result = observability.initialize_observability()
    finally:
        real_install()

    assert result == {
        "status": "DISABLED_NOT_CONFIGURED",
        "provider": "SENTRY",
        "can_execute": False,
    }
    records = [
        record for record in caplog.records if record.name == "wow.v17.observability"
    ]
    assert any(
        "WOW_V17_OBSERVABILITY_HOOK_INSTALL_FAILED can_execute=false" in record.getMessage()
        for record in records
    )
    assert any(
        record.exc_info and "forced hook install failure" in str(record.exc_info[1])
        for record in records
    )


# ---------------------------------------------------------------------------
# AI-provider independence of the governed scoring path.
# ---------------------------------------------------------------------------
_FORBIDDEN_AI_IMPORTS = {
    "openai",
    "anthropic",
    "google.generativeai",
    "google.genai",
    "litellm",
    "mistralai",
    "cohere",
    "ollama",
}
_FORBIDDEN_AI_HOSTS = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
)
_CRITICAL_SCORING_MODULES = (
    "pick_request_runtime_core.py",
    "pick_request_runtime.py",
    "prop_terminal_reducer_v2.py",
    "prop_fitted_provider.py",
    "prop_discrete_engine.py",
    "calibration_publication_api.py",
    "v17/pick_request_state_runtime.py",
    "v17/pick_request_durable_job_queue.py",
    "v17/team_event_request_runtime.py",
    "agent_runtime/scout_research.py",
    "agent_runtime/runner_scout_research.py",
)


def test_governed_scoring_path_imports_no_ai_provider_sdk_or_endpoint():
    for relative in _CRITICAL_SCORING_MODULES:
        path = ENGINE_ROOT / relative
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        for module_name in imported:
            assert module_name not in _FORBIDDEN_AI_IMPORTS, (relative, module_name)
            assert not any(
                module_name.startswith(prefix + ".") for prefix in _FORBIDDEN_AI_IMPORTS
            ), (relative, module_name)
        for host in _FORBIDDEN_AI_HOSTS:
            assert host not in source, (relative, host)
