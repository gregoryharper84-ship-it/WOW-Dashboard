#!/usr/bin/env python3
"""One-shot authenticated NBA acceptance dry-run against production.

Posts a real pregame score-team-event-request (can_execute=false contract) and
runs team-event / basketball certification replay routes. Stdlib only. Prints
marker-wrapped JSON for Render log capture. Never logs the Action API key.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any


BASE = (
    os.environ.get("WOW_ENGINE_BASE_URL", "").strip()
    or "https://wow-governed-probability-engine.onrender.com"
).rstrip("/")

# Frozen scheduled pregame used for post-ESPN-auth producer-bound proof.
NBA_ROW = {
    "research_run_id": "v17-acceptance-nba-dryrun-20261205",
    "objective_lane": "OUTRIGHT_WIN_PROBABILITY",
    "sport": "NBA",
    "league": "NBA",
    "event_key": "NBA:espn-401909452",
    "event_state": "PREGAME",
    "event_date": "2026-12-05",
    "timezone": "America/New_York",
    "price_required_for_objective": False,
    "event_start_time_utc": "2026-12-06T00:30:00Z",
    "home_team": "espn-8",
    "away_team": "espn-2",
}

ENDPOINTS = (
    (
        "score_team_event_request",
        "/score-team-event-request",
        {"rows": [NBA_ROW]},
    ),
    (
        "team_event_certification_replay",
        "/internal/v17/team-event-certification-replay",
        {},
    ),
    (
        "basketball_team_event_certification_replay",
        "/internal/v17/basketball-team-event-certification-replay",
        {},
    ),
)


def _post(path: str, payload: dict[str, Any], token: str) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "wow-nba-acceptance-dryrun/1.0",
            "X-WOW-Request-ID": "nba-acceptance-dryrun-20261205",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            raw = resp.read().decode("utf-8", "replace")
            parsed: Any
            try:
                parsed = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                parsed = {"raw_text": raw[:4000]}
            return {"http_status": int(resp.status), "body": parsed, "error": None}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if hasattr(exc, "read") else ""
        parsed: Any
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = {"raw_text": raw[:4000]}
        return {
            "http_status": int(getattr(exc, "code", 0) or 0),
            "body": parsed,
            "error": f"HTTPError:{type(exc).__name__}",
        }
    except Exception as exc:  # noqa: BLE001 - one-shot receipt; surface any failure
        return {
            "http_status": None,
            "body": None,
            "error": f"{type(exc).__name__}:{exc}",
        }


def main() -> int:
    token = str(os.environ.get("WOW_ACTION_API_KEY", "")).strip()
    out: dict[str, Any] = {
        "can_execute": False,
        "base_url": BASE,
        "presence": {"WOW_ACTION_API_KEY": bool(token)},
        "event": {
            "event_key": NBA_ROW["event_key"],
            "home_team": NBA_ROW["home_team"],
            "away_team": NBA_ROW["away_team"],
            "event_start_time_utc": NBA_ROW["event_start_time_utc"],
            "event_date": NBA_ROW["event_date"],
        },
        "calls": {},
    }
    if not token:
        out["error"] = "WOW_ACTION_API_KEY_MISSING_ON_CRON"
        print("NBA_ACCEPTANCE_DRY_RUN_RESULT_START")
        print(json.dumps(out, sort_keys=True))
        print("NBA_ACCEPTANCE_DRY_RUN_RESULT_END")
        return 2

    for name, path, payload in ENDPOINTS:
        out["calls"][name] = _post(path, payload, token)

    score = out["calls"].get("score_team_event_request") or {}
    score_body = score.get("body")
    if isinstance(score_body, dict):
        out["score_can_execute"] = score_body.get("can_execute")
        rows = score_body.get("rows")
        if isinstance(rows, list) and rows:
            first = rows[0] if isinstance(rows[0], dict) else {}
            out["score_row_summary"] = {
                "terminal_status": first.get("terminal_status"),
                "code": first.get("code"),
                "blockers": first.get("blockers"),
                "probability_publishable": first.get("probability_publishable"),
                "can_execute": first.get("can_execute"),
                "event_decision": first.get("event_decision"),
            }

    print("NBA_ACCEPTANCE_DRY_RUN_RESULT_START")
    print(json.dumps(out, sort_keys=True, default=str))
    print("NBA_ACCEPTANCE_DRY_RUN_RESULT_END")
    # Exit 0 even on HELD/typed blockers — those are valid acceptance receipts.
    return 0


if __name__ == "__main__":
    sys.exit(main())
