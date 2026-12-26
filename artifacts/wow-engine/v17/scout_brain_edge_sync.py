"""Secretless Scout Brain persistence through the governed Supabase Edge Function.

The caller must be the exact protected-main Scout persistence GitHub workflow.
GitHub OIDC is short-lived; no Supabase database or service-role credential is
stored in GitHub. The Edge Function re-validates governance and writes only
research-layer state with can_execute=false.

Uploads are sliced so that no single request carries an unbounded amount of
work. Bounding whole candidates was not enough: a team/event candidate holds
every bookmaker x market x outcome row for its event, and one such candidate in
run 35131443035 was 1,135,529 bytes across 1,952 evidence rows, with the largest
reaching 5,291,090 bytes across 2,704. Because a batch always emitted at least
one candidate, that candidate was posted whole under both the 256 KiB and the
64 KiB bound and exhausted the worker each time. Slicing applies the byte and
row bounds to the request itself, evidence included.

Slicing is transport only. The Edge Function re-validates governance on every
request, no row is upgraded, and a candidate is counted once, on its final
slice, rather than once per slice.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from v17.github_actions_oidc_client import GitHubOIDCMintError, mint_github_actions_oidc

DEFAULT_URL = "https://iczfhsmjrrafhvcpmqhr.supabase.co/functions/v1/wow-v17-scout-brain-persist"
DEFAULT_REQUEST_BYTES = 256 * 1024
DEFAULT_EVIDENCE_ROWS = 150
CANDIDATE_LANES = ("team_event_candidates", "prop_candidates")
TEAM_EVENT_ROUTE = "LLP_TEAM_BETTING_ENGINE"


def _int_env(name: str, default: int) -> int:
    raw = str(os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def persist_url() -> str:
    return str(os.environ.get("WOW_SCOUT_PERSIST_URL") or DEFAULT_URL).strip()


def _size(payload: Any) -> int:
    return len(json.dumps(payload, separators=(",", ":")).encode("utf-8"))


def append_payload(header: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Exact APPEND body posted to the Edge Function."""
    return {**header, "persist_phase": "APPEND", "candidates": candidates}


def envelope_bytes(header: dict[str, Any]) -> int:
    """Bytes an APPEND request costs before any candidate is added.

    The advertised ceiling is a bound on the POST, so the handoff header, the
    phase marker and the JSON wrapper have to come out of the same budget. The
    slicer previously budgeted only candidate metadata plus evidence, so the
    real request always exceeded the configured bound by the envelope.
    """
    return _size(append_payload(header, []))


def content_budget(header: dict[str, Any], request_bytes: int) -> int:
    """Bytes remaining for candidate entries after the APPEND envelope is paid.

    A hard floor on content (previously MIN_CONTENT_BYTES) can force
    envelope + content above the advertised request ceiling whenever the
    envelope already consumed most of the budget. That overshoot is the
    transport defect behind oversized successful POSTs. Remaining budget must
    be exact; if the envelope alone exhausts the ceiling, fail closed.
    """
    remaining = request_bytes - envelope_bytes(header)
    if remaining < 1:
        raise RuntimeError("SCOUT_PERSIST_ENVELOPE_EXCEEDS_REQUEST_BUDGET")
    return remaining


def handoff_header(handoff: dict[str, Any]) -> dict[str, Any]:
    """Run identity and governance context, without the candidate lanes."""
    header = {k: v for k, v in handoff.items() if k != "model_handoff"}
    header["can_execute"] = handoff.get("can_execute")
    return header


def file_sha256(input_path: str | None) -> str | None:
    """SHA-256 of exact local file bytes (or None when unavailable)."""
    if not input_path:
        return None
    path = Path(input_path)
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Compatibility alias for older call sites/tests.
source_artifact_sha256 = file_sha256


