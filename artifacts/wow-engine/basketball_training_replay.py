"""Governed NBA/WNBA specialist training replay.

This wrapper turns the persisted settled-game corpus into an auditable training
chain before fitting:

  source provenance -> corpus freshness -> deterministic pregame features
  -> persisted feature hash -> independent league fit -> V17 calibration
  -> SHADOW evidence

It never promotes/activates an artifact and never enables execution.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
import hashlib
import json
from typing import Any, Mapping

from basketball_specialist_pipeline import _client, fit_and_persist, load_games
from basketball_team_event_specialist import FEATURE_NAMES, FEATURE_SCHEMA_VERSION, build_pregame_features

can_execute: bool = False
MAX_TRAINING_CORPUS_AGE_DAYS = 400

TRAIN_TABLES = {
    "NBA": "wow_nba_training_games",
    "WNBA": "wow_wnba_training_games",
}
FEATURE_TABLES = {
    "NBA": "wow_nba_pregame_feature_rows",
    "WNBA": "wow_wnba_pregame_feature_rows",
}


def verify_training_provenance(client: Any, sport: str) -> dict[str, Any]:
    sport = sport.upper().strip()
    table = TRAIN_TABLES[sport]
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        result = (
            client.table(table)
            .select("game_id,source_provider,source_endpoint,source_retrieved_at,source_payload_sha256")
            .eq("settled", True)
            .order("game_id")
            .range(offset, offset + 999)
            .execute()
        )
        batch = result.data or []
        rows.extend(batch)
        if len(batch) < 1000:
            break
        offset += 1000

    if not rows:
        raise RuntimeError(f"{sport}_TRAINING_CORPUS_EMPTY")

    providers: set[str] = set()
    endpoints: set[str] = set()
    bad: list[str] = []
    for row in rows:
        provider = str(row.get("source_provider") or "").strip()
        endpoint = str(row.get("source_endpoint") or "").strip()
        retrieved_at = str(row.get("source_retrieved_at") or "").strip()
        payload_hash = str(row.get("source_payload_sha256") or "").strip().lower()
        if provider:
            providers.add(provider)
        if endpoint:
            endpoints.add(endpoint)
        if (
            not provider
            or not endpoint
            or not retrieved_at
            or len(payload_hash) != 64
            or any(ch not in "0123456789abcdef" for ch in payload_hash)
        ):
            bad.append(str(row.get("game_id") or "UNKNOWN"))
            if len(bad) >= 10:
                break

    if bad:
        raise RuntimeError(
            f"{sport}_TRAINING_PROVENANCE_INCOMPLETE sample_game_ids={','.join(bad)}"
        )

    return {
        "settled_rows_checked": len(rows),
        "source_providers": sorted(providers),
        "source_endpoints": sorted(endpoints),
        "provenance_complete": True,
    }


def evaluate_training_freshness(
    sport: str,
    latest_game_date: str | date,
    *,
    as_of: date | None = None,
    max_age_days: int = MAX_TRAINING_CORPUS_AGE_DAYS,
) -> dict[str, Any]:
    """Require basketball training evidence to include a recent season.

    Four hundred days intentionally spans one complete annual league cycle plus
    offseason. A corpus older than that is useful research history but cannot be
    treated as current V17 certification evidence for a 2026 specialist.
    """
    normalized = sport.upper().strip()
    if normalized not in TRAIN_TABLES:
        raise ValueError(f"unsupported sport {normalized}")
    if max_age_days <= 0:
        raise ValueError("max_age_days must be positive")
    latest = latest_game_date if isinstance(latest_game_date, date) else date.fromisoformat(str(latest_game_date)[:10])
    cutoff_date = as_of or datetime.now(timezone.utc).date()
    age_days = (cutoff_date - latest).days
    if age_days < 0:
        raise RuntimeError(f"{normalized}_TRAINING_CORPUS_FUTURE_DATED latest={latest.isoformat()}")
    result = {
        "sport": normalized,
        "latest_game_date": latest.isoformat(),
        "as_of": cutoff_date.isoformat(),
        "age_days": age_days,
        "max_age_days": int(max_age_days),
        "freshness_status": "PASS" if age_days <= int(max_age_days) else "STALE",
        "can_execute": False,
    }
    if age_days > int(max_age_days):
        raise RuntimeError(
            f"{normalized}_TRAINING_CORPUS_STALE latest={latest.isoformat()} "
            f"age_days={age_days} max_age_days={int(max_age_days)}"
        )
    return result


def verify_training_freshness(
    client: Any,
    sport: str,
    *,
    as_of: date | None = None,
    max_age_days: int = MAX_TRAINING_CORPUS_AGE_DAYS,
) -> dict[str, Any]:
    normalized = sport.upper().strip()
    table = TRAIN_TABLES[normalized]
    result = (
        client.table(table)
        .select("game_date")
        .eq("settled", True)
        .order("game_date", desc=True)
        .limit(1)
        .execute()
    )
    rows = list(result.data or [])
    if not rows or not rows[0].get("game_date"):
        raise RuntimeError(f"{normalized}_TRAINING_CORPUS_EMPTY")
    return evaluate_training_freshness(
        normalized,
        rows[0]["game_date"],
        as_of=as_of,
        max_age_days=max_age_days,
    )


def persist_feature_replay(client: Any, sport: str) -> dict[str, Any]:
    sport = sport.upper().strip()
    games = load_games(client, sport)
    features = build_pregame_features(games, sport)
    table = FEATURE_TABLES[sport]
    payloads: list[dict[str, Any]] = []

    for row in features:
        values = {name: float(value) for name, value in zip(FEATURE_NAMES, row.values)}
        feature_payload = {
            "sport": sport,
            "game_id": row.game_id,
            "game_date": row.game_date.isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": row.home_games_prior,
            "away_games_prior": row.away_games_prior,
            "features": values,
        }
        canonical = json.dumps(feature_payload, sort_keys=True, separators=(",", ":"))
        payloads.append({
            "game_id": row.game_id,
            "as_of": datetime.combine(row.game_date, time.min, tzinfo=timezone.utc).isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": row.home_games_prior,
            "away_games_prior": row.away_games_prior,
            "home_win_rate_prior": values["home_win_rate_prior"],
            "away_win_rate_prior": values["away_win_rate_prior"],
            "home_point_diff_prior": values["home_point_diff_prior"],
            "away_point_diff_prior": values["away_point_diff_prior"],
            "home_rest_days": int(values["home_rest_days_capped"]),
            "away_rest_days": int(values["away_rest_days_capped"]),
            "home_back_to_back": bool(values["home_back_to_back"]),
            "away_back_to_back": bool(values["away_back_to_back"]),
            "feature_payload": feature_payload,
            "feature_payload_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        })

    seen: set[str] = set()
    duplicates: list[str] = []
    for payload in payloads:
        gid = str(payload["game_id"])
        if gid in seen:
            duplicates.append(gid)
            if len(duplicates) >= 10:
                break
        seen.add(gid)
    if duplicates:
        raise RuntimeError(
            f"{sport}_FEATURE_REPLAY_DUPLICATE_GAME_IDS sample={','.join(duplicates)}"
        )

    for offset in range(0, len(payloads), 250):
        client.table(table).upsert(payloads[offset:offset + 250], on_conflict="game_id").execute()

    return {
        "sport": sport,
        "settled_game_rows": len(games),
        "persisted_feature_rows": len(payloads),
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
    }


def _persist_candidate_binding(
    client: Any,
    fit: Mapping[str, Any],
) -> dict[str, Any]:
    """Persist the candidate's expected ordered-corpus identity after a fit.

    NBA-only: it is the only lane with a candidate-bound certification replay.
    A failure here is durable evidence rather than a fit failure — the candidate
    simply stays unbound, which the certification bridge already fails closed on.
    """
    if str(fit.get("sport") or "").upper() != "NBA":
        return {
            "status": "HOLD",
            "code": "CANDIDATE_BINDING_SPORT_UNSUPPORTED",
            "persisted": False,
            "can_execute": False,
        }
    from v17.nba_candidate_binding_producer import persist_candidate_corpus_binding

    try:
        return persist_candidate_corpus_binding(
            client,
            str(fit.get("model_artifact_version") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - keep typed evidence, never fail the fit
        return {
            "status": "HOLD",
            "code": "CANDIDATE_BINDING_PRODUCER_EXCEPTION",
            "error_type": type(exc).__name__,
            "persisted": False,
            "can_execute": False,
        }


def _run_candidate_bound_replay(
    client: Any,
    fit: Mapping[str, Any],
) -> dict[str, Any]:
    """Replay the exact just-trained NBA candidate; never fall back to incumbent."""
    sport = str(fit.get("sport") or "").upper().strip()
    if sport != "NBA":
        return {
            "status": "NOT_APPLICABLE",
            "candidate_scoped_replay": False,
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }
    version = str(fit.get("model_artifact_version") or "").strip()
    if not version:
        return {
            "status": "HOLD",
            "code": "CANDIDATE_BINDING_MODEL_VERSION_MISSING",
            "blockers": ["CANDIDATE_BINDING_MODEL_VERSION_MISSING"],
            "candidate_scoped_replay": True,
            "replay_scope": "CANDIDATE_BOUND",
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }

    try:
        from v17.nba_candidate_binding_producer import build_candidate_binding_payload
        from v17.nba_team_event_certification_replay import (
            candidate_binding_complete,
            run_nba_team_event_certification_replay,
        )

        binding_receipt = build_candidate_binding_payload(client, version)
    except Exception as exc:  # noqa: BLE001 - preserve a typed binding failure
        native_code = str(getattr(exc, "code", "") or "").strip()
        return {
            "status": "HOLD",
            "code": native_code or "CANDIDATE_BINDING_READ_FAILED",
            "error_type": type(exc).__name__,
            "candidate_scoped_replay": True,
            "replay_scope": "CANDIDATE_BOUND",
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }

    # ``candidate`` is the nested route/artifact/evidence form the certification
    # runner reads. Replay takes ``binding``, the flat form of the same identity.
    candidate = binding_receipt.get("candidate") if isinstance(binding_receipt, Mapping) else None
    binding = binding_receipt.get("binding") if isinstance(binding_receipt, Mapping) else None
    if (
        not isinstance(binding_receipt, Mapping)
        or binding_receipt.get("bindings_complete") is not True
        or not isinstance(candidate, Mapping)
        or not candidate_binding_complete(binding)
    ):
        blockers = list(
            binding_receipt.get("blockers") or []
            if isinstance(binding_receipt, Mapping)
            else []
        )
        return {
            "status": "HOLD",
            "code": (
                str(binding_receipt.get("code") or "CANDIDATE_BINDING_INCOMPLETE")
                if isinstance(binding_receipt, Mapping)
                else "CANDIDATE_BINDING_INCOMPLETE"
            ),
            "blockers": blockers or ["CANDIDATE_BINDING_INCOMPLETE"],
            "candidate_binding_complete": False,
            "candidate_binding_receipt": dict(binding_receipt) if isinstance(binding_receipt, Mapping) else None,
            "candidate_scoped_replay": True,
            "replay_scope": "CANDIDATE_BOUND",
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }

    binding = dict(binding)
    # The producer's execution guard belongs to the binding receipt, not the
    # candidate identity, which holds only immutable artifact/calibrator/corpus
    # fields.
    if binding_receipt.get("can_execute") is not False:
        return {
            "status": "HOLD",
            "code": "CANDIDATE_BINDING_EXECUTION_FLAG_INVALID",
            "blockers": ["CANDIDATE_BINDING_EXECUTION_FLAG_INVALID"],
            "candidate_binding_complete": False,
            "candidate_scoped_replay": True,
            "replay_scope": "CANDIDATE_BOUND",
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }

    try:
        replay = run_nba_team_event_certification_replay(
            client,
            candidate_binding=binding,
        )
    except Exception as exc:  # noqa: BLE001 - no incumbent fallback on replay failure
        native_code = str(getattr(exc, "code", "") or "").strip()
        return {
            "status": "HOLD",
            "code": native_code or "CANDIDATE_BOUND_REPLAY_FAILED",
            "error_type": type(exc).__name__,
            "candidate_binding_complete": True,
            "candidate_scoped_replay": True,
            "replay_scope": "CANDIDATE_BOUND",
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }
    if not isinstance(replay, Mapping):
        return {
            "status": "HOLD",
            "code": "CANDIDATE_BOUND_REPLAY_OUTPUT_INVALID",
            "blockers": ["CANDIDATE_BOUND_REPLAY_OUTPUT_INVALID"],
            "candidate_binding_complete": True,
            "candidate_scoped_replay": True,
            "replay_scope": "CANDIDATE_BOUND",
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }

    result = dict(replay)
    identity_pairs = (
        ("model_artifact_id", "model_artifact_id"),
        ("model_artifact_version", "model_artifact_version"),
        ("artifact_checksum", "artifact_checksum"),
        ("calibrator_id", "calibrator_id"),
        ("calibrator_version", "calibrator_version"),
        ("calibrator_digest", "calibrator_digest"),
        ("feature_schema_version", "feature_schema_version"),
        ("dataset_hash", "training_dataset_hash"),
        ("code_hash", "training_code_sha"),
        ("ordered_corpus_manifest_sha256", "ordered_corpus_manifest_sha256"),
    )
    mismatches = [
        expected_key
        for expected_key, observed_key in identity_pairs
        if result.get(observed_key) is not None
        and str(result.get(observed_key)) != str(binding.get(expected_key))
    ]
    if result.get("status") == "PASS":
        if (
            result.get("candidate_scoped_replay") is not True
            or result.get("replay_scope") != "CANDIDATE_BOUND"
        ):
            mismatches.append("candidate_replay_scope")
        for expected_key, observed_key in identity_pairs:
            if result.get(observed_key) is None:
                mismatches.append(expected_key)
    if mismatches:
        blockers = list(result.get("blockers") or [])
        blockers.append("CANDIDATE_BOUND_REPLAY_IDENTITY_MISMATCH")
        result.update(
            {
                "status": "HOLD",
                "code": "CANDIDATE_BOUND_REPLAY_IDENTITY_MISMATCH",
                "blockers": list(dict.fromkeys(blockers)),
                "identity_mismatch_fields": sorted(set(mismatches)),
            }
        )

    result.update(
        {
            "candidate_binding_complete": True,
            "candidate_binding_identity": {
                key: binding.get(key)
                for key in (
                    "model_artifact_id", "model_artifact_version", "artifact_checksum",
                    "calibrator_id", "calibrator_version", "calibrator_digest",
                    "feature_schema_version", "dataset_hash", "code_hash",
                    "ordered_corpus_manifest_sha256",
                )
            },
            "candidate_scoped_replay": True,
            "replay_scope": "CANDIDATE_BOUND",
            "incumbent_registry_consulted": False,
            "can_execute": False,
        }
    )
    return result


def run_training_replay(sport: str, client: Any | None = None) -> dict[str, Any]:
    sport = sport.upper().strip()
    if sport not in TRAIN_TABLES:
        raise ValueError(f"unsupported sport {sport}")
    client = client or _client()
    provenance = verify_training_provenance(client, sport)
    freshness = verify_training_freshness(client, sport)
    feature_replay = persist_feature_replay(client, sport)
    fit = fit_and_persist(
        sport,
        client=client,
        provenance_complete=bool(provenance.get("provenance_complete")),
    )
    fit["provenance_preflight"] = provenance
    fit["freshness_preflight"] = freshness
    fit["feature_replay"] = feature_replay
    # Bind the candidate's expected corpus fingerprint from the rows just
    # persisted, so certification replay can compare like with like.
    fit["candidate_corpus_binding"] = _persist_candidate_binding(client, fit)
    fit["candidate_certification_replay"] = _run_candidate_bound_replay(client, fit)
    fit["promotion_attempted"] = False
    fit["can_execute"] = False
    return fit
