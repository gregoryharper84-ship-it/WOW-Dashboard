-- Incident #3184: Supabase advisor function_search_path_mutable (WARN).
-- Pin search_path on two functions that omitted it. ALTER FUNCTION only:
-- bodies, owners, volatility and grants are untouched, no grant is added.
-- Each pin is existence-guarded so the migration is safe on an environment
-- where the function's source migration has not been applied; the absent
-- branch is reported with a NOTICE rather than skipped silently.

DO $pin$
BEGIN
    -- Pure IMMUTABLE function using only pg_catalog built-ins
    -- (sha256, convert_to, encode); output is byte-identical after pinning.
    IF to_regprocedure('wow_reviewer_quota.fn_canonical_request_key(text,text,text,text,text,text,text,text,text,text,text)') IS NOT NULL THEN
        ALTER FUNCTION wow_reviewer_quota.fn_canonical_request_key(
            text, text, text, text, text, text, text, text, text, text, text
        ) SET search_path = pg_catalog, pg_temp;
    ELSE
        RAISE NOTICE 'wow_reviewer_quota.fn_canonical_request_key absent; search_path pin not applied';
    END IF;

    -- Append-only trigger function; body only raises KALSHI_RESEARCH_APPEND_ONLY.
    IF to_regprocedure('public.wow_kalshi_slip_research_immutable()') IS NOT NULL THEN
        ALTER FUNCTION public.wow_kalshi_slip_research_immutable() SET search_path = '';
    ELSE
        RAISE NOTICE 'public.wow_kalshi_slip_research_immutable absent; search_path pin not applied';
    END IF;
END
$pin$;
