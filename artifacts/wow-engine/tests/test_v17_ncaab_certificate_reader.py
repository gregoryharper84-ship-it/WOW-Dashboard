"""The NCAAB certificate reader (#433).

With no certificate the served forecast is exactly what it was. A certificate
counts only when it names this frozen artifact, calibrator and input contract
and the shared package rules pass; even then the row stays held, because the
final publication gates belong to V17_TERMINAL_REDUCER and not to a reader.
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import test_v17_forward_capture_serving as base
from v17 import daily_snapshot_runtime as daily
from v17 import forward_capture_serving as serving
from v17 import ncaab_certificate_reader as reader
from v17 import team_event_bridge_runtime as bridges
from v17.daily_response_contract import compact_row
from v17.forward_evidence import bound_lower_bound
from v17.forward_evidence_adapters import NCAABResultFormAdapter
from v17.ncaab_served_interval import served_interval
from v17.team_event_official_publication_guard import evaluate_team_event_official_publication
from v17.team_event_probability_preservation import _annotate_probability_visibility

isolated = base.isolated  # the serving suite's autouse isolation
NOT_CERTIFIED = "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"
IN_RANGE = 0.64  # inside its frozen bin's own interval; the serving fixture's 0.690 is above it
UNCERTIFIED_BLOCKERS = ["NCAAB_MODEL_CANDIDATE_UNCERTIFIED", "OFFICIAL_PUBLICATION_NOT_CERTIFIED"]


def _frozen_bin_interval(probabilities, bins):
    """The V1 input contract: the frozen bin's own interval, unchanged."""
    side, lower = bound_lower_bound(probabilities, bins)
    (row,) = [item for item in bins if item["wilson_lower"] == lower]
    return side, lower, row["wilson_upper"]


def _certificate(**changes):
    """The exact shape wow_v17_active_team_event_certification returns when ready."""
    return {
        "ok": True, "code": "TEAM_EVENT_SPECIALIST_CERTIFICATION_READY",
        "certification_id": "11111111-1111-4111-8111-111111111111",
        "sport": "NCAAB", "league_scope": "NCAAB",
        "controlling_specialist": "NCAAB_GAME_WIN_PROBABILITY_EXPERT_V1",
        "model_family": "NCAAB_RESULT_FORM_LOGIT_V1", "model_version": "artifact-v1",
        "artifact_id": "cand-1", "artifact_sha256": "c" * 64,
        "feature_schema_version": "NCAAB_TEAM_FORM_PRIOR_V1",
        "input_contract_version": reader.INPUT_CONTRACT_VERSION,
        "calibration_artifact_id": "NCAAB_SELECTED_WILSON_LB_V1",
        "calibration_sha256": NCAABResultFormAdapter.bound_calibrator_sha256,
        "calibration_method": "SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1",
        "independent_verification_status": "PASS", "certification_status": "CERTIFIED",
        "certified_at": (base.NOW - timedelta(days=1)).isoformat(),
        "probability_publishable": True, "can_execute": False, **changes,
    }


class _DB(base._DB):
    def __init__(self, tables, certificate):
        super().__init__(tables)
        self.certificate = certificate
        self.calls = []

    def rpc(self, name, params):
        self.calls.append((name, params))

        def execute():
            if isinstance(self.certificate, Exception):
                raise self.certificate
            return SimpleNamespace(data=self.certificate)

        return SimpleNamespace(execute=execute)


def _tables(p=IN_RANGE):
    tables = base._tables("NCAAB")
    tables["wow_v17_forward_evidence_registrations"][0]["candidate_id"] = "cand-1"
    tables["wow_d1_candidate_artifacts"] = [{
        "candidate_id": "cand-1", "model_artifact_version": "artifact-v1", "artifact_checksum": "c" * 64,
        "model_family": "NCAAB_RESULT_FORM_LOGIT_V1", "feature_schema_version": "NCAAB_TEAM_FORM_PRIOR_V1",
        "calibrator_payload": {"method": "IDENTITY_RAW_PROBABILITY_V1", "bins": []},
    }]
    probabilities = {"HOME": p, "AWAY": 1.0 - p}
    side, lower = bound_lower_bound(probabilities, base._bins("NCAAB"))
    tables["wow_v17_forward_evidence_captures"][0].update(
        probabilities=probabilities, selected_outcome=side, calibrated_lower_bound=lower)
    return tables


