#!/usr/bin/env python3
"""Thin authenticated NFL prop probe against governed production.

Purpose
-------
Score a current upcoming NFL prop slate through the governed
``/score-pick-request`` Action route, read the exact reconciliation identity
(``rows_in == rows_completed + rows_held + rows_rejected``) plus every row's
terminal state, and record the deployed SHA observed from ``/health``.

This is a probe, not a pipeline. It does not discover events, match team
labels, or build scoring rows; the caller supplies rows that are ready to
score. When rows still carry an ESPN provider alias, the probe resolves each
line once through the authenticated ``/v17/nfl-event-identity/resolve`` route
and rewrites it to the canonical ``{season}_{week:02d}_{away}_{home}`` id.

Render deploy history and logs are out of scope: the SHA comes from ``/health``,
the receipt needs one credential, and its outcome rests on engine evidence
alone.

Request file
------------
``--request-file`` is JSON with ``can_execute: false`` and a non-empty
``rows`` list; ``request_id`` is optional and names the score batches. Each
row needs ``row_key``, ``player``, ``event_start_time``, ``sport``,
``stat_type``, ``line`` and ``direction``. ``event_id`` is optional: the
authenticated resolver binds player + kickoff + opponent to canonical identity.
``row_key`` must end with ``-MORE`` or ``-LESS`` to match ``direction``.
``event_id`` may be an ESPN provider alias (digits) or a canonical NFL id.
Rows may use only fields accepted by the governed ``PickRequestRow`` model;
unknown fields stop with ``SLATE_FILE_INVALID`` before any identity or score
request. The receipt stores the SHA-256 hash and byte count of the request
file, plus the deployed SHA and service URL used.

Fail-closed design
------------------
* ``WOW_ACTION_API_KEY`` is checked before any network call. If it is absent
  the script writes a typed ``MISSING_CREDENTIAL`` receipt and exits ``2``. It
  never fabricates a pass, never scores a synthetic row, and never substitutes
  placeholder data for missing evidence.
* ``/health`` must report a non-empty ``deployed_sha``. A missing SHA stops
  with ``DEPLOYED_SHA_MISSING`` and exit ``5`` before any authenticated call,
  because evidence cannot be tied to the serving commit.
* Event identity is resolved before scoring. Only a ``PASS`` resolution that
  carries a canonical id may reach ``/score-pick-request``; every other row is
  a typed hold, and a slate with no resolved rows stops with
  ``EVENT_IDENTITY_UNRESOLVED`` and exit ``3``.
* ``can_execute`` must be ``false`` in every response; a non-false value aborts
  the run.
* The receipt always carries ``production_verified: false`` with
  ``disposition: PRODUCTION_NOT_VERIFIED``. Capturing evidence is not
  independent acceptance, and this script cannot grant it.

Usage
-----
    # Nothing happens without the credential (typed receipt, exit 2):
    python staged_nfl_prop_replay.py --request-file rows.json

    # Offline contract check, no network:
    python staged_nfl_prop_replay.py --self-test

    # Resolve event identity but never POST to /score-pick-request:
    python staged_nfl_prop_replay.py --request-file rows.json --dry-run

    # Full probe once the owner supplies the credential:
    WOW_ACTION_API_KEY=... \
      python staged_nfl_prop_replay.py --request-file rows.json

Environment
-----------
WOW_ACTION_API_KEY              governed Action bearer (required)
WOW_SERVICE_URL                 default https://wow-governed-probability-engine.onrender.com
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_SERVICE_URL = "https://wow-governed-probability-engine.onrender.com"

SCORE_ENDPOINT = "/score-pick-request"
IDENTITY_ENDPOINT = "/v17/nfl-event-identity/resolve"
HEALTH_ENDPOINT = "/health"

BATCH_SIZE = 6
IDENTITY_BATCH_SIZE = 50
# The governed NFL canonical id is `{season}_{week:02d}_{away}_{home}` (for
# example `2026_09_IND_KC`). `WOW:NFL:...` appears in older fixtures but is not
# accepted by the NFL scoring boundary, and a raw ESPN id is only an alias.
CANONICAL_NFL_EVENT_RE = re.compile(r"^\d{4}_\d{2}_[A-Z0-9]{2,3}_[A-Z0-9]{2,3}$")
TERMINAL_STATES = frozenset({"COMPLETED", "HELD", "REJECTED"})
MINIMAL_DIRECTIONS = frozenset({"MORE", "LESS"})
# Top-level fields accepted by PickRequestRow (model_config extra="forbid").
SCORING_ROW_FIELDS = frozenset(
    {
        "row_key",
        "event_id",
        "event_start_time",
        "sport",
        "player",
        "stat_type",
        "line",
        "direction",
        "evidence",
        "source_type",
        "platform",
        "league",
        "opponent",
        "source_capture_timestamp",
        "seed",
        "money_lane_status",
        "market_side_a",
        "market_side_b",
    }
)
REQUIRED_ROW_KEYS = (
    "row_key",
    "player",
    "event_start_time",
    "sport",
    "stat_type",
    "line",
    "direction",
)


class TypedExit(RuntimeError):
    """A typed, receipt-bearing stop - never a silent success."""

    def __init__(self, code: str, detail: str, exit_code: int) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.exit_code = exit_code


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def utc_iso(moment: datetime.datetime | None = None) -> str:
    value = moment or utc_now()
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: Any = None,
    timeout: int = 120,
) -> tuple[int, Any]:
    """Return (status, parsed-or-text). Transport errors raise TypedExit."""
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {"User-Agent": "wow-staged-nfl-prop-replay", "Accept": "application/json"}
    request_headers.update(headers or {})
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TypedExit("TRANSPORT_FAILURE", f"{url}: {type(exc).__name__}", 5) from exc
    try:
        return status, json.loads(raw or b"{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, raw.decode("utf-8", "replace")[:2000]


def action_answer(status: int, body: Any, *, what: str) -> Any:
    if status == 401:
        raise TypedExit(
            "CREDENTIAL_REJECTED",
            f"{what}: HTTP 401 - WOW_ACTION_API_KEY was rejected by production",
            3,
        )
    if status >= 400:
        raise TypedExit("PRODUCTION_REJECTED", f"{what}: HTTP {status} {str(body)[:400]}", 3)
    return body


# ---------------------------------------------------------------------------
# Phase 0 - credential gate (runs before any network call)
# ---------------------------------------------------------------------------
def credential_gate() -> dict[str, str]:
    action_key = str(os.environ.get("WOW_ACTION_API_KEY") or "").strip()
    if not action_key:
        raise TypedExit(
            "MISSING_CREDENTIAL",
            "Missing required credential(s): WOW_ACTION_API_KEY",
            2,
        )
    return {"action": action_key}


# ---------------------------------------------------------------------------
# Phase 1 - scoring-ready rows from the request file
# ---------------------------------------------------------------------------
def load_rows_with_fingerprint(request_file: str) -> tuple[dict[str, Any], dict[str, Any]]:
    path = Path(request_file)
    if not path.is_file():
        raise TypedExit("SLATE_FILE_MISSING", f"request file not found: {request_file}", 3)
    try:
        raw = path.read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TypedExit("SLATE_FILE_INVALID", f"{request_file}: {exc}", 3) from exc
    if not isinstance(document, dict):
        raise TypedExit("SLATE_FILE_INVALID", "request file must be a JSON object", 3)
    if document.get("can_execute") is not False:
        raise TypedExit("SLATE_FILE_INVALID", "request file can_execute must be explicitly false", 3)
    rows = document.get("rows")
    if not isinstance(rows, list) or not rows:
        raise TypedExit("SLATE_FILE_INVALID", "request file rows must be a non-empty list", 3)
    seen_row_keys: set[str] = set()
    for index, row in enumerate(rows):
        where = f"rows[{index}]"
        if not isinstance(row, dict):
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: row must be an object", 3)
        for key in REQUIRED_ROW_KEYS:
            value = row.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                raise TypedExit("SLATE_FILE_INVALID", f"{where}: {key} is required", 3)
        unknown_fields = sorted(set(row) - SCORING_ROW_FIELDS)
        if unknown_fields:
            raise TypedExit(
                "SLATE_FILE_INVALID",
                f"{where}: fields not accepted by PickRequestRow: {', '.join(unknown_fields)}",
                3,
            )
        direction = row.get("direction")
        if direction not in MINIMAL_DIRECTIONS:
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: direction must be MORE or LESS", 3)
        row_key = str(row["row_key"]).strip()
        if str(row["row_key"]) != row_key:
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: row_key must not have surrounding whitespace", 3)
        if not row_key.endswith(f"-{direction}") or len(row_key) <= len(direction) + 1:
            raise TypedExit(
                "SLATE_FILE_INVALID", f"{where}: row_key must end with -{direction}", 3
            )
        if row_key in seen_row_keys:
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: duplicate row_key {row_key}", 3)
        seen_row_keys.add(row_key)
        for key in ("sport", "player", "event_start_time", "stat_type"):
            if not isinstance(row[key], str):
                raise TypedExit("SLATE_FILE_INVALID", f"{where}: {key} must be a string", 3)
        if "event_id" in row and not isinstance(row["event_id"], str):
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: event_id must be a string when supplied", 3)
        try:
            kickoff = datetime.datetime.fromisoformat(row["event_start_time"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: event_start_time must be ISO-8601", 3) from exc
        if kickoff.tzinfo is None or kickoff.utcoffset() is None:
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: event_start_time must include an explicit timezone", 3)
        if row.get("opponent") is not None and not isinstance(row["opponent"], str):
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: invalid opponent", 3)
        identity_fields(row)
        if isinstance(row["line"], bool) or not isinstance(row["line"], (int, float)):
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: line must be a number", 3)
        if row.get("can_execute") not in (None, False):
            raise TypedExit("SLATE_FILE_INVALID", f"{where}: row can_execute must be false", 3)
    fingerprint = {
        "request_file": str(path),
        "request_file_bytes": len(raw),
        "request_file_sha256": hashlib.sha256(raw).hexdigest(),
    }
    return document, fingerprint


def load_rows(request_file: str) -> dict[str, Any]:
    return load_rows_with_fingerprint(request_file)[0]


def is_canonical_nfl_event_id(value: Any) -> bool:
    return bool(CANONICAL_NFL_EVENT_RE.fullmatch(str(value or "").strip().upper()))


def provider_alias(value: Any) -> str | None:
    """Return the ESPN alias inside a row event id; canonical ids have none."""
    text = str(value or "").strip()
    return text if text.isdigit() else None


def identity_fields(row: dict[str, Any]) -> tuple[str, datetime.datetime, str, str]:
    event_id = (row.get("event_id") or "").strip().upper()
    if event_id and not (provider_alias(event_id) or is_canonical_nfl_event_id(event_id)):
        raise TypedExit("SLATE_FILE_INVALID", "unsupported NFL event id", 3)
    return (
        row["player"].strip().casefold(),
        datetime.datetime.fromisoformat(row["event_start_time"].replace("Z", "+00:00")),
        (row.get("opponent") or "").strip().casefold(),
        event_id,
    )


def line_identity_key(row: dict[str, Any]) -> str:
    """The line a scoring row belongs to: ``{line_key}-{direction}`` minus direction."""
    return str(row.get("row_key") or "").rsplit("-", 1)[0]


def resolve_event_identities(
    *, base: str, action_key: str, rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Rewrite provider aliases to provider-verified canonical NFL event ids.

    Returns ``(scoring_rows, holds, resolution_receipts)``. Only a ``PASS``
    resolution carrying a canonical id may reach ``/score-pick-request``; every
    other row is a typed hold so a real run is not silently converted into a
    slate of ``PROP_EVENT_IDENTITY_UNRESOLVED`` scoring rejections. Each line is
    resolved once under its own line key, and both directions of that line
    receive the same answer, so a slate costs one lookup per line.
    """
    headers = {"Authorization": f"Bearer {action_key}"}
    lines: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        lines.setdefault(line_identity_key(row), []).append(row)
    pending = []
    for key, group in lines.items():
        if len({identity_fields(row) for row in group}) != 1:
            raise TypedExit("EVENT_IDENTITY_CONFLICT", f"{key}: conflicting line identities", 3)
        pending.append(group[0])

    receipts: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(pending), IDENTITY_BATCH_SIZE):
        chunk = pending[offset : offset + IDENTITY_BATCH_SIZE]
        number = offset // IDENTITY_BATCH_SIZE + 1
        status, body = http_json(
            f"{base}{IDENTITY_ENDPOINT}",
            method="POST",
            headers=headers,
            payload={
                "rows": [
                    {
                        "row_key": line_identity_key(row),
                        "player": row["player"],
                        "event_start_time": row["event_start_time"],
                        "opponent": row.get("opponent") or None,
                        "provider_event_id": provider_alias(row.get("event_id")),
                        "current_event_id": (
                            row.get("event_id")
                            if is_canonical_nfl_event_id(row.get("event_id"))
                            else None
                        ),
                    }
                    for row in chunk
                ]
            },
            timeout=180,
        )
        if status == 404:
            raise TypedExit(
                "IDENTITY_ROUTE_UNAVAILABLE",
                f"{IDENTITY_ENDPOINT} is not mounted on the deployed runtime (HTTP 404); "
                "refusing to send unresolved provider aliases to scoring",
                3,
            )
        if status == 401:
            raise TypedExit(
                "CREDENTIAL_REJECTED",
                f"identity batch {number}: HTTP 401 - WOW_ACTION_API_KEY was rejected by production",
                3,
            )
        if status >= 400:
            raise TypedExit(
                "IDENTITY_REQUEST_REJECTED",
                f"identity batch {number}: HTTP {status} {str(body)[:400]}",
                3,
            )
        if not isinstance(body, dict):
            raise TypedExit("IDENTITY_INVALID", f"identity batch {number}: non-object response", 3)
        if body.get("can_execute") is not False:
            raise TypedExit(
                "CAN_EXECUTE_INVARIANT_FAILED",
                f"identity batch {number}: can_execute was not false",
                4,
            )
        returned = body.get("rows") or []
        if len(returned) != len(chunk):
            raise TypedExit(
                "IDENTITY_RECONCILIATION_FAILED",
                f"identity batch {number}: sent {len(chunk)} rows, received {len(returned)}",
                4,
            )
        for item in returned:
            if not isinstance(item, dict) or not item.get("row_key"):
                raise TypedExit("IDENTITY_INVALID", f"identity batch {number}: malformed row", 3)
            receipts[str(item["row_key"])] = item

    resolved: list[dict[str, Any]] = []
    holds: list[dict[str, Any]] = []
    resolution_receipts: list[dict[str, Any]] = []
    for key, group in lines.items():
        receipt = receipts.get(key) or {}
        canonical = str(receipt.get("canonical_event_id") or "").strip().upper()
        resolution_receipts.append(
            {
                "row_key": key,
                "directions": len(group),
                "player": group[0].get("player"),
                "source_event_id_alias": group[0].get("event_id") or None,
                "canonical_event_id": receipt.get("canonical_event_id"),
                "provider_event_ids": receipt.get("provider_event_ids"),
                "status": receipt.get("status") or "MISSING",
                "code": receipt.get("code"),
                "can_execute": False,
            }
        )
        if receipt.get("status") == "PASS" and is_canonical_nfl_event_id(canonical):
            resolved.extend({**row, "event_id": canonical} for row in group)
            continue
        holds.extend(
            {
                "row_key": row.get("row_key"),
                "player": row.get("player"),
                "event_id": row.get("event_id") or None,
                "code": str(receipt.get("code") or "IDENTITY_RESPONSE_INVALID"),
                "terminal_status": "HELD",
                "model_evaluated": False,
                "probability_publishable": False,
                "can_execute": False,
            }
            for row in group
        )
    return resolved, holds, resolution_receipts


