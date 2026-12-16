"""Read-only credential proxy for The Odds API v4.

Security properties:
- The vendor Odds API credentials are read only from the server environment and
  are never accepted from a caller, returned in a response, or written to logs.
- Ordinary callers authenticate with ``WOW_ODDS_PROXY_ACTION_KEY`` via Bearer.
  The exact protected-main WOW Multi-Scout GitHub workflow may alternatively
  authenticate with a short-lived GitHub OIDC token whose issuer, audience,
  repository IDs, workflow ref, branch ref, event, and runner are verified.
- Only explicitly defined GET capabilities are proxied: active sports, events,
  event markets, and event odds. There is no generic URL/path proxy and no
  write method.
- Upstream failures are sanitized so request URLs/credentials are not echoed.

This service is acquisition-only. It cannot place, route, modify, cancel, or
approve a wager and has no connection to the WOW execution lane.
"""
from __future__ import annotations

import os
import secrets
import time
from contextlib import asynccontextmanager
from threading import BoundedSemaphore
from typing import Literal, Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query
from fastapi.responses import JSONResponse

from github_actions_oidc import GitHubOIDCValidationError, verify_github_actions_oidc

# The free Render instance has a 512 MiB hard limit. Bound work before
# authentication/threadpool admission, and retain the slot until ASGI completes.
MAX_IN_FLIGHT = 2
MAX_UPSTREAM_BYTES = 8 * 1024 * 1024
_slots = BoundedSemaphore(MAX_IN_FLIGHT)
_upstream_client: httpx.Client | None = None


def _new_client() -> httpx.Client:
    return httpx.Client(
        timeout=UPSTREAM_TIMEOUT_SECONDS,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=MAX_IN_FLIGHT, max_keepalive_connections=MAX_IN_FLIGHT),
    )


@asynccontextmanager
async def _lifespan(_app):
    global _upstream_client
    with _new_client() as client:
        _upstream_client = client
        try:
            yield
        finally:
            _upstream_client = None


class _Admission:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith("/odds-api/v4/"):
            await self.app(scope, receive, send)
            return
        if not _slots.acquire(blocking=False):
            response = JSONResponse(
                status_code=503,
                content={"detail": {"code": "ODDS_PROXY_CAPACITY_BUSY", "can_execute": False}},
                headers={"Retry-After": "2"},
            )
            await response(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            _slots.release()


app = FastAPI(title="WOW Odds API Credential Proxy", version="1.4.1", lifespan=_lifespan)
app.add_middleware(_Admission)

ODDS_API_BASE = "https://api.the-odds-api.com/v4"
UPSTREAM_TIMEOUT_SECONDS = 12.0
QUOTA_HEADERS = ("x-requests-remaining", "x-requests-used", "x-requests-last")
CORE_EVENT_MARKETS = frozenset({"h2h", "spreads", "totals"})
MARKET_INVENTORY_FALLBACK_HEADER = "x-wow-market-inventory-fallback"
EVENT_ODDS_FALLBACK_HEADER = "x-wow-event-odds-fallback"
ODDS_API_KEY_ENVS = (
    "ODDS_API_PAID_KEY",
    "ODDS_API_KEY_100K",
    "ODDS_API_FREE_KEY",
    "ODDS_API_KEY",
)
# Degradation is reported in the body as well as the header: acquisition clients
# read the JSON payload, so a header-only signal is silently discarded and a
# core-markets-only response is indistinguishable from a slate with no props.
SOURCE_DEGRADATION_FIELD = "wow_source_degradation"
SOURCE_DEGRADATION_CODES = {
    MARKET_INVENTORY_FALLBACK_HEADER: "MARKET_INVENTORY_CORE_MARKETS_ONLY_FALLBACK",
    EVENT_ODDS_FALLBACK_HEADER: "EVENT_ODDS_FEATURED_MARKETS_ONLY_FALLBACK",
}
CONTENT_TYPE_JSON = "JSON"
CONTENT_TYPE_HTML = "TEXT_HTML"
CONTENT_TYPE_TEXT = "TEXT_PLAIN"
CONTENT_TYPE_OTHER = "OTHER"
CONTENT_TYPE_MISSING = "EMPTY"
CONTENT_TYPE_CLASSES = frozenset({
    CONTENT_TYPE_JSON,
    CONTENT_TYPE_HTML,
    CONTENT_TYPE_TEXT,
    CONTENT_TYPE_OTHER,
    CONTENT_TYPE_MISSING,
})
# A 401/403 on an event-scoped endpoint is an account entitlement answer, not a
# permanent fact. Re-probe after the window so a plan change or a transient
# rejection cannot disable prop inventory for the lifetime of the process.
ENDPOINT_UNAVAILABLE_TTL_SECONDS = float(os.environ.get("WOW_ODDS_PROXY_ENDPOINT_RETRY_SECONDS", "900"))
_market_inventory_unavailable_at: float | None = None
_event_odds_unavailable_for_core_at: float | None = None


def _mark_unavailable() -> float:
    return time.monotonic()


def _is_unavailable(marked_at: float | None) -> bool:
    if marked_at is None:
        return False
    return (time.monotonic() - marked_at) < ENDPOINT_UNAVAILABLE_TTL_SECONDS

SportPath = Path(..., pattern=r"^[A-Za-z0-9_]+$", min_length=1, max_length=100)
EventPath = Path(..., pattern=r"^[A-Za-z0-9_-]+$", min_length=1, max_length=128)


def _csv_query():
    """Return a fresh FastAPI Query object so parameter aliases cannot bleed."""
    return Query(
        None,
        pattern=r"^[A-Za-z0-9_.:-]+(?:,[A-Za-z0-9_.:-]+)*$",
        max_length=4096,
    )


def _require_proxy_action_key(authorization: Optional[str] = Header(default=None)) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail={"code": "ODDS_PROXY_AUTH_REQUIRED", "can_execute": False})

    supplied = authorization[len("Bearer ") :]
    configured = os.environ.get("WOW_ODDS_PROXY_ACTION_KEY")
    if configured and secrets.compare_digest(supplied, configured):
        return

    try:
        verify_github_actions_oidc(supplied)
        return
    except GitHubOIDCValidationError as exc:
        raise HTTPException(
            status_code=401,
            detail={"code": "ODDS_PROXY_AUTH_INVALID", "can_execute": False},
        ) from exc


