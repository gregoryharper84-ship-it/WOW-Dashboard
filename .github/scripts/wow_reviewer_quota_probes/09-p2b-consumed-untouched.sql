-- P2b -- consumed_count untouched by the backfill (auditor): the "no window
-- gained spend headroom" guarantee. The only probe comparing two points in
-- time, so it is the only one that can blame the wrong thing. A window is
-- attested only if nothing started or was consumed in it since its snapshot
-- (real traffic, or this plan's own later capacity probe); anything else is
-- reported as excluded rather than failing the migration. The controlled
-- fixture window must still be among those attested, so the check cannot go
-- vacuous.
\if :{?RUN}
\else
\echo 'RUN is not set: run this file with -v RUN=<id>'
DO $$ BEGIN RAISE EXCEPTION 'RUN is not set: pass -v RUN=<id>'; END $$;
\endif
SET probe.run_id = :'RUN';

DO $$
DECLARE
    v_bad integer; v_compared integer; v_skipped integer; v_names text; v_fixture text;
    v_run text := current_setting('probe.run_id', true);
BEGIN
    IF v_run IS NULL OR v_run = '' THEN
        RAISE EXCEPTION 'probe.run_id is not set; run this file with -v RUN=<id>';
    END IF;
    v_fixture := 'probe:20261204:backfill:' || v_run;

    CREATE TEMP TABLE p2b_scope ON COMMIT DROP AS
    SELECT p.window_key, p.pre_consumed, p.limit_count,
           NOT EXISTS (
               SELECT 1 FROM wow_reviewer_quota.reservation r
                WHERE r.window_key = p.window_key
                  AND (r.reserved_at >= p.captured_at
                       OR (r.consumed_at IS NOT NULL AND r.consumed_at >= p.captured_at))
           ) AS quiescent
      FROM wow_probe.pre_20261204 p;

    SELECT count(*) FILTER (WHERE quiescent),
           count(*) FILTER (WHERE NOT quiescent),
           string_agg(window_key, ', ' ORDER BY window_key) FILTER (WHERE NOT quiescent)
      INTO v_compared, v_skipped, v_names
      FROM p2b_scope;

    IF v_compared = 0 THEN
        RAISE EXCEPTION 'P2b INCONCLUSIVE: no window was quiescent since its snapshot (% excluded), so consumed_count cannot be attributed to the backfill; quiesce reviewer traffic and re-run', v_skipped;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM p2b_scope WHERE window_key = v_fixture AND quiescent) THEN
        RAISE EXCEPTION 'P2b INCONCLUSIVE: the fixture window % saw activity after its snapshot, so even the controlled check is unattributable', v_fixture;
    END IF;

    SELECT count(*) INTO v_bad
      FROM p2b_scope s
      JOIN wow_reviewer_quota.quota_window w USING (window_key)
     WHERE s.quiescent
       AND (w.consumed_count <> s.pre_consumed OR w.limit_count <> s.limit_count);
    IF v_bad > 0 THEN
        RAISE EXCEPTION 'P2b FAILED: the backfill moved consumed_count or limit_count on % quiescent window(s) -- spend capacity changed', v_bad;
    END IF;

    RAISE NOTICE 'P2b PASS: consumed_count and limit_count unchanged on % quiescent window(s)%',
        v_compared,
        CASE WHEN v_skipped > 0
             THEN format('; excluded %s active window(s) as unattributable: %s', v_skipped, v_names)
             ELSE '' END;
END $$;
