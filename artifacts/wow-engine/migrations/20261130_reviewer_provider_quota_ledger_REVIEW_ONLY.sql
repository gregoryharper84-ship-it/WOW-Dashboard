-- Incident #2136 (reviewer continuity) — isolated wow_reviewer_quota schema.
-- It does not patch any existing production ledger. Since Phase B1 (#2939)
-- both reviewer entrypoints meter every provider request through it via
-- .github/scripts/wow_reviewer_provider_meter.py. Hosting (owner decision,
-- 2026-11-30): the wow-engine-validation Supabase project, not the
-- production WOW datastore.
--
-- Purpose: let a future reviewer provider call be *safely metered* so a
-- crash, retry, or entitlement renewal can never cause a duplicate paid
-- call, a silent quota overrun, or an automatic retry of a request whose
-- outcome is unknown. The schema contains no network/HTTP client, only
-- ledger state.
--
-- Hardening pass 1 (2026-11-30): all state transitions moved into
-- SECURITY DEFINER functions owned by wow_quota_owner. wow_quota_controller
-- gets EXECUTE on those functions only, and no table-level UPDATE/DELETE on
-- anything. Audit `actor` is always `session_user`.
--
-- Hardening pass 2 (2026-11-30): controller may no longer create quota
-- windows (that is an entitlement-authority action, modeled here by
-- wow_quota_auditor); logical_request_key is computed inside fn_reserve
-- from raw identity fields, not accepted as a caller-chosen string;
-- entitlement identity is tracked separately from -- and deliberately
-- excluded from -- the hash that derives operation identity, because
-- property 2 requires identity to survive entitlement renewal, not change
-- with it; canonical serialization hashes each field individually to a
-- fixed 64-hex-char width before concatenating, so no delimiter choice can
-- ever be ambiguous; window validity is re-checked at consumption; only one non-terminal
-- reservation per (provider, project_scope) is allowed at a time, enforced
-- both by an explicit check (so the rejection is a clean typed error) and
-- a partial unique index (so it holds even for a caller that bypassed the
-- advisory lock); scope-lock renewal is bound to the authenticated holder,
-- the current epoch, and an unexpired lease; and a circuit breaker blocks
-- new reservations for a provider/project once unresolved
-- UNKNOWN_QUARANTINE outcomes reach a threshold, until an auditor
-- reconciles them.
--
-- Phase B0 correction (2026-11-30, #2136): every time-sensitive decision
-- (window active, reservation unexpired, lease unexpired) now reads
-- clock_timestamp() *after* every lock the call needs is held. Pass 2
-- claimed this but used now(), which is the transaction start time: it
-- does not advance while a statement waits on a lock, nor while a caller
-- keeps a transaction open, so a call that began before a deadline could
-- act after it. Real two-session lock-wait regressions cover each path.
-- Lock order is reservation row -> quota_window row everywhere (fn_reserve
-- previously took them in the opposite order to fn_begin_consumption). The
-- RESERVE audit event records the full attempt identity context so each
-- attempt is reconstructable from the append-only log alone.

-- No extension dependency: sha256() and gen_random_uuid() are core (PG 13+).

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
    -- #2136 B1 (Supabase): the deploying role there is a non-superuser with
    -- CREATEROLE, which gets ADMIN on roles it creates but not SET, so the
    -- OWNER TO wow_quota_owner statements below failed with "must be able to
    -- SET ROLE". Grant SET only -- INHERIT FALSE, so the deployer never
    -- silently holds the owner's privileges. A no-op for a superuser.
    IF NOT pg_has_role(current_user, 'wow_quota_owner', 'SET') THEN
        EXECUTE format('GRANT wow_quota_owner TO %I WITH SET TRUE, INHERIT FALSE', current_user);
    END IF;
END
$$;

GRANT USAGE ON SCHEMA wow_reviewer_quota TO wow_quota_owner, wow_quota_controller, wow_quota_auditor;
-- The owning role must hold CREATE on the schema to own objects in it
-- (a superuser deployer bypasses this check; Supabase's does not).
GRANT CREATE ON SCHEMA wow_reviewer_quota TO wow_quota_owner;

-- Create every object below AS the owning role, so it owns its tables and
-- functions from birth and issues their grants itself. A non-superuser
-- deployer (Supabase) can neither own-transfer into nor grant on objects it
-- does not own; a superuser deployer (CI) ends up with the same ownership.
SET ROLE wow_quota_owner;

-- Property 1 & 6 (lock fencing): shared provider/project scope locking.
-- This is a separate, standalone leadership/heartbeat lease -- not the
-- per-call admission mutex used inside fn_reserve (see there for why).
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
-- scoped per project so two projects on the same provider cannot drain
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
    -- logical_request_key is computed by fn_canonical_request_key from
    -- immutable operation identity (repo/PR/head/base/diff/reviewer/
    -- provider/project/model/policy/payload) -- never accepted directly
    -- from a caller, and never includes entitlement.
    logical_request_key text NOT NULL UNIQUE,
    -- current_entitlement is the renewable identity (an API
    -- key/credential generation, session token, etc.) that most recently
    -- backed this operation. It is informational/auditable, never part
    -- of logical_request_key, and never used to decide admission.
    current_entitlement text,
    provider            text NOT NULL,
    project_scope       text NOT NULL,
    window_key          text NOT NULL REFERENCES wow_reviewer_quota.quota_window(window_key),
    -- COMPLETED is the known-good terminal state after a successful
    -- transport outcome -- distinct from CONSUMED, which means "transport
    -- is authorized/in flight, outcome not yet known." Without it, a
    -- single successful call would permanently occupy this provider/
    -- project's in-flight slot (property 6), since CONSUMED is otherwise
    -- only ever followed by UNKNOWN_QUARANTINE.
    state               text NOT NULL CHECK (state IN
                            ('RESERVED', 'CONSUMED', 'COMPLETED', 'RELEASED', 'EXPIRED', 'UNKNOWN_QUARANTINE')),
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
        state NOT IN ('CONSUMED', 'COMPLETED', 'UNKNOWN_QUARANTINE') OR consumed_at IS NOT NULL
    ),
    CONSTRAINT quarantine_requires_quarantined_at CHECK (
        (state = 'UNKNOWN_QUARANTINE') = (quarantined_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS reservation_expiry_idx
    ON wow_reviewer_quota.reservation (state, expires_at);

-- Defense in depth for "one durable in-flight operation per provider/
-- project": holds even for a caller that bypassed fn_reserve's advisory
-- lock. fn_reserve itself produces the clean typed rejection via an
-- explicit check; this index is the backstop that makes the invariant
-- true regardless of code path.
CREATE UNIQUE INDEX IF NOT EXISTS reservation_single_inflight_per_scope
    ON wow_reviewer_quota.reservation (provider, project_scope)
    WHERE state IN ('RESERVED', 'CONSUMED');

-- Property 10: append-only audit log.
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

-- No direct table grants to wow_quota_controller or wow_quota_auditor
-- beyond SELECT. All mutation goes through SECURITY DEFINER functions.
GRANT SELECT ON ALL TABLES IN SCHEMA wow_reviewer_quota TO wow_quota_controller, wow_quota_auditor;

-- RLS on every ledger table (engineering contract section 8), with read-only
-- policies for the two ledger roles. The owner, under which every
-- SECURITY DEFINER mutation runs, is unaffected (RLS is not FORCEd); no
-- other role, including anon/authenticated, has any grant or policy.
ALTER TABLE wow_reviewer_quota.provider_scope_lock ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ledger_roles_read ON wow_reviewer_quota.provider_scope_lock;
CREATE POLICY ledger_roles_read ON wow_reviewer_quota.provider_scope_lock FOR SELECT TO wow_quota_controller, wow_quota_auditor USING (true);
ALTER TABLE wow_reviewer_quota.quota_window ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ledger_roles_read ON wow_reviewer_quota.quota_window;
CREATE POLICY ledger_roles_read ON wow_reviewer_quota.quota_window FOR SELECT TO wow_quota_controller, wow_quota_auditor USING (true);
ALTER TABLE wow_reviewer_quota.reservation ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ledger_roles_read ON wow_reviewer_quota.reservation;
CREATE POLICY ledger_roles_read ON wow_reviewer_quota.reservation FOR SELECT TO wow_quota_controller, wow_quota_auditor USING (true);
ALTER TABLE wow_reviewer_quota.audit_log ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ledger_roles_read ON wow_reviewer_quota.audit_log;
CREATE POLICY ledger_roles_read ON wow_reviewer_quota.audit_log FOR SELECT TO wow_quota_controller, wow_quota_auditor USING (true);
ALTER TABLE wow_reviewer_quota.quarantine_resolution ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ledger_roles_read ON wow_reviewer_quota.quarantine_resolution;
CREATE POLICY ledger_roles_read ON wow_reviewer_quota.quarantine_resolution FOR SELECT TO wow_quota_controller, wow_quota_auditor USING (true);

-- ---------------------------------------------------------------------
-- fn_audit: internal helper. Always stamps session_user as actor.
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
-- Property 7 (hardened): deterministic logical request identity.
-- Deliberately excludes entitlement -- property 2 requires this identity
-- to stay the same across an entitlement renewal, not change with it.
-- Each field is hashed individually to a fixed 64-hex-char width before
-- concatenation, so no delimiter choice can create ambiguity (unlike the
-- original concat_ws('|', ...) design, where a field containing '|'
-- could shift every subsequent field's apparent boundary).
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_canonical_request_key(
    p_repo text, p_pr text, p_head_sha text, p_base_sha text, p_diff_digest text,
    p_reviewer text, p_provider text, p_project_scope text, p_model text,
    p_policy text, p_payload_digest text
) RETURNS text
LANGUAGE plpgsql IMMUTABLE AS $$
-- #2136 B1 portability: core sha256() (PostgreSQL 11+), not pgcrypto. Supabase
-- installs pgcrypto in the `extensions` schema, so the previous
-- schema-qualified pgcrypto calls failed there on every reservation. Each
-- field is converted with convert_to(..., 'UTF8') -- the exact bytes the
-- Python mirror hashes -- never a text::bytea cast, which parses backslash
-- escapes and rejected or re-encoded any field containing a backslash.
DECLARE
    v_parts text[] := ARRAY[p_repo, p_pr, p_head_sha, p_base_sha, p_diff_digest, p_reviewer,
                            p_provider, p_project_scope, p_model, p_policy, p_payload_digest];
    v_joined text := '';
    v_part text;
BEGIN
    FOREACH v_part IN ARRAY v_parts LOOP
        v_joined := v_joined || encode(sha256(convert_to(COALESCE(v_part, ''), 'UTF8')), 'hex');
    END LOOP;
    RETURN encode(sha256(convert_to(v_joined, 'UTF8')), 'hex');
END;
$$;
-- Owned by wow_quota_owner so that fn_reserve -- itself running as
-- wow_quota_owner under SECURITY DEFINER -- can call it: a function
-- owner always has implicit EXECUTE on its own function, with no
-- separate grant needed, exactly like fn_audit/fn_circuit_open below.
-- Without this line the function remains owned by whichever role ran
-- this migration (the CI superuser), and the internal call from
-- fn_reserve fails InsufficientPrivilege even though wow_quota_controller
-- and wow_quota_auditor are explicitly granted EXECUTE further down --
-- caught live in CI, not guessed.
ALTER FUNCTION wow_reviewer_quota.fn_canonical_request_key(
    text, text, text, text, text, text, text, text, text, text, text
) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_canonical_request_key(
    text, text, text, text, text, text, text, text, text, text, text
) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_canonical_request_key(
    text, text, text, text, text, text, text, text, text, text, text
) TO wow_quota_controller, wow_quota_auditor;

-- ---------------------------------------------------------------------
-- Property 1 & 6: standalone fenced leadership lease (not used by
-- fn_reserve -- see the header comment). Renewal is bound to the
-- authenticated holder, the current epoch, and an unexpired lease: all
-- three must match, so neither a different identity nor a stale epoch
-- nor an already-expired lease can be "renewed" back to life.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_acquire_scope_lock(
    p_provider text, p_project_scope text, p_ttl_seconds integer
) RETURNS TABLE(locked boolean, epoch bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_now timestamptz;
    v_epoch bigint;
BEGIN
    -- Serialize acquirers for this scope (own advisory namespace, distinct
    -- from fn_reserve's), wait out any renewal holding the row, and only
    -- then read the clock -- no lock wait can occur after v_now is read.
    PERFORM pg_advisory_xact_lock(hashtextextended('scope_lock' || E'\x1f' || p_provider || E'\x1f' || p_project_scope, 0));
    PERFORM 1 FROM wow_reviewer_quota.provider_scope_lock
      WHERE provider = p_provider AND project_scope = p_project_scope
      FOR UPDATE;
    v_now := clock_timestamp();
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
    v_now timestamptz;
    v_updated boolean := false;
BEGIN
    -- Wait for the row first, then read the real clock: a renewal that
    -- started before expiry but waited past it must not revive the lease.
    PERFORM 1 FROM wow_reviewer_quota.provider_scope_lock
      WHERE provider = p_provider AND project_scope = p_project_scope
      FOR UPDATE;
    v_now := clock_timestamp();
    UPDATE wow_reviewer_quota.provider_scope_lock
       SET locked_until = v_now + make_interval(secs => p_ttl_seconds)
     WHERE provider = p_provider AND project_scope = p_project_scope
       AND lock_epoch = p_epoch
       AND locked_by = session_user
       AND locked_until >= v_now
    RETURNING true INTO v_updated;
    RETURN COALESCE(v_updated, false);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_renew_scope_lock(text, text, bigint, integer) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_renew_scope_lock(text, text, bigint, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_renew_scope_lock(text, text, bigint, integer) TO wow_quota_controller;

-- Property 1 (hardened): quota-window provisioning is an entitlement-
-- authority action, not something the application-facing controller
-- credential can do for itself. wow_quota_auditor stands in for that
-- authority in this isolated candidate -- the controller role has no
-- grant on this function at all.
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_ensure_quota_window(
    p_window_key text, p_provider text, p_project_scope text,
    p_window_start timestamptz, p_window_end timestamptz, p_limit_count integer
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
BEGIN
    IF NOT pg_has_role(session_user, 'wow_quota_auditor', 'MEMBER') THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW10', MESSAGE = 'auditor_identity_required';
    END IF;
    INSERT INTO wow_reviewer_quota.quota_window
        (window_key, provider, project_scope, window_start, window_end, limit_count)
    VALUES (p_window_key, p_provider, p_project_scope, p_window_start, p_window_end, p_limit_count)
    ON CONFLICT (window_key) DO NOTHING;
    PERFORM wow_reviewer_quota.fn_audit(p_window_key, 'QUOTA_WINDOW_PROVISIONED',
        jsonb_build_object('provider', p_provider, 'project_scope', p_project_scope, 'limit_count', p_limit_count));
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_ensure_quota_window(text, text, text, timestamptz, timestamptz, integer) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_ensure_quota_window(text, text, text, timestamptz, timestamptz, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_ensure_quota_window(text, text, text, timestamptz, timestamptz, integer) TO wow_quota_auditor;

-- Circuit breaker: counts UNKNOWN_QUARANTINE rows for a provider/project
-- that have no corresponding quarantine_resolution row yet -- i.e. still
-- genuinely unresolved, not merely once-quarantined. Reconciling a
-- quarantine (fn_reconcile_quarantine) is therefore what closes the
-- circuit again; there is no automatic reset.
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_circuit_open(
    p_provider text, p_project_scope text, p_threshold integer
) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
    SELECT count(*) >= p_threshold
      FROM wow_reviewer_quota.reservation r
      LEFT JOIN wow_reviewer_quota.quarantine_resolution q
        ON q.logical_request_key = r.logical_request_key
     WHERE r.provider = p_provider AND r.project_scope = p_project_scope
       AND r.state = 'UNKNOWN_QUARANTINE' AND q.logical_request_key IS NULL;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_circuit_open(text, text, integer) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_circuit_open(text, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_circuit_open(text, text, integer) TO wow_quota_controller, wow_quota_auditor;

-- ---------------------------------------------------------------------
-- Property 1, 2, 3, 6, 7, 8, 9: reservation admission.
--
-- logical_request_key is computed here, server-side, from the caller's
-- raw identity fields -- the caller cannot choose or override it
-- (property 2 hardening). entitlement is accepted and stored but never
-- enters the identity computation or any admission decision (property 3).
--
-- The clock for every window/expiry decision is clock_timestamp(), read
-- only after the advisory lock, the existing reservation row lock and the
-- quota_window row lock are all held (property 5: lock-wait boundary).
-- now() is never used for a decision: it is the transaction start time.
--
-- Scope locking (property 1) is pg_advisory_xact_lock, not the fenced
-- lease table: a short, per-call critical section that releases at
-- COMMIT/ROLLBACK, never a held lease that could lock a caller out of its
-- own next sequential call.
-- ---------------------------------------------------------------------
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

-- ---------------------------------------------------------------------
-- Property 4 & 5 (hardened): consume-before-transport, with window
-- validity re-checked using a freshly read "now" -- a reservation can
-- still show expires_at in the future while the *window* it belongs to
-- has since ended (e.g. an operator shortened the window), and that must
-- also block consumption.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_begin_consumption(
    p_logical_request_key text, p_reservation_token uuid
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_now timestamptz;
    v_window_key text;
    v_expires_at timestamptz;
    v_window record;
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
       AND reservation_token = p_reservation_token AND expires_at > v_now;
    UPDATE wow_reviewer_quota.quota_window SET consumed_count = consumed_count + 1 WHERE window_key = v_window_key;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'CONSUME_BEGIN', '{}'::jsonb);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_begin_consumption(text, uuid) TO wow_quota_controller;

-- Property 7 & 9: durable quarantine of uncertain outcomes (timeout, late
-- 402, crash). Terminal; the only way out is fn_reconcile_quarantine,
-- which is also what closes the circuit breaker back up for this scope.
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

-- Property 6: closes out a known-good outcome. This -- not an automatic
-- transition -- is what frees this provider/project's in-flight slot
-- (the partial unique index only excludes RESERVED/CONSUMED) so a
-- *different* logical operation can be admitted next. A CONSUMED row
-- with an unknown outcome must go through fn_mark_uncertain_outcome
-- instead; this function only accepts a definite success.
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_mark_completed(
    p_logical_request_key text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_updated boolean;
BEGIN
    UPDATE wow_reviewer_quota.reservation
       SET state = 'COMPLETED'
     WHERE logical_request_key = p_logical_request_key AND state = 'CONSUMED'
    RETURNING true INTO v_updated;
    IF NOT COALESCE(v_updated, false) THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW08', MESSAGE = 'not_consumed';
    END IF;
    PERFORM wow_reviewer_quota.fn_audit(p_logical_request_key, 'MARK_COMPLETED', '{}'::jsonb);
END;
$$;
ALTER FUNCTION wow_reviewer_quota.fn_mark_completed(text) OWNER TO wow_quota_owner;
REVOKE ALL ON FUNCTION wow_reviewer_quota.fn_mark_completed(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_reviewer_quota.fn_mark_completed(text) TO wow_quota_controller;

-- Property 5: recovery of provably-unsent reservations.
CREATE OR REPLACE FUNCTION wow_reviewer_quota.fn_recover_unsent(
    p_logical_request_key text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = wow_reviewer_quota, pg_temp AS $$
DECLARE
    v_window_key text;
    v_expires_at timestamptz;
BEGIN
    -- Same boundary as fn_begin_consumption, decided under the same row
    -- lock with the real clock: consumable iff expires_at > clock,
    -- recoverable iff expires_at <= clock -- never both, never neither.
    SELECT r.window_key, r.expires_at INTO v_window_key, v_expires_at
      FROM wow_reviewer_quota.reservation r
     WHERE r.logical_request_key = p_logical_request_key AND r.state = 'RESERVED'
     FOR UPDATE;
    IF NOT FOUND OR v_expires_at > clock_timestamp() THEN
        RAISE EXCEPTION USING ERRCODE = 'WOW09', MESSAGE = 'not_recoverable_as_unsent';
    END IF;
    UPDATE wow_reviewer_quota.reservation
       SET state = 'EXPIRED'
     WHERE logical_request_key = p_logical_request_key AND state = 'RESERVED';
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
-- wow_quota_auditor gets EXECUTE. Never reopens a reservation; closing
-- the resolution is also what allows fn_circuit_open to go false again.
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

RESET ROLE;
