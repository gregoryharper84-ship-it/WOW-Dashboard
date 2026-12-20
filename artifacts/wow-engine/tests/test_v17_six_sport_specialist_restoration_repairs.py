"""Six-sport specialist restoration & SIRT adversarial regression tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import math
import pytest

from v17 import binary_candidate_lifecycle as bcl
from v17 import candidate_certification_evidence as cce
from v17 import forward_bound_calibrator as fbc
from v17 import multiclass_candidate_lifecycle as mcl
from v17 import ncaab_sportsdataverse_candidate as ncaab


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 1. NCAAB: Event-clock normalization + aware UTC ordering + certifiable cal
# ---------------------------------------------------------------------------


def test_ncaab_event_time_converts_naive_eastern_to_utc():
    # EST (UTC-5): 2025-01-15 19:30:00 America/New_York -> 2025-01-16 00:30:00Z
    dt = ncaab._event_time({"game_id": "g1", "game_date_time": "2025-01-15 19:30:00", "time_valid": "true"})
    assert dt == datetime(2025, 1, 16, 0, 30, tzinfo=timezone.utc)

    # EDT (UTC-4): 2025-03-20 20:00:00 America/New_York -> 2025-03-21 00:00:00Z
    dt_edt = ncaab._event_time({"game_id": "g2", "game_date_time": "2025-03-20 20:00:00", "time_valid": "1"})
    assert dt_edt == datetime(2025, 3, 21, 0, 0, tzinfo=timezone.utc)


def test_ncaab_event_time_rejects_invalid_and_missing_clock():
    with pytest.raises(ncaab.NCAABCandidateUnavailable) as exc1:
        ncaab._event_time({"game_id": "g3", "game_date_time": "2025-01-15 19:30:00", "time_valid": "false"})
    assert exc1.value.code == "NCAAB_EVENT_TIME_INVALID"
    with pytest.raises(ncaab.NCAABCandidateUnavailable) as exc2:
        ncaab._event_time({"game_id": "g4", "game_date": "2025-01-15"})
    assert exc2.value.code == "NCAAB_EVENT_TIME_MISSING"


def test_binary_lifecycle_rejects_naive_and_orders_mixed_offsets():
    with pytest.raises(bcl.BinaryCandidateError) as exc:
        bcl._time_key("2025-01-15T19:30:00")
    assert exc.value.code == "BINARY_EVENT_TIME_NAIVE"

    # 19:00-05:00 == 00:00Z next day, which is AFTER 23:00Z same day
    t1 = bcl._time_key("2025-01-15T23:00:00+00:00")
    t2 = bcl._time_key("2025-01-15T19:00:00-05:00")
    assert t1 < t2


def test_binary_certifiable_mode_never_returns_identity():
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(400):
        x = ((i % 20) - 10) / 5.0
        p = 1.0 / (1.0 + math.exp(-1.2 * x))
        y = ((i * 37) % 100) / 100.0 < p
        start = (base + timedelta(hours=i + 1)).isoformat()
        as_of = (base + timedelta(hours=i)).isoformat()
        rows.append(bcl.BinaryTrainingRow(f"e{i}", start, as_of, y, {"f1": x}, _sha(f"m{i}")))

    cand = bcl.train_binary_candidate(
        rows,
        model_family="NCAAB_RESULT_FORM_LOGIT_V1",
        feature_names=("f1",),
        min_rows=300,
        calibration_mode="CERTIFIABLE_PROPER_SCORE_V3",
    )
    assert cand.calibrator_payload["method"] in {
        "PLATT_TIME_SPLIT_V1",
        "TEMPERATURE_SCALE_CHRONOLOGICAL_V1",
        "EMPIRICAL_WILSON_BINS_V1",
    }
    assert cand.calibrator_payload["selection"]["test_block_used_for_selection"] is False
    assert cand.can_execute is False
    assert cand.probability_publishable is False


# ---------------------------------------------------------------------------
# 2. NCAAF: Monotonic lower-bound clamping fixes event 401858450 exceedance
# ---------------------------------------------------------------------------


def test_ncaaf_lower_bound_clamping_eliminates_401858450_exceedance():
    doc = fbc.load_frozen(fbc.NCAAF_BOUND_CALIBRATOR_ID)
    bins = doc["bins"]
    probs = {"HOME": 0.8777931404777807, "AWAY": 1.0 - 0.8777931404777807}
    side, p, raw_lb = fbc.lower_bound(probs, bins, clamp_to_probability=False)
    assert side == "HOME"
    assert raw_lb > p  # confirms original bin-edge exceedance on event 401858450

    _, p2, clamped_lb = fbc.lower_bound(probs, bins, clamp_to_probability=True)
    assert 0.0 < clamped_lb <= p2


# ---------------------------------------------------------------------------
# 3. SOCCER: Per-league calibration & multiclass Wilson lower bounds
# ---------------------------------------------------------------------------


def test_soccer_per_league_multiclass_calibrator_and_lower_bounds():
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    classes = ("HOME", "DRAW", "AWAY")
    rows = []
    for i in range(600):
        x1 = ((i % 15) - 7) / 4.0
        x2 = (((i * 7) % 13) - 6) / 4.0
        if x1 > 0.6:
            y = "HOME" if i % 5 != 0 else "DRAW"
        elif x1 < -0.6:
            y = "AWAY" if i % 5 != 0 else "DRAW"
        else:
            y = classes[i % 3]
        start = (base + timedelta(hours=i + 1)).isoformat()
        as_of = (base + timedelta(hours=i)).isoformat()
        rows.append(
            mcl.MulticlassTrainingRow(f"s{i}", start, as_of, y, {"f1": x1, "f2": x2}, _sha(f"sm{i}"))
        )

    cand = mcl.train_multiclass_candidate(
        rows,
        model_family="SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL",
        feature_names=("f1", "f2"),
        expected_classes=classes,
        min_rows=500,
        calibration_mode="PER_LEAGUE_PROPER_SCORE_V2",
    )
    cp = cand.calibrator_payload
    assert cp["method"] in {"TEMPERATURE_SCALE_CHRONOLOGICAL_V1", "OVR_PLATT_PER_LEAGUE_V1"}
    assert cp["bound_method"] == "MULTICLASS_WILSON_PER_CLASS_V1"
    assert set(cp["calibration_lower_bounds"].keys()) == set(classes)
    top_c, top_p, lb = mcl.apply_multiclass_lower_bound(
        {"HOME": 0.55, "DRAW": 0.25, "AWAY": 0.20},
        cp["calibration_lower_bounds"],
    )
    assert top_c == "HOME"
    assert 0.0 <= lb <= top_p
    assert cand.can_execute is False
    assert cand.probability_publishable is False


# ---------------------------------------------------------------------------
# 4. TENNIS: Replay contract rejects unattested retirement filtering
# ---------------------------------------------------------------------------


class _FakeTable:
    def __init__(self, rows):
        self._rows = rows

    def select(self, *_a, **_k):
        return self

    def eq(self, *_a, **_k):
        return self

    def order(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def lte(self, *_a, **_k):
        return self

    def range(self, *_a, **_k):
        return self

    def insert(self, row):
        self._rows = [row]
        return self

    def execute(self):
        return type("Resp", (), {"data": self._rows})()


class _FakeDB:
    def __init__(self, tables):
        self._tables = tables

    def table(self, name):
        return _FakeTable(self._tables.get(name, []))


def _contract_candidate(candidate_id, sport, league, family, source_policy, **overrides):
    candidate = {
        "candidate_id": candidate_id,
        "created_at": "2026-09-30T12:00:00+00:00",
        "sport": sport,
        "league": league,
        "feature_schema_version": "EXACT_REPLAY_CONTRACT_V1",
        "model_family": family,
        "model_artifact_version": f"{family}_test",
        "source_policy_id": source_policy,
        "training_dataset_hash": "a" * 64,
        "training_code_sha": "b" * 40,
        "artifact_checksum": "c" * 64,
        "training_rows": 1,
        "calibration_rows": 0,
        "test_rows": 0,
        "research_screen_pass": True,
        "source_review_status": "REQUIRED",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_payload": {"feature_names": ["home_win_rate_prior"]},
        "calibrator_payload": {"method": "IDENTITY_RAW_PROBABILITY_V1", "bins": []},
        "validation_metrics": {},
    }
    candidate.update(overrides)
    return candidate


def test_tennis_replay_contract_enforces_retirement_attestation():
    fake_candidate = {
        "candidate_id": "cid-atp-1",
        "sport": "TENNIS",
        "league": "ATP",
        "model_family": "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP",
        "model_artifact_version": "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP_test",
        "source_policy_id": "VALUEBETENNIS_CC_BY_4_SETTLED_MAIN_TOUR_SINGLES_V1",
        "training_dataset_hash": "a" * 64,
        "artifact_checksum": "b" * 64,
        "training_rows": 100,
        "calibration_rows": 50,
        "test_rows": 50,
        "research_screen_pass": True,
        "source_review_status": "CC_BY_4_0_PROVENANCE_READY",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_payload": {"feature_names": ["p1_recent_win_rate"]},
        "calibrator_payload": {"method": "TEMPERATURE_SCALE_CHRONOLOGICAL_V1"},
        "validation_metrics": {"retirement_rows_excluded": False},
    }
    db = _FakeDB({"wow_d1_candidate_artifacts": [fake_candidate], "wow_d1_training_rows": []})
    res = cce.verify_candidate_certification_evidence(db, "cid-atp-1")
    blockers = res.get("blockers") or res.get("verification_payload", {}).get("blockers") or []
    assert "CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED" not in blockers
    assert "TENNIS_RETIREMENT_FILTER_UNATTESTED" in blockers
    assert res["can_execute"] is False
    assert res["probability_publishable"] is False


# ---------------------------------------------------------------------------
# 5. NCAAF: Replay contract accepts NCAAF_RESULT_FORM_LOGIT_V1
# ---------------------------------------------------------------------------


def test_ncaaf_result_form_replay_contract_accepted():
    fake_candidate = {
        "candidate_id": "cid-ncaaf-1",
        "sport": "NCAAF",
        "league": "NCAAF",
        "model_family": "NCAAF_RESULT_FORM_LOGIT_V1",
        "model_artifact_version": "NCAAF_RESULT_FORM_LOGIT_V1_test",
        "source_policy_id": "NCAAF_SETTLED_PRIOR_RESULTS_RECONSTRUCTION_V1",
        "training_dataset_hash": "a" * 64,
        "artifact_checksum": "b" * 64,
        "training_rows": 100,
        "calibration_rows": 50,
        "test_rows": 50,
        "research_screen_pass": True,
        "source_review_status": "RECONSTRUCTED_PRIOR_RESULTS_PROVENANCE_READY",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_payload": {"feature_names": ["home_recent_win_rate"]},
        "calibrator_payload": {"method": "EMPIRICAL_WILSON_BINS_V1"},
        "validation_metrics": {},
    }
    db = _FakeDB({"wow_d1_candidate_artifacts": [fake_candidate], "wow_d1_training_rows": []})
    res = cce.verify_candidate_certification_evidence(db, "cid-ncaaf-1")
    blockers = res.get("blockers") or res.get("verification_payload", {}).get("blockers") or []
    assert "CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED" not in blockers
    assert res["can_execute"] is False
    assert res["probability_publishable"] is False


def test_replay_contract_rejects_wrong_source_policy_even_when_family_matches():
    cases = (
        ("cid-ncaaf-wrong", "NCAAF", "NCAAF", "NCAAF_RESULT_FORM_LOGIT_V1",
         "NCAAF_SETTLED_PRIOR_RESULTS_RECONSTRUCTION_V1", "NCAAF_PRIOR_RESULTS_ONLY_V1"),
        ("cid-atp-wrong", "TENNIS", "ATP", "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP",
         "VALUEBETTENNIS_CC_BY_4_SETTLED_MAIN_TOUR_SINGLES_V1", "VALUEBETENNIS_CC_BY_4_0"),
        ("cid-ncaab-wrong", "NCAAB", "NCAAB", "NCAAB_RESULT_FORM_LOGIT_V1",
         "SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1", "SPORTSDATAVERSE_ESPN"),
    )
    for cid, sport, league, family, _good_policy, wrong_policy in cases:
        candidate = _contract_candidate(cid, sport, league, family, wrong_policy)
        db = _FakeDB({"wow_d1_candidate_artifacts": [candidate], "wow_d1_training_rows": []})
        res = cce.verify_candidate_certification_evidence(db, cid)
        assert "CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED" in res["blockers"], (sport, res)


def test_ncaab_replay_contract_routes_only_exact_family_and_source_policy(monkeypatch):
    from v17 import ncaab_moneyline_replay as nmr

    calls = []

    def _fake_canonical(db, candidate_id):
        calls.append(candidate_id)
        return {
            "status": "CANONICAL_ROUTE_TEST",
            "candidate_id": candidate_id,
            "blockers": [],
            "probability_publishable": False,
            "can_execute": False,
        }

    monkeypatch.setattr(nmr, "verify_ncaab_candidate_certification_evidence", _fake_canonical)
    candidate = _contract_candidate(
        "cid-ncaab-exact", "NCAAB", "NCAAB", "NCAAB_RESULT_FORM_LOGIT_V1",
        "SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1",
    )
    db = _FakeDB({"wow_d1_candidate_artifacts": [candidate], "wow_d1_training_rows": []})
    res = cce.verify_candidate_certification_evidence(db, "cid-ncaab-exact")
    assert calls == ["cid-ncaab-exact"]
    assert res["status"] == "CANONICAL_ROUTE_TEST"
    assert res["can_execute"] is False


def test_exact_replay_contract_requires_row_source_policy_match(monkeypatch):
    cases = (
        ("NCAAF", "NCAAF", "NCAAF_RESULT_FORM_LOGIT_V1",
         "NCAAF_SETTLED_PRIOR_RESULTS_RECONSTRUCTION_V1",
         {"policy": "NCAAF_SETTLED_PRIOR_RESULTS_RECONSTRUCTION_V1", "event_id": "NCAAF:1",
          "result_source": "CFBD:/games", "historical_reconstruction": True,
          "market_features_used": False, "home_prior_event_ids": ["a", "b", "c"],
          "away_prior_event_ids": ["d", "e", "f"]},
         "NCAAF:1", {"home_win": True}),
        ("TENNIS", "ATP", "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_ATP",
         "VALUEBETENNIS_CC_BY_4_SETTLED_MAIN_TOUR_SINGLES_V1",
         {"policy": "VALUEBETENNIS_CC_BY_4_SETTLED_MAIN_TOUR_SINGLES_V1", "license": "CC-BY-4.0",
          "training_settlement_scope": "COMPLETED_MATCHES_ONLY",
          "market_columns_present_but_used": False,
          "source_url": "https://www.valuebetennis.com/datasets/valuebetennis-matchs-2026.csv",
          "source_sha256": "f" * 64},
         "TENNIS:ATP:1", {"player1_win": True}),
    )
    for sport, league, family, policy, good_manifest, event_id, outcome in cases:
        candidate = _contract_candidate(
            f"cid-{sport.lower()}-manifest", sport, league, family, policy,
            validation_metrics={"retirement_rows_excluded": True,
                                "training_settlement_scope": "COMPLETED_MATCHES_ONLY"},
        )
        bad_manifest = dict(good_manifest, policy="WRONG_SOURCE_POLICY")
        row = {
            "created_at": "2026-09-30T12:00:00+00:00",
            "official_event_id": event_id,
            "event_start_time": "2026-10-01T00:00:00+00:00",
            "feature_as_of": "2026-09-30T23:00:00+00:00",
            "features": {"home_win_rate_prior": 0.5},
            "outcome_json": outcome,
            "source_manifest": bad_manifest,
            "source_manifest_sha256": cce._hash(bad_manifest),
            "market_features_used": False,
            "can_execute": False,
        }
        monkeypatch.setattr(cce, "_all_rows", lambda _db, _candidate, _row=row: [_row])
        db = _FakeDB({"wow_d1_candidate_artifacts": [candidate], "wow_d1_training_rows": []})
        res = cce.verify_candidate_certification_evidence(db, candidate["candidate_id"])
        assert "SOURCE_MANIFEST_INVALID" in res["blockers"], (sport, res)

        good_row = dict(row, source_manifest=good_manifest,
                        source_manifest_sha256=cce._hash(good_manifest))
        monkeypatch.setattr(cce, "_all_rows", lambda _db, _candidate, _row=good_row: [_row])
        good = cce.verify_candidate_certification_evidence(db, candidate["candidate_id"])
        assert "SOURCE_MANIFEST_INVALID" not in good["blockers"], (sport, good)
        assert "MODEL_SOURCE_CREDENTIAL_MISSING" not in good["blockers"], (sport, good)


# ---------------------------------------------------------------------------
# 6. NHL: Certified bound candidate eliminates IDENTITY_RAW_PROBABILITY_V1
# ---------------------------------------------------------------------------


def test_nhl_certified_bound_candidate_replaces_identity_with_wilson(monkeypatch):
    import nhl_candidate_pipeline as ncp

    base = datetime(2024, 10, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(400):
        x = ((i % 20) - 10) / 5.0
        p = 1.0 / (1.0 + math.exp(-1.1 * x))
        y = ((i * 29) % 100) / 100.0 < p
        start = (base + timedelta(hours=i + 1)).isoformat()
        as_of = (base + timedelta(hours=i)).isoformat()
        feats = {name: (x if idx == 0 else float(idx) * 0.01) for idx, name in enumerate(ncp.FEATURE_NAMES)}
        rows.append(bcl.BinaryTrainingRow(f"nhl-{i}", start, as_of, y, feats, _sha(f"nhl-m-{i}")))

    fake_cand = bcl.train_binary_candidate(
        rows, model_family=ncp.MODEL_FAMILY, feature_names=ncp.FEATURE_NAMES, min_rows=300
    )
    from dataclasses import replace

    identity_cand = replace(
        fake_cand,
        calibrator_payload={"method": "IDENTITY_RAW_PROBABILITY_V1", "bins": [], "training_n": 80},
    )
    monkeypatch.setattr(ncp, "fit_nhl_candidate", lambda games: (identity_cand, []))
    monkeypatch.setattr(ncp, "reconstruct_training_rows", lambda games: (rows, []))

    repaired, _ = ncp.fit_nhl_certified_bound_candidate([])
    assert repaired.calibrator_payload["method"] == "EMPIRICAL_WILSON_BINS_V1"
    assert len(repaired.calibrator_payload["bins"]) > 0
    assert repaired.can_execute is False
    assert repaired.probability_publishable is False
