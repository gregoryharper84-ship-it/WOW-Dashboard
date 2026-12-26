from pathlib import Path

WORKFLOW = Path(__file__).parents[3] / ".github" / "workflows" / "wow-v17-ncaaf-ml-closure.yml"


def test_manual_candidate_is_exact_registry_verified_ncaaf_id():
    text = WORKFLOW.read_text()
    assert "2d64af71-ada6-4397-9794-0a125e17ed2e" in text
    assert "NCAAF_CANDIDATE_ID_NOT_VERIFIED_FOR_THIS_WORKFLOW" in text
    assert "87f4a425-7ae6-44fd-84a0-56aaf145d6af" not in text


def test_evidence_receipt_must_match_requested_candidate():
    text = WORKFLOW.read_text()
    assert 'if evidence.get("candidate_id") != candidate:' in text
    assert 'raise RuntimeError("NCAAF_CANDIDATE_ID_MISMATCH")' in text


def test_persisting_post_routes_are_not_retried():
    text = WORKFLOW.read_text()
    assert "def post(path):" in text
    assert "attempts=" not in text
    assert "time.sleep(" not in text


def test_certification_and_publication_remain_disabled():
    text = WORKFLOW.read_text()
    assert 'WOW_CAN_EXECUTE: "false"' in text
    assert 'WOW_DRY_RUN_ONLY: "true"' in text
    assert 'assert evidence.get("automatic_certification") is False' in text
    assert 'assert evidence.get("automatic_promotion") is False' in text
    assert 'assert evidence.get("probability_publishable") is False' in text
