"""Keep a reused evidence snapshot's identity instead of re-saving it.

The interactive cache serves a fresh stored snapshot with its original
``captured_at`` and a ``REUSED_IMMUTABLE_SNAPSHOT:<id>`` provenance marker.
Provenance is part of the snapshot fingerprint, so freezing that evidence again
minted a second ID at the same capture instant, and the latest-snapshot
resolver then held the row on ``PROP_LATEST_SNAPSHOT_AMBIGUOUS``.

The marker is only a claim: a caller can send the same text. It is honoured
only when the stored row carries identical evidence. This module reads; it
never writes, picks between stored rows, or relaxes the ambiguity hold.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

REUSED_SNAPSHOT_MARKER = "REUSED_IMMUTABLE_SNAPSHOT:"

_INSTANT_FIELDS = ("captured_at", "event_start_time", "role_timestamp")
_CONTENT_FIELDS = (
    "event_id",
    "sport",
    "player",
    "stat_type",
    "game_log",
    "box_score_log",
    "role_status",
    "opportunity_ledger",
    "opponent_context",
    "kalshi_contract_identity",
    "detailed_evidence",
    "detailed_evidence_fingerprint",
    "evidence_version",
    "hydration_status",
    "can_execute",
)


def _instant(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("TIMEZONE_REQUIRED")
    return parsed.astimezone(timezone.utc)


def _claimed_snapshot_id(rate_provenance: Any) -> Optional[str]:
    text = str(rate_provenance or "").strip()
    if not text.startswith(REUSED_SNAPSHOT_MARKER):
        return None
    try:
        return str(uuid.UUID(text[len(REUSED_SNAPSHOT_MARKER):]))
    except ValueError:
        return None


def _same_evidence(stored: Mapping[str, Any], candidate: Mapping[str, Any]) -> bool:
    try:
        return (
            all(stored.get(key) == candidate.get(key) for key in _CONTENT_FIELDS)
            and all(_instant(stored.get(key)) == _instant(candidate.get(key)) for key in _INSTANT_FIELDS)
            and float(stored["line"]) == float(candidate["line"])
            and list(stored.get("blockers") or []) == list(candidate.get("blockers") or [])
            and {k: _instant(v) for k, v in stored["source_timestamps"].items()}
            == {k: _instant(v) for k, v in candidate["source_timestamps"].items()}
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def stored_snapshot_for_reuse(
    client: Any, *, rate_provenance: Any, snapshot: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    """Return the stored row when ``snapshot`` is an exact reuse of it."""
    snapshot_id = _claimed_snapshot_id(rate_provenance)
    if snapshot_id is None:
        return None
    result = (
        client.table("wow_prop_evidence_snapshots")
        .select("*")
        .eq("source_snapshot_id", snapshot_id)
        .limit(1)
        .execute()
    )
    rows = getattr(result, "data", None) or []
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    stored = rows[0]
    if str(stored.get("source_snapshot_id") or "") != snapshot_id:
        return None
    return stored if _same_evidence(stored, snapshot) else None


def original_fingerprint_for_reuse(client: Any, *, snapshot_id: str) -> Optional[str]:
    """Recover only a durable hash that cryptographically names this stored ID.

    Legacy snapshots can lack a request outcome. A bounded read that cannot
    establish the original fingerprint produces None, not a fabricated digest
    of the cache marker. The separately verified snapshot identity is unchanged.
    """
    try:
        if str(uuid.UUID(snapshot_id)) != snapshot_id:
            return None
        result = (
            client.table("wow_pick_request_row_states")
            .select("source_snapshot_id,outcome")
            .eq("source_snapshot_id", snapshot_id)
            .order("created_at")
            .limit(16)
            .execute()
        )
        rows = getattr(result, "data", None)
        if not isinstance(rows, list) or len(rows) > 16:
            return None
    except Exception:
        return None

    proven: set[str] = set()
    for record in rows:
        if not isinstance(record, dict) or record.get("source_snapshot_id") != snapshot_id:
            continue
        outcome = record.get("outcome")
        value = outcome.get("evidence_fingerprint") if isinstance(outcome, dict) else None
        if (
            isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value)
            and str(uuid.uuid5(uuid.NAMESPACE_URL, f"wow-prop-evidence:{value}")) == snapshot_id
        ):
            proven.add(value)
    return next(iter(proven)) if len(proven) == 1 else None


__all__ = ["REUSED_SNAPSHOT_MARKER", "stored_snapshot_for_reuse", "original_fingerprint_for_reuse"]
