"""NCAAB frozen selected-side lower-bound calibrator (Class C, #433).

Owner direction 2026-12-08 16:43 UTC: build the NCAAB lower-bound change as a
Class C PR (frozen calibrator fitted on pre-forward data, capture-time bound via
a migration, fresh prospective cohort). These tests pin: the frozen artifact and
its binding, the selected-side mapping the database guard mirrors, the typed
activation statuses, that probabilities never change, and that the gate counts
only the prospective cohort. Evidence only; can_execute is always false.
"""
from __future__ import annotations

import copy
import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import v17.forward_evidence as fe
from v17 import forward_bound_calibrator as fbc
from v17.forward_evidence_adapters import NCAABResultFormAdapter, NCAAFResultFormAdapter
from test_v17_forward_evidence_lifecycle import (  # noqa: F401 - shared fakes
    NCAAB_NOW, NCAAB_TIP, FakeDB, MissingTable, ncaab_candidate, ncaab_games, ncaab_schedule,
)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (ROOT / "migrations" / "20261208_v17_forward_evidence_bound_calibrator.sql").read_text()
ROLLBACK = (ROOT / "migrations" / "20261208_v17_forward_evidence_bound_calibrator_rollback.sql").read_text()
FROZEN = fbc.load_frozen(fbc.NCAAB_BOUND_CALIBRATOR_ID)
REGISTERED = {  # production registration read 2026-12-08 (wow_v17_forward_evidence_registrations)
    "registration_id": "c11c3aff-0b9c-4247-9eff-48746324bec5",
    "candidate_id": "364ee64c-4c82-4bf2-869b-c83e63f29b98",
    "artifact_checksum": "c86e11cf76f07deca94b6e3fe539071487d052b2e4587f2a9ce9547805b07801",
    "model_artifact_version": "NCAAB_RESULT_FORM_LOGIT_V1_c5e99b10dbb4b676_b465c930454f",
}


# --- frozen artifact ---------------------------------------------------------

def test_frozen_calibrator_is_bound_to_the_registered_ncaab_artifact():
    binding = FROZEN["binding"]
    for key, value in REGISTERED.items():
        assert binding[key] == value
    assert binding["sport"] == binding["league"] == "NCAAB" and binding["cohort_role"] == "EVALUATION"
    assert binding["candidate_calibrator_method"] == "IDENTITY_RAW_PROBABILITY_V1"
    assert NCAABResultFormAdapter.bound_calibrator_id == FROZEN["bound_calibrator_id"]
    assert NCAABResultFormAdapter.bound_calibrator_sha256 == FROZEN["bins_sha256"] == fbc.bins_sha256(FROZEN["bins"])
    assert FROZEN["can_execute"] is False and FROZEN["probability_publishable"] is False


def test_fit_used_only_the_pre_forward_calibration_block():
    fit, test = FROZEN["fit"], FROZEN["replay_untouched_test_block"]
    assert fit["block"] == "CANDIDATE_CHRONOLOGICAL_CALIBRATION_BLOCK"
    assert (fit["index_start"], fit["index_end_exclusive"], fit["n"]) == (16885, 22513, 5628)
    assert fit["test_block_used"] is False and fit["forward_rows_used"] is False
    # Calibration block ends before the untouched test block, which ends before
    # the first forward capture (registration 2026-11-25).
    assert fit["last_event_start"] < test["first_event_start"] < test["last_event_start"] < "2026-11-25"
    # The rebuilt history reproduced the registered candidate exactly.
    assert test["raw_brier"] == test["registered_raw_brier"]
    assert sum(row["n"] for row in FROZEN["bins"]) == fit["n"]


def test_frozen_bins_are_the_house_wilson_method_on_the_selected_side():
    bins = FROZEN["bins"]
    assert (FROZEN["method"], FROZEN["mapping"], FROZEN["selected_side_rule"]) == (
        "SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1", "NEAREST_RAW_MEAN_V1", "HIGHER_PROBABILITY_TEAM_TIES_HOME_V1")
    assert len(bins) == FROZEN["max_bins"] == 10 and FROZEN["wilson_z"] == pytest.approx(1.959963984540054)
    assert [row["bin_index"] for row in bins] == list(range(10))
    means = [row["raw_mean"] for row in bins]
    assert means == sorted(means) and means[0] >= 0.5
    from v17.binary_candidate_lifecycle import _wilson
    for row in bins:
        assert (row["wilson_lower"], row["wilson_upper"]) == _wilson(row["wins"], row["n"])
        assert row["raw_min"] <= row["raw_mean"] <= row["raw_max"]


