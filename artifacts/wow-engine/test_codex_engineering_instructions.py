"""Contract tests for the Codex instruction files (#1777): AGENTS.md and the wow-fix-it skill.

Static coverage only. This does not prove that a coding agent follows the files.
"""
from pathlib import Path
import re

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
AGENTS = ROOT / "AGENTS.md"
SKILL = ROOT / ".agents/skills/wow-fix-it/SKILL.md"

INVARIANTS = (
    "custom_gpt_identity=WOW_BETTING_ENGINE",
    "runtime_generation=V17_ACTIVE",
    "terminal_authority=V17_TERMINAL_REDUCER",
    "can_execute=false",
    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true",
)
AGENTS_RULES = {
    "full_contract": "`CLAUDE.md` is the full contract and wins",
    "read_contract": "Read all of `CLAUDE.md`",
    "lane_contract": "docs/wow/contracts/registry.yaml",
    "no_merge": "Merge a PR, or turn on auto-merge",
    "no_deploy": "Deploy, or change anything on Render",
    "no_db_write": "Write to Supabase",
    "no_secrets": "Add, read out or change a secret",
    "protected_draft": "draft PR only, and only when the task names the file",
    "class_c_draft": "Class C",
    "one_writer": "One writer per issue",
    "writer_check_fails_closed": "change nothing and report `BLOCKED_WITH_EXACT_REASON: WRITER_CHECK_MISSING`",
    "own_branch": "Never push to another agent's branch, and never force-push",
    "no_claimed_lease": "never claim one",
    "no_substitute_probability": "Never put odds, recent results or your own estimate in place of a fitted-model probability",
    "typed_failures": "`MODEL_UNAVAILABLE`",
}
SKILL_RULES = {
    "attempt_required": "Diagnosis without a fix attempt is a failed task",
    "bounded": "three attempts",
    "transient_once": "Run the same command once more",
    "no_blind_rerun": "Don't rerun it unchanged",
    "respect_refusal": "Don't try another route around a refusal",
    "red_first": "Watch it fail",
    "no_weaken": "Never delete, skip or loosen a test",
    "no_merge": "Do not merge",
    "receipt": "Fix attempted:",
}


def violations(agents: str, skill: str) -> list[str]:
    missing = [f"invariant:{v}" for v in INVARIANTS if v not in agents]
    missing += [f"agents:{k}" for k, text in AGENTS_RULES.items() if text not in agents]
    missing += [f"skill:{k}" for k, text in SKILL_RULES.items() if text not in skill]
    return missing


def test_instruction_files_keep_every_rule():
    assert violations(AGENTS.read_text(encoding="utf-8"), SKILL.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("old, new, expected", [
    ("can_execute=false", "can_execute=true", "invariant:can_execute=false"),
    ("Merge a PR, or turn on auto-merge", "Nothing about merging", "agents:no_merge"),
    ("One writer per issue", "Many writers", "agents:one_writer"),
    ("change nothing and report `BLOCKED", "go ahead and report `BLOCKED", "agents:writer_check_fails_closed"),
])
def test_dropping_an_agents_rule_is_detected(old, new, expected):
    agents = AGENTS.read_text(encoding="utf-8").replace(old, new)
    assert expected in violations(agents, SKILL.read_text(encoding="utf-8"))


def test_accepting_a_report_only_result_is_detected():
    skill = SKILL.read_text(encoding="utf-8").replace(
        "Diagnosis without a fix attempt is a failed task", "A diagnosis is enough")
    assert "skill:attempt_required" in violations(AGENTS.read_text(encoding="utf-8"), skill)


def test_agents_file_is_short_enough_to_be_read_whole():
    # Codex stops adding instruction files at 32 KiB; stay far below it.
    assert len(AGENTS.read_bytes()) < 8_000


def test_skill_is_discoverable():
    _, front, body = SKILL.read_text(encoding="utf-8").split("---", 2)
    meta = yaml.safe_load(front)
    assert meta["name"] == SKILL.parent.name
    assert meta["description"].startswith("Use when") and len(meta["description"]) <= 1024
    assert body.strip()


def test_every_repo_path_named_in_the_files_exists():
    text = AGENTS.read_text(encoding="utf-8") + SKILL.read_text(encoding="utf-8")
    paths = set(re.findall(r"`((?:artifacts|docs|\.agents)/[A-Za-z0-9_./-]+)`", text))
    assert paths
    assert [p for p in sorted(paths) if not (ROOT / p).exists()] == []
