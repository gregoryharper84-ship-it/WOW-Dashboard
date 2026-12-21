#!/usr/bin/env python3
"""Create and verify exact-head OpenAI source-review evidence."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from zipfile import BadZipFile, ZipFile

_ENGINE_ROOT = Path(__file__).resolve().parents[2] / "artifacts" / "wow-engine"
if str(_ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(_ENGINE_ROOT))

from github_read_backoff import (  # noqa: E402
    DEFAULT_MAX_SLEEP_SECONDS,
    DEFAULT_TOTAL_BUDGET_SECONDS,
    is_rate_limit_response,
    normalize_headers,
    retry_delay,
)

CANONICAL_REPOSITORY = "gregoryharper84-ship-it/WOW-Dashboard"
WORKFLOW_NAME = "wow-v17-independent-qa-check"
WORKFLOW_PATH = ".github/workflows/wow-v17-independent-qa-check.yml"
WORKFLOW_ID = 380562324
PROVIDER_IDENTITY = "gemini-generative-api"
CREDENTIAL_SCOPE = "WOW_QA_REVIEW_GEMINI_API_KEY"
MAX_REVIEW_AGE = timedelta(minutes=30)
MAX_DIFF_FILES = 100
MAX_DIFF_BYTES = 512 * 1024
MAX_DIFF_LINES = 100_000
MAX_REVIEW_ARTIFACT_BYTES = 2 * 1024 * 1024
MAX_ARTIFACT_INVENTORY = 2000
# Bound transient GitHub API read retries. Non-transient HTTP failures
# (permission, missing target, malformed request) fail closed without a retry.
GITHUB_API_READ_MAX_ATTEMPTS = 4
GITHUB_API_READ_MAX_SLEEP_SECONDS = DEFAULT_MAX_SLEEP_SECONDS
GITHUB_API_READ_TOTAL_BUDGET_SECONDS = DEFAULT_TOTAL_BUDGET_SECONDS
GITHUB_API_READ_FALLBACK_BACKOFF_SECONDS = 1.0
GITHUB_API_MAX_ERROR_BODY_BYTES = 8192
# Bound prior-producer discovery: completed QA runs on protected main across a
# conservative lookback, every attempt, then exact-name policy and source-review
# artifact lookups. Never repo-wide inventory crawls.
# Legacy bootstrap only. New producers publish an exact PR/head discovery index;
# after the 6-hour cutover grace, normal discovery no longer scans global QA runs.
MAX_PRIOR_QA_RUNS_SCANNED = 2000
MAX_PRIOR_QA_RUN_PAGES = (MAX_PRIOR_QA_RUNS_SCANNED + 99) // 100
SOURCE_REVIEW_INDEX_PREFIX = "wow-v17-independent-source-review-index"
SOURCE_REVIEW_INDEX_JSON_NAME = "wow-v17-independent-source-review-index.json"
SOURCE_REVIEW_INDEX_RETENTION = timedelta(days=1)
SOURCE_REVIEW_INDEX_CUTOVER_GRACE = timedelta(hours=6)
MAX_PRIOR_QA_RUN_ATTEMPTS = 10
# A live review artifact is at most MAX_REVIEW_AGE old and the QA job timeout is
# 15 minutes; runs can queue behind the per-PR AUTO concurrency group, so this
# conservative margin keeps a long-queued or re-run producer of still-live
# evidence inside the bounded listing.
PRIOR_QA_RUN_START_MARGIN = timedelta(hours=6)
INVENTORY_INCOMPLETE = "QA_WORKFLOW_INVENTORY_INCOMPLETE"
INVENTORY_INVALID = "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"
INVENTORY_DUPLICATE = "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_DUPLICATE"
QA_POLICY_ARTIFACT_NAME = "wow-v17-qa-review-policy.json"
SOURCE_REVIEW_ARTIFACT_NAME = "wow-v17-independent-source-review.json"
TRUST_ROOT_VERSION = 1
SHA = re.compile(r"^[a-f0-9]{40}$")
DIGEST = re.compile(r"^[a-f0-9]{64}$")


class SourceReviewError(ValueError):
    """Raised when independent exact-head review evidence is incomplete."""

    def __init__(self, reason: str, *, diagnostics: dict[str, Any] | None = None):
        super().__init__(reason)
        self.diagnostics = diagnostics


def _require_unique_matching_artifacts(matching: list[Any]) -> Mapping[str, Any]:
    """Distinguish verified absence from conflicting live inventory.

    Zero live matches is typed absence. Two or more live matches is a duplicate
    conflict and must never be collapsed into absence.
    """
    if len(matching) == 0:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_MISSING")
    if len(matching) != 1:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_DUPLICATE")
    record = matching[0]
    _require(isinstance(record, Mapping), "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
    return record


def verify_unique_artifact_inventory(
    records: object,
    *,
    prefix: str,
    expected_artifact_id: int,
    now: datetime | None = None,
) -> None:
    _require(isinstance(records, list) and len(records) <= MAX_ARTIFACT_INVENTORY,
             "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
    _require(isinstance(prefix, str) and prefix.startswith("wow-v17-independent-source-review-"),
             "SOURCE_REVIEW_ARTIFACT_PREFIX_INVALID")
    expected_artifact_id = _positive_int(expected_artifact_id, "SOURCE_REVIEW_ARTIFACT_ID")
    matching = []
    clock = now or datetime.now(timezone.utc)
    _require(clock.tzinfo is not None, "SOURCE_REVIEW_CLOCK_INVALID")
    clock = clock.astimezone(timezone.utc)
    for record in records:
        _require(isinstance(record, Mapping), "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
        name = record.get("name")
        if not isinstance(name, str) or not name.startswith(prefix):
            continue
        _require(isinstance(record.get("expired"), bool), "SOURCE_REVIEW_ARTIFACT_EXPIRY_UNKNOWN")
        _positive_int(record.get("id"), "SOURCE_REVIEW_ARTIFACT_ID")
        if not record["expired"]:
            created = _timestamp(record.get("created_at"), "SOURCE_REVIEW_ARTIFACT_CREATED_AT")
            _require(created <= clock, "SOURCE_REVIEW_ARTIFACT_TIME_INVALID")
            if clock < created + MAX_REVIEW_AGE:
                matching.append(record)
    unique = _require_unique_matching_artifacts(matching)
    _require(unique["id"] == expected_artifact_id, "SOURCE_REVIEW_ARTIFACT_REPLAYED")


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise SourceReviewError(reason)


def _exact_keys(value: object, keys: set[str], name: str) -> Mapping[str, Any]:
    _require(isinstance(value, Mapping), f"{name}_INVALID")
    _require(set(value) == keys, f"{name}_SCHEMA_INVALID")
    return value


def _positive_int(value: object, name: str) -> int:
    _require(isinstance(value, int) and not isinstance(value, bool) and value > 0, f"{name}_INVALID")
    return value


def _is_qa_workflow_run(run: Mapping[str, Any]) -> bool:
    """Authenticate immutable workflow ID + pinned path, not display title.

    Only the protected QA workflow constructs producer context; consumers fetch
    the run from GitHub. Missing, boolean or foreign IDs fail closed.
    """
    workflow_id = run.get("workflow_id")
    return (
        isinstance(workflow_id, int)
        and not isinstance(workflow_id, bool)
        and workflow_id == WORKFLOW_ID
        and run.get("path") == WORKFLOW_PATH
    )


def _repository_full_name(value: object) -> str | None:
    """Resolve a run row's repository name from an API object or a bare string.

    GitHub run listings carry repository objects; legacy receipts and fixtures
    carry the bare name. Any other shape is malformed rather than unrelated, so
    callers HOLD instead of silently skipping a row that may own evidence.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        name = value.get("full_name")
        return name if isinstance(name, str) else None
    return None


def _timestamp(value: object, name: str) -> datetime:
    _require(isinstance(value, str) and bool(value), f"{name}_INVALID")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceReviewError(f"{name}_INVALID") from exc
    _require(parsed.tzinfo is not None, f"{name}_TIMEZONE_MISSING")
    return parsed.astimezone(timezone.utc)


def _utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _github_api_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _is_transient_github_http_status(status: int) -> bool:
    """Timeouts and server-side failures are safe to retry; other 4xx are not."""
    return status == 408 or 500 <= status < 600


def _github_bounded_retry_delay(
    *,
    attempt: int,
    attempts: int,
    headers: Mapping[str, str] | None,
    rate_limited: bool,
    max_sleep_seconds: float,
    remaining_budget_seconds: float,
    fallback_backoff_seconds: float,
) -> float | None:
    if attempt >= attempts - 1:
        return None
    if headers is not None:
        delay = retry_delay(
            headers,
            max_sleep_seconds=float(max_sleep_seconds),
            remaining_budget_seconds=remaining_budget_seconds,
        )
        if delay is not None:
            return delay
        has_wait_hint = (
            "retry-after" in headers or headers.get("x-ratelimit-remaining") == "0"
        )
        if rate_limited or has_wait_hint:
            return None
    remaining = remaining_budget_seconds
    if remaining <= 0:
        return None
    delay = min(
        float(fallback_backoff_seconds) * (2 ** attempt),
        float(max_sleep_seconds),
        remaining,
    )
    return delay if delay > 0 else None