def test_tampered_or_non_inert_frozen_document_is_rejected():
    bad = copy.deepcopy(FROZEN)
    bad["bins"][4]["wilson_lower"] += 0.01
    with pytest.raises(fbc.ForwardBoundCalibratorError) as exc:
        fbc.validate_frozen(bad)
    assert exc.value.code == "FORWARD_BOUND_CALIBRATOR_DIGEST_MISMATCH"
    loud = copy.deepcopy(FROZEN)
    loud["can_execute"] = True
    with pytest.raises(fbc.ForwardBoundCalibratorError) as exc:
        fbc.validate_frozen(loud)
    assert exc.value.code == "FORWARD_BOUND_CALIBRATOR_NOT_INERT"


def test_migration_seeds_exactly_the_frozen_bins_for_the_exact_registration():
    seed = MIGRATION[MIGRATION.index("insert into public.wow_v17_forward_bound_calibrators"):]
    bins_literal = re.search(r"'(\[\{.*?\}\])'::jsonb", seed).group(1)
    assert json.loads(bins_literal) == FROZEN["bins"]
    assert seed.count(FROZEN["bins_sha256"]) == 2
    reg, chk = REGISTERED["registration_id"], REGISTERED["artifact_checksum"]
    assert f"where r.registration_id = '{reg}'\n   and r.artifact_checksum = '{chk}'" in seed
    assert f"and registration_id = '{reg}'\n                    and artifact_checksum = '{chk}'" in seed
    assert "raise exception 'FORWARD_BOUND_CALIBRATOR_SEED_FAILED'" in seed  # fails closed if not bound


def test_migration_derives_the_bound_server_side_and_stays_inert():
    sql = MIGRATION.lower()
    assert "new.selected_outcome := null;\n    new.calibrated_lower_bound := null;" in sql
    assert "order by abs((e ->> 'raw_mean')::double precision - v_selected), (e ->> 'bin_index')::int" in sql
    assert "new.calibrated_lower_bound := v_lower;" in sql
    assert "forward_bound_calibrator_registration_mismatch" in sql
    assert "probability_publishable boolean not null default false check (probability_publishable is false)" in sql
    assert "can_execute boolean not null default false check (can_execute is false)" in sql
    assert "execute function public.wow_reject_immutable_mutation()" in sql
    assert "grant select on table public.wow_v17_forward_bound_calibrators to service_role;" in sql
    for role_grant in re.findall(r"grant [^;]+;", sql):
        assert "anon" not in role_grant and "authenticated" not in role_grant
        assert "insert" not in role_grant and "update" not in role_grant
    # The graded view keeps every existing column in order and appends three.
    assert sql.index("false as can_execute,\n  l.bound_calibrator_id,\n  l.selected_outcome,\n  l.calibrated_lower_bound") > 0
    assert "terminal" not in re.sub(r"--.*", "", sql)


def test_rollback_restores_the_original_guard_and_view():
    original = (ROOT / "migrations" / "20261125_v17_forward_evidence_lifecycle.sql").read_text()
    guard = original[original.index("create or replace function public.wow_v17_forward_evidence_capture_guard()"):]
    guard = guard[:guard.index("$function$;", guard.index("$function$") + 10) + len("$function$;")]
    assert guard in ROLLBACK
    assert ROLLBACK.index("drop view if exists public.wow_v17_forward_evidence_graded;") < ROLLBACK.index(
        "drop column if exists calibrated_lower_bound") < ROLLBACK.index("create view public.wow_v17_forward_evidence_graded")
    assert "drop table if exists public.wow_v17_forward_bound_calibrators;" in ROLLBACK


# --- NHL and NCAAF (owner direction 2026-12-08 18:38 UTC: every applicable sport) ---

SEED = (ROOT / "migrations" / "20261208_v17_forward_bound_calibrators_nhl_ncaaf.sql").read_text()
SEED_ROLLBACK = (ROOT / "migrations" / "20261208_v17_forward_bound_calibrators_nhl_ncaaf_rollback.sql").read_text()
OTHER_SPORTS = {  # production registrations and candidates read 2026-12-08 (read-only SQL)
    "NCAAF_SELECTED_WILSON_LB_V1": {
        "adapter": NCAAFResultFormAdapter, "sport": "NCAAF",
        "registration_id": "c8eab69f-6c3a-468d-98d0-f3688531f9f9", "candidate_id": "d1b3acab-5d69-4b35-9beb-23cc2617a63f",
        "artifact_checksum": "2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b",
        "model_artifact_version": "NCAAF_RESULT_FORM_LOGIT_V1_60df3006e7113030_95b9969e143c",
        "block": (2400, 3200), "dataset_hash_matches": True},
    "NHL_SELECTED_WILSON_LB_V1": {
        "adapter": None, "sport": "NHL",
        "registration_id": "86fc62fd-7469-4971-9497-f9391b2efdd9", "candidate_id": "d3f732ff-1214-4259-904b-175c33fe6ae6",
        "artifact_checksum": "f412153941de7ffd1a867cbd5b8290df4154fd525c570d2705b55566a67fb506",
        "model_artifact_version": "NHL_RS_LOGISTIC_V1-5528ab8891df79fd-b465c930454f",
        "block": (3676, 4902), "dataset_hash_matches": False},
}


