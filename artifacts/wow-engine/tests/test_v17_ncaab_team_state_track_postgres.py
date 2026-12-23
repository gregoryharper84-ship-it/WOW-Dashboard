"""20261223 NCAAB V3 seed migration, only against disposable local PostgreSQL."""
from __future__ import annotations

import pytest

from tests.test_v17_forward_bound_calibrator_postgres import MIGRATIONS, REG, _capture, db  # noqa: F401
from v17 import forward_bound_calibrator as fbc
from v17 import forward_evidence as fe
from v17 import ncaab_team_state_track as track

psycopg = pytest.importorskip("psycopg")
REGISTRY = (MIGRATIONS / "20260915_create_d1_candidate_research_registry.sql").read_text()
SEED = (MIGRATIONS / "20261223_v17_ncaab_team_state_v3_challenger.sql").read_text()
ROLLBACK = (MIGRATIONS / "20261223_v17_ncaab_team_state_v3_challenger_rollback.sql").read_text()


@pytest.fixture(scope="module")
def seeded(db):  # noqa: F811
    assert db.execute("select to_regclass('public.wow_d1_candidate_artifacts') t").fetchone()["t"] is None
    start = REGISTRY.index("create table if not exists public.wow_d1_candidate_artifacts")
    db.execute(REGISTRY[start:REGISTRY.index(");", REGISTRY.index("can_execute boolean", start)) + 2])
    db.execute("create trigger wow_d1_candidate_artifacts_immutable before delete or update on"
               " public.wow_d1_candidate_artifacts for each row execute function public.wow_reject_immutable_mutation()")
    try:
        db.execute(SEED)
        yield db
    finally:
        db.execute("drop table public.wow_d1_candidate_artifacts cascade")


def _counts(db):  # noqa: F811
    return [db.execute(f"select count(*) n from public.{t} where {c} = %s", (v,)).fetchone()["n"] for t, c, v in (
        ("wow_d1_candidate_artifacts", "candidate_id", track.CANDIDATE_ID),
        ("wow_v17_forward_evidence_registrations", "registration_id", track.REGISTRATION_ID),
        ("wow_v17_forward_bound_calibrators", "bound_calibrator_id", track.BOUND_CALIBRATOR_ID))]


def test_seed_round_trips_through_postgres_and_rolls_back(seeded):
    from datetime import datetime, timezone

    row = seeded.execute("select * from public.wow_d1_candidate_artifacts").fetchone()
    row = {**row, "candidate_id": str(row["candidate_id"])}
    track.NCAABTeamStateChallengerAdapter().verify_candidate(row, datetime.now(timezone.utc))
    assert track.team_state._hash(row["artifact_payload"]) == row["artifact_checksum"]
    bins = seeded.execute("select bins from public.wow_v17_forward_bound_calibrators where bound_calibrator_id = %s",
                          (track.BOUND_CALIBRATOR_ID,)).fetchone()["bins"]
    assert fe.bound_bins_sha256(bins) == track.NCAABTeamStateChallengerAdapter.bound_calibrator_sha256
    roles = seeded.execute("select registration_id::text r, cohort_role c from"
                           " public.wow_v17_forward_evidence_registrations where sport = 'NCAAB'").fetchall()
    assert {(x["r"], x["c"]) for x in roles} == {(REG, "EVALUATION"), (track.REGISTRATION_ID, "CHALLENGER")}
    seeded.execute(ROLLBACK)
    assert _counts(seeded) == [0, 0, 0]
    with pytest.raises(psycopg.errors.RaiseException):  # immutability triggers are back on
        seeded.execute("delete from public.wow_v17_forward_evidence_registrations")
    seeded.execute(SEED)
    assert _counts(seeded) == [1, 1, 1]


def test_guard_binds_the_bound_to_this_track_and_rollback_refuses_after_capture(seeded):
    candidate = track.frozen()["candidate"]
    ident = dict(reg=track.REGISTRATION_ID, ver=candidate["model_artifact_version"], chk=candidate["artifact_checksum"])
    bins = fbc.load_frozen(track.BOUND_CALIBRATOR_ID)["bins"]
    got = _capture(seeded, "v3-game", 0.31, bound=track.BOUND_CALIBRATOR_ID, **ident)
    side, lower = fe.bound_lower_bound({"HOME": 0.31, "AWAY": 0.69}, bins)
    assert (got["selected_outcome"], got["calibrated_lower_bound"]) == (side, lower)
    with pytest.raises(psycopg.errors.RaiseException, match="REGISTRATION_MISMATCH"):
        _capture(seeded, "v3-wrong-bound", 0.7, **ident)  # V1's bound on a V3 capture
    with pytest.raises(psycopg.errors.RaiseException, match="REGISTRATION_MISMATCH"):
        _capture(seeded, "v1-wrong-bound", 0.7, bound=track.BOUND_CALIBRATOR_ID)
    with pytest.raises(psycopg.errors.RaiseException, match="HAS_CAPTURES"):
        seeded.execute(ROLLBACK)
    seeded.execute("rollback")
    assert _counts(seeded) == [1, 1, 1]
