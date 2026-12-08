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
