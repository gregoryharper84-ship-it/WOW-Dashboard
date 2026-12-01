"""SI-20261130 B02–B08 external hold evaluator — evidence only, no live IO."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
V17 = ROOT / "v17"
SRC = V17 / "si_external_blocker_status.py"
FAILOVER = V17 / "engineering_provider_failover.py"
WORKFLOW = ROOT.parents[1] / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml"


def _load(name: str, path: Path):
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_b02_key_missing_without_secret_is_external_hold():
    m = _load("si_external_blocker_status", SRC)
    status = m.evaluate_b02_admission(
        provider_route={
            "action": "SURVIVAL",
            "provider": "deterministic",
            "reason": "CIRCUIT_BREAKER:OPENAI_API_KEY_MISSING:SECONDARY_UNAVAILABLE_OR_FAILED",
        },
        openai_key_present=False,
    )
    assert status.disposition == "EXTERNAL_HOLD"
    assert status.reason_code == "OPENAI_API_KEY_MISSING"
    assert status.enrollment_permitted is False
    assert status.can_execute is False


def test_b02_credential_restored_probe_is_code_probe_ready():
    m = _load("si_external_blocker_status", SRC)
    status = m.evaluate_b02_admission(
        provider_route={
            "action": "DISPATCH",
            "provider": "openai",
            "reason": "CREDENTIAL_RESTORED_PRIMARY_PROBE:OPENAI_API_KEY_MISSING",
        },
        openai_key_present=True,
    )
    assert status.disposition == "CODE_PROBE_READY"
    assert status.reason_code == "CREDENTIAL_RESTORED_PRIMARY_PROBE"


def test_b02_quota_survival_with_key_present_is_no_healthy_provider():
    m = _load("si_external_blocker_status", SRC)
    status = m.evaluate_b02_admission(
        provider_route={
            "action": "SURVIVAL",
            "provider": "deterministic",
            "reason": "CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED:SECONDARY_UNAVAILABLE_OR_FAILED",
        },
        openai_key_present=True,
    )
    assert status.disposition == "EXTERNAL_HOLD"
    assert status.reason_code == "NO_HEALTHY_ENGINEERING_PROVIDER"


def test_b03_missing_parquet_holds_even_if_team_games_exist_elsewhere():
    m = _load("si_external_blocker_status", SRC)
    status = m.evaluate_b03_nba_evidence(nba_prop_rows=0, source_parquet_present=False)
    assert status.disposition == "EXTERNAL_HOLD"
    assert status.reason_code == "NBA_SOURCE_PARQUET_ABSENT"


def test_b06_open_matchday_pending_independent_review():
    m = _load("si_external_blocker_status", SRC)
    status = m.evaluate_b06_open_matchday(
        review_status="PENDING_INDEPENDENT_REVIEW",
        production_use_authorized=False,
        unresolved_upstream_rights=True,
    )
    assert status.disposition == "EXTERNAL_HOLD"
    assert status.reason_code == "OPEN_MATCHDAY_PENDING_INDEPENDENT_REVIEW"


def test_b08_zero_attestations_hold():
    m = _load("si_external_blocker_status", SRC)
    status = m.evaluate_b08_capture_attestations(attestation_count=0)
    assert status.disposition == "EXTERNAL_HOLD"
    assert status.reason_code == "CAPTURE_ATTESTATIONS_ABSENT"


def test_aggregate_keeps_enrollment_hold_with_current_evidence():
    m = _load("si_external_blocker_status", SRC)
    report = m.evaluate_si_external_blockers(
        provider_route={
            "action": "SURVIVAL",
            "provider": "deterministic",
            "reason": "CIRCUIT_BREAKER:OPENAI_API_KEY_MISSING:SECONDARY_UNAVAILABLE_OR_FAILED",
        },
        openai_key_present=False,
        nba_prop_rows=0,
        source_parquet_present=False,
        open_matchday_rights={
            "review_status": "PENDING_INDEPENDENT_REVIEW",
            "production_use_authorized": False,
            "unresolved_upstream_rights": True,
        },
        attestation_count=0,
    )
    assert report["can_execute"] is False
    assert report["enrollment_hold"] is True
    assert report["enrollment_permitted"] is False
    assert "B02_WRITER_ADMISSION" in report["external_hold_ids"]
    assert "B03_NBA_PLAYER_EVIDENCE" in report["external_hold_ids"]
    assert "B06_SOCCER_PASSES_RIGHTS" in report["external_hold_ids"]
    assert "B08_SOURCE_RIGHTS_SETTLEMENT" in report["external_hold_ids"]


def test_credential_restored_probe_helper_excludes_auth_failed_and_quota():
    module = _load("engineering_provider_failover", FAILOVER)
    assert module.credential_restored_primary_probe(
        "OPENAI_API_KEY_MISSING", openai_key_present=True
    )
    assert not module.credential_restored_primary_probe(
        "OPENAI_API_AUTH_FAILED", openai_key_present=True
    )
    assert not module.credential_restored_primary_probe(
        "OPENAI_API_QUOTA_EXCEEDED", openai_key_present=True
    )
    assert not module.credential_restored_primary_probe(
        "OPENAI_API_KEY_MISSING", openai_key_present=False
    )


def test_dispatcher_wires_credential_restored_primary_probe():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "credential-restored-primary-probe" in text
    assert "CREDENTIAL_RESTORED_PRIMARY_PROBE" in text
    routing = text.split("          route_existing_provider() {", 1)[1]
    assert routing.index("credential-restored-primary-probe") < routing.index(
        "secondary_usable"
    )
