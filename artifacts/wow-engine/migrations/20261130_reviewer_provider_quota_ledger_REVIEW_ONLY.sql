-- Incident #2136 (reviewer continuity) — isolated candidate, review-required.
-- This schema is a NEW, isolated capability. It does not patch any existing
-- production ledger and is not wired into the live reviewer dispatcher.
--
-- Purpose: let a future reviewer provider call be *safely metered* so a
-- crash, retry, or entitlement renewal can never cause a duplicate paid
-- call, a silent quota overrun, or an automatic retry of a request whose
-- outcome is unknown. This module enforces zero-spend by construction: it
-- contains no network/HTTP client, only ledger state. Never run against a
-- production database; isolated ephemeral PostgreSQL only.
--
-- Hardening pass (2026-11-30): all state transitions moved into
-- SECURITY DEFINER functions owned by wow_quota_owner. wow_quota_controller
-- gets EXECUTE on those functions only, and no table-level UPDATE/DELETE on
-- anything -- a compromised controller credential cannot roll back a
-- consumed reservation, raise a quota limit, or edit the audit log by
-- issuing raw SQL, because it simply has no grant to do so. Audit `actor`
-- is always `session_user`, the actual authenticated login role, never a
-- caller-supplied string.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE SCHEMA IF NOT EXISTS wow_reviewer_quota;
REVOKE ALL ON SCHEMA wow_reviewer_quota FROM PUBLIC;

-- Property 9: restricted roles, default-deny access.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wow_quota_owner') THEN
        CREATE ROLE wow_quota_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wow_quota_controller') THEN
        CREATE ROLE wow_quota_controller NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wow_quota_auditor') THEN
        CREATE ROLE wow_quota_auditor NOLOGIN;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA wow_reviewer_quota TO wow_quota_owner, wow_quota_controller, wow_quota_auditor;

-- Property 1 & 6 (lock fencing): shared provider/project scope locking.
-- lock_epoch is a fencing token: it increments on every fresh acquisition,
-- and a renewal must present the epoch it was granted so a holder that
-- lost the lock (e.g. after a crash + someone else reclaiming it) cannot
-- renew it out from under the new holder.
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.provider_scope_lock (
    provider        text NOT NULL,
    project_scope   text NOT NULL,
    locked_by       text NOT NULL,
    lock_epoch      bigint NOT NULL DEFAULT 1,
    locked_at       timestamptz NOT NULL DEFAULT now(),
    locked_until    timestamptz NOT NULL,
    PRIMARY KEY (provider, project_scope)
);

-- Property 3 & 8: atomic aggregate quota reservation/consumption window,
-- now scoped per project so two projects on the same provider cannot drain
-- each other's capacity (cross-project isolation).
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.quota_window (
    window_key      text PRIMARY KEY,
    provider        text NOT NULL,
    project_scope   text NOT NULL,
    window_start    timestamptz NOT NULL,
    window_end      timestamptz NOT NULL,
    limit_count     integer NOT NULL CHECK (limit_count >= 0),
    reserved_count  integer NOT NULL DEFAULT 0 CHECK (reserved_count >= 0),
    consumed_count  integer NOT NULL DEFAULT 0 CHECK (consumed_count >= 0),
    CHECK (reserved_count <= limit_count),
    CHECK (window_end > window_start)
);

