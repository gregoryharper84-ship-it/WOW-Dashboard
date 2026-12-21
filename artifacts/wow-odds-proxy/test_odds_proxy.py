import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

import api
from github_actions_oidc import GitHubOIDCValidationError


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = [] if payload is None else payload
        self.headers = headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("ODDS_API_KEY", raising=False)
    monkeypatch.delenv("WOW_ODDS_PROXY_ACTION_KEY", raising=False)


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("ODDS_API_KEY", "vendor-secret-test")
    monkeypatch.setenv("WOW_ODDS_PROXY_ACTION_KEY", "caller-secret-test")
    return {"Authorization": "Bearer caller-secret-test"}


def test_health_never_returns_secret(configured):
    client = TestClient(api.app)
    response = client.get("/odds-api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["vendor_key_configured"] is True
    assert body["caller_bearer_auth_configured"] is True
    assert body["github_multiscout_oidc_enabled"] is True
    assert body["can_execute"] is False
    assert "vendor-secret-test" not in response.text
    assert "caller-secret-test" not in response.text


def test_protected_route_requires_caller_bearer(monkeypatch):
    monkeypatch.setenv("ODDS_API_KEY", "vendor-secret-test")
    monkeypatch.setenv("WOW_ODDS_PROXY_ACTION_KEY", "caller-secret-test")
    monkeypatch.setattr(api, "verify_github_actions_oidc", lambda token: (_ for _ in ()).throw(GitHubOIDCValidationError("bad")))
    client = TestClient(api.app)
    missing = client.get("/odds-api/v4/sports/baseball_mlb/events")
    wrong = client.get("/odds-api/v4/sports/baseball_mlb/events", headers={"Authorization": "Bearer wrong"})
    assert missing.status_code == 401
    assert wrong.status_code == 401


def test_exact_github_oidc_is_valid_read_only_fallback(monkeypatch):
    monkeypatch.setenv("ODDS_API_KEY", "vendor-secret-test")
    monkeypatch.setattr(api, "verify_github_actions_oidc", lambda token: {"repository": "gregoryharper84-ship-it/WOW-Dashboard"})
    monkeypatch.setattr(api, "_http_get", lambda url, params: FakeResponse(200, [{"key": "baseball_mlb", "active": True}]))
    client = TestClient(api.app)
    response = client.get("/odds-api/v4/sports", headers={"Authorization": "Bearer oidc-token"})
    assert response.status_code == 200
    assert response.json()[0]["key"] == "baseball_mlb"


def test_invalid_oidc_cannot_bypass_bearer_auth(monkeypatch):
    monkeypatch.setenv("ODDS_API_KEY", "vendor-secret-test")
    monkeypatch.setattr(api, "verify_github_actions_oidc", lambda token: (_ for _ in ()).throw(GitHubOIDCValidationError("bad")))
    client = TestClient(api.app)
    response = client.get("/odds-api/v4/sports", headers={"Authorization": "Bearer invalid-oidc"})
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "ODDS_PROXY_AUTH_INVALID"


def test_sports_inventory_is_read_only_and_server_keyed(monkeypatch, configured):
    captured = {}

    def fake_get(url, params):
        captured["url"] = url
        captured["params"] = params
        return FakeResponse(200, [{"key": "basketball_nba", "active": True}])

    monkeypatch.setattr(api, "_http_get", fake_get)
    client = TestClient(api.app)
    response = client.get("/odds-api/v4/sports", params={"all": "true", "apiKey": "bad"}, headers=configured)
    assert response.status_code == 200
    assert captured["url"] == "https://api.the-odds-api.com/v4/sports"
    assert captured["params"] == {"all": "true", "apiKey": "vendor-secret-test"}
    assert response.json()[0]["key"] == "basketball_nba"


def test_events_appends_vendor_key_server_side_and_discards_unknown_query(monkeypatch, configured):
    captured = {}

    def fake_get(url, params):
        captured["url"] = url
        captured["params"] = params
        return FakeResponse(200, [{"id": "evt1"}], {"x-requests-remaining": "99"})

    monkeypatch.setattr(api, "_http_get", fake_get)
    client = TestClient(api.app)
    response = client.get(
        "/odds-api/v4/sports/baseball_mlb/events",
        params={"dateFormat": "iso", "includeRotationNumbers": "true", "apiKey": "caller-should-not-control-this", "url": "https://evil.example"},
        headers=configured,
    )
    assert response.status_code == 200
    assert captured["url"] == "https://api.the-odds-api.com/v4/sports/baseball_mlb/events"
    assert captured["params"]["apiKey"] == "vendor-secret-test"
    assert "url" not in captured["params"]
    assert captured["params"]["includeRotationNumbers"] == "true"
    assert response.headers["x-requests-remaining"] == "99"


def test_event_markets_requires_regions_or_bookmakers(configured):
    client = TestClient(api.app)
    response = client.get("/odds-api/v4/sports/baseball_mlb/events/abc123/markets", headers=configured)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "REGIONS_OR_BOOKMAKERS_REQUIRED"


def test_event_markets_forwards_only_allowlisted_params(monkeypatch, configured):
    captured = {}

    def fake_get(url, params):
        captured["url"] = url
        captured["params"] = params
        return FakeResponse(200, {"id": "abc123", "bookmakers": []})

    monkeypatch.setattr(api, "_http_get", fake_get)
    client = TestClient(api.app)
    response = client.get(
        "/odds-api/v4/sports/baseball_mlb/events/abc123/markets",
        params={"regions": "us", "dateFormat": "iso", "unexpected": "drop-me"}, headers=configured,
    )
    assert response.status_code == 200
    assert captured["url"].endswith("/sports/baseball_mlb/events/abc123/markets")
    assert captured["params"] == {"regions": "us", "dateFormat": "iso", "apiKey": "vendor-secret-test"}


def test_event_odds_forwards_market_options(monkeypatch, configured):
    captured = {}

    def fake_get(url, params):
        captured["url"] = url
        captured["params"] = params
        return FakeResponse(200, {"id": "abc123", "bookmakers": []}, {"x-requests-remaining": "80", "x-requests-used": "20", "x-requests-last": "1"})

    monkeypatch.setattr(api, "_http_get", fake_get)
    client = TestClient(api.app)
    response = client.get(
        "/odds-api/v4/sports/baseball_mlb/events/abc123/odds",
        params={"markets": "h2h,pitcher_strikeouts", "regions": "us", "oddsFormat": "american", "includeLinks": "false"}, headers=configured,
    )
    assert response.status_code == 200
    assert captured["params"]["markets"] == "h2h,pitcher_strikeouts"
    assert captured["params"]["regions"] == "us"
    assert captured["params"]["oddsFormat"] == "american"
    assert captured["params"]["includeLinks"] == "false"
    assert captured["params"]["apiKey"] == "vendor-secret-test"
    assert response.headers["x-requests-last"] == "1"


def test_upstream_error_is_sanitized_and_vendor_key_redacted(monkeypatch, configured):
    def fake_get(url, params):
        return FakeResponse(401, {"message": "bad key vendor-secret-test for request https://example.test?apiKey=vendor-secret-test"})

    monkeypatch.setattr(api, "_http_get", fake_get)
    client = TestClient(api.app)
    response = client.get("/odds-api/v4/sports/baseball_mlb/events", headers=configured)
    assert response.status_code == 401
    assert "vendor-secret-test" not in response.text
    assert "[REDACTED]" in response.text
    assert response.json()["code"] == "ODDS_API_UPSTREAM_ERROR"
    assert response.json()["can_execute"] is False


@pytest.mark.parametrize("branch", ["proxy", "featured", "markets", "odds"])
def test_non_json_diagnostics_are_closed_secret_safe_and_single_call(
    monkeypatch, configured, branch
):
    monkeypatch.setenv("ODDS_API_PAID_KEY", "paid-secret-value")
    monkeypatch.setenv("ODDS_API_FREE_KEY", "fallback-secret-value")
    calls = []

    def fake_get(url, params):
        calls.append((url, dict(params)))
        return FakeResponse(
            200,
            ValueError(
                "<html>paid-secret-value https://vendor.invalid/?apiKey=paid-secret-value</html>"
            ),
            {"content-type": "text/html; boundary=provider-controlled-secret"},
        )

    monkeypatch.setattr(api, "_http_get", fake_get)
    client = TestClient(api.app)
    if branch == "proxy":
        response = api._proxy_get("/sports", {})
        body = json.loads(response.body)
    elif branch == "featured":
        response = api._featured_sport_odds_fallback(
            "baseball_mlb",
            "abc123",
            {"markets": "h2h", "regions": "us"},
            response_header=api.EVENT_ODDS_FALLBACK_HEADER,
        )
        body = json.loads(response.body)
    elif branch == "markets":
        response = client.get(
            "/odds-api/v4/sports/baseball_mlb/events/abc123/markets",
            params={"regions": "us"},
            headers=configured,
        )
        body = response.json()
    else:
        response = client.get(
            "/odds-api/v4/sports/baseball_mlb/events/abc123/odds",
            params={"markets": "h2h", "regions": "us"},
            headers=configured,
        )
        body = response.json()

    assert response.status_code == 502
    assert body == {
        "ok": False,
        "code": "ODDS_API_UPSTREAM_NON_JSON",
        "upstream_status": 200,
        "content_type_class": "TEXT_HTML",
        "provider_alias": "ODDS_API_PAID_KEY",
        "can_execute": False,
    }
    assert len(calls) == 1
    serialized = json.dumps(body)
    assert "paid-secret-value" not in serialized
    assert "fallback-secret-value" not in serialized
    assert "vendor.invalid" not in serialized
    assert "<html>" not in serialized


def test_missing_vendor_key_fails_closed(monkeypatch):
    monkeypatch.setenv("WOW_ODDS_PROXY_ACTION_KEY", "caller-secret-test")
    client = TestClient(api.app)
    response = client.get("/odds-api/v4/sports/baseball_mlb/events", headers={"Authorization": "Bearer caller-secret-test"})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "ODDS_API_KEY_UNCONFIGURED"


def test_no_write_method_exists(configured):
    client = TestClient(api.app)
    assert client.post("/odds-api/v4/sports", headers=configured).status_code == 405
    assert client.post("/odds-api/v4/sports/baseball_mlb/events", headers=configured).status_code == 405


def test_openapi_never_exposes_vendor_api_key():
    schema = api.app.openapi()
    serialized = str(schema)
    assert "ODDS_API_KEY" not in serialized
    assert "apiKey" not in serialized
    assert "WOW_ODDS_PROXY_ACTION_KEY" not in serialized
    assert set(schema["paths"].keys()) == {
        "/odds-api/health",
        "/odds-api/v4/sports",
        "/odds-api/v4/sports/{sport}/events",
        "/odds-api/v4/sports/{sport}/events/{event_id}/markets",
        "/odds-api/v4/sports/{sport}/events/{event_id}/odds",
    }


def test_upstream_stream_is_bounded_and_closed(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setattr(api, "MAX_UPSTREAM_BYTES", 8)
    class Stream(httpx.SyncByteStream):
        closed = False

        def __iter__(self):
            yield b"12345"
            yield b"67890"

        def close(self):
            self.closed = True

    stream = Stream()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(HTTPException) as exc:
            api._read_bounded(client, "https://example.test", {})
    assert exc.value.detail == {"code": "ODDS_API_UPSTREAM_RESPONSE_TOO_LARGE", "can_execute": False}
    assert stream.closed


def test_bounded_stream_preserves_json_and_quota(monkeypatch):
    monkeypatch.setattr(api, "MAX_UPSTREAM_BYTES", 64)

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"id":'
            yield b'"event"}'

    def handler(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, headers={"content-type": "application/json", "x-requests-remaining": "99"}, stream=Stream())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        response = api._read_bounded(client, "https://example.test", {})
    assert response.json() == {"id": "event"}
    assert api._quota_headers(response) == {"x-requests-remaining": "99"}


@pytest.mark.parametrize("headers,code", [
    ({"content-length": "99999999"}, "ODDS_API_UPSTREAM_RESPONSE_TOO_LARGE"),
    ({"content-encoding": "gzip"}, "ODDS_API_UPSTREAM_ENCODING_UNSUPPORTED"),
])
def test_upstream_rejects_unsafe_headers_before_reading(headers, code):
    from fastapi import HTTPException

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            raise AssertionError("body must not be read")
            yield b""

    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, headers=headers, stream=Stream()))) as client:
        with pytest.raises(HTTPException) as exc:
            api._read_bounded(client, "https://example.test", {})
    assert exc.value.detail["code"] == code
    assert exc.value.detail["can_execute"] is False


def test_admission_sheds_load_without_disabling_health(configured):
    from threading import BoundedSemaphore
    from unittest.mock import patch

    with patch.object(api, "_slots", BoundedSemaphore(1)):
        assert api._slots.acquire(blocking=False)
        try:
            client = TestClient(api.app)
            response = client.get("/odds-api/v4/sports", headers=configured)
            assert response.status_code == 503
            assert response.json()["detail"] == {"code": "ODDS_PROXY_CAPACITY_BUSY", "can_execute": False}
            assert response.headers["retry-after"] == "2"
            assert client.get("/odds-api/health").status_code == 200
        finally:
            api._slots.release()


def test_admission_releases_slot_on_exception():
    import asyncio
    from threading import BoundedSemaphore
    from unittest.mock import patch

    async def failing(scope, receive, send):
        raise RuntimeError("test failure")

    with patch.object(api, "_slots", BoundedSemaphore(1)):
        with pytest.raises(RuntimeError):
            asyncio.run(api._Admission(failing)({"type": "http", "path": "/odds-api/v4/sports"}, None, None))
        assert api._slots.acquire(blocking=False)
        api._slots.release()
