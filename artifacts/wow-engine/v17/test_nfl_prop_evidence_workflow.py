from pathlib import Path


def test_nfl_prop_forward_evidence_workflow_preserves_fail_closed_authority():
    repo_root = Path(__file__).resolve().parents[3]
    text = (repo_root / ".github" / "workflows" / "wow-v17-nfl-prop-forward-evidence.yml").read_text()
    assert 'cron: "37 * * * *"' in text
    assert 'id-token: write' in text
    assert '/internal/v17/nfl-prop-forward-evidence/acquire' in text
    assert 'WOW_CAN_EXECUTE: "false"' in text
    assert 'WOW_DRY_RUN_ONLY: "true"' in text
    assert "automatic_certification" in text
    assert "automatic_promotion" in text
    assert "probability_publishable" in text
    assert "can_execute" in text



def test_nfl_hourly_producer_rotates_over_actual_candidate_page_count():
    repo_root = Path(__file__).resolve().parents[3]
    source = (repo_root / ".github" / "workflows" / "wow-v17-nfl-prop-forward-evidence.yml").read_text()
    assert 'candidate_rotation' in source
    assert 'GITHUB_RUN_NUMBER % 10' not in source
    assert '"max_candidates":32' in source


def test_nfl_hourly_evidence_producer_scans_next_week_and_proves_schedule_source():
    """Off-days must advance to the next active slate; empty source results are not silent-green."""
    repo_root = Path(__file__).resolve().parents[3]
    source = (repo_root / ".github" / "workflows" / "wow-v17-nfl-prop-forward-evidence.yml").read_text()
    assert 'for day_offset in $(seq 0 7); do' in source
    assert 'slate_date="$(TZ=America/Chicago date -d "+${day_offset} days" +%F)"' in source
    assert 'third_day=' not in source
    assert source.count('/internal/v17/nfl-prop-forward-evidence/acquire') == 1
    assert 'candidate_rotation' in source
    assert 'max_candidates' in source
    assert 'issue_oidc_token' in source
    assert 'schedule_source_provider' in source
    assert 'ESPN_NFL_SCOREBOARD_V1' in source
    assert 'schedule_source_provider is missing' in source
    assert 'schedule_source_url is missing' in source
    assert 'automatic_certification' in source and 'automatic_promotion' in source
    assert 'probability_publishable' in source and 'WOW_CAN_EXECUTE: "false"' in source
    assert source.count('--max-time 10') == 1
    assert source.count('--max-time 75') == 1
    # Eight 10s OIDC + 75s POST bounds plus health fit the existing 12-minute job.
    assert 'timeout-minutes: 12' in source


def test_nfl_hourly_evidence_producer_logs_bounded_row_blocker_codes():
    """Held rows must be accountable in the run log: the endpoint's row-scoped blocker
    codes (player:stat:CODE) are printed, bounded, and never replace the authority checks."""
    repo_root = Path(__file__).resolve().parents[3]
    source = (repo_root / ".github" / "workflows" / "wow-v17-nfl-prop-forward-evidence.yml").read_text()
    assert "'blockers': [str(b)[:200] for b in (payload.get('blockers') or [])[:40]]" in source
    # The fail-closed authority assertions stay ahead of the summary print.
    assert source.index("must remain false") < source.index("'blockers': [str(b)[:200]")