def blocked_persist_receipt(
    handoff: dict[str, Any],
    header: dict[str, Any],
    *,
    request_bytes: int,
    code: str,
    input_path: str | None = None,
) -> dict[str, Any]:
    """Durable fail-closed receipt for deterministic transport blockers.

    Preserves run/artifact provenance without BEGIN/APPEND writes. Resume must
    treat recovery_class=NOT_APPLICABLE as terminal for that source run and must
    not select it again. Transient failures that write no receipt remain retryable.

    original_handoff_sha256 is the downloaded discovery payload before transport
    sanitizer mutation (workflow-supplied). sanitized_handoff_sha256 is the local
    file bytes actually presented to sync after sanitizer mutation.
    """
    research_run_id = header.get("research_run_id") or header.get("run_id")
    source_workflow_run_id = str(os.environ.get("SOURCE_RUN_ID") or "").strip() or None
    discovery_artifact_name = str(os.environ.get("ARTIFACT_NAME") or "").strip() or None
    discovery_artifact_id = str(os.environ.get("DISCOVERY_ARTIFACT_ID") or "").strip() or None
    original_handoff_sha256 = (
        str(os.environ.get("ORIGINAL_HANDOFF_SHA256") or "").strip() or None
    )
    sanitized_handoff_sha256 = file_sha256(input_path)
    return {
        "ok": False,
        "code": code,
        "status": "BLOCKED_WITH_EXACT_REASON",
        "recovery_class": "NOT_APPLICABLE",
        "research_run_id": research_run_id,
        "source_workflow_run_id": source_workflow_run_id,
        "discovery_artifact_name": discovery_artifact_name,
        "discovery_artifact_id": discovery_artifact_id,
        "original_handoff_sha256": original_handoff_sha256,
        "sanitized_handoff_sha256": sanitized_handoff_sha256,
        "source_status": handoff.get("status"),
        "candidate_count": 0,
        "changed_candidate_count": 0,
        "uploaded_candidate_rows": 0,
        "uploaded_evidence_rows": 0,
        "upload_requests": 0,
        "envelope_bytes": envelope_bytes(header),
        "request_bytes_ceiling": request_bytes,
        "prediction_authority": False,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }


# Backward-compatible alias used by earlier measured-envelope tests.
blocked_envelope_receipt = blocked_persist_receipt


def preflight_append_batches(
    header: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    request_bytes: int,
    max_evidence_rows: int,
) -> list[list[dict[str, Any]]]:
    """Plan every APPEND batch and reject deterministic oversize before BEGIN."""
    batches = list(
        requests_for(
            rows,
            max_evidence_rows=max_evidence_rows,
            max_bytes=request_bytes,
            header=header,
            request_bytes=request_bytes,
        )
    )
    for batch in batches:
        posted = _size(append_payload(header, batch))
        if posted > request_bytes and not allows_single_evidence_overshoot(
            batch, header=header, request_bytes=request_bytes,
        ):
            raise RuntimeError("SCOUT_PERSIST_REQUEST_EXCEEDS_CONFIGURED_CEILING")
    return batches


def write_blocked_receipt(
    receipt_path: str,
    handoff: dict[str, Any],
    header: dict[str, Any],
    *,
    request_bytes: int,
    code: str,
    input_path: str | None = None,
) -> dict[str, Any]:
    receipt = blocked_persist_receipt(
        handoff,
        header,
        request_bytes=request_bytes,
        code=code,
        input_path=input_path,
    )
    Path(receipt_path).write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    return receipt


def allows_single_evidence_overshoot(
    batch: list[dict[str, Any]],
    *,
    header: dict[str, Any],
    request_bytes: int,
) -> bool:
    """Permit ceiling overshoot only for one genuinely unsplittable evidence row.

    Bloated candidate metadata that yields recurring ~316 KiB POSTs must fail
    closed. The escape hatch applies only when a single evidence object alone
    exceeds the remaining content budget after the envelope is paid.
    """
    if len(batch) != 1:
        return False
    evidences = evidence_list(batch[0])
    if len(evidences) != 1:
        return False
    remaining = request_bytes - envelope_bytes(header)
    if remaining < 1:
        return False
    return _size(evidences[0]) > remaining


def candidate_rows(handoff: dict[str, Any]) -> list[dict[str, Any]]:
    model = handoff.get("model_handoff")
    model = model if isinstance(model, dict) else {}
    rows: list[dict[str, Any]] = []
    for lane in CANDIDATE_LANES:
        for row in model.get(lane) or []:
            if isinstance(row, dict):
                rows.append(row)
    return rows


def is_team_event(row: dict[str, Any]) -> bool:
    route = str(row.get("route") or row.get("controlling_specialist_route") or "")
    return route == TEAM_EVENT_ROUTE


def evidence_list(row: dict[str, Any]) -> list[dict[str, Any]]:
    evidence = row.get("market_evidence")
    if isinstance(evidence, list):
        return [item for item in evidence if isinstance(item, dict) and item]
    if isinstance(evidence, dict) and evidence:
        return [evidence]
    return []


