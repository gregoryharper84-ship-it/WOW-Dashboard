"""Disposable PostgreSQL proof of extension grant isolation; never uses production."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
from tests.test_v17_mcp_owner_scoring_postgres import (  # noqa: E402
    AUDIENCE, CLIENT_ID, HEALTH_ONLY, OWNER, SCORING, _event, _set_row, db,
)

EXT_AUD = "https://wow-v17-mcp-candidate-0979556.onrender.com/v1/extension"
EXT_CLIENT = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
EXT_GRANTS = ["wow.runtime.read", "wow.daily.run", "wow.predictions.read"]
SQL = Path(__file__).resolve().parents[1] / "v17" / "sql" / "20261220_v17_extension_owner_session.sql"


@pytest.fixture(scope="module")
def ext_db(db):
    db.execute(SQL.read_text(encoding="utf-8"))
    yield db


def hook(conn, event):
    result = conn.execute(
        "select wow_private.wow_v17_extension_owner_session_hook(%s::jsonb) as result",
        (json.dumps(event),),
    ).fetchone()["result"]
    return json.loads(result) if isinstance(result, str) else result


def ext_event(**kwargs):
    return _event(**({"client_id": EXT_CLIENT, "event_client_id": EXT_CLIENT} | kwargs))


def test_exact_extension_and_existing_stage_grants_are_separate(ext_db):
    _set_row(ext_db, EXT_GRANTS, client_id=EXT_CLIENT, audience=EXT_AUD)
    for scopes in (HEALTH_ONLY, SCORING):
        _set_row(ext_db, scopes)
        claims = hook(ext_db, _event())["claims"]
        assert claims["aud"] == AUDIENCE
        assert claims["app_metadata"]["wow_permissions"] == scopes
    claims = hook(ext_db, ext_event())["claims"]
    assert claims["aud"] == EXT_AUD
    assert claims["app_metadata"]["wow_permissions"] == EXT_GRANTS


@pytest.mark.parametrize("row_kwargs,event_kwargs", [
    ({"enabled": False}, {}),
    ({"owner": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}, {}),
    ({"audience": AUDIENCE}, {}),
    ({"permissions": HEALTH_ONLY}, {}),
    ({"permissions": [*EXT_GRANTS, "wow.predictions.score"]}, {}),
    ({"permissions": [*EXT_GRANTS, EXT_GRANTS[0]]}, {}),
    ({}, {"event_client_id": CLIENT_ID}),
    ({}, {"is_anonymous": True}),
    ({}, {"session_id": None}),
    ({}, {"role": "anon"}),
])
def test_invalid_extension_grant_rejected(ext_db, row_kwargs, event_kwargs):
    options = dict(row_kwargs)
    grants = options.pop("permissions", EXT_GRANTS)
    options.setdefault("audience", EXT_AUD)
    _set_row(ext_db, grants, client_id=EXT_CLIENT, **options)
    with pytest.raises(psycopg.Error, match="Extension owner grant unavailable"):
        hook(ext_db, ext_event(aud=EXT_AUD, **event_kwargs))


def test_existing_chatgpt_client_cannot_become_extension_client(ext_db):
    _set_row(ext_db, EXT_GRANTS, client_id=CLIENT_ID, audience=EXT_AUD)
    with pytest.raises(psycopg.Error, match="Extension owner grant unavailable"):
        hook(ext_db, _event(aud=EXT_AUD))


def test_ordinary_session_keeps_audience_and_strips_stale_grant(ext_db):
    _set_row(ext_db, EXT_GRANTS, client_id=EXT_CLIENT, audience=EXT_AUD, enabled=False)
    claims = hook(ext_db, ext_event())["claims"]
    assert claims["aud"] == "authenticated"
    assert "wow_permissions" not in claims["app_metadata"]


def test_extension_hook_least_privilege(ext_db):
    result = ext_db.execute(
        "select has_function_privilege('supabase_auth_admin',"
        " 'wow_private.wow_v17_extension_owner_session_hook(jsonb)', 'execute') as admin,"
        " has_function_privilege('anon',"
        " 'wow_private.wow_v17_extension_owner_session_hook(jsonb)', 'execute') as anon,"
        " has_function_privilege('authenticated',"
        " 'wow_private.wow_v17_extension_owner_session_hook(jsonb)', 'execute') as authenticated"
    ).fetchone()
    assert result == {"admin": True, "anon": False, "authenticated": False}
