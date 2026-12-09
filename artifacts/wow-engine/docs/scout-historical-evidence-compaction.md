# Scout historical evidence compaction

## Purpose

The Scout data plane stores the same market evidence in three places:
- `wow_scout.source_snapshots.payload` — canonical, immutable full payload
- `wow_scout.observations.evidence_text/evidence_value` — duplicate full payload
- `wow_scout.candidate_source_links.provider_entities` — duplicate entity metadata

The new Python and Edge writers now write the normalized form. This migration adds a resumable, bounded runner for historical rows. It does not run automatically.

## Safety contract

- An observation is compacted only when its exact candidate link, provider, sport, capability and checksum resolve to a non-null non-executable `source_snapshots.payload`, AND both historical observation JSON representations equal that full payload after parsing. Malformed JSON and mismatches remain untouched. The compact text retains the explicit snapshot ID and hash. JSON equality proves content equivalence, not byte-identical serialization.
- If provenance does not resolve, the observation is left unchanged and counted as unmatched.
- `source_snapshots.payload`, `payload_hash`, observation checksum, candidate identity, observation timestamps, link status/reason, and execution-authority fields are not changed.
- Legacy `candidate_source_links.provider_entities` is preserved and the entire link cleanup lane is deferred without scanning or locking its rows until immutable historical entity reconstruction is proven. Endpoint existence is insufficient.
- No row is deleted, no table is truncated, no index is created, and no job is scheduled by the migration.
- The batch runner defaults to dry-run and is capped at 10,000 rows per call after the indexed-join migration. A 50,000-row attempt exceeded the production statement timeout and rolled back; no progress or data was changed by that attempt.
- A progress row serializes calls and records both cursors, matched/unmatched counts, and completion status.

## Apply and validate

Apply these two SQL files in order through the existing Supabase migration workflow:

1. `20261208_scout_evidence_compaction_batches.sql` creates the progress receipt and dry-run-first batch function.
2. `20261208_scout_evidence_compaction_indexed_join.sql` replaces the function with an indexed provider/sport/capability/checksum lookup and caps batches at 10,000 rows.

The second migration is the production version. Do not schedule the original 50,000-row batch size.

First inspect a bounded dry run using the production-calibrated 500-row manual batch:

```sql
SELECT wow_scout.compact_market_evidence_batch(500, true);
```

Expected: observation matches only where both JSON representations equal the full source payload. Link scan, match and rewrite deltas are intentionally zero; legacy link metadata is deferred. Do not proceed on unexpected observation mismatches or poor runtime. Unmatched records are not modified.

Then compact one small batch and verify it:

```sql
SELECT wow_scout.compact_market_evidence_batch(500, false);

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

Production calibration on Dec 8: a 500-row direct write completed successfully; a 750-row scheduled batch completed in 4.79 seconds; and a 1,000-row scheduled batch completed in 5.23 seconds, each with zero unmatched rows. A separate 1,000-row direct connector call did not return within the connector execution window and its progress receipt did not advance. Keep manual operator batches at 500; the verified scheduled batch is 1,000 rows per available minute. Retain the 10,000-row SQL hard ceiling only for future measured use. The current active cron jobs use minutes 2, 8, 13, 17, 23, 32, 38, 45, 47 and 53; re-check `cron.job` before scheduling because those timings can change. The schedule below avoids those marks and automatically unschedules itself on any terminal compaction status.

```sql
SELECT cron.schedule(
  'wow-scout-evidence-compaction',
  '0,1,3-7,9-12,14-16,18-22,24-31,33-37,39-44,46,48-52,54-59 * * * *',
  $command$
  DO $body$
  DECLARE v_result jsonb;
  BEGIN
    v_result := wow_scout.compact_market_evidence_batch(1000, false);
    IF v_result->>'status' IN ('PAUSED','COMPLETE','COMPLETE_WITH_UNMATCHED','COMPLETE_WITH_DEFERRED_LINKS') THEN
      PERFORM cron.unschedule('wow-scout-evidence-compaction');
    END IF;
  END;
  $body$;
  $command$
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

The scheduled wrapper unschedules itself when progress reaches `PAUSED`, `COMPLETE`, `COMPLETE_WITH_UNMATCHED` or `COMPLETE_WITH_DEFERRED_LINKS`. Confirm the job is inactive and review deferred legacy links separately. Do not schedule anything until the exact deployed writer has been verified to preserve complete nested source payloads and recovery is proven.

```sql
SELECT cron.unschedule(jobid)
FROM cron.job
WHERE jobname = 'wow-scout-evidence-compaction';
```

## Physical space reclamation

Updates make rows logically compact but do not immediately shrink relation files. After the job is complete, measure table and TOAST sizes. Reclaim physical space with a maintenance-window rewrite of only the compacted observations table, if sufficient headroom and verified backups exist:

```sql
VACUUM (FULL, ANALYZE) wow_scout.observations;
```

`VACUUM FULL` takes an exclusive table lock and requires temporary disk space for a replacement relation and indexes plus WAL headroom. Do not run until available physical disk space, backup recovery and the no-extra-spend ceiling are independently verified. Run the two statements separately outside a transaction, during a quiet window. Do not run while Scout persistence is active. Re-measure `pg_total_relation_size` and `pg_database_size` before any Supabase disk resize/upgrade.

The progress table is a durable audit receipt. `COMPLETE_WITH_UNMATCHED` means observation processing reached the end while preserving mismatched observations. `COMPLETE_WITH_DEFERRED_LINKS` means the observation lane finished with no recorded unmatched rows, while the historical link lane remains deliberately unprocessed. Neither proves full physical storage reclamation. The batch function can be retained for future controlled runs or dropped in a later cleanup migration.
