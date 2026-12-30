from pathlib import Path


def _skill_text() -> str:
    path = (
        Path(__file__).resolve().parents[3]
        / ".agents/skills/wow-sirt-statistical-reviewer/SKILL.md"
    )
    return path.read_text()


def test_sirt_statistical_reviewer_skill_is_independent_and_read_only():
    text = _skill_text()
    assert "SIRT_STATS_INDEPENDENT_REVIEWER" in text
    assert "READ_ONLY_INDEPENDENT_STATISTICAL_REVIEW" in text
    assert "V17_TERMINAL_REDUCER" in text
    assert "can_execute=false" in text
    assert "probability_publishable=false" in text
    assert "Never invent minimum N" in text
    assert "NCAAB_RESULT_FORM_LOGIT_V1" in text
    assert "No fitting, training, tuning" in text
    assert "No new scheduler, service, database" in text


def test_sirt_statistical_reviewer_skill_requires_immutable_lock_chronology():
    text = _skill_text()
    assert "`locked_at` immutable receipt lock evidence" in text
    assert "MODEL_INVOCATION_AFTER_IMMUTABLE_LOCK" in text
    assert "PREDICTION_AFTER_IMMUTABLE_LOCK" in text
    assert "FEATURE_AFTER_MODEL_INVOCATION" in text
    assert "MODEL_INVOCATION_AFTER_PREDICTION" in text
    assert "INVALID_OR_NAIVE_TIMESTAMP" in text
    assert "lock at or after event start" in text
    assert "technical blockers" in text
    assert "check the authoritative persisted receipt" in text


def test_sirt_statistical_reviewer_skill_requires_event_cluster_inference_rules():
    text = _skill_text()
    assert "event clusters as the dependence unit" in text
    assert "distinct_event_count" in text
    assert "contract_group_count" in text
    assert "`independent_observation_count` is the event-cluster count" in text
    assert "not a contract-group count, row count or independent-trial count" in text
    assert "`participant|opponent`" in text
    assert "`inference_withheld=true`" in text
    assert "`inference_independence_status`, `wilson_interval_status` and each bin `observed_rate_wilson_95_status` report `WITHHELD_REPEATED_EVENT_DEPENDENCE`" in text
    assert "`calibration_fit_reason` reports `REPEATED_EVENT_DEPENDENCE`" in text
    assert "`inference_independence_status`, `wilson_interval_status` and each bin `observed_rate_wilson_95_status` report `WITHHELD_DEPENDENT_GROUP`" in text
    assert "`calibration_fit_reason` reports `DEPENDENT_GROUP_FRACTIONAL_OUTCOMES`" in text
    assert "`lower_bound_wilson_gap`, calibration intercept and calibration slope" in text
    assert "approved clustered method" in text
    assert "contract-group lower-bound reliability" in text
    assert "not formal empirical coverage" in text
    assert "Never count them as independent observations or independent trials" in text
