"""Disposable fit → persist → bind → replay → receipt readback.

Uses an in-memory corpus only. Production artifacts are never read for writes,
never backfilled, and never treated as bound merely because a SHADOW row exists.
"""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

import basketball_specialist_pipeline as pipeline
from nba_fit_corpus_window import NBA_SEASON_RESET_LAST3_SEASONS, NBA_STD_LAST3_SEASONS
from tests import test_nba_w3std_model_link_e2e as link
from tests.test_nba_w3std_model_link_e2e import (
    ARTIFACT_TABLE,
    CALIBRATOR_TABLE,
    CERTIFICATION_TABLE,
    EXISTING_VERSION,
    NEW_ARTIFACT_ID,
    NEW_CALIBRATOR_ID,
    _FakeDB,
    _artifact_row,
    _existing_artifact_sentinel,
    _feature_rows,
    _season,
)
from v17.nba_team_event_certification_replay import (
    load_governed_corpus,
    ordered_corpus_manifest_sha256,
)
from v17.basketball_shared_artifact_binding import (
    WNBA_BINDING_BLOCKER,
    artifact_binding_is_complete,
    bind_fitted_candidate_identity,
    evaluate_artifact_runtime_readiness,
    inventory_binding_state,
    read_candidate_certification_receipt,
)
from v17.nba_candidate_binding_producer import (
    build_candidate_binding_payload,
    persist_candidate_corpus_binding,
)
from v17.nba_candidate_forward_shadow import (
    NBACandidateForwardShadowError,
    _require_candidate_binding,
)

_CHECKSUM_FIELDS = (
    "sport",
    "model_family",
    "model_artifact_version",
    "feature_schema_version",
    "feature_names",
    "intercept",
    "coefficients",
    "means",
    "scales",
)


@pytest.fixture(autouse=True)
def _pin_w3std_fit_regime(monkeypatch):
    """These fixtures load and assert the W3STD window, so pin the fit to it."""
    monkeypatch.setattr(pipeline, "FIT_CORPUS_REGIMES", {"NBA": NBA_STD_LAST3_SEASONS})


def _nba_fixture(*, missing_start: bool = False):
    legacy = _season(2023)
    window = [row for season in (2024, 2025, 2026) for row in _season(season)]
    games = copy.deepcopy(legacy + window)
    if missing_start:
        games[-1]["scheduled_start_utc"] = None
    stored_features = _feature_rows(legacy + window)
    existing = _existing_artifact_sentinel()
    db = _FakeDB(
        {
            "wow_nba_training_games": games,
            "wow_nba_pregame_feature_rows": stored_features,
            ARTIFACT_TABLE: [existing],
            CALIBRATOR_TABLE: [],
            CERTIFICATION_TABLE: [],
        }
    )
    return db, copy.deepcopy(existing)


def test_disposable_nba_fit_persists_binds_replays_and_reads_receipt():
    db, existing_snapshot = _nba_fixture()
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    checksum = _artifact_row(db, version)["artifact_checksum"]

    assert fit["can_execute"] is False
    assert fit["candidate_corpus_binding"]["can_execute"] is False
    assert fit["candidate_corpus_binding"]["status"] == "BINDING_PERSISTED"
    assert fit["candidate_corpus_binding"]["runtime_ready"] is True
    bound = _artifact_row(db, version)
    assert bound["calibrator_id"] == NEW_CALIBRATOR_ID
    assert artifact_binding_is_complete(bound) is True
    assert evaluate_artifact_runtime_readiness(bound)["runtime_ready"] is True
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    retry = persist_candidate_corpus_binding(db, version)
    assert retry["status"] == "BINDING_ALREADY_PERSISTED"
    assert retry["persisted"] is False
    rebound = bind_fitted_candidate_identity(
        db, sport="NBA", model_artifact_version=version, artifact_checksum=checksum
    )
    assert rebound["status"] == "BINDING_ALREADY_PERSISTED"
    assert rebound["rewrote_existing_rows"] is False

    receipt = read_candidate_certification_receipt(
        db, sport="NBA", model_artifact_version=version, artifact_checksum=checksum
    )
    assert receipt["receipt_readback"] is True
    assert receipt["can_execute"] is False
    assert receipt["probability_publishable"] is False
    assert receipt["binding"]["model_artifact_version"] == version
    assert receipt["binding"]["artifact_checksum"] == checksum
    assert receipt["replay"]["candidate_scoped_replay"] is True
    assert receipt["replay"]["can_execute"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot


def test_new_w3reset_fit_also_binds_at_persist_time(monkeypatch):
    """The daily W3RESET fit must also bind at persist time."""
    monkeypatch.setattr(link, "SEASON_DAYS", 90)
    monkeypatch.setattr(
        pipeline, "FIT_CORPUS_REGIMES", {"NBA": NBA_SEASON_RESET_LAST3_SEASONS}
    )
    db, existing_snapshot = _nba_fixture()
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]

    assert fit["fit_corpus_regime"]["tag"] == "W3RESET_2024_2026"
    assert fit["candidate_corpus_binding"]["status"] == "BINDING_PERSISTED"
    assert fit["candidate_corpus_binding"]["runtime_ready"] is True
    bound = _artifact_row(db, version)
    assert artifact_binding_is_complete(bound) is True
    assert evaluate_artifact_runtime_readiness(bound)["runtime_ready"] is True
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot


