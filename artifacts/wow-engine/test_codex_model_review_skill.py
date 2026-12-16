"""Contract tests for the wow-model-review skill (#433).

Static coverage only. This does not prove that a reviewing agent follows the file.
"""
import inspect
import json
from pathlib import Path
import re

import pytest
import yaml

from v17 import forward_evidence

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".agents/skills/wow-model-review/SKILL.md"
AGENTS = ROOT / "AGENTS.md"

RULES = {
    "not_the_builder": "An AI can't review what it built",
    "split_review": "can't be PASS while any part is `NEEDS_OTHER_REVIEWER`",
    "own_code": "Don't import the repo's scoring, grading or calibration functions",
    "timing": "Every forecast was saved before its game started",
    "whole_record": "Count every eligible game",
    "live_separate": "separately from replayed or back-filled games",
    "no_pooling": "Never pool in earlier games to reach it",
    "only_stricter": "Your judgment can only make the result stricter",
    "no_looser_limits": "Never suggest a looser limit",
    "missing_is_hold": "Report `HOLD` and name the exact file, table or permission",
    "no_changes": "Change no code, data, threshold or model",
    "evidence_only": "It never publishes, certifies or promotes anything",
    "no_execution": "`can_execute=false` always",
}
# Keys that only the deterministic reducer or the owner may set.
FORBIDDEN_KEYS = {
    "terminal_label", "final_label", "label", "can_execute", "execute", "capital_allocation",
    "execution_permission", "trade_authorization", "governance_state", "authorized", "approved_for_execution",
}


def missing(text: str) -> list[str]:
    return [name for name, rule in RULES.items() if rule not in text]


def _keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def test_skill_keeps_every_rule():
    assert missing(SKILL.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("rule", sorted(RULES))
def test_dropping_a_rule_is_detected(rule):
    assert rule in missing(SKILL.read_text(encoding="utf-8").replace(RULES[rule], ""))


def test_skill_is_discoverable_and_agents_file_points_to_it():
    _, front, body = SKILL.read_text(encoding="utf-8").split("---", 2)
    meta = yaml.safe_load(front)
    assert meta["name"] == SKILL.parent.name and body.strip()
    assert meta["description"].startswith("Use when") and len(meta["description"]) <= 1024
    assert "`wow-model-review`" in AGENTS.read_text(encoding="utf-8")


def test_limits_match_the_live_gate():
    text = SKILL.read_text(encoding="utf-8")
    source = inspect.getsource(forward_evidence.forward_certification_gate)
    for row, code in (
        ("| Brier | below 0.25 |", "if not brier < 0.25:"),
        ("| Log loss | below ln 2 |", "if not log_loss < math.log(2):"),
        ("| at most 0.12 |", 'if not metrics["ece"] <= 0.12:'),
        ("| at most 0.08 either way |", 'if not abs(metrics["calibration_bias"]) <= 0.08:'),
        ("| at least -0.03 |", 'metrics["lower_bound_reliability_gap"] < -0.03:'),
    ):
        assert row in text and code in source
    assert forward_evidence.FORWARD_GATE_POLICIES


def test_report_template_is_advisory_and_cannot_grant_authority():
    block = re.search(r"```json\n(.*?)```", SKILL.read_text(encoding="utf-8"), re.S).group(1)
    report = json.loads(block)
    assert report["advisory_only"] is True
    assert report["recommended_ceiling"] == "MODEL_QUALIFIED_HOLD"
    assert report["probabilities"] == {}
    assert not FORBIDDEN_KEYS & set(_keys(report))


def test_every_repo_path_named_in_the_skill_exists():
    paths = re.findall(r"`((?:artifacts|docs)/[A-Za-z0-9_./-]+)`", SKILL.read_text(encoding="utf-8"))
    assert paths and all((ROOT / path).exists() for path in paths)
