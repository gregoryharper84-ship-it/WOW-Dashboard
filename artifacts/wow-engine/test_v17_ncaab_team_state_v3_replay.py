"""NCAAB team-state V3 source-pinned replay and exact certification dispatch (#1391).

These tests inject the season download and the refit, so they run offline. The
real historical replay (five pinned season files, pinned runtime) is recorded
in docs/evidence/1391-ncaab-replay-split-2026-12-24/.
"""
from __future__ import annotations

import copy

import pytest

from v17 import candidate_certification_evidence as cce
from v17 import ncaab_moneyline_replay as v1_replay
from v17 import ncaab_sportsdataverse_candidate as ncaab
from v17 import ncaab_team_state_track as track
from v17 import ncaab_team_state_v3_replay as v3
from v17.ncaab_replay_runtime import PROFILE_ID, ReplayRuntimeUnsupported

import test_v17_ncaab_moneyline_replay as v1fx

FROZEN = track.frozen()


def candidate(**changes):
    row = copy.deepcopy(FROZEN["candidate"])
    row.update(promoted=False, active=False, probability_publishable=False, can_execute=False,
               automatic_certification=False, automatic_promotion=False)
    row.update(changes)
    return row


def pinned_sources(**sha_by_season):
    return [dict(s, sha256=sha_by_season.get(str(s["season"]), s["sha256"])) for s in FROZEN["sources"]]


def fetch(sources=None):
    def run(*, seasons):
        assert tuple(seasons) == track.TRAINING_SEASONS
        return ["game"], sources if sources is not None else pinned_sources()
    return run


def good_refit(**changes):
    c = FROZEN["candidate"]
    result = {
        "dataset_hash": c["training_dataset_hash"],
        "artifact_payload": copy.deepcopy(c["artifact_payload"]),
        "calibrator_payload": copy.deepcopy(c["calibrator_payload"]),
        "metrics": copy.deepcopy(c["validation_metrics"]),
        "runtime": {"profile": PROFILE_ID},
    }
    result.update(changes)

    def run(rows, *, model_family, feature_names, min_rows):
        assert model_family == track.MODEL_FAMILY and rows == ["row"] and min_rows == 500
        return result
    return run


@pytest.fixture(autouse=True)
def offline_rebuild(monkeypatch):
    monkeypatch.setattr(v3.track, "events_from_games", lambda games, sources: ["event"])
    monkeypatch.setattr(v3.track, "training_rows", lambda events: (["row"], ("f1",)))


def codes(receipt):
    return {m["code"] for m in receipt["mismatches"]}


def test_exact_v3_replay_reproduces_and_stays_research_only():
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch(), refit=good_refit())
    assert r["status"] == "SOURCE_PINNED_REPLAY_REPRODUCED", r["mismatches"]
    assert r["observed"]["artifact_checksum"] == FROZEN["candidate"]["artifact_checksum"]
    assert r["research_only"] is True and r["certification"] is False and r["promotion"] is False
    assert r["can_execute"] is False and r["probability_publishable"] is False
    assert len(r["receipt_sha256"]) == 64
    with pytest.raises(TypeError):
        r["status"] = "X"  # type: ignore[index]


@pytest.mark.parametrize("field,value", [
    ("training_dataset_hash", "0" * 64), ("artifact_checksum", "0" * 64), ("training_rows", 1),
    ("feature_schema_version", "NCAAB_TEAM_FORM_PRIOR_V1"), ("source_policy_id", "X"), ("candidate_id", "x"),
])
def test_candidate_identity_must_equal_frozen_record(field, value):
    r = v3.verify_v3_replay(candidate(**{field: value}), fetch_games=fetch(), refit=good_refit())
    assert "NCAAB_V3_CANDIDATE_IDENTITY_MISMATCH" in codes(r) and r["status"] == "SOURCE_PINNED_REPLAY_MISMATCH_HOLD"


@pytest.mark.parametrize("flag", ["promoted", "active", "probability_publishable", "can_execute",
                                  "automatic_certification", "automatic_promotion"])
