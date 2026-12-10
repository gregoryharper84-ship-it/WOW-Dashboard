from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


CLAIM_RPC = "claim_wow_kalshi_weather_collection_dispatch"
FINISH_RPC = "finish_wow_kalshi_weather_collection_dispatch"
ALLOWED_FINISH_STATUSES = {"COMPLETED", "PENDING", "FAILED"}


@dataclass(frozen=True)
class DispatchLease:
    dispatch_id: int
    scheduled_slot: str
    attempts: int
    worker_id: str
    fencing_token: int
    lease_expires_at: str
    can_execute: bool = False


class DispatchLeaseLost(RuntimeError):
    code = "LEASE_LOST"

    def __init__(self, dispatch_id: int, worker_id: str, fencing_token: int):
        self.dispatch_id = dispatch_id
        self.worker_id = worker_id
        self.fencing_token = fencing_token
        super().__init__(
            f"LEASE_LOST: dispatch_id={dispatch_id} worker_id={worker_id} fencing_token={fencing_token}"
        )


def claim_next_dispatch(
    db_client_fn,
    *,
    worker_id: str,
    lease_seconds: int = 900,
) -> DispatchLease | None:
    """Atomically claim one queue item and return its owner/fencing identity."""
    worker = str(worker_id or "").strip()
    if not worker:
        raise ValueError("DISPATCH_WORKER_ID_REQUIRED")
    seconds = int(lease_seconds)
    if seconds < 60 or seconds > 3600:
        raise ValueError("DISPATCH_LEASE_SECONDS_OUT_OF_RANGE")

    response = db_client_fn().rpc(
        CLAIM_RPC,
        {
            "p_worker_id": worker,
            "p_lease_seconds": seconds,
        },
    ).execute()
    rows = getattr(response, "data", None)
    if not rows:
        return None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        raise ValueError("DISPATCH_CLAIM_RESPONSE_INVALID")
    row = rows[0]
    try:
        dispatch_id = int(row["dispatch_id"])
        attempts = int(row["attempts"])
        fencing_token = int(row["fencing_token"])
        lease_owner = str(row["lease_owner"])
        scheduled_slot = str(row["scheduled_slot"])
        lease_expires_at = str(row["lease_expires_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("DISPATCH_CLAIM_IDENTITY_INVALID") from exc

    if (
        dispatch_id <= 0
        or attempts <= 0
        or fencing_token <= 0
        or lease_owner != worker
        or not scheduled_slot
        or not lease_expires_at
    ):
        raise ValueError("LEASE_IDENTITY_MISMATCH")
    return DispatchLease(
        dispatch_id=dispatch_id,
        scheduled_slot=scheduled_slot,
        attempts=attempts,
        worker_id=worker,
        fencing_token=fencing_token,
        lease_expires_at=lease_expires_at,
        can_execute=False,
    )


def finish_dispatch(
    db_client_fn,
    *,
    dispatch_id: int,
    worker_id: str,
    fencing_token: int,
    status: str,
    result: Mapping[str, Any] | None = None,
    error_code: str | None = None,
) -> bool:
    """Finish only while the same owner/token still holds an unexpired lease."""
    final_status = str(status or "").strip().upper()
    if final_status not in ALLOWED_FINISH_STATUSES:
        raise ValueError("DISPATCH_STATUS_INVALID")
    worker = str(worker_id or "").strip()
    if not worker or int(dispatch_id) <= 0 or int(fencing_token) <= 0:
        raise ValueError("DISPATCH_FINISH_IDENTITY_INVALID")
    if result is not None and not isinstance(result, Mapping):
        raise ValueError("DISPATCH_RESULT_INVALID")

    response = db_client_fn().rpc(
        FINISH_RPC,
        {
            "p_dispatch_id": int(dispatch_id),
            "p_worker_id": worker,
            "p_fencing_token": int(fencing_token),
            "p_status": final_status,
            "p_result": dict(result) if result is not None else None,
            "p_error_code": str(error_code)[:120] if error_code else None,
        },
    ).execute()
    accepted = getattr(response, "data", None)
    if accepted is True or accepted == [True]:
        return True
    if isinstance(accepted, list) and len(accepted) == 1 and isinstance(accepted[0], Mapping):
        accepted = accepted[0].get(FINISH_RPC)
    elif isinstance(accepted, Mapping):
        accepted = accepted.get(FINISH_RPC, accepted.get("accepted"))
    if accepted is True:
        return True
    raise DispatchLeaseLost(int(dispatch_id), worker, int(fencing_token))