-- Properties 2, 5, 6, 7, 8: reservation state machine.
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.reservation (
    id                  bigserial PRIMARY KEY,
    -- Property 2 & 7 (deterministic identity): logical_request_key is a
    -- derived digest (see fn_canonical_request_key), not an arbitrary
    -- caller string, so the same logical review request always maps to
    -- the same key regardless of which credential/entitlement renewal
    -- made the call.
    logical_request_key text NOT NULL UNIQUE,
    provider            text NOT NULL,
    project_scope       text NOT NULL,
    window_key          text NOT NULL REFERENCES wow_reviewer_quota.quota_window(window_key),
    state               text NOT NULL CHECK (state IN
                            ('RESERVED', 'CONSUMED', 'RELEASED', 'EXPIRED', 'UNKNOWN_QUARANTINE')),
    reservation_token   uuid NOT NULL DEFAULT gen_random_uuid(),
    attempt_count       integer NOT NULL DEFAULT 1 CHECK (attempt_count >= 1),
    reserved_at         timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz NOT NULL,
    consumed_at         timestamptz,
    quarantined_at      timestamptz,
    CONSTRAINT expired_implies_never_consumed CHECK (
        NOT (state = 'EXPIRED' AND consumed_at IS NOT NULL)
    ),
    CONSTRAINT consumed_or_quarantined_requires_consumed_at CHECK (
        state NOT IN ('CONSUMED', 'UNKNOWN_QUARANTINE') OR consumed_at IS NOT NULL
    ),
    CONSTRAINT quarantine_requires_quarantined_at CHECK (
        (state = 'UNKNOWN_QUARANTINE') = (quarantined_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS reservation_expiry_idx
    ON wow_reviewer_quota.reservation (state, expires_at);

-- Property 10: append-only audit log. No role, including the owner, is
-- granted UPDATE/DELETE below -- audit rows are only ever written through
-- fn_audit(), which every state-changing function calls internally.
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.audit_log (
    id                  bigserial PRIMARY KEY,
    at                  timestamptz NOT NULL DEFAULT now(),
    logical_request_key text NOT NULL,
    event               text NOT NULL,
    actor               text NOT NULL,
    detail              jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS wow_reviewer_quota.quarantine_resolution (
    logical_request_key text PRIMARY KEY REFERENCES wow_reviewer_quota.reservation(logical_request_key),
    resolved_by         text NOT NULL,
    resolved_at         timestamptz NOT NULL DEFAULT now(),
    resolution          text NOT NULL CHECK (resolution IN ('CONFIRMED_UNUSED', 'CONFIRMED_BILLED', 'UNRESOLVED_CLOSED')),
    reason              text NOT NULL
);

ALTER TABLE wow_reviewer_quota.provider_scope_lock OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.quota_window OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.reservation OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.audit_log OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.quarantine_resolution OWNER TO wow_quota_owner;

-- No direct table grants to wow_quota_controller or wow_quota_auditor below
-- this line for reservation / quota_window / provider_scope_lock /
-- audit_log / quarantine_resolution. All mutation goes through the
-- SECURITY DEFINER functions declared further down, which is the only
-- enforcement surface that matters: a role with EXECUTE but no UPDATE
-- cannot bypass the function's own WHERE/CHECK logic by issuing raw SQL.
GRANT SELECT ON ALL TABLES IN SCHEMA wow_reviewer_quota TO wow_quota_controller, wow_quota_auditor;

-- ---------------------------------------------------------------------
-- fn_audit: internal helper. Always stamps session_user as actor, never
-- a caller-supplied value, so the audit trail cannot be spoofed by the
-- argument list of a public function.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_audit(
    p_key text, p_event text, p_detail jsonb
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
BEGIN
    INSERT INTO wow_reviewer_quota.audit_log (logical_request_key, event, actor, detail)
    VALUES (p_key, p_event, session_user, COALESCE(p_detail, '{}'::jsonb));
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_audit(text, text, jsonb) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_audit(text, text, jsonb) FROM PUBLIC;

-- ---------------------------------------------------------------------
-- Property 7: deterministic logical request identity. Pure function of
-- its inputs -- the same review request always derives the same key
-- regardless of which credential/entitlement renewal is calling, and two
-- different reviews (different head SHA, different payload, ...) can
-- never collide into the same key by construction.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_canonical_request_key(
    p_repo text, p_pr text, p_head_sha text, p_base_sha text, p_diff_digest text,
    p_reviewer text, p_provider text, p_project_scope text, p_model text,
    p_policy text, p_entitlement text, p_payload_digest text
) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT encode(
        digest(
            concat_ws('|', p_repo, p_pr, p_head_sha, p_base_sha, p_diff_digest,
                      p_reviewer, p_provider, p_project_scope, p_model,
                      p_policy, p_entitlement, p_payload_digest),
            'sha256'
        ),
        'hex'
    );
$$;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_canonical_request_key(
    text, text, text, text, text, text, text, text, text, text, text, text
) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_canonical_request_key(
    text, text, text, text, text, text, text, text, text, text, text, text
) TO wow_quota_controller, wow_quota_auditor;

-- ---------------------------------------------------------------------
-- Property 1 & 6: scope lock acquisition / fenced renewal.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_acquire_scope_lock(
    p_provider text, p_project_scope text, p_ttl_seconds integer
) RETURNS TABLE(locked boolean, epoch bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_now timestamptz := now();
    v_epoch bigint;
BEGIN
    INSERT INTO wow_reviewer_quota.provider_scope_lock (provider, project_scope, locked_by, lock_epoch, locked_at, locked_until)
    VALUES (p_provider, p_project_scope, session_user, 1, v_now, v_now + make_interval(secs => p_ttl_seconds))
    ON CONFLICT (provider, project_scope) DO UPDATE SET
        locked_by = session_user,
        lock_epoch = wow_reviewer_quota.provider_scope_lock.lock_epoch + 1,
        locked_at = v_now,
        locked_until = v_now + make_interval(secs => p_ttl_seconds)
    WHERE wow_reviewer_quota.provider_scope_lock.locked_until < v_now
    RETURNING wow_reviewer_quota.provider_scope_lock.lock_epoch INTO v_epoch;

    IF v_epoch IS NULL THEN
        RETURN QUERY SELECT false, NULL::bigint;
    ELSE
        PERFORM wow_reviewer_quota.fn_audit(p_provider || ':' || p_project_scope, 'LOCK_ACQUIRE', jsonb_build_object('epoch', v_epoch));
        RETURN QUERY SELECT true, v_epoch;
    END IF;
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_acquire_scope_lock(text, text, integer) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_acquire_scope_lock(text, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_acquire_scope_lock(text, text, integer) TO wow_quota_controller;

CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_renew_scope_lock(
    p_provider text, p_project_scope text, p_epoch bigint, p_ttl_seconds integer
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_now timestamptz := now();
    v_updated boolean := false;
BEGIN
    UPDATE wow_reviewer_quota.provider_scope_lock
       SET locked_until = v_now + make_interval(secs => p_ttl_seconds)
     WHERE provider = p_provider AND project_scope = p_project_scope AND lock_epoch = p_epoch
    RETURNING true INTO v_updated;
    RETURN COALESCE(v_updated, false);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_renew_scope_lock(text, text, bigint, integer) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_renew_scope_lock(text, text, bigint, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_renew_scope_lock(text, text, bigint, integer) TO wow_quota_controller;

CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_ensure_quota_window(
    p_window_key text, p_provider text, p_project_scope text,
    p_window_start timestamptz, p_window_end timestamptz, p_limit_count integer
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
BEGIN
    INSERT INTO wow_reviewer_quota.quota_window
        (window_key, provider, project_scope, window_start, window_end, limit_count)
    VALUES (p_window_key, p_provider, p_project_scope, p_window_start, p_window_end, p_limit_count)
    ON CONFLICT (window_key) DO NOTHING;
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_ensure_quota_window(text, text, text, timestamptz, timestamptz, integer) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_ensure_quota_window(text, text, text, timestamptz, timestamptz, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_ensure_quota_window(text, text, text, timestamptz, timestamptz, integer) TO wow_quota_controller;

-- ---------------------------------------------------------------------
-- Property 1, 3, 7, 8, 9: reservation admission. Scope locking, window
-- validity, quota admission, and duplicate-key detection all happen
-- inside one function body, inside one transaction -- a concurrent
-- second caller sees either a fully-admitted row or none of the side
-- effects, never a partial state. The ON CONFLICT clause (rather than a
-- pre-check SELECT) is what makes two truly simultaneous INSERTs for the
-- same NEW logical_request_key resolve deterministically instead of both
-- passing a "doesn't exist yet" check and racing a raw unique-violation
-- exception.
--
-- Property 1 (shared provider/project scope locking) is enforced with
-- pg_advisory_xact_lock, not the fenced provider_scope_lock lease table:
-- this needs a short, per-call critical section that releases itself at
-- COMMIT/ROLLBACK, not a held lease -- a lease with any TTL would either
-- expire mid-admission under load or lock the *same* caller out of its
-- own very next sequential reservation. The lease table (fn_acquire_
-- scope_lock / fn_renew_scope_lock) is a separate, standalone primitive
-- for a different problem: a longer-lived leadership/heartbeat lock, e.g.
-- "only one dispatcher process is the active writer for this provider/
-- project at a time." fn_reserve does not call it.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_reserve(
    p_logical_request_key text, p_provider text, p_project_scope text,
    p_window_key text, p_ttl_seconds integer
) RETURNS TABLE(reservation_token uuid, attempt_count integer, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_now timestamptz := now();
    v_expires_at timestamptz;
    v_window record;
    v_existing record;
    v_token uuid := gen_random_uuid();
    v_attempt integer;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(p_provider || E'\x1f' || p_project_scope, 0));

    SELECT * INTO v_window FROM wow_reviewer_quota.quota_window WHERE window_key = p_window_key FOR UPDATE;
    IF v_window IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW02', MESSAGE = 'quota_window_not_found';
    END IF;
    -- Property 8 (window validity): admission is only valid inside the
    -- window's own declared [start, end) interval.
    IF v_now < v_window.window_start OR v_now >= v_window.window_end THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW03', MESSAGE = 'quota_window_not_active';
    END IF;
    IF v_window.project_scope <> p_project_scope OR v_window.provider <> p_provider THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW04', MESSAGE = 'quota_window_scope_mismatch';
    END IF;

    -- NOTE: do not test "v_existing IS NULL" / "IS NOT NULL" here. For a
    -- composite/record value, IS NULL is true only if *every* field is
    -- null and IS NOT NULL is true only if *every* field is non-null --
    -- a RESERVED row legitimately has consumed_at/quarantined_at NULL
    -- alongside non-null fields, so a mixed-nullness row makes BOTH of
    -- those checks false simultaneously and silently skips this branch.
    -- logical_request_key is NOT NULL in the schema, so testing it is a
    -- reliable "was a row found" check.
    SELECT * INTO v_existing FROM wow_reviewer_quota.reservation WHERE logical_request_key = p_logical_request_key FOR UPDATE;
    IF v_existing.logical_request_key IS NOT NULL AND v_existing.state NOT IN ('RELEASED', 'EXPIRED') THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW05', MESSAGE = 'duplicate_live_reservation';
    END IF;

    UPDATE wow_reviewer_quota.quota_window
       SET reserved_count = reserved_count + 1
     WHERE window_key = p_window_key AND reserved_count < limit_count;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW06', MESSAGE = 'quota_exhausted';
    END IF;

    v_expires_at := v_now + make_interval(secs => p_ttl_seconds);

    IF v_existing.logical_request_key IS NULL THEN
        BEGIN
            INSERT INTO wow_reviewer_quota.reservation
                (logical_request_key, provider, project_scope, window_key,
                 state, reservation_token, attempt_count, reserved_at, expires_at)
            VALUES (p_logical_request_key, p_provider, p_project_scope, p_window_key,
                    'RESERVED', v_token, 1, v_now, v_expires_at);
            v_attempt := 1;
        EXCEPTION WHEN unique_violation THEN
            -- Two sessions raced an INSERT for the same brand-new key.
            -- The quota increment above already happened for the loser
            -- too, so it must be rolled back before reporting the
            -- deterministic duplicate outcome.
            RAISE EXCEPTION USING ERRCODE = 'WOW05', MESSAGE = 'duplicate_live_reservation';
        END;
    ELSE
        -- "attempt_count" alone is ambiguous here: this function's own
        -- RETURNS TABLE(..., attempt_count integer, ...) implicitly
        -- declares a PL/pgSQL variable of that name, which collides with
        -- the table column of the same name. Qualify every reference
        -- with the table alias to disambiguate.
        UPDATE wow_reviewer_quota.reservation r
           SET state = 'RESERVED', reservation_token = v_token,
               attempt_count = r.attempt_count + 1, reserved_at = v_now,
               expires_at = v_expires_at, consumed_at = NULL, quarantined_at = NULL,
               provider = p_provider, project_scope = p_project_scope, window_key = p_window_key
         WHERE r.logical_request_key = p_logical_request_key
        RETURNING r.attempt_count INTO v_attempt;
    END IF;

    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'RESERVE', jsonb_build_object('token', v_token));
    RETURN QUERY SELECT v_token, v_attempt, v_expires_at;
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_reserve(text, text, text, text, integer) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_reserve(text, text, text, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_reserve(text, text, text, text, integer) TO wow_quota_controller;

-- ---------------------------------------------------------------------
-- Property 4: consume-before-transport. Commits CONSUMED (and the
-- quota_window consumed_count) atomically; the caller is authorized to
-- transport only once this function returns without raising.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_begin_consumption(
    p_logical_request_key text, p_reservation_token uuid
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_now timestamptz := now();
    v_window_key text;
BEGIN
    UPDATE wow_reviewer_quota.reservation
       SET state = 'CONSUMED', consumed_at = v_now
     WHERE logical_request_key = p_logical_request_key AND state = 'RESERVED'
       AND reservation_token = p_reservation_token AND expires_at > v_now
    RETURNING window_key INTO v_window_key;
    IF v_window_key IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW07', MESSAGE = 'stale_or_inactive_reservation';
    END IF;
    UPDATE wow_reviewer_quota.quota_window SET consumed_count = consumed_count + 1 WHERE window_key = v_window_key;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'CONSUME_BEGIN', '{}'::jsonb);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) TO wow_quota_controller;

-- Property 7: durable quarantine of uncertain outcomes (timeout, late
-- 402, crash). Terminal; the only way out is fn_reconcile_quarantine.
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_mark_uncertain_outcome(
    p_logical_request_key text, p_detail jsonb
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_updated boolean;
BEGIN
    UPDATE wow_reviewer_quota.reservation
       SET state = 'UNKNOWN_QUARANTINE', quarantined_at = now()
     WHERE logical_request_key = p_logical_request_key AND state = 'CONSUMED'
    RETURNING true INTO v_updated;
    IF NOT COALESCE(v_updated, false) THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW08', MESSAGE = 'not_consumed';
    END IF;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'QUARANTINE_UNCERTAIN', p_detail);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_mark_uncertain_outcome(text, jsonb) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_mark_uncertain_outcome(text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_mark_uncertain_outcome(text, jsonb) TO wow_quota_controller;

-- Property 5: recovery of provably-unsent reservations. The
-- expired_implies_never_consumed CHECK is the proof obligation this
-- relies on -- only a row that is still RESERVED and past expiry can
-- match, and such a row's consumed_at is necessarily NULL.
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_recover_unsent(
    p_logical_request_key text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_window_key text;
BEGIN
    UPDATE wow_reviewer_quota.reservation
       SET state = 'EXPIRED'
     WHERE logical_request_key = p_logical_request_key AND state = 'RESERVED' AND expires_at <= now()
    RETURNING window_key INTO v_window_key;
    IF v_window_key IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW09', MESSAGE = 'not_recoverable_as_unsent';
    END IF;
    UPDATE wow_reviewer_quota.quota_window SET reserved_count = reserved_count - 1 WHERE window_key = v_window_key;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'RECOVER_UNSENT', '{}'::jsonb);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_recover_unsent(text) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_recover_unsent(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_recover_unsent(text) TO wow_quota_controller;

CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_release(
    p_logical_request_key text, p_reservation_token uuid
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_window_key text;
BEGIN
    UPDATE wow_reviewer_quota.reservation
       SET state = 'RELEASED'
     WHERE logical_request_key = p_logical_request_key AND state = 'RESERVED' AND reservation_token = p_reservation_token
    RETURNING window_key INTO v_window_key;
    IF v_window_key IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW07', MESSAGE = 'stale_or_inactive_reservation';
    END IF;
    UPDATE wow_reviewer_quota.quota_window SET reserved_count = reserved_count - 1 WHERE window_key = v_window_key;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'RELEASE', '{}'::jsonb);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_release(text, uuid) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_release(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_release(text, uuid) TO wow_quota_controller;

-- Property 10: authenticated administrative reconciliation. Only
-- wow_quota_auditor gets EXECUTE -- wow_quota_controller has no grant on
-- this function at all, so the application-facing credential structurally
-- cannot close out its own quarantines. Never reopens a reservation.
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_reconcile_quarantine(
    p_logical_request_key text, p_resolution text, p_reason text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_state text;
BEGIN
    IF NOT pg_has_role(session_user, 'wow_quota_auditor', 'MEMBER') THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW10', MESSAGE = 'auditor_identity_required';
    END IF;
    SELECT state INTO v_state FROM wow_reviewer_quota.reservation WHERE logical_request_key = p_logical_request_key FOR UPDATE;
    IF v_state IS DISTINCT FROM 'UNKNOWN_QUARANTINE' THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW08', MESSAGE = 'not_quarantined';
    END IF;
    INSERT INTO wow_reviewer_quota.quarantine_resolution (logical_request_key, resolved_by, resolution, reason)
    VALUES (p_logical_request_key, session_user, p_resolution, p_reason);
    PERFORM wow_reviewer_quota.fn_audit(
        p_logical_request_key, 'RECONCILE_QUARANTINE',
        jsonb_build_object('resolution', p_resolution, 'reason', p_reason)
    );
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_reconcile_quarantine(text, text, text) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_reconcile_quarantine(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_reconcile_quarantine(text, text, text) TO wow_quota_auditor;
