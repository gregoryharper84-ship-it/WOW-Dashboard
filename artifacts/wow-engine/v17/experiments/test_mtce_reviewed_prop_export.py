"""Synthetic exporter contract tests; verifier callbacks are mocks, not real attestations."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from v17.experiments.mtce_reviewed_prop_export import build_reviewed_export, FIELDS, _key
from v17.experiments.mtce_offline_refit import _digest, _json, run_experiment


def uid(n):
    return str(UUID(int=n))


class DB:
    def __init__(self, tables):
        self.tables = tables
        self.reads = 0

    def table(self, table):
        self.name = table
        return self

    def select(self, fields):
        self.fields = fields.split(",")
        return self

    def in_(self, key, values):
        self.key, self.values = key, values
        return self

    def execute(self):
        self.reads += 1
        self.data = [{k: row.get(k) for k in self.fields}
                     for row in self.tables[self.name] if row[self.key] in self.values]
        return self


def fixture(n=100):
    digest = "a" * 64
    receipt = "b" * 64
    rights_row = "c" * 64
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stamp = lambda value: value.isoformat()
    tables = {key: [] for key in FIELDS}
    entries = []
    for i in range(n):
        event_start = start + timedelta(days=i)
        model_at = event_start - timedelta(hours=1)
        capture_at = event_start - timedelta(hours=2)
        settled_at = event_start + timedelta(hours=3)
        prediction_id, observation_id, snapshot_id = uid(i + 100), uid(i + 10000), uid(i + 20000)
        result = "HIT" if i % 2 else "MISS"
        prediction = dict(
            prediction_id=prediction_id, event_id=str(i), event_start_time=stamp(event_start),
            model_timestamp=stamp(model_at), created_at=stamp(model_at), player="Fixture",
            sport="MLB", market_type="PLAYER_PROP", market_family="PROP_DISCRETE_PMF",
            stat_type="PITCHER_STRIKEOUTS", line=5.5, direction="LESS",
            locked_at=stamp(model_at), source_snapshot_id=snapshot_id, model_family="TEST",
            model_artifact_version="V1", model_artifact_checksum=digest,
            calibration_version="C1", calibration_method="PHASE_A_SHRINKAGE",
            calibration_fit_end=None, calibrated_probability=.65,
            calibrated_probability_lower_bound=.5, probability_publishable=True,
            feature_snapshot_hash=digest, evidence_source_kind="FIXTURE",
            controlling_specialist="TEST",
        )
        observation = dict(
            observation_id=observation_id, source_prediction_kind="PROP",
            source_prediction_id=prediction_id, sport=prediction["sport"], league=None,
            market_family=prediction["market_family"], stat_type=prediction["stat_type"],
            direction=prediction["direction"], model_family=prediction["model_family"],
            model_artifact_version="V1", calibration_version="C1", probability=.65,
            probability_source="calibrated_probability", calibrated_lower_bound=.5,
            official_result=result, outcome_target=i % 2, settlement_source="FIXTURE",
            settlement_timestamp=stamp(settled_at), authority="ADVISORY_ONLY",
            can_execute=False, created_at=stamp(settled_at),
        )
        settlement = dict(
            outcome_id=uid(i + 30000), prediction_id=prediction_id,
            official_result=result, actual_stat=5 if i % 2 else 6,
            hit=bool(i % 2), push=False, void=False, settlement_source="FIXTURE",
            settlement_timestamp=stamp(settled_at), created_at=stamp(settled_at),
        )
        snapshot = dict(
            source_snapshot_id=snapshot_id, captured_at=stamp(capture_at),
            event_id=str(i), event_start_time=stamp(event_start), sport="MLB",
            player="Fixture", stat_type=prediction["stat_type"], line=5.5,
            source_timestamps={"FIXTURE": stamp(capture_at)}, evidence_version="V1",
            detailed_evidence_fingerprint=None, can_execute=False,
        )
        for table, row in (
            ("wow_predictions", prediction),
            ("wow_intelligence_observations", observation),
            ("wow_outcomes", settlement),
            ("wow_prop_evidence_snapshots", snapshot),
        ):
            assert set(row) == set(FIELDS[table].split(","))
            tables[table].append(row)
        entries.append(dict(
            observation_id=observation_id,
            observation_row_sha256=_digest(_json(observation)),
            prediction_row_sha256=_digest(_json(prediction)),
            settlement_row_sha256=_digest(_json(settlement)),
            snapshot_row_sha256=_digest(_json(snapshot)),
            official_event_id=str(i), official_event_start_time=stamp(event_start),
            official_event_start_receipt_sha256=receipt,
            canonical_player_id="fixture:1", canonical_player_receipt_sha256=receipt,
            period="FULL_GAME", period_receipt_sha256=receipt,
            source_snapshot_sha256=receipt, settlement_receipt_sha256=receipt,
            settlement_source="FIXTURE", calibration_lineage_sha256=receipt,
            model_artifact_sha256=digest, feature_snapshot_sha256=digest,
            calibration_version="C1", calibration_method="PHASE_A_SHRINKAGE",
            calibration_fit_end=None, calibrator_sha256=digest,
        ))
    proposal = dict(
        proposal_id=uid(1), proposal_type="RECALIBRATION_CHALLENGER",
        target_key=_key(tables["wow_intelligence_observations"][0]),
        authority="ADVISORY_ONLY", can_execute=False, automatic_promotion=False,
        automatic_certification=False, probability_publishable=False,
        shadow_required=True, requested_lifecycle_state="CANDIDATE",
        created_at=stamp(start + timedelta(days=n)),
    )
    tables["wow_intelligence_challenger_proposals"].append(proposal)
    manifest = dict(
        schema="WOW_MTCE_REVIEWED_PROP_EXPORT_V1",
        review_status="APPROVED_FOR_CANDIDATE_RESEARCH", can_execute=False,
        rights_receipt_sha256=receipt, independent_review_receipt_sha256=receipt,
        source_rights_by_key={"FIXTURE": {
            "source_id": "fixture:source", "rights_id": rights_row,
            "rights_row_sha256": rights_row,
        }},
        proposal_id=uid(1), proposal_sha256=_digest(_json(proposal)),
        export_as_of=stamp(start + timedelta(days=n + 1)), entries=entries,
    )
    return DB(tables), manifest


def invoke(db, manifest, *, review=None, rights=None):
    raw = _json(manifest)
    def verify_review(raw_bytes, expected, parsed):
        if review is not None:
            return review
        return dict(status="VERIFIED", manifest_sha256=expected,
                    independent_review_receipt_sha256=parsed["independent_review_receipt_sha256"],
                    rights_receipt_sha256=parsed["rights_receipt_sha256"],
                    official_identity_verified=True, can_execute=False)
    def verify_rights(database, mapping, keys, parsed):
        if rights is not None:
            return rights
        return dict(status="VERIFIED", source_rights_verified=True,
                    source_keys=keys, rights_receipt_sha256=parsed["rights_receipt_sha256"],
                    can_execute=False)
    return build_reviewed_export(
        db, raw, _digest(raw), verify_review_pin=verify_review,
        verify_source_rights=verify_rights,
    )


def test_export_to_native_refit_and_repeat_readback(tmp_path):
    db, manifest = fixture()
    first_export = invoke(db, manifest)
    second_export = invoke(db, manifest)
    assert first_export["status"] == "REVIEWED_EXPORT_ASSEMBLED"
    assert first_export["export_bytes"] == second_export["export_bytes"]
    first = run_experiment(first_export["export_bytes"], first_export["export_sha256"], "b"*40, tmp_path)
    second = run_experiment(second_export["export_bytes"], second_export["export_sha256"], "b"*40, tmp_path)
    assert first["status"] == "CANDIDATE_DIAGNOSTIC_FITTED"
    assert second["persistence"] == "REUSED"
    assert first["receipt_sha256"] == second["receipt_sha256"]
    payload = __import__("json").loads(first_export["export_bytes"])
    assert payload["rows"][0]["settlement_receipt_sha256"] == "b"*64


def test_no_trusted_adapters_means_no_export_or_ledger_read():
    db, manifest = fixture()
    raw = _json(manifest)
    result = build_reviewed_export(db, raw, _digest(raw))
    assert result["blocker"] == "EXPORT_TRUSTED_REVIEW_ADAPTER_REQUIRED"
    assert db.reads == 0


def test_pending_rights_and_unverified_identity_fail_closed():
    db, manifest = fixture()
    pending = dict(status="BLOCKED", blocker="EXPORT_SOURCE_RIGHTS_PENDING")
    assert invoke(db, manifest, rights=pending)["blocker"] == "EXPORT_SOURCE_RIGHTS_PENDING"
    unverified = dict(status="HELD", blocker="EXPORT_INDEPENDENT_REVIEW_UNVERIFIED")
    assert invoke(db, manifest, review=unverified)["blocker"] == "EXPORT_INDEPENDENT_REVIEW_UNVERIFIED"


def test_wrong_manifest_pin_and_missing_source_mapping_do_not_export():
    db, manifest = fixture(1)
    raw = _json(manifest)
    assert build_reviewed_export(
        db, raw, "f"*64,
        verify_review_pin=lambda *_: {}, verify_source_rights=lambda *_: {},
    )["blocker"] == "EXPORT_MANIFEST_INTEGRITY_INVALID"
    db, manifest = fixture(1)
    manifest["source_rights_by_key"] = {}
    assert invoke(db, manifest)["blocker"] == "EXPORT_SOURCE_RIGHTS_EVIDENCE_MISSING"


def test_mutated_prediction_and_missing_settlement_rejected():
    db, manifest = fixture(1)
    db.tables["wow_predictions"][0]["calibrated_probability"] = .8
    assert invoke(db, manifest)["blocker"] == "EXPORT_REVIEWED_LEDGER_DIGEST_MISMATCH"
    db, manifest = fixture(1)
    db.tables["wow_outcomes"].clear()
    assert invoke(db, manifest)["blocker"] == "EXPORT_LEDGER_MISSING_OR_AMBIGUOUS"


def test_feature_availability_after_model_rejected():
    db, manifest = fixture(1)
    db.tables["wow_prop_evidence_snapshots"][0]["source_timestamps"]["FIXTURE"] = "2026-01-01T00:30:00+00:00"
    manifest["entries"][0]["snapshot_row_sha256"] = _digest(
        _json(db.tables["wow_prop_evidence_snapshots"][0])
    )
    assert invoke(db, manifest)["blocker"] == "EXPORT_FEATURE_NOT_ASOF"


def test_exact_clock_and_period_conflicts_rejected():
    db, manifest = fixture(1)
    manifest["entries"][0]["official_event_start_time"] = "2026-01-01T01:00:00+00:00"
    assert invoke(db, manifest)["blocker"] == "EXPORT_CHRONOLOGY_CONFLICT"
    db, manifest = fixture(1)
    manifest["entries"][0]["period"] = "FIRST_HALF"
    assert invoke(db, manifest)["blocker"] == "EXPORT_CONTRACT_IDENTITY_UNVERIFIED"
