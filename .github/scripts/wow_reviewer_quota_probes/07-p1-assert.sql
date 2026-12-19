-- P1 assertions (deployer; reads only the deployer-owned probe table).
-- Equality must hold for a window that never consumed, and any divergence must
-- be explained by rows that were charged and consumed: the old code could only
-- over-count, never under-count. The fixture window's numbers are exact.
\if :{?RUN}
\else
\echo 'RUN is not set: run this file with -v RUN=<id>'
DO $$ BEGIN RAISE EXCEPTION 'RUN is not set: pass -v RUN=<id>'; END $$;
\endif
SET probe.run_id = :'RUN';

DO $$
DECLARE r record;
        v_run text := current_setting('probe.run_id', true);
BEGIN
    IF v_run IS NULL OR v_run = '' THEN
        RAISE EXCEPTION 'probe.run_id is not set; run this file with -v RUN=<id>';
    END IF;

    FOR r IN SELECT * FROM wow_probe.pre_20261204 LOOP
        IF r.pre_divergence < 0 THEN
            RAISE EXCEPTION 'P1 FAILED window %: reserved_count % is BELOW its % outstanding rows; the old code could not under-count, so this is not the defect being repaired',
                r.window_key, r.pre_reserved, r.pre_outstanding;
        END IF;
        -- The old code charged once per reserve and refunded only never-sent
        -- units, so reserved_count >= the rows charged and consumed. Renewals
        -- can push it higher; it can never be lower.
        IF r.pre_divergence < r.pre_spent_rows THEN
            RAISE EXCEPTION 'P1 FAILED window %: divergence % is smaller than its % charged-and-consumed rows',
                r.window_key, r.pre_divergence, r.pre_spent_rows;
        END IF;
        IF r.window_key = 'probe:20261204:backfill:' || v_run
           AND (r.pre_reserved, r.pre_consumed, r.pre_outstanding, r.pre_divergence)
               IS DISTINCT FROM (3, 2, 1, 2) THEN
            RAISE EXCEPTION 'P1 FAILED: fixture window is (%, %, %, %), expected (3 reserved, 2 consumed, 1 outstanding, 2 divergence)',
                r.pre_reserved, r.pre_consumed, r.pre_outstanding, r.pre_divergence;
        END IF;
        IF r.window_key = 'probe:20261204:pristine:' || v_run
           AND r.pre_reserved <> r.pre_outstanding THEN
            RAISE EXCEPTION 'P1 FAILED: never-consumed window already disagrees (% reserved vs % outstanding)',
                r.pre_reserved, r.pre_outstanding;
        END IF;
    END LOOP;
    RAISE NOTICE 'P1 PASS: pre-backfill divergence recorded and explained';
END $$;
