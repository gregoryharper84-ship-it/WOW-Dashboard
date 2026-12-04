-- P1 -- snapshot reserved_count against outstanding RESERVED rows, before the
-- backfill (deployer). The deployer cannot read wow_reviewer_quota as itself,
-- so one transaction switches to SET LOCAL ROLE wow_quota_owner to write the
-- snapshot and to read the counters and rows it compares: both halves must come
-- from one snapshot or a probe can report a divergence that never existed.
\if :{?RUN}
\else
\echo 'RUN is not set: run this file with -v RUN=<id>'
DO $$ BEGIN RAISE EXCEPTION 'RUN is not set: pass -v RUN=<id>'; END $$;
\endif
SET probe.run_id = :'RUN';

BEGIN;
SET LOCAL ROLE wow_quota_owner;

INSERT INTO wow_probe.pre_20261204
    (window_key, limit_count, pre_reserved, pre_consumed,
     pre_outstanding, pre_spent_rows, pre_divergence, captured_at)
SELECT w.window_key, w.limit_count, w.reserved_count, w.consumed_count,
       (SELECT count(*) FROM wow_reviewer_quota.reservation r
         WHERE r.window_key = w.window_key AND r.state = 'RESERVED'),
       (SELECT count(*) FROM wow_reviewer_quota.reservation r
         WHERE r.window_key = w.window_key
           AND r.state IN ('CONSUMED','COMPLETED','UNKNOWN_QUARANTINE')),
       w.reserved_count - (SELECT count(*) FROM wow_reviewer_quota.reservation r
                            WHERE r.window_key = w.window_key AND r.state = 'RESERVED'),
       clock_timestamp()
FROM wow_reviewer_quota.quota_window w
ON CONFLICT (window_key) DO UPDATE
   SET limit_count = EXCLUDED.limit_count,
       pre_reserved = EXCLUDED.pre_reserved,
       pre_consumed = EXCLUDED.pre_consumed,
       pre_outstanding = EXCLUDED.pre_outstanding,
       pre_spent_rows = EXCLUDED.pre_spent_rows,
       pre_divergence = EXCLUDED.pre_divergence,
       captured_at = EXCLUDED.captured_at;

-- The requested "before" reading, one row per window.
SELECT window_key, pre_reserved, pre_outstanding,
       (pre_reserved = pre_outstanding) AS equal_before,
       pre_divergence, captured_at
  FROM wow_probe.pre_20261204 ORDER BY window_key;
COMMIT;
