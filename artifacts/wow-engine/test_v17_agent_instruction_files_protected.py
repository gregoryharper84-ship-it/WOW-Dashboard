"""Agent instruction files need the owner's approval in every merge path (#1779)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from v17 import agent_identity_policy as policy
from v17 import ordinary_merge_guard

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".github/morning-green-protected-paths.txt"
CODEOWNERS = (ROOT / ".github/CODEOWNERS",
              ROOT / "artifacts/wow-engine/v17/agent_identity/CODEOWNERS.proposed")
OWNER = "@gregoryharper84-ship-it"
HEAD = "a" * 40

INSTRUCTION_FILES = (
    "AGENTS.md", "CLAUDE.md", "GEMINI.md",
    # Codex reads these too: the override wins over AGENTS.md, and nested files add to it.
    "AGENTS.override.md", "artifacts/wow-engine/AGENTS.md",
    ".agents/skills/new-skill/SKILL.md", ".claude/settings.json",
)
ORDINARY_FILES = ("docs/notes.md", "artifacts/wow-engine/v17/news_headline_normalizer.py",
                  "docs/ABOUT-AGENTS.md")


def _scope_guard():
    spec = importlib.util.spec_from_file_location(
        "_morning_green_scope_guard", ROOT / ".github/scripts/morning_green_scope_guard.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _morning_green_allows(path: str) -> bool:
    guard = _scope_guard()
    body = (f"```morning-green-scope\nrisk_class: R1\nallowed_files:\n  - {path}\n"
            "protected_files: []\n```\n")
    try:
        guard.verify_scope(body=body, marker_risk="R1", expected_head=HEAD, actual_head=HEAD,
                           files=[{"filename": path, "status": "modified", "patch": "+x"}],
                           protected_patterns=guard.load_protected_patterns(MANIFEST))
    except guard.ScopeGuardError:
        return False
    return True


def _ordinary_allows(path: str) -> bool:
    return ordinary_merge_guard.evaluate(
        files=[{"filename": path, "status": "modified"}], declared_class="A",
        protected_patterns=ordinary_merge_guard.load_protected_patterns(MANIFEST),
        expected_head=HEAD, compared_head=HEAD)["eligible"]


@pytest.mark.parametrize("path", INSTRUCTION_FILES)
def test_instruction_file_is_a_trust_root_owned_by_the_owner(path):
    assert policy.is_trust_root(path, frozenset())
    for owners in CODEOWNERS:
        assert OWNER in policy._codeowners_owners(owners.read_text(), path), owners


@pytest.mark.parametrize("path", INSTRUCTION_FILES)
def test_no_unattended_merge_lane_accepts_an_instruction_file(path):
    assert not _morning_green_allows(path)
    assert not _ordinary_allows(path)


@pytest.mark.parametrize("path", ORDINARY_FILES)
def test_ordinary_files_are_unchanged(path):
    assert not policy.is_trust_root(path, frozenset())
    assert _morning_green_allows(path)
    assert _ordinary_allows(path)
