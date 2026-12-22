"""Regression guard for the V3.1 PropsMadness discovery/evaluation contract."""
from pathlib import Path

SKILL = (Path(__file__).resolve().parents[1] / "v17" / "skills" /
         "WOW_V17_BEST_PROPS_SKILL.md")


def test_propsmadness_is_discovery_and_evidence_not_probability_authority():
    text = SKILL.read_text(encoding="utf-8")
    assert "PropsMadness is a discovery, offer-verification, and evidence layer" in text
    assert "Treat hit rate as a discovery feature, never a probability estimate" in text
    assert "Discover MORE and LESS symmetrically" in text
    assert "L5, L10, L15, and season" in text
    assert "NBA: verify expected minutes, starter/bench role, rotation security, usage, touches, rebound chances, potential assists" in text
    assert "NFL: verify snap share, routes, route participation, target share, carries, red-zone role" in text
    assert "exact PrizePicks player, event, market, period, line, and side" in text
    assert "Re-score whenever the exact line changes" in text
    assert "closing-line value" in text
    assert "immutable pregame receipt" in text
    assert "official settlement" in text
    assert "submitted-card results, research-candidate results, and fitted-model results" in text
    assert "Do not set a candidate quota" in text
    assert "correlation and duplicate exposure" in text
    assert "can_execute=false" in text


def test_pm_research_never_promotes_without_fitted_receipt_and_calibration():
    text = SKILL.read_text(encoding="utf-8")
    assert "No PM statistic, sportsbook price, public projection, or narrative can fill a missing fitted probability" in text
    assert "Research-interest rows stay outside the official leaderboard" in text
    assert "A postmortem does not rewrite the frozen prediction or official settlement" in text


def test_propsmadness_ui_workflow_is_broad_then_progressively_filtered():
    text = SKILL.read_text(encoding="utf-8")
    assert "Explore broadly first" in text
    assert "Use Player Breakdown on shortlisted rows" in text
    assert "NBA workflow" in text
    assert "NFL workflow" in text
    assert "Use Odds Badge last" in text
    assert "28+ expected minutes" in text
    assert "filters prioritize inspection; they do not certify a candidate" in text
    assert "Operator output" in text


def test_propsmadness_source_use_boundary_prohibits_unapproved_automation():
    text = SKILL.read_text(encoding="utf-8")
    assert "Use PropsMadness manually through its normal website interface" in text
    assert "Do not use this skill or the Chrome extension to scrape/parse the PropsMadness DOM" in text
    assert "The extension may display WOW-originated candidates and let the user open PropsMadness manually" in text
    assert "written permission" in text
