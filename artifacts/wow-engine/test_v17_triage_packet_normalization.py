"""Regression for the Claude worker triage packet output writer (#1951).

Run 50420568744 returned schema-valid triage JSON with multi-line string fields.
The Normalize Triage packet step echoed typed_failure straight into GITHUB_OUTPUT,
so GitHub rejected a continuation line and the repair failed before implementation.
These tests run the actual workflow step with a saved sanitized packet and prove
that full diagnostics stay in triage.json, only stable scalar statuses reach
GITHUB_OUTPUT, invalid packets fail closed, and specialist routing still resolves.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "artifacts" / "wow-engine"
WORKFLOW = ROOT / ".github" / "workflows" / "wow-v17-claude-engineering-worker.yml"
STEP = "      - name: Normalize Triage packet\n"
ARTIFACT_REL = Path("artifacts/wow-engine/v17/.agent-handoff/triage.json")

if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from v17.engineering_agent_team import select_support_subagent  # noqa: E402
from v17.engineering_triage_packet import (  # noqa: E402
    OUTPUT_KEYS,
    TriagePacketError,
    github_output_text,
    normalize_triage_packet,
    validate_triage_packet,
)


def _packet() -> dict:
    """Sanitized shape of the schema-valid packet from failed run 50420568744."""
    return {
        "incident_id": "1951",
        "repairable": True,
        "reproduction_status": "INSUFFICIENT_EVIDENCE for a runtime repro in this sandbox.",
        "root_cause": (
            "First failing stage: snapshot materialization.\n"
            "- Consumer wiring exists in team_event_bridge_runtime.py.\n"
            "- No production caller builds and persists the NCAAF pregame snapshot."
        ),
        "risk_class": "R1",
        "primary_subsystem": (
            "LLP_TEAM_EVENT_ENGINE (NCAAF pregame moneyline isolated lane). "
            "Secondary: team_event_bridge_runtime consumer wiring."
        ),
        "typed_failure": (
            "No new typed failure is introduced. Preserve the existing ones exactly:\n"
            "- NCAAF_CURRENT_SOURCE_RECEIPT_MISSING\n"
            "- NCAAF_EVENT_FEATURE_TEMPORAL_LEAKAGE\n"
            "- MODEL_UNAVAILABLE only when the exact artifact or adapter is absent"
        ),
        "acceptance_criteria": [
            "Run the named NCAAF tests on latest main and record the result.",
            "Persist exactly one immutable market-free pregame snapshot per event.",
        ],
        "recommended_fix_boundary": "Add an NCAAF-only producer/hydrator module plus tests.",
        "hard_boundary": "can_execute=false; V17_TERMINAL_REDUCER unchanged.",
    }


def _step_body() -> str:
    body = WORKFLOW.read_text(encoding="utf-8").split(STEP, 1)[1]
    lines = []
    for line in body.splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= 6:
            break
        lines.append(line)
    return "\n".join(lines) + "\n"


def _step_script() -> str:
    return dedent(_step_body().split("        run: |\n", 1)[1])


def _parse_outputs(lines: list[str]) -> dict[str, str]:
    assert all(re.fullmatch(r"[a-z_]+=[^\r\n]+", line) for line in lines), lines
    return dict(line.split("=", 1) for line in lines)


@pytest.fixture
def run_step(tmp_path):
    artifact = ROOT / ARTIFACT_REL
    original = artifact.read_bytes() if artifact.exists() else None
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python_shim = bin_dir / "python"
    python_shim.write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n", encoding="utf-8")
    python_shim.chmod(0o755)

    def _run(result_text: str, expected: str = "1951"):
        artifact.unlink(missing_ok=True)
        output = tmp_path / "github-output.txt"
        output.write_text("", encoding="utf-8")
        env = dict(
            os.environ,
            PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            RESULT=result_text,
            EXPECTED_INCIDENT=expected,
            GITHUB_OUTPUT=str(output),
        )
        proc = subprocess.run(
            ["bash", "-c", _step_script()],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        return proc, output.read_text(encoding="utf-8").splitlines(), artifact

    yield _run
    if original is None:
        artifact.unlink(missing_ok=True)
    else:
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(original)


def test_multiline_triage_packet_emits_only_scalar_outputs_and_preserves_artifact(run_step):
    packet = _packet()
    proc, lines, artifact = run_step(json.dumps(packet))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    outputs = _parse_outputs(lines)
    assert list(outputs) == list(OUTPUT_KEYS)
    assert outputs == {
        "repairable": "true",
        "risk": "R1",
        "incident": "1951",
        "subsystem": "LLP_TEAM_EVENT_ENGINE",
        "failure": "NCAAF_CURRENT_SOURCE_RECEIPT_MISSING",
    }
    # The old failure line is a continuation line and must never reach the outputs file.
    assert "- NCAAF_CURRENT_SOURCE_RECEIPT_MISSING" not in "\n".join(lines)
    assert json.loads(artifact.read_text(encoding="utf-8")) == packet
    routed = select_support_subagent(
        {"typed_failure": outputs["failure"], "primary_subsystem": outputs["subsystem"]}
    )
    assert routed.subagent == "MODEL_CAPABILITY_GOVERNANCE_SUBAGENT"


@pytest.mark.parametrize(
    "typed_failure, subsystem, expected_failure, expected_subsystem, routed",
    [
        (
            "MODEL_SCORER_FAILED",
            "WOW_PROP_ENGINE",
            "MODEL_SCORER_FAILED",
            "WOW_PROP_ENGINE",
            "MODEL_CAPABILITY_GOVERNANCE_SUBAGENT",
        ),
        (
            "PERSISTENCE_FAILURE",
            "UNKNOWN_SUBSYSTEM",
            "PERSISTENCE_FAILURE",
            "UNKNOWN_SUBSYSTEM",
            "DATA_PERSISTENCE_SUBAGENT",
        ),
        (
            "Prose without an uppercase failure code",
            "the main subsystem",
            "UNSPECIFIED",
            "UNKNOWN",
            "REGRESSION_SAFETY_SUBAGENT",
        ),
        ("", "", "NONE", "UNKNOWN", "REGRESSION_SAFETY_SUBAGENT"),
    ],
)
def test_scalar_statuses_are_stable_and_still_route(
    run_step, typed_failure, subsystem, expected_failure, expected_subsystem, routed
):
    packet = {**_packet(), "typed_failure": typed_failure, "primary_subsystem": subsystem}
    proc, lines, _ = run_step(json.dumps(packet))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    outputs = _parse_outputs(lines)
    assert outputs["failure"] == expected_failure
    assert outputs["subsystem"] == expected_subsystem
    decision = select_support_subagent(
        {"typed_failure": outputs["failure"], "primary_subsystem": outputs["subsystem"]}
    )
    assert decision.subagent == routed


def test_repairable_false_is_a_valid_scalar(run_step):
    proc, lines, _ = run_step(json.dumps({**_packet(), "repairable": False}))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _parse_outputs(lines)["repairable"] == "false"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("hard_boundary"),
        lambda p: p.update(repairable="true"),
        lambda p: p.update(risk_class="R9"),
        lambda p: p.update(acceptance_criteria="must be a list"),
        lambda p: p.update(acceptance_criteria=[1]),
        lambda p: p.update(typed_failure=123),
        lambda p: p.update(unexpected="field"),
        lambda p: p.update(incident_id="1952"),
    ],
)
def test_invalid_packet_fails_closed_without_outputs_or_artifact(run_step, mutate):
    packet = _packet()
    mutate(packet)
    proc, lines, artifact = run_step(json.dumps(packet))
    assert proc.returncode != 0
    assert "::error::TRIAGE_PACKET_INVALID" in proc.stdout + proc.stderr
    assert lines == []
    assert not artifact.exists()


def test_expected_incident_must_be_numeric(run_step):
    proc, lines, artifact = run_step(json.dumps(_packet()), expected="")
    assert proc.returncode != 0
    assert "::error::TRIAGE_PACKET_INVALID" in proc.stdout + proc.stderr
    assert lines == []
    assert not artifact.exists()


@pytest.mark.parametrize("raw", ["", "not json", "[]", "null"])
def test_non_object_or_malformed_result_fails_closed(run_step, raw):
    proc, lines, artifact = run_step(raw)
    assert proc.returncode != 0
    assert "::error::TRIAGE_PACKET_INVALID" in proc.stdout + proc.stderr
    assert lines == []
    assert not artifact.exists()


def test_output_writer_rejects_multiline_value_defense_in_depth():
    outputs = {
        "repairable": "true",
        "risk": "R1",
        "incident": "1951",
        "subsystem": "LLP_TEAM_EVENT_ENGINE",
        "failure": "NCAAF_CURRENT_SOURCE_RECEIPT_MISSING\n- injection",
    }
    with pytest.raises(TriagePacketError):
        github_output_text(outputs)


def test_helper_normalizes_large_multiline_diagnostics_without_truncation_loss():
    packet = _packet()
    packet["typed_failure"] = "  \r\n- first line diagnostic\r\n- SECOND_LINE_CODE\n"
    outputs = normalize_triage_packet(packet, "1951")
    assert outputs["failure"] == "SECOND_LINE_CODE"
    assert validate_triage_packet(packet) == []


def test_helper_is_owner_covered_in_active_and_proposed_codeowners():
    entry = "/artifacts/wow-engine/v17/engineering_triage_packet.py @gregoryharper84-ship-it"
    for rel in (
        ".github/CODEOWNERS",
        "artifacts/wow-engine/v17/agent_identity/CODEOWNERS.proposed",
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8").splitlines()
        assert entry in lines, rel


def test_workflow_step_uses_the_scalar_normalizer_and_keeps_artifact_path():
    body = _step_body()
    script = _step_script()
    assert "echo \"failure=$failure\"" not in WORKFLOW.read_text(encoding="utf-8")
    assert "echo \"subsystem=$subsystem\"" not in WORKFLOW.read_text(encoding="utf-8")
    assert "python artifacts/wow-engine/v17/engineering_triage_packet.py normalize" in script
    assert "--artifact artifacts/wow-engine/v17/.agent-handoff/triage.json" in script
    assert "--github-output \"$GITHUB_OUTPUT\"" in script
    assert "${{" not in script
    source = WORKFLOW.read_text(encoding="utf-8")
    assert source.index(STEP) < source.index("      - name: Route specialist subagent\n")