def candidate_metadata(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "market_evidence"}


def candidate_slices(
    row: dict[str, Any],
    *,
    max_evidence_rows: int,
    max_bytes: int,
) -> Iterator[dict[str, Any]]:
    """Yield one or more wire entries for a candidate.

    A prop-shaped row carries a single evidence object and is never sliced, so
    its `market_evidence` keeps the object shape the Edge Function's existing
    identity algorithm depends on. A team/event row is sliced, and its identity
    is derived server-side from event fields instead of the first evidence row.
    """
    meta = candidate_metadata(row)
    evidence = evidence_list(row)
    total = len(evidence)

    if not is_team_event(row):
        entry = dict(meta)
        entry["market_evidence"] = row.get("market_evidence")
        entry["evidence_slice"] = {"index": 0, "final": True, "offset": 0, "count": total, "total": total}
        yield entry
        return

    meta_bytes = _size(meta)
    index = 0
    offset = 0
    while offset < total or (total == 0 and index == 0):
        chunk: list[dict[str, Any]] = []
        size = meta_bytes
        start = offset
        while offset < total and len(chunk) < max_evidence_rows:
            row_size = _size(evidence[offset])
            if chunk and size + row_size > max_bytes:
                break
            chunk.append(evidence[offset])
            size += row_size
            offset += 1

        def build(rows_in_slice: list[dict[str, Any]], final: bool) -> dict[str, Any]:
            entry = dict(meta)
            entry["market_evidence"] = rows_in_slice
            entry["evidence_slice"] = {
                "index": index,
                "final": final,
                "offset": start,
                "count": len(rows_in_slice),
                "total": total,
            }
            return entry

        entry = build(chunk, offset >= total)
        # Measure rather than estimate. Summing metadata and row sizes cannot
        # account exactly for JSON assembly (separators, the market_evidence
        # key, array brackets, the serialized evidence_slice), and the residue
        # is what pushed the real POST past the advertised ceiling.
        while len(chunk) > 1 and _size(entry) > max_bytes:
            chunk.pop()
            offset -= 1
            entry = build(chunk, offset >= total)
        yield entry
        index += 1
        if total == 0:
            return


def requests_for(
    rows: list[dict[str, Any]],
    *,
    max_evidence_rows: int,
    max_bytes: int,
    header: dict[str, Any] | None = None,
    request_bytes: int | None = None,
) -> Iterator[list[dict[str, Any]]]:
    """Pack candidate slices into APPEND requests bounded by rows and bytes.

    Packing keeps a prop-heavy slate from becoming one request per candidate
    while still bounding the work any single request asks the worker to do.

    When ``header`` is provided, ``request_bytes`` (defaulting to ``max_bytes``)
    is the full serialized POST ceiling and packing measures the real APPEND
    body. Without a header, ``max_bytes`` remains a content-only budget for
    callers such as the offline stress harness.
    """
    batch: list[dict[str, Any]] = []
    size = 0
    rows_in_batch = 0
    measure_post = header is not None
    ceiling = request_bytes if request_bytes is not None else max_bytes
    entry_budget = content_budget(header, ceiling) if measure_post else max_bytes

    for row in rows:
        for entry in candidate_slices(
            row,
            max_evidence_rows=max_evidence_rows,
            max_bytes=entry_budget,
        ):
            entry_size = _size(entry)
            entry_rows = len(evidence_list(entry))
            separator = 1 if batch else 0
            if batch:
                over_rows = rows_in_batch + entry_rows > max_evidence_rows
                if measure_post:
                    over_bytes = _size(append_payload(header, batch + [entry])) > ceiling
                else:
                    over_bytes = size + entry_size + separator > max_bytes
                if over_bytes or over_rows:
                    yield batch
                    batch, size, rows_in_batch = [], 0, 0
            batch.append(entry)
            size += entry_size + (1 if len(batch) > 1 else 0)
            rows_in_batch += entry_rows
    if batch:
        yield batch


