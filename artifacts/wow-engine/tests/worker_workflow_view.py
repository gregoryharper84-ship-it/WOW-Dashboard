"""Read a worker workflow as if its jobs were one, for tests of its conditions.

The Claude worker passes values between jobs through declared job outputs, and
its delivery job reads the agent job's outputs only through the ``answers`` step.
``resolved_text`` replaces each such reference with the step expression behind
it, so a test can assert what a condition depends on instead of its wiring. An
undeclared output raises: such a reference would silently be empty on GitHub.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

AGENT_JOB = "multi-agent-engineering"


def resolved_text(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    outputs = {job: {name: value.strip()[3:-2].strip()
                     for name, value in (body.get("outputs") or {}).items()}
               for job, body in yaml.safe_load(text)["jobs"].items()}
    if AGENT_JOB in outputs and len(outputs) > 1:
        text = re.sub(r"\bsteps\.answers\.outputs\.(\w+)",
                      lambda m: outputs[AGENT_JOB][m.group(1)], text)
    return re.sub(r"\bneeds\.([\w-]+)\.outputs\.(\w+)",
                  lambda m: outputs[m.group(1)][m.group(2)], text)


def job_steps(path: Path, job: str) -> dict[str, dict]:
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    named = {step["name"]: step for step in steps}
    assert len(named) == len(steps), f"duplicate step name in {job}"
    return named