def _score(certificate, tables=None, **request):
    db = _DB(tables or _tables(), certificate)
    return bridges.score_ncaab_team_event_request(base._req("NCAAB", **request), event_api=base._api(db)), db


def _assert_research_hold(row, status):
    assert row["code"] == row["terminal_label"] == "MODEL_RESEARCH_ONLY_HOLD"
    assert row["certificate_status"] == status
    assert row["sporting_probability_completed"] is True
    assert row.get("model_probability_publishable") is not True
    assert "selected_calibrated_upper_bound" not in row and "certificate" not in row
    assert row["probability_publishable"] is row["rank_eligible"] is row["can_execute"] is False


def test_without_a_certificate_the_row_is_unchanged():
    row, db = _score({"ok": False, "code": NOT_CERTIFIED, "can_execute": False})
    _assert_research_hold(row, NOT_CERTIFIED)
    assert row["blockers"] == UNCERTIFIED_BLOCKERS
    assert db.calls == [("wow_v17_active_team_event_certification", {"p_sport": "NCAAB", "p_league_scope": "NCAAB"})]


@pytest.mark.parametrize("p", [IN_RANGE, 1.0 - IN_RANGE])
def test_valid_certificate_proves_the_model_but_does_not_publish(p):
    row, _ = _score(_certificate(), _tables(p))
    side = "home" if p > 0.5 else "away"
    assert row["certificate_status"] == "TEAM_EVENT_SPECIALIST_CERTIFICATION_READY"
    assert row["certificate"]["certification_id"] == _certificate()["certification_id"]
    assert row["model_probability_publishable"] is True
    assert row["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert row["code"] == row["model_status"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"
    assert row["blockers"] == list(reader.REMAINING_GATES)
    assert row["selected_calibrated_probability"] == pytest.approx(IN_RANGE)
    assert (row["selected_calibrated_lower_bound"] < IN_RANGE < row["selected_calibrated_upper_bound"]
            == row[f"calibrated_{side}_upper_bound"])
    assert row["point_probability_calibration_method"] == "IDENTITY_RAW_PROBABILITY_V1"
    # Generic calibrated_* fields are home-oriented downstream; never emit them here.
    assert not {"calibrated_probability", "calibrated_lower_bound", "calibrated_upper_bound"} & set(row)
    assert row["probability_publishable"] is row["rank_eligible"] is row["can_execute"] is False


def test_reader_never_changes_a_probability_or_lower_bound():
    plain, _ = _score({"ok": False, "code": NOT_CERTIFIED})
    serving.reset_cache()
    certified, _ = _score(_certificate())
    for key in plain:
        if "probability" in key and isinstance(plain[key], float) or key.endswith("lower_bound"):
            assert certified[key] == plain[key], key


def test_both_bounds_come_from_the_same_reviewed_interval():
    row, _ = _score(_certificate())
    _, lower, upper = served_interval({"HOME": IN_RANGE, "AWAY": 1.0 - IN_RANGE}, base._bins("NCAAB"))
    assert (row["selected_calibrated_lower_bound"], row["selected_calibrated_upper_bound"]) == (lower, upper)


def test_a_lower_bound_from_another_rule_is_refused(monkeypatch):
    monkeypatch.setattr(serving, "served_interval", _frozen_bin_interval)
    row, _ = _score(_certificate())
    _assert_research_hold(row, "NCAAB_CERTIFIED_PACKAGE_INVALID")
    assert "CALIBRATED_BOUNDS_BIN_MISMATCH" in row["blockers"]


@pytest.mark.parametrize("field,value", [
    ("league_scope", "NCAAB_WOMEN"), ("controlling_specialist", "OTHER"), ("model_family", "OTHER"),
    ("model_version", "artifact-v2"), ("artifact_id", "cand-2"), ("artifact_sha256", "a" * 64),
    ("feature_schema_version", "V2"), ("input_contract_version", "V2"), ("calibration_artifact_id", "OTHER"),
    ("calibration_sha256", "b" * 64), ("calibration_method", "IDENTITY_RAW_PROBABILITY_V1"),
])
def test_a_certificate_for_anything_else_is_refused(field, value):
    row, _ = _score(_certificate(**{field: value}))
    _assert_research_hold(row, "NCAAB_CERTIFICATE_IDENTITY_MISMATCH")
    assert row["certificate_mismatched_fields"] == [field]
    assert row["blockers"] == [*UNCERTIFIED_BLOCKERS, "NCAAB_CERTIFICATE_IDENTITY_MISMATCH"]


@pytest.mark.parametrize("certificate,status", [
    ({"ok": False, "code": "TEAM_EVENT_SPECIALIST_CERTIFICATION_REVOKED"}, "TEAM_EVENT_SPECIALIST_CERTIFICATION_REVOKED"),
    (RuntimeError("secret dsn"), "TEAM_EVENT_CERTIFICATION_REGISTRY_UNAVAILABLE"),
    (None, "TEAM_EVENT_CERTIFICATION_REGISTRY_INVALID_RESPONSE"),
    (_certificate(independent_verification_status="FAIL"), "TEAM_EVENT_INDEPENDENT_VERIFICATION_NOT_PASS"),
    (_certificate(certification_status="REVOKED"), "TEAM_EVENT_SPECIALIST_NOT_CERTIFIED"),
    (_certificate(can_execute=True), "TEAM_EVENT_CERTIFICATION_CAN_EXECUTE_FORBIDDEN"),
    (_certificate(calibration_sha256="zz"), "TEAM_EVENT_CERTIFICATION_HASH_INVALID"),
    (_certificate(certified_at=(base.NOW + timedelta(days=1)).isoformat()), "NCAAB_CERTIFICATE_NOT_YET_EFFECTIVE"),
])
def test_unusable_certificates_keep_the_forecast_held(certificate, status):
    row, _ = _score(certificate)
    _assert_research_hold(row, status)
    assert row["blockers"] == [*UNCERTIFIED_BLOCKERS, status]
    assert "secret" not in repr(row)


@pytest.mark.parametrize("p", [0.69, 0.5001])
def test_probability_outside_its_interval_is_still_held(p, monkeypatch):
    """The reviewed rule contains every forecast. If an interval ever does not, the
    shared rules hold the game: the reader never fits an interval to a probability."""
    monkeypatch.setattr(serving, "served_interval", _frozen_bin_interval)
    monkeypatch.setattr(reader, "served_interval", _frozen_bin_interval)
    row, _ = _score(_certificate(), _tables(p))
    _assert_research_hold(row, "NCAAB_CERTIFIED_PACKAGE_INVALID")
    assert "CALIBRATED_PROBABILITY_BOUNDS_INVALID" in row["blockers"]


def test_a_certificate_never_restores_a_withheld_bound():
    """A forecast that arrives without a bound stays held, whatever the certificate says (#3212)."""
    tables = _tables()
    served, db = _score({"ok": False, "code": NOT_CERTIFIED}, tables)
    serving.reset_cache()
    db.certificate = _certificate()
    withheld = {key: value for key, value in served.items() if not key.endswith("_lower_bound")}
    row = reader.apply_ncaab_certificate(
        db, withheld, registration=tables["wow_v17_forward_evidence_registrations"][0], bins=base._bins("NCAAB"))
    _assert_research_hold(row, "NCAAB_CERTIFIED_PACKAGE_INVALID")
    assert not any(key.endswith("_lower_bound") for key in row)
    assert row["blockers"] == [*UNCERTIFIED_BLOCKERS, "NCAAB_CERTIFIED_PACKAGE_INVALID",
                               "CALIBRATED_PROBABILITY_BOUNDS_INVALID"]


@pytest.mark.parametrize("value,blocker", [
    (base.NOW.isoformat(), "MODEL_STALE_AFTER_MATERIAL_UPDATE"),
    ("not-a-time", "LATEST_MATERIAL_UPDATE_TIMESTAMP_INVALID"),
])
def test_forecast_older_than_a_material_update_is_not_certified(value, blocker):
    row, _ = _score(_certificate(), latest_material_update_timestamp=value)
    _assert_research_hold(row, "NCAAB_CERTIFIED_PACKAGE_INVALID")
    assert blocker in row["blockers"]


@pytest.mark.parametrize("change", [None, {"artifact_checksum": "d" * 64}])
def test_frozen_candidate_must_be_readable_and_identical(change):
    tables = _tables()
    if change is None:
        tables["wow_d1_candidate_artifacts"] = []
    else:
        tables["wow_d1_candidate_artifacts"][0].update(change)
    row, _ = _score(_certificate(), tables)
    assert row["certificate_status"].startswith("FORWARD_EVIDENCE_FROZEN_CANDIDATE_")
    _assert_research_hold(row, row["certificate_status"])


def test_unknown_point_calibration_cannot_be_reported_as_raw():
    tables = _tables()
    tables["wow_d1_candidate_artifacts"][0]["calibrator_payload"] = {"method": "EMPIRICAL_WILSON_BINS_V1"}
    row, _ = _score(_certificate(), tables)
    _assert_research_hold(row, "NCAAB_CERTIFIED_PACKAGE_INVALID")
    assert "RAW_PROBABILITY_INVALID" in row["blockers"]


def test_a_reader_defect_cannot_hide_the_forecast(monkeypatch):
    monkeypatch.setattr(reader, "resolve_certification", lambda *a, **k: 1 / 0)
    row, _ = _score(_certificate())
    _assert_research_hold(row, "NCAAB_CERTIFICATE_READ_FAILED")


def test_caller_cannot_supply_a_certificate():
    row, _ = _score({"ok": False, "code": NOT_CERTIFIED},
                    sport_specific_evidence={"certificate": _certificate(), "certification_status": "CERTIFIED"})
    _assert_research_hold(row, NOT_CERTIFIED)


def test_only_the_no_certificate_answer_is_reused():
    db = _DB(_tables(), {"ok": False, "code": NOT_CERTIFIED})
    score = lambda: bridges.score_ncaab_team_event_request(base._req("NCAAB"), event_api=base._api(db))  # noqa: E731
    score(), score()
    assert len(db.calls) == 1
    serving.reset_cache()
    db.certificate = _certificate()
    assert score()["model_probability_publishable"] is True
    db.certificate = {"ok": False, "code": "TEAM_EVENT_SPECIALIST_CERTIFICATION_REVOKED"}
    _assert_research_hold(score(), "TEAM_EVENT_SPECIALIST_CERTIFICATION_REVOKED")


def test_an_outage_is_not_remembered_as_no_certificate():
    db = _DB(_tables(), RuntimeError("down"))
    score = lambda: bridges.score_ncaab_team_event_request(base._req("NCAAB"), event_api=base._api(db))  # noqa: E731
    _assert_research_hold(score(), "TEAM_EVENT_CERTIFICATION_REGISTRY_UNAVAILABLE")
    db.certificate = _certificate()
    assert score()["model_probability_publishable"] is True


def test_the_governed_scoring_contract_must_pass_too(monkeypatch):
    failed = SimpleNamespace(scoring_allowed=False, blockers=("SOURCE_SNAPSHOT_ID_REQUIRED",))
    monkeypatch.setattr(reader, "validate_governed_scoring_package", lambda package: failed)
    row, _ = _score(_certificate())
    _assert_research_hold(row, "NCAAB_CERTIFIED_PACKAGE_INVALID")
    assert "SOURCE_SNAPSHOT_ID_REQUIRED" in row["blockers"]


def test_ncaaf_does_not_read_this_certificate():
    db = _DB(base._tables("NCAAF"), _certificate())
    with pytest.raises(HTTPException) as caught:
        bridges.score_ncaaf_team_event_request(base._req("NCAAF"), event_api=base._api(db))
    assert caught.value.detail["code"] == "MODEL_UNAVAILABLE"
    assert "NCAAF_PROVIDER_IDENTITY_MISMATCH" in caught.value.detail["blockers"]
    assert "certificate_status" not in caught.value.detail
    assert "wow_v17_active_team_event_certification" not in [name for name, _ in db.calls]


def test_certified_row_is_still_held_by_the_dispatcher_guard_and_daily():
    bridges.install_team_event_bridge_runtime()
    result = bridges.score_registered_team_event_request(
        base._req("NCAAB"), event_api=base._api(_DB(_tables(), _certificate())), canonical_hydration_required=True)
    result = _annotate_probability_visibility(result)
    assert result["model_probability_publishable"] is True
    assert result["probability_visibility_status"] == "MODELED_HELD"
    assert evaluate_team_event_official_publication(result)["official_publication_allowed"] is False
    scan_row = {"official_event_id": base.CFG["NCAAB"]["request_event"], "sport": "NCAAB",
                "commence_time_utc": base.START.isoformat(), "home_team": base.CFG["NCAAB"]["home_name"],
                "away_team": base.CFG["NCAAB"]["away_name"], "bucket": "OTHER_GOVERNED_HOLD",
                "model_status": result["code"], "rank_eligible": False,
                "probability_publishable": False, "detail": result}
    (row,) = daily._build_cross_sport_terminal_rows([scan_row], set())
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=True)
    assert row["row_status"] == "HELD"
    assert compact["official_leaderboard_eligible"] is compact["probability_publishable"] is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
