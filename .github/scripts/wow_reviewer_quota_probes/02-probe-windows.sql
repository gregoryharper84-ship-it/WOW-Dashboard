-- Provision the four probe windows (auditor). A window cannot be dropped later
-- (reservation.window_key has a foreign key), and fn_ensure_quota_window is
-- idempotent, so every window key carries the run id.
\if :{?RUN}
\else
\echo 'RUN is not set: run this file with -v RUN=<id>'
DO $$ BEGIN RAISE EXCEPTION 'RUN is not set: pass -v RUN=<id>'; END $$;
\endif

SELECT wow_reviewer_quota.fn_ensure_quota_window(
    'probe:20261204:backfill:'||:'RUN', 'gemini-probe', 'probe:backfill',
    clock_timestamp() - interval '1 hour', clock_timestamp() + interval '1 hour', 10);
SELECT wow_reviewer_quota.fn_ensure_quota_window(
    'probe:20261204:pristine:'||:'RUN', 'gemini-probe', 'probe:pristine',
    clock_timestamp() - interval '1 hour', clock_timestamp() + interval '1 hour', 5);
SELECT wow_reviewer_quota.fn_ensure_quota_window(
    'probe:20261204:capacity-pre:'||:'RUN', 'gemini-probe', 'probe:capacity-pre',
    clock_timestamp() - interval '1 hour', clock_timestamp() + interval '1 hour', 10);
SELECT wow_reviewer_quota.fn_ensure_quota_window(
    'probe:20261204:capacity:'||:'RUN', 'gemini-probe', 'probe:capacity',
    clock_timestamp() - interval '1 hour', clock_timestamp() + interval '1 hour', 10);
