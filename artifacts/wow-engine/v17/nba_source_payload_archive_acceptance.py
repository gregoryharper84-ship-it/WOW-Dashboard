"""Hourly observational acceptance for NBA source-payload archive milestones 7–9.

Never deploys, never inserts synthetic archives, never certifies or executes.
``can_execute=false``. A matching hash alone is not pretip provenance.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
# Squash-merge of Class B #3230 onto protected main.
REQUIRED_MERGE_SHA = "09c36e99692568fb84f5121d85b372eddb4e4110"
RECEIPT_ISSUE = 1950
ARCHIVE_TABLE = "wow_nba_team_event_source_payload_archives"
TRAINING_TABLE = "wow_nba_training_games"
HASH_SCOPE = "SPORTSDATAVERSE_CSV_ROW_CANONICAL_JSON_V1"
PUBLIC_HEALTH = "https://wow-governed-probability-engine.onrender.com/health/live"
SERVICES = {
    "web": "srv-da7sa9gu01pc73brt80g",
    "worker": "srv-dapkbc0473hc73c1978g",
}
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
MAX_ARCHIVE_SAMPLE = 50


class AcceptanceHold(ValueError):
    pass


def _get_json(url: str, headers: dict[str, str]) -> Any:
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=45) as response:
        return json.loads(response.read().decode("utf-8"))


def _post_json(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
    payload = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _live_deploy_sha(deploys: Any, role: str) -> tuple[str, str]:
    if not isinstance(deploys, list):
        raise AcceptanceHold("RENDER_DEPLOY_LIST_INVALID:" + role)
    normalized = [d.get("deploy", d) for d in deploys if isinstance(d, dict)]
    live = [d for d in normalized if isinstance(d, dict) and d.get("status") == "live"]
    if len(live) != 1:
        raise AcceptanceHold("RENDER_LIVE_DEPLOY_NOT_UNIQUE:" + role)
    item = live[0]
    sha = str((item.get("commit") or {}).get("id") or "")
    deploy_id = str(item.get("id") or "")
    if not SHA40.fullmatch(sha) or not deploy_id:
        raise AcceptanceHold("RENDER_LIVE_DEPLOY_INVALID:" + role)
    return sha, deploy_id


def sha_contains_required(live_sha: str, *, gh_headers: dict[str, str]) -> bool:
    """True when live_sha equals REQUIRED_MERGE_SHA or is a verified descendant."""
    if live_sha == REQUIRED_MERGE_SHA:
        return True
    api = "https://api.github.com/repos/" + REPO
    compare = _get_json(
        f"{api}/compare/{REQUIRED_MERGE_SHA}...{live_sha}", gh_headers
    )
    status = str(compare.get("status") or "")
    # ahead/identical ⇒ live contains the required merge; behind/diverged fail closed.
    return status in {"ahead", "identical"}


def evaluate_deployment(
    *,
    main_sha: str,
    web_sha: str,
    worker_sha: str,
    web_deploy_id: str,
    worker_deploy_id: str,
    health_ok: bool,
    contains_required: dict[str, bool],
) -> dict[str, Any]:
    """Milestone 7 — both services live at required merge or verified descendant."""
    if not SHA40.fullmatch(main_sha):
        raise AcceptanceHold("MAIN_SHA_INVALID")
    if web_sha != worker_sha:
        return {
            "milestone": 7,
            "name": "deployment",
            "status": "HOLD",
            "reason": "WEB_WORKER_LIVE_SHA_DIVERGED",
            "main_sha": main_sha,
            "web_sha": web_sha,
            "worker_sha": worker_sha,
            "web_deploy_id": web_deploy_id,
            "worker_deploy_id": worker_deploy_id,
            "can_execute": False,
        }
    if web_sha != main_sha:
        return {
            "milestone": 7,
            "name": "deployment",
            "status": "PENDING",
            "reason": "RENDER_LIVE_SHA_BEHIND_OR_AHEAD_OF_MAIN",
            "main_sha": main_sha,
            "web_sha": web_sha,
            "worker_sha": worker_sha,
            "web_deploy_id": web_deploy_id,
            "worker_deploy_id": worker_deploy_id,
            "can_execute": False,
        }
    if not contains_required.get("web") or not contains_required.get("worker"):
        return {
            "milestone": 7,
            "name": "deployment",
            "status": "PENDING",
            "reason": "LIVE_SHA_MISSING_REQUIRED_3230_MERGE",
            "required_merge_sha": REQUIRED_MERGE_SHA,
            "main_sha": main_sha,
            "web_sha": web_sha,
            "worker_sha": worker_sha,
            "can_execute": False,
        }
    if health_ok is not True:
        return {
            "milestone": 7,
            "name": "deployment",
            "status": "HOLD",
            "reason": "HEALTH_LIVE_NOT_SUCCESS",
            "main_sha": main_sha,
            "web_sha": web_sha,
            "worker_sha": worker_sha,
            "can_execute": False,
        }
    return {
        "milestone": 7,
        "name": "deployment",
        "status": "PASS",
        "required_merge_sha": REQUIRED_MERGE_SHA,
        "main_sha": main_sha,
        "web_sha": web_sha,
        "worker_sha": worker_sha,
        "web_deploy_id": web_deploy_id,
        "worker_deploy_id": worker_deploy_id,
        "health_live": "HTTP_200",
        "can_execute": False,
    }


def verify_archive_row_hash(row: dict[str, Any]) -> dict[str, Any]:
    """Recompute SHA-256 from stored UTF-8 preimage; never invent pretip."""
    digest = str(row.get("source_payload_sha256") or "").strip().lower()
    preimage = str(row.get("payload_preimage_utf8") or "")
    provider = str(row.get("source_provider") or "").strip()
    endpoint = str(row.get("source_endpoint") or "").strip()
    retrieved = str(row.get("source_retrieved_at") or "").strip()
    scope = str(row.get("hash_scope") or "").strip()
    game_id = str(row.get("game_id") or "").strip()
    declared_bytes = row.get("payload_preimage_bytes")
    if (
        not game_id
        or not SHA256.fullmatch(digest)
        or not preimage
        or not provider
        or not endpoint
        or not retrieved
        or scope != HASH_SCOPE
        or row.get("can_execute") is True
    ):
        return {"ok": False, "reason": "ARCHIVE_IDENTITY_OR_SCOPE_INVALID", "game_id": game_id}
    encoded = preimage.encode("utf-8")
    if declared_bytes is not None:
        try:
            if int(declared_bytes) != len(encoded):
                return {"ok": False, "reason": "ARCHIVE_BYTE_LENGTH_MISMATCH", "game_id": game_id}
        except (TypeError, ValueError):
            return {"ok": False, "reason": "ARCHIVE_BYTE_LENGTH_INVALID", "game_id": game_id}
    recomputed = hashlib.sha256(encoded).hexdigest()
    if recomputed != digest:
        return {"ok": False, "reason": "ARCHIVE_HASH_MISMATCH", "game_id": game_id}
    return {
        "ok": True,
        "game_id": game_id,
        "source_payload_sha256": digest,
        "source_provider": provider,
        "source_retrieved_at": retrieved,
    }


def evaluate_pretip_chronology(
    *,
    source_retrieved_at: str,
    scheduled_start_utc: str | None,
) -> dict[str, Any]:
    """Retrieval must precede event start when start evidence exists.

    Missing start evidence → chronology UNVERIFIED (not a PASS pretip claim).
    """
    if not scheduled_start_utc:
        return {"status": "UNVERIFIED", "reason": "EVENT_START_NOT_AVAILABLE"}
    try:
        retrieved = datetime.fromisoformat(source_retrieved_at.replace("Z", "+00:00"))
        start = datetime.fromisoformat(str(scheduled_start_utc).replace("Z", "+00:00"))
    except ValueError:
        return {"status": "HOLD", "reason": "TIMESTAMP_UNPARSEABLE"}
    if retrieved.tzinfo is None or start.tzinfo is None:
        return {"status": "HOLD", "reason": "TIMESTAMP_TIMEZONE_MISSING"}
    if retrieved < start:
        return {"status": "PASS", "reason": "RETRIEVED_BEFORE_EVENT_START"}
    return {"status": "HOLD", "reason": "RETRIEVED_NOT_BEFORE_EVENT_START"}


def evaluate_capture_and_readback(
    archives: list[dict[str, Any]],
    *,
    training_by_game_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Milestones 8 and 9 from authentic archive rows only."""
    count = len(archives)
    capture = {
        "milestone": 8,
        "name": "prospective_capture",
        "status": "PASS" if count > 0 else "PENDING",
        "archive_rows_observed": count,
        "reason": None if count > 0 else "NO_GENUINE_ARCHIVES_YET",
        "can_execute": False,
    }
    if count == 0:
        readback = {
            "milestone": 9,
            "name": "immutable_readback",
            "status": "PENDING",
            "reason": "NO_ARCHIVES_TO_VERIFY",
            "hash_ok": 0,
            "hash_fail": 0,
            "pretip_chronology_pass": 0,
            "pretip_chronology_unverified": 0,
            "pretip_chronology_hold": 0,
            "settlement_independently_validated": False,
            "can_execute": False,
        }
        return capture, readback

    sample = archives[:MAX_ARCHIVE_SAMPLE]
    hash_ok = hash_fail = 0
    pretip_pass = pretip_unverified = pretip_hold = 0
    for row in sample:
        checked = verify_archive_row_hash(row)
        if not checked.get("ok"):
            hash_fail += 1
            continue
        hash_ok += 1
        training = training_by_game_id.get(str(checked["game_id"])) or {}
        chrono = evaluate_pretip_chronology(
            source_retrieved_at=str(checked["source_retrieved_at"]),
            scheduled_start_utc=(
                str(training["scheduled_start_utc"])
                if training.get("scheduled_start_utc") is not None
                else None
            ),
        )
        if chrono["status"] == "PASS":
            pretip_pass += 1
        elif chrono["status"] == "UNVERIFIED":
            pretip_unverified += 1
        else:
            pretip_hold += 1

    if hash_fail:
        status = "HOLD"
        reason = "ARCHIVE_HASH_OR_IDENTITY_FAILED"
    elif hash_ok == 0:
        status = "HOLD"
        reason = "NO_VALID_HASH_READBACK"
    elif pretip_hold:
        status = "HOLD"
        reason = "PRETIP_CHRONOLOGY_HOLD"
    elif pretip_pass == 0:
        # Hash integrity alone is insufficient for pretip provenance.
        status = "PENDING"
        reason = "HASH_OK_BUT_PRETIP_CHRONOLOGY_UNVERIFIED"
    else:
        status = "PASS"
        reason = "HASH_OK_AND_PRETIP_CHRONOLOGY_PASS"

    readback = {
        "milestone": 9,
        "name": "immutable_readback",
        "status": status,
        "reason": reason,
        "sampled": len(sample),
        "hash_ok": hash_ok,
        "hash_fail": hash_fail,
        "pretip_chronology_pass": pretip_pass,
        "pretip_chronology_unverified": pretip_unverified,
        "pretip_chronology_hold": pretip_hold,
        # Settlement remains a separate independent validation — never auto-claimed.
        "settlement_independently_validated": False,
        "can_execute": False,
    }
    return capture, readback


