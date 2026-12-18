"""Real disposable PostgreSQL contract for the Stage 3 owner-scoring auth hook.

Applies the permission-claim, Stage 2 owner-health, and Stage 3 owner-scoring
SQL to an explicitly opted-in disposable local PostgreSQL database, then invokes
wow_private.wow_mcp_owner_scoring_hook directly. It proves exact health-only and
owner-scoring grants, order-insensitive allowlist matching, fail-closed rejection
for mismatched/disabled/extra/duplicate grants, and least-privilege execution.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from tests.postgres_disposable_dsn import require_disposable_local_postgres_dsn  # noqa: E402

SQL_DIR = Path(__file__).resolve().parents[1] / "v17" / "sql"
PERMISSION_SQL = SQL_DIR / "20260922_v17_mcp_oauth_permission_claim.sql"
HEALTH_SQL = SQL_DIR / "20261214_v17_owner_health.sql"
SCORING_SQL = SQL_DIR / "20261218_v17_owner_scoring.sql"
AUDIENCE = "https://wow-v17-mcp-candidate-0979556.onrender.com/mcp"
CLIENT_ID = "5744184f-d830-4bcc-a0d5-98983abfb542"
OWNER = "b0aa784e-1f69-43da-a05a-52b24ac8f1e6"
SESSION = "11111111-1111-4111-8111-111111111111"
HEALTH_ONLY = ["wow.runtime.read"]
SCORING = ["wow.runtime.read", "wow.predictions.score", "wow.predictions.read"]


@pytest.fixture(scope="module")
def db():
    dsn = os.environ.get("WOW_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("WOW_TEST_POSTGRES_DSN is required for the disposable PostgreSQL contract")
    with psycopg.connect(
        require_disposable_local_postgres_dsn(dsn), autocommit=True, row_factory=dict_row
    ) as conn:
        assert conn.execute(
            "select to_regnamespace('wow_private') as schema_name"
        ).fetchone()["schema_name"] is None, "Refusing to touch an existing wow_private schema"
        created_roles: list[str] = []
        for role in ("anon", "authenticated", "supabase_auth_admin"):
            if conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone() is None:
                conn.execute(f"create role {role} nologin")
                created_roles.append(role)
        try:
            for path in (PERMISSION_SQL, HEALTH_SQL, SCORING_SQL):
                conn.execute(path.read_text(encoding="utf-8"))
            yield conn
        finally:
            conn.execute("drop schema if exists wow_private cascade")
            for role in reversed(created_roles):
                conn.execute(f"drop role if exists {role}")


def _set_row(
    conn,
    permissions: list[str] | None,
    *,
    enabled: bool = True,
    owner: str = OWNER,
    audience: str = AUDIENCE,
    client_id: str = CLIENT_ID,
) -> None:
    conn.execute(
        "delete from wow_private.wow_mcp_oauth_client_permissions where client_id = %s",
        (client_id,),
    )
    if permissions is None:
        return
    conn.execute(
        "insert into wow_private.wow_mcp_oauth_client_permissions"
        " (client_id, resource_audience, permissions, enabled, owner_subject)"
        " values (%s, %s, %s::text[], %s::boolean, %s::uuid)",
        (client_id, audience, permissions, enabled, owner),
    )


def _event(
    *,
    permissions: list[str] | None = None,
    aud: str = "authenticated",
    sub: str = OWNER,
    client_id: str = CLIENT_ID,
    user_id: str = OWNER,
    event_client_id: str | None = CLIENT_ID,
    role: str = "authenticated",
    is_anonymous: bool = False,
    session_id: str | None = SESSION,
) -> dict:
    metadata: dict = {"provider": "email", "wow_permissions": ["wow.daily.run"]}
    if permissions is not None:
        metadata["wow_permissions"] = permissions
    return {
        "user_id": user_id,
        "client_id": event_client_id,
        "claims": {
            "sub": sub,
            "client_id": client_id,
            "session_id": session_id,
            "role": role,
            "is_anonymous": is_anonymous,
            "aud": aud,
            "email": "owner@example.invalid",
            "app_metadata": metadata,
        },
    }


def _hook(conn, event: dict) -> dict:
    result = conn.execute(
        "select wow_private.wow_mcp_owner_scoring_hook(%s::jsonb) as result",
        (json.dumps(event),),
    ).fetchone()["result"]
    return json.loads(result) if isinstance(result, str) else result


def test_hook_grants_exact_health_and_owner_scoring_claims(db):
    _set_row(db, HEALTH_ONLY)
    health = _hook(db, _event())
    assert health["claims"]["aud"] == AUDIENCE
    assert health["claims"]["app_metadata"]["wow_permissions"] == HEALTH_ONLY
    assert health["claims"]["app_metadata"]["provider"] == "email"

    _set_row(db, SCORING)
    scoring = _hook(db, _event())
    assert scoring["claims"]["aud"] == AUDIENCE
    assert scoring["claims"]["app_metadata"]["wow_permissions"] == SCORING

    # The allowlist row is order-insensitive, matching the gateway's set check.
    _set_row(db, list(reversed(SCORING)))
    reordered = _hook(db, _event())
    assert reordered["claims"]["aud"] == AUDIENCE
    assert reordered["claims"]["app_metadata"]["wow_permissions"] == list(reversed(SCORING))


@pytest.mark.parametrize(
    "row_kwargs,event_kwargs",
    [
        ({"enabled": False}, {}),
        ({"owner": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}, {}),
        ({"audience": "https://other.invalid/mcp"}, {}),
        ({"permissions": ["wow.runtime.read", "wow.predictions.score"]}, {}),
        ({"permissions": ["wow.runtime.read", "wow.predictions.score", "wow.predictions.read", "wow.daily.run"]}, {}),
        ({"permissions": ["wow.runtime.read", "wow.predictions.score", "wow.predictions.read", "wow.runtime.read"]}, {}),
        ({"permissions": HEALTH_ONLY}, {"sub": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}),
        ({"permissions": HEALTH_ONLY}, {"user_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}),
        ({"permissions": HEALTH_ONLY}, {"event_client_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}),
        ({"permissions": HEALTH_ONLY}, {"role": "anon"}),
        ({"permissions": HEALTH_ONLY}, {"is_anonymous": True}),
        ({"permissions": HEALTH_ONLY}, {"session_id": None}),
    ],
)
def test_hook_fails_closed_for_target_audience(db, row_kwargs, event_kwargs):
    row_kwargs = dict(row_kwargs)
    event_kwargs = dict(event_kwargs)
    permissions = row_kwargs.pop("permissions", HEALTH_ONLY)
    _set_row(db, permissions, **row_kwargs)
    event_kwargs.setdefault("aud", AUDIENCE)
    with pytest.raises(psycopg.Error, match="Owner grant unavailable"):
        _hook(db, _event(**event_kwargs))


def test_hook_leaves_non_target_tokens_unchanged_and_strips_permissions(db):
    _set_row(db, SCORING, enabled=False)
    event = _event(aud="authenticated", permissions=["wow.daily.run"])
    result = _hook(db, event)
    assert result["claims"]["aud"] == "authenticated"
    assert "wow_permissions" not in result["claims"]["app_metadata"]
    assert result["claims"]["app_metadata"]["provider"] == "email"
    assert result["claims"]["email"] == "owner@example.invalid"


def test_hook_function_is_least_privilege_and_not_security_definer(db):
    row = db.execute(
        "select p.prosecdef, p.proconfig, pg_get_functiondef(p.oid) as definition"
        " from pg_catalog.pg_proc p join pg_catalog.pg_namespace n on n.oid = p.pronamespace"
        " where n.nspname = 'wow_private' and p.proname = 'wow_mcp_owner_scoring_hook'"
    ).fetchone()
    assert row["prosecdef"] is False
    assert any(str(item).replace(" ", "") == 'search_path=""' for item in (row["proconfig"] or []))
    assert "SECURITY DEFINER" not in row["definition"]
    privileges = db.execute(
        "select has_function_privilege('supabase_auth_admin',"
        " 'wow_private.wow_mcp_owner_scoring_hook(jsonb)', 'execute') as auth_admin,"
        " has_function_privilege('anon',"
        " 'wow_private.wow_mcp_owner_scoring_hook(jsonb)', 'execute') as anon,"
        " has_function_privilege('authenticated',"
        " 'wow_private.wow_mcp_owner_scoring_hook(jsonb)', 'execute') as authenticated"
    ).fetchone()
    assert privileges == {"auth_admin": True, "anon": False, "authenticated": False}