def _independent_artifact_readback(db, version: str) -> dict:
    """Re-read the persisted row without using the fit receipt as identity."""
    rows = (
        db.table(ARTIFACT_TABLE)
        .select(
            "artifact_id,sport,model_artifact_version,artifact_checksum,"
            "calibrator_id,ordered_corpus_manifest_sha256,artifact_payload,"
            "promoted,active"
        )
        .eq("sport", "NBA")
        .eq("model_artifact_version", version)
        .execute()
        .data
    )
    assert isinstance(rows, list) and len(rows) == 1, version
    return dict(rows[0])


def _recomputed_artifact_checksum(row: dict) -> str:
    payload = row["artifact_payload"]
    canonical = {field: payload[field] for field in _CHECKSUM_FIELDS}
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _assert_unbound_fit_cannot_be_scored_or_promoted(db, version: str, saved: dict, fit: dict) -> None:
    assert saved["promoted"] is False
    assert saved["active"] is False
    assert saved["calibrator_id"] is None
    assert saved["ordered_corpus_manifest_sha256"] is None
    assert evaluate_artifact_runtime_readiness(saved)["runtime_ready"] is False
    assert fit["promotion_attempted"] is False
    assert fit["persisted_status"] == "SHADOW"
    assert fit["can_execute"] is False

    surface = build_candidate_binding_payload(db, version)
    assert surface["bindings_complete"] is False
    assert surface["candidate"] is None
    assert surface["can_execute"] is False

    try:
        _require_candidate_binding(db, version)
        raise AssertionError("unbound completed fit was accepted for scoring")
    except NBACandidateForwardShadowError as exc:
        assert exc.typed_failure == "MODEL_INPUTS_INSUFFICIENT"

    receipt = read_candidate_certification_receipt(
        db,
        sport="NBA",
        model_artifact_version=version,
        artifact_checksum=saved["artifact_checksum"],
    )
    assert receipt["receipt_readback"] is False
    assert receipt["status"] == "HOLD"
    assert receipt["probability_publishable"] is False
    assert receipt["can_execute"] is False