def _supabase_headers() -> tuple[dict[str, str], str]:
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_SERVICE_KEY")
        or ""
    )
    if not url or not key:
        raise AcceptanceHold("SUPABASE_READ_CREDENTIAL_MISSING")
    return (
        {
            "apikey": key,
            "Authorization": "Bearer " + key,
            "Accept": "application/json",
        },
        url,
    )


def fetch_archives(limit: int = MAX_ARCHIVE_SAMPLE) -> list[dict[str, Any]]:
    headers, url = _supabase_headers()
    query = (
        f"{url}/rest/v1/{ARCHIVE_TABLE}"
        f"?select=archive_id,archived_at,game_id,sport,source_provider,source_endpoint,"
        f"source_retrieved_at,source_payload_sha256,payload_preimage_utf8,"
        f"payload_preimage_bytes,hash_scope,can_execute"
        f"&order=archived_at.desc&limit={int(limit)}"
    )
    try:
        rows = _get_json(query, headers)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        if "does not exist" in detail.lower() or "42P01" in detail:
            return []
        raise AcceptanceHold(f"ARCHIVE_READ_HTTP_{exc.code}") from exc
    if not isinstance(rows, list):
        raise AcceptanceHold("ARCHIVE_READ_INVALID")
    return [row for row in rows if isinstance(row, dict)]


