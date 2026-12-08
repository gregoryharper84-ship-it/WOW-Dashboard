# Scout historical evidence compaction

## Purpose

The Scout data plane stores the same market evidence in three places:
- `wow_scout.source_snapshots.payload` — canonical, immutable full payload
- `wow_scout.observations.evidence_text/evidence_value` — duplicate full payload
- `wow_scout.candidate_source_links.provider_entities` — duplicate entity metadata

The new Python and Edge writers now write the normalized form. This migration adds a resumable, bounded runner for historical rows. It does not run automatically.

## Safety contract

- An observation is compacted only when its exact candidate link, provider and checksum resolve to a non-null `source_snapshots.payload`.
- If provenance does not resolve, the observation is left unchanged and counted as unmatched.
- `source_snapshots.payload`, `payload_hash`, observation checksum, candidate identity, observation timestamps, link status/reason, and execution-authority fields are not changed.
- `candidate_source_links.provider_entities` is cleared only when both the candidate and source snapshot still exist and the link is a non-executable direct market-evidence link.
- No row is deleted, no table is truncated, no index is created, and no job is scheduled by the migration.
- The batch runner defaults to dry-run and is capped at 50,000 rows per call.
- A progress row serializes calls and records both cursors, matched/unmatched counts, and completion status.

## Apply and validate

Apply `20261208_scout_evidence_compaction_batches.sql` through the existing Supabase migration workflow.

First inspect a bounded dry run:

```sql
SELECT wow_scout.compact_market_evidence_batch(1000, true);
```

Expected: a nonzero observation/link batch and high match counts. Do not proceed if unmatched counts are unexpectedly high; unmatched records are not modified.

Then compact one small batch and verify it:

```sql
SELECT wow_scout.compact_market_evidence_batch(1000, false);

SELECT
  count(*) FILTER (WHERE evidence_value = '{}'::jsonb) AS compact_observations,
  count(*) FILTER (WHERE evidence_value <> '{}'::jsonb) AS remaining_raw_observations
FROM wow_scout.observations
WHERE observation_id <= (
  SELECT last_observation_id
  FROM wow_scout.storage_compaction_progress
  WHERE job_name = 'market_evidence'
);

SELECT *
FROM wow_scout.storage_compaction_progress
WHERE job_name = 'market_evidence';
```

The original payload remains retrievable through `candidate_source_links` and `source_snapshots`.

## Optional bounded background execution

Only after the dry-run and first-batch readback pass, schedule one existing `pg_cron` job. The cadence below avoids the currently configured minute marks for MLB capture/hydration and other scheduled work:

```sql
SELECT cron.schedule(
  'wow-scout-evidence-compaction',
  '5,10,15,20,25,30,35,40,50,55 * * * *',
  $$SELECT wow_scout.compact_market_evidence_batch(50000, false);$$
);
```

Monitor:

```sql
SELECT *
FROM wow_scout.storage_compaction_progress
WHERE job_name = 'market_evidence';

SELECT jobid, jobname, schedule, active
FROM cron.job
WHERE jobname = 'wow-scout-evidence-compaction';

SELECT status, return_message, start_time, end_time
FROM cron.job_run_details
WHERE jobid = (
  SELECT jobid FROM cron.job
  WHERE jobname = 'wow-scout-evidence-compaction'
)
ORDER BY start_time DESC
LIMIT 20;
```

When progress reaches `COMPLETE`, stop the job. If it reaches `COMPLETE_WITH_UNMATCHED`, stop the job as well, preserve the unmatched rows, and investigate them separately; they were not modified:

```sql
SELECT cron.unschedule(jobid)
FROM cron.job
WHERE jobname = 'wow-scout-evidence-compaction';
```

## Physical space reclamation

Updates make rows logically compact but do not immediately shrink relation files. After the job is complete, measure table and TOAST sizes. Reclaim physical space with a maintenance-window rewrite of only the compacted tables:

```sql
VACUUM (FULL, ANALYZE) wow_scout.observations;
VACUUM (FULL, ANALYZE) wow_scout.candidate_source_links;
```

`VACUUM FULL` takes an exclusive table lock. Run the two statements separately outside a transaction, during a quiet window. Do not run while Scout persistence is active. Re-measure `pg_total_relation_size` and `pg_database_size` before any Supabase disk resize/upgrade.

The progress table is a durable audit receipt. `COMPLETE_WITH_UNMATCHED` means the batch runner reached the end while preserving rows whose provenance did not match exactly. The batch function can be retained for future controlled runs or dropped in a later cleanup migration.