def _vendor_keys() -> tuple[tuple[str, str], ...]:
    """Return configured Odds API aliases in governed priority order.

    Values are de-duplicated and never exposed. This mirrors the key ladder used
    elsewhere in WOW so a stale/exhausted legacy key cannot strand zero-credit
    sports/events discovery while another configured alias remains healthy.
    """
    keys: list[tuple[str, str]] = []
    seen: set[str] = set()
    for env_name in ODDS_API_KEY_ENVS:
        raw = os.environ.get(env_name)
        value = raw.strip() if raw and raw.strip() else ""
        if value and value not in seen:
            seen.add(value)
            keys.append((env_name, value))
    return tuple(keys)


def _vendor_key() -> str:
    keys = _vendor_keys()
    if not keys:
        raise HTTPException(status_code=503, detail={"code": "ODDS_API_KEY_UNCONFIGURED", "can_execute": False})
    return keys[0][1]


def _vendor_key_entry() -> tuple[str, str]:
    keys = _vendor_keys()
    if not keys:
        raise HTTPException(status_code=503, detail={"code": "ODDS_API_KEY_UNCONFIGURED", "can_execute": False})
    return keys[0]


def _clean_params(**values) -> dict[str, str]:
    params: dict[str, str] = {}
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, bool):
            params[key] = "true" if value else "false"
        else:
            params[key] = str(value)
    return params


def _read_bounded(client: httpx.Client, url: str, params: dict[str, str]) -> httpx.Response:
    with client.stream("GET", url, params=params, headers={"Accept": "application/json", "Accept-Encoding": "identity"}) as response:
        # Reject unexpected compression before decoding (no decompression bombs).
        encoding = response.headers.get("content-encoding", "identity").lower().strip()
        if encoding not in {"", "identity"}:
            raise HTTPException(status_code=502, detail={"code": "ODDS_API_UPSTREAM_ENCODING_UNSUPPORTED", "can_execute": False})
        declared = response.headers.get("content-length", "")
        if declared.isascii() and declared.isdigit() and (len(declared) > 12 or int(declared) > MAX_UPSTREAM_BYTES):
            raise HTTPException(status_code=502, detail={"code": "ODDS_API_UPSTREAM_RESPONSE_TOO_LARGE", "can_execute": False})
        body = bytearray()
        for chunk in response.iter_raw(chunk_size=64 * 1024):
            if len(body) + len(chunk) > MAX_UPSTREAM_BYTES:
                raise HTTPException(status_code=502, detail={"code": "ODDS_API_UPSTREAM_RESPONSE_TOO_LARGE", "can_execute": False})
            body.extend(chunk)
        headers = {k: v for k, v in response.headers.items() if k not in {"content-encoding", "transfer-encoding", "content-length"}}
        return httpx.Response(response.status_code, headers=headers, content=bytes(body))