@pytest.mark.parametrize("calibrator_id", sorted(OTHER_SPORTS))
def test_other_sport_calibrator_is_frozen_on_its_own_pre_forward_block(calibrator_id):
    from v17.forward_evidence_adapters import NHLRegularSeasonAdapter

    expected = OTHER_SPORTS[calibrator_id]
    doc = fbc.load_frozen(calibrator_id)
    binding, fit, test = doc["binding"], doc["fit"], doc["replay_untouched_test_block"]
    for key in ("registration_id", "candidate_id", "artifact_checksum", "model_artifact_version"):
        assert binding[key] == expected[key]
    assert binding["sport"] == expected["sport"] and binding["candidate_calibrator_method"] == "IDENTITY_RAW_PROBABILITY_V1"
    # Same method as NCAAB: no per-sport tuning.
    assert (doc["method"], doc["mapping"], doc["max_bins"]) == (FROZEN["method"], FROZEN["mapping"], 10)
    assert (fit["index_start"], fit["index_end_exclusive"]) == expected["block"]
    assert fit["test_block_used"] is False and fit["forward_rows_used"] is False
    assert fit["last_event_start"] < test["first_event_start"] <= test["last_event_start"] <= "2026-11-25T00:00:00+00:00"
    assert test["raw_brier"] == test["registered_raw_brier"]
    assert fit["corpus"]["dataset_hash_matches_registered"] is expected["dataset_hash_matches"]
    if calibrator_id.startswith("NHL"):
        # The NHL hash differs, but the refit reproduces the registered artifact exactly
        # and the block boundaries fall between distinct start times.
        assert fit["corpus"]["refit_reproduces_registered_artifact_exactly"] is True
        assert fit["corpus"]["block_boundaries_between_distinct_start_times"] is True
        assert fit["corpus"]["ambiguous_same_instant_versions"] == 0
    adapter = expected["adapter"] or NHLRegularSeasonAdapter
    assert adapter.bound_calibrator_id == calibrator_id
    assert adapter.bound_calibrator_sha256 == doc["bins_sha256"] == fbc.bins_sha256(doc["bins"])


@pytest.mark.parametrize("calibrator_id", sorted(OTHER_SPORTS))
def test_seed_migration_inserts_exactly_the_frozen_bins(calibrator_id):
    doc = fbc.load_frozen(calibrator_id)
    start = SEED.index(f"select '{calibrator_id}'")
    section = SEED[start:SEED.index("raise exception 'FORWARD_BOUND_CALIBRATOR_SEED_FAILED'", start)]
    assert json.loads(re.search(r"'(\[\{.*?\}\])'::jsonb", section).group(1)) == doc["bins"]
    expected = OTHER_SPORTS[calibrator_id]
    assert f"where r.registration_id = '{expected['registration_id']}'\n   and r.artifact_checksum = '{expected['artifact_checksum']}'" in section
    assert section.count(doc["bins_sha256"]) == 2


def test_seed_migration_only_inserts_and_rollback_refuses_while_in_use():
    code = re.sub(r"--.*", "", SEED).lower()
    for verb in ("create ", "alter ", "drop ", "grant ", "revoke ", "update ", "delete "):
        assert verb not in code
    assert code.count("insert into public.wow_v17_forward_bound_calibrators") == 2
    assert "raise exception 'FORWARD_BOUND_CALIBRATOR_IN_USE'" in SEED_ROLLBACK
    rollback = SEED_ROLLBACK.lower()
    assert rollback.index("forward_bound_calibrator_in_use") < rollback.index("disable trigger")
    assert rollback.index("delete from") < rollback.index("enable trigger")


def test_ncaaf_rows_rebuild_reproduces_the_registered_dataset_hash_offline():
    # The exported NCAAF games (NCAAF_GAMES_SQL) rebuilt the registered dataset hash exactly.
    doc = fbc.load_frozen("NCAAF_SELECTED_WILSON_LB_V1")
    assert doc["fit"]["fit_dataset_hash"] == doc["fit"]["registered_training_dataset_hash"]
    assert doc["fit"]["corpus"]["training_rows"] == 4001 and doc["fit"]["rows_total"] == 4001


