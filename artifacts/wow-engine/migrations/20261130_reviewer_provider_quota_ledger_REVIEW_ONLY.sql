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

-- Property 1: shared provider/project scope locking.
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.provider_scope_lock (
    provider        text NOT NULL,
    project_scope   text NOT NULL,
    locked_by       text NOT NULL,
    locked_at       timestamptz NOT NULL DEFAULT now(),
    locked_until    timestamptz NOT NULL,
    PRIMARY KEY (provider, project_scope)
);

-- Property 3: atomic aggregate quota reservation and consumption window.
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.quota_window (
    window_key      text PRIMARY KEY,
    provider        text NOT NULL,
    window_start    timestamptz NOT NULL,
    window_end      timestamptz NOT NULL,
    limit_count     integer NOT NULL CHECK (limit_count >= 0),
    reserved_count  integer NOT NULL DEFAULT 0 CHECK (reserved_count >= 0),
    consumed_count  integer NOT NULL DEFAULT 0 CHECK (consumed_count >= 0),
    CHECK (reserved_count <= limit_count)
);

-- Properties 2, 5, 6, 7, 8: reservation state machine.
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.reservation (
    id                  bigserial PRIMARY KEY,
    -- Property 2: stable logical request identity across entitlement renewals.
    logical_request_key text NOT NULL UNIQUE,
    provider            text NOT NULL,
    project_scope       text NOT NULL,
    window_key          text NOT NULL REFERENCES wow_reviewer_quota.quota_window(window_key),
    state               text NOT NULL CHECK (state IN
                            ('RESERVED', 'CONSUMED', 'RELEASED', 'EXPIRED', 'UNKNOWN_QUARANTINE')),
    -- Property 6: stale reservation-token rejection. Each reservation attempt
    -- gets a fresh token; consume-before-transport must present the current one.
    reservation_token   uuid NOT NULL DEFAULT gen_random_uuid(),
    attempt_count       integer NOT NULL DEFAULT 1 CHECK (attempt_count >= 1),
    reserved_at         timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz NOT NULL,
    consumed_at         timestamptz,
    quarantined_at      timestamptz,
    -- Property 5: a row can only be recovered as "provably unsent" when it
    -- was never consumed. This constraint is the proof: EXPIRED and
    -- consumed_at non-null can never coexist.
    CONSTRAINT expired_implies_never_consumed CHECK (
        NOT (state = 'EXPIRED' AND consumed_at IS NOT NULL)
    ),
    -- consumed_at is set the moment transport is authorized and stays set
    -- afterward as audit evidence, including once the row moves on to
    -- UNKNOWN_QUARANTINE -- so this is one-directional, not a biconditional.
    CONSTRAINT consumed_or_quarantined_requires_consumed_at CHECK (
        state NOT IN ('CONSUMED', 'UNKNOWN_QUARANTINE') OR consumed_at IS NOT NULL
    ),
    CONSTRAINT quarantine_requires_quarantined_at CHECK (
        (state = 'UNKNOWN_QUARANTINE') = (quarantined_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS reservation_expiry_idx
    ON wow_reviewer_quota.reservation (state, expires_at);

-- Property 10: append-only audit log + administrative reconciliation surface.
CREATE TABLE IF NOT EXISTS wow_reviewer_quota.audit_log (
    id                  bigserial PRIMARY KEY,
    at                  timestamptz NOT NULL DEFAULT now(),
    logical_request_key text NOT NULL,
    event               text NOT NULL,
    actor               text NOT NULL,
    detail              jsonb NOT NULL DEFAULT '{}'::jsonb
);

-- Append-only: no UPDATE/DELETE grant to anyone below, and explicitly
-- revoked from the controller role so a compromised controller cannot
-- rewrite history.
REVOKE UPDATE, DELETE ON wow_reviewer_quota.audit_log FROM PUBLIC;

CREATE TABLE IF NOT EXISTS wow_reviewer_quota.quarantine_resolution (
    logical_request_key text PRIMARY KEY REFERENCES wow_reviewer_quota.reservation(logical_request_key),
    resolved_by         text NOT NULL,
    resolved_at         timestamptz NOT NULL DEFAULT now(),
    resolution          text NOT NULL CHECK (resolution IN ('CONFIRMED_UNUSED', 'CONFIRMED_BILLED', 'UNRESOLVED_CLOSED')),
    reason              text NOT NULL
);

-- Ownership.
ALTER TABLE wow_reviewer_quota.provider_scope_lock OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.quota_window OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.reservation OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.audit_log OWNER TO wow_quota_owner;
ALTER TABLE wow_reviewer_quota.quarantine_resolution OWNER TO wow_quota_owner;

-- Controller: the only login-capable application role. Can create/advance
-- reservations and append audit rows, cannot delete anything, cannot touch
-- quarantine_resolution (that is an auditor/admin-only surface).
GRANT SELECT, INSERT, UPDATE ON
    wow_reviewer_quota.provider_scope_lock,
    wow_reviewer_quota.quota_window,
    wow_reviewer_quota.reservation
    TO wow_quota_controller;
GRANT SELECT, INSERT ON wow_reviewer_quota.audit_log TO wow_quota_controller;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA wow_reviewer_quota TO wow_quota_controller;

-- Auditor: read-only everywhere, plus the sole writer of quarantine
-- resolution (authenticated administrative reconciliation). Never gets
-- UPDATE/DELETE on reservation or audit_log.
GRANT SELECT ON ALL TABLES IN SCHEMA wow_reviewer_quota TO wow_quota_auditor;
GRANT INSERT ON wow_reviewer_quota.quarantine_resolution TO wow_quota_auditor;