def _http_get(url: str, params: dict[str, str]) -> httpx.Response:
    client = _upstream_client
    if client is not None:
        return _read_bounded(client, url, params)
    # Direct calls outside the ASGI lifecycle (e.g. unit tests).
    with _new_client() as client:
        return _read_bounded(client, url, params)


def _quota_headers(response: httpx.Response) -> dict[str, str]:
    return {header: response.headers[header] for header in QUOTA_HEADERS if header in response.headers}


def _content_type_class(response: httpx.Response) -> str:
    """Classify Content-Type without persisting its raw, provider-controlled value."""
    raw = str(response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if not raw:
        return CONTENT_TYPE_MISSING
    if raw == "application/json" or raw.endswith("+json"):
        return CONTENT_TYPE_JSON
    if raw == "text/html":
        return CONTENT_TYPE_HTML
    if raw == "text/plain":
        return CONTENT_TYPE_TEXT
    return CONTENT_TYPE_OTHER


def _non_json_response(response: httpx.Response, *, provider_alias: str) -> JSONResponse:
    """Return only closed, nonsecret diagnostics for a non-JSON upstream body."""
    return JSONResponse(
        content={
            "ok": False,
            "code": "ODDS_API_UPSTREAM_NON_JSON",
            "upstream_status": int(response.status_code),
            "content_type_class": _content_type_class(response),
            "provider_alias": provider_alias,
            "can_execute": False,
        },
        status_code=502,
        headers=_quota_headers(response),
    )


def _safe_upstream_message(response: httpx.Response) -> Optional[str]:
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    for field in ("message", "error", "detail"):
        value = payload.get(field)
        if isinstance(value, str):
            for _source, vendor_key in _vendor_keys():
                value = value.replace(vendor_key, "[REDACTED]")
            return value[:500]
    return None


def _upstream_error_response(response: httpx.Response, code: str = "ODDS_API_UPSTREAM_ERROR") -> JSONResponse:
    body = {
        "ok": False,
        "code": code,
        "upstream_status": response.status_code,
        "can_execute": False,
    }
    message = _safe_upstream_message(response)
    if message:
        body["message"] = message
    return JSONResponse(content=body, status_code=response.status_code, headers=_quota_headers(response))


def _proxy_get(upstream_path: str, params: dict[str, str]) -> JSONResponse:
    keys = _vendor_keys()
    if not keys:
        raise HTTPException(status_code=503, detail={"code": "ODDS_API_KEY_UNCONFIGURED", "can_execute": False})

    response: httpx.Response | None = None
    selected_alias = keys[0][0]
    for index, (source, vendor_key) in enumerate(keys):
        selected_alias = source
        upstream_params = dict(params)
        upstream_params["apiKey"] = vendor_key
        try:
            response = _http_get(f"{ODDS_API_BASE}{upstream_path}", upstream_params)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RequestError):
            raise HTTPException(status_code=502, detail={"code": "ODDS_API_UPSTREAM_UNREACHABLE", "can_execute": False})

        has_next = index + 1 < len(keys)
        if response.status_code in {401, 429} and has_next:
            continue
        break

    assert response is not None
    headers = _quota_headers(response)
    try:
        payload = response.json()
    except ValueError:
        return _non_json_response(response, provider_alias=selected_alias)
    if 200 <= response.status_code < 300:
        return JSONResponse(content=payload, status_code=response.status_code, headers=headers)
    return _upstream_error_response(response)


def _requested_markets(params: dict[str, str]) -> set[str]:
    return {value.strip() for value in str(params.get("markets", "")).split(",") if value.strip()}


