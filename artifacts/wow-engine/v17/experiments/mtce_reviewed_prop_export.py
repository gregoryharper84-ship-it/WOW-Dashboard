"""Build an exact, bounded offline-refit export from reviewed ledger evidence.

Internal experiment-worker API only. The trusted worker must obtain the expected
manifest digest from the independent evidence owner, not from a request body.
No route, permission grant, source acquisition, DB write or promotion.
A matching digest binds review claims; it does not authenticate the reviewer.
The initial scope is full-game binary scalar props only.
"""
from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from v17.experiments.mtce_offline_refit import (
    MAX_BYTES, MAX_ROWS, SHA256, _digest, _instant, _json, _unique_object,
)
from v17.learning_capture_guard import capture_eligibility
import json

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
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _require(ok, code):
    if not ok:
        raise ExportBlocked(code)


def _uuid(value):
    _require(isinstance(value, str) and str(UUID(value)) == value, "EXPORT_ID_INVALID")
    return value


def _sha(value):
    _require(isinstance(value, str) and SHA256.fullmatch(value), "EXPORT_DIGEST_INVALID")
    return value


def _key(row):
    return "|".join((row["source_prediction_kind"], row["sport"] or "UNKNOWN_SPORT",
        row["league"] or "UNKNOWN_LEAGUE", row["market_family"] or "UNKNOWN_MARKET",
        row["stat_type"] or "UNKNOWN_STAT", row["model_family"] or "UNKNOWN_MODEL",
        row["model_artifact_version"] or "UNKNOWN_ARTIFACT",
        row["calibration_version"] or "NO_CALIBRATOR", row["direction"] or "UNKNOWN_DIRECTION"))


def _fetch(db, table, column, ids):
    # Exact, reviewed identities only. No general ledger scan, no truncation.
    out = {}
    wanted = sorted(set(_uuid(i) for i in ids))
    for offset in range(0, len(wanted), 100):
        batch = wanted[offset:offset+100]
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


def _same_number(a, b):
    return not isinstance(a, bool) and not isinstance(b, bool) and Decimal(str(a)) == Decimal(str(b))


def _line(value):
    d = Decimal(str(value))
    _require(d.is_finite() and not isinstance(value, bool), "EXPORT_LINE_INVALID")
    return format(d.normalize(), "f") if d else "0"


def _matches(row, declared):
    _require(_digest(_json(row)) == _sha(declared), "EXPORT_REVIEWED_LEDGER_DIGEST_MISMATCH")


