"""Skip identical D1 training-row refreshes without rewriting the ledger.

wow_d1_training_rows is append-only and unique on
(sport, official_event_id, feature_schema_version, source_manifest_sha256).
A later source-file hash therefore inserts another row even when the
reconstructed features and settled outcome are unchanged. Identical refreshes
are skipped. An outcome conflict fails closed. A genuine feature change still
appends, because the ledger cannot be updated in place.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Mapping, Sequence

CAN_EXECUTE = False


class IdenticalRefreshError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _instant(value: Any) -> str:
    text = str(value or "").strip().replace(" ", "T").replace("Z", "+00:00")
    if text.endswith("+00"):
        text = f"{text}:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if set(left) != set(right):
            return False
        return all(_same(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def _canonical_outcome(value: Any) -> Any:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _latest_row(client: Any, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    result = (
        client.table("wow_d1_training_rows")
        .select("official_event_id,features,outcome_json,event_start_time,feature_as_of,created_at")
        .eq("sport", payload["sport"])
        .eq("league", payload["league"])
        .eq("official_event_id", payload["official_event_id"])
        .eq("feature_schema_version", payload["feature_schema_version"])
        .eq("model_family", payload["model_family"])
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )
    rows = list(getattr(result, "data", None) or [])
    if not rows:
        return None
    row = rows[0]
    if not isinstance(row, Mapping):
        raise IdenticalRefreshError(
            "D1_TRAINING_ROW_LOOKUP_INVALID",
            f"latest training row unreadable: {payload['official_event_id']}",
        )
    return dict(row)


def payloads_excluding_identical_refreshes(
    client: Any,
    payloads: Sequence[Mapping[str, Any]],
    *,
    outcome_conflict_code: str,
) -> list[dict[str, Any]]:
    """Return only rows that are new or materially changed.

    Identical feature/outcome/start refreshes are omitted even when the source
    manifest hash changed. Outcome disagreement with the latest stored row
    raises before any insert.
    """
    pending: list[dict[str, Any]] = []
    for raw in payloads:
        payload = dict(raw)
        if payload.get("can_execute") is not False:
            raise IdenticalRefreshError(
                "D1_TRAINING_ROW_EXECUTION_FLAG_INVALID",
                f"training row execution flag invalid: {payload.get('official_event_id')}",
            )
        if payload.get("market_features_used") is not False:
            raise IdenticalRefreshError(
                "D1_TRAINING_MARKET_FEATURES_FORBIDDEN",
                f"market features forbidden: {payload.get('official_event_id')}",
            )
        latest = _latest_row(client, payload)
        if latest is None:
            pending.append(payload)
            continue
        stored_outcome = _canonical_outcome(latest.get("outcome_json"))
        incoming_outcome = _canonical_outcome(payload.get("outcome_json"))
        if not _same(stored_outcome, incoming_outcome):
            raise IdenticalRefreshError(
                outcome_conflict_code,
                f"settled outcome conflict: {payload['official_event_id']}",
            )
        identical = (
            _same(latest.get("features"), payload.get("features"))
            and _instant(latest.get("event_start_time")) == _instant(payload.get("event_start_time"))
            and _instant(latest.get("feature_as_of")) == _instant(payload.get("feature_as_of"))
        )
        if not identical:
            pending.append(payload)
    return pending
