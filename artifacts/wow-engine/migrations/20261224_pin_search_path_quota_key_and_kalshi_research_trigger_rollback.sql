-- Rollback for #3184: clears only the search_path setting. Does not drop or
-- recreate either function and does not touch owners or grants. Acts as
-- wow_quota_owner for its function, for the reason given in the migration.
DO $unpin$
BEGIN
    IF to_regprocedure('wow_reviewer_quota.fn_canonical_request_key(text,text,text,text,text,text,text,text,text,text,text)') IS NOT NULL THEN
        SET LOCAL ROLE wow_quota_owner;
        ALTER FUNCTION wow_reviewer_quota.fn_canonical_request_key(
            text, text, text, text, text, text, text, text, text, text, text
        ) RESET search_path;
        RESET ROLE;
    END IF;
    IF to_regprocedure('public.wow_kalshi_slip_research_immutable()') IS NOT NULL THEN
        ALTER FUNCTION public.wow_kalshi_slip_research_immutable() RESET search_path;
    END IF;
END
$unpin$;