def test_exact_head_insert_binding_independent_readback():
    """Exact-head insert→binding→independent readback of the four identity fields."""
    db, existing_snapshot = _nba_fixture()
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]

    inserted = _independent_artifact_readback(db, version)
    recomputed_checksum = _recomputed_artifact_checksum(inserted)
    games, features = load_governed_corpus(db, fit_regime=NBA_STD_LAST3_SEASONS)
    observed_manifest = ordered_corpus_manifest_sha256(games, features)
    calibrators = [
        row
        for row in db.tables[CALIBRATOR_TABLE]
        if row.get("model_artifact_version") == version
    ]
    assert len(calibrators) == 1

    receipt = read_candidate_certification_receipt(
        db,
        sport="NBA",
        model_artifact_version=version,
        artifact_checksum=recomputed_checksum,
    )

    assert inserted["artifact_id"] == NEW_ARTIFACT_ID
    assert inserted["artifact_checksum"] == recomputed_checksum
    assert inserted["calibrator_id"] == NEW_CALIBRATOR_ID
    assert inserted["calibrator_id"] == calibrators[0]["calibrator_id"]
    assert inserted["ordered_corpus_manifest_sha256"] == observed_manifest
    assert receipt["receipt_readback"] is True
    assert receipt["binding"]["model_artifact_id"] == inserted["artifact_id"]
    assert receipt["binding"]["artifact_checksum"] == recomputed_checksum
    assert receipt["binding"]["calibrator_id"] == inserted["calibrator_id"]
    assert receipt["binding"]["ordered_corpus_manifest_sha256"] == observed_manifest
    assert receipt["replay"]["can_execute"] is False
    assert inserted["promoted"] is False
    assert inserted["active"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot
    assert fit["can_execute"] is False


def test_failed_bind_cannot_be_scored_or_promoted_after_fit_completes():
    db, existing_snapshot = _nba_fixture(missing_start=True)
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    saved = _independent_artifact_readback(db, version)

    assert fit["model_artifact_version"] == version
    assert fit["persisted_status"] == "SHADOW"
    assert fit["candidate_corpus_binding"]["status"] == "HOLD"
    assert fit["candidate_corpus_binding"]["code"] == "CANDIDATE_CORPUS_EVENT_START_MISSING"
    assert saved["artifact_id"] == NEW_ARTIFACT_ID
    assert saved["artifact_checksum"] == _recomputed_artifact_checksum(saved)
    _assert_unbound_fit_cannot_be_scored_or_promoted(db, version, saved, fit)
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot


def test_old_unbound_w3std_candidate_is_not_linked_by_this_repair():
    old = {
        "artifact_id": "5dd36485-a6df-4ca4-ad65-9b7c973a8443",
        "sport": "NBA",
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261220T174334Z",
        "artifact_checksum": "1d54692b3a01ed92913ed168dd19ea01d4ff35594b07a7fe7b5c6d2bd853e199",
        "calibrator_id": None,
        "ordered_corpus_manifest_sha256": None,
        "promoted": False,
        "active": False,
    }
    db, existing_snapshot = _nba_fixture()
    db.tables[ARTIFACT_TABLE].append(copy.deepcopy(old))
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)

    persisted_old = _independent_artifact_readback(
        db, "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261220T174334Z"
    )
    assert persisted_old == old
    assert evaluate_artifact_runtime_readiness(persisted_old)["runtime_ready"] is False
    assert fit["candidate_corpus_binding"]["model_artifact_version"] != old["model_artifact_version"]
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot
    assert fit["can_execute"] is False