def _github_get_json(
    *,
    repository: str,
    path: str,
    token: str,
    max_attempts: int = GITHUB_API_READ_MAX_ATTEMPTS,
    max_sleep_seconds: float = GITHUB_API_READ_MAX_SLEEP_SECONDS,
    total_budget_seconds: float = GITHUB_API_READ_TOTAL_BUDGET_SECONDS,
    fallback_backoff_seconds: float = GITHUB_API_READ_FALLBACK_BACKOFF_SECONDS,
    sleeper: Callable[[float], None] | None = None,
    opener: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> Any:
    _require(repository == CANONICAL_REPOSITORY, "SOURCE_REVIEW_REPOSITORY_MISMATCH")
    request = Request(
        f"https://api.github.com/repos/{repository}{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "token " + token,
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    sleep_fn = sleeper or _github_api_sleep
    open_fn = opener or urlopen
    now_fn = clock or time.time
    attempts = max(1, min(int(max_attempts), 8))
    started = now_fn()

    def remaining_budget() -> float:
        return float(total_budget_seconds) - (now_fn() - started)

    for attempt in range(attempts):
        try:
            with open_fn(request, timeout=30) as response:
                body = response.read(MAX_DIFF_BYTES * 4 + 1)
        except HTTPError as exc:
            headers = normalize_headers(getattr(exc, "headers", None))
            try:
                error_body = exc.read(GITHUB_API_MAX_ERROR_BODY_BYTES).decode("utf-8", "replace")
            except Exception:
                error_body = ""
            rate_limited = is_rate_limit_response(exc.code, error_body, headers)
            if not rate_limited and not _is_transient_github_http_status(exc.code):
                raise SourceReviewError("SOURCE_REVIEW_GITHUB_API_UNAVAILABLE") from exc
            delay = _github_bounded_retry_delay(
                attempt=attempt,
                attempts=attempts,
                headers=headers,
                rate_limited=rate_limited,
                max_sleep_seconds=float(max_sleep_seconds),
                remaining_budget_seconds=remaining_budget(),
                fallback_backoff_seconds=float(fallback_backoff_seconds),
            )
            if delay is None:
                raise SourceReviewError("SOURCE_REVIEW_GITHUB_API_UNAVAILABLE") from exc
            sleep_fn(delay)
            continue
        except (URLError, TimeoutError, OSError) as exc:
            delay = _github_bounded_retry_delay(
                attempt=attempt,
                attempts=attempts,
                headers=None,
                rate_limited=False,
                max_sleep_seconds=float(max_sleep_seconds),
                remaining_budget_seconds=remaining_budget(),
                fallback_backoff_seconds=float(fallback_backoff_seconds),
            )
            if delay is None:
                raise SourceReviewError("SOURCE_REVIEW_GITHUB_API_UNAVAILABLE") from exc
            sleep_fn(delay)
            continue
        _require(len(body) <= MAX_DIFF_BYTES * 4, "SOURCE_REVIEW_API_RESPONSE_LIMIT_EXCEEDED")
        try:
            return json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise SourceReviewError("SOURCE_REVIEW_GITHUB_API_UNAVAILABLE") from exc
    raise SourceReviewError("SOURCE_REVIEW_GITHUB_API_UNAVAILABLE")


def _github_download_artifact(
    *,
    repository: str,
    artifact_id: int,
    token: str,
    max_attempts: int = GITHUB_API_READ_MAX_ATTEMPTS,
    max_sleep_seconds: float = GITHUB_API_READ_MAX_SLEEP_SECONDS,
    total_budget_seconds: float = GITHUB_API_READ_TOTAL_BUDGET_SECONDS,
    fallback_backoff_seconds: float = GITHUB_API_READ_FALLBACK_BACKOFF_SECONDS,
    sleeper: Callable[[float], None] | None = None,
    api_opener: Callable[..., Any] | None = None,
    blob_opener: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> bytes:
    _require(repository == CANONICAL_REPOSITORY, "SOURCE_REVIEW_REPOSITORY_MISMATCH")
    artifact_id = _positive_int(artifact_id, "SOURCE_REVIEW_ARTIFACT_ID")
    _require(bool(token), "SOURCE_REVIEW_GITHUB_TOKEN_MISSING")
    request = Request(
        f"https://api.github.com/repos/{repository}/actions/artifacts/{artifact_id}/zip",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "token " + token,
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    open_api = api_opener or build_opener(NoRedirect()).open
    open_blob = blob_opener or urlopen
    sleep_fn = sleeper or _github_api_sleep
    now_fn = clock or time.time
    attempts = max(1, min(int(max_attempts), 8))
    started = now_fn()

    def remaining_budget() -> float:
        return float(total_budget_seconds) - (now_fn() - started)

    for attempt in range(attempts):
        try:
            with open_api(request, timeout=30) as response:
                body = response.read(MAX_REVIEW_ARTIFACT_BYTES + 1)
        except HTTPError as exc:
            headers = normalize_headers(getattr(exc, "headers", None))
            if exc.code in {301, 302, 303, 307, 308}:
                location = headers.get("location")
                parsed = urlparse(location or "")
                host = (parsed.hostname or "").lower()
                allowed_host = (
                    host.endswith(".blob.core.windows.net")
                    or host == "github.com"
                    or host.endswith(".githubusercontent.com")
                )
                _require(
                    parsed.scheme == "https" and allowed_host,
                    "SOURCE_REVIEW_ARTIFACT_REDIRECT_UNTRUSTED",
                )
                try:
                    with open_blob(
                        Request(location, headers={"User-Agent": "wow-v17-source-review"}),
                        timeout=30,
                    ) as response:
                        body = response.read(MAX_REVIEW_ARTIFACT_BYTES + 1)
                except HTTPError as blob_error:
                    blob_headers = normalize_headers(getattr(blob_error, "headers", None))
                    try:
                        blob_body = blob_error.read(
                            GITHUB_API_MAX_ERROR_BODY_BYTES
                        ).decode("utf-8", "replace")
                    except Exception:
                        blob_body = ""
                    blob_rate_limited = is_rate_limit_response(
                        blob_error.code, blob_body, blob_headers
                    )
                    if (
                        not blob_rate_limited
                        and not _is_transient_github_http_status(blob_error.code)
                    ):
                        raise SourceReviewError(
                            "SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED"
                        ) from blob_error
                    delay = _github_bounded_retry_delay(
                        attempt=attempt,
                        attempts=attempts,
                        headers=blob_headers,
                        rate_limited=blob_rate_limited,
                        max_sleep_seconds=float(max_sleep_seconds),
                        remaining_budget_seconds=remaining_budget(),
                        fallback_backoff_seconds=float(fallback_backoff_seconds),
                    )
                    if delay is None:
                        raise SourceReviewError(
                            "SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED"
                        ) from blob_error
                    sleep_fn(delay)
                    continue
                except (URLError, TimeoutError, OSError) as download_error:
                    delay = _github_bounded_retry_delay(
                        attempt=attempt,
                        attempts=attempts,
                        headers=None,
                        rate_limited=False,
                        max_sleep_seconds=float(max_sleep_seconds),
                        remaining_budget_seconds=remaining_budget(),
                        fallback_backoff_seconds=float(fallback_backoff_seconds),
                    )
                    if delay is None:
                        raise SourceReviewError(
                            "SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED"
                        ) from download_error
                    sleep_fn(delay)
                    continue
                _require(
                    len(body) <= MAX_REVIEW_ARTIFACT_BYTES,
                    "SOURCE_REVIEW_ARTIFACT_LIMIT_EXCEEDED",
                )
                return body
            try:
                error_body = exc.read(GITHUB_API_MAX_ERROR_BODY_BYTES).decode("utf-8", "replace")
            except Exception:
                error_body = ""
            rate_limited = is_rate_limit_response(exc.code, error_body, headers)
            if not rate_limited and not _is_transient_github_http_status(exc.code):
                raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED") from exc
            delay = _github_bounded_retry_delay(
                attempt=attempt,
                attempts=attempts,
                headers=headers,
                rate_limited=rate_limited,
                max_sleep_seconds=float(max_sleep_seconds),
                remaining_budget_seconds=remaining_budget(),
                fallback_backoff_seconds=float(fallback_backoff_seconds),
            )
            if delay is None:
                raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED") from exc
            sleep_fn(delay)
            continue
        except (URLError, TimeoutError, OSError) as exc:
            delay = _github_bounded_retry_delay(
                attempt=attempt,
                attempts=attempts,
                headers=None,
                rate_limited=False,
                max_sleep_seconds=float(max_sleep_seconds),
                remaining_budget_seconds=remaining_budget(),
                fallback_backoff_seconds=float(fallback_backoff_seconds),
            )
            if delay is None:
                raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED") from exc
            sleep_fn(delay)
            continue
        _require(len(body) <= MAX_REVIEW_ARTIFACT_BYTES, "SOURCE_REVIEW_ARTIFACT_LIMIT_EXCEEDED")
        return body
    raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED")


def resolve_current_source_review(
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
    head_ref: str,
    token: str,
    expected_file_paths: list[str] | None = None,
    expected_workflow_run_id: int | None = None,
    expected_workflow_run_attempt: int | None = None,
    now: datetime | None = None,
    get_json: Any = None,
    download_artifact: Any = None,
) -> dict[str, Any]:
    _require(repository == CANONICAL_REPOSITORY, "SOURCE_REVIEW_REPOSITORY_MISMATCH")
    _positive_int(pr_number, "SOURCE_REVIEW_PR_NUMBER")
    _require(bool(SHA.fullmatch(head_sha)), "SOURCE_REVIEW_HEAD_INVALID")
    _require(isinstance(head_ref, str) and bool(head_ref), "SOURCE_REVIEW_HEAD_REF_INVALID")
    _require(bool(token), "SOURCE_REVIEW_GITHUB_TOKEN_MISSING")
    json_fetch = get_json or (lambda path: _github_get_json(repository=repository, path=path, token=token))
    artifact_fetch = download_artifact or (
        lambda artifact_id: _github_download_artifact(
            repository=repository, artifact_id=artifact_id, token=token
        )
    )

    prefix = f"wow-v17-independent-source-review-{pr_number}-{head_sha}-"
    # GitHub artifact ?name= is an exact-name query, not a prefix filter.
    # When the policy has authenticated the producer run/attempt, this exact
    # repository-wide query preserves duplicate detection and avoids the
    # unbounded unrelated repo inventory that previously failed >2000 rows.
    listing = "/actions/artifacts?"
    if expected_workflow_run_id is not None:
        exact_run_id = _positive_int(expected_workflow_run_id, "SOURCE_REVIEW_RUN_ID")
        exact_attempt = _positive_int(expected_workflow_run_attempt, "SOURCE_REVIEW_RUN_ATTEMPT")
        exact_name = f"{prefix}{exact_run_id}-{exact_attempt}"
        listing = f"/actions/artifacts?name={exact_name}&"
    records: list[dict[str, Any]] = []
    for page in range(1, 21):
        response = json_fetch(f"{listing}per_page=100&page={page}")
        _require(isinstance(response, Mapping) and isinstance(response.get("artifacts"), list),
                 "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
        page_records = response["artifacts"]
        records.extend(page_records)
        _require(len(records) <= MAX_ARTIFACT_INVENTORY, "SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")
        if len(page_records) < 100:
            break
    else:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")

    clock = now or datetime.now(timezone.utc)
    _require(clock.tzinfo is not None, "SOURCE_REVIEW_CLOCK_INVALID")
    matching = []
    for record in records:
        _require(isinstance(record, Mapping), "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
        if not isinstance(record.get("name"), str) or not record["name"].startswith(prefix):
            continue
        _require(isinstance(record.get("expired"), bool), "SOURCE_REVIEW_ARTIFACT_EXPIRY_UNKNOWN")
        if not record["expired"]:
            created = _timestamp(record.get("created_at"), "SOURCE_REVIEW_ARTIFACT_CREATED_AT")
            if created <= clock.astimezone(timezone.utc) < created + MAX_REVIEW_AGE:
                matching.append(record)
    if expected_workflow_run_id is not None:
        expected_workflow_run_id = _positive_int(
            expected_workflow_run_id, "SOURCE_REVIEW_RUN_ID"
        )
        expected_workflow_run_attempt = _positive_int(
            expected_workflow_run_attempt, "SOURCE_REVIEW_RUN_ATTEMPT"
        )
        suffix = f"-{expected_workflow_run_id}-{expected_workflow_run_attempt}"
        matching = [record for record in matching if str(record.get("name", "")).endswith(suffix)]
    else:
        matching.sort(key=lambda record: (_timestamp(record.get("created_at"), "SOURCE_REVIEW_ARTIFACT_CREATED_AT"),
                                          int(record.get("id") or 0)), reverse=True)
        if matching:
            latest_name = matching[0].get("name")
            name_match = re.fullmatch(
                re.escape(prefix) + r"([1-9][0-9]*)-([1-9][0-9]*)", str(latest_name)
            )
            _require(name_match is not None, "SOURCE_REVIEW_ARTIFACT_NAME_INVALID")
            suffix = f"-{name_match.group(1)}-{name_match.group(2)}"
            matching = [record for record in matching if str(record.get("name", "")).endswith(suffix)]
    artifact_meta = _require_unique_matching_artifacts(matching)
    artifact_id = _positive_int(artifact_meta.get("id"), "SOURCE_REVIEW_ARTIFACT_ID")
    artifact_name = artifact_meta.get("name")
    name_match = re.fullmatch(
        re.escape(prefix) + r"([1-9][0-9]*)-([1-9][0-9]*)", str(artifact_name)
    )
    _require(name_match is not None, "SOURCE_REVIEW_ARTIFACT_NAME_INVALID")
    run_id, attempt = name_match.groups()

    verify_unique_artifact_inventory(
        [record for record in records if str(record.get("name", "")).startswith(prefix)
         and str(record.get("name", "")).endswith(f"-{run_id}-{attempt}")],
        prefix=prefix,
        expected_artifact_id=artifact_id,
        now=clock,
    )
    actual_meta = json_fetch(f"/actions/artifacts/{artifact_id}")
    _require(
        isinstance(actual_meta, Mapping)
        and actual_meta.get("id") == artifact_id
        and actual_meta.get("expired") is False
        and actual_meta.get("name") == artifact_name
        and (actual_meta.get("workflow_run") or {}).get("id") == int(run_id),
        "SOURCE_REVIEW_ARTIFACT_PROVENANCE_MISMATCH",
    )
    archive = artifact_fetch(artifact_id)
    try:
        with ZipFile(io.BytesIO(archive)) as zip_file:
            names = zip_file.namelist()
            expected_names = [
                "wow-v17-independent-source-review.json",
                "wow-v17-independent-source-review.json.sha256",
            ]
            _require(sorted(names) == sorted(expected_names), "SOURCE_REVIEW_ARTIFACT_CONTENT_INVALID")
            infos = {info.filename: info for info in zip_file.infolist()}
            _require(
                all(infos[name].file_size <= MAX_REVIEW_ARTIFACT_BYTES for name in expected_names),
                "SOURCE_REVIEW_ARTIFACT_LIMIT_EXCEEDED",
            )
            artifact_bytes = zip_file.read(expected_names[0])
            checksum = zip_file.read(expected_names[1]).decode("ascii").strip()
    except (BadZipFile, KeyError, UnicodeDecodeError, OSError) as exc:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_CONTENT_INVALID") from exc
    _require(
        bool(DIGEST.fullmatch(checksum)) and hashlib.sha256(artifact_bytes).hexdigest() == checksum,
        "SOURCE_REVIEW_ARTIFACT_CHECKSUM_MISMATCH",
    )
    try:
        artifact = json.loads(artifact_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_CONTENT_INVALID") from exc
    if expected_file_paths is not None:
        diff = artifact.get("diff") if isinstance(artifact, Mapping) else None
        paths = diff.get("file_paths") if isinstance(diff, Mapping) else None
        _require(
            paths == sorted(set(expected_file_paths)),
            "SOURCE_REVIEW_DIFF_INVENTORY_MISMATCH",
        )
    run = resolve_source_review_run(
        artifact,
        artifact_id=artifact_id,
        repository=repository,
        token=token,
        now=clock,
        get_json=json_fetch,
    )
    return {"artifact_id": artifact_id, "artifact": artifact, "run": run}


def _commit_metadata(value: object, *, expected_head_sha: str) -> dict[str, Any]:
    _require(isinstance(value, Mapping), "SOURCE_REVIEW_COMMIT_METADATA_INVALID")
    normalized_keys = {
        "sha", "tree_sha", "parent_shas", "message", "author_login", "committer_login",
    }
    if set(value) == normalized_keys:
        sha = value.get("sha")
        tree_sha = value.get("tree_sha")
        parent_shas = value.get("parent_shas")
        message = value.get("message")
        author_login = value.get("author_login")
        committer_login = value.get("committer_login")
        _require(sha == expected_head_sha and bool(SHA.fullmatch(str(sha))),
                 "SOURCE_REVIEW_COMMIT_SHA_MISMATCH")
        _require(isinstance(tree_sha, str) and bool(SHA.fullmatch(tree_sha)),
                 "SOURCE_REVIEW_COMMIT_TREE_INVALID")
        _require(isinstance(parent_shas, list), "SOURCE_REVIEW_COMMIT_PARENTS_INVALID")
        for parent_sha in parent_shas:
            _require(isinstance(parent_sha, str) and bool(SHA.fullmatch(parent_sha)),
                     "SOURCE_REVIEW_COMMIT_PARENTS_INVALID")
        _require(
            isinstance(message, str) and message.strip()
            and len(message.encode("utf-8")) <= 8192,
            "SOURCE_REVIEW_COMMIT_MESSAGE_INVALID",
        )
        for login in (author_login, committer_login):
            _require(login is None or isinstance(login, str), "SOURCE_REVIEW_COMMIT_IDENTITY_INVALID")
        return {
            "sha": sha,
            "tree_sha": tree_sha,
            "parent_shas": list(parent_shas),
            "message": message,
            "author_login": author_login,
            "committer_login": committer_login,
        }
    commit = value.get("commit")
    _require(isinstance(commit, Mapping), "SOURCE_REVIEW_COMMIT_METADATA_INVALID")
    tree = commit.get("tree") or {}
    parents = value.get("parents")
    _require(isinstance(tree, Mapping) and isinstance(parents, list),
             "SOURCE_REVIEW_COMMIT_METADATA_INVALID")
    sha = value.get("sha")
    tree_sha = tree.get("sha")
    _require(sha == expected_head_sha and bool(SHA.fullmatch(str(sha))),
             "SOURCE_REVIEW_COMMIT_SHA_MISMATCH")
    _require(isinstance(tree_sha, str) and bool(SHA.fullmatch(tree_sha)),
             "SOURCE_REVIEW_COMMIT_TREE_INVALID")
    parent_shas = []
    for parent in parents:
        _require(isinstance(parent, Mapping), "SOURCE_REVIEW_COMMIT_PARENTS_INVALID")
        parent_sha = parent.get("sha")
        _require(isinstance(parent_sha, str) and bool(SHA.fullmatch(parent_sha)),
                 "SOURCE_REVIEW_COMMIT_PARENTS_INVALID")
        parent_shas.append(parent_sha)
    message = commit.get("message")
    _require(
        isinstance(message, str) and message.strip()
        and len(message.encode("utf-8")) <= 8192,
        "SOURCE_REVIEW_COMMIT_MESSAGE_INVALID",
    )
    author = value.get("author") or {}
    committer = value.get("committer") or {}
    _require(isinstance(author, Mapping) and isinstance(committer, Mapping),
             "SOURCE_REVIEW_COMMIT_METADATA_INVALID")
    return {
        "sha": sha,
        "tree_sha": tree_sha,
        "parent_shas": parent_shas,
        "message": message,
        "author_login": author.get("login") if isinstance(author.get("login"), str) else None,
        "committer_login": committer.get("login") if isinstance(committer.get("login"), str) else None,
    }


def _validate_patch_counts(patch: str, *, additions: object, deletions: object) -> None:
    _require(
        isinstance(additions, int) and not isinstance(additions, bool) and additions >= 0
        and isinstance(deletions, int) and not isinstance(deletions, bool) and deletions >= 0
        and additions + deletions <= MAX_DIFF_LINES,
        "SOURCE_DIFF_LINE_COUNTS_INVALID",
    )
    lines = patch.splitlines()
    _require(bool(lines), "SOURCE_DIFF_PATCH_INCOMPLETE")
    hunk_re = re.compile(r"^@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?: .*)?$")
    observed_additions = 0
    observed_deletions = 0
    total_additions = 0
    total_deletions = 0
    hunk_old_remaining = 0
    hunk_new_remaining = 0
    in_hunk = False

    for line in lines:
        match = hunk_re.fullmatch(line)
        if match:
            if in_hunk:
                _require(hunk_old_remaining == 0 and hunk_new_remaining == 0,
                         "SOURCE_DIFF_PATCH_HUNK_INCOMPLETE")
            hunk_old_remaining = int(match.group(2) or 1)
            hunk_new_remaining = int(match.group(4) or 1)
            total_deletions += hunk_old_remaining
            total_additions += hunk_new_remaining
            _require(total_additions + total_deletions <= MAX_DIFF_LINES,
                     "SOURCE_DIFF_LINE_COUNTS_INVALID")
            in_hunk = True
            continue
        _require(in_hunk, "SOURCE_DIFF_PATCH_HUNK_INVALID")
        if line.startswith("\\ "):
            continue
        _require(bool(line) and line[0] in {" ", "+", "-"}, "SOURCE_DIFF_PATCH_LINE_INVALID")
        if line[0] in {" ", "-"}:
            hunk_old_remaining -= 1
            _require(hunk_old_remaining >= 0, "SOURCE_DIFF_PATCH_HUNK_OVERFLOW")
        if line[0] in {" ", "+"}:
            hunk_new_remaining -= 1
            _require(hunk_new_remaining >= 0, "SOURCE_DIFF_PATCH_HUNK_OVERFLOW")
        if line[0] == "+":
            observed_additions += 1
        elif line[0] == "-":
            observed_deletions += 1
    _require(in_hunk and hunk_old_remaining == 0 and hunk_new_remaining == 0,
             "SOURCE_DIFF_PATCH_HUNK_INCOMPLETE")
    _require(
        observed_additions == additions and observed_deletions == deletions,
        "SOURCE_DIFF_PATCH_COUNTS_MISMATCH",
    )


def canonical_diff(files: object, *, expected_count: object) -> tuple[list[dict[str, Any]], str]:
    _require(isinstance(expected_count, int) and not isinstance(expected_count, bool),
             "SOURCE_DIFF_COUNT_INVALID")
    _require(0 < expected_count <= MAX_DIFF_FILES, "SOURCE_DIFF_LIMIT_EXCEEDED")
    _require(isinstance(files, list) and len(files) == expected_count, "SOURCE_DIFF_INCOMPLETE")
    normalized = []
    paths = set()
    total_bytes = 0
    for file in files:
        file = _exact_keys(
            file,
            {"filename", "previous_filename", "status", "patch", "additions", "deletions"},
            "SOURCE_DIFF_FILE",
        )
        filename = file.get("filename")
        previous = file.get("previous_filename")
        status = file.get("status")
        patch = file.get("patch")
        _require(isinstance(filename, str) and filename and "\x00" not in filename, "SOURCE_DIFF_PATH_INVALID")
        _require(previous is None or isinstance(previous, str), "SOURCE_DIFF_PATH_INVALID")
        _require(isinstance(status, str) and status, "SOURCE_DIFF_STATUS_INVALID")
        _require(isinstance(patch, str), "SOURCE_DIFF_PATCH_MISSING")
        _validate_patch_counts(
            patch, additions=file.get("additions"), deletions=file.get("deletions")
        )
        _require(filename not in paths, "SOURCE_DIFF_DUPLICATE_PATH")
        paths.add(filename)
        total_bytes += len(patch.encode("utf-8"))
        _require(total_bytes <= MAX_DIFF_BYTES, "SOURCE_DIFF_LIMIT_EXCEEDED")
        normalized.append({
            "filename": filename,
            "previous_filename": previous,
            "status": status,
            "patch": patch,
            "additions": file["additions"],
            "deletions": file["deletions"],
        })
    normalized.sort(key=lambda item: item["filename"])
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return normalized, hashlib.sha256(canonical).hexdigest()


def file_coverage_diagnostics(reviewed_files: object, file_paths: list[str]) -> dict[str, int]:
    """Secret-free counts for failed coverage validation. Never echoes provider text."""
    expected = [path for path in file_paths if isinstance(path, str)]
    expected_set = set(expected)
    returned = reviewed_files if isinstance(reviewed_files, list) else []
    returned_paths = [path for path in returned if isinstance(path, str)]
    seen: set[str] = set()
    unique: list[str] = []
    duplicates = 0
    for path in returned_paths:
        if path in seen:
            duplicates += 1
        else:
            seen.add(path)
            unique.append(path)
    returned_set = set(unique)
    return {
        "expected_count": len(expected),
        "returned_count": len(returned_paths),
        "returned_unique_count": len(returned_set),
        "missing_count": len(expected_set - returned_set),
        "extra_count": len(returned_set - expected_set),
        "duplicate_count": duplicates,
    }


def _validate_review_result(
    result: object, *, head_sha: str, diff_sha256: str, file_paths: list[str]
) -> dict[str, Any]:
    result = _exact_keys(
        result,
        {
            "decision", "summary", "reviewed_head_sha", "reviewed_diff_sha256",
            "reviewed_files", "assessment", "findings",
        },
        "MODEL_REVIEW",
    )
    _require(result.get("decision") in {"PASS", "REJECT"}, "MODEL_REVIEW_DECISION_INVALID")
    _require(
        isinstance(result.get("summary"), str)
        and result["summary"].strip()
        and len(result["summary"]) <= 4000,
        "MODEL_REVIEW_SUMMARY_MISSING",
    )
    _require(result.get("reviewed_head_sha") == head_sha, "MODEL_REVIEW_HEAD_MISMATCH")
    _require(result.get("reviewed_diff_sha256") == diff_sha256, "MODEL_REVIEW_DIFF_MISMATCH")
    reviewed_files = result.get("reviewed_files")
    coverage_ok = (
        isinstance(reviewed_files, list)
        and all(isinstance(path, str) for path in reviewed_files)
        and sorted(reviewed_files) == file_paths
        and len(set(reviewed_files)) == len(file_paths)
    )
    if not coverage_ok:
        raise SourceReviewError(
            "MODEL_REVIEW_FILE_COVERAGE_INCOMPLETE",
            diagnostics=file_coverage_diagnostics(reviewed_files, file_paths),
        )
    assessment = _exact_keys(
        result.get("assessment"),
        {"source_review", "security_review", "probability_integrity_review"},
        "MODEL_REVIEW_ASSESSMENT",
    )
    _require(
        all(value in {"PASS", "FAIL"} for value in assessment.values()),
        "MODEL_REVIEW_ASSESSMENT_INVALID",
    )
    findings = result.get("findings")
    _require(isinstance(findings, list) and len(findings) <= 50, "MODEL_REVIEW_FINDINGS_INVALID")
    normalized_findings = []
    for finding in findings:
        finding = _exact_keys(finding, {"severity", "file", "detail", "evidence"}, "MODEL_REVIEW_FINDING")
        _require(finding.get("severity") in {"critical", "high", "medium", "low"},
                 "MODEL_REVIEW_FINDING_SEVERITY_INVALID")
        _require(finding.get("file") in file_paths, "MODEL_REVIEW_FINDING_FILE_UNKNOWN")
        _require(
            all(isinstance(finding.get(key), str) and finding[key].strip() for key in ("detail", "evidence")),
            "MODEL_REVIEW_FINDING_INCOMPLETE",
        )
        _require(
            all(len(finding[key]) <= 4000 for key in ("detail", "evidence")),
            "MODEL_REVIEW_FINDING_LIMIT_EXCEEDED",
        )
        normalized_findings.append(dict(finding))
    if any(finding["severity"] in {"critical", "high"} for finding in normalized_findings):
        _require(result.get("decision") == "REJECT", "MODEL_REVIEW_HIGH_FINDING_NOT_REJECTED")
    if result.get("decision") == "PASS":
        _require(all(value == "PASS" for value in assessment.values()),
                 "MODEL_REVIEW_ASSESSMENT_FAILED")
    else:
        _require(
            any(value == "FAIL" for value in assessment.values()) or bool(normalized_findings),
            "MODEL_REVIEW_REJECTION_EVIDENCE_MISSING",
        )
    return {
        "decision": result["decision"],
        "summary": result["summary"].strip(),
        "assessment": dict(assessment),
        "findings": normalized_findings,
        "reviewed_files": file_paths,
    }


def build_artifact(
    *,
    repository: str,
    pr: Mapping[str, Any],
    files: object,
    commit: object,
    review_result: object,
    run: Mapping[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    _require(repository == CANONICAL_REPOSITORY, "SOURCE_REVIEW_REPOSITORY_MISMATCH")
    _require(pr.get("state") == "open" and pr.get("draft") is False and not pr.get("merged_at"),
             "SOURCE_REVIEW_PR_NOT_READY")
    _require(pr.get("number") == _positive_int(pr.get("number"), "SOURCE_REVIEW_PR_NUMBER"),
             "SOURCE_REVIEW_PR_NUMBER_INVALID")
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    author = pr.get("user") or {}
    _require(isinstance(head, Mapping) and isinstance(base, Mapping) and isinstance(author, Mapping),
             "SOURCE_REVIEW_PR_IDENTITY_INVALID")
    head_sha = head.get("sha")
    head_ref = head.get("ref")
    base_sha = base.get("sha")
    _require(isinstance(head_sha, str) and bool(SHA.fullmatch(head_sha)), "SOURCE_REVIEW_HEAD_INVALID")
    _require(isinstance(head_ref, str) and bool(head_ref), "SOURCE_REVIEW_HEAD_REF_INVALID")
    _require(isinstance(base_sha, str) and bool(SHA.fullmatch(base_sha)), "SOURCE_REVIEW_BASE_SHA_INVALID")
    _require(
        (head.get("repo") or {}).get("full_name") == repository
        and (base.get("repo") or {}).get("full_name") == repository
        and base.get("ref") == "main",
        "SOURCE_REVIEW_REPOSITORY_OR_BASE_MISMATCH",
    )
    author_id = _positive_int(author.get("id"), "SOURCE_REVIEW_AUTHOR_ID")
    author_login = author.get("login")
    _require(isinstance(author_login, str) and author_login.strip(), "SOURCE_REVIEW_AUTHOR_LOGIN_INVALID")
    changed_count = pr.get("changed_files")
    normalized_files, diff_sha256 = canonical_diff(files, expected_count=changed_count)
    commit_metadata = _commit_metadata(commit, expected_head_sha=head_sha)
    file_paths = [item["filename"] for item in normalized_files]
    review = _validate_review_result(
        review_result, head_sha=head_sha, diff_sha256=diff_sha256, file_paths=file_paths
    )

    run_id = _positive_int(run.get("id"), "SOURCE_REVIEW_RUN_ID")
    attempt = _positive_int(run.get("run_attempt"), "SOURCE_REVIEW_RUN_ATTEMPT")
    source_event = run.get("event")
    run_repository = run.get("repository")
    run_repository_name = (
        run_repository if isinstance(run_repository, str)
        else run_repository.get("full_name") if isinstance(run_repository, Mapping)
        else None
    )
    _require(
        _is_qa_workflow_run(run)
        and source_event in {"workflow_dispatch", "workflow_run"}
        and run.get("head_branch") == "main"
        and run_repository_name == repository,
        "SOURCE_REVIEW_WORKFLOW_IDENTITY_MISMATCH",
    )
    source_head_sha = run.get("head_sha")
    _require(isinstance(source_head_sha, str) and bool(SHA.fullmatch(source_head_sha)),
             "SOURCE_REVIEW_WORKFLOW_HEAD_INVALID")
    clock = now or datetime.now(timezone.utc)
    _require(clock.tzinfo is not None, "SOURCE_REVIEW_CLOCK_INVALID")
    expires = clock.astimezone(timezone.utc) + MAX_REVIEW_AGE
    return {
        "schema_version": 1,
        "repository": repository,
        "target": {
            "pr_number": pr["number"],
            "author": {"id": author_id, "login": author_login},
            "base_ref": "main",
            "base_sha": base_sha,
            "head_ref": head_ref,
            "head_sha": head_sha,
        },
        "diff": {
            "sha256": diff_sha256,
            "file_count": len(file_paths),
            "file_paths": file_paths,
        },
        "commit": commit_metadata,
        "review": review,
        "source": {
            "run_id": str(run_id),
            "run_attempt": attempt,
            "workflow_name": WORKFLOW_NAME,
            "workflow_path": WORKFLOW_PATH,
            "event": source_event,
            "head_branch": "main",
            "head_sha": source_head_sha,
            "provider_identity": PROVIDER_IDENTITY,
            "credential_scope": CREDENTIAL_SCOPE,
        },
        "created_at_utc": _utc(clock),
        "expires_at_utc": _utc(expires),
    }


def capture_pr_evidence(
    *, repository: str, pr_number: int, expected_head_sha: str, token: str
) -> dict[str, Any]:
    _require(repository == CANONICAL_REPOSITORY, "SOURCE_REVIEW_REPOSITORY_MISMATCH")
    _positive_int(pr_number, "SOURCE_REVIEW_PR_NUMBER")
    _require(bool(SHA.fullmatch(expected_head_sha)), "SOURCE_REVIEW_EXPECTED_HEAD_INVALID")
    _require(bool(token), "SOURCE_REVIEW_GITHUB_TOKEN_MISSING")

    def get_json(path: str) -> Any:
        return _github_get_json(repository=repository, path=path, token=token)

    def pr_identity() -> dict[str, Any]:
        value = get_json(f"/pulls/{pr_number}")
        _require(isinstance(value, Mapping), "SOURCE_REVIEW_PR_EVIDENCE_INVALID")
        head = value.get("head") or {}
        base = value.get("base") or {}
        user = value.get("user") or {}
        _require(isinstance(head, Mapping) and isinstance(base, Mapping) and isinstance(user, Mapping),
                 "SOURCE_REVIEW_PR_IDENTITY_INVALID")
        _require(
            value.get("number") == pr_number
            and value.get("state") == "open"
            and value.get("draft") is False
            and not value.get("merged_at"),
            "SOURCE_REVIEW_PR_NOT_READY",
        )
        base_sha = base.get("sha")
        _require(
            head.get("sha") == expected_head_sha
            and isinstance(head.get("ref"), str)
            and bool(head.get("ref"))
            and (head.get("repo") or {}).get("full_name") == repository
            and base.get("ref") == "main"
            and isinstance(base_sha, str)
            and bool(SHA.fullmatch(base_sha))
            and (base.get("repo") or {}).get("full_name") == repository,
            "SOURCE_REVIEW_PR_IDENTITY_MISMATCH",
        )
        return {
            "number": pr_number,
            "state": value["state"],
            "draft": value["draft"],
            "merged_at": value.get("merged_at"),
            "changed_files": value.get("changed_files"),
            "user": {"id": user.get("id"), "login": user.get("login")},
            "head": {
                "sha": head.get("sha"),
                "ref": head.get("ref"),
                "repo": {"full_name": (head.get("repo") or {}).get("full_name")},
            },
            "base": {
                "ref": base.get("ref"),
                "sha": base_sha,
                "repo": {"full_name": (base.get("repo") or {}).get("full_name")},
            },
        }

    initial = pr_identity()
    expected_count = initial.get("changed_files")
    _require(
        isinstance(expected_count, int) and not isinstance(expected_count, bool)
        and 0 < expected_count <= MAX_DIFF_FILES,
        "SOURCE_REVIEW_DIFF_LIMIT_EXCEEDED",
    )
    api_files = get_json(f"/pulls/{pr_number}/files?per_page={MAX_DIFF_FILES}&page=1")
    _require(isinstance(api_files, list), "SOURCE_REVIEW_DIFF_INVENTORY_INVALID")
    files = [
        {
            "filename": item.get("filename"),
            "previous_filename": item.get("previous_filename"),
            "status": item.get("status"),
            "patch": item.get("patch"),
            "additions": item.get("additions"),
            "deletions": item.get("deletions"),
        }
        for item in api_files
        if isinstance(item, Mapping)
    ]
    _require(len(files) == len(api_files), "SOURCE_REVIEW_DIFF_INVENTORY_INVALID")
    normalized, digest = canonical_diff(files, expected_count=expected_count)
    commit = get_json(f"/commits/{expected_head_sha}")
    commit_metadata = _commit_metadata(commit, expected_head_sha=expected_head_sha)
    current = pr_identity()
    _require(current == initial, "SOURCE_REVIEW_PR_MOVED_DURING_CAPTURE")
    return {
        "pr": initial,
        "files": normalized,
        "commit": commit_metadata,
        "diff_sha256": digest,
    }


def _artifact_target(artifact_target: object, *, require_base_sha: bool = False) -> Mapping[str, Any]:
    """Accept legacy base_ref-only targets and current base_sha-bound targets.

    Legacy receipts lacking base_sha remain verifiable for their original
    producer/consumer path, but must not be selected for same-evidence reuse
    across an unproved base context (require_base_sha=True).
    """
    _require(isinstance(artifact_target, Mapping), "SOURCE_REVIEW_TARGET_INVALID")
    keys = set(artifact_target)
    legacy = {"pr_number", "author", "base_ref", "head_ref", "head_sha"}
    current = legacy | {"base_sha"}
    _require(keys == legacy or keys == current, "SOURCE_REVIEW_TARGET_SCHEMA_INVALID")
    if require_base_sha:
        _require(keys == current, "SOURCE_REVIEW_BASE_SHA_UNPROVED")
    return _exact_keys(artifact_target, keys, "SOURCE_REVIEW_TARGET")


def verify_artifact(
    artifact: object,
    *,
    run: Mapping[str, Any],
    expected_repository: str,
    expected_pr_number: int,
    expected_head_sha: str,
    expected_head_ref: str,
    expected_attempt: int | None = None,
    expected_base_sha: str | None = None,
    require_base_sha: bool = False,
    now: datetime | None = None,
    producer_context: bool = False,
) -> None:
    keys = {
        "schema_version", "repository", "target", "diff", "commit", "review", "source",
        "created_at_utc", "expires_at_utc",
    }
    artifact = _exact_keys(artifact, keys, "SOURCE_REVIEW_ARTIFACT")
    _require(artifact.get("schema_version") == 1, "SOURCE_REVIEW_SCHEMA_VERSION_UNSUPPORTED")
    _require(artifact.get("repository") == expected_repository == CANONICAL_REPOSITORY,
             "SOURCE_REVIEW_REPOSITORY_MISMATCH")
    target = _artifact_target(
        artifact.get("target"),
        require_base_sha=require_base_sha or expected_base_sha is not None,
    )
    _require(target.get("pr_number") == expected_pr_number, "SOURCE_REVIEW_PR_NUMBER_MISMATCH")
    _require(target.get("base_ref") == "main", "SOURCE_REVIEW_BASE_MISMATCH")
    _require(target.get("head_sha") == expected_head_sha and bool(SHA.fullmatch(expected_head_sha)),
             "SOURCE_REVIEW_HEAD_MISMATCH")
    _require(target.get("head_ref") == expected_head_ref, "SOURCE_REVIEW_HEAD_REF_MISMATCH")
    if "base_sha" in target:
        base_sha = target.get("base_sha")
        _require(isinstance(base_sha, str) and bool(SHA.fullmatch(base_sha)),
                 "SOURCE_REVIEW_BASE_SHA_INVALID")
        if expected_base_sha is not None:
            _require(
                isinstance(expected_base_sha, str) and bool(SHA.fullmatch(expected_base_sha))
                and base_sha == expected_base_sha,
                "SOURCE_REVIEW_BASE_SHA_MISMATCH",
            )
    author = _exact_keys(target.get("author"), {"id", "login"}, "SOURCE_REVIEW_AUTHOR")
    _positive_int(author.get("id"), "SOURCE_REVIEW_AUTHOR_ID")
    _require(isinstance(author.get("login"), str) and author["login"].strip(),
             "SOURCE_REVIEW_AUTHOR_LOGIN_INVALID")
    commit = _exact_keys(
        artifact.get("commit"),
        {"sha", "tree_sha", "parent_shas", "message", "author_login", "committer_login"},
        "SOURCE_REVIEW_COMMIT",
    )
    _require(commit.get("sha") == expected_head_sha, "SOURCE_REVIEW_COMMIT_SHA_MISMATCH")
    _require(isinstance(commit.get("tree_sha"), str) and bool(SHA.fullmatch(commit["tree_sha"])),
             "SOURCE_REVIEW_COMMIT_TREE_INVALID")
    parents = commit.get("parent_shas")
    _require(
        isinstance(parents, list) and all(isinstance(parent, str) and bool(SHA.fullmatch(parent))
                                          for parent in parents),
        "SOURCE_REVIEW_COMMIT_PARENTS_INVALID",
    )
    _require(
        isinstance(commit.get("message"), str) and commit["message"].strip()
        and len(commit["message"].encode("utf-8")) <= 8192,
        "SOURCE_REVIEW_COMMIT_MESSAGE_INVALID",
    )
    for key in ("author_login", "committer_login"):
        _require(commit.get(key) is None or isinstance(commit.get(key), str),
                 "SOURCE_REVIEW_COMMIT_IDENTITY_INVALID")

    diff = _exact_keys(artifact.get("diff"), {"sha256", "file_count", "file_paths"}, "SOURCE_REVIEW_DIFF")
    _require(isinstance(diff.get("sha256"), str) and bool(DIGEST.fullmatch(diff["sha256"])),
             "SOURCE_REVIEW_DIFF_DIGEST_INVALID")
    paths = diff.get("file_paths")
    _require(
        isinstance(paths, list) and 0 < len(paths) <= MAX_DIFF_FILES
        and all(isinstance(path, str) and path for path in paths)
        and paths == sorted(set(paths))
        and diff.get("file_count") == len(paths),
        "SOURCE_REVIEW_DIFF_INVENTORY_INVALID",
    )
    review = _exact_keys(
        artifact.get("review"),
        {"decision", "summary", "assessment", "findings", "reviewed_files"},
        "SOURCE_REVIEW_DECISION",
    )
    decision = review.get("decision")
    _require(decision in {"PASS", "REJECT"}, "SOURCE_REVIEW_DECISION_INVALID")
    _require(
        isinstance(review.get("summary"), str)
        and review["summary"].strip()
        and len(review["summary"]) <= 4000,
        "SOURCE_REVIEW_SUMMARY_MISSING",
    )
    assessment = _exact_keys(
        review.get("assessment"),
        {"source_review", "security_review", "probability_integrity_review"},
        "SOURCE_REVIEW_ASSESSMENT",
    )
    _require(review.get("reviewed_files") == paths, "SOURCE_REVIEW_FILE_COVERAGE_INCOMPLETE")
    if decision == "PASS":
        _require(all(value == "PASS" for value in assessment.values()),
                 "SOURCE_REVIEW_ASSESSMENT_FAILED")
    findings = review.get("findings")
    _require(isinstance(findings, list) and len(findings) <= 50, "SOURCE_REVIEW_FINDINGS_INVALID")
    for finding in findings:
        finding = _exact_keys(finding, {"severity", "file", "detail", "evidence"}, "SOURCE_REVIEW_FINDING")
        _require(finding.get("severity") in {"critical", "high", "medium", "low"},
                 "SOURCE_REVIEW_FINDING_SEVERITY_INVALID")
        _require(finding.get("file") in paths, "SOURCE_REVIEW_FINDING_FILE_UNKNOWN")
        _require(all(isinstance(finding.get(key), str) and finding[key].strip()
                     for key in ("detail", "evidence")), "SOURCE_REVIEW_FINDING_INCOMPLETE")
        _require(all(len(finding[key]) <= 4000 for key in ("detail", "evidence")),
                 "SOURCE_REVIEW_FINDING_LIMIT_EXCEEDED")
        _require(
            decision == "REJECT" or finding.get("severity") not in {"critical", "high"},
            "SOURCE_REVIEW_HIGH_FINDING_NOT_REJECTED",
        )
    if decision == "REJECT":
        _require(
            any(value == "FAIL" for value in assessment.values()) or bool(findings),
            "SOURCE_REVIEW_REJECTION_EVIDENCE_MISSING",
        )

    source = _exact_keys(
        artifact.get("source"),
        {
            "run_id", "run_attempt", "workflow_name", "workflow_path", "event", "head_branch",
            "head_sha", "provider_identity", "credential_scope",
        },
        "SOURCE_REVIEW_PROVENANCE",
    )
    source_run_id = source.get("run_id")
    _require(
        isinstance(source_run_id, str)
        and bool(re.fullmatch(r"[1-9][0-9]*", source_run_id))
        and source_run_id == str(run.get("id")),
        "SOURCE_REVIEW_RUN_ID_MISMATCH",
    )
    attempt = _positive_int(source.get("run_attempt"), "SOURCE_REVIEW_RUN_ATTEMPT")
    _require(expected_attempt is None or attempt == expected_attempt, "SOURCE_REVIEW_RUN_ATTEMPT_MISMATCH")
    _require(run.get("run_attempt") == attempt, "SOURCE_REVIEW_RUN_ATTEMPT_MISMATCH")
    _require(
        source.get("workflow_name") == WORKFLOW_NAME
        and source.get("workflow_path") == WORKFLOW_PATH
        and source.get("event") in {"workflow_dispatch", "workflow_run"}
        and source.get("head_branch") == "main"
        and source.get("head_sha") == run.get("head_sha")
        and source.get("provider_identity") == PROVIDER_IDENTITY
        and source.get("credential_scope") == CREDENTIAL_SCOPE,
        "SOURCE_REVIEW_PROVENANCE_MISMATCH",
    )
    if producer_context:
        repository = run.get("repository")
        repository_name = (
            repository if isinstance(repository, str)
            else repository.get("full_name") if isinstance(repository, Mapping)
            else None
        )
        _require(
            _is_qa_workflow_run(run)
            and run.get("event") == source.get("event")
            and run.get("head_branch") == "main"
            and repository_name == expected_repository,
            "SOURCE_REVIEW_PRODUCER_CONTEXT_UNTRUSTED",
        )
    else:
        repository = run.get("repository")
        head_repository = run.get("head_repository")
        _require(
            _is_qa_workflow_run(run)
            and run.get("event") == source.get("event")
            and run.get("head_branch") == "main"
            and isinstance(head_repository, Mapping)
            and head_repository.get("full_name") == expected_repository
            and isinstance(repository, Mapping)
            and repository.get("full_name") == expected_repository
            and run.get("status") == "completed"
            and run.get("conclusion") == "success",
            "SOURCE_REVIEW_WORKFLOW_RUN_UNTRUSTED",
        )
    created = _timestamp(artifact.get("created_at_utc"), "SOURCE_REVIEW_CREATED_AT")
    expires = _timestamp(artifact.get("expires_at_utc"), "SOURCE_REVIEW_EXPIRY")
    _require(expires == created + MAX_REVIEW_AGE, "SOURCE_REVIEW_EXPIRY_MISMATCH")
    clock = now or datetime.now(timezone.utc)
    _require(clock.tzinfo is not None, "SOURCE_REVIEW_CLOCK_INVALID")
    _require(created <= clock.astimezone(timezone.utc) < expires, "SOURCE_REVIEW_EXPIRED_OR_FUTURE")


def write_artifact(artifact: Mapping[str, Any], output: Path) -> None:
    payload = (json.dumps(artifact, indent=2, sort_keys=True) + "\n").encode("utf-8")
    output.write_bytes(payload)
    output.with_suffix(output.suffix + ".sha256").write_text(
        hashlib.sha256(payload).hexdigest() + "\n", encoding="ascii"
    )


def resolve_source_review_run(
    artifact: object,
    *,
    artifact_id: int,
    repository: str,
    token: str,
    now: datetime | None = None,
    get_json: Any = None,
) -> Mapping[str, Any]:
    _require(bool(token), "SOURCE_REVIEW_GITHUB_TOKEN_MISSING")
    _require(isinstance(artifact, Mapping), "SOURCE_REVIEW_ARTIFACT_INVALID")
    source = artifact.get("source") or {}
    target = artifact.get("target") or {}
    _require(isinstance(source, Mapping) and isinstance(target, Mapping),
             "SOURCE_REVIEW_PROVENANCE_INVALID")
    run_id = source.get("run_id")
    _require(isinstance(run_id, str) and bool(re.fullmatch(r"[1-9][0-9]*", run_id)),
             "SOURCE_REVIEW_RUN_ID_INVALID")
    attempt = _positive_int(source.get("run_attempt"), "SOURCE_REVIEW_RUN_ATTEMPT")
    pr_number = _positive_int(target.get("pr_number"), "SOURCE_REVIEW_PR_NUMBER")
    head_sha = target.get("head_sha")
    head_ref = target.get("head_ref")
    _require(isinstance(head_sha, str) and bool(SHA.fullmatch(head_sha)),
             "SOURCE_REVIEW_HEAD_INVALID")
    _require(isinstance(head_ref, str) and bool(head_ref), "SOURCE_REVIEW_HEAD_REF_INVALID")
    artifact_id = _positive_int(artifact_id, "SOURCE_REVIEW_ARTIFACT_ID")

    json_fetch = get_json or (lambda path: _github_get_json(repository=repository, path=path, token=token))
    run = json_fetch(f"/actions/runs/{run_id}")
    artifact_meta = json_fetch(f"/actions/artifacts/{artifact_id}")
    expected_name = (
        f"wow-v17-independent-source-review-{pr_number}-{head_sha}-{run_id}-{attempt}"
    )
    _require(
        isinstance(artifact_meta, Mapping)
        and artifact_meta.get("id") == artifact_id
        and artifact_meta.get("expired") is False
        and artifact_meta.get("name") == expected_name
        and (artifact_meta.get("workflow_run") or {}).get("id") == int(run_id),
        "SOURCE_REVIEW_ARTIFACT_PROVENANCE_MISMATCH",
    )

    # Exact-name inventory only. A repository-wide artifact crawl overflows the
    # 2000-row guard on this repo and was the Release Authority HOLD on #3038
    # (SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED) even after the exact
    # receipt was already located by id/name.
    records = []
    listing = f"/actions/artifacts?name={expected_name}&"
    for page in range(1, 21):
        response = json_fetch(f"{listing}per_page=100&page={page}")
        _require(isinstance(response, Mapping) and isinstance(response.get("artifacts"), list),
                 "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
        page_records = response["artifacts"]
        records.extend(page_records)
        _require(len(records) <= MAX_ARTIFACT_INVENTORY,
                 "SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")
        if len(page_records) < 100:
            break
    else:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")
    verify_unique_artifact_inventory(
        [
            record for record in records
            if isinstance(record, Mapping)
            and isinstance(record.get("name"), str)
            and record["name"].startswith(f"wow-v17-independent-source-review-{pr_number}-{head_sha}-")
            and record["name"].endswith(f"-{run_id}-{attempt}")
        ],
        prefix=f"wow-v17-independent-source-review-{pr_number}-{head_sha}-",
        expected_artifact_id=artifact_id,
        now=now,
    )
    verify_artifact(
        artifact,
        run=run,
        expected_repository=repository,
        expected_pr_number=pr_number,
        expected_head_sha=head_sha,
        expected_head_ref=head_ref,
        expected_attempt=attempt,
        now=now,
    )
    return run


def build_qa_review_policy(
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
    head_ref: str,
    mode: str,
    run: Mapping[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    _require(repository == CANONICAL_REPOSITORY, "QA_POLICY_REPOSITORY_MISMATCH")
    _positive_int(pr_number, "QA_POLICY_PR_NUMBER")
    _require(bool(SHA.fullmatch(head_sha)), "QA_POLICY_HEAD_INVALID")
    _require(isinstance(head_ref, str) and bool(head_ref), "QA_POLICY_HEAD_REF_INVALID")
    _require(
        mode in {"legacy", "independent", "canary", "zero_credit", "provider_advisory"},
        "QA_POLICY_MODE_INVALID",
    )
    _require(isinstance(run, Mapping), "QA_POLICY_RUN_INVALID")
    _positive_int(run.get("id"), "QA_POLICY_RUN_ID")
    attempt = _positive_int(run.get("run_attempt"), "QA_POLICY_RUN_ATTEMPT")
    _require(
        _is_qa_workflow_run(run)
        and run.get("event") in {"workflow_dispatch", "workflow_run"}
        and run.get("head_branch") == "main"
        and run.get("repository") == repository
        and isinstance(run.get("head_sha"), str)
        and bool(SHA.fullmatch(run["head_sha"])),
        "QA_POLICY_RUN_IDENTITY_INVALID",
    )
    _require(mode != "canary" or run.get("event") == "workflow_dispatch",
             "QA_POLICY_CANARY_REQUIRES_DISPATCH")
    clock = now or datetime.now(timezone.utc)
    _require(clock.tzinfo is not None, "QA_POLICY_CLOCK_INVALID")
    created = clock.astimezone(timezone.utc)
    return {
        "schema_version": 1,
        "repository": repository,
        "target": {
            "pr_number": pr_number,
            "head_sha": head_sha,
            "head_ref": head_ref,
        },
        "mode": mode,
        "canary_scope": {"pr_number": pr_number, "head_sha": head_sha} if mode == "canary" else None,
        "source": {
            "run_id": str(run["id"]),
            "run_attempt": attempt,
            "workflow_name": WORKFLOW_NAME,
            "workflow_path": WORKFLOW_PATH,
            "event": run["event"],
            "head_branch": "main",
            "head_sha": run["head_sha"],
            "repository": repository,
        },
        "created_at_utc": _utc(created),
        "expires_at_utc": _utc(created + MAX_REVIEW_AGE),
    }


def verify_qa_review_policy(
    artifact: object,
    *,
    run: Mapping[str, Any],
    expected_repository: str,
    expected_pr_number: int,
    expected_head_sha: str,
    expected_attempt: int,
    now: datetime | None = None,
) -> None:
    artifact = _exact_keys(
        artifact,
        {"schema_version", "repository", "target", "mode", "canary_scope", "source",
         "created_at_utc", "expires_at_utc"},
        "QA_POLICY_ARTIFACT",
    )
    _require(artifact.get("schema_version") == 1, "QA_POLICY_SCHEMA_VERSION_UNSUPPORTED")
    _require(artifact.get("repository") == expected_repository == CANONICAL_REPOSITORY,
             "QA_POLICY_REPOSITORY_MISMATCH")
    target = _exact_keys(artifact.get("target"), {"pr_number", "head_sha", "head_ref"}, "QA_POLICY_TARGET")
    _require(target.get("pr_number") == expected_pr_number, "QA_POLICY_PR_NUMBER_MISMATCH")
    _require(target.get("head_sha") == expected_head_sha and bool(SHA.fullmatch(expected_head_sha)),
             "QA_POLICY_HEAD_MISMATCH")
    _require(isinstance(target.get("head_ref"), str) and bool(target["head_ref"]),
             "QA_POLICY_HEAD_REF_INVALID")
    policy_mode = artifact.get("mode")
    _require(
        policy_mode in {"legacy", "independent", "canary", "zero_credit", "provider_advisory"},
        "QA_POLICY_MODE_INVALID",
    )
    scope = artifact.get("canary_scope")
    if policy_mode == "canary":
        _require(
            scope == {"pr_number": expected_pr_number, "head_sha": expected_head_sha},
            "QA_POLICY_CANARY_SCOPE_MISMATCH",
        )
    else:
        _require(scope is None, "QA_POLICY_CANARY_SCOPE_UNEXPECTED")

    source = _exact_keys(
        artifact.get("source"),
        {"run_id", "run_attempt", "workflow_name", "workflow_path", "event", "head_branch",
         "head_sha", "repository"},
        "QA_POLICY_SOURCE",
    )
    run_id = _positive_int(run.get("id"), "QA_POLICY_RUN_ID")
    attempt = _positive_int(source.get("run_attempt"), "QA_POLICY_RUN_ATTEMPT")
    _require(
        source.get("run_id") == str(run_id)
        and attempt == expected_attempt == run.get("run_attempt")
        and source.get("workflow_name") == WORKFLOW_NAME
        and source.get("workflow_path") == WORKFLOW_PATH
        and _is_qa_workflow_run(run)
        and source.get("event") == run.get("event")
        and source.get("event") in {"workflow_dispatch", "workflow_run"}
        and source.get("head_branch") == run.get("head_branch") == "main"
        and source.get("head_sha") == run.get("head_sha")
        and source.get("repository") == expected_repository
        and (run.get("repository") or {}).get("full_name") == expected_repository
        and (run.get("head_repository") or {}).get("full_name") == expected_repository
        and run.get("status") == "completed"
        and run.get("conclusion") in {"success", "failure"},
        "QA_POLICY_RUN_PROVENANCE_MISMATCH",
    )
    _require(policy_mode != "canary" or source.get("event") == "workflow_dispatch",
             "QA_POLICY_CANARY_REQUIRES_DISPATCH")
    created = _timestamp(artifact.get("created_at_utc"), "QA_POLICY_CREATED_AT")
    expires = _timestamp(artifact.get("expires_at_utc"), "QA_POLICY_EXPIRY")
    _require(expires == created + MAX_REVIEW_AGE, "QA_POLICY_EXPIRY_MISMATCH")
    clock = now or datetime.now(timezone.utc)
    _require(clock.tzinfo is not None, "QA_POLICY_CLOCK_INVALID")
    _require(created <= clock.astimezone(timezone.utc) < expires, "QA_POLICY_EXPIRED_OR_FUTURE")


def resolve_qa_review_policy(
    *,
    repository: str,
    run_id: int,
    run_attempt: int,
    token: str,
    expected_pr_number: int | None = None,
    now: datetime | None = None,
    get_json: Any = None,
    download_artifact: Any = None,
    allow_superseded_target: bool = False,
    neutralize_draft_target: bool = False,
) -> dict[str, Any]:
    _require(repository == CANONICAL_REPOSITORY, "QA_POLICY_REPOSITORY_MISMATCH")
    _positive_int(run_id, "QA_POLICY_RUN_ID")
    _positive_int(run_attempt, "QA_POLICY_RUN_ATTEMPT")
    _require(bool(token), "QA_POLICY_GITHUB_TOKEN_MISSING")
    json_fetch = get_json or (lambda path: _github_get_json(repository=repository, path=path, token=token))
    artifact_fetch = download_artifact or (
        lambda artifact_id: _github_download_artifact(
            repository=repository, artifact_id=artifact_id, token=token
        )
    )
    run = json_fetch(f"/actions/runs/{run_id}")
    _require(isinstance(run, Mapping), "QA_POLICY_RUN_UNREADABLE")
    _require(run.get("id") == run_id, "QA_POLICY_RUN_ID_MISMATCH")
    _require(run.get("run_attempt") == run_attempt, "QA_POLICY_RUN_ATTEMPT_MISMATCH")

    inventory: list[Mapping[str, Any]] = []
    for page in range(1, 21):
        response = json_fetch(f"/actions/runs/{run_id}/artifacts?per_page=100&page={page}")
        _require(isinstance(response, Mapping) and isinstance(response.get("artifacts"), list),
                 "QA_POLICY_ARTIFACT_INVENTORY_INVALID")
        rows = response["artifacts"]
        _require(len(inventory) + len(rows) <= MAX_ARTIFACT_INVENTORY,
                 "QA_POLICY_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")
        inventory.extend(row for row in rows if isinstance(row, Mapping))
        if len(rows) < 100:
            break
    else:
        raise SourceReviewError("QA_POLICY_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")

    expected_name = f"wow-v17-qa-policy-{run_id}-{run_attempt}"
    matching = [row for row in inventory if row.get("name") == expected_name]
    # A QA producer that fails before uploading policy (for example
    # TARGET_PR_IDENTITY_MISMATCH on a draft/retargeted PR) leaves zero
    # matching artifacts. Strict callers still fail closed. The automatic
    # main-scoped workflow_run admission opts into allow_superseded_target
    # so it can exit neutral instead of publishing a failing check on the
    # unrelated protected-main tip. Render's checksPass trigger, which a red
    # check there would once have blocked, was retired 2026-11-25.
    if len(matching) == 0 and allow_superseded_target:
        # A missing artifact alone cannot authenticate its producer. Reject
        # forged, incomplete or foreign QA runs before any neutral outcome.
        _require(
            _is_qa_workflow_run(run)
            and run.get("event") in {"workflow_run", "workflow_dispatch"}
            and run.get("head_branch") == "main"
            and isinstance(run.get("head_sha"), str)
            and SHA.fullmatch(run["head_sha"]) is not None
            and (run.get("repository") or {}).get("full_name") == repository
            and (run.get("head_repository") or {}).get("full_name") == repository
            and run.get("status") == "completed"
            and run.get("conclusion") in {"success", "failure"},
            "QA_POLICY_RUN_PROVENANCE_MISMATCH",
        )
        return {
            "disposition": "neutral",
            "reason": "RELEASE_QA_POLICY_ARTIFACT_ABSENT",
        }
    _require(len(matching) == 1, "QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING")
    metadata = matching[0]
    artifact_id = _positive_int(metadata.get("id"), "QA_POLICY_ARTIFACT_ID")
    _require(metadata.get("expired") is False, "QA_POLICY_ARTIFACT_EXPIRED")
    created = _timestamp(metadata.get("created_at"), "QA_POLICY_ARTIFACT_CREATED_AT")
    clock = now or datetime.now(timezone.utc)
    _require(clock.tzinfo is not None and created <= clock.astimezone(timezone.utc) < created + MAX_REVIEW_AGE,
             "QA_POLICY_ARTIFACT_STALE_OR_FUTURE")
    actual_metadata = json_fetch(f"/actions/artifacts/{artifact_id}")
    _require(
        isinstance(actual_metadata, Mapping)
        and actual_metadata.get("id") == artifact_id
        and actual_metadata.get("name") == expected_name
        and actual_metadata.get("expired") is False
        and (actual_metadata.get("workflow_run") or {}).get("id") == run_id,
        "QA_POLICY_ARTIFACT_PROVENANCE_MISMATCH",
    )
    archive = artifact_fetch(artifact_id)
    _require(isinstance(archive, bytes) and len(archive) <= MAX_REVIEW_ARTIFACT_BYTES,
             "QA_POLICY_ARTIFACT_LIMIT_EXCEEDED")
    try:
        with ZipFile(io.BytesIO(archive)) as archive_file:
            names = archive_file.namelist()
            _require(
                sorted(names) == sorted([QA_POLICY_ARTIFACT_NAME, QA_POLICY_ARTIFACT_NAME + ".sha256"]),
                "QA_POLICY_ARTIFACT_CONTENTS_INVALID",
            )
            payload = archive_file.read(QA_POLICY_ARTIFACT_NAME)
            checksum = archive_file.read(QA_POLICY_ARTIFACT_NAME + ".sha256").decode("ascii").strip()
        _require(
            bool(DIGEST.fullmatch(checksum)) and hashlib.sha256(payload).hexdigest() == checksum,
            "QA_POLICY_ARTIFACT_CHECKSUM_MISMATCH",
        )
        policy = json.loads(payload)
    except (BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceReviewError("QA_POLICY_ARTIFACT_INVALID") from exc

    target = policy.get("target") if isinstance(policy, Mapping) else None
    pr_number = target.get("pr_number") if isinstance(target, Mapping) else None
    head_sha = target.get("head_sha") if isinstance(target, Mapping) else None
    _positive_int(pr_number, "QA_POLICY_PR_NUMBER")
    _require(expected_pr_number is None or pr_number == expected_pr_number, "QA_POLICY_PR_NUMBER_MISMATCH")
    verify_qa_review_policy(
        policy,
        run=run,
        expected_repository=repository,
        expected_pr_number=pr_number,
        expected_head_sha=head_sha,
        expected_attempt=run_attempt,
        now=now,
    )
    pr = json_fetch(f"/pulls/{pr_number}")
    # A completed, authenticated QA policy for a no-longer-active source must
    # not poison the unrelated protected-main commit via workflow_run. Only
    # this *read-only* Release admission caller may classify a verified
    # superseded target as neutral. The default remains strict/fail-closed.
    # A foreign PR/repository, bad head identity, a draft at the same head or
    # an invalid policy is never a neutral shortcut.
    if allow_superseded_target and isinstance(pr, Mapping):
        head = pr.get("head") if isinstance(pr.get("head"), Mapping) else {}
        base = pr.get("base") if isinstance(pr.get("base"), Mapping) else {}
        live_sha = head.get("sha")
        head_repo = head.get("repo") if isinstance(head.get("repo"), Mapping) else {}
        base_repo = base.get("repo") if isinstance(base.get("repo"), Mapping) else {}
        same_origin = (
            pr.get("number") == pr_number
            and head_repo.get("full_name") == repository
            and base.get("ref") == "main"
            and base_repo.get("full_name") == repository
            and isinstance(live_sha, str)
            and SHA.fullmatch(live_sha) is not None
        )
        # An open PR (draft or ready) whose live head has moved off the head
        # the QA policy was issued for is no longer the reviewed source. A
        # draft at the *same* head stays strict (QA_POLICY_TARGET_NO_LONGER_CURRENT)
        # so draft conversion alone can never neutralize a current target.
        superseded = (
            pr.get("state") == "closed"
            or (pr.get("state") == "open" and isinstance(pr.get("draft"), bool)
                and not pr.get("merged_at") and live_sha != head_sha)
        )
        # A draft source at the exact policy head is not "current live work"
        # that a merge could release: GitHub cannot merge a draft. Without this
        # branch every QA run on a draft PR publishes a failing admission check
        # on the unrelated protected-main commit Render's checksPass trigger
        # (retired 2026-11-25) used to evaluate. Opt-in only, so the strict
        # default is unchanged and a draft can never become Release evidence.
        draft_target = (
            neutralize_draft_target
            and pr.get("state") == "open"
            and pr.get("draft") is True
            and not pr.get("merged_at")
            and live_sha == head_sha
        )
        if same_origin and superseded:
            return {
                "artifact_id": artifact_id, "policy": policy, "run": run,
                "disposition": "neutral",
                "reason": "RELEASE_QA_SOURCE_PR_SUPERSEDED",
            }
        if same_origin and draft_target:
            return {
                "artifact_id": artifact_id, "policy": policy, "run": run,
                "disposition": "neutral",
                "reason": "RELEASE_QA_DRAFT_TARGET_NOT_RELEASABLE",
            }
    _require(
        isinstance(pr, Mapping)
        and pr.get("number") == pr_number
        and pr.get("state") == "open"
        and pr.get("draft") is False
        and not pr.get("merged_at")
        and (pr.get("head") or {}).get("sha") == head_sha
        and (pr.get("head") or {}).get("ref") == target.get("head_ref")
        and ((pr.get("head") or {}).get("repo") or {}).get("full_name") == repository
        and (pr.get("base") or {}).get("ref") == "main"
        and ((pr.get("base") or {}).get("repo") or {}).get("full_name") == repository,
        "QA_POLICY_TARGET_NO_LONGER_CURRENT",
    )
    return {"artifact_id": artifact_id, "policy": policy, "run": run}


def exact_evidence_identity(
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
    head_ref: str,
    base_sha: str,
    diff_sha256: str,
    policy_mode: str,
    reviewer_identity: str = PROVIDER_IDENTITY,
    trust_root_version: int = TRUST_ROOT_VERSION,
) -> dict[str, Any]:
    """Bind reuse to exact repository/PR/head/base/diff/policy/reviewer evidence."""
    _require(repository == CANONICAL_REPOSITORY, "SOURCE_REVIEW_REPOSITORY_MISMATCH")
    _positive_int(pr_number, "SOURCE_REVIEW_PR_NUMBER")
    _require(bool(SHA.fullmatch(head_sha)), "SOURCE_REVIEW_HEAD_INVALID")
    _require(isinstance(head_ref, str) and bool(head_ref), "SOURCE_REVIEW_HEAD_REF_INVALID")
    _require(bool(SHA.fullmatch(base_sha)), "SOURCE_REVIEW_BASE_SHA_INVALID")
    _require(bool(DIGEST.fullmatch(diff_sha256)), "SOURCE_REVIEW_DIFF_DIGEST_INVALID")
    _require(
        policy_mode in {"legacy", "independent", "canary", "zero_credit", "provider_advisory"},
        "QA_POLICY_MODE_INVALID",
    )
    _require(reviewer_identity == PROVIDER_IDENTITY, "SOURCE_REVIEW_REVIEWER_IDENTITY_INVALID")
    _require(trust_root_version == TRUST_ROOT_VERSION, "SOURCE_REVIEW_TRUST_ROOT_VERSION_INVALID")
    return {
        "repository": repository,
        "pr_number": pr_number,
        "head_sha": head_sha,
        "head_ref": head_ref,
        "base_sha": base_sha,
        "diff_sha256": diff_sha256,
        "policy_mode": policy_mode,
        "reviewer_identity": reviewer_identity,
        "trust_root_version": trust_root_version,
    }


def _download_named_json_artifact(
    *,
    artifact_id: int,
    expected_name: str,
    expected_json_name: str,
    expected_run_id: int,
    json_fetch: Any,
    artifact_fetch: Any,
) -> tuple[dict[str, Any], Mapping[str, Any]]:
    metadata = json_fetch(f"/actions/artifacts/{artifact_id}")
    _require(
        isinstance(metadata, Mapping)
        and metadata.get("id") == artifact_id
        and metadata.get("name") == expected_name
        and metadata.get("expired") is False
        and (metadata.get("workflow_run") or {}).get("id") == expected_run_id,
        "SOURCE_REVIEW_ARTIFACT_PROVENANCE_MISMATCH",
    )
    archive = artifact_fetch(artifact_id)
    _require(isinstance(archive, bytes) and len(archive) <= MAX_REVIEW_ARTIFACT_BYTES,
             "SOURCE_REVIEW_ARTIFACT_LIMIT_EXCEEDED")
    try:
        with ZipFile(io.BytesIO(archive)) as archive_file:
            names = archive_file.namelist()
            expected_names = [expected_json_name, expected_json_name + ".sha256"]
            _require(sorted(names) == sorted(expected_names), "SOURCE_REVIEW_ARTIFACT_CONTENT_INVALID")
            payload = archive_file.read(expected_json_name)
            checksum = archive_file.read(expected_json_name + ".sha256").decode("ascii").strip()
        _require(
            bool(DIGEST.fullmatch(checksum)) and hashlib.sha256(payload).hexdigest() == checksum,
            "SOURCE_REVIEW_ARTIFACT_CHECKSUM_MISMATCH",
        )
        body = json.loads(payload)
    except (BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_CONTENT_INVALID") from exc
    _require(isinstance(body, Mapping), "SOURCE_REVIEW_ARTIFACT_CONTENT_INVALID")
    return dict(body), metadata


def _exact_name_artifacts(
    *,
    name: str,
    json_fetch: Any,
    now: datetime,
    max_age: timedelta = MAX_REVIEW_AGE,
) -> list[Mapping[str, Any]]:
    records: list[Mapping[str, Any]] = []
    reported_total: int | None = None
    for page in range(1, 21):
        response = json_fetch(f"/actions/artifacts?name={name}&per_page=100&page={page}")
        _require(isinstance(response, Mapping) and isinstance(response.get("artifacts"), list),
                 "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
        page_records = response["artifacts"]
        # A malformed row is an incomplete inventory, never a verified absence.
        _require(all(isinstance(row, Mapping) for row in page_records),
                 "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
        total = response.get("total_count")
        if total is not None:
            _require(isinstance(total, int) and not isinstance(total, bool) and total >= 0,
                     "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
            if reported_total is None:
                reported_total = total
            else:
                _require(total == reported_total, "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
        records.extend(page_records)
        _require(len(records) <= MAX_ARTIFACT_INVENTORY,
                 "SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")
        if len(page_records) < 100:
            break
    else:
        raise SourceReviewError("SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED")
    _require(reported_total is None or len(records) == reported_total,
             "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID")
    live = []
    for record in records:
        _require(record.get("name") == name, "SOURCE_REVIEW_ARTIFACT_NAME_MISMATCH")
        _require(isinstance(record.get("expired"), bool), "SOURCE_REVIEW_ARTIFACT_EXPIRY_UNKNOWN")
        if record["expired"]:
            continue
        created = _timestamp(record.get("created_at"), "SOURCE_REVIEW_ARTIFACT_CREATED_AT")
        _require(created <= now, "SOURCE_REVIEW_ARTIFACT_TIME_INVALID")
        if now < created + max_age:
            live.append(record)
    return live



def _trusted_qa_producer_run(
    run: object, *, repository: str, run_id: int, attempt: int,
) -> Mapping[str, Any]:
    _require(isinstance(run, Mapping), "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID")
    _require(run.get("id") == run_id and run.get("run_attempt") == attempt,
             "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID")
    _require(
        _is_qa_workflow_run(run)
        and run.get("event") in {"workflow_run", "workflow_dispatch"}
        and run.get("head_branch") == "main"
        and _repository_full_name(run.get("repository")) == repository
        and _repository_full_name(run.get("head_repository")) == repository
        and run.get("status") == "completed"
        and run.get("conclusion") in {"success", "failure"},
        "SOURCE_REVIEW_WORKFLOW_RUN_UNTRUSTED",
    )
    return dict(run)


def _load_indexed_source_review_runs(
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
    identity: Mapping[str, Any],
    json_fetch: Any,
    artifact_fetch: Any,
    now: datetime,
) -> tuple[list[Mapping[str, Any]], bool, bool]:
    """Read exact PR/head index artifacts; return semantic producers, cutover and presence.

    The index is an immutable, checksummed artifact emitted by the protected QA
    workflow. It points to the original semantic producer, even when a later QA
    callback reuses that producer's review. Exact-name lookup is scoped to one
    PR/head and never enumerates the repository-wide QA run history.
    """
    index_name = f"{SOURCE_REVIEW_INDEX_PREFIX}-{pr_number}-{head_sha}"
    records = _exact_name_artifacts(
        name=index_name, json_fetch=json_fetch, now=now,
        max_age=SOURCE_REVIEW_INDEX_RETENTION,
    )
    if not records:
        return [], False, False

    parsed_records = [
        (record, _timestamp(record.get("created_at"), "SOURCE_REVIEW_INDEX_CREATED_AT"))
        for record in records
    ]
    active_records = [
        (record, created) for record, created in parsed_records
        if created > now - MAX_REVIEW_AGE
    ]
    cutover_candidates = [
        (record, created) for record, created in parsed_records
        if created <= now - SOURCE_REVIEW_INDEX_CUTOVER_GRACE
    ]
    selected_records = list(active_records)
    if cutover_candidates:
        selected_records.append(max(cutover_candidates, key=lambda item: item[1]))

    expected_keys = {
        "schema_version", "repository", "pr_number", "head_sha",
        "evidence_identity", "index_run_id", "index_run_attempt",
        "source_review_artifact_id", "source_review_run_id",
        "source_review_run_attempt",
    }
    indexed: list[Mapping[str, Any]] = []
    seen: dict[tuple[int, int], int | None] = {}
    cutover_complete = False
    cutoff = now - SOURCE_REVIEW_INDEX_CUTOVER_GRACE
    live_cutoff = now - MAX_REVIEW_AGE

    for metadata, created in selected_records:
        _require(isinstance(metadata, Mapping), "SOURCE_REVIEW_INDEX_INVENTORY_INVALID")
        workflow_metadata = metadata.get("workflow_run")
        _require(isinstance(workflow_metadata, Mapping),
                 "SOURCE_REVIEW_INDEX_PROVENANCE_INVALID")
        index_run_id = _positive_int(
            workflow_metadata.get("id"), "SOURCE_REVIEW_INDEX_RUN_ID",
        )
        artifact_id = _positive_int(metadata.get("id"), "SOURCE_REVIEW_INDEX_ARTIFACT_ID")
        manifest, _ = _download_named_json_artifact(
            artifact_id=artifact_id,
            expected_name=index_name,
            expected_json_name=SOURCE_REVIEW_INDEX_JSON_NAME,
            expected_run_id=index_run_id,
            json_fetch=json_fetch,
            artifact_fetch=artifact_fetch,
        )
        _require(set(manifest) == expected_keys, "SOURCE_REVIEW_INDEX_SCHEMA_INVALID")
        _require(manifest.get("schema_version") == 1, "SOURCE_REVIEW_INDEX_SCHEMA_INVALID")
        _require(
            manifest.get("repository") == repository
            and manifest.get("pr_number") == pr_number
            and manifest.get("head_sha") == head_sha,
            "SOURCE_REVIEW_INDEX_TARGET_MISMATCH",
        )
        index_attempt = _positive_int(
            manifest.get("index_run_attempt"), "SOURCE_REVIEW_INDEX_RUN_ATTEMPT"
        )
        _require(manifest.get("index_run_id") == index_run_id,
                 "SOURCE_REVIEW_INDEX_PRODUCER_MISMATCH")
        _trusted_qa_producer_run(
            json_fetch(f"/actions/runs/{index_run_id}/attempts/{index_attempt}"),
            repository=repository, run_id=index_run_id, attempt=index_attempt,
        )
        _require(
            workflow_metadata.get("id") == index_run_id
            and metadata.get("name") == index_name,
            "SOURCE_REVIEW_INDEX_PROVENANCE_MISMATCH",
        )
        # Once the verified marker passes the configured six-hour legacy
        # start-time margin, pre-index receipts are outside the supported
        # discovery window; live source receipts themselves expire after 30m.
        if created <= cutoff:
            cutover_complete = True
        if created <= live_cutoff:
            continue

        indexed_identity = manifest.get("evidence_identity")
        _require(indexed_identity is None or isinstance(indexed_identity, Mapping),
                 "SOURCE_REVIEW_INDEX_EVIDENCE_IDENTITY_INVALID")
        source_artifact_id = manifest.get("source_review_artifact_id")
        source_run_id = manifest.get("source_review_run_id")
        source_attempt = manifest.get("source_review_run_attempt")
        if source_artifact_id is None:
            _require(source_run_id is None and source_attempt is None,
                     "SOURCE_REVIEW_INDEX_SOURCE_POINTER_INVALID")
            continue
        _require(isinstance(indexed_identity, Mapping),
                 "SOURCE_REVIEW_INDEX_EVIDENCE_IDENTITY_INVALID")
        if indexed_identity != identity:
            continue
        source_artifact_id = _positive_int(
            source_artifact_id, "SOURCE_REVIEW_INDEX_SOURCE_ARTIFACT_ID"
        )
        source_run_id = _positive_int(source_run_id, "SOURCE_REVIEW_INDEX_SOURCE_RUN_ID")
        source_attempt = _positive_int(
            source_attempt, "SOURCE_REVIEW_INDEX_SOURCE_RUN_ATTEMPT"
        )
        source_run = _trusted_qa_producer_run(
            json_fetch(f"/actions/runs/{source_run_id}/attempts/{source_attempt}"),
            repository=repository, run_id=source_run_id, attempt=source_attempt,
        )
        key = (source_run_id, source_attempt)
        previous = seen.get(key)
        if key in seen:
            _require(previous == source_artifact_id,
                     "SOURCE_REVIEW_INDEX_SOURCE_POINTER_CONFLICT")
            continue
        seen[key] = source_artifact_id
        source_run["_indexed_source_artifact_id"] = source_artifact_id
        indexed.append(source_run)

    return indexed, cutover_complete, True


def discover_same_evidence_source_review(
    *,
    repository: str,
    pr_number: int,
    head_sha: str,
    head_ref: str,
    base_sha: str,
    diff_sha256: str,
    policy_mode: str,
    token: str,
    current_run_id: int | None = None,
    expected_file_paths: list[str] | None = None,
    now: datetime | None = None,
    get_json: Any = None,
    download_artifact: Any = None,
) -> dict[str, Any]:
    """Bounded same-evidence prior-producer discovery before inference.

    Prefer immutable, checksummed index artifacts scoped to this exact PR/head.
    Each index binds the original semantic producer run/attempt and source
    artifact; all referenced policy and review evidence is revalidated by exact
    name. A bounded global QA-run inventory is used only to bootstrap legacy
    receipts until a verified index marker has passed the queue grace period.
    Current decision producer stays distinct from semantic producer. Legacy
    base_ref-only receipts are never reused; incomplete or conflicting evidence
    is always a typed HOLD, never an inferred absence.
    """
    identity = exact_evidence_identity(
        repository=repository,
        pr_number=pr_number,
        head_sha=head_sha,
        head_ref=head_ref,
        base_sha=base_sha,
        diff_sha256=diff_sha256,
        policy_mode=policy_mode,
    )
    _require(bool(token), "SOURCE_REVIEW_GITHUB_TOKEN_MISSING")
    json_fetch = get_json or (lambda path: _github_get_json(repository=repository, path=path, token=token))
    artifact_fetch = download_artifact or (
        lambda artifact_id: _github_download_artifact(
            repository=repository, artifact_id=artifact_id, token=token
        )
    )
    clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    _require(clock.tzinfo is not None, "SOURCE_REVIEW_CLOCK_INVALID")

    # QA producers execute on protected main, so their head_sha is the main
    # commit, never the PR head. Exact PR/head binding is enforced by the
    # exact-name source artifact, the policy target and verify_artifact below.
    created_filter = quote(
        ">=" + (clock - MAX_REVIEW_AGE - PRIOR_QA_RUN_START_MARGIN).strftime("%Y-%m-%dT%H:%M:%SZ"),
        safe="",
    )
    index_discovery_used = False

    def _hold(reason: str) -> dict[str, Any]:
        return {
            "disposition": "hold",
            "reason": reason,
            "evidence_identity": identity,
            "index_discovery_used": index_discovery_used,
            "source_indexed": False,
            "matches": [],
        }

    # Prefer exact PR/head discovery artifacts. The legacy global run scan is
    # retained only during the 6-hour rollout grace, then permanently bypassed.
    try:
        indexed_runs, index_cutover_complete, index_discovery_used = _load_indexed_source_review_runs(
            repository=repository,
            pr_number=pr_number,
            head_sha=head_sha,
            identity=identity,
            json_fetch=json_fetch,
            artifact_fetch=artifact_fetch,
            now=clock,
        )
    except SourceReviewError as exc:
        return _hold(str(exc))
    runs: list[Mapping[str, Any]] = list(indexed_runs)

    if not index_cutover_complete:
        # One-time compatibility bootstrap for source receipts created before
        # exact PR/head indexes existed. Bound the global inventory at 2,000;
        # once a verified index is older than the queue grace, this scan stops.
        fetched: list[Mapping[str, Any]] = []
        total_count: int | None = None
        for page in range(1, MAX_PRIOR_QA_RUN_PAGES + 1):
            response = json_fetch(
                f"/actions/workflows/{WORKFLOW_ID}/runs?branch=main"
                f"&status=completed&created={created_filter}"
                f"&per_page=100&page={page}"
            )
            if not (isinstance(response, Mapping) and isinstance(response.get("workflow_runs"), list)):
                return _hold(INVENTORY_INVALID)
            reported = response.get("total_count")
            if not isinstance(reported, int) or isinstance(reported, bool) or reported < 0:
                return _hold(INVENTORY_INVALID)
            if reported > MAX_PRIOR_QA_RUNS_SCANNED:
                return _hold(INVENTORY_INCOMPLETE)
            if total_count is None:
                total_count = reported
            elif reported != total_count:
                return _hold(INVENTORY_INCOMPLETE)
            page_runs = response["workflow_runs"]
            if not all(isinstance(row, Mapping) for row in page_runs):
                return _hold(INVENTORY_INVALID)
            fetched.extend(page_runs)
            if len(fetched) >= total_count or len(page_runs) < 100:
                break
        if total_count is None or len(fetched) != total_count:
            return _hold(INVENTORY_INCOMPLETE)
        row_ids = [row.get("id") for row in fetched]
        if any(not isinstance(i, int) or isinstance(i, bool) or i <= 0 for i in row_ids):
            return _hold(INVENTORY_INVALID)
        if len(set(row_ids)) != len(row_ids):
            return _hold(INVENTORY_DUPLICATE)
        for row in fetched:
            if (
                _repository_full_name(row.get("repository")) is None
                or _repository_full_name(row.get("head_repository")) is None
            ):
                return _hold(INVENTORY_INVALID)

        def _is_prior_producer(candidate: Mapping[str, Any]) -> bool:
            return bool(
                _is_qa_workflow_run(candidate)
                and candidate.get("event") in {"workflow_run", "workflow_dispatch"}
                and candidate.get("head_branch") == "main"
                and candidate.get("head_sha")
                and _repository_full_name(candidate.get("repository")) == repository
                and _repository_full_name(candidate.get("head_repository")) == repository
                and candidate.get("status") == "completed"
                and candidate.get("conclusion") in {"success", "failure"}
            )

        seen_run_attempts = {
            (candidate.get("id"), candidate.get("run_attempt")) for candidate in runs
        }
        for run in fetched:
            run_id = run["id"]
            latest = run.get("run_attempt")
            if not isinstance(latest, int) or isinstance(latest, bool) or latest <= 0:
                return _hold(INVENTORY_INVALID)
            if current_run_id is not None and run_id == current_run_id:
                continue
            if latest > MAX_PRIOR_QA_RUN_ATTEMPTS:
                return _hold(INVENTORY_INCOMPLETE)
            for number in range(1, latest + 1):
                if number == latest:
                    attempt_run: Any = run
                else:
                    attempt_run = json_fetch(f"/actions/runs/{run_id}/attempts/{number}")
                    if not (
                        isinstance(attempt_run, Mapping)
                        and attempt_run.get("id") == run_id
                        and attempt_run.get("run_attempt") == number
                    ):
                        return _hold(INVENTORY_INVALID)
                    if (
                        _repository_full_name(attempt_run.get("repository")) is None
                        or _repository_full_name(attempt_run.get("head_repository")) is None
                    ):
                        return _hold(INVENTORY_INVALID)
                if _is_prior_producer(attempt_run):
                    key = (attempt_run["id"], attempt_run["run_attempt"])
                    if key not in seen_run_attempts:
                        runs.append(attempt_run)
                        seen_run_attempts.add(key)

    verified: list[dict[str, Any]] = []
    hold_reason: str | None = None
    for run in runs:
        run_id = run["id"]
        attempt = run["run_attempt"]

        source_name = (
            f"wow-v17-independent-source-review-{pr_number}-{head_sha}-{run_id}-{attempt}"
        )
        try:
            source_matches = _exact_name_artifacts(name=source_name, json_fetch=json_fetch, now=clock)
        except SourceReviewError as exc:
            hold_reason = str(exc)
            break
        if len(source_matches) == 0:
            continue
        if len(source_matches) != 1:
            hold_reason = "SOURCE_REVIEW_ARTIFACT_DUPLICATE"
            break
        source_meta = source_matches[0]
        source_artifact_id = _positive_int(source_meta.get("id"), "SOURCE_REVIEW_ARTIFACT_ID")
        indexed_source_id = run.get("_indexed_source_artifact_id")
        if indexed_source_id is not None and source_artifact_id != indexed_source_id:
            hold_reason = "SOURCE_REVIEW_INDEX_SOURCE_POINTER_MISMATCH"
            break
        policy_name = f"wow-v17-qa-policy-{run_id}-{attempt}"
        try:
            policy_matches = _exact_name_artifacts(name=policy_name, json_fetch=json_fetch, now=clock)
        except SourceReviewError as exc:
            hold_reason = str(exc)
            break
        # A live source-review artifact without exactly one live policy is
        # incomplete authentication, not unrelated evidence.
        if len(policy_matches) != 1:
            hold_reason = "QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING"
            break
        policy_meta = policy_matches[0]
        policy_artifact_id = _positive_int(policy_meta.get("id"), "QA_POLICY_ARTIFACT_ID")
        try:
            policy, _ = _download_named_json_artifact(
                artifact_id=policy_artifact_id,
                expected_name=policy_name,
                expected_json_name=QA_POLICY_ARTIFACT_NAME,
                expected_run_id=run_id,
                json_fetch=json_fetch,
                artifact_fetch=artifact_fetch,
            )
            verify_qa_review_policy(
                policy,
                run=run,
                expected_repository=repository,
                expected_pr_number=pr_number,
                expected_head_sha=head_sha,
                expected_attempt=attempt,
                now=clock,
            )
        except SourceReviewError as exc:
            hold_reason = str(exc)
            break
        policy_target = policy.get("target") if isinstance(policy.get("target"), Mapping) else {}
        if (
            policy.get("mode") != policy_mode
            or policy_target.get("head_ref") != head_ref
            or policy.get("schema_version") != TRUST_ROOT_VERSION
        ):
            continue

        try:
            artifact, _ = _download_named_json_artifact(
                artifact_id=source_artifact_id,
                expected_name=source_name,
                expected_json_name=SOURCE_REVIEW_ARTIFACT_NAME,
                expected_run_id=run_id,
                json_fetch=json_fetch,
                artifact_fetch=artifact_fetch,
            )
            # Old schema without base_sha cannot prove base context for reuse.
            verify_artifact(
                artifact,
                run=run,
                expected_repository=repository,
                expected_pr_number=pr_number,
                expected_head_sha=head_sha,
                expected_head_ref=head_ref,
                expected_attempt=attempt,
                expected_base_sha=base_sha,
                require_base_sha=True,
                now=clock,
                producer_context=False,
            )
        except SourceReviewError as exc:
            reason = str(exc)
            # Changed base/head/ref or legacy unproved base context means this
            # candidate is not same-evidence; keep scanning. Integrity failures
            # (checksum/provenance/duplicate) still HOLD.
            if reason in {
                "SOURCE_REVIEW_EXPIRED_OR_FUTURE",
                "SOURCE_REVIEW_BASE_SHA_UNPROVED",
                "SOURCE_REVIEW_BASE_SHA_MISMATCH",
                "SOURCE_REVIEW_HEAD_MISMATCH",
                "SOURCE_REVIEW_HEAD_REF_MISMATCH",
                "SOURCE_REVIEW_PR_NUMBER_MISMATCH",
            }:
                continue
            hold_reason = reason
            break
        diff = artifact.get("diff") if isinstance(artifact.get("diff"), Mapping) else {}
        if diff.get("sha256") != diff_sha256:
            continue
        if expected_file_paths is not None and diff.get("file_paths") != sorted(set(expected_file_paths)):
            hold_reason = "SOURCE_REVIEW_DIFF_INVENTORY_MISMATCH"
            break
        review = artifact.get("review") if isinstance(artifact.get("review"), Mapping) else {}
        if review.get("decision") not in {"PASS", "REJECT"}:
            hold_reason = "SOURCE_REVIEW_DECISION_INVALID"
            break
        verified.append({
            "artifact_id": source_artifact_id,
            "artifact": artifact,
            "run": run,
            "policy": policy,
            "policy_artifact_id": policy_artifact_id,
            "semantic_producer": {
                "run_id": run_id,
                "run_attempt": attempt,
                "policy_artifact_id": policy_artifact_id,
                "source_artifact_id": source_artifact_id,
            },
            "evidence_identity": identity,
            "decision": review.get("decision"),
        })

    if hold_reason is not None:
        return _hold(hold_reason)
    if not verified:
        return {
            "disposition": "absent",
            "reason": "SOURCE_REVIEW_ARTIFACT_MISSING",
            "evidence_identity": identity,
            "index_discovery_used": index_discovery_used,
            "source_indexed": False,
            "matches": [],
        }
    decisions = {item["decision"] for item in verified}
    if len(verified) > 1 and decisions != {"PASS"} and decisions != {"REJECT"}:
        return {
            "disposition": "hold",
            "reason": "SOURCE_REVIEW_ARTIFACT_CONFLICT",
            "evidence_identity": identity,
            "index_discovery_used": index_discovery_used,
            "source_indexed": False,
            "matches": [
                {
                    "artifact_id": item["artifact_id"],
                    "decision": item["decision"],
                    "semantic_producer": item["semantic_producer"],
                }
                for item in verified
            ],
        }
    if len(verified) > 1:
        # Multiple authenticated same-decision receipts for identical evidence:
        # keep the oldest semantic producer (first successful review) and treat
        # later callbacks as coalesce candidates, not conflicts.
        verified.sort(
            key=lambda item: (
                _timestamp(item["artifact"].get("created_at_utc"), "SOURCE_REVIEW_CREATED_AT"),
                item["artifact_id"],
            )
        )
    chosen = verified[0]
    return {
        "disposition": "reuse",
        "reason": "SOURCE_REVIEW_RECEIPT_REUSED",
        "evidence_identity": identity,
        "index_discovery_used": index_discovery_used,
        "source_indexed": chosen["run"].get("_indexed_source_artifact_id") == chosen["artifact_id"],
        "artifact_id": chosen["artifact_id"],
        "artifact": chosen["artifact"],
        "run": chosen["run"],
        "policy": chosen["policy"],
        "semantic_producer": chosen["semantic_producer"],
        "decision": chosen["decision"],
        "matches": [
            {
                "artifact_id": item["artifact_id"],
                "decision": item["decision"],
                "semantic_producer": item["semantic_producer"],
            }
            for item in verified
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture", action="store_true")
    mode.add_argument("--build", action="store_true")
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--write-policy", action="store_true")
    mode.add_argument("--discover-reuse", action="store_true")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--artifact", type=Path)
    parser.add_argument("--run", type=Path)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--pr-number", required=True, type=int)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--head-ref")
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--base-sha")
    parser.add_argument("--diff-sha256")
    parser.add_argument("--current-run-id", type=int)
    parser.add_argument(
        "--policy-mode",
        choices=("legacy", "independent", "canary", "zero_credit", "provider_advisory"),
    )
    args = parser.parse_args(argv)
    try:
        if args.capture:
            _require(args.output is not None, "SOURCE_REVIEW_CAPTURE_ARGUMENT_MISSING")
            captured = capture_pr_evidence(
                repository=args.repository,
                pr_number=args.pr_number,
                expected_head_sha=args.head_sha,
                token=os.environ.get("GITHUB_TOKEN", ""),
            )
            args.output.write_text(json.dumps(captured, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(json.dumps({"status": "SOURCE_REVIEW_INPUT_CAPTURED",
                              "head_sha": args.head_sha, "diff_sha256": captured["diff_sha256"]}, sort_keys=True))
            return 0
        if args.build:
            _require(args.input is not None and args.result is not None and args.run is not None
                     and args.output is not None and args.head_ref is not None,
                     "SOURCE_REVIEW_BUILD_ARGUMENT_MISSING")
            captured = json.loads(args.input.read_text(encoding="utf-8"))
            run = json.loads(args.run.read_text(encoding="utf-8"))
            _require(isinstance(captured, Mapping), "SOURCE_REVIEW_INPUT_INVALID")
            artifact = build_artifact(
                repository=args.repository,
                pr=captured.get("pr") or {},
                files=captured.get("files"),
                commit=captured.get("commit"),
                review_result=json.loads(args.result.read_text(encoding="utf-8")),
                run=run,
            )
            _require(artifact["target"]["pr_number"] == args.pr_number
                     and artifact["target"]["head_sha"] == args.head_sha
                     and artifact["target"]["head_ref"] == args.head_ref,
                     "SOURCE_REVIEW_BUILD_TARGET_MISMATCH")
            write_artifact(artifact, args.output)
            print(json.dumps({"status": (
                                  "INDEPENDENT_SOURCE_REVIEW_ARTIFACT_CREATED"
                                  if artifact["review"]["decision"] == "PASS"
                                  else "INDEPENDENT_SOURCE_REVIEW_REJECTED"
                              ),
                              "pr_number": args.pr_number, "head_sha": args.head_sha,
                              "can_execute": False}, sort_keys=True))
            return 0
        if args.write_policy:
            _require(args.output is not None and args.run is not None and args.head_ref is not None
                     and args.attempt is not None and args.policy_mode is not None,
                     "QA_POLICY_BUILD_ARGUMENT_MISSING")
            run = json.loads(args.run.read_text(encoding="utf-8"))
            artifact = build_qa_review_policy(
                repository=args.repository,
                pr_number=args.pr_number,
                head_sha=args.head_sha,
                head_ref=args.head_ref,
                mode=args.policy_mode,
                run=run,
            )
            _require(artifact["source"]["run_attempt"] == args.attempt, "QA_POLICY_RUN_ATTEMPT_MISMATCH")
            write_artifact(artifact, args.output)
            print(json.dumps({"status": "QA_REVIEW_POLICY_RECORDED", "mode": args.policy_mode,
                              "head_sha": args.head_sha}, sort_keys=True))
            return 0
        if args.discover_reuse:
            _require(
                args.output is not None and args.head_ref is not None
                and args.base_sha is not None and args.diff_sha256 is not None
                and args.policy_mode is not None,
                "SOURCE_REVIEW_REUSE_ARGUMENT_MISSING",
            )
            discovered = discover_same_evidence_source_review(
                repository=args.repository,
                pr_number=args.pr_number,
                head_sha=args.head_sha,
                head_ref=args.head_ref,
                base_sha=args.base_sha,
                diff_sha256=args.diff_sha256,
                policy_mode=args.policy_mode,
                token=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN", ""),
                current_run_id=args.current_run_id,
            )
            args.output.mkdir(parents=True, exist_ok=True)
            summary = {
                "disposition": discovered["disposition"],
                "reason": discovered.get("reason"),
                "evidence_identity": discovered.get("evidence_identity"),
                "decision": discovered.get("decision"),
                "artifact_id": discovered.get("artifact_id"),
                "semantic_producer": discovered.get("semantic_producer"),
                "matches": discovered.get("matches") or [],
                "can_execute": False,
            }
            (args.output / "reuse-summary.json").write_text(
                json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            if discovered.get("disposition") == "reuse":
                write_artifact(discovered["artifact"], args.output / SOURCE_REVIEW_ARTIFACT_NAME)
                (args.output / "source-review-run.json").write_text(
                    json.dumps(discovered["run"], indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                (args.output / "semantic-producer-policy.json").write_text(
                    json.dumps(discovered["policy"], indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
            print(json.dumps(summary, sort_keys=True))
            if discovered.get("disposition") == "hold":
                return 1
            return 0
        _require(args.artifact is not None and args.run is not None and args.head_ref is not None,
                 "SOURCE_REVIEW_VERIFY_ARGUMENT_MISSING")
        artifact_bytes = args.artifact.read_bytes()
        checksum = args.artifact.with_suffix(args.artifact.suffix + ".sha256").read_text(encoding="ascii").strip()
        _require(bool(DIGEST.fullmatch(checksum)) and hashlib.sha256(artifact_bytes).hexdigest() == checksum,
                 "SOURCE_REVIEW_ARTIFACT_CHECKSUM_MISMATCH")
        artifact = json.loads(artifact_bytes)
        run = json.loads(args.run.read_text(encoding="utf-8"))
        verify_artifact(
            artifact,
            run=run,
            expected_repository=args.repository,
            expected_pr_number=args.pr_number,
            expected_head_sha=args.head_sha,
            expected_head_ref=args.head_ref,
            expected_attempt=args.attempt,
        )
    except SourceReviewError as exc:
        payload: dict[str, Any] = {"status": "HOLD", "reason": str(exc)}
        if exc.diagnostics:
            payload["diagnostics"] = exc.diagnostics
        print(json.dumps(payload, sort_keys=True))
        return 1
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        print(json.dumps({"status": "HOLD", "reason": "SOURCE_REVIEW_EVIDENCE_IO_INVALID"}, sort_keys=True))
        return 1
    print(json.dumps({
        "status": "INDEPENDENT_SOURCE_REVIEW_VERIFIED",
        "pr_number": args.pr_number,
        "head_sha": args.head_sha,
        "can_execute": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