def test_nhl_corpus_loader_validates_and_orders_rows():
    names = ["a", "b"]
    records = [
        {"e": "2", "s": "2025-01-02T00:00:00Z", "a": "2025-01-01T23:59:59Z", "y": True, "h": "A" * 64, "f": [1, 2.5]},
        {"e": "1", "s": "2025-01-02T00:00:00+00:00", "a": "2025-01-01T23:59:59+00:00", "y": False, "h": "b" * 64, "f": [0, -1]},
    ]
    rows = fbc.nhl_rows_from_corpus(records, names)
    assert [r.event_id for r in rows] == ["1", "2"] and rows[1].source_manifest_sha256 == "a" * 64
    assert rows[0].event_start_time == "2025-01-02T00:00:00+00:00"
    for bad in ({**records[0], "y": 1}, {**records[0], "f": [True, 1]}, {**records[0], "f": [1]},
                {**records[0], "f": [float("nan"), 1]}):
        with pytest.raises(fbc.ForwardBoundCalibratorError):
            fbc.nhl_rows_from_corpus([bad], names)


# --- mapping (mirrors the database guard) -------------------------------------

@pytest.mark.parametrize("home,side", [(0.5, "HOME"), (0.62, "HOME"), (0.38, "AWAY"), (0.5000001, "HOME"),
                                       (0.4999999, "AWAY"), (0.97, "HOME"), (0.03, "AWAY")])
def test_selected_side_matches_the_forward_gate(home, side):
    got, p, lower = fbc.lower_bound({"HOME": home, "AWAY": 1 - home}, FROZEN["bins"])
    assert got == side == fe._selected_outcome({"probabilities": {"HOME": home, "AWAY": 1 - home}})
    assert p == max(home, 1 - home)
    nearest = min(FROZEN["bins"], key=lambda row: (abs(row["raw_mean"] - p), row["bin_index"]))
    assert lower == nearest["wilson_lower"]


def test_equidistant_probability_maps_to_the_lower_bin():
    bins = [{"bin_index": 0, "raw_mean": 0.6, "wilson_lower": 0.51},
            {"bin_index": 1, "raw_mean": 0.8, "wilson_lower": 0.71}]
    assert fbc.lower_bound({"HOME": 0.7, "AWAY": 0.3}, bins)[2] == 0.51


def test_fit_folds_both_sides_into_the_selected_side():
    # Home favourites that win and away favourites that win are both hits.
    home_p = [0.7] * 60 + [0.3] * 60
    home_won = [1] * 45 + [0] * 15 + [0] * 45 + [1] * 15
    bins = fbc.fit_selected_side(home_p, home_won, max_bins=1)
    assert bins[0]["n"] == 120 and bins[0]["wins"] == 90 and bins[0]["raw_mean"] == pytest.approx(0.7)
    # An exact 50/50 selects HOME in the fit too, as in the gate and the guard.
    tie = fbc.fit_selected_side([0.5] * 60, [1] * 40 + [0] * 20, max_bins=1)
    assert tie[0]["wins"] == 40


# --- activation -----------------------------------------------------------------

class _Q:
    def __init__(self, rows=None, error=None):
        self.rows, self.error = rows, error

    def select(self, *_a):
        return self

    def eq(self, *_a):
        return self

    def limit(self, *_a):
        return self

    def execute(self):
        if self.error:
            raise self.error
        return type("R", (), {"data": copy.deepcopy(self.rows)})()


class _OneTableDB:
    def __init__(self, rows=None, error=None):
        self.rows, self.error = rows, error

    def table(self, name):
        assert name == fe.BOUND_CALIBRATOR_TABLE
        return _Q(self.rows, self.error)


def _registered(**overrides):
    row = {"bound_calibrator_id": FROZEN["bound_calibrator_id"], "registration_id": REGISTERED["registration_id"],
           "artifact_checksum": REGISTERED["artifact_checksum"], "bins": copy.deepcopy(FROZEN["bins"])}
    row.update(overrides)
    return row


class _PostgrestError(Exception):
    def __init__(self, code):
        self.code = code


