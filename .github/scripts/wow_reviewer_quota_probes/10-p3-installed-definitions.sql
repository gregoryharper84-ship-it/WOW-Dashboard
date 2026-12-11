-- P3 -- the INSTALLED definitions, not the files (auditor). Every file can be
-- correct on main while the database still runs the charges-only gate, so this
-- reads back what is actually installed. The stricter statement-shape contract
-- (both counters moved in one statement; completion touches neither) stays in
-- test_reviewer_provider_quota_accounting_invariants.py.
DO $$
DECLARE v_reserve text := pg_get_functiondef('wow_reviewer_quota.fn_reserve(text,text,text,text,text,text,text,text,text,text,text,text,text,integer,integer)'::regprocedure);
        v_consume text := pg_get_functiondef('wow_reviewer_quota.fn_begin_consumption(text,uuid)'::regprocedure);
BEGIN
    IF v_reserve !~* 'reserved_count\s*\+\s*consumed_count\s*<\s*limit_count'
       AND v_reserve !~* 'consumed_count\s*\+\s*reserved_count\s*<\s*limit_count' THEN
        RAISE EXCEPTION 'P3 FAILED: installed fn_reserve does not admit on outstanding + spent';
    END IF;
    IF v_reserve ~* 'reserved_count\s*<\s*limit_count' THEN
        RAISE EXCEPTION 'P3 FAILED: installed fn_reserve still contains the charges-only gate';
    END IF;
    IF v_consume !~* 'UPDATE\s+wow_reviewer_quota\.quota_window\s+SET[^;]*consumed_count\s*=\s*consumed_count\s*\+\s*1[^;]*reserved_count\s*=\s*reserved_count\s*-\s*1' THEN
        RAISE EXCEPTION 'P3 FAILED: installed fn_begin_consumption does not record the spend and release the outstanding unit in one statement';
    END IF;
    RAISE NOTICE 'P3 PASS: installed functions carry the new accounting';
END $$;
