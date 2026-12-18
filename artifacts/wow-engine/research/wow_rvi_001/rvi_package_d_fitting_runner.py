"""WOW V17 Package D — Durable Idempotent Fitting Runner & Budget Enforcer (Chunk 4).

Repairs multi-lane offline research fitting orchestration so that:
1. A failed downstream lane NEVER silently reruns previously completed upstream lanes.
2. Every lane invocation writes an atomic, tamper-evident durable receipt to disk BEFORE
   returning or propagating failure.
3. Resuming a run loads durable receipts, skips already-COMPLETED lanes idempotently, and
   enforces explicit per-run and per-lane fitting budgets.
4. Failed runs are NEVER treated as unlimited retry authorization (default
   ``max_invocations_per_lane=1``).

Wraps existing trainer owners without duplicating trainer mathematics or model code.
can_execute=False. probability_publishable=False. automatic_promotion=False.
promotion_authorized=False. DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=True.
terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
PROMOTION_AUTHORIZED = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_D_FITTING_RUNNER_V1"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _safe_filename(token: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in ("-", "_", ".")) else "_" for ch in token.strip())
    return cleaned or "lane"


@dataclass(frozen=True)
class FittingBudgetSpec:
    """Explicit owner-authorized fitting budget for one bounded research run."""

    run_id: str
    authorized_lanes: tuple[str, ...]
    max_total_invocations: int
    owner_authorization_receipt: str
    fitting_authorized: bool = False
    max_invocations_per_lane: int = 1

    def validate(self) -> list[str]:
        blockers: list[str] = []
        if not str(self.run_id or "").strip():
            blockers.append("RUN_ID_REQUIRED")
        if not self.authorized_lanes:
            blockers.append("AUTHORIZED_LANES_EMPTY")
        if int(self.max_total_invocations) <= 0:
            blockers.append("MAX_TOTAL_INVOCATIONS_INVALID")
        if int(self.max_invocations_per_lane) <= 0:
            blockers.append("MAX_INVOCATIONS_PER_LANE_INVALID")
        if not str(self.owner_authorization_receipt or "").strip():
            blockers.append("OWNER_AUTHORIZATION_RECEIPT_REQUIRED")
        if self.fitting_authorized is not True:
            blockers.append("FITTING_NOT_AUTHORIZED")
        return sorted(set(blockers))


@dataclass(frozen=True)
class LaneFitRequest:
    """Descriptor for one bounded lane inside a multi-lane fitting run."""

    lane: str
    corpus_sha256: str
    spec_sha256: str
    trainer_owner: str
    runner: Callable[[], Mapping[str, Any]]


def _receipt_path(receipt_dir: Path, run_id: str, lane: str) -> Path:
    return receipt_dir / f"{_safe_filename(run_id)}__{_safe_filename(lane)}.receipt.json"


def _reservation_path(receipt_dir: Path, run_id: str, lane: str, attempt: int) -> Path:
    return receipt_dir / f"{_safe_filename(run_id)}__{_safe_filename(lane)}__attempt_{attempt}.reservation.json"


def _run_lock_path(receipt_dir: Path, run_id: str) -> Path:
    return receipt_dir / f"{_safe_filename(run_id)}.run.lock"


def _acquire_run_lock(receipt_dir: Path, run_id: str) -> tuple[Path | None, str | None]:
    receipt_dir.mkdir(parents=True, exist_ok=True)
    lock_path = _run_lock_path(receipt_dir, run_id)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return None, "CONCURRENT_RUN_LOCK_ACTIVE"
    try:
        payload = json.dumps(
            {"run_id": run_id, "pid": os.getpid(), "acquired_at_utc": _utc_now()},
            sort_keys=True,
        ).encode("utf-8")
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    return lock_path, None


def _release_run_lock(lock_path: Path | None) -> None:
    if lock_path is None:
        return
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def _create_exclusive_reservation(
    receipt_dir: Path,
    *,
    run_id: str,
    lane: str,
    attempt: int,
    invocation_key: str,
    trainer_owner: str,
    corpus_sha256: str,
    spec_sha256: str,
    owner_authorization_receipt: str,
    started_at_utc: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Atomically create an exclusive durable pre-invocation reservation on disk."""
    receipt_dir.mkdir(parents=True, exist_ok=True)
    res_path = _reservation_path(receipt_dir, run_id, lane, attempt)
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "record_type": "PRE_INVOCATION_RESERVATION",
        "run_id": run_id,
        "lane": lane,
        "attempt_count": int(attempt),
        "invocation_key": invocation_key,
        "trainer_owner": trainer_owner,
        "corpus_sha256": corpus_sha256,
        "spec_sha256": spec_sha256,
        "owner_authorization_receipt": owner_authorization_receipt,
        "status": "RESERVED_IN_FLIGHT",
        "pid": os.getpid(),
        "started_at_utc": started_at_utc,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    record["reservation_sha256"] = _digest(record)
    raw = json.dumps(record, sort_keys=True, indent=2).encode("utf-8")
    try:
        fd = os.open(str(res_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return None, "RESERVATION_ALREADY_EXISTS"
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    return record, None


def _artifact_payload_path(receipt_dir: Path, run_id: str, lane: str) -> Path:
    return receipt_dir / "artifacts" / f"{_safe_filename(run_id)}__{_safe_filename(lane)}.artifact.bin"


def _calibrator_payload_path(receipt_dir: Path, run_id: str, lane: str) -> Path:
    return receipt_dir / "artifacts" / f"{_safe_filename(run_id)}__{_safe_filename(lane)}.calibrator.bin"


def _extract_required_payload_bytes(
    outcome: Mapping[str, Any],
    *,
    bytes_key: str,
    payload_key: str,
    expected_sha_key: str,
    missing_code: str,
    ambiguous_code: str,
    mismatch_code: str,
) -> tuple[bytes, str]:
    raw_bytes = outcome.get(bytes_key)
    raw_payload = outcome.get(payload_key)
    if raw_bytes is not None and raw_payload is not None:
        raise ValueError(ambiguous_code)
    if raw_bytes is not None:
        if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
            raise ValueError(missing_code)
        serialized = bytes(raw_bytes)
    elif raw_payload is not None:
        if not isinstance(raw_payload, Mapping) or len(raw_payload) == 0:
            raise ValueError(missing_code)
        serialized = json.dumps(
            dict(raw_payload), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    else:
        raise ValueError(missing_code)
    actual_sha = sha256(serialized).hexdigest()
    expected_sha = outcome.get(expected_sha_key)
    if expected_sha is not None:
        if not isinstance(expected_sha, str) or expected_sha.strip().lower() != actual_sha:
            raise ValueError(mismatch_code)
    return serialized, actual_sha


def _persist_and_verify_payload_atomic(path: Path, raw_bytes: bytes, expected_sha256: str) -> tuple[str, int]:
    """Atomically write payload bytes to disk, fsync, rename, and read back to verify SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    try:
        os.write(fd, raw_bytes)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    # Mandatory read-back verification before marking persisted
    readback = path.read_bytes()
    if len(readback) == 0 or len(readback) != len(raw_bytes):
        raise OSError("PAYLOAD_READBACK_LENGTH_MISMATCH")
    actual_sha = sha256(readback).hexdigest()
    if actual_sha != expected_sha256:
        raise OSError("PAYLOAD_READBACK_SHA256_MISMATCH")
    return str(path), len(readback)


def _verify_persisted_payload_file(path_str: Any, expected_sha256: Any) -> bool:
    if not isinstance(path_str, str) or not path_str.strip():
        return False
    if not isinstance(expected_sha256, str) or len(expected_sha256.strip()) != 64:
        return False
    p = Path(path_str)
    if not p.exists() or not p.is_file():
        return False
    try:
        raw = p.read_bytes()
    except OSError:
        return False
    return len(raw) > 0 and sha256(raw).hexdigest() == expected_sha256.strip().lower()


def _write_receipt_atomic(path: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {k: v for k, v in payload.items() if k != "receipt_sha256"}
    record["receipt_sha256"] = _digest(record)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    raw = json.dumps(record, sort_keys=True, indent=2).encode("utf-8")
    fd = os.open(str(tmp), os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return record


def load_lane_receipt(receipt_dir: Path, run_id: str, lane: str) -> tuple[dict[str, Any] | None, str | None]:
    """Load and integrity-verify a durable per-lane receipt."""
    path = _receipt_path(receipt_dir, run_id, lane)
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, "RECEIPT_CORRUPTED"
    if not isinstance(data, dict):
        return None, "RECEIPT_CORRUPTED"
    claimed = data.get("receipt_sha256")
    unsigned = {k: v for k, v in data.items() if k != "receipt_sha256"}
    if not isinstance(claimed, str) or _digest(unsigned) != claimed:
        return None, "RECEIPT_INTEGRITY_MISMATCH"
    return data, None


def _count_prior_invocations(receipt_dir: Path, run_id: str) -> tuple[int, dict[str, dict[str, Any]], list[str]]:
    """Scan all durable receipts and pre-invocation reservations for ``run_id``.

    A pre-invocation reservation without a terminal receipt (e.g. process crash mid-fit)
    permanently consumes budget and blocks silent re-invocation.
    """
    by_lane: dict[str, dict[str, Any]] = {}
    attempts_by_lane: dict[str, int] = {}
    errors: list[str] = []
    if not receipt_dir.exists():
        return 0, by_lane, errors
    prefix = f"{_safe_filename(run_id)}__"

    for path in sorted(receipt_dir.glob(f"{prefix}*.receipt.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            errors.append(f"RECEIPT_CORRUPTED:{path.name}")
            continue
        if not isinstance(data, dict):
            errors.append(f"RECEIPT_CORRUPTED:{path.name}")
            continue
        claimed = data.get("receipt_sha256")
        unsigned = {k: v for k, v in data.items() if k != "receipt_sha256"}
        if not isinstance(claimed, str) or _digest(unsigned) != claimed:
            errors.append(f"RECEIPT_INTEGRITY_MISMATCH:{path.name}")
            continue
        lane = str(data.get("lane") or "").strip()
        attempts = int(data.get("attempt_count") or 0)
        if lane:
            by_lane[lane] = data
            attempts_by_lane[lane] = max(attempts_by_lane.get(lane, 0), attempts)

    for path in sorted(receipt_dir.glob(f"{prefix}*.reservation.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            errors.append(f"RESERVATION_CORRUPTED:{path.name}")
            continue
        if not isinstance(data, dict):
            errors.append(f"RESERVATION_CORRUPTED:{path.name}")
            continue
        claimed = data.get("reservation_sha256")
        unsigned = {k: v for k, v in data.items() if k != "reservation_sha256"}
        if not isinstance(claimed, str) or _digest(unsigned) != claimed:
            errors.append(f"RESERVATION_INTEGRITY_MISMATCH:{path.name}")
            continue
        lane = str(data.get("lane") or "").strip()
        attempts = int(data.get("attempt_count") or 0)
        if lane:
            attempts_by_lane[lane] = max(attempts_by_lane.get(lane, 0), attempts)
            if lane not in by_lane or int(by_lane[lane].get("attempt_count") or 0) < attempts:
                by_lane[lane] = {
                    **data,
                    "status": "CRASHED_OR_IN_FLIGHT_RESERVATION",
                    "attempt_count": attempts,
                }

    total = sum(attempts_by_lane.values())
    return total, by_lane, sorted(set(errors))


def execute_idempotent_fitting_run(
    requests: Sequence[LaneFitRequest],
    *,
    budget: FittingBudgetSpec,
    receipt_dir: str | Path,
    stop_on_failure: bool = True,
) -> dict[str, Any]:
    """Execute bounded multi-lane fitting with durable receipts and idempotent resume.

    Invariants:
    - Fails closed with zero invocations if budget/authorization validation fails or any
      existing receipt for ``run_id`` fails integrity verification.
    - Already-``COMPLETED`` lanes (matching ``invocation_key``) are skipped without
      re-invoking their trainer.
    - Every actual trainer invocation (whether it succeeds or raises an exception) is
      durably recorded and permanently consumes 1 unit of per-lane and total budget.
    - Failed lanes are NOT retried when ``attempt_count >= max_invocations_per_lane``
      (default 1), preventing failed runs from becoming unlimited retry authorization.
    """
    rdir = Path(receipt_dir)
    blockers = budget.validate()
    if blockers:
        prior_total, _, integrity_errors = _count_prior_invocations(rdir, budget.run_id)
        blockers.extend(integrity_errors)
        summary = {
            "schema_version": SCHEMA_VERSION,
            "run_id": budget.run_id,
            "status": "BLOCKED_PREFLIGHT",
            "blockers": sorted(set(blockers)),
            "invocations_this_call": 0,
            "total_invocations_consumed": prior_total,
            "max_total_invocations": int(budget.max_total_invocations),
            "lane_results": {},
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        summary["run_receipt_sha256"] = _digest(summary)
        return summary

    lock_path, lock_err = _acquire_run_lock(rdir, budget.run_id)
    if lock_err is not None:
        prior_total, _, _ = _count_prior_invocations(rdir, budget.run_id)
        summary = {
            "schema_version": SCHEMA_VERSION,
            "run_id": budget.run_id,
            "status": "BLOCKED_CONCURRENT_INVOCATION",
            "blockers": [lock_err],
            "invocations_this_call": 0,
            "total_invocations_consumed": prior_total,
            "max_total_invocations": int(budget.max_total_invocations),
            "lane_results": {},
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        summary["run_receipt_sha256"] = _digest(summary)
        return summary

    try:
        prior_total, existing_by_lane, integrity_errors = _count_prior_invocations(rdir, budget.run_id)
        if integrity_errors:
            summary = {
                "schema_version": SCHEMA_VERSION,
                "run_id": budget.run_id,
                "status": "BLOCKED_PREFLIGHT",
                "blockers": sorted(set(integrity_errors)),
                "invocations_this_call": 0,
                "total_invocations_consumed": prior_total,
                "max_total_invocations": int(budget.max_total_invocations),
                "lane_results": {},
                "can_execute": False,
                "probability_publishable": False,
                "automatic_promotion": False,
                "promotion_authorized": False,
                "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
                "terminal_authority": TERMINAL_AUTHORITY,
            }
            summary["run_receipt_sha256"] = _digest(summary)
            return summary

        authorized_set = set(budget.authorized_lanes)
        total_consumed = prior_total
        invocations_this_call = 0
        lane_results: dict[str, dict[str, Any]] = {}
        failed_lane: str | None = None

        for req in requests:
            inv_key = _digest({
                "run_id": budget.run_id,
                "lane": req.lane,
                "corpus_sha256": req.corpus_sha256,
                "spec_sha256": req.spec_sha256,
                "trainer_owner": req.trainer_owner,
            })
            prior = existing_by_lane.get(req.lane)
            prior_attempts = int((prior or {}).get("attempt_count") or 0)

            if req.lane not in authorized_set:
                lane_results[req.lane] = {
                    "lane": req.lane,
                    "status": "BLOCKED_LANE_NOT_AUTHORIZED",
                    "invoked": False,
                    "attempt_count": prior_attempts,
                    "can_execute": False,
                    "probability_publishable": False,
                    "promotion_authorized": False,
                }
                continue

            if prior is not None and prior.get("status") == "COMPLETED":
                if prior.get("invocation_key") == inv_key:
                    art_ok = _verify_persisted_payload_file(
                        prior.get("artifact_path"), prior.get("artifact_sha256")
                    )
                    cal_ok = _verify_persisted_payload_file(
                        prior.get("calibrator_path"), prior.get("calibrator_sha256")
                    )
                    if not (prior.get("payloads_persisted_verified") is True and art_ok and cal_ok):
                        lane_results[req.lane] = {
                            "lane": req.lane,
                            "status": "BLOCKED_ARTIFACT_PAYLOAD_MISSING_OR_CORRUPTED",
                            "invoked": False,
                            "attempt_count": prior_attempts,
                            "artifact_verified": art_ok,
                            "calibrator_verified": cal_ok,
                            "can_execute": False,
                            "probability_publishable": False,
                            "promotion_authorized": False,
                        }
                        if stop_on_failure:
                            failed_lane = req.lane
                            break
                        continue
                    lane_results[req.lane] = {
                        **prior,
                        "status": "SKIPPED_ALREADY_COMPLETED",
                        "invoked": False,
                    }
                    continue
                lane_results[req.lane] = {
                    "lane": req.lane,
                    "status": "BLOCKED_RECEIPT_KEY_DRIFT",
                    "invoked": False,
                    "attempt_count": prior_attempts,
                    "expected_invocation_key": prior.get("invocation_key"),
                    "observed_invocation_key": inv_key,
                    "can_execute": False,
                    "probability_publishable": False,
                    "promotion_authorized": False,
                }
                if stop_on_failure:
                    failed_lane = req.lane
                    break
                continue

            if prior_attempts >= int(budget.max_invocations_per_lane):
                lane_results[req.lane] = {
                    "lane": req.lane,
                    "status": "BLOCKED_LANE_BUDGET_EXHAUSTED",
                    "invoked": False,
                    "attempt_count": prior_attempts,
                    "max_invocations_per_lane": int(budget.max_invocations_per_lane),
                    "prior_status": (prior or {}).get("status"),
                    "can_execute": False,
                    "probability_publishable": False,
                    "promotion_authorized": False,
                }
                continue

            if total_consumed >= int(budget.max_total_invocations):
                lane_results[req.lane] = {
                    "lane": req.lane,
                    "status": "BLOCKED_TOTAL_BUDGET_EXHAUSTED",
                    "invoked": False,
                    "attempt_count": prior_attempts,
                    "total_invocations_consumed": total_consumed,
                    "max_total_invocations": int(budget.max_total_invocations),
                    "can_execute": False,
                    "probability_publishable": False,
                    "promotion_authorized": False,
                }
                continue

            started_at = _utc_now()
            next_attempt = prior_attempts + 1
            rpath = _receipt_path(rdir, budget.run_id, req.lane)

            # Atomic exclusive durable pre-invocation reservation BEFORE calling req.runner()
            reservation, res_err = _create_exclusive_reservation(
                rdir,
                run_id=budget.run_id,
                lane=req.lane,
                attempt=next_attempt,
                invocation_key=inv_key,
                trainer_owner=req.trainer_owner,
                corpus_sha256=req.corpus_sha256,
                spec_sha256=req.spec_sha256,
                owner_authorization_receipt=budget.owner_authorization_receipt,
                started_at_utc=started_at,
            )
            if res_err is not None or reservation is None:
                lane_results[req.lane] = {
                    "lane": req.lane,
                    "status": "BLOCKED_CONCURRENT_RESERVATION",
                    "blocker": res_err or "RESERVATION_ALREADY_EXISTS",
                    "invoked": False,
                    "attempt_count": prior_attempts,
                    "can_execute": False,
                    "probability_publishable": False,
                    "promotion_authorized": False,
                }
                if stop_on_failure:
                    failed_lane = req.lane
                    break
                continue

            total_consumed += 1
            invocations_this_call += 1
            existing_by_lane[req.lane] = {**reservation, "status": "RESERVED_IN_FLIGHT"}

            try:
                outcome = dict(req.runner())
            except Exception as exc:  # noqa: BLE001 - durable failure receipt required before halting
                rec = _write_receipt_atomic(
                    rpath,
                    {
                        "schema_version": SCHEMA_VERSION,
                        "run_id": budget.run_id,
                        "lane": req.lane,
                        "invocation_key": inv_key,
                        "reservation_sha256": reservation["reservation_sha256"],
                        "trainer_owner": req.trainer_owner,
                        "corpus_sha256": req.corpus_sha256,
                        "spec_sha256": req.spec_sha256,
                        "owner_authorization_receipt": budget.owner_authorization_receipt,
                        "status": "FAILED",
                        "attempt_count": next_attempt,
                        "started_at_utc": started_at,
                        "finished_at_utc": _utc_now(),
                        "error_type": type(exc).__name__,
                        "error_message": str(exc)[:500],
                        "can_execute": False,
                        "probability_publishable": False,
                        "automatic_promotion": False,
                        "promotion_authorized": False,
                        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
                        "terminal_authority": TERMINAL_AUTHORITY,
                    },
                )
                existing_by_lane[req.lane] = rec
                lane_results[req.lane] = {**rec, "invoked": True}
                failed_lane = req.lane
                if stop_on_failure:
                    break
                continue

            try:
                art_bytes, art_sha = _extract_required_payload_bytes(
                    outcome,
                    bytes_key="artifact_bytes",
                    payload_key="artifact_payload",
                    expected_sha_key="artifact_sha256",
                    missing_code="FITTED_ARTIFACT_PAYLOAD_MISSING",
                    ambiguous_code="FITTED_ARTIFACT_PAYLOAD_AMBIGUOUS",
                    mismatch_code="FITTED_ARTIFACT_SHA256_MISMATCH",
                )
                cal_bytes, cal_sha = _extract_required_payload_bytes(
                    outcome,
                    bytes_key="calibrator_bytes",
                    payload_key="calibrator_payload",
                    expected_sha_key="calibrator_sha256",
                    missing_code="CALIBRATOR_PAYLOAD_MISSING",
                    ambiguous_code="CALIBRATOR_PAYLOAD_AMBIGUOUS",
                    mismatch_code="CALIBRATOR_SHA256_MISMATCH",
                )
                art_path, art_len = _persist_and_verify_payload_atomic(
                    _artifact_payload_path(rdir, budget.run_id, req.lane),
                    art_bytes,
                    art_sha,
                )
                cal_path, cal_len = _persist_and_verify_payload_atomic(
                    _calibrator_payload_path(rdir, budget.run_id, req.lane),
                    cal_bytes,
                    cal_sha,
                )
            except Exception as exc:  # noqa: BLE001 - durable typed failure receipt without retry
                failure_code = str(exc) if isinstance(exc, ValueError) else "ARTIFACT_PERSISTENCE_IO_FAILED"
                rec = _write_receipt_atomic(
                    rpath,
                    {
                        "schema_version": SCHEMA_VERSION,
                        "run_id": budget.run_id,
                        "lane": req.lane,
                        "invocation_key": inv_key,
                        "reservation_sha256": reservation["reservation_sha256"],
                        "trainer_owner": req.trainer_owner,
                        "corpus_sha256": req.corpus_sha256,
                        "spec_sha256": req.spec_sha256,
                        "owner_authorization_receipt": budget.owner_authorization_receipt,
                        "status": "FAILED_ARTIFACT_PERSISTENCE",
                        "failure_code": failure_code,
                        "attempt_count": next_attempt,
                        "started_at_utc": started_at,
                        "finished_at_utc": _utc_now(),
                        "artifact_id": outcome.get("artifact_id"),
                        "payloads_persisted_verified": False,
                        "error_type": type(exc).__name__,
                        "error_message": str(exc)[:500],
                        "can_execute": False,
                        "probability_publishable": False,
                        "automatic_promotion": False,
                        "promotion_authorized": False,
                        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
                        "terminal_authority": TERMINAL_AUTHORITY,
                    },
                )
                existing_by_lane[req.lane] = rec
                lane_results[req.lane] = {**rec, "invoked": True}
                failed_lane = req.lane
                if stop_on_failure:
                    break
                continue

            rec = _write_receipt_atomic(
                rpath,
                {
                    "schema_version": SCHEMA_VERSION,
                    "run_id": budget.run_id,
                    "lane": req.lane,
                    "invocation_key": inv_key,
                    "reservation_sha256": reservation["reservation_sha256"],
                    "trainer_owner": req.trainer_owner,
                    "corpus_sha256": req.corpus_sha256,
                    "spec_sha256": req.spec_sha256,
                    "owner_authorization_receipt": budget.owner_authorization_receipt,
                    "status": "COMPLETED",
                    "attempt_count": next_attempt,
                    "started_at_utc": started_at,
                    "finished_at_utc": _utc_now(),
                    "artifact_id": outcome.get("artifact_id"),
                    "artifact_sha256": art_sha,
                    "artifact_path": art_path,
                    "artifact_bytes_len": art_len,
                    "calibrator_id": outcome.get("calibrator_id"),
                    "calibrator_sha256": cal_sha,
                    "calibrator_path": cal_path,
                    "calibrator_bytes_len": cal_len,
                    "payloads_persisted_verified": True,
                    "metrics": outcome.get("metrics"),
                    "can_execute": False,
                    "probability_publishable": False,
                    "automatic_promotion": False,
                    "promotion_authorized": False,
                    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
                    "terminal_authority": TERMINAL_AUTHORITY,
                },
            )
            existing_by_lane[req.lane] = rec
            lane_results[req.lane] = {**rec, "invoked": True}

        statuses = [v["status"] for v in lane_results.values()]
        if failed_lane is not None or any(s.startswith("FAILED") for s in statuses):
            overall_status = "PARTIAL_FAILED_SAFE_TO_RESUME"
        elif any(s.startswith("BLOCKED_") for s in statuses):
            overall_status = "COMPLETED_WITH_BLOCKED_LANES"
        else:
            overall_status = "ALL_LANES_COMPLETED"

        summary = {
            "schema_version": SCHEMA_VERSION,
            "run_id": budget.run_id,
            "owner_authorization_receipt": budget.owner_authorization_receipt,
            "status": overall_status,
            "failed_lane": failed_lane,
            "invocations_this_call": invocations_this_call,
            "total_invocations_consumed": total_consumed,
            "max_total_invocations": int(budget.max_total_invocations),
            "lane_results": lane_results,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        summary["run_receipt_sha256"] = _digest(summary)
        return summary
    finally:
        _release_run_lock(lock_path)


def build_mlb_pitcher_strikeouts_refit_rows(
    raw_rows: Sequence[Mapping[str, Any]],
    *,
    direction: str,
    target_key: str,
) -> list[dict[str, Any]]:
    """Canonical adapter converting immutable MLB pitcher-strikeout rows for ``refit_scheduler``.

    Resolves ``REFIT_COHORT_MISMATCH`` caused by callers supplying ``cohort``/``target``/
    ``calibrated_probability`` instead of the strict ``refit_scheduler`` contract fields
    (``cohort_key``, ``probability_source``, ``probability``, ``outcome_target``).
    Preserves fail-closed pregame chronology and push/void exclusion.
    """
    side = str(direction or "").strip().upper()
    tkey = str(target_key or "").strip()
    if side not in {"MORE", "LESS"} or not tkey:
        raise ValueError("MLB_REFIT_COHORT_TARGET_INVALID")
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for r in raw_rows:
        if not isinstance(r, Mapping):
            continue
        pid = str(r.get("source_prediction_id") or r.get("prediction_id") or "").strip()
        if not pid or pid in seen_ids:
            continue
        row_dir = str(r.get("direction") or "").strip().upper()
        if row_dir != side:
            continue
        if r.get("push") or r.get("void"):
            continue
        hit = r.get("outcome_target") if "outcome_target" in r else r.get("hit")
        if hit is None:
            continue
        if isinstance(hit, bool):
            target = 1 if hit else 0
        elif hit in (0, 1):
            target = int(hit)
        else:
            continue
        mts = r.get("model_timestamp") or r.get("mts")
        ets = r.get("event_start_time") or r.get("ets")
        sts = r.get("settlement_timestamp") or r.get("sts")
        eid = str(r.get("official_event_id") or r.get("event_id") or "").strip()
        if not eid or not mts or not ets or not sts:
            continue
        raw_prob = r.get("probability") if r.get("probability") is not None else r.get("cp")
        if raw_prob is None:
            continue
        try:
            prob = float(raw_prob)
        except (TypeError, ValueError):
            continue
        if not (0.0 < prob < 1.0):
            continue
        row_cohort = str(r.get("cohort_key") or r.get("cohort") or tkey).strip()
        seen_ids.add(pid)
        out.append({
            "source_prediction_id": pid,
            "cohort_key": row_cohort,
            "official_event_id": eid,
            "model_timestamp": str(mts),
            "event_start_time": str(ets),
            "settlement_timestamp": str(sts),
            "probability_source": "calibrated_probability",
            "probability": prob,
            "outcome_target": target,
        })
    return out


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS",
    "FittingBudgetSpec",
    "LaneFitRequest",
    "PROBABILITY_PUBLISHABLE",
    "PROMOTION_AUTHORIZED",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "build_mlb_pitcher_strikeouts_refit_rows",
    "execute_idempotent_fitting_run",
    "load_lane_receipt",
]