def test_governance_flags_hold(flag):
    r = v3.verify_v3_replay(candidate(**{flag: True}), fetch_games=fetch(), refit=good_refit())
    assert "NCAAB_V3_CANDIDATE_GOVERNANCE_VIOLATION" in codes(r)


def test_tampered_stored_artifact_and_calibrator_detected():
    art = copy.deepcopy(FROZEN["candidate"]["artifact_payload"])
    art["intercept"] = float(art.get("intercept", 0.0)) + 1e-15
    cal = dict(FROZEN["candidate"]["calibrator_payload"], tampered=True)
    r = v3.verify_v3_replay(candidate(artifact_payload=art, calibrator_payload=cal), fetch_games=fetch(),
                            refit=good_refit())
    assert {"NCAAB_V3_STORED_ARTIFACT_TAMPERED", "NCAAB_V3_STORED_CALIBRATOR_TAMPERED"} <= codes(r)


def _no_refit(*_a, **_k):
    raise AssertionError("refit must not run when a source file differs from its pin")


def test_re_released_season_file_holds_before_refit():
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch(pinned_sources(**{"2024": "e" * 64})), refit=_no_refit)
    assert "NCAAB_V3_SOURCE_PIN_MISMATCH" in codes(r)
    assert r["mismatches"][0]["detail"] == "2024"
    assert r["status"] == "SOURCE_PINNED_REPLAY_MISMATCH_HOLD"


def test_missing_season_or_changed_url_or_license_holds():
    for sources in (pinned_sources()[:-1],
                    [dict(s, url=s["url"].replace("team_box", "player_box")) for s in pinned_sources()],
                    [dict(s, license="CC-BY-NC-4.0") for s in pinned_sources()]):
        r = v3.verify_v3_replay(candidate(), fetch_games=fetch(sources), refit=_no_refit)
        assert "NCAAB_V3_SOURCE_PIN_MISMATCH" in codes(r)


@pytest.mark.parametrize("change,code", [
    (lambda c: {"dataset_hash": "1" * 64}, "NCAAB_V3_DATASET_HASH_MISMATCH"),
    (lambda c: {"artifact_payload": dict(c["artifact_payload"], intercept=0.123)}, "NCAAB_V3_ARTIFACT_CHECKSUM_MISMATCH"),
    (lambda c: {"calibrator_payload": dict(c["calibrator_payload"], x=1)}, "NCAAB_V3_CALIBRATOR_MISMATCH"),
    (lambda c: {"metrics": dict(c["validation_metrics"], test_n=c["test_rows"] + 1)}, "NCAAB_V3_SPLIT_MISMATCH"),
    (lambda c: {"metrics": dict(c["validation_metrics"], ece=c["validation_metrics"]["ece"] + 1e-9)},
     "NCAAB_V3_METRIC_MISMATCH"),
])
def test_refit_output_must_match_exactly(change, code):
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch(), refit=good_refit(**change(FROZEN["candidate"])))
    assert code in codes(r) and r["status"] == "SOURCE_PINNED_REPLAY_MISMATCH_HOLD"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), None, "0.02", True])
def test_refit_metric_must_be_present_and_finite(bad):
    metrics = dict(FROZEN["candidate"]["validation_metrics"], ece=bad)
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch(), refit=good_refit(metrics=metrics))
    assert "NCAAB_V3_METRIC_INVALID" in codes(r) and r["status"] == "SOURCE_PINNED_REPLAY_MISMATCH_HOLD"


def test_missing_refit_metric_is_invalid():
    metrics = {k: v for k, v in FROZEN["candidate"]["validation_metrics"].items() if k != "raw_log_loss"}
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch(), refit=good_refit(metrics=metrics))
    assert "NCAAB_V3_METRIC_INVALID" in codes(r)


def test_non_finite_stored_metric_is_invalid(monkeypatch):
    doc = copy.deepcopy(FROZEN)
    doc["candidate"]["validation_metrics"]["calibrated_brier"] = float("nan")
    monkeypatch.setattr(v3.track, "frozen", lambda: doc)
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch(), refit=good_refit())
    assert "NCAAB_V3_METRIC_INVALID" in codes(r)


