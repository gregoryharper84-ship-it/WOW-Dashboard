"""Persist and surface the NBA candidate's immutable corpus identity.

The hardened certification bridge refuses any candidate whose binding is
incomplete, and a candidate-scoped replay can only bind when the *expected*
ordered-corpus fingerprint equals the corpus the replay observes. Two fields of
that identity had no producer anywhere in the repository, so every real NBA
candidate resolved to ``CANDIDATE_BINDING_INCOMPLETE`` even after the bridge and
replay defects were fixed:

    ordered_corpus_manifest_sha256   expected ordered-corpus fingerprint
    calibrator_id                    calibrator row the artifact was fit with

This module is that producer. It reads the governed corpus with the replay's own
reader and recomputes the fingerprint with the replay's own function, so an
expectation produced here is reproducible by the replay by construction. It
refuses to write anything it cannot prove and refuses to surface a partial
identity: an incomplete binding is reported as a typed HOLD, never filled in.

Scope limits, deliberately:

* Only writes ``calibrator_id`` and ``ordered_corpus_manifest_sha256``. It does
  not invent a training dataset hash, training-code hash, or training event set.
  Those must be supplied by the exact fitted artifact and are checked against
  the replay corpus before either immutable binding is written.
* No probability, calibration, promotion, ranking or publication behaviour is
  touched. ``can_execute`` stays false.

NBA only, which is the only lane with a candidate-bound certification replay.
"""

from __future__ import annotations

from datetime import date
from hashlib import sha256
import json
from typing import Any, Mapping

from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    TrainingGame,
    build_pregame_features,
)

from basketball_specialist_pipeline import (
    TRAINING_CODE_FILES,
    TRAINING_CODE_HASH_SCOPE,
    TRAINING_DATASET_HASH_SCOPE,
    TRAINING_EVENT_IDS_HASH_SCOPE,
    game_id_set_sha256,
)
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS, NbaFitCorpusError
from v17.nba_team_event_certification_replay import (
    CALIBRATOR_FIELDS,
    CALIBRATOR_TABLE,
    CAN_EXECUTE as REPLAY_CAN_EXECUTE,
    REQUIRED_CANDIDATE_BINDING_KEYS,
    _artifact_from_row,
    candidate_binding_complete,
    load_governed_corpus,
    ordered_corpus_manifest_sha256,
)