@pytest.mark.parametrize("db,status", [
    (_OneTableDB([_registered()]), "ACTIVE"),
    (_OneTableDB(error=MissingTable("missing")), "FORWARD_BOUND_CALIBRATOR_SCHEMA_NOT_APPLIED"),
    (_OneTableDB(error=_PostgrestError("PGRST205")), "FORWARD_BOUND_CALIBRATOR_SCHEMA_NOT_APPLIED"),
    (_OneTableDB(error=_PostgrestError("57014")), "FORWARD_BOUND_CALIBRATOR_READ_FAILED"),
    (_OneTableDB([]), "FORWARD_BOUND_CALIBRATOR_NOT_REGISTERED"),
    (_OneTableDB([_registered(registration_id="other")]), "FORWARD_BOUND_CALIBRATOR_REGISTRATION_MISMATCH"),
    (_OneTableDB([_registered(artifact_checksum="0" * 64)]), "FORWARD_BOUND_CALIBRATOR_REGISTRATION_MISMATCH"),
    (_OneTableDB([_registered(bins=[{**FROZEN["bins"][0], "wilson_lower": 0.6}, *FROZEN["bins"][1:]])]),
     "FORWARD_BOUND_CALIBRATOR_DIGEST_MISMATCH"),
    (_OneTableDB([_registered(bins=[{"raw_mean": 0.6}])]), "FORWARD_BOUND_CALIBRATOR_DIGEST_MISMATCH"),
])
def test_bound_is_active_only_for_the_reviewed_registered_bins(db, status):
    out = fe.resolve_bound_calibrator(db, NCAABResultFormAdapter(), REGISTERED)
    assert out["status"] == status
    assert out["bound_calibrator_id"] == "NCAAB_SELECTED_WILSON_LB_V1"


def test_sports_without_a_bound_calibrator_are_untouched():
    from v17.forward_evidence_adapters import SoccerOpenFootballAdapter

    assert not hasattr(SoccerOpenFootballAdapter, "bound_calibrator_id")  # three-way market; soccer is paused
    assert fe.resolve_bound_calibrator(None, object(), REGISTERED) == {"status": "NOT_CONFIGURED"}


# --- end to end with the NCAAB adapter ------------------------------------------

class BoundFakeDB(FakeDB):
    """FakeDB plus the 20261208 migration: the guard derives the bound."""

    def __init__(self, clock, *, applied=True):
        super().__init__(clock)
        self.applied = applied
        if applied:
            self.tables[fe.BOUND_CALIBRATOR_TABLE] = []
        else:
            self.missing.add(fe.BOUND_CALIBRATOR_TABLE)

    def insert(self, name, row):
        if name == fe.CAPTURE_TABLE:
            if not self.applied:
                assert "bound_calibrator_id" not in row, "column does not exist before the migration"
            calibrator_id = row.get("bound_calibrator_id")
            row.pop("selected_outcome", None)
            row.pop("calibrated_lower_bound", None)  # never trusted from the caller
            if calibrator_id:
                cal = next(c for c in self.tables[fe.BOUND_CALIBRATOR_TABLE]
                           if c["bound_calibrator_id"] == calibrator_id)
                assert cal["registration_id"] == row["registration_id"]
                row["selected_outcome"], _, row["calibrated_lower_bound"] = fbc.lower_bound(
                    row["probabilities"], cal["bins"])
        super().insert(name, row)

    def graded(self):
        out = super().graded()
        if self.applied:
            captures = {(c["registration_id"], c["official_event_id"]): c
                        for c in sorted(self.tables[fe.CAPTURE_TABLE], key=lambda c: c["created_at"])}
            for row in out:
                latest = captures[(row["registration_id"], row["official_event_id"])]
                for key in ("bound_calibrator_id", "selected_outcome", "calibrated_lower_bound"):
                    row[key] = latest.get(key)
        return out


def _adapter(extra_games=()):
    return NCAABResultFormAdapter(fetch_schedule=ncaab_schedule, fetch_games=lambda seasons: ncaab_games(extra_games))


def _seed_calibrator(db):
    reg = db.tables[fe.REGISTRATION_TABLE][0]
    db.tables[fe.BOUND_CALIBRATOR_TABLE].append(
        {"bound_calibrator_id": FROZEN["bound_calibrator_id"], "registration_id": reg["registration_id"],
         "artifact_checksum": reg["artifact_checksum"], "bins": copy.deepcopy(FROZEN["bins"])})


def _final(home_score=61, away_score=66):
    return {"game_id": "401900001", "event_start": NCAAB_TIP, "home_team_id": "2250", "away_team_id": "2",
            "home_score": home_score, "away_score": away_score, "home": {}, "away": {}}