# ---------------------------------------------------------------------------
# Phase 2 - governed scoring and reconciliation
# ---------------------------------------------------------------------------
def score_batches(
    *, base: str, action_key: str, request_id: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    headers = {"Authorization": f"Bearer {action_key}"}
    batches: list[dict[str, Any]] = []
    for offset in range(0, len(rows), BATCH_SIZE):
        chunk = rows[offset : offset + BATCH_SIZE]
        number = offset // BATCH_SIZE + 1
        payload = {"request_id": f"{request_id}-{number:02d}", "rows": chunk}
        status, body = http_json(
            f"{base}{SCORE_ENDPOINT}", method="POST", headers=headers, payload=payload, timeout=300
        )
        body = action_answer(status, body, what=f"score batch {number}")
        if not isinstance(body, dict):
            raise TypedExit("SCORING_INVALID", f"batch {number}: non-object response", 4)
        if body.get("can_execute") is not False:
            raise TypedExit(
                "CAN_EXECUTE_INVARIANT_FAILED", f"batch {number}: can_execute was not false", 4
            )
        returned = body.get("rows") or []
        if len(returned) != len(chunk):
            raise TypedExit(
                "BATCH_RECONCILIATION_FAILED",
                f"batch {number}: sent {len(chunk)} rows, received {len(returned)}",
                4,
            )
        batches.append(body)
        if offset + BATCH_SIZE < len(rows):
            time.sleep(0.5)
    return batches


def reconcile(batches: list[dict[str, Any]]) -> dict[str, Any]:
    outcomes: list[dict[str, Any]] = []
    for batch in batches:
        outcomes.extend(batch.get("rows") or [])
    completed = sum(1 for row in outcomes if row.get("terminal_status") == "COMPLETED")
    held = sum(1 for row in outcomes if row.get("terminal_status") == "HELD")
    rejected = sum(1 for row in outcomes if row.get("terminal_status") == "REJECTED")
    unknown = [
        row.get("row_key")
        for row in outcomes
        if str(row.get("terminal_status") or "") not in TERMINAL_STATES
    ]
    rows_in = len(outcomes)
    balanced = rows_in == completed + held + rejected
    server_flags = [batch.get("reconciliation_pass") for batch in batches]
    terminal = [
        {
            "row_key": row.get("row_key"),
            "terminal_status": row.get("terminal_status"),
            "terminal_label": row.get("terminal_label"),
            "code": row.get("code"),
            "model_evaluated": row.get("model_evaluated"),
            "rank_eligible": row.get("rank_eligible"),
            "probability_publishable": row.get("probability_publishable"),
            "can_execute": row.get("can_execute"),
        }
        for row in outcomes
    ]
    return {
        "rows_in": rows_in,
        "rows_completed": completed,
        "rows_held": held,
        "rows_rejected": rejected,
        "balanced": balanced,
        "server_reconciliation_flags": server_flags,
        "rows_without_terminal_state": unknown,
        "terminal_states": terminal,
        "model_evaluated_rows": sum(1 for row in outcomes if row.get("model_evaluated") is True),
        "can_execute": False,
    }


# ---------------------------------------------------------------------------
# Receipt
# ---------------------------------------------------------------------------
def write_receipt(path: Path, receipt: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def base_receipt(status: str) -> dict[str, Any]:
    return {
        "receipt_type": "WOW_NFL_PROP_REPLAY",
        "generated_at": utc_iso(),
        "status": status,
        "production_verified": False,
        "disposition": "PRODUCTION_NOT_VERIFIED",
        "independent_acceptance_required": True,
        "scoring_performed": False,
        "can_execute": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def require_deployed_sha(health: Any) -> str:
    """Fail closed when /health does not name the serving commit."""
    value = health.get("deployed_sha") if isinstance(health, dict) else None
    sha = value.strip() if isinstance(value, str) else ""
    if not sha:
        raise TypedExit(
            "DEPLOYED_SHA_MISSING",
            "/health did not report deployed_sha; evidence cannot be tied to the serving commit",
            5,
        )
    return sha


def run(args: argparse.Namespace) -> dict[str, Any]:
    out_dir = Path(args.out_dir)
    receipt_path = out_dir / "replay-receipt.json"
    receipt = base_receipt("STARTED")

    # Gate first: no network traffic, no scoring, no fake pass.
    keys = credential_gate()
    service_url = str(os.environ.get("WOW_SERVICE_URL") or DEFAULT_SERVICE_URL).rstrip("/")

    status, health = http_json(f"{service_url}{HEALTH_ENDPOINT}", timeout=60)
    receipt["health"] = {
        "http": status,
        "observed_at": utc_iso(),
        "deployed_sha": health.get("deployed_sha") if isinstance(health, dict) else None,
        "runtime_generation": health.get("runtime_generation") if isinstance(health, dict) else None,
        "status": health.get("status") if isinstance(health, dict) else None,
    }
    # Refuse to spend authenticated calls on a deployment whose SHA is unknown.
    try:
        deployed_sha = require_deployed_sha(receipt["health"])
    except TypedExit as exc:
        receipt["status"] = exc.code
        receipt["reason"] = exc.detail
        write_receipt(receipt_path, receipt)
        raise
    receipt["health"]["deployed_sha"] = deployed_sha

    document, fingerprint = load_rows_with_fingerprint(args.request_file)
    rows = document["rows"]
    receipt["inputs"] = {
        **fingerprint,
        "deployed_sha": deployed_sha,
        "service_url": service_url,
    }
    receipt["slate"] = {
        "request_id": document.get("request_id"),
        "rows": len(rows),
        "lines": len({line_identity_key(row) for row in rows}),
    }

    # Rows may carry a raw provider alias, which the scorer accepts only when
    # its own hydrate re-proves it. Resolve first so every scored row already
    # carries the canonical id form.
    prepared, identity_holds, identity_receipts = resolve_event_identities(
        base=service_url,
        action_key=keys["action"],
        rows=rows,
    )
    receipt["event_identity"] = {
        "endpoint": IDENTITY_ENDPOINT,
        "accepted_scoring_form": "{season}_{week:02d}_{away}_{home}",
        "rows_in": len(rows),
        "rows_resolved": len(prepared),
        "rows_blocked": len(identity_holds),
        "resolutions": identity_receipts,
        "can_execute": False,
    }
    receipt["identity_holds"] = identity_holds
    receipt["prepared_rows"] = len(prepared)

    if not prepared:
        receipt["status"] = "EVENT_IDENTITY_UNRESOLVED"
        receipt["reason"] = (
            "every slate row failed provider-verified NFL event identity; nothing was scored "
            "and no raw alias was forwarded to the scorer"
        )
        write_receipt(receipt_path, receipt)
        raise TypedExit("EVENT_IDENTITY_UNRESOLVED", receipt["reason"], 3)

    if args.dry_run:
        receipt["status"] = "DRY_RUN_PREPARED_NO_SCORING"
        receipt["prepared_sample"] = prepared[:10]
        write_receipt(receipt_path, receipt)
        return receipt

    batches = score_batches(
        base=service_url,
        action_key=keys["action"],
        request_id=str(document.get("request_id") or "wow-nfl-prop-replay"),
        rows=prepared,
    )
    receipt["scoring_performed"] = True
    reconciliation = reconcile(batches)
    receipt["reconciliation"] = reconciliation

    if not reconciliation["balanced"]:
        receipt["status"] = "RECONCILIATION_FAILED"
        receipt["reason"] = (
            f"rows_in {reconciliation['rows_in']} != "
            f"{reconciliation['rows_completed']} + {reconciliation['rows_held']} + "
            f"{reconciliation['rows_rejected']}"
        )
        write_receipt(receipt_path, receipt)
        raise TypedExit("RECONCILIATION_FAILED", receipt["reason"], 4)
    if reconciliation["rows_without_terminal_state"]:
        receipt["status"] = "NON_TERMINAL_ROWS_PRESENT"
        write_receipt(receipt_path, receipt)
        raise TypedExit("NON_TERMINAL_ROWS_PRESENT", "row(s) lacked a terminal state", 4)

    # Engine evidence decides the outcome: every row is accounted for and
    # terminal, `can_execute` was false throughout, and /health named the SHA
    # that served the run.
    receipt["status"] = "EVIDENCE_CAPTURED"
    receipt["next"] = (
        "Independent acceptance against the deployed SHA is still required; this receipt is "
        "evidence capture, not certification."
    )
    write_receipt(receipt_path, receipt)
    return receipt


# ---------------------------------------------------------------------------
# Offline self-test - contract checks only, no network, no credentials
# ---------------------------------------------------------------------------
def self_test() -> int:
    failures: list[str] = []
    tally = {"checks": 0}

    def check(condition: bool, label: str) -> None:
        tally["checks"] += 1
        if not condition:
            failures.append(label)

    saved_env = dict(os.environ)
    try:
        os.environ.pop("WOW_ACTION_API_KEY", None)
        os.environ["RENDER_API_KEY"] = "y"
        try:
            credential_gate()
            check(False, "credential gate must raise when the action key is absent")
        except TypedExit as exc:
            check(
                exc.code == "MISSING_CREDENTIAL" and exc.exit_code == 2,
                "typed MISSING_CREDENTIAL (Render key alone is not a credential)",
            )
        os.environ["WOW_ACTION_API_KEY"] = "x"
        check(credential_gate() == {"action": "x"}, "action key alone satisfies the gate")
    finally:
        os.environ.clear()
        os.environ.update(saved_env)

    check(
        require_deployed_sha({"deployed_sha": " 3e2a46d9 "}) == "3e2a46d9",
        "deployed SHA is trimmed",
    )
    for label, block in (
        ("absent", {}),
        ("null", {"deployed_sha": None}),
        ("blank", {"deployed_sha": "   "}),
    ):
        try:
            require_deployed_sha(block)
            check(False, f"missing deployed SHA must stop ({label})")
        except TypedExit as exc:
            check(
                exc.code == "DEPLOYED_SHA_MISSING" and exc.exit_code == 5,
                f"typed DEPLOYED_SHA_MISSING ({label})",
            )

    # Drive the real run() offline; only the transport is faked.
    module = sys.modules[__name__]
    original_http_json = module.http_json
    canonical_by_alias = {"401999001": "2026_17_CHI_SEA", "401999002": "2026_17_BUF_MIA"}
    action_secret = "selftest-action-key-7f3c2b9e"

    def drive_run(
        health_response: dict[str, Any],
        *,
        call_main: bool = False,
        missing_request: bool = False,
        schedule_only: bool = False,
    ) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        stats = {"identity_calls": 0, "identity_rows_sent": 0, "score_calls": 0, "scored_rows": []}

        def fake_http_json(url, *, method="GET", headers=None, payload=None, timeout=120):
            if url.endswith(HEALTH_ENDPOINT):
                return 200, health_response
            if url.endswith(IDENTITY_ENDPOINT):
                stats["identity_calls"] += 1
                sent = payload["rows"]
                stats["identity_rows_sent"] += len(sent)
                returned = []
                for item in sent:
                    alias = str(item.get("provider_event_id"))
                    if schedule_only:
                        assert item["provider_event_id"] is None and item["current_event_id"] is None
                        alias = "401999001"
                    returned.append(
                        {
                            "row_key": item["row_key"],
                            "status": "PASS",
                            "canonical_event_id": canonical_by_alias[alias],
                            "provider_event_ids": [alias],
                            "identity_binding_status": "VERIFIED_PROVIDER_TO_CANONICAL",
                            "can_execute": False,
                        }
                    )
                return 200, {"can_execute": False, "rows": returned}
            if url.endswith(SCORE_ENDPOINT):
                stats["score_calls"] += 1
                sent = payload["rows"]
                stats["scored_rows"].extend(sent)
                return 200, {
                    "can_execute": False,
                    "reconciliation_pass": True,
                    "rows": [
                        {
                            "row_key": row["row_key"],
                            "terminal_status": "COMPLETED",
                            "can_execute": False,
                            "model_evaluated": True,
                        }
                        for row in sent
                    ],
                }
            raise AssertionError(f"unexpected call in offline run(): {url}")

        def row(row_key: str, event_id: str, player: str) -> dict[str, Any]:
            return {
                "row_key": row_key,
                "event_id": event_id,
                "event_start_time": "2026-12-27T18:00:00Z",
                "sport": "NFL",
                "player": player,
                "stat_type": "PASSING_YARDS",
                "line": 250.5,
                "direction": row_key.rsplit("-", 1)[1],
                "source_type": "NORMALIZED",
                "platform": "PrizePicks",
                "league": "NFL",
                "opponent": "SEA",
                "money_lane_status": "PAYOUT_UNRESOLVED",
            }

        slate = {
            "request_id": "selftest",
            "can_execute": False,
            "rows": [
                row("P-01-MORE", "401999001", "Test Player"),
                row("P-01-LESS", "401999001", "Test Player"),
                row("P-02-MORE", "401999002", "Other Player"),
            ],
        }
        if schedule_only:
            slate["rows"] = slate["rows"][:2]
            slate["rows"][0].pop("event_id")
            slate["rows"][1].update(event_id="", event_start_time="2026-12-27T12:00:00-06:00")
        env = dict(os.environ)
        try:
            os.environ["WOW_ACTION_API_KEY"] = action_secret
            os.environ.pop("WOW_SERVICE_URL", None)
            module.http_json = fake_http_json
            with tempfile.TemporaryDirectory(prefix="wow-replay-selftest-") as work_dir:
                slate_path = Path(work_dir) / "rows.json"
                request_path = str(slate_path)
                if missing_request:
                    request_path = str(Path(work_dir) / "absent.json")
                else:
                    raw_slate = json.dumps(slate).encode("utf-8")
                    slate_path.write_bytes(raw_slate)
                    stats["request_file_sha256"] = hashlib.sha256(raw_slate).hexdigest()
                    stats["request_file_bytes"] = len(raw_slate)
                args = argparse.Namespace(
                    out_dir=work_dir, request_file=request_path, dry_run=False
                )
                stop = None
                if call_main:
                    out, err = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        stats["exit_code"] = main(
                            ["--request-file", request_path, "--out-dir", work_dir]
                        )
                    stats["printed"] = out.getvalue() + err.getvalue()
                else:
                    try:
                        run(args)
                    except TypedExit as exc:
                        stop = exc
                receipt_file = Path(work_dir) / "replay-receipt.json"
                receipt_text = (
                    receipt_file.read_text(encoding="utf-8") if receipt_file.is_file() else ""
                )
                stats["receipt_text"] = receipt_text
                receipt = json.loads(receipt_text) if receipt_text else {}
                return stop, receipt, stats
        finally:
            module.http_json = original_http_json
            os.environ.clear()
            os.environ.update(env)

    stop, receipt, stats = drive_run({"status": "ok", "runtime_generation": "V17_ACTIVE"})
    check(
        stop is not None and stop.code == "DEPLOYED_SHA_MISSING" and stop.exit_code == 5,
        "run() stops typed when /health has no deployed_sha",
    )
    check(
        receipt.get("status") == "DEPLOYED_SHA_MISSING",
        "receipt records DEPLOYED_SHA_MISSING status",
    )
    check(
        stats["identity_calls"] == 0 and stats["score_calls"] == 0,
        "no identity or score call is made without a deployed SHA",
    )
    check(
        receipt.get("disposition") == "PRODUCTION_NOT_VERIFIED"
        and receipt.get("production_verified") is False,
        "disposition stays PRODUCTION_NOT_VERIFIED on missing deployed SHA",
    )

    sha = "3e2a46d9d948f7c5dc6694b6ff2a7b1b98ec122c36"
    stop, receipt, stats = drive_run({"status": "ok", "deployed_sha": f"  {sha}  "})
    check(stop is None, "run() does not stop when /health names a deployed SHA")
    check(
        receipt.get("status") == "EVIDENCE_CAPTURED",
        "receipt records EVIDENCE_CAPTURED status",
    )
    check(
        receipt.get("health", {}).get("deployed_sha") == sha,
        "receipt stores the trimmed deployed SHA",
    )
    inputs = receipt.get("inputs") or {}
    check(
        inputs.get("request_file_sha256") == stats["request_file_sha256"]
        and inputs.get("request_file_bytes") == stats["request_file_bytes"],
        "receipt fingerprints the request file with SHA-256 and byte count",
    )
    check(
        inputs.get("deployed_sha") == sha and inputs.get("service_url") == DEFAULT_SERVICE_URL,
        "receipt records the deployed SHA and service URL inputs",
    )
    check(
        receipt.get("disposition") == "PRODUCTION_NOT_VERIFIED"
        and receipt.get("production_verified") is False,
        "disposition stays PRODUCTION_NOT_VERIFIED when evidence is captured",
    )
    check(
        stats["identity_rows_sent"] == 2 and stats["identity_calls"] == 1,
        "one identity lookup per line, not per direction",
    )
    check(
        all(is_canonical_nfl_event_id(row.get("event_id")) for row in stats["scored_rows"])
        and len(stats["scored_rows"]) == 3,
        "scored rows carry canonical event ids",
    )
    check(
        all(
            set(row).issubset(SCORING_ROW_FIELDS) and row.get("sport") == "NFL"
            for row in stats["scored_rows"]
        ),
        "scored rows carry only PickRequestRow fields and sport",
    )
    reconciliation = receipt.get("reconciliation") or {}
    check(
        reconciliation.get("rows_in") == 3
        and reconciliation.get("rows_completed") == 3
        and reconciliation.get("balanced") is True,
        "reconciliation balances all scored rows",
    )

    # The loader must stop rows that the deployed PickRequestRow model rejects.
    schema_row = {
        "row_key": "SCHEMA-01-MORE",
        "event_id": "2026_17_CHI_SEA",
        "event_start_time": "2026-12-27T18:00:00Z",
        "sport": "NFL",
        "player": "Test Player",
        "stat_type": "PASSING_YARDS",
        "line": 250.5,
        "direction": "MORE",
    }
    with tempfile.TemporaryDirectory(prefix="wow-replay-schema-") as schema_dir:
        for label, candidate in (
            ("missing sport", {k: v for k, v in schema_row.items() if k != "sport"}),
            ("non-string event id", {**schema_row, "event_id": 12345}),
            ("unknown id", {**schema_row, "event_id": "pm-game-1"}),
            ("timezone missing", {**schema_row, "event_start_time": "2026-12-27T18:00:00"}),
            ("unknown scoring field", {**schema_row, "source_event_id_alias": "401999001"}),
        ):
            schema_path = Path(schema_dir) / f"{label.replace(' ', '_')}.json"
            schema_path.write_text(
                json.dumps({"can_execute": False, "rows": [candidate]}), encoding="utf-8"
            )
            try:
                load_rows(str(schema_path))
                check(False, f"loader must reject row with {label}")
            except TypedExit as exc:
                check(
                    exc.code == "SLATE_FILE_INVALID" and exc.exit_code == 3,
                    f"loader rejects row with {label} before network",
                )

    for field, value in (
        ("player", "Different Player"),
        ("event_start_time", "2026-12-27T19:00:00Z"),
        ("opponent", "BUF"),
        ("event_id", "401999001"),
        ("event_id", "2026_17_BUF_MIA"),
    ):
        other = {**schema_row, "row_key": "SCHEMA-01-LESS", "direction": "LESS", field: value}
        try:
            resolve_event_identities(base="", action_key="", rows=[schema_row, other])
            check(False, f"reject conflicting {field}")
        except TypedExit as exc:
            check(exc.code == "EVENT_IDENTITY_CONFLICT", f"stop before lookup for {field}")

    # The action key must never leak into receipts or printed output.
    success_health = {"status": "ok", "deployed_sha": f"  {sha}  "}
    _, _, schedule = drive_run(success_health, schedule_only=True)
    check(
        schedule["identity_rows_sent"] == 1
        and [r["event_id"] for r in schedule["scored_rows"]] == ["2026_17_CHI_SEA"] * 2,
        "missing and blank ids bind once across equivalent time zones",
    )
    _, success_receipt, success_run = drive_run(success_health, call_main=True)
    _, missing_sha_receipt, missing_sha_run = drive_run({"status": "ok"}, call_main=True)
    _, missing_file_receipt, missing_file_run = drive_run(
        success_health, call_main=True, missing_request=True
    )
    leak_runs = (success_run, missing_sha_run, missing_file_run)
    check(
        success_run["exit_code"] == 0
        and missing_sha_run["exit_code"] == 5
        and missing_file_run["exit_code"] == 3
        and success_receipt.get("status") == "EVIDENCE_CAPTURED"
        and missing_sha_receipt.get("status") == "DEPLOYED_SHA_MISSING"
        and missing_file_receipt.get("status") == "SLATE_FILE_MISSING"
        and all(item["printed"].strip() for item in leak_runs)
        and all(
            action_secret not in item["printed"] and action_secret not in item["receipt_text"]
            for item in leak_runs
        ),
        "action key never appears in receipt or printed output on success or typed stops",
    )

    if failures:
        print("SELF_TEST_FAILED " + json.dumps(failures))
        return 1
    print(f"SELF_TEST_PASS checks={tally['checks']} no_network=true")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--request-file", default="", help="rows JSON: can_execute false plus scoring-ready rows")
    parser.add_argument("--out-dir", default="wow-nfl-prop-replay-receipts", help="receipt output directory")
    parser.add_argument("--dry-run", action="store_true", help="resolve identity but never POST to /score-pick-request")
    parser.add_argument("--self-test", action="store_true", help="offline contract checks; no network, no credentials")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    try:
        if not args.request_file:
            # Credential gate still runs first so the receipt is deterministic.
            credential_gate()
            raise TypedExit(
                "SLATE_FILE_REQUIRED",
                "no --request-file supplied: this probe scores caller-supplied rows and never synthesizes them",
                3,
            )
        receipt = run(args)
        print(json.dumps({k: receipt.get(k) for k in ("status", "disposition", "production_verified")}, sort_keys=True))
        return 0
    except TypedExit as exc:
        receipt_path = Path(args.out_dir) / "replay-receipt.json"
        existing: dict[str, Any] = {}
        if receipt_path.is_file():
            try:
                existing = json.loads(receipt_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = {}
        else:
            existing = base_receipt(exc.code)
        existing.setdefault("receipt_type", "WOW_NFL_PROP_REPLAY")
        existing.setdefault("generated_at", utc_iso())
        existing["terminal_status"] = exc.code
        existing["terminal_detail"] = exc.detail
        existing["production_verified"] = False
        existing["disposition"] = "PRODUCTION_NOT_VERIFIED"
        existing["can_execute"] = False
        write_receipt(receipt_path, existing)
        print("TYPED_STOP " + json.dumps({"status": exc.code, "detail": exc.detail, "receipt": str(receipt_path)}, sort_keys=True))
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