CAN_EXECUTE = False
PRODUCER_VERSION = "V17_NBA_CANDIDATE_BINDING_PRODUCER_V1"
SUPPORTED_SPORT = "NBA"
ROUTE_KEY = "NBA.TEAM_EVENT.WINNER"
ROUTE = {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"}

ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
# The two producer-owned columns are appended to the replay's own artifact field
# list so both paths read the same row shape.
ARTIFACT_FIELDS = (
    "artifact_id,sport,model_family,model_artifact_version,feature_schema_version,"
    "artifact_format,artifact_payload,artifact_checksum,training_row_count,train_start_date,"
    "train_end_date,holdout_row_count,holdout_brier,holdout_log_loss,holdout_accuracy,"
    "promoted,active,certified_at,created_at,"
    "calibrator_id,ordered_corpus_manifest_sha256"
)

# Fail closed if the replay ever stops being the authority for these.
assert REPLAY_CAN_EXECUTE is False


def _text(value: Any) -> str:
    return str(value or "").strip()


def _is_sha256(value: Any) -> bool:
    """Same acceptance rule the replay applies to identity digests."""
    token = _text(value).lower()
    return len(token) == 64 and all(char in "0123456789abcdef" for char in token)


def _sha256_sorted(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _rebuild_w3std_feature_rows(
    games: list[dict[str, Any]],
    persisted_features: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Rebuild W3STD features from the exact fit-window games.

    The shared feature table is populated by the all-history maintenance replay.
    Its row timestamp is useful metadata, but its feature values are not the
    values used by the W3STD fit. Recompute with the same builder used by
    fit_and_persist, preserving only the existing as_of metadata.
    """
    metadata_by_id: dict[str, Mapping[str, Any]] = {}
    for row in persisted_features:
        game_id = _text(row.get("game_id"))
        if not game_id:
            raise ValueError("CANDIDATE_CORPUS_FEATURE_ID_MISSING")
        if game_id in metadata_by_id:
            raise ValueError("CANDIDATE_CORPUS_DUPLICATE_FEATURE_IDS")
        metadata_by_id[game_id] = row

    training_games: list[TrainingGame] = []
    for row in games:
        try:
            game_id = _text(row.get("game_id"))
            home_team_id = _text(row.get("home_team_id"))
            away_team_id = _text(row.get("away_team_id"))
            if not game_id or not home_team_id or not away_team_id:
                raise ValueError("missing canonical game identity")
            training_games.append(
                TrainingGame(
                    game_id=game_id,
                    sport=SUPPORTED_SPORT,
                    season=int(row.get("season") or 0),
                    game_date=date.fromisoformat(_text(row.get("game_date"))[:10]),
                    home_team_id=home_team_id,
                    away_team_id=away_team_id,
                    home_score=int(row.get("home_score")),
                    away_score=int(row.get("away_score")),
                    source_provider=_text(row.get("source_provider")).upper()
                    or "SPORTSDATAVERSE_ESPN",
                )
            )
        except (TypeError, ValueError, OverflowError):
            raise ValueError("CANDIDATE_CORPUS_GAME_ROW_INVALID") from None

    generated = build_pregame_features(training_games, SUPPORTED_SPORT)
    rebuilt: list[dict[str, Any]] = []
    for feature in generated:
        metadata = metadata_by_id.get(feature.game_id)
        if metadata is None:
            raise ValueError("CANDIDATE_CORPUS_FEATURE_METADATA_MISSING")
        as_of = _text(metadata.get("as_of"))
        if not as_of or as_of[:10] != feature.game_date.isoformat():
            raise ValueError("CANDIDATE_CORPUS_FEATURE_AS_OF_INVALID")
        if len(feature.values) != len(FEATURE_NAMES):
            raise ValueError("CANDIDATE_CORPUS_FEATURE_SHAPE_INVALID")

        values = {
            name: float(value)
            for name, value in zip(FEATURE_NAMES, feature.values)
        }
        payload = {
            "sport": SUPPORTED_SPORT,
            "game_id": feature.game_id,
            "game_date": feature.game_date.isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": feature.home_games_prior,
            "away_games_prior": feature.away_games_prior,
            "features": values,
        }
        rebuilt.append(
            {
                "game_id": feature.game_id,
                "as_of": as_of,
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "home_games_prior": feature.home_games_prior,
                "away_games_prior": feature.away_games_prior,
                "home_win_rate_prior": values["home_win_rate_prior"],
                "away_win_rate_prior": values["away_win_rate_prior"],
                "home_point_diff_prior": values["home_point_diff_prior"],
                "away_point_diff_prior": values["away_point_diff_prior"],
                "home_rest_days": int(values["home_rest_days_capped"]),
                "away_rest_days": int(values["away_rest_days_capped"]),
                "home_back_to_back": bool(values["home_back_to_back"]),
                "away_back_to_back": bool(values["away_back_to_back"]),
                "feature_payload": payload,
                "feature_payload_sha256": _sha256_sorted(payload),
            }
        )
    return rebuilt


def _training_code_manifest_matches(payload: Mapping[str, Any]) -> bool:
    manifest = payload.get("training_code_manifest")
    if not isinstance(manifest, list) or len(manifest) != len(TRAINING_CODE_FILES):
        return False
    normalized: list[dict[str, str]] = []
    for item in manifest:
        if not isinstance(item, Mapping):
            return False
        path = _text(item.get("path"))
        digest = _text(item.get("sha256")).lower()
        if not path or not _is_sha256(digest):
            return False
        normalized.append({"path": path, "sha256": digest})
    if [item["path"] for item in normalized] != list(TRAINING_CODE_FILES):
        return False
    expected = sha256(
        json.dumps(
            {"kind": TRAINING_CODE_HASH_SCOPE, "files": normalized},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return expected == _text(payload.get("training_code_sha")).lower()


def _select(
    db: Any,
    table: str,
    fields: str,
    filters: Mapping[str, Any],
    *,
    order_by: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    query = db.table(table).select(fields)
    for field, value in filters.items():
        query = query.eq(field, value)
    if order_by:
        query = query.order(order_by, desc=True)
    if limit is not None:
        query = query.limit(limit)
    result = query.execute()
    rows = getattr(result, "data", None)
    if not isinstance(rows, list):
        raise ValueError("NBA_CANDIDATE_BINDING_RESPONSE_INVALID:" + table)
    if any(not isinstance(row, Mapping) for row in rows):
        raise ValueError("NBA_CANDIDATE_BINDING_ROW_INVALID:" + table)
    return [dict(row) for row in rows]


def calibrator_digest(calibrator_row: Mapping[str, Any]) -> str:
    """Content digest of a calibrator row — identical to the replay's own rule.

    The replay compares the candidate's expected ``calibrator_digest`` against
    the digest it computes from this same row, so the producer must hash exactly
    the same field set.
    """
    return _sha256_sorted(
        {
            key: calibrator_row.get(key)
            for key in (
                "calibrator_id",
                "sport",
                "calibrator_version",
                "model_artifact_version",
                "calibration_method",
                "coefficients",
                "calibration_row_count",
                "brier",
                "log_loss",
                "ece",
                "calibration_bias",
            )
        }
    )


def _corpus_blockers(
    games: list[dict[str, Any]],
    features: list[dict[str, Any]],
) -> list[str]:
    """Refuse any corpus the replay could not fingerprint unambiguously."""
    blockers: list[str] = []
    game_ids = [_text(row.get("game_id")) for row in games]
    feature_ids = [_text(row.get("game_id")) for row in features]
    if not game_ids:
        blockers.append("CANDIDATE_CORPUS_EMPTY")
    if not feature_ids:
        blockers.append("CANDIDATE_CORPUS_FEATURES_EMPTY")
    if "" in game_ids or "" in feature_ids:
        blockers.append("CANDIDATE_CORPUS_GAME_ID_MISSING")
    if len(set(game_ids)) != len(game_ids):
        blockers.append("CANDIDATE_CORPUS_DUPLICATE_GAME_IDS")
    if len(set(feature_ids)) != len(feature_ids):
        blockers.append("CANDIDATE_CORPUS_DUPLICATE_FEATURE_IDS")
    if set(feature_ids) - set(game_ids):
        blockers.append("CANDIDATE_CORPUS_FEATURE_WITHOUT_GAME")
    return blockers


def _resolve(
    db: Any,
    model_artifact_version: str,
    sport: str,
) -> dict[str, Any]:
    """Read everything needed to bind, without writing anything."""
    resolved: dict[str, Any] = {
        "blockers": [],
        "artifact_row": None,
        "calibrator_row": None,
        "games": [],
        "features": [],
        "observed_manifest": "",
        "stored_manifest": "",
        "stored_calibrator_id": "",
        "manifest_matches": False,
        "artifact_integrity_valid": False,
        "artifact_provenance_ready": False,
        "artifact_provenance_blockers": [],
        "stored_training_event_ids_sha256": "",
        "observed_training_event_ids_sha256": "",
        "training_corpus_shape_matches": False,
        "training_hash_scopes_match": False,
        "training_code_manifest_matches": False,
    }
    version = _text(model_artifact_version)
    if not version:
        resolved["blockers"].append("CANDIDATE_ARTIFACT_VERSION_MISSING")
        return resolved

    try:
        artifacts = _select(
            db,
            ARTIFACT_TABLE,
            ARTIFACT_FIELDS,
            {"sport": sport, "model_artifact_version": version},
            order_by="created_at",
            limit=1,
        )
    except Exception as exc:  # noqa: BLE001 - unreadable registry fails closed
        resolved["blockers"].append("CANDIDATE_BINDING_SCHEMA_UNAVAILABLE")
        resolved["read_error"] = type(exc).__name__
        return resolved
    if not artifacts:
        resolved["blockers"].append("CANDIDATE_ARTIFACT_NOT_FOUND")
        return resolved
    artifact_row = artifacts[0]
    resolved["artifact_row"] = artifact_row
    # Validate the immutable fitted payload with the replay's own parser before
    # writing one-way corpus/calibrator bindings. Integrity is required here;
    # dataset/code provenance remain separate blockers and are not fabricated.
    _, artifact_blockers, artifact_integrity_valid, artifact_ready = _artifact_from_row(artifact_row)
    resolved["artifact_integrity_valid"] = bool(artifact_integrity_valid)
    resolved["artifact_provenance_ready"] = bool(artifact_ready)
    resolved["artifact_provenance_blockers"] = list(artifact_blockers or [])
    if not artifact_integrity_valid:
        resolved["blockers"].extend(
            artifact_blockers or ["CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"]
        )
        return resolved
    # Integrity proves the payload matches its checksum; it does not prove
    # training-source provenance. Never bind a candidate until the replay's
    # parser confirms that the dataset and training-code commitments are ready.
    if not artifact_ready:
        resolved["blockers"].extend(
            artifact_blockers or ["CANDIDATE_ARTIFACT_PROVENANCE_INCOMPLETE"]
        )
        return resolved
    resolved["stored_manifest"] = _text(
        artifact_row.get("ordered_corpus_manifest_sha256")
    ).lower()
    artifact_payload = artifact_row.get("artifact_payload")
    if not isinstance(artifact_payload, Mapping):
        resolved["blockers"].append("CANDIDATE_ARTIFACT_PAYLOAD_INVALID")
        return resolved
    resolved["stored_training_event_ids_sha256"] = _text(
        artifact_payload.get("training_event_ids_sha256")
    ).lower()
    training_dataset_sha = _text(artifact_payload.get("training_dataset_hash")).lower()
    training_code_sha = _text(artifact_payload.get("training_code_sha")).lower()
    resolved["training_hash_scopes_match"] = bool(
        artifact_payload.get("training_dataset_hash_scope") == TRAINING_DATASET_HASH_SCOPE
        and artifact_payload.get("training_event_ids_hash_scope") == TRAINING_EVENT_IDS_HASH_SCOPE
        and artifact_payload.get("training_code_sha_scope") == TRAINING_CODE_HASH_SCOPE
    )
    resolved["training_code_manifest_matches"] = (
        _training_code_manifest_matches(artifact_payload)
        if _is_sha256(training_code_sha)
        else False
    )
    if not _is_sha256(training_dataset_sha):
        resolved["blockers"].append("CANDIDATE_TRAINING_DATASET_HASH_MISSING_OR_MALFORMED")
    if not _is_sha256(training_code_sha):
        resolved["blockers"].append("CANDIDATE_TRAINING_CODE_HASH_MISSING_OR_MALFORMED")
    if not _is_sha256(resolved["stored_training_event_ids_sha256"]):
        resolved["blockers"].append("CANDIDATE_TRAINING_EVENT_ID_SET_MISSING_OR_MALFORMED")
    if not resolved["training_hash_scopes_match"]:
        resolved["blockers"].append("CANDIDATE_TRAINING_HASH_SCOPE_MISMATCH")
    if _is_sha256(training_code_sha) and not resolved["training_code_manifest_matches"]:
        resolved["blockers"].append("CANDIDATE_TRAINING_CODE_MANIFEST_MISMATCH")
    if resolved["blockers"]:
        return resolved
    resolved["stored_calibrator_id"] = _text(artifact_row.get("calibrator_id"))

    try:
        calibrators = _select(
            db,
            CALIBRATOR_TABLE,
            CALIBRATOR_FIELDS,
            {"sport": sport, "model_artifact_version": version},
            order_by="created_at",
            limit=2,
        )
    except Exception as exc:  # noqa: BLE001 - unreadable registry fails closed
        resolved["blockers"].append("CANDIDATE_BINDING_SCHEMA_UNAVAILABLE")
        resolved["read_error"] = type(exc).__name__
        return resolved
    if not calibrators:
        resolved["blockers"].append("CANDIDATE_CALIBRATOR_NOT_FOUND")
    elif len(calibrators) > 1:
        # Two calibrators for one artifact version cannot both be the identity.
        resolved["blockers"].append("CANDIDATE_CALIBRATOR_AMBIGUOUS")
    else:
        resolved["calibrator_row"] = calibrators[0]

    try:
        # Producer owns the approved-window binding fingerprint. Use the shared
        # #3015 W3STD_2024_2026 regime so provenance/replay observe one corpus.
        games, features = load_governed_corpus(db, fit_regime=NBA_STD_LAST3_SEASONS)
        if NBA_STD_LAST3_SEASONS.tag in version:
            features = _rebuild_w3std_feature_rows(games, features)
    except NbaFitCorpusError as exc:
        resolved["blockers"].append(exc.code)
        resolved["read_error"] = "NbaFitCorpusError"
        resolved["fit_corpus_error"] = str(exc)[:240]
        return resolved
    except ValueError as exc:
        code = str(exc).strip() or "CANDIDATE_CORPUS_UNREADABLE"
        if code.startswith("CANDIDATE_CORPUS_"):
            resolved["blockers"].append(code)
        else:
            resolved["blockers"].append("CANDIDATE_CORPUS_UNREADABLE")
        resolved["read_error"] = "ValueError"
        return resolved
    except Exception as exc:  # noqa: BLE001 - unreadable corpus fails closed
        resolved["blockers"].append("CANDIDATE_CORPUS_UNREADABLE")
        resolved["read_error"] = type(exc).__name__
        return resolved
    resolved["games"] = games
    resolved["features"] = features
    resolved["fit_corpus_regime"] = "W3STD_2024_2026"
    resolved["blockers"].extend(_corpus_blockers(games, features))
    if resolved["blockers"]:
        return resolved

    try:
        observed_event_ids = game_id_set_sha256(
            [row.get("game_id") for row in games],
            sport=sport,
        )
    except Exception as exc:  # noqa: BLE001 - invalid canonical IDs fail closed
        resolved["blockers"].append("CANDIDATE_TRAINING_EVENT_ID_SET_INVALID")
        resolved["read_error"] = type(exc).__name__
        return resolved
    resolved["observed_training_event_ids_sha256"] = observed_event_ids
    if not _is_sha256(resolved["stored_training_event_ids_sha256"]):
        resolved["blockers"].append("CANDIDATE_TRAINING_EVENT_ID_SET_MISSING_OR_MALFORMED")
    elif resolved["stored_training_event_ids_sha256"] != observed_event_ids:
        resolved["blockers"].append("CANDIDATE_TRAINING_EVENT_ID_SET_MISMATCH")

    artifact_payload = artifact_row.get("artifact_payload") or {}
    try:
        stored_game_count = int(artifact_payload.get("training_corpus_row_count") or 0)
        stored_feature_count = int(artifact_payload.get("training_feature_row_count") or 0)
    except (TypeError, ValueError):
        stored_game_count = stored_feature_count = 0
    resolved["training_corpus_shape_matches"] = bool(
        stored_game_count == len(games) and stored_feature_count == len(features)
    )
    if not resolved["training_corpus_shape_matches"]:
        resolved["blockers"].append("CANDIDATE_TRAINING_CORPUS_SHAPE_MISMATCH")
    if resolved["blockers"]:
        return resolved

    observed = ordered_corpus_manifest_sha256(games, features)
    resolved["observed_manifest"] = observed
    resolved["manifest_matches"] = bool(
        resolved["stored_manifest"] and resolved["stored_manifest"] == observed
    )
    if resolved["stored_manifest"] and not _is_sha256(resolved["stored_manifest"]):
        resolved["blockers"].append("ARTIFACT_ORDERED_CORPUS_MANIFEST_MALFORMED")
    elif resolved["stored_manifest"] and not resolved["manifest_matches"]:
        # Immutable conflict: the stored expectation no longer describes this corpus.
        resolved["blockers"].append("CANDIDATE_CORPUS_MANIFEST_IMMUTABLE_CONFLICT")
    stored_calibrator = resolved["stored_calibrator_id"]
    if stored_calibrator and stored_calibrator != _text(
        (resolved["calibrator_row"] or {}).get("calibrator_id")
    ):
        resolved["blockers"].append("CANDIDATE_CALIBRATOR_BINDING_IMMUTABLE_CONFLICT")
    return resolved


def _receipt(
    *,
    status: str,
    code: str | None,
    resolved: Mapping[str, Any],
    **extra: Any,
) -> dict[str, Any]:
    return {
        "producer_version": PRODUCER_VERSION,
        "status": status,
        "code": code,
        "sport": SUPPORTED_SPORT,
        "model_artifact_version": (
            (resolved.get("artifact_row") or {}).get("model_artifact_version")
        ),
        "corpus_rows": len(resolved.get("games") or []),
        "feature_rows": len(resolved.get("features") or []),
        "observed_corpus_manifest_sha256": resolved.get("observed_manifest") or None,
        "persisted_corpus_manifest_sha256": resolved.get("stored_manifest") or None,
        "calibrator_id": (
            (resolved.get("calibrator_row") or {}).get("calibrator_id")
        ),
        "artifact_integrity_valid": bool(resolved.get("artifact_integrity_valid")),
        "artifact_provenance_ready": bool(resolved.get("artifact_provenance_ready")),
        "artifact_provenance_blockers": list(resolved.get("artifact_provenance_blockers") or []),
        "stored_training_event_ids_sha256": resolved.get("stored_training_event_ids_sha256"),
        "observed_training_event_ids_sha256": resolved.get("observed_training_event_ids_sha256"),
        "training_corpus_shape_matches": bool(resolved.get("training_corpus_shape_matches")),
        "training_hash_scopes_match": bool(resolved.get("training_hash_scopes_match")),
        "training_code_manifest_matches": bool(resolved.get("training_code_manifest_matches")),
        "blockers": list(resolved.get("blockers") or []),
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        **extra,
    }


def persist_candidate_corpus_binding(
    db: Any,
    model_artifact_version: str,
    *,
    sport: str = SUPPORTED_SPORT,
) -> dict[str, Any]:
    """Persist the expected corpus fingerprint and calibrator identity once.

    One-way binding: a different value for the same artifact is a governance
    conflict, not an update, and is refused without writing.
    """
    if _text(sport).upper() != SUPPORTED_SPORT:
        return {
            "producer_version": PRODUCER_VERSION,
            "status": "HOLD",
            "code": "CANDIDATE_BINDING_SPORT_UNSUPPORTED",
            "sport": _text(sport).upper(),
            "persisted": False,
            "blockers": ["CANDIDATE_BINDING_SPORT_UNSUPPORTED"],
            "can_execute": False,
        }

    resolved = _resolve(db, model_artifact_version, SUPPORTED_SPORT)
    if resolved["blockers"]:
        return _receipt(
            status="HOLD",
            code=str(resolved["blockers"][0]),
            resolved=resolved,
            persisted=False,
            written=[],
        )

    artifact_row = resolved["artifact_row"] or {}
    calibrator_row = resolved["calibrator_row"] or {}
    artifact_id = _text(artifact_row.get("artifact_id"))
    calibrator_id = _text(calibrator_row.get("calibrator_id"))
    observed = resolved["observed_manifest"]
    stored = resolved["stored_manifest"]

    if not artifact_id:
        return _receipt(
            status="HOLD",
            code="CANDIDATE_ARTIFACT_ID_MISSING",
            resolved=resolved,
            persisted=False,
            written=[],
        )
    if not calibrator_id:
        return _receipt(
            status="HOLD",
            code="CANDIDATE_CALIBRATOR_ID_MISSING",
            resolved=resolved,
            persisted=False,
            written=[],
        )
    if stored and stored != observed:
        return _receipt(
            status="HOLD",
            code="CANDIDATE_CORPUS_MANIFEST_IMMUTABLE_CONFLICT",
            resolved=resolved,
            persisted=False,
            written=[],
        )

    if stored == observed and resolved["stored_calibrator_id"] == calibrator_id:
        return _receipt(
            status="BINDING_ALREADY_PERSISTED",
            code=None,
            resolved=resolved,
            persisted=False,
            written=[],
        )

    values = {
        "ordered_corpus_manifest_sha256": observed,
        "calibrator_id": calibrator_id,
    }
    db.table(ARTIFACT_TABLE).update(values).eq(
        "artifact_id", artifact_id
    ).eq("sport", SUPPORTED_SPORT).execute()

    # Confirm the write landed rather than trusting the transport.
    # Ignore verify blockers / observed-manifest mismatch would falsely claim
    # BINDING_PERSISTED after an ambiguous or failed readback.
    verify = _resolve(db, model_artifact_version, SUPPORTED_SPORT)
    landed = bool(
        not verify.get("blockers")
        and verify.get("stored_manifest") == observed
        and verify.get("observed_manifest") == observed
        and verify.get("stored_calibrator_id") == calibrator_id
    )
    if not landed:
        return _receipt(
            status="HOLD",
            code="CANDIDATE_BINDING_PERSIST_VERIFY_FAILED",
            resolved=resolved,
            persisted=False,
            written=[],
            verify_blockers=list(verify.get("blockers") or []),
        )
    return _receipt(
        status="BINDING_PERSISTED",
        code=None,
        resolved=resolved,
        persisted=True,
        written=sorted(values),
        corpus_manifest_schema_version="NBA_ORDERED_CORPUS_MANIFEST_V1",
    )


def build_candidate_binding_payload(
    db: Any,
    model_artifact_version: str,
    *,
    sport: str = SUPPORTED_SPORT,
) -> dict[str, Any]:
    """Surface the complete candidate identity for the certification runner.

    Returns ``candidate=None`` unless every required identity field is present,
    valid, and reproducible. Never returns a partially bound candidate.
    """
    if _text(sport).upper() != SUPPORTED_SPORT:
        return {
            "producer_version": PRODUCER_VERSION,
            "status": "HOLD",
            "code": "CANDIDATE_BINDING_SPORT_UNSUPPORTED",
            "sport": _text(sport).upper(),
            "candidate": None,
            "binding": {},
            "bindings_complete": False,
            "blockers": ["CANDIDATE_BINDING_SPORT_UNSUPPORTED"],
            "can_execute": False,
        }

    resolved = _resolve(db, model_artifact_version, SUPPORTED_SPORT)
    blockers: list[str] = list(resolved["blockers"])
    artifact_row = resolved["artifact_row"] or {}
    calibrator_row = resolved["calibrator_row"] or {}
    payload = (
        artifact_row.get("artifact_payload")
        if isinstance(artifact_row.get("artifact_payload"), Mapping)
        else {}
    )

    if not blockers:
        if not resolved["stored_manifest"]:
            blockers.append("CANDIDATE_CORPUS_MANIFEST_NOT_PERSISTED")
        elif not resolved["manifest_matches"]:
            blockers.append("CANDIDATE_CORPUS_MANIFEST_MISMATCH")
        if not _text(artifact_row.get("calibrator_id")):
            blockers.append("CANDIDATE_CALIBRATOR_NOT_PERSISTED")

    dataset_hash = _text(
        artifact_row.get("training_dataset_hash")
        or payload.get("training_dataset_hash")
        or payload.get("dataset_hash")
    ).lower()
    code_hash = _text(
        artifact_row.get("training_code_sha")
        or payload.get("training_code_sha")
        or payload.get("code_hash")
    ).lower()

    binding = {
        "model_artifact_id": _text(artifact_row.get("artifact_id")),
        "model_artifact_version": _text(artifact_row.get("model_artifact_version")),
        "artifact_checksum": _text(artifact_row.get("artifact_checksum")).lower(),
        "calibrator_id": _text(calibrator_row.get("calibrator_id")),
        "calibrator_version": _text(calibrator_row.get("calibrator_version")),
        "calibrator_digest": _text(calibrator_digest(calibrator_row)).lower()
        if calibrator_row
        else "",
        "feature_schema_version": _text(artifact_row.get("feature_schema_version")),
        "dataset_hash": dataset_hash,
        "code_hash": code_hash,
        "ordered_corpus_manifest_sha256": _text(
            artifact_row.get("ordered_corpus_manifest_sha256")
        ).lower(),
    }

    for key in REQUIRED_CANDIDATE_BINDING_KEYS:
        if _text(binding.get(key)):
            continue
        if key == "dataset_hash":
            blockers.append("CANDIDATE_DATASET_HASH_MISSING")
        elif key == "code_hash":
            blockers.append("CANDIDATE_CODE_HASH_MISSING")
        else:
            blockers.append("CANDIDATE_BINDING_FIELD_MISSING_" + key.upper())
    for key in (
        "artifact_checksum",
        "calibrator_digest",
        "dataset_hash",
        "code_hash",
        "ordered_corpus_manifest_sha256",
    ):
        value = _text(binding.get(key))
        if value and not _is_sha256(value):
            blockers.append("CANDIDATE_BINDING_DIGEST_MALFORMED_" + key.upper())

    seen: set[str] = set()
    unique_blockers = [code for code in blockers if not (code in seen or seen.add(code))]

    candidate: dict[str, Any] | None = None
    if not unique_blockers:
        candidate = {
            "route": dict(ROUTE),
            "route_key": ROUTE_KEY,
            "artifact": {
                "artifact_id": binding["model_artifact_id"],
                "model_artifact_id": binding["model_artifact_id"],
                "model_artifact_version": binding["model_artifact_version"],
                "artifact_sha256": binding["artifact_checksum"],
                "artifact_checksum": binding["artifact_checksum"],
                "calibrator_id": binding["calibrator_id"],
                "calibrator_version": binding["calibrator_version"],
                "calibrator_digest": binding["calibrator_digest"],
                "feature_schema_version": binding["feature_schema_version"],
                "dataset_hash": binding["dataset_hash"],
                "code_hash": binding["code_hash"],
                "ordered_corpus_manifest_sha256": binding[
                    "ordered_corpus_manifest_sha256"
                ],
            },
            "evidence": {
                "model_artifact_version": binding["model_artifact_version"],
                "calibrator_version": binding["calibrator_version"],
                "calibrator_id": binding["calibrator_id"],
                "ordered_corpus_manifest_sha256": binding[
                    "ordered_corpus_manifest_sha256"
                ],
            },
        }
        # Postcondition: the bridge must extract exactly what we surfaced.
        from v17.mtce_native_certification_bridge import extract_candidate_binding

        if extract_candidate_binding(candidate) != binding:
            unique_blockers.append("CANDIDATE_BINDING_SURFACE_MISMATCH")
            candidate = None

    complete = bool(candidate is not None and candidate_binding_complete(binding))
    if candidate is not None and not complete:
        unique_blockers.append("CANDIDATE_BINDING_INCOMPLETE")
        candidate = None

    return {
        "producer_version": PRODUCER_VERSION,
        "status": "BINDING_COMPLETE" if complete else "HOLD",
        "code": None if complete else str(unique_blockers[0]),
        "sport": SUPPORTED_SPORT,
        "model_artifact_version": binding["model_artifact_version"] or None,
        "route_key": ROUTE_KEY,
        "candidate": candidate,
        "binding": binding,
        "bindings_complete": complete,
        "blockers": unique_blockers,
        "corpus_rows": len(resolved.get("games") or []),
        "feature_rows": len(resolved.get("features") or []),
        "observed_corpus_manifest_sha256": resolved.get("observed_manifest") or None,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def main(argv: list[str] | None = None) -> int:
    """Bind and/or emit the candidate JSON the certification runner consumes."""
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="WOW V17 NBA candidate binding producer"
    )
    parser.add_argument("--model-artifact-version", required=True)
    parser.add_argument(
        "--bind",
        action="store_true",
        help="persist the corpus fingerprint and calibrator id before surfacing",
    )
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    from basketball_specialist_pipeline import _client

    db = _client()
    document: dict[str, Any] = {
        "producer_version": PRODUCER_VERSION,
        "model_artifact_version": args.model_artifact_version,
        "persist": None,
        "surface": build_candidate_binding_payload(
            db, args.model_artifact_version
        ),
    }
    if args.bind:
        document["persist"] = persist_candidate_corpus_binding(
            db, args.model_artifact_version
        )
        document["surface"] = build_candidate_binding_payload(
            db, args.model_artifact_version
        )
    text = json.dumps(document, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if document["surface"].get("bindings_complete") else 2


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ARTIFACT_FIELDS",
    "ARTIFACT_TABLE",
    "CAN_EXECUTE",
    "PRODUCER_VERSION",
    "ROUTE_KEY",
    "SUPPORTED_SPORT",
    "build_candidate_binding_payload",
    "calibrator_digest",
    "persist_candidate_corpus_binding",
]
