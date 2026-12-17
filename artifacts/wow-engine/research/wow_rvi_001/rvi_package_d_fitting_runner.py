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


def _write_receipt_atomic(path: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {k: v for k, v in payload.items() if k != "receipt_sha256"}
    record["receipt_sha256"] = _digest(record)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, sort_keys=True, indent=2), encoding="utf-8")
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
    """Scan all durable receipts for ``run_id`` to compute exact consumed budget."""
    total = 0
    by_lane: dict[str, dict[str, Any]] = {}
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
        total += attempts
        if lane:
            by_lane[lane] = data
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
    prior_total, existing_by_lane, integrity_errors = _count_prior_invocations(rdir, budget.run_id)
    blockers.extend(integrity_errors)

    if blockers:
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
        total_consumed += 1
        invocations_this_call += 1
        rpath = _receipt_path(rdir, budget.run_id, req.lane)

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

        rec = _write_receipt_atomic(
            rpath,
            {
                "schema_version": SCHEMA_VERSION,
                "run_id": budget.run_id,
                "lane": req.lane,
                "invocation_key": inv_key,
                "trainer_owner": req.trainer_owner,
                "corpus_sha256": req.corpus_sha256,
                "spec_sha256": req.spec_sha256,
                "owner_authorization_receipt": budget.owner_authorization_receipt,
                "status": "COMPLETED",
                "attempt_count": next_attempt,
                "started_at_utc": started_at,
                "finished_at_utc": _utc_now(),
                "artifact_id": outcome.get("artifact_id"),
                "artifact_sha256": outcome.get("artifact_sha256"),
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
    if failed_lane is not None or "FAILED" in statuses:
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
    "execute_idempotent_fitting_run",
    "load_lane_receipt",
]