def fetch_training_starts(game_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not game_ids:
        return {}
    headers, url = _supabase_headers()
    # PostgREST `in` filter with double-quoted values.
    quoted = ",".join(
        '"' + gid.replace("\\", "\\\\").replace('"', '\\"') + '"'
        for gid in game_ids
        if gid
    )
    query = (
        f"{url}/rest/v1/{TRAINING_TABLE}"
        f"?select=game_id,scheduled_start_utc,source_payload_sha256,source_provider"
        f"&game_id=in.({quoted})"
    )
    try:
        rows = _get_json(query, headers)
    except urllib.error.HTTPError as exc:
        raise AcceptanceHold(f"TRAINING_READ_HTTP_{exc.code}") from exc
    if not isinstance(rows, list):
        raise AcceptanceHold("TRAINING_READ_INVALID")
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("game_id"):
            out[str(row["game_id"])] = row
    return out


def observe_render_and_main(*, gh_headers: dict[str, str], render_headers: dict[str, str]) -> dict[str, Any]:
    api = "https://api.github.com/repos/" + REPO
    branch = _get_json(api + "/branches/main", gh_headers)
    main_sha = str((branch.get("commit") or {}).get("sha") or "")
    services: dict[str, Any] = {}
    deploys: dict[str, Any] = {}
    live: dict[str, dict[str, str]] = {}
    for role, service_id in SERVICES.items():
        base = "https://api.render.com/v1/services/" + urllib.parse.quote(service_id, safe="")
        service = _get_json(base, render_headers)
        if (
            service.get("id") != service_id
            or service.get("branch") != "main"
            or service.get("repo") != "https://github.com/" + REPO
            or service.get("autoDeployTrigger") != "checksPass"
        ):
            raise AcceptanceHold("RENDER_CI_GATED_SERVICE_CONFIGURATION_MISMATCH:" + role)
        payload = _get_json(base + "/deploys?limit=20", render_headers)
        if isinstance(payload, dict) and isinstance(payload.get("deploys"), list):
            payload = payload["deploys"]
        sha, deploy_id = _live_deploy_sha(payload, role)
        services[role] = service
        deploys[role] = payload
        live[role] = {"sha": sha, "deploy_id": deploy_id}
    try:
        request = urllib.request.Request(PUBLIC_HEALTH, method="GET")
        with urllib.request.urlopen(request, timeout=30) as response:
            health_ok = response.status == 200
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError):
        health_ok = False
    contains = {
        role: sha_contains_required(info["sha"], gh_headers=gh_headers)
        for role, info in live.items()
    }
    deployment = evaluate_deployment(
        main_sha=main_sha,
        web_sha=live["web"]["sha"],
        worker_sha=live["worker"]["sha"],
        web_deploy_id=live["web"]["deploy_id"],
        worker_deploy_id=live["worker"]["deploy_id"],
        health_ok=health_ok,
        contains_required=contains,
    )
    return {
        "main_sha": main_sha,
        "live": live,
        "contains_required": contains,
        "health_ok": health_ok,
        "deployment": deployment,
    }


