-- Pre-backfill fixture (controller), built only through the ledger's own API.
-- A freshly created window has no divergence to repair, so "before" would be
-- trivially equal; this reproduces the state the 2026-12-04 incident saw:
-- spend, a released charge, and one live reservation. R1/R2 complete, R3 is
-- released (provably never sent), R4 stays RESERVED. The pristine window is the
-- case where pre-backfill equality does hold and must.
\if :{?RUN}
\else
\echo 'RUN is not set: run this file with -v RUN=<id>'
DO $$ BEGIN RAISE EXCEPTION 'RUN is not set: pass -v RUN=<id>'; END $$;
\endif
SET probe.run_id = :'RUN';

DO $$
DECLARE
    i integer; v_key text; v_token uuid; v_attempt integer; v_expires timestamptz;
    v_res integer; v_con integer;
    v_run text := current_setting('probe.run_id', true);
    v_window text;
BEGIN
    IF v_run IS NULL OR v_run = '' THEN
        RAISE EXCEPTION 'probe.run_id is not set; run this file with -v RUN=<id>';
    END IF;
    v_window := 'probe:20261204:backfill:' || v_run;

    -- R1, R2: reserve -> consume -> complete (two units genuinely spent)
    FOR i IN 1..2 LOOP
        SELECT * INTO v_key, v_token, v_attempt, v_expires
          FROM wow_reviewer_quota.fn_reserve(
              'probe/repo', 'probe-pr-fix', 'head'||i::text, 'base', 'diff-fix-'||i::text,
              'gemini-probe', 'gemini-probe', 'probe:backfill', 'probe-model',
              'probe-policy', 'payload-fix-'||i::text, 'probe-entitlement', v_window, 300);
        PERFORM wow_reviewer_quota.fn_begin_consumption(v_key, v_token);
        PERFORM wow_reviewer_quota.fn_mark_completed(v_key);
    END LOOP;

    -- R3: reserve then release -- provably never sent, so the unit is returned
    SELECT * INTO v_key, v_token, v_attempt, v_expires
      FROM wow_reviewer_quota.fn_reserve(
          'probe/repo', 'probe-pr-fix', 'head3', 'base', 'diff-fix-3',
          'gemini-probe', 'gemini-probe', 'probe:backfill', 'probe-model',
          'probe-policy', 'payload-fix-3', 'probe-entitlement', v_window, 300);
    PERFORM wow_reviewer_quota.fn_release(v_key, v_token);

    -- R4: reserve and leave it outstanding (the live reservation)
    SELECT * INTO v_key, v_token, v_attempt, v_expires
      FROM wow_reviewer_quota.fn_reserve(
          'probe/repo', 'probe-pr-fix', 'head4', 'base', 'diff-fix-4',
          'gemini-probe', 'gemini-probe', 'probe:backfill', 'probe-model',
          'probe-policy', 'payload-fix-4', 'probe-entitlement', v_window, 300);

    -- pristine window (separate scope): one outstanding reservation, no spend
    PERFORM * FROM wow_reviewer_quota.fn_reserve(
        'probe/repo', 'probe-pr-fix', 'head5', 'base', 'diff-fix-5',
        'gemini-probe', 'gemini-probe', 'probe:pristine', 'probe-model',
        'probe-policy', 'payload-fix-5', 'probe-entitlement',
        'probe:20261204:pristine:' || v_run, 300);

    SELECT reserved_count, consumed_count INTO v_res, v_con
      FROM wow_reviewer_quota.quota_window WHERE window_key = v_window;
    IF (v_res, v_con) IS DISTINCT FROM (3, 2) THEN
        RAISE EXCEPTION 'FIXTURE FAILED: backfill window counters are (%, %), expected (3, 2) -- four charges, one released, two consumed, one outstanding',
            v_res, v_con;
    END IF;
    RAISE NOTICE 'FIXTURE PASS: reserved_count=3 consumed_count=2 outstanding=1 under the old accounting';
END $$;
