"""WOW-SI-20261130 SI-F: focused L0–L4 learning-level regressions."""
import pytest

from v17.si_learning_levels import (
    CAN_EXECUTE,
    LEVEL_MEANINGS,
    classify_learning,
)


def test_all_five_research_levels_are_declared():
    assert set(LEVEL_MEANINGS) == {"L0", "L1", "L2", "L3", "L4"}
    assert LEVEL_MEANINGS["L0"] == "PRESERVE_SUCCESS"
    assert LEVEL_MEANINGS["L4"] == "VALIDATION_ELIGIBLE_CHALLENGER"
    assert CAN_EXECUTE is False


def test_classify_learning_never_authorizes_probability_overwrite():
    for level in ("L0", "L1", "L2", "L3", "L4"):
        row = classify_learning(level=level, observation_key=f"obs-{level}")
        assert row.probability_overwrite_forbidden is True
        assert row.can_execute is False
        assert row.duplicate_of is None


def test_repeated_observation_is_marked_duplicate_not_independent():
    row = classify_learning(
        level="L2",
        observation_key="share-abc",
        seen_observation_keys={"share-abc"},
    )
    assert row.duplicate_of == "share-abc"
    with pytest.raises(ValueError, match="unsupported learning level"):
        classify_learning(level="L9", observation_key="x")  # type: ignore[arg-type]
