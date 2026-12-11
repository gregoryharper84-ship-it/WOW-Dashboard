-- P0 -- capacity baseline under the PRE-20261204 accounting (controller).
-- A window of ten units must fund exactly ten provider requests under both
-- accountings; this is the "before" half. The per-cycle assertion is (i, i),
-- not (0, i): the old code never returns the charge, so reserved_count holds
-- the charge count while consumed_count holds the sends. P4 asserts (0, i)
-- after the fix -- the difference is the repair, the total is not.
\if :{?RUN}
\else
\echo 'RUN is not set: run this file with -v RUN=<id>'
DO $$ BEGIN RAISE EXCEPTION 'RUN is not set: pass -v RUN=<id>'; END $$;
\endif
SET probe.run_id = :'RUN';

DO $$
DECLARE
    i integer;
    v_key text; v_token uuid; v_attempt integer; v_expires timestamptz;
    v_res integer; v_con integer; v_state text; v_admitted boolean;
    v_run text := current_setting('probe.run_id', true);
    v_window text;
BEGIN
    IF v_run IS NULL OR v_run = '' THEN
        RAISE EXCEPTION 'probe.run_id is not set; run this file with -v RUN=<id>';
    END IF;
    v_window := 'probe:20261204:capacity-pre:' || v_run;

    FOR i IN 1..10 LOOP
        SELECT * INTO v_key, v_token, v_attempt, v_expires
          FROM wow_reviewer_quota.fn_reserve(
              'probe/repo', 'probe-pr-cap-pre', 'head'||i::text, 'base', 'diff-cap-pre-'||i::text,
              'gemini-probe', 'gemini-probe', 'probe:capacity-pre', 'probe-model',
              'probe-policy', 'payload-cap-pre-'||i::text, 'probe-entitlement', v_window, 300);
        PERFORM wow_reviewer_quota.fn_begin_consumption(v_key, v_token);
        PERFORM wow_reviewer_quota.fn_mark_completed(v_key);

        -- Old accounting: a charge is never returned, so reserved_count holds
        -- the charge count (i) while consumed_count holds the sends (i).
        SELECT reserved_count, consumed_count INTO v_res, v_con
          FROM wow_reviewer_quota.quota_window WHERE window_key = v_window;
        IF v_res <> i OR v_con <> i THEN
            RAISE EXCEPTION 'P0 FAILED after request %: (reserved_count, consumed_count) = (%, %), expected (%, %) under the pre-20261204 accounting',
                i, v_res, v_con, i, i;
        END IF;
    END LOOP;

    v_state := NULL; v_admitted := false;
    BEGIN
        SELECT * INTO v_key, v_token, v_attempt, v_expires
          FROM wow_reviewer_quota.fn_reserve(
              'probe/repo', 'probe-pr-cap-pre', 'head11', 'base', 'diff-cap-pre-11',
              'gemini-probe', 'gemini-probe', 'probe:capacity-pre', 'probe-model',
              'probe-policy', 'payload-cap-pre-11', 'probe-entitlement', v_window, 300);
        v_admitted := true;
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE;
    END;

    IF v_admitted THEN
        RAISE EXCEPTION 'P0 FAILED: an 11th request was admitted into a 10-unit window';
    END IF;
    IF v_state <> 'WOW06' THEN
        RAISE EXCEPTION 'P0 FAILED: the 11th request was refused with % instead of WOW06 quota_exhausted', v_state;
    END IF;

    SELECT reserved_count, consumed_count INTO v_res, v_con
      FROM wow_reviewer_quota.quota_window WHERE window_key = v_window;
    IF (v_res, v_con) IS DISTINCT FROM (10, 10) THEN
        RAISE EXCEPTION 'P0 FAILED: final counters are (%, %), expected (10, 10) under the old accounting', v_res, v_con;
    END IF;
    RAISE NOTICE 'P0 PASS: old code funded 10 sends, 11th refused WOW06, counters (10, 10)';
END $$;
