"""WOW-SI-20261130 SI-F: L0–L4 research learning vocabulary."""
from v17.si_research_learning_levels import (
    CAN_EXECUTE,
    LEVEL_ORDER,
    ResearchLearningLevel,
    learning_level_allows_production_mutation,
    learning_level_rank,
    parse_research_learning_level,
    research_learning_level_manifest,
)


def test_levels_are_ordered_l0_through_l4():
    assert [level.name for level in LEVEL_ORDER] == ["L0", "L1", "L2", "L3", "L4"]
    assert learning_level_rank(ResearchLearningLevel.L0) == 0
    assert learning_level_rank(ResearchLearningLevel.L4) == 4
    assert CAN_EXECUTE is False


def test_aliases_parse_to_canonical_enum():
    assert parse_research_learning_level("preserve") == ResearchLearningLevel.L0
    assert parse_research_learning_level("L1_LOG") == ResearchLearningLevel.L1
    assert parse_research_learning_level("watch") == ResearchLearningLevel.L2
    assert parse_research_learning_level("PATCH_HYPOTHESIS") == ResearchLearningLevel.L3
    assert parse_research_learning_level("L4") == ResearchLearningLevel.L4
    assert parse_research_learning_level("") is None


def test_no_level_authorizes_production_mutation_or_execution():
    for level in LEVEL_ORDER:
        assert learning_level_allows_production_mutation(level) is False
    manifest = research_learning_level_manifest()
    assert manifest["can_execute"] is False
    assert manifest["retrospective_probability_overwrite_prohibited"] is True
    assert all(row["production_mutation_allowed"] is False for row in manifest["levels"])
