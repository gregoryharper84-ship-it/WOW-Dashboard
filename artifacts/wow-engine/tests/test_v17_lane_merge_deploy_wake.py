"""An auto-merge lane merge must reach the deployer (#1021, observed on #3359)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from v17.agent_identity_policy import REQUIRED_REGRESSION_CHECKS

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
DEPLOYER = "wow-v17-required-checks-deploy.yml"
ENGINE = yaml.safe_load((WORKFLOWS / "wow-engine-verify.yml").read_text(encoding="utf-8"))
WAKE = ENGINE["jobs"]["wake-deployer"]
SCRIPT = WAKE["steps"][0]["run"]
DISPATCH = f"workflow run {DEPLOYER} --repo o/r --ref main"


def test_wake_runs_only_for_dispatched_ci_on_protected_main():
    condition = WAKE["if"]
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    # A status function would let the job run after a failed required check.
    for bypass in ("always()", "failure()", "cancelled()", "||"):
        assert bypass not in condition


def test_wake_waits_for_all_three_required_checks():
    needed = {ENGINE["jobs"][job]["name"] for job in WAKE["needs"]}
    polled = set(re.findall(r'finished "([^"]+)"', SCRIPT))
    assert needed | polled == set(REQUIRED_REGRESSION_CHECKS)


def test_wake_has_least_privilege_and_never_forces():
    assert WAKE["permissions"] == {"actions": "write", "checks": "read"}
    assert ENGINE["permissions"].get("actions") != "write"
    assert len(WAKE["steps"]) == 1  # no checkout: no repository code runs here
    assert "force_redeploy" not in SCRIPT and "secrets." not in str(WAKE)


def test_deployer_still_accepts_an_unforced_dispatch_on_main():
    deployer = yaml.safe_load((WORKFLOWS / DEPLOYER).read_text(encoding="utf-8"))
    triggers = deployer.get("on") or deployer[True]
    assert triggers["workflow_dispatch"]["inputs"]["force_redeploy"]["default"] is False
    assert "github.event_name == 'workflow_dispatch'" in deployer["jobs"]["deploy"]["if"]


def _run(tmp_path, *, pending_reads=0, status="completed", failed_dispatches=0):
    """Run the real script with a fake ``gh`` and no waiting."""
    reads, runs = tmp_path / "reads", tmp_path / "runs"
    reads.write_text("")
    runs.write_text("")
    (tmp_path / "gh").write_text(f"""#!/bin/bash
if [ "$1" = api ]; then
  echo x >> "{reads}"
  if [ "$(wc -l < "{reads}")" -le {pending_reads} ]; then echo in_progress; else echo {status}; fi
else
  echo "$*" >> "{runs}"
  [ "$(wc -l < "{runs}")" -gt {failed_dispatches} ]
fi
""")
    (tmp_path / "sleep").write_text("#!/bin/bash\n")
    for tool in ("gh", "sleep"):
        (tmp_path / tool).chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", SCRIPT], capture_output=True, text=True, timeout=60,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "GITHUB_REPOSITORY": "o/r",
             "GITHUB_SHA": "a" * 40, "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")})
    return done, runs.read_text().splitlines()


def test_wake_dispatches_once_after_the_other_checks_finish(tmp_path):
    done, runs = _run(tmp_path, pending_reads=3)
    assert (done.returncode, runs) == (0, [DISPATCH]), done.stderr


@pytest.mark.parametrize("status", ["in_progress", "missing"])
def test_wake_never_dispatches_while_a_required_check_is_open(tmp_path, status):
    done, runs = _run(tmp_path, status=status)
    assert (done.returncode, runs) == (1, [])
    assert "DEPLOYER_WAKE_CHECKS_TIMEOUT" in done.stdout


@pytest.mark.parametrize("failed, code", [(2, 0), (9, 1)])
def test_wake_retries_the_dispatch_then_fails_loudly(tmp_path, failed, code):
    done, runs = _run(tmp_path, failed_dispatches=failed)
    assert (done.returncode, runs) == (code, [DISPATCH] * 3)
    assert ("DEPLOYER_WAKE_FAILED" in done.stdout) is bool(code)
