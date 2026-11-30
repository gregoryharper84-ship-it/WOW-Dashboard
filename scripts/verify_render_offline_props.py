#!/usr/bin/env python3
"""Authenticated smoke checks for the Render offline V3 prop routes.

Usage:
  WOW_RENDER_BASE_URL=http://127.0.0.1:8000 WOW_ACTION_API_KEY=... \
    python3 scripts/verify_render_offline_props.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


NBA = {
    "sport": "nba",
    "market": "player-points",
    "line": 20.5,
    "features": {
        "prior_5g_avg": 24.4,
        "prior_10g_avg": 21.1,
        "prior_5g_minutes": 33.9,
        "prior_5g_fga": 13.3,
        "is_home": 1,
        "opp_overall_def_edge": 0.5,
        "pm_zone_edge": 0.50,
    },
}
NFL = {
    "sport": "nfl",
    "market": "passing-yards",
    "line": 245.5,
    "features": {
        "prior_5g_avg": 265.0,
        "prior_4g_opp_share": 1.85,
        "prior_4g_target_carry_share": 0.0,
        "opp_overall_def_edge": 0.25,
    },
}


def call(base: str, path: str, *, token: str | None = None, payload: dict | None = None) -> tuple[int, dict]:
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    request = Request(f"{base.rstrip('/')}{path}", headers=headers, data=body, method="POST" if body else "GET")
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except json.JSONDecodeError:
            body = {"detail": str(exc)}
        return exc.code, body
    except URLError as exc:
        raise RuntimeError(f"runtime unavailable: {exc.reason}") from exc


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.getenv("WOW_RENDER_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--token", default=os.getenv("WOW_ACTION_API_KEY"))
    args = parser.parse_args()
    if not args.token:
        parser.error("WOW_ACTION_API_KEY or --token is required")

    checks: list[tuple[str, bool, str]] = []
    status, _ = call(args.base_url, "/api/v17/offline-props/health")
    checks.append(("missing authentication rejected", status == 401, str(status)))
    status, _ = call(args.base_url, "/api/v17/offline-props/health", token="invalid-token")
    checks.append(("invalid authentication rejected", status == 401, str(status)))

    status, health = call(args.base_url, "/api/v17/offline-props/health", token=args.token)
    checks.append(("authenticated health", status == 200 and health.get("enrolled") is True, str(status)))
    checks.append(("health governance", health.get("can_execute") is False and health.get("terminal_authority") == "V17_TERMINAL_REDUCER", "contract"))

    for name, payload, expected_market in (
        ("NBA player-points", NBA, "player-points"),
        ("NFL passing-yards", NFL, "passing-yards"),
    ):
        status, result = call(args.base_url, "/api/v17/offline-props/score", token=args.token, payload=payload)
        checks.append((name, status == 200 and result.get("market") == expected_market, str(status)))

    held = {"sport": "nba", "market": "player-fta", "line": 4.5, "features": {"prior_10g_avg": 4.8}}
    status, _ = call(args.base_url, "/api/v17/offline-props/score", token=args.token, payload=held)
    checks.append(("held NBA player-fta rejected", status == 403, str(status)))

    for name, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}: {name} ({detail})")
    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
