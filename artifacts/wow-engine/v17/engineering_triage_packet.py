"""Normalize the Claude engineering worker triage packet into safe step outputs.

The triage agent returns JSON matching the workflow's typed schema. Schema
string fields may contain multi-line diagnostics. GitHub step outputs are
line-oriented, so this module writes only stable single-line scalar statuses to
``GITHUB_OUTPUT`` and keeps the full validated packet in the ``triage.json``
artifact. Invalid packets fail closed before any output is written.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

RISK_CLASSES = ("R0", "R1", "R2-restorative", "R2-repair-policy", "R3", "NONE")
STRING_FIELDS = (
    "incident_id",
    "reproduction_status",
    "root_cause",
    "risk_class",
    "primary_subsystem",
    "typed_failure",
    "recommended_fix_boundary",
    "hard_boundary",
)
REQUIRED_FIELDS = STRING_FIELDS + ("repairable", "acceptance_criteria")
OUTPUT_KEYS = ("repairable", "risk", "incident", "subsystem", "failure")
INCIDENT_RE = re.compile(r"^[1-9][0-9]*$")
FAILURE_CODE_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9_]{2,}(?![A-Za-z0-9_])")
SUBSYSTEM_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}(?=$|[\s,;:()])")


class TriagePacketError(ValueError):
    """Typed failure for an invalid or non-scalar triage packet."""


def validate_triage_packet(packet: Any) -> list[str]:
    """Validate the packet against the workflow's typed triage schema."""
    if not isinstance(packet, dict):
        return ["packet must be a JSON object"]
    errors: list[str] = []
    missing = [name for name in REQUIRED_FIELDS if name not in packet]
    if missing:
        errors.append("missing required fields: " + ", ".join(missing))
    extra = sorted(set(packet) - set(REQUIRED_FIELDS))
    if extra:
        errors.append("unexpected fields: " + ", ".join(extra))
    for name in STRING_FIELDS:
        if name in packet and not isinstance(packet[name], str):
            errors.append(f"{name} must be a string")
    if "repairable" in packet and not isinstance(packet["repairable"], bool):
        errors.append("repairable must be a boolean")
    if "acceptance_criteria" in packet:
        criteria = packet["acceptance_criteria"]
        if not isinstance(criteria, list) or any(not isinstance(item, str) for item in criteria):
            errors.append("acceptance_criteria must be an array of strings")
    if isinstance(packet.get("risk_class"), str) and packet["risk_class"] not in RISK_CLASSES:
        errors.append("risk_class is not an allowed enum value")
    return errors


def _subsystem_status(value: str) -> str:
    """Return the leading stable subsystem code, never free diagnostic text."""
    for line in (value or "").replace("\r", "\n").split("\n"):
        candidate = line.strip()
        if not candidate:
            continue
        match = SUBSYSTEM_CODE_RE.match(candidate)
        return match.group(0) if match else "UNKNOWN"
    return "UNKNOWN"


def _failure_status(value: str) -> str:
    """Return the first stable typed-failure code, never multi-line prose."""
    source = value or ""
    if not source.strip():
        return "NONE"
    match = FAILURE_CODE_RE.search(source)
    return match.group(0) if match else "UNSPECIFIED"


def normalize_triage_packet(packet: Any, expected_incident: str) -> dict[str, str]:
    errors = validate_triage_packet(packet)
    if errors:
        raise TriagePacketError("; ".join(errors))
    incident = packet["incident_id"].strip()
    expected = str(expected_incident or "").strip()
    if not INCIDENT_RE.fullmatch(expected) or incident != expected:
        raise TriagePacketError(
            f"incident mismatch: packet={incident or 'MISSING'} expected={expected or 'MISSING'}"
        )
    outputs = {
        "repairable": "true" if packet["repairable"] else "false",
        "risk": packet["risk_class"],
        "incident": incident,
        "subsystem": _subsystem_status(packet["primary_subsystem"]),
        "failure": _failure_status(packet["typed_failure"]),
    }
    for key, value in outputs.items():
        if not isinstance(value, str) or not value or any(ch in value for ch in "\r\n\0"):
            raise TriagePacketError(f"output {key} is not a stable scalar")
    return outputs


def github_output_text(outputs: dict[str, str]) -> str:
    lines = []
    for key in OUTPUT_KEYS:
        value = outputs.get(key)
        if not isinstance(value, str) or not value or any(ch in value for ch in "\r\n\0"):
            raise TriagePacketError(f"output {key} is not a stable scalar")
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def write_artifact(path: str | Path, packet: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_github_output(path: str | Path, outputs: dict[str, str]) -> None:
    text = github_output_text(outputs)
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    normalize = subparsers.add_parser("normalize")
    normalize.add_argument("--expected-incident", default="")
    normalize.add_argument("--artifact", default="")
    normalize.add_argument("--github-output", default="")
    args = parser.parse_args(argv)

    raw = sys.stdin.read()
    try:
        packet = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(
            f"::error::TRIAGE_PACKET_INVALID: packet is not valid JSON ({exc.msg}).",
            file=sys.stderr,
        )
        return 1
    try:
        outputs = normalize_triage_packet(packet, args.expected_incident)
        if args.artifact:
            write_artifact(args.artifact, packet)
        if args.github_output:
            write_github_output(args.github_output, outputs)
    except (TriagePacketError, OSError) as exc:
        print(f"::error::TRIAGE_PACKET_INVALID: {exc}", file=sys.stderr)
        return 1
    print(
        "TRIAGE_PACKET_NORMALIZED: "
        f"incident={outputs['incident']} risk={outputs['risk']} "
        f"repairable={outputs['repairable']} subsystem={outputs['subsystem']} "
        f"failure={outputs['failure']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