def build_receipt(
    *,
    deployment: dict[str, Any],
    capture: dict[str, Any],
    readback: dict[str, Any],
    observed_at: str,
) -> dict[str, Any]:
    statuses = [deployment.get("status"), capture.get("status"), readback.get("status")]
    all_pass = statuses == ["PASS", "PASS", "PASS"]
    return {
        "schema": "WOW_NBA_SOURCE_PAYLOAD_ARCHIVE_ACCEPTANCE_V1",
        "observed_at": observed_at,
        "required_merge_sha": REQUIRED_MERGE_SHA,
        "milestones": {
            "7_deployment": deployment,
            "8_prospective_capture": capture,
            "9_immutable_readback": readback,
        },
        "all_three_pass": all_pass,
        "certification": "NOT_CLAIMED",
        "model_ready": "UNVERIFIED",
        "production_verified": False,
        "synthetic_evidence": False,
        "force_deploy": False,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def format_github_receipt(receipt: dict[str, Any]) -> str:
    return (
        "## NBA source-payload archive acceptance — milestones 7–9 PASS\n\n"
        "```text\n"
        f"schema: {receipt.get('schema')}\n"
        f"observed_at: {receipt.get('observed_at')}\n"
        f"required_merge_sha: {receipt.get('required_merge_sha')}\n"
        f"main/web/worker: see receipt artifact\n"
        f"7_deployment: {receipt['milestones']['7_deployment'].get('status')}\n"
        f"8_prospective_capture: {receipt['milestones']['8_prospective_capture'].get('status')} "
        f"rows={receipt['milestones']['8_prospective_capture'].get('archive_rows_observed')}\n"
        f"9_immutable_readback: {receipt['milestones']['9_immutable_readback'].get('status')} "
        f"hash_ok={receipt['milestones']['9_immutable_readback'].get('hash_ok')} "
        f"pretip_pass={receipt['milestones']['9_immutable_readback'].get('pretip_chronology_pass')}\n"
        "settlement_independently_validated: false\n"
        "certification: NOT_CLAIMED\n"
        "can_execute: false\n"
        "```\n\n"
        "Hash match alone is not pretip provenance; chronology PASS required. "
        "Settlement remains independently validated. This is not model certification.\n"
    )


def already_posted_pass(*, gh_headers: dict[str, str], main_sha: str) -> bool:
    api = f"https://api.github.com/repos/{REPO}/issues/{RECEIPT_ISSUE}/comments?per_page=50"
    try:
        comments = _get_json(api, gh_headers)
    except urllib.error.HTTPError:
        return False
    if not isinstance(comments, list):
        return False
    marker = f"required_merge_sha: {REQUIRED_MERGE_SHA}"
    live_marker = f"NBA source-payload archive acceptance — milestones 7–9 PASS"
    for comment in comments:
        body = str((comment or {}).get("body") or "")
        if live_marker in body and marker in body and main_sha[:11] in body:
            return True
        if live_marker in body and marker in body and f"main_sha: {main_sha}" in body:
            return True
    return False


def post_pass_receipt(*, gh_headers: dict[str, str], receipt: dict[str, Any]) -> dict[str, Any]:
    main_sha = str(receipt["milestones"]["7_deployment"].get("main_sha") or "")
    if already_posted_pass(gh_headers=gh_headers, main_sha=main_sha):
        return {"posted": False, "reason": "ALREADY_POSTED_FOR_MAIN_SHA"}
    body = format_github_receipt(receipt)
    # Embed exact main SHA for dedupe.
    body = body.replace(
        "main/web/worker: see receipt artifact\n",
        f"main_sha: {main_sha}\n"
        f"web_sha: {receipt['milestones']['7_deployment'].get('web_sha')}\n"
        f"worker_sha: {receipt['milestones']['7_deployment'].get('worker_sha')}\n",
    )
    api = f"https://api.github.com/repos/{REPO}/issues/{RECEIPT_ISSUE}/comments"
    _post_json(api, gh_headers, {"body": body})
    return {"posted": True, "issue": RECEIPT_ISSUE}


def run_acceptance() -> dict[str, Any]:
    if os.environ.get("GITHUB_REPOSITORY") not in (None, "", REPO):
        if os.environ.get("GITHUB_REPOSITORY") != REPO:
            raise AcceptanceHold("REPOSITORY_MISMATCH")
    gh_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    render_token = os.environ.get("RENDER_API_KEY") or ""
    if not gh_token or not render_token:
        raise AcceptanceHold("READ_ONLY_API_CREDENTIAL_MISSING")
    gh_headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + gh_token,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    render_headers = {
        "Accept": "application/json",
        "Authorization": "Bearer " + render_token,
    }
    observed = observe_render_and_main(gh_headers=gh_headers, render_headers=render_headers)
    archives = fetch_archives()
    training = fetch_training_starts(
        [str(row.get("game_id") or "") for row in archives if row.get("game_id")]
    )
    capture, readback = evaluate_capture_and_readback(
        archives, training_by_game_id=training
    )
    receipt = build_receipt(
        deployment=observed["deployment"],
        capture=capture,
        readback=readback,
        observed_at=datetime.now(timezone.utc).isoformat(),
    )
    receipt["post"] = {"posted": False, "reason": "MILESTONES_NOT_ALL_PASS"}
    if receipt["all_three_pass"]:
        receipt["post"] = post_pass_receipt(gh_headers=gh_headers, receipt=receipt)
    return receipt


def main() -> int:
    path = Path(
        os.environ.get(
            "ACCEPTANCE_RECEIPT",
            "wow-nba-source-payload-archive-acceptance.json",
        )
    )
    try:
        receipt = run_acceptance()
        code = 0
    except Exception as exc:
        reason = (
            str(exc)
            if isinstance(exc, AcceptanceHold)
            else "ACCEPTANCE_SOURCE_UNAVAILABLE_OR_INVALID"
        )
        receipt = {
            "schema": "WOW_NBA_SOURCE_PAYLOAD_ARCHIVE_ACCEPTANCE_V1",
            "status": "HOLD",
            "reason": reason,
            "all_three_pass": False,
            "certification": "NOT_CLAIMED",
            "can_execute": False,
            "force_deploy": False,
            "synthetic_evidence": False,
        }
        code = 0  # observational: never fail the hourly schedule on PENDING/HOLD
    path.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
