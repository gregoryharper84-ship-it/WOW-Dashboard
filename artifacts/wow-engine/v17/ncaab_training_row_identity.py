"""NCAAB training-row identity: team-side vs identical source-refresh duplicates.

Each modeled event is one moneyline row. Home/away sides live in feature names,
not as two ledger rows. Later maintenance may append a second immutable version
when the SportsDataverse file hash changes even though features, outcomes, and
prior-event membership are unchanged. Those copies are identical duplicates.

This module classifies rows. It never drops the dynamic family, never writes
production, and never certifies or publishes. can_execute=false.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

CAN_EXECUTE = False
RESULT_FORM_FAMILY = "NCAAB_RESULT_FORM_LOGIT_V1"
DYNAMIC_FAMILY = "NCAAB_DYNAMIC_TEAM_STATE_LOGIT_V2"
RESULT_FORM_SCHEMA = "NCAAB_TEAM_FORM_PRIOR_V1"
DYNAMIC_SCHEMA = "NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2"
PRESERVED_FAMILIES = frozenset({RESULT_FORM_FAMILY, DYNAMIC_FAMILY})


class NCAABTrainingRowIdentityError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(f"{code}:{detail}" if detail else code)


def _iso(value: Any) -> str:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _manifest(row: Mapping[str, Any]) -> Mapping[str, Any]:
    manifest = row.get("source_manifest")
    if not isinstance(manifest, Mapping):
        raise NCAABTrainingRowIdentityError("NCAAB_TRAINING_ROW_MANIFEST_INVALID")
    nested = manifest.get("source_manifest")
    return nested if isinstance(nested, Mapping) else manifest


def prior_event_ids(row: Mapping[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    manifest = row.get("source_manifest") if isinstance(row.get("source_manifest"), Mapping) else {}
    home = manifest.get("home_prior_event_ids")
    away = manifest.get("away_prior_event_ids")
    if isinstance(home, list) and isinstance(away, list):
        return tuple(str(v) for v in home), tuple(str(v) for v in away)
    return (), ()


def fitted_identity(row: Mapping[str, Any]) -> dict[str, Any]:
    family = str(row.get("model_family") or "")
    if family not in PRESERVED_FAMILIES:
        raise NCAABTrainingRowIdentityError("NCAAB_TRAINING_ROW_FAMILY_UNSUPPORTED", family)
    home_ids, away_ids = prior_event_ids(row)
    manifest = row.get("source_manifest") if isinstance(row.get("source_manifest"), Mapping) else {}
    return {
        "sport": str(row.get("sport") or ""),
        "league": str(row.get("league") or ""),
        "model_family": family,
        "feature_schema_version": str(row.get("feature_schema_version") or ""),
        "official_event_id": str(row.get("official_event_id") or ""),
        "event_start_time": _iso(row.get("event_start_time")),
        "feature_as_of": _iso(row.get("feature_as_of")),
        "features": dict(row.get("features") or {}),
        "outcome_json": dict(row.get("outcome_json") or {}),
        "home_prior_event_ids": home_ids,
        "away_prior_event_ids": away_ids,
        "home_prior_events": manifest.get("home_prior_events"),
        "away_prior_events": manifest.get("away_prior_events"),
        "market_features_used": row.get("market_features_used"),
        "can_execute": row.get("can_execute"),
    }


def is_identical_source_refresh(existing: Mapping[str, Any], incoming: Mapping[str, Any]) -> bool:
    """True when only source-file provenance changed and fitted identity did not."""
    if fitted_identity(existing) != fitted_identity(incoming):
        return False
    existing_hash = str(existing.get("source_manifest_sha256") or "").lower()
    incoming_hash = str(incoming.get("source_manifest_sha256") or "").lower()
    return bool(existing_hash and incoming_hash and existing_hash != incoming_hash)


def classify_event_versions(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    families: set[str] = set()
    for raw in rows:
        row = dict(raw)
        family = str(row.get("model_family") or "")
        event_id = str(row.get("official_event_id") or "")
        if family not in PRESERVED_FAMILIES:
            raise NCAABTrainingRowIdentityError("NCAAB_TRAINING_ROW_FAMILY_UNSUPPORTED", family)
        if not event_id:
            raise NCAABTrainingRowIdentityError("NCAAB_TRAINING_ROW_EVENT_ID_MISSING")
        families.add(family)
        grouped.setdefault((family, event_id), []).append(row)

    identical_duplicates = 0
    feature_changing_versions = 0
    team_side_split_events = 0
    for (_family, _event_id), versions in grouped.items():
        versions.sort(key=lambda row: _iso(row.get("created_at") or row.get("event_start_time")))
        identities = [fitted_identity(row) for row in versions]
        fitted_versions = {
            (
                item["home_prior_event_ids"],
                item["away_prior_event_ids"],
                tuple(sorted((str(name), item["features"][name]) for name in item["features"])),
                tuple(sorted((str(name), item["outcome_json"][name]) for name in item["outcome_json"])),
            )
            for item in identities
        }
        if len(fitted_versions) > 1:
            # Distinct fitted identities on one event/family are a new version,
            # not a home-row plus away-row split. Feature values and outcomes
            # are part of that identity; matching names alone are not enough.
            feature_changing_versions += 1
        home_keys = [key for key in (versions[0].get("features") or {}) if str(key).startswith("home_")]
        away_keys = [key for key in (versions[0].get("features") or {}) if str(key).startswith("away_")]
        if not home_keys or not away_keys:
            team_side_split_events += 1
        for previous, current in zip(versions, versions[1:]):
            if is_identical_source_refresh(previous, current) or fitted_identity(previous) == fitted_identity(current):
                identical_duplicates += 1
    return {
        "families_seen": sorted(families),
        "dynamic_family_preserved": True,
        "result_form_family_preserved": True,
        "event_family_groups": len(grouped),
        "identical_duplicate_pairs": identical_duplicates,
        "feature_changing_version_groups": feature_changing_versions,
        "rows_missing_home_or_away_features": team_side_split_events,
        "can_execute": False,
    }


def assert_prior_events_precede_target(
    row: Mapping[str, Any],
    event_starts: Mapping[str, Any],
) -> None:
    """Result-form prior IDs must be strictly earlier than the target event."""
    family = str(row.get("model_family") or "")
    if family != RESULT_FORM_FAMILY:
        return
    target_id = str(row.get("official_event_id") or "")
    target_start = datetime.fromisoformat(_iso(row.get("event_start_time")))
    home_ids, away_ids = prior_event_ids(row)
    if not home_ids or not away_ids:
        raise NCAABTrainingRowIdentityError("NCAAB_PRIOR_EVENT_LIST_MISSING", target_id)
    bare_target = target_id.split(":", 1)[-1]
    for prior_id in (*home_ids, *away_ids):
        if prior_id in {target_id, bare_target}:
            raise NCAABTrainingRowIdentityError("NCAAB_PRIOR_EVENT_INCLUDES_TARGET", target_id)
        start_raw = event_starts.get(prior_id) or event_starts.get(f"NCAAB:{prior_id}")
        if start_raw is None:
            raise NCAABTrainingRowIdentityError("NCAAB_PRIOR_EVENT_START_MISSING", prior_id)
        prior_start = datetime.fromisoformat(_iso(start_raw))
        if prior_start >= target_start:
            raise NCAABTrainingRowIdentityError("NCAAB_PRIOR_EVENT_NOT_CHRONOLOGICAL", prior_id)


def _latest_by_event(existing_rows: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for raw in existing_rows:
        row = dict(raw)
        key = (
            str(row.get("model_family") or ""),
            str(row.get("feature_schema_version") or ""),
            str(row.get("official_event_id") or ""),
        )
        previous = latest.get(key)
        if previous is None or _iso(row.get("created_at") or "1970-01-01T00:00:00+00:00") >= _iso(
            previous.get("created_at") or "1970-01-01T00:00:00+00:00"
        ):
            latest[key] = row
    return latest


def _same_fitted_identity(existing: Mapping[str, Any], incoming: Mapping[str, Any]) -> bool:
    return fitted_identity(existing) == fitted_identity(incoming) or is_identical_source_refresh(existing, incoming)


def payloads_excluding_identical_refreshes(
    existing_rows: Iterable[Mapping[str, Any]],
    incoming_rows: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    latest = _latest_by_event(existing_rows)
    kept: list[dict[str, Any]] = []
    for raw in incoming_rows:
        row = dict(raw)
        key = (
            str(row.get("model_family") or ""),
            str(row.get("feature_schema_version") or ""),
            str(row.get("official_event_id") or ""),
        )
        previous = latest.get(key)
        if previous is not None and _same_fitted_identity(previous, row):
            continue
        kept.append(row)
    return kept


def canonicalize_fit_rows_to_persisted_ledger(
    existing_rows: Iterable[Mapping[str, Any]],
    rows: Iterable[Any],
    metadata: Iterable[Mapping[str, Any]],
    *,
    sport: str,
    league: str,
    schema: str,
    model_family: str,
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Bind fit provenance to the ledger version replay will read.

    A hash-only SportsDataverse refresh must not change ``source_manifest_sha256``
    on the in-memory rows used to fit a candidate when persistence keeps the
    already-stored identical row. Replay hashes the persisted ledger.
    """
    from dataclasses import replace

    rows, metadata = list(rows), list(metadata)
    if len(rows) != len(metadata):
        raise NCAABTrainingRowIdentityError(
            "NCAAB_TRAINING_ROW_INPUT_ALIGNMENT_INVALID", f"rows={len(rows)}:metadata={len(metadata)}",
        )
    latest = _latest_by_event(existing_rows)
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
            "outcome_json": {"home_win": bool(row.positive_outcome)},
            "source_manifest": dict(meta.get("source_manifest") or {}),
            "source_manifest_sha256": row.source_manifest_sha256,
            "market_features_used": False,
            "can_execute": False,
        }
        key = (model_family, schema, str(row.event_id))
        previous = latest.get(key)
        updated_meta = dict(meta)
        if previous is not None and _same_fitted_identity(previous, payload):
            persisted_hash = str(previous.get("source_manifest_sha256") or "").strip().lower()
            row = replace(row, source_manifest_sha256=persisted_hash)
            if isinstance(previous.get("source_manifest"), Mapping):
                updated_meta["source_manifest"] = dict(previous["source_manifest"])
        canonical_rows.append(row)
        canonical_metadata.append(updated_meta)
    return canonical_rows, canonical_metadata


__all__ = [
    "CAN_EXECUTE",
    "DYNAMIC_FAMILY",
    "DYNAMIC_SCHEMA",
    "NCAABTrainingRowIdentityError",
    "PRESERVED_FAMILIES",
    "RESULT_FORM_FAMILY",
    "RESULT_FORM_SCHEMA",
    "assert_prior_events_precede_target",
    "canonicalize_fit_rows_to_persisted_ledger",
    "classify_event_versions",
    "fitted_identity",
    "is_identical_source_refresh",
    "payloads_excluding_identical_refreshes",
    "prior_event_ids",
]
