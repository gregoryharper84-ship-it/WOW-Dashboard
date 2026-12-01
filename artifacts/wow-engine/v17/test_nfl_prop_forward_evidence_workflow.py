from pathlib import Path


def test_nfl_forward_evidence_workflow_scans_eight_days_and_requires_schedule_provenance():
    repository_root = Path(__file__).resolve().parents[3]
    workflow = (
        repository_root
        / ".github"
        / "workflows"
        / "wow-v17-nfl-prop-forward-evidence.yml"
    ).read_text(encoding="utf-8")

    assert 'for day_offset in $(seq 0 7); do' in workflow
    assert 'schedule_source_provider' in workflow
    assert 'ESPN_NFL_SCOREBOARD_V1' in workflow
    assert 'schedule_source_url' in workflow
    assert 'schedule_source_provider is missing' in workflow
    assert 'exit 1' in workflow
    assert 'third_day=' not in workflow
