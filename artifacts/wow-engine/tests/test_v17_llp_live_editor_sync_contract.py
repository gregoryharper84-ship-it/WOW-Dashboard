from pathlib import Path


SOURCE = Path(__file__).parents[1] / "LLP_V17_CUSTOM_GPT_INSTRUCTIONS.txt"


def test_llp_live_editor_sync_is_separate_from_backend_and_model_health():
    source = SOURCE.read_text()
    assert "Repository merge, CI, backend deploy, or production Action replay does not update the live LLP Custom GPT editor." in source
    assert "LIVE_GPT_EDITOR_SYNC=VERIFIED" in source
    assert "otherwise `PENDING`" in source
    assert "PENDING` is product configuration, not model capability" in source
    assert "Never convert it into `MODEL_UNAVAILABLE`" in source


def test_llp_full_stack_fixed_verified_requires_editor_sync():
    source = SOURCE.read_text()
    assert "Do not call the full LLP stack `FIXED_VERIFIED` while editor sync is `PENDING`" in source
    assert "BACKEND_RUNTIME" in source
    assert "MODEL_CAPABILITY" in source
    assert "REPOSITORY_GOVERNANCE" in source
    assert "LIVE_GPT_EDITOR_SYNC" in source
    assert "player/scalar prop fixes remain WOW-owned" in source
    assert "can_execute=false" in source


def test_llp_editor_source_remains_pasteable_under_eight_thousand_characters():
    source = SOURCE.read_text()
    assert len(source) < 8000


KNOWLEDGE = SOURCE.with_name("LLP_V17_GOVERNANCE_KNOWLEDGE.txt")
ROOT_INSTRUCTIONS = Path(__file__).resolve().parents[3] / "LLP-TEAM-BETTING-GPT-INSTRUCTIONS.md"


def test_llp_three_evidence_tiers_are_canonical_and_fail_closed():
    source = SOURCE.read_text(encoding="utf-8")
    knowledge = KNOWLEDGE.read_text(encoding="utf-8")
    for token in ("LLP_V17_GOVERNANCE_KNOWLEDGE.txt", "MODEL_QUALIFIED", "INTELLIGENCE_QUALIFIED", "PROVISIONAL"):
        assert token in source
    for token in ("exact immutable pregame receipt", "calibrated lower confidence bound", "display_authorized=true",
                  "independent non-market publisher", "watchlist annotation only",
                  "INTELLIGENCE_QUALIFIED and PROVISIONAL never enter model rankings", "V17_TERMINAL_REDUCER", "can_execute=false"):
        assert token in knowledge
    assert "Both research tiers" in source


def test_pasteable_llp_instructions_and_source_files_remain_under_editor_limits():
    source = SOURCE.read_text(encoding="utf-8")
    assert len(source.encode("utf-8")) <= 7500
    text = ROOT_INSTRUCTIONS.read_text(encoding="utf-8")
    block = text.split("```", 1)[1].split("```", 1)[0]
    assert len(block) < 8000
    assert "LLP_V17_GOVERNANCE_KNOWLEDGE.txt" in text
    assert all(token in block for token in ("MODEL_QUALIFIED", "INTELLIGENCE_QUALIFIED", "PROVISIONAL"))
