-- P4 -- a 10-unit window still funds exactly 10 requests AFTER the fix
-- (controller). The gap between P0 and P4 is the repair: reserved_count returns
-- to 0 after each completed cycle instead of staying at the charge count, while
-- the total admitted is unchanged at ten. The eleventh must be refused with
-- WOW06 specifically -- WOW05/WOW11 would mean the probe was measuring the
-- wrong refusal.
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
    v_window := 'probe:20261204:capacity:' || v_run;

    FOR i IN 1..10 LOOP
        SELECT * INTO v_key, v_token, v_attempt, v_expires
          FROM wow_reviewer_quota.fn_reserve(
              'probe/repo', 'probe-pr-cap', 'head'||i::text, 'base', 'diff-cap-'||i::text,
              'gemini-probe', 'gemini-probe', 'probe:capacity', 'probe-model',
              'probe-policy', 'payload-cap-'||i::text, 'probe-entitlement', v_window, 300);
        PERFORM wow_reviewer_quota.fn_begin_consumption(v_key, v_token);
        PERFORM wow_reviewer_quota.fn_mark_completed(v_key);

        SELECT reserved_count, consumed_count INTO v_res, v_con
          FROM wow_reviewer_quota.quota_window WHERE window_key = v_window;
        IF v_res <> 0 OR v_con <> i THEN
            RAISE EXCEPTION 'P4 FAILED after request %: (reserved_count, consumed_count) = (%, %), expected (0, %)',
                i, v_res, v_con, i;
        END IF;
    END LOOP;

    v_state := NULL; v_admitted := false;
    BEGIN
        SELECT * INTO v_key, v_token, v_attempt, v_expires
          FROM wow_reviewer_quota.fn_reserve(
              'probe/repo', 'probe-pr-cap', 'head11', 'base', 'diff-cap-11',
              'gemini-probe', 'gemini-probe', 'probe:capacity', 'probe-model',
              'probe-policy', 'payload-cap-11', 'probe-entitlement', v_window, 300);
        v_admitted := true;
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE;
    END;

    IF v_admitted THEN
        RAISE EXCEPTION 'P4 FAILED: an 11th request was admitted into a 10-unit window';
    END IF;
    IF v_state <> 'WOW06' THEN
        RAISE EXCEPTION 'P4 FAILED: the 11th request was refused with % instead of WOW06 quota_exhausted', v_state;
    END IF;

    SELECT reserved_count, consumed_count INTO v_res, v_con
      FROM wow_reviewer_quota.quota_window WHERE window_key = v_window;
    IF (v_res, v_con) IS DISTINCT FROM (0, 10) THEN
        RAISE EXCEPTION 'P4 FAILED: final counters are (%, %), expected (0, 10)', v_res, v_con;
    END IF;
    RAISE NOTICE 'P4 PASS: 10 sends funded, 11th refused WOW06, counters (0, 10)';
END $$;
