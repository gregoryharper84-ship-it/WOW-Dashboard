"""Opt-in bounded canonical-manifest prop pages; not a market-board scan."""
from hashlib import sha256
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from v17.free_source_catalog import SPORTS


class DailyPropScope(BaseModel):
    """Explicit single-sport page, bound to a prior manifest on continuation."""
    model_config = ConfigDict(extra="forbid")
    sport: str
    offset: int = Field(default=0, ge=0)
    manifest_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_scope(self):
        if self.sport not in SPORTS:
            raise ValueError("UNKNOWN_PROP_SCOPE_SPORT")
        if self.offset and not self.manifest_hash:
            raise ValueError("PROP_SCOPE_MANIFEST_HASH_REQUIRED")
        return self


def validate_scope_request(request: Any) -> None:
    """Scoped pages use only the existing bounded prop scorer."""
    if request.prop_scope is not None and (request.lanes != ["PROPS"] or request.max_props < 1):
        raise ValueError("PROP_SCOPE_REQUIRES_PROPS_ONLY_AND_POSITIVE_LIMIT")


def select_prop_scope(manifest: list[dict], scope: DailyPropScope, *,
                      slate_date: str, timezone: str, limit: int,
                      read_complete: bool) -> tuple[list[dict], dict]:
    """Bind deterministic selection to the exact current canonical scope.

    A changed manifest invalidates continuation rather than silently shifting
    offsets. No acquisition or external market completeness is implied.
    """
    scoped = [row for row in manifest if row.get("sport") == scope.sport]
    ids = [row.get("source_snapshot_id") for row in scoped]
    valid = all(isinstance(i, str) and i for i in ids) and len(set(ids)) == len(ids)
    ordered = sorted(scoped, key=lambda row: str(row.get("source_snapshot_id") or ""))
    digest = sha256(json.dumps({
        "sport": scope.sport, "slate_date": slate_date, "timezone": timezone,
        "rows": ordered,
    }, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    status = (
        "SCOPE_MANIFEST_READ_INCOMPLETE" if not read_complete else
        "SCOPE_MANIFEST_IDENTITY_INVALID" if not valid else
        "SCOPE_MANIFEST_DRIFT" if scope.manifest_hash and scope.manifest_hash != digest else
        "NO_CANONICAL_SCOPE_ROWS" if not scoped else
        "SCOPE_OFFSET_OUT_OF_RANGE" if scope.offset >= len(scoped) else
        "PAGE_SELECTED"
    )
    selected = ordered[scope.offset:scope.offset + limit] if status == "PAGE_SELECTED" else []
    end = scope.offset + len(selected)
    return selected, {
        "status": status,
        "sport": scope.sport,
        "requested_slate_date": slate_date,
        "requested_timezone": timezone,
        "manifest_hash": digest if read_complete and valid else None,
        "scope_eligible_rows": len(scoped) if read_complete else None,
        "outside_scope_rows": len(manifest) - len(scoped),
        "offset": scope.offset,
        "limit": limit,
        "selected_rows": len(selected),
        "selected_snapshot_ids": [row["source_snapshot_id"] for row in selected],
        "next_offset": end if status == "PAGE_SELECTED" and end < len(scoped) else None,
        "page_reconciled": False,
        "acquisition_attempted": False,
        "full_board_claim_allowed": False,
        "can_execute": False,
    }
