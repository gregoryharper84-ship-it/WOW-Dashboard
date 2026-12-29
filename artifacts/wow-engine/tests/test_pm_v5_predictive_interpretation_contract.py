"""Regression contract for PM V5 research interpretation and retrospective safeguards."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROPS = ROOT / "v17" / "skills" / "WOW_V17_BEST_PROPS_SKILL.md"
DAILY = ROOT / "v17" / "skills" / "WOW_V17_DAILY_PICKS_SKILL_PACK.md"


def test_pm_v5_uses_full_multi_window_distribution_not_l5_ranking():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "PropsMadness V5 predictive interpretation",
        "L5, L10, L15, L20, L30, and season",
        "Never rank L5-first",
        "mean, median, dispersion",
        "alternate thresholds",
        "small-sample",
        "baseline, role-adjusted, and matchup-adjusted views",
    ):
        assert phrase.lower() in text.lower()


def test_pm_v5_opportunity_is_market_specific_and_role_aware():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "Lineups & Impact",
        "teammate on/off",
        "rebound chances",
        "potential assists",
        "3PA",
        "attempt probability and make probability",
        "route participation",
        "target share",
        "red-zone opportunity",
        "teammate competition",
    ):
        assert phrase.lower() in text.lower()


def test_pm_v5_game_script_and_economics_do_not_create_probability():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "mutually exclusive/exhaustive",
        "never invent scenario weights",
        "no-vig market probability",
        "platform break-even probability",
        "bid/ask",
        "liquidity",
        "exploratory and unvalidated",
        "not a probability",
        "controlling certified specialist",
        "V17_TERMINAL_REDUCER",
        "can_execute=false",
    ):
        assert phrase.lower() in text.lower()


def test_pm_v5_preserves_manual_only_source_boundary():
    text = PROPS.read_text(encoding="utf-8")
    assert "Use PropsMadness manually through its normal website interface" in text
    assert "Do not scrape/parse its DOM" in text
    assert "written provider permission" in text


def test_pm_v5_postmortem_preserves_receipts_and_separate_cohorts():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "research candidates, recommendations, PASS/HOLD rows, submitted entries, and settled entries",
        "independently sourced official settlement",
        "No actual payout or entry result without a submission receipt and payout record",
        "A postmortem cannot rewrite",
        "Do not fit/recalibrate from one-day narratives",
        "chronological, event-clustered holdouts",
    ):
        assert phrase.lower() in text.lower()


def test_moneyline_research_keeps_llp_probability_authority():
    text = DAILY.read_text(encoding="utf-8")
    for phrase in (
        "Team/event moneyline research context — LLP remains controlling",
        "opponent-adjusted offensive and defensive efficiency",
        "replacement quality",
        "opponent counterstrategies",
        "no-vig market probability",
        "platform break-even",
        "Market consensus is a comparator, never a substitute for LLP probability",
        "typed hold",
    ):
        assert phrase.lower() in text.lower()


def test_retrospective_never_invents_submitted_entries_or_pregame_receipts():
    text = DAILY.read_text(encoding="utf-8")
    for phrase in (
        "A suggested slip is not an actual entry",
        "no payout is claimed without submission and payout receipts",
        "UNVERIFIABLE",
        "Never reconstruct a pregame receipt from chat history",
        "No automatic probability, calibration, threshold, specialist or model-weight changes",
    ):
        assert phrase.lower() in text.lower()