def test_before_the_migration_capture_and_gate_are_unchanged():
    db = BoundFakeDB(lambda: NCAAB_NOW, applied=False)
    db.tables["wow_d1_candidate_artifacts"] = [ncaab_candidate()]
    receipt = fe.run_forward_evidence(db, _adapter(), now=NCAAB_NOW)
    assert receipt["status"] == "FORWARD_EVIDENCE_UPDATED" and receipt["captured"] == 1, receipt
    assert receipt["bound_calibrator"]["status"] == "FORWARD_BOUND_CALIBRATOR_SCHEMA_NOT_APPLIED"
    row = db.tables[fe.CAPTURE_TABLE][0]
    assert row["feature_payload_sha256"] == fe._sha256_json(
        {"features": row["features"], "history": row["source_history_digest"]})
    assert receipt["scorecard"]["lower_bound"] == "NOT_AVAILABLE_RESEARCH_CANDIDATE"


def test_active_bound_recaptures_once_with_a_server_derived_bound_and_same_probability():
    db = BoundFakeDB(lambda: NCAAB_NOW)
    db.tables["wow_d1_candidate_artifacts"] = [ncaab_candidate()]
    first = fe.run_forward_evidence(db, _adapter(), now=NCAAB_NOW)
    assert first["bound_calibrator"]["status"] == "FORWARD_BOUND_CALIBRATOR_NOT_REGISTERED"
    assert first["captured"] == 1 and "bound_calibrator_id" not in db.tables[fe.CAPTURE_TABLE][0]

    _seed_calibrator(db)  # the migration's seed row
    later = NCAAB_NOW + timedelta(minutes=30)
    db.clock = lambda: later
    second = fe.run_forward_evidence(db, _adapter(), now=later)
    assert second["bound_calibrator"]["status"] == "ACTIVE" and second["captured"] == 1, second
    old, new = db.tables[fe.CAPTURE_TABLE]
    assert new["probabilities"] == old["probabilities"]  # the bound never moves the probability
    assert new["bound_calibrator_id"] == "NCAAB_SELECTED_WILSON_LB_V1"
    side, _, lower = fbc.lower_bound(new["probabilities"], FROZEN["bins"])
    assert (new["selected_outcome"], new["calibrated_lower_bound"]) == (side, lower)
    assert new["feature_payload_sha256"] != old["feature_payload_sha256"]
    assert new["can_execute"] is False and new["probability_publishable"] is False

    third = fe.run_forward_evidence(db, _adapter(), now=later + timedelta(minutes=5))
    assert third["captured"] == 0 and third["duplicate"] == 1  # idempotent afterwards

    after = NCAAB_TIP + timedelta(hours=5)
    db.clock = lambda: after
    settled = fe.run_forward_evidence(db, _adapter([_final()]), now=after)
    gate = settled["scorecard"]["certification_gate"]
    assert settled["settled"] == 1 and gate["cohort"] == "RETROSPECTIVE_FROZEN_BOUND_PLUS_PROSPECTIVE"
    assert (gate["graded_n"], gate["prospective_n"], gate["retrospective_n"]) == (1, 1, 0)
    assert gate["status"] == "INSUFFICIENT_FORWARD_EVIDENCE" and gate["can_execute"] is False
    assert settled["scorecard"]["lower_bound"] == "FROZEN_BOUND_CALIBRATOR:NCAAB_SELECTED_WILSON_LB_V1"
    assert "_bins" not in settled["bound_calibrator"] and "_bins" not in json.dumps(settled, default=str)