def _featured_sport_odds_fallback(
    sport: str,
    event_id: str,
    params: dict[str, str],
    *,
    response_header: str,
) -> JSONResponse:
    """Fetch featured markets via /sports/{sport}/odds and return one exact event.

    The standard sport-level odds endpoint is the vendor's featured-market path.
    It is used only for h2h/spreads/totals when event-scoped endpoints reject the
    account. The response remains live vendor evidence; no bookmaker rows or
    probabilities are synthesized.
    """
    requested = _requested_markets(params)
    if not requested or not requested.issubset(CORE_EVENT_MARKETS):
        return JSONResponse(
            content={
                "ok": False,
                "code": "ODDS_API_EVENT_ENDPOINT_REQUIRED_FOR_NONCORE_MARKETS",
                "can_execute": False,
            },
            status_code=403,
        )

    allowed_keys = {"markets", "regions", "bookmakers", "dateFormat", "oddsFormat", "includeLinks", "includeSids"}
    fallback_params = {k: v for k, v in params.items() if k in allowed_keys}
    provider_alias, vendor_key = _vendor_key_entry()
    fallback_params["apiKey"] = vendor_key
    try:
        response = _http_get(f"{ODDS_API_BASE}/sports/{sport}/odds", fallback_params)
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RequestError):
        raise HTTPException(status_code=502, detail={"code": "ODDS_API_UPSTREAM_UNREACHABLE", "can_execute": False})
    try:
        payload = response.json()
    except ValueError:
        return _non_json_response(response, provider_alias=provider_alias)
    if not (200 <= response.status_code < 300):
        return _upstream_error_response(response, code="ODDS_API_FEATURED_ODDS_FALLBACK_ERROR")
    if not isinstance(payload, list):
        return JSONResponse(
            content={"ok": False, "code": "ODDS_API_FEATURED_ODDS_FALLBACK_INVALID", "can_execute": False},
            status_code=502,
            headers=_quota_headers(response),
        )
    event_payload = next((row for row in payload if isinstance(row, dict) and str(row.get("id")) == event_id), None)
    if event_payload is None:
        return JSONResponse(
            content={"ok": False, "code": "ODDS_API_FEATURED_ODDS_EVENT_NOT_FOUND", "can_execute": False},
            status_code=404,
            headers=_quota_headers(response),
        )
    headers = _quota_headers(response)
    headers[response_header] = "sport-featured-odds"
    degraded = {
        **event_payload,
        SOURCE_DEGRADATION_FIELD: SOURCE_DEGRADATION_CODES[response_header],
    }
    return JSONResponse(content=degraded, status_code=200, headers=headers)


def _core_market_inventory_fallback(sport: str, event_id: str, params: dict[str, str]) -> JSONResponse:
    fallback_params = dict(params)
    fallback_params.update({"markets": ",".join(sorted(CORE_EVENT_MARKETS)), "oddsFormat": "american"})
    return _featured_sport_odds_fallback(
        sport,
        event_id,
        fallback_params,
        response_header=MARKET_INVENTORY_FALLBACK_HEADER,
    )


def _require_regions_or_bookmakers(regions: Optional[str], bookmakers: Optional[str]) -> None:
    if not regions and not bookmakers:
        raise HTTPException(status_code=422, detail={"code": "REGIONS_OR_BOOKMAKERS_REQUIRED", "message": "Provide regions or bookmakers for this Odds API request.", "can_execute": False})


@app.get("/odds-api/health")
def health():
    return {
        "status": "ok", "service": "WOW_ODDS_API_CREDENTIAL_PROXY", "compute_provider": "RENDER",
        "vendor": "THE_ODDS_API_V4", "read_only": True,
        "vendor_key_configured": bool(_vendor_keys()),
        "vendor_key_alias_count": len(_vendor_keys()),
        "caller_bearer_auth_configured": bool(os.environ.get("WOW_ODDS_PROXY_ACTION_KEY")),
        "github_multiscout_oidc_enabled": True,
        "market_inventory_core_fallback_enabled": True,
        "event_core_odds_sport_fallback_enabled": True,
        "can_execute": False,
    }


@app.get("/odds-api/v4/sports", dependencies=[Depends(_require_proxy_action_key)])
def get_sports(all_sports: Optional[bool] = Query(None, alias="all")):
    """Return the upstream sport inventory so Scout coverage is not hard-coded."""
    return _proxy_get("/sports", _clean_params(all=all_sports))


@app.get("/odds-api/v4/sports/{sport}/events", dependencies=[Depends(_require_proxy_action_key)])
def get_events(
    sport: str = SportPath,
    date_format: Literal["iso", "unix"] = Query("iso", alias="dateFormat"),
    event_ids: Optional[str] = Query(None, alias="eventIds", pattern=r"^[A-Za-z0-9_-]+(?:,[A-Za-z0-9_-]+)*$", max_length=4096),
    commence_time_from: Optional[str] = Query(None, alias="commenceTimeFrom", max_length=64),
    commence_time_to: Optional[str] = Query(None, alias="commenceTimeTo", max_length=64),
    include_rotation_numbers: Optional[bool] = Query(None, alias="includeRotationNumbers"),
):
    params = _clean_params(dateFormat=date_format, eventIds=event_ids, commenceTimeFrom=commence_time_from, commenceTimeTo=commence_time_to, includeRotationNumbers=include_rotation_numbers)
    return _proxy_get(f"/sports/{sport}/events", params)


