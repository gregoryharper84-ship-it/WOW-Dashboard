from pathlib import Path


def test_scout_historical_compaction_is_bounded_and_provenance_gated():
    root = Path(__file__).resolve().parent
    sql = (root / "v17" / "sql" / "20261208_scout_evidence_compaction_batches.sql").read_text(
        encoding="utf-8"
    )
    normalized = " ".join(sql.lower().split())

    assert "p_batch_size integer default 10000" in normalized
    assert "p_dry_run boolean default true" in normalized
    assert "limit p_batch_size" in normalized
    assert "for update of o" in normalized
    assert "for update of l" in normalized
    assert "s.payload_hash = b.checksum" in normalized
    assert "s.provider = coalesce(b.source_name, 'unknown')" in normalized
    assert "s.payload is not null" in normalized
    assert "evidence_value = '{}'::jsonb" in normalized
    assert "provider_entities = '{}'::jsonb" in normalized
    assert "last_observation_id" in normalized
    assert "last_link_candidate_id" in normalized
    assert "last_link_snapshot_id" in normalized
    assert "complete_with_unmatched" in normalized
    assert "set statement_timeout = '60s'" in normalized
    assert "set lock_timeout = '2s'" in normalized

    # The runner preserves the immutable raw payload and sporting authority.
    assert "update wow_scout.source_snapshots" not in normalized
    assert "delete from" not in normalized
    assert "truncate " not in normalized
    assert "drop table" not in normalized
    assert "vacuum full" not in normalized
    assert "can_execute = true" not in normalized
    assert "prediction_authority = true" not in normalized


def test_scout_compaction_migration_does_not_schedule_or_start_work():
    root = Path(__file__).resolve().parent
    sql = (root / "v17" / "sql" / "20261208_scout_evidence_compaction_batches.sql").read_text(
        encoding="utf-8"
    )
    normalized = " ".join(sql.lower().split())

    assert "cron.schedule(" not in normalized
    assert "compact_market_evidence_batch(10000, false)" not in normalized
    assert "default true" in normalized



def test_scout_compaction_uses_existing_composite_snapshot_index():
    root = Path(__file__).resolve().parent
    sql = (root / "v17" / "sql" / "20261208_scout_evidence_compaction_indexed_join.sql").read_text(
        encoding="utf-8"
    )
    normalized = " ".join(sql.lower().split())

    assert "p_batch_size > 10000" in normalized
    assert "join wow_scout.candidates as c" in normalized
    assert "join wow_scout.source_snapshots as s" in normalized
    assert "s.provider = coalesce(b.source_name, 'unknown')" in normalized
    assert "s.sport_key = c.sport_key" in normalized
    assert "s.capability = b.evidence_type" in normalized
    assert "s.payload_hash = b.checksum" in normalized
    assert "join wow_scout.candidate_source_links as l" in normalized
    assert "l.snapshot_id = s.snapshot_id" in normalized
    assert "distinct on" not in normalized
    assert "b.raw_value = canonical.full_payload" in normalized
    assert "b.raw_text = canonical.full_payload" in normalized
    assert "pg_input_is_valid" in normalized
    assert "'source_snapshot_id', r.snapshot_id" in normalized
    assert "update wow_scout.candidate_source_links" not in normalized
    assert "security invoker" in normalized
    assert "security definer" not in normalized
    assert "from public, anon, authenticated, service_role" in normalized
    assert "scout_compaction_dry_run_required" in normalized
    assert "'status', v_progress.status" in normalized
    assert "update wow_scout.source_snapshots" not in normalized
    assert "delete from" not in normalized
    assert "drop table" not in normalized


def test_scout_compaction_runbook_uses_safe_indexed_batch_size():
    root = Path(__file__).resolve().parent
    doc = (root / "docs" / "scout-historical-evidence-compaction.md").read_text(
        encoding="utf-8"
    )
    # Manual operator path remains the verified 500-row dry-run/write limit.
    assert "compact_market_evidence_batch(500, true)" in doc
    assert "compact_market_evidence_batch(500, false)" in doc
    assert "compact_market_evidence_batch(750, true)" not in doc
    assert "compact_market_evidence_batch(750, false)" not in doc
    # Scheduled wrapper remains the verified 1,000-row batch with self-unscheduling.
    assert "compact_market_evidence_batch(1000, false)" in doc
    assert "compact_market_evidence_batch(10000, false)" not in doc
    assert "50,000-row attempt exceeded" in doc
    assert "compact_market_evidence_batch(50000, false)" not in doc
    assert r"\n" not in doc
    assert "Legacy `candidate_source_links.provider_entities` is preserved" in doc
    assert "cron.unschedule('wow-scout-evidence-compaction')" in doc
    assert "IF v_result->>'status' IN ('PAUSED','COMPLETE','COMPLETE_WITH_UNMATCHED','COMPLETE_WITH_DEFERRED_LINKS')" in doc
    assert "0,1,3-7,9-12,14-16,18-22,24-31,33-37,39-44,46,48-52,54-59 * * * *" in doc