def test_run_counts_a_pinned_holdout_replay_only_with_the_active_bound(tmp_path, monkeypatch):
    db = BoundFakeDB(lambda: NCAAB_NOW)
    db.tables["wow_d1_candidate_artifacts"] = [ncaab_candidate()]
    fe.run_forward_evidence(db, _adapter(), now=NCAAB_NOW)
    reg = db.tables[fe.REGISTRATION_TABLE][0]
    rows = [{"official_event_id": f"replay-{i}", "event_start_time_utc": f"2025-12-01T00:{i % 60:02d}:00+00:00",
             "probabilities": {"HOME": 0.7, "AWAY": 0.30000000000000004}, "outcome": "HOME" if i < 175 else "AWAY"}
            for i in range(250)]
    replay = {"holdout_replay_id": "TEST_HOLDOUT_REPLAY_V1", "rows": rows, "rows_sha256": fe.holdout_rows_sha256(rows),
              "block": {"n": 250}, "can_execute": False, "probability_publishable": False,
              "binding": {"registration_id": reg["registration_id"], "artifact_checksum": reg["artifact_checksum"]}}
    (tmp_path / "test_holdout_replay_v1.json").write_text(json.dumps(replay))
    monkeypatch.setattr(fe, "HOLDOUT_REPLAY_DIR", tmp_path)
    adapter = _adapter([_final()])
    adapter.holdout_replay_id, adapter.holdout_replay_sha256 = "TEST_HOLDOUT_REPLAY_V1", replay["rows_sha256"]

    after = NCAAB_TIP + timedelta(hours=5)
    db.clock = lambda: after
    unbound = fe.run_forward_evidence(db, adapter, now=after)  # bound not yet registered
    assert unbound["holdout_replay"]["status"] == "ACTIVE"
    assert "holdout_replay_n" not in unbound["scorecard"]["certification_gate"]

    _seed_calibrator(db)
    later = after + timedelta(minutes=5)
    db.clock = lambda: later
    receipt = fe.run_forward_evidence(db, adapter, now=later)
    gate = receipt["scorecard"]["certification_gate"]
    assert receipt["bound_calibrator"]["status"] == "ACTIVE"
    assert (gate["holdout_replay_n"], gate["retrospective_n"]) == (250, 1)
    assert gate["holdout_replay_id"] == "TEST_HOLDOUT_REPLAY_V1"
    assert gate["live_check"]["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert "_rows" not in receipt["holdout_replay"] and "replay-0" not in json.dumps(receipt, default=str)


def test_tampered_registered_bins_never_attach_a_bound():
    db = BoundFakeDB(lambda: NCAAB_NOW)
    db.tables["wow_d1_candidate_artifacts"] = [ncaab_candidate()]
    fe.run_forward_evidence(db, _adapter(), now=NCAAB_NOW)
    _seed_calibrator(db)
    db.tables[fe.BOUND_CALIBRATOR_TABLE][0]["bins"][0]["wilson_lower"] = 0.9
    later = NCAAB_NOW + timedelta(minutes=30)
    db.clock = lambda: later
    receipt = fe.run_forward_evidence(db, _adapter(), now=later)
    assert receipt["bound_calibrator"]["status"] == "FORWARD_BOUND_CALIBRATOR_DIGEST_MISMATCH"
    assert receipt["captured"] == 0 and receipt["duplicate"] == 1
    assert all("bound_calibrator_id" not in row for row in db.tables[fe.CAPTURE_TABLE])


# --- gate cohort ------------------------------------------------------------------

def _graded(i, p_home, outcome, *, bound=True, selected=None):
    y = 1.0 if outcome == "HOME" else 0.0
    p_out = p_home if outcome == "HOME" else 1 - p_home
    row = {"official_event_id": f"g-{i}", "probabilities": {"HOME": p_home, "AWAY": 1 - p_home},
           "outcome": outcome, "outcome_probability": p_out, "brier": (p_home - y) ** 2, "log_loss": -math.log(p_out)}
    if bound:
        side, _, lower = fbc.lower_bound(row["probabilities"], FROZEN["bins"])
        row.update(bound_calibrator_id="NCAAB_SELECTED_WILSON_LB_V1", selected_outcome=selected or side,
                   calibrated_lower_bound=lower)
    else:
        row.update(bound_calibrator_id=None, selected_outcome=None, calibrated_lower_bound=None)
    return row


class _GradedDB:
    def __init__(self, graded):
        self.graded = graded

    def table(self, name):
        return _Q(self.graded if name == fe.GRADED_VIEW else [])


def _cohort(n, *, unbound=0, mismatch=False):
    wins = round(n * 0.70)
    rows = [_graded(i, 0.70, "HOME" if i < wins else "AWAY") for i in range(n)]
    rows += [_graded(1000 + i, 0.70, "AWAY", bound=False) for i in range(unbound)]
    if mismatch:
        rows[0]["selected_outcome"] = "AWAY"
    return rows


def _gate(rows, bins=FROZEN["bins"]):
    card = fe.scorecard(_GradedDB(rows), {"registration_id": "r", "sport": "NCAAB"},
                        bound_calibrator_id="NCAAB_SELECTED_WILSON_LB_V1", bound_bins=bins)
    return card["certification_gate"]


def _retro(n, rate=0.70, start=0):
    wins = round(n * rate)
    return [_graded(start + i, 0.70, "HOME" if i < wins else "AWAY", bound=False) for i in range(n)]


def test_past_games_count_with_the_frozen_bound_applied_after_the_fact():
    # Owner decision 2026-12-08 18:38 UTC: earlier grades count, scored with the same frozen bins.
    gate = _gate(_retro(300))
    assert gate["status"] == "PASS" and gate["blockers"] == []
    assert (gate["graded_n"], gate["retrospective_n"], gate["prospective_n"]) == (300, 300, 0)
    assert gate["cohort"] == "RETROSPECTIVE_FROZEN_BOUND_PLUS_PROSPECTIVE"
    assert gate["cohort_decision"] == "GREG_2026_12_08_1838_UTC_RETROSPECTIVE_FROZEN_BOUND"
    lower = fbc.lower_bound({"HOME": 0.7, "AWAY": 0.3}, FROZEN["bins"])[2]
    assert gate["lower_bound_reliability_gap"] == pytest.approx(0.70 - lower)
    assert gate["live_check"]["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert gate["can_execute"] is False and gate["probability_publishable"] is False


def test_combined_cohort_meets_the_minimum_and_the_live_check_is_reported_separately():
    short = _gate(_retro(100, start=5000) + _cohort(99))
    assert short["status"] == "INSUFFICIENT_FORWARD_EVIDENCE" and short["blockers"] == ["FORWARD_GRADED_N_199_LT_200"]
    full = _gate(_retro(100, start=5000) + _cohort(100))
    assert full["status"] == "PASS" and (full["retrospective_n"], full["prospective_n"]) == (100, 100)
    assert full["live_check"]["graded_n"] == 100 and full["live_check"]["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"


def test_live_check_below_the_minimum_never_fails_the_gate():
    poor = [_graded(9000 + i, 0.70, "AWAY") for i in range(150)]  # 0% hit rate, but only 150 live games
    gate = _gate(_retro(600, start=5000) + poor)
    assert gate["live_check"]["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert "FORWARD_PROSPECTIVE_LIVE_CHECK_FAILED" not in gate["blockers"]


def test_live_check_failing_at_the_minimum_fails_the_gate():
    wins = round(200 * 0.55)  # live hit rate 0.55 against bounds near 0.68
    live = [_graded(9000 + i, 0.70, "HOME" if i < wins else "AWAY") for i in range(200)]
    gate = _gate(_retro(2000, rate=0.75, start=5000) + live)
    assert gate["live_check"]["status"] == "FAIL"
    assert gate["status"] == "FAIL" and "FORWARD_PROSPECTIVE_LIVE_CHECK_FAILED" in gate["blockers"]


def test_rows_from_another_calibrator_are_excluded():
    other = _cohort(50)
    for row in other:
        row["bound_calibrator_id"] = "SOME_CHALLENGER_V1"
    gate = _gate(_retro(250, start=5000) + other)
    assert gate["graded_n"] == 250 and gate["excluded_other_calibrator"] == 50


def test_missing_bins_fail_the_retrospective_cohort_closed():
    gate = _gate(_retro(300), bins=None)
    assert gate["status"] == "FAIL"
    assert "FORWARD_BOUND_BINS_UNAVAILABLE_FOR_RETROSPECTIVE_COHORT" in gate["blockers"]


def test_retrospective_bound_matches_the_database_guard_mapping():
    rows = [_graded(i, p, "HOME", bound=False) for i, p in enumerate((0.5, 0.31, 0.62, 0.97, 0.03))]
    prospective, retrospective, other = fe._bound_cohorts(rows, "NCAAB_SELECTED_WILSON_LB_V1", FROZEN["bins"])
    assert (len(prospective), other) == (0, 0)
    for row in retrospective:
        side, _, lower = fbc.lower_bound(row["probabilities"], FROZEN["bins"])
        assert (row["selected_outcome"], row["calibrated_lower_bound"]) == (side, lower)
        assert row["bound_cohort"] == "RETROSPECTIVE_FROZEN_BOUND"


def test_without_an_active_bound_the_gate_is_unchanged():
    card = fe.scorecard(_GradedDB(_retro(300)), {"registration_id": "r", "sport": "NCAAB"})
    assert card["certification_gate"]["blockers"] == ["FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE"]
    assert "cohort" not in card["certification_gate"]


def test_a_lower_bound_above_the_hit_rate_still_fails_the_gate():
    wins = round(200 * 0.55)  # hit rate 0.55 against bounds near 0.68
    rows = [_graded(i, 0.70, "HOME" if i < wins else "AWAY") for i in range(200)]
    gate = _gate(rows)
    assert gate["status"] == "FAIL" and "FORWARD_LOWER_BOUND_RELIABILITY_FAILED" in gate["blockers"]


def test_stored_selected_side_disagreeing_with_probabilities_fails_closed():
    gate = _gate(_cohort(200, mismatch=True))
    assert gate["status"] == "FAIL" and "FORWARD_BOUND_SELECTED_SIDE_MISMATCH_1" in gate["blockers"]