def test_bind_retry_succeeds_after_missing_event_start_is_restored():
    db, existing_snapshot = _nba_fixture(missing_start=True)
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    checksum = _artifact_row(db, version)["artifact_checksum"]

    assert fit["candidate_corpus_binding"]["status"] == "HOLD"
    assert fit["candidate_corpus_binding"]["code"] == "CANDIDATE_CORPUS_EVENT_START_MISSING"
    unbound = _artifact_row(db, version)
    assert unbound["calibrator_id"] is None
    assert unbound["ordered_corpus_manifest_sha256"] is None
    assert evaluate_artifact_runtime_readiness(unbound)["runtime_ready"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    for row in db.tables["wow_nba_training_games"]:
        if not row.get("scheduled_start_utc"):
            row["scheduled_start_utc"] = f"{row['game_date']}T23:00:00Z"

    retry = bind_fitted_candidate_identity(
        db, sport="NBA", model_artifact_version=version, artifact_checksum=checksum
    )
    assert retry["status"] == "BINDING_PERSISTED", retry
    assert artifact_binding_is_complete(_artifact_row(db, version)) is True
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot


def test_failed_binding_write_does_not_rewrite_existing_rows():
    db, existing_snapshot = _nba_fixture()
    original_execute = db.table(ARTIFACT_TABLE).execute.__func__

    def dropping_execute(query):
        result = original_execute(query)
        if query._update is not None:
            for row in db.tables.get(query.table_name, []):
                if row.get("model_artifact_version") != EXISTING_VERSION:
                    for key in query._update:
                        row[key] = None
        return result

    from tests.test_nba_w3std_model_link_e2e import _FakeQuery

    _FakeQuery.execute = dropping_execute
    try:
        fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    finally:
        _FakeQuery.execute = original_execute

    version = fit["model_artifact_version"]
    assert fit["candidate_corpus_binding"]["status"] == "HOLD"
    assert fit["candidate_corpus_binding"]["code"] == "CANDIDATE_BINDING_PERSIST_VERIFY_FAILED"
    new_row = _independent_artifact_readback(db, version)
    _assert_unbound_fit_cannot_be_scored_or_promoted(db, version, new_row, fit)
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot
    assert fit["can_execute"] is False


def test_checksum_mismatch_refuses_to_bind_or_rewrite():
    db, existing_snapshot = _nba_fixture()
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    receipt = bind_fitted_candidate_identity(
        db,
        sport="NBA",
        model_artifact_version=version,
        artifact_checksum="0" * 64,
    )
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "CANDIDATE_ARTIFACT_NOT_FOUND"
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot
    assert receipt["can_execute"] is False


def test_wnba_binding_stays_fail_closed_and_does_not_reuse_nba_coefficients():
    wnba_rows = [
        {
            "artifact_id": f"wnba-{index:03d}",
            "sport": "WNBA",
            "model_artifact_version": f"WNBA_TEAM_EVENT_LOGISTIC_V1_{index:03d}",
            "artifact_checksum": "a" * 64,
            "calibrator_id": None,
            "ordered_corpus_manifest_sha256": None,
            "promoted": False,
            "active": False,
        }
        for index in range(211)
    ]
    inventory = inventory_binding_state(wnba_rows)
    assert inventory["rows_in"] == 211
    assert inventory["bound"] == 0
    assert inventory["unbound"] == 211
    assert inventory["unbound_treated_as_bound"] == 0
    assert all(evaluate_artifact_runtime_readiness(row)["runtime_ready"] is False for row in wnba_rows)
    assert all(
        WNBA_BINDING_BLOCKER in evaluate_artifact_runtime_readiness(row)["blockers"]
        for row in wnba_rows
    )

    nba_bound = _existing_artifact_sentinel()
    mixed = inventory_binding_state([*wnba_rows, nba_bound])
    assert mixed["bound"] == 1
    assert mixed["unbound"] == 211

    hold = bind_fitted_candidate_identity(
        object(),
        sport="WNBA",
        model_artifact_version="WNBA_TEAM_EVENT_LOGISTIC_V1_TEST",
        artifact_checksum="b" * 64,
    )
    assert hold["status"] == "HOLD"
    assert hold["code"] == WNBA_BINDING_BLOCKER
    assert hold["nba_coefficients_reused"] is False
    assert hold["can_execute"] is False

    receipt = read_candidate_certification_receipt(
        object(),
        sport="WNBA",
        model_artifact_version="WNBA_TEAM_EVENT_LOGISTIC_V1_TEST",
        artifact_checksum="b" * 64,
    )
    assert receipt["receipt_readback"] is False
    assert receipt["code"] == WNBA_BINDING_BLOCKER
    assert receipt["can_execute"] is False


def test_unbound_nba_rows_are_not_runtime_ready():
    unbound = {
        "artifact_id": "5dd36485-a6df-4ca4-ad65-9b7c973a8443",
        "sport": "NBA",
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261220T174334Z",
        "artifact_checksum": "1d54692b3a01ed92913ed168dd19ea01d4ff35594b07a7fe7b5c6d2bd853e199",
        "calibrator_id": None,
        "ordered_corpus_manifest_sha256": None,
    }
    readiness = evaluate_artifact_runtime_readiness(unbound)
    assert readiness["runtime_ready"] is False
    assert "ARTIFACT_CALIBRATOR_UNBOUND" in readiness["blockers"]
    assert "CANDIDATE_CORPUS_MANIFEST_NOT_PERSISTED" in readiness["blockers"]
    inventory = inventory_binding_state([unbound, _existing_artifact_sentinel()])
    assert inventory["bound"] == 1
    assert inventory["unbound"] == 1
    assert inventory["can_execute"] is False


def test_receipt_readback_fails_closed_without_auth_fallback():
    class Denied:
        def table(self, _name):
            raise PermissionError("AUTH_REQUIRED")

    receipt = read_candidate_certification_receipt(
        Denied(),
        sport="NBA",
        model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261220T174334Z",
        artifact_checksum="1d54692b3a01ed92913ed168dd19ea01d4ff35594b07a7fe7b5c6d2bd853e199",
    )
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "CANDIDATE_BINDING_READ_FAILED"
    assert receipt["receipt_readback"] is False
    assert receipt["can_execute"] is False