@app.get("/odds-api/v4/sports/{sport}/events/{event_id}/markets", dependencies=[Depends(_require_proxy_action_key)])
def get_event_markets(
    sport: str = SportPath, event_id: str = EventPath, regions: Optional[str] = _csv_query(),
    bookmakers: Optional[str] = _csv_query(), date_format: Literal["iso", "unix"] = Query("iso", alias="dateFormat"),
):
    global _market_inventory_unavailable_at
    _require_regions_or_bookmakers(regions, bookmakers)
    params = _clean_params(regions=regions, bookmakers=bookmakers, dateFormat=date_format)

    if _is_unavailable(_market_inventory_unavailable_at):
        return _core_market_inventory_fallback(sport, event_id, params)

    upstream_params = dict(params)
    provider_alias, vendor_key = _vendor_key_entry()
    upstream_params["apiKey"] = vendor_key
    try:
        response = _http_get(f"{ODDS_API_BASE}/sports/{sport}/events/{event_id}/markets", upstream_params)
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RequestError):
        raise HTTPException(status_code=502, detail={"code": "ODDS_API_UPSTREAM_UNREACHABLE", "can_execute": False})
    try:
        payload = response.json()
    except ValueError:
        return _non_json_response(response, provider_alias=provider_alias)
    if 200 <= response.status_code < 300:
        return JSONResponse(content=payload, status_code=response.status_code, headers=_quota_headers(response))
    if response.status_code in {401, 403}:
        _market_inventory_unavailable_at = _mark_unavailable()
        return _core_market_inventory_fallback(sport, event_id, params)
    return _upstream_error_response(response)


@app.get("/odds-api/v4/sports/{sport}/events/{event_id}/odds", dependencies=[Depends(_require_proxy_action_key)])
def get_event_odds(
    sport: str = SportPath, event_id: str = EventPath,
    markets: str = Query(..., pattern=r"^[A-Za-z0-9_]+(?:,[A-Za-z0-9_]+)*$", max_length=4096),
    regions: Optional[str] = _csv_query(), bookmakers: Optional[str] = _csv_query(),
    date_format: Literal["iso", "unix"] = Query("iso", alias="dateFormat"),
    odds_format: Literal["decimal", "american"] = Query("american", alias="oddsFormat"),
    include_links: Optional[bool] = Query(None, alias="includeLinks"), include_sids: Optional[bool] = Query(None, alias="includeSids"),
    include_bet_limits: Optional[bool] = Query(None, alias="includeBetLimits"),
    include_rotation_numbers: Optional[bool] = Query(None, alias="includeRotationNumbers"),
    include_multipliers: Optional[bool] = Query(None, alias="includeMultipliers"),
):
    global _event_odds_unavailable_for_core_at
    _require_regions_or_bookmakers(regions, bookmakers)
    params = _clean_params(markets=markets, regions=regions, bookmakers=bookmakers, dateFormat=date_format, oddsFormat=odds_format, includeLinks=include_links, includeSids=include_sids, includeBetLimits=include_bet_limits, includeRotationNumbers=include_rotation_numbers, includeMultipliers=include_multipliers)
    requested = _requested_markets(params)
    is_core_only = bool(requested) and requested.issubset(CORE_EVENT_MARKETS)

    if is_core_only and _is_unavailable(_event_odds_unavailable_for_core_at):
        return _featured_sport_odds_fallback(
            sport,
            event_id,
            params,
            response_header=EVENT_ODDS_FALLBACK_HEADER,
        )

    upstream_params = dict(params)
    provider_alias, vendor_key = _vendor_key_entry()
    upstream_params["apiKey"] = vendor_key
    try:
        response = _http_get(f"{ODDS_API_BASE}/sports/{sport}/events/{event_id}/odds", upstream_params)
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RequestError):
        raise HTTPException(status_code=502, detail={"code": "ODDS_API_UPSTREAM_UNREACHABLE", "can_execute": False})
    try:
        payload = response.json()
    except ValueError:
        return _non_json_response(response, provider_alias=provider_alias)
    if 200 <= response.status_code < 300:
        return JSONResponse(content=payload, status_code=response.status_code, headers=_quota_headers(response))

    if is_core_only and response.status_code in {401, 403}:
        _event_odds_unavailable_for_core_at = _mark_unavailable()
        return _featured_sport_odds_fallback(
            sport,
            event_id,
            params,
            response_header=EVENT_ODDS_FALLBACK_HEADER,
        )

    return _upstream_error_response(response)
