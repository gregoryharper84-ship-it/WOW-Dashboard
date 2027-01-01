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

def test_pm_operational_hardening_locks_event_and_full_slate_identity():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "official event ID",
        "`match=` identifier",
        "verify its mapping to the official event",
        "complete current-date slate",
        "Do not begin from a narrow three-game",
        "A partial view must be labeled partial",
    ):
        assert phrase.lower() in text.lower()


def test_pm_operational_hardening_invalidates_normal_rotation_baselines_after_absences():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "material teammates",
        "`OUT`",
        "`QUESTIONABLE`",
        "normal-rotation historical baseline unchanged",
        "regime-mismatched",
        "A QUESTIONABLE teammate is not silently treated",
        "Re-evaluate both directions",
    ):
        assert phrase.lower() in text.lower()


def test_pm_less_requires_opportunity_suppression_not_cold_shooting():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "Require opportunity suppression—not cold shooting",
        "attempts (3PA) from makes/conversion",
        "stable or rising 3PA is not, by itself, evidence for LESS",
        "separate volume/opportunity from conversion/efficiency",
        "opportunity mechanism is absent",
    ):
        assert phrase.lower() in text.lower()


def test_pm_blowout_paths_are_checked_for_both_more_and_less():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "Stress both directions against blowout and rotation tails",
        "early starter exit",
        "garbage-time or replacement minutes",
        "Do not invent scenario weights",
    ):
        assert phrase.lower() in text.lower()


def test_pm_card_construction_defaults_to_two_or_three_without_filler():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "Default to a maximum of 2–3 legs",
        "A user-requested larger card is a target only",
        "shrink the card or return `HOLD / NO_SLIP`",
        "one model observation plus additional exposure",
        "never multiply marginal probabilities as if legs were independent",
    ):
        assert phrase.lower() in text.lower()


def test_pm_blocked_v17_never_promotes_research_to_high_confidence():
    text = PROPS.read_text(encoding="utf-8")
    for phrase in (
        "RESEARCH_ONLY / PROVISIONAL",
        "cannot become a high-confidence pick",
        "V17_TERMINAL_REDUCER",
        "can_execute=false",
        "Preserve the backend-native failure",
    ):
        assert phrase.lower() in text.lower()

