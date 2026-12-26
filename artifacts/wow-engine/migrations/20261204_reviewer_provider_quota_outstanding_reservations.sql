-- Reviewer provider quota ledger -- accounting semantics fix (2026-12-04).
--
-- Incident trail: on 2026-12-04 the wow-v28-gemini-qa-bridge inference window
-- reported reserved_count=10 and consumed_count=10 next to only 7 reservation
-- rows, and admission refused (WOW06 PROVIDER_QUOTA_EXHAUSTED) while nothing
-- was in flight. Root cause is not lost data: fn_reserve incremented
-- reserved_count on every reserve -- including the in-place renewal of the
-- same logical_request_key -- and nothing returned the unit when a
-- reservation was consumed or completed. reserved_count therefore accumulated
-- every charge ever made in the window while consumed_count independently
-- tallied spend, so one number was read as both "outstanding" and "spent",
-- and the column's name stopped matching what it held.
--
-- This migration makes the two counters mean what they are named:
--   reserved_count  = reservations currently outstanding (state RESERVED)
--   consumed_count  = provider requests this window has spent
-- and admission now refuses when consumed_count + reserved_count reaches
-- limit_count.
--
-- Capacity is deliberately unchanged. Under the previous code a window of N
-- admitted exactly N requests, because the gate counted charges that were
-- never refunded once sent. Under this code the same N requests are admitted,
-- because the gate counts those same N consumed units plus whatever is in
-- flight. This is not a wider budget: it is the same budget, counted in the
-- place that records spend. A completed review stops holding a *reserve*,
-- which is what the column name promises; it does not get its unit back.
--
-- Nothing else about the state machine changes: window validity, scope lock,
-- duplicate/in-flight refusal, quarantine handling, release, expiry recovery,
-- the circuit breaker, audit append-only behaviour and every role grant are
-- untouched. The two replaced functions are copied verbatim from
-- 20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql except for the
-- accounting statements marked below.
--
-- Rollback: re-apply the fn_reserve / fn_begin_consumption definitions from
-- 20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql (this file is the
-- only later definition of them). The reserved_count backfill below is not
-- reversible from the counters; restore it from backup if you need the old
-- (charged-never-refunded) numbers back.

BEGIN;

SET LOCAL ROLE wow_quota_owner;

-- Serialise the backfill against live quota traffic. A reserve (or consume)
-- that commits while this UPDATE waits still evaluates its counting subquery
-- against the snapshot taken before the wait: the row lock wait re-reads the
-- quota_window row it is updating, but not the reservation rows the
-- correlated count scans. Without a table lock, such a request is counted --
-- or not counted -- as of the wrong moment and leaves reserved_count wrong
-- (typically short by the reservation that committed mid-backfill, which the
-- next fn_begin_consumption turns into a reserved_count >= 0 CHECK violation).
-- ACCESS EXCLUSIVE here blocks fn_reserve, fn_begin_consumption, fn_release
-- and fn_recover_unsent for the duration, so no reservation can move between
-- the count and the write. Lock order matches the row-lock order those
-- functions use (reservation, then quota_window).
LOCK TABLE wow_reviewer_quota.reservation, wow_reviewer_quota.quota_window
IN ACCESS EXCLUSIVE MODE;

-- Make the column mean what it says for windows that already exist: an
-- outstanding reservation is a row in state RESERVED, and nothing else.
-- consumed_count is left exactly as it was, so no window gains spend
-- headroom from this backfill and no exhausted window becomes usable again.
UPDATE wow_reviewer_quota.quota_window w
   SET reserved_count = COALESCE((
           SELECT count(*)
             FROM wow_reviewer_quota.reservation r
            WHERE r.window_key = w.window_key
              AND r.state = 'RESERVED'
       ), 0);

COMMENT ON COLUMN wow_reviewer_quota.quota_window.reserved_count IS
    'Reservations outstanding in this window (state RESERVED). Moved into '
    'consumed_count by fn_begin_consumption; returned by fn_release and '
    'fn_recover_unsent for requests provably never sent. Admission requires '
    'reserved_count + consumed_count < limit_count.';
COMMENT ON COLUMN wow_reviewer_quota.quota_window.consumed_count IS
    'Provider requests this window has spent. Never decremented: a unit that '
    'reached transport is gone for the life of the window.';

CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_reserve(
    p_repo text, p_pr text, p_head_sha text, p_base_sha text, p_diff_digest text,
    p_reviewer text, p_provider text, p_project_scope text, p_model text, p_policy text,
    p_payload_digest text, p_entitlement text, p_window_key text, p_ttl_seconds integer,
    p_circuit_threshold integer DEFAULT 3
) RETURNS TABLE(logical_request_key text, reservation_token uuid, attempt_count integer, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_key text := wow_reviewer_quota.fn_canonical_request_key(
        p_repo, p_pr, p_head_sha, p_base_sha, p_diff_digest,
        p_reviewer, p_provider, p_project_scope, p_model, p_policy, p_payload_digest
    );
    v_now timestamptz;
    v_expires_at timestamptz;
    v_window record;
    v_existing record;
    v_inflight_other integer;
    v_token uuid := gen_random_uuid();
    v_attempt integer;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(p_provider || E'\x1f' || p_project_scope, 0));

    IF wow_reviewer_quota.fn_circuit_open(p_provider, p_project_scope, p_circuit_threshold) THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW12', MESSAGE = 'circuit_open_unresolved_quarantine';
    END IF;

    -- Take every row lock before reading the clock, in the same order as
    -- every other function (reservation row, then quota_window row).
    -- NOTE: never test "record_var IS NULL" / "IS NOT NULL" for a
    -- multi-column record with nullable columns -- see fn_begin_
    -- consumption's sibling comment for why. logical_request_key is
    -- NOT NULL, so testing it is the reliable "was a row found" check.
    -- Qualify the column: RETURNS TABLE(... logical_request_key ...)
    -- creates a PL/pgSQL variable of the same name that otherwise makes
    -- an unqualified WHERE clause AmbiguousColumn.
    SELECT * INTO v_existing
      FROM wow_reviewer_quota.reservation r
     WHERE r.logical_request_key = v_key
     FOR UPDATE;
    SELECT * INTO v_window FROM wow_reviewer_quota.quota_window WHERE window_key = p_window_key FOR UPDATE;

    -- All locks held; nothing below can wait. Read the real clock now.
    v_now := clock_timestamp();

    -- window_key is NOT NULL and is the reliable found/not-found probe.
    IF v_window.window_key IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW02', MESSAGE = 'quota_window_not_found';
    END IF;
    IF v_now < v_window.window_start OR v_now >= v_window.window_end THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW03', MESSAGE = 'quota_window_not_active';
    END IF;
    IF v_window.project_scope <> p_project_scope OR v_window.provider <> p_provider THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW04', MESSAGE = 'quota_window_scope_mismatch';
    END IF;

    IF v_existing.logical_request_key IS NOT NULL AND v_existing.state NOT IN ('RELEASED', 'EXPIRED', 'COMPLETED') THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW05', MESSAGE = 'duplicate_live_reservation';
    END IF;

    -- Property 6 (hardened): at most one non-terminal reservation per
    -- (provider, project_scope), across any logical_request_key -- not
    -- just this one. The advisory lock held above makes this check and
    -- the eventual insert/update atomic together.
    SELECT count(*) INTO v_inflight_other
      FROM wow_reviewer_quota.reservation r
     WHERE r.provider = p_provider AND r.project_scope = p_project_scope
       AND r.state IN ('RESERVED', 'CONSUMED') AND r.logical_request_key <> v_key;
    IF v_inflight_other > 0 THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW11', MESSAGE = 'scope_already_in_flight';
    END IF;

    -- Outstanding-reservation accounting (20261204): admission judges
    -- this window's *spend plus what is outstanding right now*, not the
    -- number of reservations ever charged into it. reserved_count holds
    -- only RESERVED rows: fn_begin_consumption moves the unit to
    -- consumed_count, and fn_release / fn_recover_unsent give it back
    -- because the request was provably never sent. Total provider
    -- requests funded per window is unchanged -- every request still
    -- passes this gate exactly once and a consumed unit is never
    -- returned -- so this cannot let a window exceed limit_count sends.
    UPDATE wow_reviewer_quota.quota_window
       SET reserved_count = reserved_count + 1
     WHERE window_key = p_window_key
       AND reserved_count + consumed_count < limit_count;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW06', MESSAGE = 'quota_exhausted';
    END IF;

    v_expires_at := v_now + make_interval(secs => p_ttl_seconds);

    IF v_existing.logical_request_key IS NULL THEN
        BEGIN
            INSERT INTO wow_reviewer_quota.reservation
                (logical_request_key, current_entitlement, provider, project_scope, window_key,
                 state, reservation_token, attempt_count, reserved_at, expires_at)
            VALUES (v_key, p_entitlement, p_provider, p_project_scope, p_window_key,
                    'RESERVED', v_token, 1, v_now, v_expires_at);
            v_attempt := 1;
        EXCEPTION WHEN unique_violation THEN
            RAISE EXCEPTION USING ERRCODE = 'WOW05', MESSAGE = 'duplicate_live_reservation';
        END;
    ELSE
        UPDATE wow_reviewer_quota.reservation r
           SET state = 'RESERVED', reservation_token = v_token,
               attempt_count = r.attempt_count + 1, reserved_at = v_now,
               expires_at = v_expires_at, consumed_at = NULL, quarantined_at = NULL,
               current_entitlement = p_entitlement,
               provider = p_provider, project_scope = p_project_scope, window_key = p_window_key
         WHERE r.logical_request_key = v_key
        RETURNING r.attempt_count INTO v_attempt;
    END IF;

    -- Property 8: the attempt's full context goes into the append-only
    -- audit log, so immutable attempt history survives even though the
    -- reservation row itself is mutated in place on renewal. Every field
    -- that feeds logical_request_key is recorded (the key is a one-way
    -- hash and cannot be reversed), plus the entitlement that backed this
    -- attempt. entitlement must be a non-secret identifier/generation
    -- label, never a credential value.
    PERFORM wow_reviewer_quota.fn_audit(v_key, 'RESERVE', jsonb_build_object(
        'token', v_token, 'attempt_count', v_attempt, 'window_key', p_window_key,
        'reserved_at', v_now, 'expires_at', v_expires_at,
        'repo', p_repo, 'pr', p_pr, 'head_sha', p_head_sha, 'base_sha', p_base_sha,
        'diff_digest', p_diff_digest, 'reviewer', p_reviewer,
        'provider', p_provider, 'project_scope', p_project_scope,
        'model', p_model, 'policy', p_policy, 'payload_digest', p_payload_digest,
        'entitlement', p_entitlement
    ));
    RETURN QUERY SELECT v_key, v_token, v_attempt, v_expires_at;
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_reserve(
    text, text, text, text, text, text, text, text, text, text, text, text, text, integer, integer
) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_reserve(
    text, text, text, text, text, text, text, text, text, text, text, text, text, integer, integer
) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_reserve(
    text, text, text, text, text, text, text, text, text, text, text, text, text, integer, integer
) TO wow_quota_controller;

CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_begin_consumption(
    p_logical_request_key text, p_reservation_token uuid
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_now timestamptz;
    v_window_key text;
    v_expires_at timestamptz;
    v_window record;
    v_consumed boolean;
BEGIN
    -- Lock the reservation row, then its window row; read the real clock
    -- only once both are held (see fn_reserve). A call that started before
    -- expiry but waited past it must be rejected.
    SELECT r.window_key, r.expires_at INTO v_window_key, v_expires_at
      FROM wow_reviewer_quota.reservation r
     WHERE r.logical_request_key = p_logical_request_key AND r.state = 'RESERVED'
       AND r.reservation_token = p_reservation_token
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW07', MESSAGE = 'stale_or_inactive_reservation';
    END IF;

    SELECT * INTO v_window FROM wow_reviewer_quota.quota_window WHERE window_key = v_window_key FOR UPDATE;
    v_now := clock_timestamp();

    IF v_expires_at <= v_now THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW07', MESSAGE = 'stale_or_inactive_reservation';
    END IF;
    IF v_now < v_window.window_start OR v_now >= v_window.window_end THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW03', MESSAGE = 'quota_window_not_active';
    END IF;

    UPDATE wow_reviewer_quota.reservation
       SET state = 'CONSUMED', consumed_at = v_now
     WHERE logical_request_key = p_logical_request_key AND state = 'RESERVED'
       AND reservation_token = p_reservation_token AND expires_at > v_now
    RETURNING true INTO v_consumed;
    -- The reservation row and the window counters move together or not at
    -- all: a stale token (or a reservation that expired between the clock
    -- read and this UPDATE) must never bill a consumption that did not
    -- happen, nor release an outstanding unit that is still held.
    IF NOT COALESCE(v_consumed, false) THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW07', MESSAGE = 'stale_or_inactive_reservation';
    END IF;
    UPDATE wow_reviewer_quota.quota_window
       SET consumed_count = consumed_count + 1,
           reserved_count = reserved_count - 1
     WHERE window_key = v_window_key;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'CONSUME_BEGIN', '{}'::jsonb);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) TO wow_quota_controller;

COMMIT;
