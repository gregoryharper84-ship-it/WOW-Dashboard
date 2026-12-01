import hashlib
import json
import shutil
from pathlib import Path

import pytest

from wow.governance.v17_evidence_verifier import verify_v17_producer_enrollment
from wow.scoring.offline_producer_registry import (
    DEFAULT_ENROLLMENT_MANIFEST,
    V17OfflinePropProducerRegistry,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _attested_provenance() -> dict:
    return {
        "offer_attestation": {
            "status": "VERIFIED",
            "source_id": "fixture-offer-source",
            "captured_at_utc": "2026-11-29T20:00:00+00:00",
        },
        "settlement_attestation": {
            "status": "VERIFIED",
            "source_id": "fixture-settlement-source",
            "captured_at_utc": "2026-11-29T21:00:00+00:00",
        },
        "source_rights": {
            "status": "AUTHORIZED",
            "receipt_id": "fixture-rights-receipt",
            "production_use_authorized": True,
        },
        "timestamp_attestation": {
            "status": "VERIFIED",
            "as_of_utc": "2026-11-29T19:59:00+00:00",
        },
    }


def _build_attested_enrollment_tree(tmp_path: Path) -> tuple[Path, Path]:
    """Test-only attested enrollment tree (not a production promotion)."""
    manifest_src = REPO_ROOT / DEFAULT_ENROLLMENT_MANIFEST
    manifest_data = json.loads(manifest_src.read_text())
    run_id = "wow_hist_20261129_nba_nfl"
    ds_dir = tmp_path / "datasets" / "wow_training_ready"
    ds_dir.mkdir(parents=True)
    receipt_outputs: dict[str, dict[str, str]] = {}

    for sport in ("nba", "nfl"):
        art_src = REPO_ROOT / manifest_data["sports"][sport]["artifact_path"]
        art_data = json.loads(art_src.read_text())
        for cfg in art_data["markets"].values():
            metrics = cfg.setdefault("holdout_metrics", {})
            if cfg.get("gate_passed"):
                metrics["line_eval_mode"] = "real_closing_lines"
        art_data["source_provenance"] = _attested_provenance()

        pq_path = ds_dir / f"wow_{sport}_train_{run_id}.parquet"
        pq_path.write_bytes(f"attested-fixture-{sport}-parquet".encode("utf-8"))
        pq_sha = hashlib.sha256(pq_path.read_bytes()).hexdigest()
        art_data["source_parquet_sha256"] = pq_sha
        art_data["source_run_id"] = run_id
        receipt_outputs[sport] = {"sha256": pq_sha}

        art_rel = Path("artifacts") / "offline_calibration" / f"{sport}_attested_v3.json"
        art_copy = tmp_path / art_rel
        art_copy.parent.mkdir(parents=True, exist_ok=True)
        art_copy.write_text(json.dumps(art_data))
        manifest_data["sports"][sport]["artifact_path"] = str(art_rel).replace("\\", "/")
        manifest_data["sports"][sport]["artifact_sha256"] = hashlib.sha256(
            art_copy.read_bytes()
        ).hexdigest()
        manifest_data["sports"][sport]["source_parquet_sha256"] = pq_sha
        manifest_data["sports"][sport]["source_run_id"] = run_id

    (ds_dir / f"feeder_receipt_{run_id}.json").write_text(
        json.dumps({"run_id": run_id, "outputs": receipt_outputs})
    )
    manifest_copy = tmp_path / DEFAULT_ENROLLMENT_MANIFEST
    manifest_copy.parent.mkdir(parents=True, exist_ok=True)
    manifest_copy.write_text(json.dumps(manifest_data))
    return tmp_path, manifest_copy


def test_committed_pseudo_line_manifest_is_rejected() -> None:
    """Owner P0: existing committed pseudo-line enrollment must fail closed."""
    report = verify_v17_producer_enrollment(
        manifest_path=REPO_ROOT / DEFAULT_ENROLLMENT_MANIFEST,
        repo_root=REPO_ROOT,
        verify_source_parquets=True,
    )
    assert report.enrolled is False
    assert report.can_execute is False
    assert report.terminal_authority == "V17_TERMINAL_REDUCER"
    assert report.status_code == "GOVERNANCE_VIOLATION"
    joined = " | ".join(report.errors)
    assert "pseudo_line_prior10g" in joined or "line_eval_mode" in joined
    assert "source_provenance" in joined or "offer_attestation" in joined


def test_attested_real_closing_line_fixture_enrolls(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    report = verify_v17_producer_enrollment(
        manifest_path=manifest,
        repo_root=root,
        verify_source_parquets=True,
    )
    assert report.enrolled is True
    assert report.status_code == "ENROLLED_VERIFIED"
    assert report.producer_id == "wow_offline_calibrator_v3"
    assert report.can_execute is False
    assert report.terminal_authority == "V17_TERMINAL_REDUCER"
    assert len(report.verified_markets["nba"]) == 11
    assert len(report.verified_markets["nfl"]) == 7
    assert "player-fta" in report.held_markets["nba"]
    assert report.held_markets["nfl"] == []
    assert report.errors == []


def test_held_market_player_fta_is_blocked(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    registry = V17OfflinePropProducerRegistry(repo_root=root, manifest_path=manifest)
    with pytest.raises(PermissionError, match="HOLD_FAILED_GATE"):
        registry.score_prop_for_v17(
            sport="nba",
            market="player-fta",
            features={
                "prior_5g_avg": 5.0,
                "prior_10g_avg": 4.8,
                "prior_5g_minutes": 32.0,
                "prior_5g_fga": 14.0,
                "is_home": 1,
                "pm_zone_edge": 0.0,
            },
            line=4.5,
        )


def test_tampered_artifact_sha256_fails_verification(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    manifest_data = json.loads(manifest.read_text())
    nba_art = root / manifest_data["sports"]["nba"]["artifact_path"]
    nba_art.write_text(nba_art.read_text() + " ")

    report = verify_v17_producer_enrollment(
        manifest_path=manifest,
        repo_root=root,
        verify_source_parquets=False,
    )
    assert report.enrolled is False
    assert report.status_code == "EVIDENCE_CHECKSUM_MISMATCH"
    assert any("Artifact SHA-256 mismatch" in e for e in report.errors)


def test_can_execute_true_triggers_governance_violation(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    manifest_data = json.loads(manifest.read_text())
    manifest_data["can_execute"] = True
    bad_manifest = tmp_path / "bad_manifest.json"
    bad_manifest.write_text(json.dumps(manifest_data))

    report = verify_v17_producer_enrollment(
        manifest_path=bad_manifest,
        repo_root=root,
        verify_source_parquets=False,
    )
    assert report.enrolled is False
    assert report.status_code == "GOVERNANCE_VIOLATION"
    assert any("can_execute" in e for e in report.errors)


def test_end_to_end_dry_run_scoring_handshake(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    registry = V17OfflinePropProducerRegistry(repo_root=root, manifest_path=manifest)

    nba_payload = registry.score_prop_for_v17(
        sport="nba",
        market="player-points",
        features={
            "prior_5g_avg": 24.4,
            "prior_10g_avg": 21.1,
            "prior_5g_minutes": 33.9,
            "prior_5g_fga": 13.3,
            "is_home": 1,
            "opp_overall_def_edge": 0.5,
            "pm_zone_edge": 0.50,
        },
        line=20.5,
    )
    assert nba_payload["producer_id"] == "wow_offline_calibrator_v3"
    assert nba_payload["evidence_status"] == "ENROLLED_VERIFIED"
    assert nba_payload["can_execute"] is False
    assert nba_payload["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert nba_payload["gate_status"] == "CERTIFIED_CANDIDATE"

    nfl_payload = registry.score_prop_for_v17(
        sport="nfl",
        market="passing-yards",
        features={
            "prior_5g_avg": 265.0,
            "prior_10g_avg": 252.0,
            "prior_4g_opp_share": 1.85,
            "prior_4g_target_carry_share": 0.0,
            "opp_overall_def_edge": 0.25,
        },
        line=245.5,
    )
    assert nfl_payload["producer_id"] == "wow_offline_calibrator_v3"
    assert nfl_payload["evidence_status"] == "ENROLLED_VERIFIED"
    assert nfl_payload["can_execute"] is False
    assert nfl_payload["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert nfl_payload["gate_status"] == "CERTIFIED_CANDIDATE"


def test_v17_engine_hook_resolves_offline_calibrator_v3(tmp_path: Path) -> None:
    import sys

    root, _manifest = _build_attested_enrollment_tree(tmp_path)
    engine_root = REPO_ROOT / "artifacts" / "wow-engine"
    if str(engine_root) not in sys.path:
        sys.path.insert(0, str(engine_root))

    from v17.team_event_bridge_runtime import (
        offline_prop_producer_health,
        score_offline_prop_via_v17,
    )

    # Attested tree writes DEFAULT_ENROLLMENT_MANIFEST under tmp root.
    health = offline_prop_producer_health(repo_root=root)
    assert health["producer_id"] == "wow_offline_calibrator_v3"
    assert health["enrolled"] is True
    assert health["status_code"] == "ENROLLED_VERIFIED"
    assert health["can_execute"] is False
    assert health["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert len(health["verified_markets"]["nba"]) == 11
    assert len(health["verified_markets"]["nfl"]) == 7

    scored = score_offline_prop_via_v17(
        sport="nba",
        market="player-points",
        features={
            "prior_5g_avg": 24.4,
            "prior_10g_avg": 21.1,
            "prior_5g_minutes": 33.9,
            "prior_5g_fga": 13.3,
            "is_home": 1,
            "opp_overall_def_edge": 0.5,
            "pm_zone_edge": 0.50,
        },
        line=20.5,
        repo_root=root,
    )
    assert scored["producer_id"] == "wow_offline_calibrator_v3"
    assert scored["evidence_status"] == "ENROLLED_VERIFIED"
    assert scored["can_execute"] is False
    assert scored["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_v17_score_path_requires_complete_features_http_422(tmp_path: Path) -> None:
    """P0-2: V17 bridge hard-wires require_complete_features=True → 422 on null/missing."""
    import sys

    from fastapi import HTTPException

    root, _manifest = _build_attested_enrollment_tree(tmp_path)
    engine_root = REPO_ROOT / "artifacts" / "wow-engine"
    if str(engine_root) not in sys.path:
        sys.path.insert(0, str(engine_root))

    from v17.team_event_bridge_runtime import score_offline_prop_via_v17

    incomplete = {
        "prior_5g_avg": 24.4,
        "prior_10g_avg": 21.1,
        "prior_5g_minutes": 33.9,
        # prior_5g_fga intentionally absent
        "is_home": 1,
        "opp_overall_def_edge": 0.5,
        "pm_zone_edge": 0.50,
    }
    with pytest.raises(HTTPException) as exc_info:
        score_offline_prop_via_v17(
            sport="nba",
            market="player-points",
            features=incomplete,
            line=20.5,
            repo_root=root,
        )
    assert exc_info.value.status_code == 422
    assert "OFFLINE_PROP_MISSING_INPUT" in str(exc_info.value.detail)


def test_verify_source_parquets_and_feeder_receipt_required(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    # Delete feeder receipt → must HOLD even with Parquet present.
    run_id = "wow_hist_20261129_nba_nfl"
    (root / "datasets" / "wow_training_ready" / f"feeder_receipt_{run_id}.json").unlink()
    report = verify_v17_producer_enrollment(
        manifest_path=manifest,
        repo_root=root,
        verify_source_parquets=True,
    )
    assert report.enrolled is False
    assert report.status_code == "EVIDENCE_CHECKSUM_MISMATCH"
    assert any("Feeder receipt missing" in e for e in report.errors)


def test_fastapi_offline_prop_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    root, _manifest = _build_attested_enrollment_tree(tmp_path)
    engine_root = REPO_ROOT / "artifacts" / "wow-engine"
    if str(engine_root) not in sys.path:
        sys.path.insert(0, str(engine_root))

    from v17.offline_prop_routes import install_offline_prop_routes

    from api_prod import _require_action_api_key

    monkeypatch.setenv("WOW_ACTION_API_KEY", "offline-prop-test-key")
    monkeypatch.setenv("WOW_MCP_ACCEPTANCE_AUTH_ENABLED", "0")
    app = FastAPI()
    install_offline_prop_routes(app, auth_dependency=_require_action_api_key, repo_root=root)
    client = TestClient(app)
    health_path = "/api/v17/offline-props/health"
    score_path = "/api/v17/offline-props/score"
    fixture = {"sport": "nba", "market": "player-points", "line": 20.5, "features": {}}
    for headers in ({}, {"Authorization": "Bearer invalid-test-key"}):
        assert client.get(health_path, headers=headers).status_code == 401
        assert client.post(score_path, json=fixture, headers=headers).status_code == 401
    client.headers.update({"Authorization": "Bearer offline-prop-test-key"})

    h = client.get(health_path)
    assert h.status_code == 200
    h_json = h.json()
    assert h_json["enrolled"] is True
    assert h_json["status_code"] == "ENROLLED_VERIFIED"
    assert h_json["can_execute"] is False
    assert h_json["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert len(h_json["verified_markets"]["nba"]) == 11
    assert len(h_json["verified_markets"]["nfl"]) == 7
    assert "player-fta" in h_json["held_markets"]["nba"]

    r_ok = client.post(
        "/api/v17/offline-props/score",
        json={
            "sport": "nba",
            "market": "player-points",
            "line": 20.5,
            "features": {
                "prior_5g_avg": 24.4,
                "prior_10g_avg": 21.1,
                "prior_5g_minutes": 33.9,
                "prior_5g_fga": 13.3,
                "is_home": 1,
                "opp_overall_def_edge": 0.5,
                "pm_zone_edge": 0.50,
            },
        },
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["producer_id"] == "wow_offline_calibrator_v3"
    assert body["distribution"] == "ridge_gamma"
    assert body["can_execute"] is False
    assert body["terminal_authority"] == "V17_TERMINAL_REDUCER"

    r_nfl = client.post(score_path, json={
        "sport": "nfl", "market": "passing-yards", "line": 245.5,
        "features": {"prior_5g_avg": 265.0, "prior_10g_avg": 252.0,
                     "prior_4g_opp_share": 1.85, "prior_4g_target_carry_share": 0.0,
                     "opp_overall_def_edge": 0.25},
    })
    assert r_nfl.status_code == 200
    assert r_nfl.json()["distribution"] == "ridge_hetero_normal"
    assert r_nfl.json()["can_execute"] is False
    assert r_nfl.json()["terminal_authority"] == "V17_TERMINAL_REDUCER"

    r_held = client.post(
        "/api/v17/offline-props/score",
        json={"sport": "nba", "market": "player-fta", "line": 6.5, "features": {"prior_10g_avg": 4.8}},
    )
    assert r_held.status_code == 403

    r_missing = client.post(
        score_path,
        json={
            "sport": "nba",
            "market": "player-points",
            "line": 20.5,
            "features": {
                "prior_5g_avg": 24.4,
                "prior_10g_avg": 21.1,
                "prior_5g_minutes": None,
                "prior_5g_fga": 13.3,
                "is_home": 1,
                "opp_overall_def_edge": 0.5,
                "pm_zone_edge": 0.50,
            },
        },
    )
    assert r_missing.status_code == 422
    assert "OFFLINE_PROP_MISSING_INPUT" in r_missing.json()["detail"]

    for raw in (
        '{"sport":"nba","market":"player-points","line":1e309,"features":{}}',
        '{"sport":"nba","market":"player-points","line":20.5,"features":{"prior_5g_avg":1e309}}',
        '{"sport":"nba","market":"player-points","line":20.5,"features":{"prior_5g_avg":-1e309}}',
    ):
        result = client.post(score_path, content=raw, headers={"Content-Type": "application/json"})
        assert result.status_code == 422, result.text
    for sport, market, line in (("nba", "player-points", 20), ("nfl", "passing-yards", 245)):
        result = client.post(score_path, json={"sport": sport, "market": market, "line": line})
        assert result.status_code == 422
        assert result.json()["detail"] == "OFFLINE_PROP_SETTLEMENT_LINE_UNSUPPORTED"


@pytest.mark.parametrize("failure", ["missing", "checksum", "source"])
def test_offline_health_preserves_failed_enrollment(tmp_path, monkeypatch, failure):
    import sys
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.syspath_prepend(str(REPO_ROOT / "artifacts" / "wow-engine"))
    from api_prod import _require_action_api_key
    from v17.offline_prop_routes import install_offline_prop_routes

    monkeypatch.setenv("WOW_ACTION_API_KEY", "offline-prop-test-key")
    monkeypatch.setenv("WOW_MCP_ACCEPTANCE_AUTH_ENABLED", "0")
    if failure == "missing":
        root = tmp_path
    elif failure == "checksum":
        root, manifest = _build_attested_enrollment_tree(tmp_path)
        manifest_data = json.loads(manifest.read_text())
        art = root / manifest_data["sports"]["nba"]["artifact_path"]
        art.write_bytes(art.read_bytes() + b" ")
    else:  # source — parquet present but hash wrong / receipt mismatch
        root, manifest = _build_attested_enrollment_tree(tmp_path)
        pq = next((root / "datasets" / "wow_training_ready").glob("wow_nba_train_*.parquet"))
        pq.write_bytes(b"tampered-parquet-bytes")

    app = FastAPI()
    install_offline_prop_routes(app, auth_dependency=_require_action_api_key, repo_root=root)
    client = TestClient(app, headers={"Authorization": "Bearer offline-prop-test-key"})
    health = client.get("/api/v17/offline-props/health")
    assert health.status_code == 200
    report = health.json()
    assert report["enrolled"] is False
    assert report["status_code"] == (
        "PRODUCER_NOT_ENROLLED" if failure == "missing" else "EVIDENCE_CHECKSUM_MISMATCH"
    )
    assert report["errors"]
    assert report["can_execute"] is False
    assert report["terminal_authority"] == "V17_TERMINAL_REDUCER"
    score = client.post("/api/v17/offline-props/score", json={"sport": "nba", "market": "player-points", "line": 20.5})
    assert score.status_code == 503


def test_openapi_schema_exposes_offline_prop_operations() -> None:
    import yaml

    schema_path = REPO_ROOT / "artifacts" / "wow-engine" / "v17" / "openapi.wow-betting-engine.v17.yaml"
    spec = yaml.safe_load(schema_path.read_text())

    health_op = spec["paths"]["/api/v17/offline-props/health"]["get"]
    assert health_op["operationId"] == "getWowV17OfflinePropsHealth"
    assert health_op["x-openai-isConsequential"] is False
    assert health_op["security"] == [{"actionBearer": []}]
    assert "401" in health_op["responses"]

    score_op = spec["paths"]["/api/v17/offline-props/score"]["post"]
    assert score_op["operationId"] == "scoreWowV17OfflineProp"
    assert score_op["x-openai-isConsequential"] is False
    assert score_op["security"] == [{"actionBearer": []}]
    assert "401" in score_op["responses"]
    assert "403" in score_op["responses"]

    schemas = spec["components"]["schemas"]
    assert schemas["OfflinePropHealthResponse"]["properties"]["can_execute"]["enum"] == [False]
    assert schemas["OfflinePropHealthResponse"]["properties"]["terminal_authority"]["enum"] == [
        "V17_TERMINAL_REDUCER"
    ]
    assert schemas["OfflinePropScoreResponse"]["properties"]["can_execute"]["enum"] == [False]
    assert schemas["OfflinePropScoreResponse"]["properties"]["terminal_authority"]["enum"] == [
        "V17_TERMINAL_REDUCER"
    ]


def test_default_registry_rejects_committed_pseudo_manifest() -> None:
    report = V17OfflinePropProducerRegistry.verify_enrollment(repo_root=REPO_ROOT)
    assert report.enrolled is False
    assert report.can_execute is False
    with pytest.raises(RuntimeError, match="failed V17 enrollment"):
        V17OfflinePropProducerRegistry(repo_root=REPO_ROOT)