def _post(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        token = mint_github_actions_oidc()
    except GitHubOIDCMintError as exc:
        raise RuntimeError(str(exc)) from exc

    req = Request(
        url,
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=120) as response:
            body = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
            code = body.get("code") if isinstance(body, dict) else None
        except Exception:
            code = None
        raise RuntimeError(code or f"SCOUT_EDGE_PERSIST_HTTP_{exc.code}") from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError("SCOUT_EDGE_PERSIST_TRANSPORT_FAILED") from exc

    if not isinstance(body, dict) or body.get("ok") is not True or body.get("can_execute") is not False:
        raise RuntimeError(str(body.get("code") if isinstance(body, dict) else "SCOUT_EDGE_PERSIST_RESPONSE_INVALID"))
    return body


def sync(input_path: str, receipt_path: str) -> dict:
    handoff = json.loads(Path(input_path).read_text(encoding="utf-8"))
    if handoff.get("can_execute") is not False:
        raise RuntimeError("SCOUT_HANDOFF_GOVERNANCE_INVALID")

    url = persist_url()
    header = handoff_header(handoff)
    rows = candidate_rows(handoff)
    expected_evidence = sum(len(evidence_list(row)) for row in rows)

    request_bytes = _int_env("WOW_SCOUT_PERSIST_REQUEST_BYTES", DEFAULT_REQUEST_BYTES)
    max_evidence_rows = _int_env("WOW_SCOUT_PERSIST_EVIDENCE_ROWS", DEFAULT_EVIDENCE_ROWS)
    # Deterministic transport blockers fail closed before BEGIN and still leave a
    # durable blocked receipt so resume can treat the source as terminal.
    try:
        content_budget(header, request_bytes)
        batches = preflight_append_batches(
            header,
            rows,
            request_bytes=request_bytes,
            max_evidence_rows=max_evidence_rows,
        )
    except RuntimeError as exc:
        code = str(exc)
        if code not in {
            "SCOUT_PERSIST_ENVELOPE_EXCEEDS_REQUEST_BUDGET",
            "SCOUT_PERSIST_REQUEST_EXCEEDS_CONFIGURED_CEILING",
        }:
            raise
        write_blocked_receipt(
            receipt_path,
            handoff,
            header,
            request_bytes=request_bytes,
            code=code,
            input_path=input_path,
        )
        raise

    _post(url, {**header, "persist_phase": "BEGIN"})

    finalized = 0
    uploaded_evidence = 0
    request_count = 0
    for batch in batches:
        payload = append_payload(header, batch)
        posted = _size(payload)
        _post(url, payload)
        request_count += 1
        for entry in batch:
            slice_meta = entry.get("evidence_slice") or {}
            uploaded_evidence += len(evidence_list(entry))
            if slice_meta.get("final") is True:
                finalized += 1
        print(
            f"append request={request_count} entries={len(batch)} "
            f"evidence_rows={sum(len(evidence_list(e)) for e in batch)} "
            f"bytes={posted}/{request_bytes} "
            f"finalized_candidates={finalized}/{len(rows)}",
            flush=True,
        )

    if finalized != len(rows):
        raise RuntimeError("SCOUT_EDGE_PERSIST_CANDIDATE_RECONCILIATION_FAILED")
    if uploaded_evidence != expected_evidence:
        raise RuntimeError("SCOUT_EDGE_PERSIST_EVIDENCE_RECONCILIATION_FAILED")

    payload = _post(url, {**header, "persist_phase": "FINALIZE"})

    receipt = {k: v for k, v in payload.items() if k != "ok"}
    receipt["uploaded_candidate_rows"] = finalized
    receipt["uploaded_evidence_rows"] = uploaded_evidence
    receipt["upload_requests"] = request_count
    receipt["can_execute"] = False
    receipt["terminal_authority"] = "V17_TERMINAL_REDUCER"
    receipt["source_workflow_run_id"] = (
        str(os.environ.get("SOURCE_RUN_ID") or "").strip() or None
    )
    receipt["discovery_artifact_name"] = (
        str(os.environ.get("ARTIFACT_NAME") or "").strip() or None
    )
    receipt["discovery_artifact_id"] = (
        str(os.environ.get("DISCOVERY_ARTIFACT_ID") or "").strip() or None
    )
    receipt["original_handoff_sha256"] = (
        str(os.environ.get("ORIGINAL_HANDOFF_SHA256") or "").strip() or None
    )
    receipt["sanitized_handoff_sha256"] = file_sha256(input_path)
    if receipt.get("candidate_count") != finalized:
        raise RuntimeError("SCOUT_EDGE_PERSIST_RECEIPT_RECONCILIATION_FAILED")
    Path(receipt_path).write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args()
    receipt = sync(args.input, args.receipt)
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
