from pathlib import Path


def test_sirt_statistical_reviewer_skill_is_independent_and_read_only():
    path = (
        Path(__file__).resolve().parents[2]
        / ".agents/skills/wow-sirt-statistical-reviewer/SKILL.md"
    )
    text = path.read_text()
    assert "SIRT_STATS_INDEPENDENT_REVIEWER" in text
    assert "READ_ONLY_INDEPENDENT_STATISTICAL_REVIEW" in text
    assert "V17_TERMINAL_REDUCER" in text
    assert "can_execute=false" in text
    assert "probability_publishable=false" in text
    assert "Do not invent minimum N" in text
    assert "NCAAB_RESULT_FORM_LOGIT_V1" in text
    assert "No fitting, training, tuning" in text
    assert "No new scheduler, service, database" in text