def build_reviewed_export(db, manifest_bytes, expected_manifest_sha256):
    """Return canonical export bytes or a typed blocker; no fit or write.

    Review manifest binds the exact selected rows, canonical player identities,
    settlement and snapshot projections, actual start clocks and reviewed
    calibrator/rights evidence. The caller must be an authorized internal worker
    with a separately authenticated review pin. This function cannot create one.
    """
    try:
        _require(isinstance(manifest_bytes, bytes) and len(manifest_bytes) <= MAX_BYTES
                 and _digest(manifest_bytes) == _sha(expected_manifest_sha256),
                 "EXPORT_MANIFEST_INTEGRITY_INVALID")
        manifest = json.loads(manifest_bytes, object_pairs_hook=_unique_object)
        _require(manifest["schema"] == "WOW_MTCE_REVIEWED_PROP_EXPORT_V1"
                 and manifest["review_status"] == "APPROVED_FOR_CANDIDATE_RESEARCH"
                 and manifest["can_execute"] is False
                 and manifest["source_rights_status"] == "TRAINING_AND_RETENTION_PERMITTED",
                 "EXPORT_SOURCE_REVIEW_REQUIRED")
        _sha(manifest["rights_receipt_sha256"])
        _sha(manifest["independent_review_receipt_sha256"])
        cutoff = _instant(manifest["export_as_of"])
        pid = _uuid(manifest["proposal_id"])
        entries = manifest["entries"]
        _require(isinstance(entries, list) and 1 <= len(entries) <= MAX_ROWS,
                 "EXPORT_ROW_LIMIT_INVALID")
        ids = [_uuid(e["observation_id"]) for e in entries]
        _require(len(set(ids)) == len(ids), "EXPORT_DUPLICATE_OBSERVATION")
        proposal = _fetch(db, "wow_intelligence_challenger_proposals", "proposal_id", [pid])[pid]
        _matches(proposal, manifest["proposal_sha256"])
        _require(proposal["proposal_type"] == "RECALIBRATION_CHALLENGER"
                 and proposal["authority"] == "ADVISORY_ONLY"
                 and proposal["requested_lifecycle_state"] == "CANDIDATE"
                 and proposal["shadow_required"] is True
                 and all(proposal[k] is False for k in ("can_execute", "automatic_promotion",
                     "automatic_certification", "probability_publishable"))
                 and _instant(proposal["created_at"]) <= cutoff, "EXPORT_PROPOSAL_INVALID")
        observations = _fetch(db, "wow_intelligence_observations", "observation_id", ids)
        pred_ids = [o["source_prediction_id"] for o in observations.values()]
        _require(len(set(pred_ids)) == len(ids), "EXPORT_DUPLICATE_PREDICTION")
        predictions = _fetch(db, "wow_predictions", "prediction_id", pred_ids)
        outcomes = _fetch(db, "wow_outcomes", "prediction_id", pred_ids)
        snapshots = _fetch(db, "wow_prop_evidence_snapshots", "source_snapshot_id",
                           [p["source_snapshot_id"] for p in predictions.values()])
        rows, theses, versions, clocks = [], set(), set(), {}
        for entry in sorted(entries, key=lambda e: e["observation_id"]):
            o = observations[entry["observation_id"]]
            p = predictions[o["source_prediction_id"]]
            result = outcomes[p["prediction_id"]]
            snap = snapshots[p["source_snapshot_id"]]
            for row, field in ((o, "observation_sha256"), (p, "prediction_sha256"),
                               (result, "settlement_sha256"), (snap, "source_snapshot_sha256")):
                _matches(row, entry[field])
            _require(o["source_prediction_kind"] == "PROP"
                     and o["authority"] == "ADVISORY_ONLY" and o["can_execute"] is False
                     and snap["can_execute"] is False and _key(o) == proposal["target_key"]
                     and o["probability_source"] == "calibrated_probability",
                     "EXPORT_COHORT_MISMATCH")
            _require(all(o[k] == p[k] for k in ("sport","market_family","stat_type","direction",
                     "model_family","model_artifact_version","calibration_version"))
                     and all(snap[k] == p[k] for k in ("sport","event_id","player","stat_type"))
                     and _same_number(snap["line"], p["line"]),
                     "EXPORT_SOURCE_IDENTITY_CONFLICT")
            blocker = capture_eligibility(p, result, kind="PROP")
            _require(blocker is None, blocker or "EXPORT_CAPTURE_INVALID")
            start = _instant(entry["official_event_start_time"])
            model = _instant(p["model_timestamp"])
            settled = _instant(result["settlement_timestamp"])
            available = _instant(snap["captured_at"])
            _require(start == _instant(p["event_start_time"]) == _instant(snap["event_start_time"])
                     and available <= model < start < settled <= cutoff
                     and max(_instant(o["created_at"]), _instant(result["created_at"])) <= cutoff
                     and _instant(result["created_at"]) >= settled
                     and _instant(o["settlement_timestamp"]) == settled
                     and (p["calibration_fit_end"] is None or _instant(p["calibration_fit_end"]) < model),
                     "EXPORT_CHRONOLOGY_CONFLICT")
            _require(o["official_result"] == result["official_result"]
                     and o["settlement_source"] == result["settlement_source"]
                     and _same_number(o["probability"], p["calibrated_probability"])
                     and _same_number(o["calibrated_lower_bound"], p["calibrated_probability_lower_bound"])
                     and type(o["outcome_target"]) is int and o["outcome_target"] in (0,1)
                     and o["outcome_target"] == int(str(result["official_result"]).upper() in {"HIT","WIN"}),
                     "EXPORT_SETTLEMENT_CONFLICT")
            _require(entry["official_event_id"] == p["event_id"]
                     and entry["period"] == "FULL_GAME"
                     and isinstance(entry["canonical_player_id"], str)
                     and bool(entry["canonical_player_id"].strip())
                     and bool(p["controlling_specialist"]), "EXPORT_CONTRACT_IDENTITY_UNVERIFIED")
            eid = entry["official_event_id"]
            _require(eid not in clocks or clocks[eid] == start, "EXPORT_EVENT_CLOCK_CONFLICT")
            clocks[eid] = start
            thesis = _digest(_json([p["sport"], eid, entry["canonical_player_id"],
                                    p["stat_type"], entry["period"], _line(p["line"]), p["direction"]]))
            _require(thesis not in theses, "EXPORT_DUPLICATE_CANONICAL_THESIS")
            theses.add(thesis)
            artifact = _sha(p["model_artifact_checksum"])
            _require(artifact == _sha(entry["model_artifact_sha256"]),
                     "EXPORT_ARTIFACT_MISMATCH")
            calibrator = _sha(entry["calibrator_sha256"])
            feature = _sha(p["feature_snapshot_hash"])
            _require(feature == _sha(entry["feature_snapshot_sha256"]), "EXPORT_FEATURE_MISMATCH")
            versions.add((artifact, calibrator))
            rows.append(dict(source_prediction_id=p["prediction_id"], official_event_id=eid,
                 canonical_thesis_id=thesis, cohort_key=proposal["target_key"],
                 probability_source="calibrated_probability", probability=float(o["probability"]),
                 outcome_target=o["outcome_target"], model_timestamp=model.isoformat(),
                 feature_available_at=available.isoformat(), event_start_time=start.isoformat(),
                 official_event_start_time=start.isoformat(), settlement_timestamp=settled.isoformat(),
                 model_artifact_sha256=artifact, calibrator_sha256=calibrator,
                 feature_snapshot_sha256=feature, source_snapshot_sha256=entry["source_snapshot_sha256"],
                 settlement_receipt_sha256=entry["settlement_sha256"],
                 source_rights_verified=True, can_execute=False))
        _require(len(versions) == 1, "EXPORT_MIXED_ARTIFACTS")
        output = _json(dict(proposal=proposal, rows=rows, export_as_of=cutoff.isoformat(),
                            reviewed_manifest_sha256=expected_manifest_sha256))
        _require(len(output) <= MAX_BYTES, "EXPORT_ROW_LIMIT_INVALID")
        return {"status":"REVIEWED_EXPORT_ASSEMBLED", "export_bytes":output,
                "export_sha256":_digest(output), "row_n":len(rows),
                "independent_source_attestation":"EXTERNAL_REVIEW_PIN_REQUIRED",
                "can_execute":False, "probability_publishable":False}
    except ExportBlocked as exc:
        return {"status":"BLOCKED", "blocker":exc.code, "can_execute":False,
                "probability_publishable":False}
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        return {"status":"BLOCKED", "blocker":"EXPORT_EVIDENCE_INVALID", "can_execute":False,
                "probability_publishable":False}
