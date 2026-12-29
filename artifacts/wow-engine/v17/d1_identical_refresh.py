"""Skip identical D1 training-row refreshes without rewriting the ledger.

wow_d1_training_rows is append-only and unique on
(sport, official_event_id, feature_schema_version, source_manifest_sha256).
A later source-file hash therefore inserts another row even when the
reconstructed features and settled outcome are unchanged. Identical refreshes
are skipped. An outcome conflict fails closed. A genuine feature change still
appends, because the ledger cannot be updated in place.

Dataset hashes include source_manifest_sha256, and replay reads the latest
persisted row. A hash-only refresh must therefore fit the already-persisted
provenance, not the newly computed source hash.

Latest-row selection follows the certification replay rule: a later created_at
wins, and two different versions that share one created_at fail closed. The
wow_d1_training_rows_latest view makes that choice on an index, so a read costs
one row per event however many source versions the ledger keeps.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
from typing import Any, Callable, Mapping, Sequence

CAN_EXECUTE = False
_LATEST_VIEW = "wow_d1_training_rows_latest"
_PAGE_SIZE = 1000
_MAX_PAGES = 5000
_BATCH_SCOPE_FIELDS = ("sport", "league", "feature_schema_version", "model_family")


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


def _hex64(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return len(text) == 64 and all(ch in "0123456789abcdef" for ch in text)


def _same_persisted_version(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return (
        str(left.get("source_manifest_sha256") or "").strip().lower()
        == str(right.get("source_manifest_sha256") or "").strip().lower()
        and _same(left.get("features"), right.get("features"))
        and _same(_canonical_outcome(left.get("outcome_json")), _canonical_outcome(right.get("outcome_json")))
        and _instant(left.get("event_start_time")) == _instant(right.get("event_start_time"))
        and _instant(left.get("feature_as_of")) == _instant(right.get("feature_as_of"))
    )


def load_latest_family_rows(
    client: Any,
    *,
    sport: str,
    league: str,
    schema: str,
    model_family: str,
) -> dict[str, dict[str, Any]]:
    """Read the latest stored row of each event in one family, in bounded pages.

    Pages advance by event id, never by OFFSET. The last event of a full page
    may be cut short, so it is dropped and read again at the start of the next.
    """
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        query = (
            client.table(_LATEST_VIEW)
            .select(
                "training_row_id,created_at,official_event_id,event_start_time,feature_as_of,"
                "feature_schema_version,model_family,features,outcome_json,"
                "source_manifest,source_manifest_sha256,sport,league"
            )
            .eq("sport", sport)
            .eq("league", league)
            .eq("feature_schema_version", schema)
            .eq("model_family", model_family)
            .order("official_event_id")
            .order("training_row_id")
            .limit(_PAGE_SIZE)
        )
        if cursor is not None:
            query = query.gt("official_event_id", cursor)
        result = query.execute()
        batch = [dict(row) for row in (getattr(result, "data", None) or []) if isinstance(row, Mapping)]
        if len(batch) < _PAGE_SIZE:
            collected.extend(batch)
            break
        cut = batch[-1].get("official_event_id")
        batch = [row for row in batch if row.get("official_event_id") != cut]
        if not batch or not str(batch[-1].get("official_event_id") or ""):
            raise IdenticalRefreshError(
                "D1_TRAINING_ROW_LOOKUP_INVALID",
                f"training-row page cannot advance: {sport}:{league}:{model_family}",
            )
        collected.extend(batch)
        cursor = str(batch[-1]["official_event_id"])
    else:
        raise IdenticalRefreshError(
            "D1_TRAINING_ROW_LOOKUP_UNBOUNDED",
            f"training-row page limit exceeded: {sport}:{league}:{model_family}",
        )

    latest: dict[str, dict[str, Any]] = {}
    for row in collected:
        event_id = str(row.get("official_event_id") or "").strip()
        if not event_id:
            raise IdenticalRefreshError("D1_TRAINING_ROW_LOOKUP_INVALID", "persisted training row missing event id")
        previous = latest.get(event_id)
        if previous is None:
            latest[event_id] = row
            continue
        current_at = _instant(row.get("created_at") or "1970-01-01T00:00:00+00:00")
        previous_at = _instant(previous.get("created_at") or "1970-01-01T00:00:00+00:00")
        if current_at > previous_at:
            latest[event_id] = row
        elif current_at == previous_at and not _same_persisted_version(previous, row):
            raise IdenticalRefreshError(
                "D1_TRAINING_ROW_LATEST_VERSION_AMBIGUOUS",
                f"same-instant training rows disagree: {event_id}",
            )
    return latest


def _identical_refresh(latest: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
    return (
        _same(latest.get("features"), payload.get("features"))
        and _instant(latest.get("event_start_time")) == _instant(payload.get("event_start_time"))
        and _instant(latest.get("feature_as_of")) == _instant(payload.get("feature_as_of"))
    )


def _require_governance(payload: Mapping[str, Any]) -> None:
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


def require_aligned_fit_inputs(rows: Sequence[Any], metadata: Sequence[Any]) -> None:
    """Fail closed before a ledger read when fit inputs are not paired."""
    if len(rows) != len(metadata):
        raise IdenticalRefreshError(
            "D1_TRAINING_ROW_INPUT_ALIGNMENT_INVALID",
            f"training rows and metadata lengths differ: rows={len(rows)} metadata={len(metadata)}",
        )


def require_homogeneous_payload_scope(payloads: Sequence[Mapping[str, Any]]) -> None:
    """Fail closed when a batch mixes sport, league, schema, or model family."""
    if not payloads:
        return
    first = payloads[0]
    scope = tuple(str(first.get(field) or "").strip() for field in _BATCH_SCOPE_FIELDS)
    if not all(scope):
        raise IdenticalRefreshError(
            "D1_TRAINING_ROW_BATCH_SCOPE_MISMATCH",
            "payload batch scope incomplete",
        )
    for payload in payloads[1:]:
        current = tuple(str(payload.get(field) or "").strip() for field in _BATCH_SCOPE_FIELDS)
        if current != scope:
            raise IdenticalRefreshError(
                "D1_TRAINING_ROW_BATCH_SCOPE_MISMATCH",
                f"payload batch scope mismatch: {payload.get('official_event_id')}",
            )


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
    if not payloads:
        return []
    require_homogeneous_payload_scope(payloads)
    first = payloads[0]
    latest = load_latest_family_rows(
        client,
        sport=str(first["sport"]),
        league=str(first["league"]),
        schema=str(first["feature_schema_version"]),
        model_family=str(first["model_family"]),
    )
    pending: list[dict[str, Any]] = []
    for raw in payloads:
        payload = dict(raw)
        _require_governance(payload)
        previous = latest.get(str(payload["official_event_id"]))
        if previous is None:
            pending.append(payload)
            continue
        if not _same(_canonical_outcome(previous.get("outcome_json")), _canonical_outcome(payload.get("outcome_json"))):
            raise IdenticalRefreshError(
                outcome_conflict_code,
                f"settled outcome conflict: {payload['official_event_id']}",
            )
        if not _identical_refresh(previous, payload):
            pending.append(payload)
    return pending


def canonicalize_fit_rows_to_persisted_ledger(
    client: Any,
    rows: Sequence[Any],
    metadata: Sequence[Mapping[str, Any]],
    *,
    sport: str,
    league: str,
    schema: str,
    model_family: str,
    outcome_json_for_row: Callable[[Any], Mapping[str, Any]],
    outcome_conflict_code: str,
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Bind fit provenance to the ledger version replay will read."""
    require_aligned_fit_inputs(rows, metadata)
    latest = load_latest_family_rows(
        client, sport=sport, league=league, schema=schema, model_family=model_family,
    )
    canonical_rows: list[Any] = []
    canonical_metadata: list[dict[str, Any]] = []
    for row, meta in zip(rows, metadata):
        payload = {
            "sport": sport,
            "league": league,
            "model_family": model_family,
            "feature_schema_version": schema,
            "official_event_id": row.event_id,
            "event_start_time": row.event_start_time,
            "feature_as_of": row.feature_as_of,
            "features": dict(row.features),
            "outcome_json": dict(outcome_json_for_row(row)),
            "source_manifest_sha256": row.source_manifest_sha256,
            "market_features_used": False,
            "can_execute": False,
        }
        _require_governance(payload)
        previous = latest.get(str(row.event_id))
        updated_meta = dict(meta)
        if previous is not None:
            if not _same(_canonical_outcome(previous.get("outcome_json")), _canonical_outcome(payload["outcome_json"])):
                raise IdenticalRefreshError(
                    outcome_conflict_code,
                    f"settled outcome conflict: {row.event_id}",
                )
            if _identical_refresh(previous, payload):
                persisted_hash = str(previous.get("source_manifest_sha256") or "").strip().lower()
                if not _hex64(persisted_hash):
                    raise IdenticalRefreshError(
                        "D1_TRAINING_ROW_PROVENANCE_INVALID",
                        f"persisted source manifest hash invalid: {row.event_id}",
                    )
                row = replace(row, source_manifest_sha256=persisted_hash)
                if isinstance(previous.get("source_manifest"), Mapping):
                    updated_meta["source_manifest"] = dict(previous["source_manifest"])
        canonical_rows.append(row)
        canonical_metadata.append(updated_meta)
    return canonical_rows, canonical_metadata
