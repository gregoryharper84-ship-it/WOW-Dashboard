from pathlib import Path


def _workflow_text() -> str:
    repo_root = Path(__file__).resolve().parents[2]
    return (repo_root / ".github/workflows/wow-v17-nhl-model-maintenance.yml").read_text()


def test_nhl_maintenance_mints_fresh_oidc_token_inside_retry_loop():
    text = _workflow_text()
    loop_pos = text.index("for attempt in range(20):")
    mint_call_pos = text.index("oidc_token = mint_oidc_token()")

    assert "def mint_oidc_token():" in text
    assert mint_call_pos > loop_pos
    assert text.count("oidc_token = mint_oidc_token()") == 1


def test_nhl_maintenance_keeps_fresh_token_401_as_hard_failure():
    text = _workflow_text()

    assert "if exc.code not in {404, 502, 503, 504}:" in text
    assert "401" not in text.split("if exc.code not in {404, 502, 503, 504}:", 1)[0].split("except urllib.error.HTTPError as exc:", 1)[-1]
    assert 'WOW_CAN_EXECUTE: "false"' in text
    assert 'WOW_DRY_RUN_ONLY: "true"' in text


def test_nhl_maintenance_workflow_prints_bounded_candidate_identity_receipt():
    text = _workflow_text()
    print_block = text.split("print(json.dumps({", 1)[1].split("}, sort_keys=True))", 1)[0]

    assert '"candidate_identity_receipt": payload.get("candidate_identity_receipt")' in print_block
    assert '"candidate_id": payload.get("candidate_id")' in print_block
    assert '"model_artifact_version": payload.get("model_artifact_version")' in print_block
    assert '"submitted_model_artifact_version": payload.get("submitted_model_artifact_version")' in print_block
    assert '"can_execute": False' in print_block
    assert "artifact_payload" not in print_block
    assert "calibrator_payload" not in print_block
    assert "feature_rows" not in print_block