def test_malformed_runtime_output_is_a_typed_v3_hold(monkeypatch):
    import subprocess
    from pathlib import Path
    from v17 import ncaab_replay_runtime as runtime

    def run(cmd, **kwargs):
        Path(cmd[-1]).write_text('{"status": "REFIT_COMPLETED", "dataset_ha')
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(runtime.subprocess, "run", run)
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch())
    assert codes(r) == {"NCAAB_REPLAY_RUNTIME_RESULT_INVALID"}


@pytest.mark.parametrize("state,blocker", [
    ("REQUIRED", "SOURCE_REVIEW_REQUIRED"), ("FAIL", "SOURCE_REVIEW_FAILED"),
    ("pass", "SOURCE_REVIEW_STATE_INVALID"), (None, "SOURCE_REVIEW_STATE_INVALID"),
    ({"x": 1}, "SOURCE_REVIEW_STATE_INVALID"), ("", "SOURCE_REVIEW_STATE_INVALID"),
])
def test_v3_adapter_review_states(monkeypatch, state, blocker):
    monkeypatch.setattr(v3, "verify_v3_replay", lambda cand, fetch_games=None: v3._freeze({
        "status": "SOURCE_PINNED_REPLAY_REPRODUCED", "mismatches": [], "receipt_sha256": "a" * 64}))
    result = v3.verify_v3_candidate_certification_evidence(_DB(candidate(source_review_status=state), []),
                                                           FROZEN["candidate"]["candidate_id"])
    assert blocker in result["blockers"] and result["status"] == "CERTIFICATION_EVIDENCE_FAILED"
    assert result["can_execute"] is False and result["probability_publishable"] is False


def test_v3_replay_identity_ignores_review_state_only():
    """The review decision may change after the freeze; nothing else in the identity may."""
    for state in ("REQUIRED", "PASS", "FAIL"):
        r = v3.verify_v3_replay(candidate(source_review_status=state), fetch_games=fetch(), refit=good_refit())
        assert r["status"] == "SOURCE_PINNED_REPLAY_REPRODUCED"
    r = v3.verify_v3_replay(candidate(source_review_status="PASS", lifecycle_state="ACTIVE"),
                            fetch_games=fetch(), refit=good_refit())
    assert "NCAAB_V3_CANDIDATE_IDENTITY_MISMATCH" in codes(r)


