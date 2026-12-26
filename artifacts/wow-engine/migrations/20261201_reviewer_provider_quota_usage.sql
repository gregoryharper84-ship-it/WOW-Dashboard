-- Incident #2136 Phase B2: actual provider token usage in the reviewer quota
-- ledger. Applies on top of 20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql
-- by the same deployer (which that migration granted SET on wow_quota_owner).
--
-- Usage is the provider-reported count from a definite successful response,
-- written atomically with the CONSUMED -> COMPLETED transition, so it can be
-- recorded at most once per attempt and never for an unsent or uncertain call.
-- Window totals accumulate across attempts; the per-row columns hold the most
-- recent attempt's usage and usage_attempt says which one.

SET ROLE wow_quota_owner;

ALTER TABLE wow_reviewer_quota.reservation
    ADD COLUMN IF NOT EXISTS input_tokens  bigint CHECK (input_tokens >= 0),
    ADD COLUMN IF NOT EXISTS output_tokens bigint CHECK (output_tokens >= 0),
    ADD COLUMN IF NOT EXISTS usage_attempt integer CHECK (usage_attempt >= 1);

ALTER TABLE wow_reviewer_quota.quota_window
    ADD COLUMN IF NOT EXISTS input_tokens_used  bigint NOT NULL DEFAULT 0 CHECK (input_tokens_used >= 0),
    ADD COLUMN IF NOT EXISTS output_tokens_used bigint NOT NULL DEFAULT 0 CHECK (output_tokens_used >= 0);

CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_complete_with_usage(
    p_logical_request_key text, p_input_tokens bigint, p_output_tokens bigint
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_window_key text;
    v_attempt integer;
BEGIN
    IF p_input_tokens IS NULL OR p_output_tokens IS NULL
       OR p_input_tokens < 0 OR p_output_tokens < 0 THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW13', MESSAGE = 'usage_invalid';
    END IF;
    -- Lock order as everywhere else: reservation row, then quota_window row.
    UPDATE wow_reviewer_quota.reservation r
       SET state = 'COMPLETED', input_tokens = p_input_tokens,
           output_tokens = p_output_tokens, usage_attempt = r.attempt_count
     WHERE r.logical_request_key = p_logical_request_key AND r.state = 'CONSUMED'
    RETURNING r.window_key, r.attempt_count INTO v_window_key, v_attempt;
    IF v_window_key IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW08', MESSAGE = 'not_consumed';
    END IF;
    UPDATE wow_reviewer_quota.quota_window
       SET input_tokens_used = input_tokens_used + p_input_tokens,
           output_tokens_used = output_tokens_used + p_output_tokens
     WHERE window_key = v_window_key;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'MARK_COMPLETED', jsonb_build_object(
        'attempt_count', v_attempt, 'input_tokens', p_input_tokens, 'output_tokens', p_output_tokens));
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_complete_with_usage(text, bigint, bigint) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_complete_with_usage(text, bigint, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_complete_with_usage(text, bigint, bigint) TO wow_quota_controller;

RESET ROLE;
