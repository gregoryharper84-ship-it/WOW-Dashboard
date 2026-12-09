"""Actual NBA composition backed by a deterministic fixture for Postgres clocks."""
from datetime import datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

from v17.basketball_team_event_forward_features import bind_nba_frozen_source_to_features
from v17.nba_server_hydration import _attest_nba_observation, assemble_hydration

from v17.source_capture_attestation import NBA_OBSERVATION_POLICY

from test_nba_server_hydration import NOW, TIP, PACKAGE, raw
from test_v17_source_capture_attestation import ATTESTATION_TABLE, FakeAttestationDb, _DbError


class ObservationDb(FakeAttestationDb):
    def __init__(self, server_now, *, installed=True):
        super().__init__(server_now)
        self.observations = []
        self.installed = installed

    def table(self, name):
        if name == ATTESTATION_TABLE:
            return super().table(name)
        assert name == "wow_v17_nba_capture_observations"
        if not self.installed:
            raise _DbError("42P01", "observation table missing")
        return ObservationQuery(self)


class ObservationQuery:
    def __init__(self, db):
        self.db = db
        self.new = None
        self.filters = {}

    def insert(self, row):
        self.new = row.copy()
        return self

    def select(self, *_args):
        return self

    def eq(self, k, v):
        self.filters[k] = v
        return self

    def execute(self):
        if self.new is None:
            return SimpleNamespace(data=[
                row.copy() for row in self.db.observations
                if all(row.get(k) == v for k, v in self.filters.items())
            ])
        row = self.new.copy()
        assert "received_at" not in row
        read_clock = self.db.server_now
        if not datetime.fromisoformat(row["feature_frozen_at"]) <= read_clock < datetime.fromisoformat(row["event_start_time_utc"]):
            raise _DbError("23514", "invalid observation chronology")
        if any(p["observation_sha256"] == row["observation_sha256"] for p in self.db.observations):
            raise _DbError("23505", "duplicate key value violates unique constraint")
        row.update(received_at=read_clock.isoformat(), attestation_id=str(uuid4()))
        self.db.observations.append(row)
        return SimpleNamespace(data=[row.copy()])


def hydrate(db, capture_at, frozen_at=None, *, attest=None):
    frozen_at = frozen_at or capture_at + timedelta(seconds=1)
    body = raw()
    req = SimpleNamespace(official_event_id=PACKAGE["official_event_id"], event_start_time_utc=TIP.isoformat())
    return assemble_hydration(
        db, req, source_authorized=True,
        load_capture=lambda p: dict(body=body, sha256=sha256(body).hexdigest(),
                                    source_http_date=capture_at.isoformat(), capture_time=capture_at.isoformat()),
        build_features=lambda db, req: {**PACKAGE, "feature_audit": {"prior_history_sha256": "b" * 64}},
        bind_features=bind_nba_frozen_source_to_features,
        attest_features=attest or (lambda db, package: _attest_nba_observation(db, package, now=frozen_at)),
        required_attestation_policy=NBA_OBSERVATION_POLICY,
        clock=lambda: frozen_at,
    )


def test_new_capture_of_identical_bytes_uses_its_own_database_receipt():
    db = ObservationDb(NOW + timedelta(seconds=2))
    first = hydrate(db, NOW)
    assert first is not None
    later = NOW + timedelta(minutes=10)
    db.server_now = later + timedelta(seconds=2)
    second = hydrate(db, later)
    assert second is not None, "fresh capture must not inherit the timestamp of identical earlier bytes"
    a = first["feature_package"]["feature_audit"]
    b = second["feature_package"]["feature_audit"]
    assert first["source_snapshot_id"] == second["source_snapshot_id"]
    assert a["timestamp_attestation_id"] != b["timestamp_attestation_id"]
    assert b["as_of"] == db.server_now.isoformat()
    assert second["feature_package"]["can_execute"] is False
    assert second["feature_package"]["probability_publishable"] is False
    assert second["lineup_evidence"]["injury_report"]["status"] == "UNAVAILABLE"


def test_retry_of_same_frozen_package_keeps_the_original_clock():
    db = ObservationDb(NOW + timedelta(seconds=2))
    first = hydrate(db, NOW)["feature_package"]["feature_audit"]
    db.server_now += timedelta(minutes=1)
    second = hydrate(db, NOW)["feature_package"]["feature_audit"]
    assert first["timestamp_attestation_id"] == second["timestamp_attestation_id"]
    assert first["as_of"] == second["as_of"]
    assert len(db.observations) == 1


def test_missing_new_storage_holds_without_reverting_to_v1():
    db = ObservationDb(NOW + timedelta(seconds=2), installed=False)
    assert hydrate(db, NOW) is None
    assert not db.rows


def test_same_capture_refrozen_later_cannot_reuse_earlier_database_clock():
    db = ObservationDb(NOW + timedelta(seconds=2))
    first = hydrate(db, NOW)
    later_freeze = NOW + timedelta(minutes=3)
    db.server_now = later_freeze + timedelta(seconds=1)
    second = hydrate(db, NOW, frozen_at=later_freeze)
    assert second is not None
    a = first["feature_package"]["feature_audit"]
    b = second["feature_package"]["feature_audit"]
    assert a["source_capture_timestamp"] == b["source_capture_timestamp"]
    assert a["timestamp_attestation_id"] != b["timestamp_attestation_id"]
    assert b["as_of"] == db.server_now.isoformat()


def test_db_server_receipt_before_freeze_or_at_tip_does_not_hydrate():
    for server_time in (NOW, TIP):
        db = ObservationDb(server_time)
        assert hydrate(db, NOW) is None
        assert not db.observations


def test_mismatched_stored_lineage_or_capture_time_never_verifies():
    for field, value in (
        ("dataset_id", "sha256:" + "f"*64),
        ("source_captured_at", (NOW - timedelta(seconds=1)).isoformat()),
        ("received_at", NOW.isoformat()),
    ):
        db = ObservationDb(NOW + timedelta(seconds=2))
        assert hydrate(db, NOW) is not None
        db.observations[0][field] = value  # model a corrupt or misrouted read-back
        assert hydrate(db, NOW) is None


def test_composer_rejects_v1_or_pre_freeze_claim_at_its_own_boundary():
    for tamper in (
        {"timestamp_attestation_policy": "SUPABASE_SERVER_CLOCK_RECEIPT_V1"},
        {"as_of": NOW.isoformat()},
        {"feature_timestamp": NOW.isoformat()},
    ):
        db = ObservationDb(NOW + timedelta(seconds=2))
        def incorrect_attester(db, package):
            result = _attest_nba_observation(db, package, now=NOW + timedelta(seconds=1))
            result["feature_audit"].update(tamper)
            return result
        assert hydrate(db, NOW, attest=incorrect_attester) is None