@pytest.mark.parametrize("exc,code", [
    (ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_UNSUPPORTED", ["NUMPY:2.3.0"]), "NCAAB_REPLAY_RUNTIME_UNSUPPORTED"),
    (ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_TIMEOUT", 600), "NCAAB_REPLAY_RUNTIME_TIMEOUT"),
    (ReplayRuntimeUnsupported("REFIT_FAILED:BINARY_CANDIDATE_INSUFFICIENT_ROWS"), "NCAAB_V3_REFIT_FAILED"),
])
def test_runtime_and_refit_failures_are_typed_holds(exc, code):
    def raising(*_a, **_k):
        raise exc
    r = v3.verify_v3_replay(candidate(), fetch_games=fetch(), refit=raising)
    assert code in codes(r) and r["status"] == "SOURCE_PINNED_REPLAY_MISMATCH_HOLD"


def test_download_failure_is_typed_hold():
    def broken(*, seasons):
        raise OSError("network")
    r = v3.verify_v3_replay(candidate(), fetch_games=broken, refit=_no_refit)
    assert codes(r) == {"NCAAB_V3_SOURCE_OR_REBUILD_FAILED"}


class _Query(v1fx._EvidenceQuery):
    def range(self, start, end):
        self.rows = self.rows[start:end + 1]
        return self


class _DB(v1fx._EvidenceDB):
    def table(self, name):
        return _Query(self, name)


def test_v3_adapter_holds_on_source_review_and_never_evaluates_forward_gate(monkeypatch):
    monkeypatch.setattr(v3, "verify_v3_replay",
                        lambda cand, fetch_games=None: v3.__dict__["_freeze"]({
                            "status": "SOURCE_PINNED_REPLAY_REPRODUCED", "mismatches": [], "receipt_sha256": "a" * 64}))
    db = _DB(candidate(), [])
    result = v3.verify_v3_candidate_certification_evidence(db, FROZEN["candidate"]["candidate_id"])
    assert result["replay_status"] == "PASS"
    assert result["status"] == "CERTIFICATION_EVIDENCE_FAILED"
    assert "SOURCE_REVIEW_REQUIRED" in result["blockers"]
    assert result["can_execute"] is False and result["probability_publishable"] is False
    stored = db.inserted[-1]
    assert stored["can_execute"] is False
    assert stored["verification_payload"]["forward_gate_not_evaluated"] is True
    assert stored["verifier_version"] == v3.EVIDENCE_VERIFIER_VERSION


def test_v3_adapter_blocks_on_missing_candidate():
    result = v3.verify_v3_candidate_certification_evidence(_DB(candidate(candidate_id="other"), []),
                                                           FROZEN["candidate"]["candidate_id"])
    assert result["code"] == "CANDIDATE_ARTIFACT_NOT_FOUND" and result["can_execute"] is False


# --- exact dispatch -------------------------------------------------------


def test_dispatch_constants_equal_the_owning_modules():
    assert (cce.NCAAB_RESULT_FORM_MODEL_FAMILY, cce.NCAAB_TEAM_BOX_SOURCE_POLICY,
            cce.NCAAB_RESULT_FORM_FEATURE_SCHEMA) == (ncaab.MODEL_FAMILY, ncaab.SOURCE_POLICY_ID,
                                                      ncaab.FEATURE_SCHEMA_VERSION)
    assert (cce.NCAAB_TEAM_STATE_V3_MODEL_FAMILY, cce.NCAAB_TEAM_STATE_V3_SOURCE_POLICY,
            cce.NCAAB_TEAM_STATE_V3_FEATURE_SCHEMA) == (track.MODEL_FAMILY, track.SOURCE_POLICY_ID,
                                                        track.FEATURE_SCHEMA_VERSION)
    c = FROZEN["candidate"]
    assert (c["model_family"], c["source_policy_id"], c["feature_schema_version"]) == (
        track.MODEL_FAMILY, track.SOURCE_POLICY_ID, track.FEATURE_SCHEMA_VERSION)


def _route(monkeypatch, row):
    calls = []
    monkeypatch.setattr(v1_replay, "verify_ncaab_candidate_certification_evidence",
                        lambda db, cid: calls.append("V1") or {"status": "V1"})
    monkeypatch.setattr(v3, "verify_v3_candidate_certification_evidence",
                        lambda db, cid: calls.append("V3") or {"status": "V3"})
    result = cce.verify_candidate_certification_evidence(_DB(row, []), row["candidate_id"])
    return calls, result


def test_exact_v1_contract_routes_to_v1_verifier(monkeypatch):
    _, cand = v1fx.frozen(), v1fx.candidate_for(v1fx.frozen())
    calls, _ = _route(monkeypatch, dict(cand))
    assert calls == ["V1"]


def test_exact_v3_contract_routes_to_v3_verifier(monkeypatch):
    calls, _ = _route(monkeypatch, candidate())
    assert calls == ["V3"]


@pytest.mark.parametrize("change", [
    {"source_policy_id": "TEAM_STATE_DYNAMIC_PRIOR_ONLY_V1"},
    {"feature_schema_version": "NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V2"},
    {"sport": "NCAAF"},
])
def test_family_match_alone_never_routes(monkeypatch, change):
    calls, result = _route(monkeypatch, dict(v1fx.candidate_for(v1fx.frozen()), **change))
    assert calls == []
    assert result["status"] != "CERTIFICATION_EVIDENCE_PASS"
    assert result.get("can_execute") is False


@pytest.mark.parametrize("change", [
    {"source_policy_id": ncaab.SOURCE_POLICY_ID},
    {"feature_schema_version": "NCAAB_TEAM_FORM_PRIOR_V1"},
    {"sport": "NBA"},
])
def test_v3_family_match_alone_never_routes(monkeypatch, change):
    calls, result = _route(monkeypatch, candidate(**change))
    assert calls == []
    assert result["status"] != "CERTIFICATION_EVIDENCE_PASS"
