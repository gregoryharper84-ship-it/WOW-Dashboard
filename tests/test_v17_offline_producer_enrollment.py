import hashlib
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from wow.governance.v17_evidence_verifier import (
    SourceProvenanceVerification,
    verify_v17_producer_enrollment,
)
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


def _test_only_source_provenance_verifier(
    sport: str,
    raw_provenance: dict,
    source_run_id: str,
    source_parquet_sha256: str,
) -> SourceProvenanceVerification:
    """Synthetic test double only; never wired into production runtime."""
    payload_sha = hashlib.sha256(
        json.dumps(dict(raw_provenance), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return SourceProvenanceVerification(
        verified=True,
        verifier_id="TEST_ONLY_NOT_PRODUCTION",
        receipt_id=f"test-only-receipt-{sport}",
        source_capture_attestation_id=f"test-only-capture-{sport}",
        rights_approval_id=f"test-only-rights-{sport}",
        training_use_authorized=True,
        production_use_authorized=True,
        unresolved_upstream_rights=False,
        offer_settlement_manifest_sha256="c" * 64,
        offer_count=1,
        settlement_count=1,
        source_run_id=source_run_id,
        source_parquet_sha256=source_parquet_sha256,
        source_provenance_payload_sha256=payload_sha,
        source_snapshot_sha256="a" * 64,
        feature_payload_sha256="b" * 64,
        captured_at_utc="2026-11-29T19:59:00+00:00",
        event_start_time_utc="2026-11-29T20:30:00+00:00",
        verified_at_utc="2026-11-29T21:00:00+00:00",
    )


def _build_attested_enrollment_tree(tmp_path: Path) -> tuple[Path, Path]:
    """Synthetic test-only provenance fixture; not production evidence or authorization."""
    manifest_src = REPO_ROOT / DEFAULT_ENROLLMENT_MANIFEST
    manifest_data = json.loads(manifest_src.read_text())
    run_id = "wow_hist_20261129_nba_nfl"
    ds_dir = tmp_path / "datasets" / "wow_training_ready"
    ds_dir.mkdir(parents=True)
    receipt_outputs: dict[str, dict] = {}

    for sport in ("nba", "nfl"):
        art_src = REPO_ROOT / manifest_data["sports"][sport]["artifact_path"]
        art_data = json.loads(art_src.read_text())
        for cfg in art_data["markets"].values():
            metrics = cfg.setdefault("holdout_metrics", {})
            if cfg.get("gate_passed"):
                metrics["line_eval_mode"] = "real_closing_lines"

        raw_provenance = _attested_provenance()
        pq_path = ds_dir / f"wow_{sport}_train_{run_id}.parquet"
        pq_path.write_bytes(f"test-only-fixture-{sport}-parquet".encode("utf-8"))
        pq_sha = hashlib.sha256(pq_path.read_bytes()).hexdigest()
        verification = _test_only_source_provenance_verifier(
            sport, raw_provenance, run_id, pq_sha
        )
        art_data["source_provenance"] = asdict(verification)
        art_data["source_parquet_sha256"] = pq_sha
        art_data["source_run_id"] = run_id
        receipt_outputs[sport] = {
            "sha256": pq_sha,
            "source_provenance": raw_provenance,
        }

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


def test_test_only_verifier_exercises_real_line_enrollment_contract(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    report = verify_v17_producer_enrollment(
        manifest_path=manifest,
        repo_root=root,
        verify_source_parquets=True,
        source_provenance_verifier=_test_only_source_provenance_verifier,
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



def test_self_asserted_source_provenance_is_rejected_without_trusted_verifier(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    report = verify_v17_producer_enrollment(
        manifest_path=manifest,
        repo_root=root,
        verify_source_parquets=True,
    )
    assert report.enrolled is False
    assert report.status_code == "GOVERNANCE_VIOLATION"
    assert report.can_execute is False
    assert any("OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED" in error for error in report.errors)


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (
            lambda v: v.__class__(**{**v.__dict__, "production_use_authorized": False}),
            "do not authorize production use",
        ),
        (
            lambda v: v.__class__(**{**v.__dict__, "training_use_authorized": False}),
            "do not authorize model training",
        ),
        (
            lambda v: v.__class__(**{**v.__dict__, "unresolved_upstream_rights": True}),
            "unresolved upstream rights",
        ),
        (
            lambda v: v.__class__(**{**v.__dict__, "source_parquet_sha256": "0" * 64}),
            "source_parquet_sha256 does not match artifact",
        ),
        (
            lambda v: v.__class__(
                **{
                    **v.__dict__,
                    "captured_at_utc": "2026-11-29T21:00:00+00:00",
                    "event_start_time_utc": "2026-11-29T20:30:00+00:00",
                }
            ),
            "strictly pre-event",
        ),
        (
            lambda v: v.__class__(**{**v.__dict__, "verified": False}),
            "did not authenticate source provenance",
        ),
    ],
)
def test_trusted_verifier_rejects_non_authorizing_or_mismatched_receipts(
    tmp_path: Path, mutate, needle: str
) -> None:
    """Negative contract: pending/unapproved rights, forged hashes, post-start capture HOLD."""
    root, manifest = _build_attested_enrollment_tree(tmp_path)

    def bad_verifier(sport, raw_provenance, source_run_id, source_parquet_sha256):
        good = _test_only_source_provenance_verifier(
            sport, raw_provenance, source_run_id, source_parquet_sha256
        )
        return mutate(good)

    report = verify_v17_producer_enrollment(
        manifest_path=manifest,
        repo_root=root,
        verify_source_parquets=True,
        source_provenance_verifier=bad_verifier,
    )
    assert report.enrolled is False
    assert report.status_code == "GOVERNANCE_VIOLATION"
    assert report.can_execute is False
    assert any(needle in error for error in report.errors)


def test_artifact_hand_edited_provenance_does_not_enroll(tmp_path: Path) -> None:
    """Hand-edited artifact provenance must not enroll even with a trusted verifier."""
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    manifest_data = json.loads(manifest.read_text())
    art_path = root / manifest_data["sports"]["nba"]["artifact_path"]
    art = json.loads(art_path.read_text())
    art["source_provenance"]["receipt_id"] = "hand-edited-forged-receipt"
    art_path.write_text(json.dumps(art))
    manifest_data["sports"]["nba"]["artifact_sha256"] = hashlib.sha256(
        art_path.read_bytes()
    ).hexdigest()
    manifest.write_text(json.dumps(manifest_data))

    report = verify_v17_producer_enrollment(
        manifest_path=manifest,
        repo_root=root,
        verify_source_parquets=True,
        source_provenance_verifier=_test_only_source_provenance_verifier,
    )
    assert report.enrolled is False
    assert report.status_code == "GOVERNANCE_VIOLATION"
    assert any(
        "artifact provenance receipt does not match trusted verifier readback" in e
        for e in report.errors
    )


def test_held_market_player_fta_is_blocked(tmp_path: Path) -> None:
    root, manifest = _build_attested_enrollment_tree(tmp_path)
    registry = V17OfflinePropProducerRegistry(
        repo_root=root, manifest_path=manifest,
        source_provenance_verifier=_test_only_source_provenance_verifier,
    )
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
        source_provenance_verifier=_test_only_source_provenance_verifier,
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
    registry = V17OfflinePropProducerRegistry(
        repo_root=root,
        manifest_path=manifest,
        source_provenance_verifier=_test_only_source_provenance_verifier,
    )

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
    health = offline_prop_producer_health(
        repo_root=root, source_provenance_verifier=_test_only_source_provenance_verifier
    )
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
        source_provenance_verifier=_test_only_source_provenance_verifier,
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
            source_provenance_verifier=_test_only_source_provenance_verifier,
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
        source_provenance_verifier=_test_only_source_provenance_verifier,
    )
    assert report.enrolled is False
    assert report.status_code == "GOVERNANCE_VIOLATION"
    assert any("Feeder receipt missing" in e for e in report.errors)


def test_fastapi_offline_prop_routes_fail_closed_without_trusted_source_verifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    root, _manifest = _build_attested_enrollment_tree(tmp_path)
    engine_root = REPO_ROOT / "artifacts" / "wow-engine"
    if str(engine_root) not in sys.path:
        sys.path.insert(0, str(engine_root))

    from api_prod import _require_action_api_key
    from v17.offline_prop_routes import install_offline_prop_routes

    monkeypatch.setenv("WOW_ACTION_API_KEY", "offline-prop-test-key")
    monkeypatch.setenv("WOW_MCP_ACCEPTANCE_AUTH_ENABLED", "0")
    app = FastAPI()
    install_offline_prop_routes(app, auth_dependency=_require_action_api_key, repo_root=root)
    client = TestClient(app)

    unauthenticated = client.get("/api/v17/offline-props/health")
    assert unauthenticated.status_code == 401

    headers = {"Authorization": "Bearer offline-prop-test-key"}
    health = client.get("/api/v17/offline-props/health", headers=headers)
    assert health.status_code == 200
    report = health.json()
    assert report["enrolled"] is False
    assert report["status_code"] == "GOVERNANCE_VIOLATION"
    assert any("OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED" in e for e in report["errors"])
    assert report["can_execute"] is False
    assert report["terminal_authority"] == "V17_TERMINAL_REDUCER"

    score = client.post(
        "/api/v17/offline-props/score",
        json={"sport": "nba", "market": "player-points", "line": 20.5},
        headers=headers,
    )
    assert score.status_code == 503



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
    # Production routes never inject the test-only provenance verifier, so
    # non-missing trees fail closed as GOVERNANCE_VIOLATION (trusted verifier absent).
    assert report["status_code"] == (
        "PRODUCER_NOT_ENROLLED" if failure == "missing" else "GOVERNANCE_VIOLATION"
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
