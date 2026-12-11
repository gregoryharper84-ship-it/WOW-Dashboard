"""Synthetic read-only export contract tests; not source or model acceptance."""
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
        self.data = [{k: r.get(k) for k in self.fields}
                     for r in self.tables[self.name] if r[self.key] in self.values]
        return self


def fixture(n=100):
    d = "a"*64
    start = datetime(2026,1,1,tzinfo=timezone.utc)
    stamp = lambda dt: dt.isoformat()
    tables = {k: [] for k in FIELDS}
    entries = []
    for i in range(n):
        t = start + timedelta(days=i)
        model, capture, settlement = t-timedelta(hours=1), t-timedelta(hours=2), t+timedelta(hours=3)
        pid, oid, sid = uid(i+100), uid(i+10000), uid(i+20000)
        result = "HIT" if i%2 else "MISS"
        p = dict(prediction_id=pid,event_id=str(i),event_start_time=stamp(t),
            model_timestamp=stamp(model),created_at=stamp(model),player="Fixture",
            sport="MLB",market_type="PLAYER_PROP",market_family="PROP_DISCRETE_PMF",
            stat_type="PITCHER_STRIKEOUTS",line=5.5,direction="LESS",locked_at=stamp(model),
            source_snapshot_id=sid,model_family="TEST",model_artifact_version="V1",
            model_artifact_checksum=d,calibration_version="C1",calibration_method="TEST",
            calibration_fit_end=None,calibrated_probability=.65,calibrated_probability_lower_bound=.5,
            probability_publishable=True,feature_snapshot_hash=d,evidence_source_kind="FIXTURE",
            controlling_specialist="TEST")
        o = dict(observation_id=oid,source_prediction_kind="PROP",source_prediction_id=pid,
            sport=p["sport"],league=None,market_family=p["market_family"],stat_type=p["stat_type"],
            direction=p["direction"],model_family=p["model_family"],model_artifact_version="V1",
            calibration_version="C1",probability=.65,probability_source="calibrated_probability",
            calibrated_lower_bound=.5,official_result=result,outcome_target=i%2,
            settlement_source="FIXTURE",settlement_timestamp=stamp(settlement),
            authority="ADVISORY_ONLY",can_execute=False,created_at=stamp(settlement))
        s = dict(outcome_id=uid(i+30000),prediction_id=pid,official_result=result,
            actual_stat=5 if i%2 else 6,hit=bool(i%2),push=False,void=False,
            settlement_source="FIXTURE",settlement_timestamp=stamp(settlement),created_at=stamp(settlement))
        snap = dict(source_snapshot_id=sid,captured_at=stamp(capture),event_id=str(i),
            event_start_time=stamp(t),sport="MLB",player="Fixture",stat_type=p["stat_type"],
            line=5.5,source_timestamps={"FIXTURE":stamp(capture)},evidence_version="V1",
            detailed_evidence_fingerprint=None,can_execute=False)
        for table,row in (("wow_predictions",p),("wow_intelligence_observations",o),
                          ("wow_outcomes",s),("wow_prop_evidence_snapshots",snap)):
            assert set(row)==set(FIELDS[table].split(","))
            tables[table].append(row)
        entries.append(dict(observation_id=oid,observation_sha256=_digest(_json(o)),
            prediction_sha256=_digest(_json(p)),settlement_sha256=_digest(_json(s)),
            source_snapshot_sha256=_digest(_json(snap)),official_event_id=str(i),
            official_event_start_time=stamp(t),period="FULL_GAME",canonical_player_id="fixture:1",
            model_artifact_sha256=d,feature_snapshot_sha256=d,calibrator_sha256=d))
    proposal = dict(proposal_id=uid(1),proposal_type="RECALIBRATION_CHALLENGER",
        target_key=_key(tables["wow_intelligence_observations"][0]),authority="ADVISORY_ONLY",
        can_execute=False,automatic_promotion=False,automatic_certification=False,
        probability_publishable=False,shadow_required=True,requested_lifecycle_state="CANDIDATE",
        created_at=stamp(start+timedelta(days=n)))
    tables["wow_intelligence_challenger_proposals"].append(proposal)
    manifest = dict(schema="WOW_MTCE_REVIEWED_PROP_EXPORT_V1",review_status="APPROVED_FOR_CANDIDATE_RESEARCH",
        source_rights_status="TRAINING_AND_RETENTION_PERMITTED",can_execute=False,
        rights_receipt_sha256=d,independent_review_receipt_sha256=d,proposal_id=uid(1),
        proposal_sha256=_digest(_json(proposal)),export_as_of=stamp(start+timedelta(days=n+1)),entries=entries)
    return DB(tables), manifest


def invoke(db, manifest):
    raw = _json(manifest)
    return build_reviewed_export(db, raw, _digest(raw))


def test_export_to_native_refit_and_reuse(tmp_path):
    db,m = fixture()
    a = invoke(db,m)
    assert a["status"] == "REVIEWED_EXPORT_ASSEMBLED"
    b = invoke(db,m)
    assert a["export_bytes"] == b["export_bytes"]
    first = run_experiment(a["export_bytes"],a["export_sha256"],"b"*40,tmp_path)
    second = run_experiment(b["export_bytes"],b["export_sha256"],"b"*40,tmp_path)
    assert first["status"] == "CANDIDATE_DIAGNOSTIC_FITTED"
    assert second["persistence"] == "REUSED"
    assert first["receipt_sha256"] == second["receipt_sha256"]


def test_wrong_pin_and_missing_rights_do_not_read():
    db,m = fixture(1)
    assert build_reviewed_export(db,_json(m),"b"*64)["blocker"] == "EXPORT_MANIFEST_INTEGRITY_INVALID"
    m["source_rights_status"] = "PENDING"
    assert invoke(db,m)["blocker"] == "EXPORT_SOURCE_REVIEW_REQUIRED"
    assert db.reads == 0


def test_mutated_prediction_and_missing_settlement_rejected():
    db,m = fixture(1)
    db.tables["wow_predictions"][0]["calibrated_probability"] = .8
    assert invoke(db,m)["blocker"] == "EXPORT_REVIEWED_LEDGER_DIGEST_MISMATCH"
    db,m = fixture(1)
    db.tables["wow_outcomes"].clear()
    assert invoke(db,m)["blocker"] == "EXPORT_LEDGER_MISSING_OR_AMBIGUOUS"


def test_exact_clock_mismatch_and_wrong_period_rejected():
    db,m = fixture(1)
    m["entries"][0]["official_event_start_time"] = "2026-01-01T01:00:00+00:00"
    assert invoke(db,m)["blocker"] == "EXPORT_CHRONOLOGY_CONFLICT"
    db,m = fixture(1)
    m["entries"][0]["period"] = "FIRST_HALF"
    assert invoke(db,m)["blocker"] == "EXPORT_CONTRACT_IDENTITY_UNVERIFIED"
