"""#1021: the engineering worker's in-run state files are not governance roots.

The Claude worker writes git-ignored `.agent-handoff/*.json` files into its
checkout. Governance workflows name those paths, so `governance_trust_roots`
counted them as roots while they existed, the CODEOWNERS tests failed inside
the worker, the QA agent was skipped and each Review-PASS cycle ended as a
draft PR (run 49432122266, PR #3183). No commit can change an untracked,
git-ignored file, so it gates nothing. A tracked file is always kept, and any
git error keeps every path.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "artifacts/wow-engine/v17/agent_identity_policy.py"
HANDOFF = ROOT / "artifacts/wow-engine/v17/.agent-handoff"
HANDOFF_FILES = ("dispatch.json", "dispatch-queue.json", "inference-independence.json",
                 "lease.json", "restoration-context.json")


def _load():
    spec = importlib.util.spec_from_file_location("agent_identity_policy_rs", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


m = _load()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def test_worker_handoff_state_is_not_a_governance_root():
    created = []
    HANDOFF.mkdir(exist_ok=True)
    try:
        for name in HANDOFF_FILES:
            path = HANDOFF / name
            if not path.exists():
                path.write_text("{}\n")
                created.append(path)
        roots = m.governance_trust_roots(ROOT)
    finally:
        for path in created:
            path.unlink()
        if not any(HANDOFF.iterdir()):
            HANDOFF.rmdir()
    assert not [r for r in roots if "/.agent-handoff/" in r]
    assert roots == m.governance_trust_roots(ROOT)
    assert "artifacts/wow-engine/v17/agent_identity_policy.py" in roots


def test_only_untracked_ignored_paths_are_dropped(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("/state/\n")
    (tmp_path / "state").mkdir()
    (tmp_path / "src").mkdir()
    for rel in ("state/a.json", "state/tracked.json", "src/b.py"):
        (tmp_path / rel).write_text("x\n")
    _git(tmp_path, "add", "-f", "state/tracked.json")
    rels = {"state/a.json", "state/tracked.json", "src/b.py", "state/missing.json"}
    assert m._untracked_ignored(tmp_path, rels) == {"state/a.json", "state/missing.json"}


def test_git_failure_keeps_every_path(tmp_path, monkeypatch):
    rels = {"state/a.json"}
    assert m._untracked_ignored(tmp_path, rels) == set()  # not a git repository

    def boom(*_a, **_k):
        raise OSError("git missing")

    monkeypatch.setattr(m.subprocess, "run", boom)
    assert m._untracked_ignored(ROOT, {"artifacts/wow-engine/v17/.agent-handoff/x.json"}) == set()
