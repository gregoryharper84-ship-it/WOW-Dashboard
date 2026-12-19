"""Build a bounded offline-refit export from independently reviewed ledger evidence.

Internal experiment-worker API only. No route, source acquisition, DB write,
fitting, scheduling or promotion. Manifest hashes bind bytes, not authority:
both independent-review and source-rights verifiers are mandatory injected
adapters owned by the existing trusted evidence/review path. A caller-supplied
status string or digest alone can never authorize export.

The source-rights adapter MUST read the existing wow_nre_source_rights registry
and fail closed on PENDING_INDEPENDENT_REVIEW, unresolved upstream rights,
non-permitted training/storage, or absent source-key coverage. The identity
review adapter MUST verify official event clock, canonical player and period
receipts. No implementation of either adapter is created here.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from v17.experiments.mtce_offline_refit import (
    MAX_BYTES, MAX_ROWS, SHA256, _digest, _instant, _json, _unique_object,
)
from v17.learning_capture_guard import capture_eligibility

FIELDS = {
    "wow_intelligence_challenger_proposals": (
        "proposal_id,proposal_type,target_key,authority,can_execute,"
        "automatic_promotion,automatic_certification,probability_publishable,"
        "shadow_required,requested_lifecycle_state,created_at"
    ),
    "wow_intelligence_observations": (
        "observation_id,source_prediction_kind,source_prediction_id,sport,league,"
        "market_family,stat_type,direction,model_family,model_artifact_version,"
        "calibration_version,probability,probability_source,calibrated_lower_bound,"
        "official_result,outcome_target,settlement_source,settlement_timestamp,"
        "authority,can_execute,created_at"
    ),
    "wow_predictions": (
        "prediction_id,event_id,event_start_time,model_timestamp,created_at,player,"
        "sport,market_type,market_family,stat_type,line,direction,locked_at,"
        "source_snapshot_id,model_family,model_artifact_version,model_artifact_checksum,"
        "calibration_version,calibration_method,calibration_fit_end,calibrated_probability,"
        "calibrated_probability_lower_bound,probability_publishable,feature_snapshot_hash,"
        "evidence_source_kind,controlling_specialist"
    ),
    "wow_outcomes": (
        "outcome_id,prediction_id,official_result,actual_stat,hit,push,void,"
        "settlement_source,settlement_timestamp,created_at"
    ),
    "wow_prop_evidence_snapshots": (
        "source_snapshot_id,captured_at,event_id,event_start_time,sport,player,"
        "stat_type,line,source_timestamps,evidence_version,detailed_evidence_fingerprint,"
        "can_execute"
    ),
}


class ExportBlocked(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _require(ok: bool, code: str) -> None:
    if not ok:
        raise ExportBlocked(code)


def _uuid(value: Any) -> str:
    _require(isinstance(value, str), "EXPORT_ID_INVALID")
    try:
        canonical = str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ExportBlocked("EXPORT_ID_INVALID") from exc
    _require(canonical == value, "EXPORT_ID_INVALID")
    return canonical


def _sha(value: Any) -> str:
    _require(isinstance(value, str) and SHA256.fullmatch(value) is not None,
             "EXPORT_DIGEST_INVALID")
    return value


def _key(row: Mapping[str, Any]) -> str:
    return "|".join((
        row["source_prediction_kind"], row["sport"] or "UNKNOWN_SPORT",
        row["league"] or "UNKNOWN_LEAGUE", row["market_family"] or "UNKNOWN_MARKET",
        row["stat_type"] or "UNKNOWN_STAT", row["model_family"] or "UNKNOWN_MODEL",
        row["model_artifact_version"] or "UNKNOWN_ARTIFACT",
        row["calibration_version"] or "NO_CALIBRATOR",
        row["direction"] or "UNKNOWN_DIRECTION",
    ))


def _fetch(db: Any, table: str, column: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    wanted = sorted(set(_uuid(value) for value in ids))
    for offset in range(0, len(wanted), 100):
        batch = wanted[offset:offset + 100]
        try:
            rows = db.table(table).select(FIELDS[table]).in_(column, batch).execute().data
        except Exception as exc:
            raise ExportBlocked("EXPORT_LEDGER_READ_FAILED") from exc
        _require(isinstance(rows, list) and len(rows) == len(batch),
                 "EXPORT_LEDGER_MISSING_OR_AMBIGUOUS")
        for row in rows:
            _require(isinstance(row, dict) and row.get(column) in batch
                     and row[column] not in out, "EXPORT_LEDGER_MISSING_OR_AMBIGUOUS")
            _require(set(row) == set(FIELDS[table].split(",")), "EXPORT_LEDGER_SHAPE_INVALID")
            out[row[column]] = row
    _require(set(out) == set(wanted), "EXPORT_LEDGER_MISSING_OR_AMBIGUOUS")
    return out


def _same_number(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool) or left is None or right is None:
        return False
    try:
        return Decimal(str(left)).is_finite() and Decimal(str(right)).is_finite() and Decimal(str(left)) == Decimal(str(right))
    except Exception:
        return False


def _line(value: Any) -> str:
    try:
        number = Decimal(str(value))
    except Exception as exc:
        raise ExportBlocked("EXPORT_LINE_INVALID") from exc
    _require(number.is_finite(), "EXPORT_LINE_INVALID")
    return format(number.normalize(), "f") if number else "0"


def _matches(row: Mapping[str, Any], declared: Any) -> None:
    _require(_digest(_json(dict(row))) == _sha(declared),
             "EXPORT_REVIEWED_LEDGER_DIGEST_MISMATCH")


def _feature_available_at(snapshot: Mapping[str, Any], model_at: Any) -> tuple[Any, set[str]]:
    source_times = snapshot.get("source_timestamps")
    _require(isinstance(source_times, dict) and bool(source_times),
             "EXPORT_SOURCE_TIMESTAMPS_MISSING")
    parsed = []
    keys = set()
    for key, value in source_times.items():
        _require(isinstance(key, str) and bool(key.strip()),
                 "EXPORT_SOURCE_TIMESTAMP_KEY_INVALID")
        parsed.append(_instant(value))
        keys.add(key)
    captured = _instant(snapshot.get("captured_at"))
    available = max([captured, *parsed])
    _require(available <= model_at, "EXPORT_FEATURE_NOT_ASOF")
    return available, keys


def _verify_review_pin(
    manifest_bytes: bytes,
    expected_sha256: str,
    manifest: Mapping[str, Any],
    verify_review_pin: Callable[..., Mapping[str, Any]] | None,
) -> None:
    _require(callable(verify_review_pin), "EXPORT_TRUSTED_REVIEW_ADAPTER_REQUIRED")
    try:
        review = verify_review_pin(manifest_bytes, expected_sha256, manifest)
    except Exception as exc:
        raise ExportBlocked("EXPORT_INDEPENDENT_REVIEW_UNVERIFIED") from exc
    _require(isinstance(review, Mapping)
             and review.get("status") == "VERIFIED"
             and review.get("manifest_sha256") == expected_sha256
             and review.get("independent_review_receipt_sha256")
                 == manifest.get("independent_review_receipt_sha256")
             and review.get("rights_receipt_sha256") == manifest.get("rights_receipt_sha256")
             and review.get("official_identity_verified") is True
             and review.get("can_execute") is False,
             "EXPORT_INDEPENDENT_REVIEW_UNVERIFIED")


def _verify_source_rights(
    db: Any,
    manifest: Mapping[str, Any],
    source_keys: set[str],
    verify_source_rights: Callable[..., Mapping[str, Any]] | None,
) -> None:
    _require(callable(verify_source_rights), "EXPORT_TRUSTED_REVIEW_ADAPTER_REQUIRED")
    _require(all(isinstance(key, str) and bool(key.strip()) for key in source_keys),
             "EXPORT_SOURCE_RIGHTS_EVIDENCE_MISSING")
    rights_map = manifest.get("source_rights_by_key")
    _require(isinstance(rights_map, dict) and set(rights_map) == source_keys,
             "EXPORT_SOURCE_RIGHTS_EVIDENCE_MISSING")
    for key, record in rights_map.items():
        _require(isinstance(record, dict)
                 and isinstance(record.get("source_id"), str)
                 and bool(record["source_id"].strip()),
                 "EXPORT_SOURCE_RIGHTS_EVIDENCE_MISSING")
        _sha(record.get("rights_id"))
        _sha(record.get("rights_row_sha256"))
    try:
        rights = verify_source_rights(db, rights_map, sorted(source_keys), manifest)
    except Exception as exc:
        raise ExportBlocked("EXPORT_SOURCE_RIGHTS_VERIFICATION_FAILED") from exc
    _require(isinstance(rights, Mapping)
             and rights.get("status") == "VERIFIED"
             and rights.get("source_rights_verified") is True
             and rights.get("source_keys") == sorted(source_keys)
             and rights.get("rights_receipt_sha256") == manifest.get("rights_receipt_sha256")
             and rights.get("can_execute") is False,
             str(rights.get("blocker") or "EXPORT_SOURCE_RIGHTS_PENDING")
             if isinstance(rights, Mapping) else "EXPORT_SOURCE_RIGHTS_PENDING")


def build_reviewed_export(
    db: Any,
    manifest_bytes: bytes,
    expected_manifest_sha256: str,
    *,
    verify_review_pin: Callable[..., Mapping[str, Any]] | None = None,
    verify_source_rights: Callable[..., Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return canonical export bytes or a typed blocker; no fit or write.

    The injected review adapter must authenticate the exact manifest and
    independent official identity/period receipts. The injected rights adapter
    must query wow_nre_source_rights for every source key and reject pending or
    restricted rights. The current repository contains no approved adapter;
    therefore real exports remain blocked until the existing owners supply them.
    """
    try:
        _require(isinstance(manifest_bytes, bytes) and len(manifest_bytes) <= MAX_BYTES
                 and _digest(manifest_bytes) == _sha(expected_manifest_sha256),
                 "EXPORT_MANIFEST_INTEGRITY_INVALID")
        manifest = json.loads(
            manifest_bytes,
            object_pairs_hook=_unique_object,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON")),
        )
        _require(isinstance(manifest, dict)
                 and manifest.get("schema") == "WOW_MTCE_REVIEWED_PROP_EXPORT_V1"
                 and manifest.get("review_status") == "APPROVED_FOR_CANDIDATE_RESEARCH"
                 and manifest.get("can_execute") is False,
                 "EXPORT_SOURCE_REVIEW_REQUIRED")
        _sha(manifest.get("rights_receipt_sha256"))
        _sha(manifest.get("independent_review_receipt_sha256"))
        _require(callable(verify_review_pin) and callable(verify_source_rights),
                 "EXPORT_TRUSTED_REVIEW_ADAPTER_REQUIRED")
        _verify_review_pin(
            manifest_bytes, expected_manifest_sha256, manifest, verify_review_pin
        )
        cutoff = _instant(manifest["export_as_of"])
        proposal_id = _uuid(manifest["proposal_id"])
        entries = manifest["entries"]
        _require(isinstance(entries, list) and 1 <= len(entries) <= MAX_ROWS,
                 "EXPORT_ROW_LIMIT_INVALID")
        observation_ids = [_uuid(entry["observation_id"]) for entry in entries]
        _require(len(set(observation_ids)) == len(observation_ids),
                 "EXPORT_DUPLICATE_OBSERVATION")

        proposal = _fetch(
            db, "wow_intelligence_challenger_proposals", "proposal_id", [proposal_id]
        )[proposal_id]
        _matches(proposal, manifest["proposal_sha256"])
        _require(proposal["proposal_type"] == "RECALIBRATION_CHALLENGER"
                 and proposal["authority"] == "ADVISORY_ONLY"
                 and proposal["requested_lifecycle_state"] == "CANDIDATE"
                 and proposal["shadow_required"] is True
                 and all(proposal[k] is False for k in (
                     "can_execute", "automatic_promotion", "automatic_certification",
                     "probability_publishable",
                 ))
                 and _instant(proposal["created_at"]) <= cutoff,
                 "EXPORT_PROPOSAL_INVALID")

        observations = _fetch(
            db, "wow_intelligence_observations", "observation_id", observation_ids
        )
        prediction_ids = [row["source_prediction_id"] for row in observations.values()]
        _require(len(set(prediction_ids)) == len(observation_ids),
                 "EXPORT_DUPLICATE_PREDICTION")
        predictions = _fetch(db, "wow_predictions", "prediction_id", prediction_ids)
        outcomes = _fetch(db, "wow_outcomes", "prediction_id", prediction_ids)
        snapshots = _fetch(
            db, "wow_prop_evidence_snapshots", "source_snapshot_id",
            [row["source_snapshot_id"] for row in predictions.values()],
        )

        source_keys: set[str] = set()
        for snapshot in snapshots.values():
            times = snapshot.get("source_timestamps")
            _require(isinstance(times, dict) and bool(times),
                     "EXPORT_SOURCE_TIMESTAMPS_MISSING")
            source_keys.update(times.keys())
        _verify_source_rights(db, manifest, source_keys, verify_source_rights)

        rows: list[dict[str, Any]] = []
        theses: set[str] = set()
        versions: set[tuple[str, str]] = set()
        event_clocks: dict[str, Any] = {}
        for entry in sorted(entries, key=lambda item: item["observation_id"]):
            observation = observations[entry["observation_id"]]
            prediction = predictions[observation["source_prediction_id"]]
            settlement = outcomes[prediction["prediction_id"]]
            snapshot = snapshots[prediction["source_snapshot_id"]]

            for row, field in (
                (observation, "observation_row_sha256"),
                (prediction, "prediction_row_sha256"),
                (settlement, "settlement_row_sha256"),
                (snapshot, "snapshot_row_sha256"),
            ):
                _matches(row, entry[field])

            _require(observation["source_prediction_kind"] == "PROP"
                     and observation["authority"] == "ADVISORY_ONLY"
                     and observation["can_execute"] is False
                     and snapshot["can_execute"] is False
                     and _key(observation) == proposal["target_key"]
                     and observation["probability_source"] == "calibrated_probability",
                     "EXPORT_COHORT_MISMATCH")
            _require(all(observation[key] == prediction[key] for key in (
                         "sport", "market_family", "stat_type", "direction",
                         "model_family", "model_artifact_version", "calibration_version",
                     ))
                     and all(snapshot[key] == prediction[key] for key in (
                         "sport", "event_id", "player", "stat_type",
                     ))
                     and _same_number(snapshot["line"], prediction["line"]),
                     "EXPORT_SOURCE_IDENTITY_CONFLICT")

            model_at = _instant(prediction["model_timestamp"])
            available_at, _ = _feature_available_at(snapshot, model_at)
            blocker = capture_eligibility(prediction, settlement, kind="PROP")
            _require(blocker is None, blocker or "EXPORT_CAPTURE_INVALID")

            start = _instant(entry["official_event_start_time"])
            settled = _instant(settlement["settlement_timestamp"])
            _require(start == _instant(prediction["event_start_time"])
                     == _instant(snapshot["event_start_time"])
                     and available_at <= model_at < start < settled <= cutoff
                     and max(_instant(observation["created_at"]),
                             _instant(settlement["created_at"])) <= cutoff
                     and _instant(settlement["created_at"]) >= settled
                     and _instant(observation["settlement_timestamp"]) == settled
                     and (prediction["calibration_fit_end"] is None
                          or _instant(prediction["calibration_fit_end"]) < model_at),
                     "EXPORT_CHRONOLOGY_CONFLICT")

            _require(observation["official_result"] == settlement["official_result"]
                     and observation["settlement_source"] == settlement["settlement_source"]
                     and entry["settlement_source"] == settlement["settlement_source"]
                     and _same_number(observation["probability"],
                                      prediction["calibrated_probability"])
                     and _same_number(observation["calibrated_lower_bound"],
                                      prediction["calibrated_probability_lower_bound"])
                     and type(observation["outcome_target"]) is int
                     and observation["outcome_target"] in (0, 1)
                     and observation["outcome_target"] == int(
                         str(settlement["official_result"]).upper() in {"HIT", "WIN"}
                     ),
                     "EXPORT_SETTLEMENT_CONFLICT")

            _require(entry["official_event_id"] == prediction["event_id"]
                     and entry["period"] == "FULL_GAME"
                     and isinstance(entry["canonical_player_id"], str)
                     and bool(entry["canonical_player_id"].strip())
                     and bool(prediction["controlling_specialist"]),
                     "EXPORT_CONTRACT_IDENTITY_UNVERIFIED")
            for receipt_field in (
                "official_event_start_receipt_sha256",
                "canonical_player_receipt_sha256",
                "period_receipt_sha256",
                "source_snapshot_sha256",
                "settlement_receipt_sha256",
                "calibration_lineage_sha256",
            ):
                _sha(entry.get(receipt_field))

            event_id = entry["official_event_id"]
            _require(event_id not in event_clocks or event_clocks[event_id] == start,
                     "EXPORT_EVENT_CLOCK_CONFLICT")
            event_clocks[event_id] = start

            thesis = _digest(_json([
                prediction["sport"], event_id, entry["canonical_player_id"],
                prediction["stat_type"], entry["period"], _line(prediction["line"]),
                prediction["direction"],
            ]))
            _require(thesis not in theses, "EXPORT_DUPLICATE_CANONICAL_THESIS")
            theses.add(thesis)

            artifact = _sha(prediction["model_artifact_checksum"])
            _require(artifact == _sha(entry["model_artifact_sha256"]),
                     "EXPORT_ARTIFACT_MISMATCH")
            feature = _sha(prediction["feature_snapshot_hash"])
            _require(feature == _sha(entry["feature_snapshot_sha256"]),
                     "EXPORT_FEATURE_MISMATCH")
            _require(entry["calibration_version"] == prediction["calibration_version"]
                     and entry["calibration_method"] == prediction["calibration_method"]
                     and entry["calibration_fit_end"] == prediction["calibration_fit_end"],
                     "EXPORT_CALIBRATOR_LINEAGE_MISMATCH")
            calibrator = _sha(entry["calibrator_sha256"])
            versions.add((artifact, calibrator))

            rows.append({
                "source_prediction_id": prediction["prediction_id"],
                "official_event_id": event_id,
                "canonical_thesis_id": thesis,
                "cohort_key": proposal["target_key"],
                "probability_source": "calibrated_probability",
                "probability": float(observation["probability"]),
                "outcome_target": observation["outcome_target"],
                "model_timestamp": model_at.isoformat(),
                "feature_available_at": available_at.isoformat(),
                "event_start_time": start.isoformat(),
                "official_event_start_time": start.isoformat(),
                "settlement_timestamp": settled.isoformat(),
                "model_artifact_sha256": artifact,
                "calibrator_sha256": calibrator,
                "feature_snapshot_sha256": feature,
                "source_snapshot_sha256": entry["source_snapshot_sha256"],
                "settlement_receipt_sha256": entry["settlement_receipt_sha256"],
                "source_rights_verified": True,
                "can_execute": False,
            })

        _require(len(versions) == 1, "EXPORT_MIXED_ARTIFACTS")
        output = _json({
            "proposal": proposal,
            "rows": rows,
            "export_as_of": cutoff.isoformat(),
            "reviewed_manifest_sha256": expected_manifest_sha256,
            "rights_receipt_sha256": manifest["rights_receipt_sha256"],
            "independent_review_receipt_sha256": manifest["independent_review_receipt_sha256"],
        })
        _require(len(output) <= MAX_BYTES, "EXPORT_ROW_LIMIT_INVALID")
        return {
            "status": "REVIEWED_EXPORT_ASSEMBLED",
            "export_bytes": output,
            "export_sha256": _digest(output),
            "row_n": len(rows),
            "independent_source_attestation": "VERIFIED_EXTERNAL_REVIEW_ADAPTERS",
            "can_execute": False,
            "probability_publishable": False,
        }
    except ExportBlocked as exc:
        return {"status": "BLOCKED", "blocker": exc.code,
                "can_execute": False, "probability_publishable": False}
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        return {"status": "BLOCKED", "blocker": "EXPORT_EVIDENCE_INVALID",
                "can_execute": False, "probability_publishable": False}


__all__ = ["ExportBlocked", "build_reviewed_export", "FIELDS"]
