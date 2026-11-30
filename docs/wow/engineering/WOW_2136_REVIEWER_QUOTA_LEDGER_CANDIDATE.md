# Incident #2136 — reviewer provider quota/reservation ledger: candidate manifest

Status: isolated, review-required candidate. **Not wired into the live reviewer
dispatcher.** It is a new capability, not a patch to any existing production
ledger, and it does not duplicate or supersede merged PR #2933 (which recovers
a different reservation entirely: a GitHub QA App *check* reservation, not a
provider-call quota window).

## Why this exists

Issue #2136's comment thread (`7279550578`, `7279686498`, `7279953124`)
describes an offline reference implementation (`wow-reviewer-pg-recovery.zip`,
SHA256 `c025481b...0760caa`) generated in a prior ChatGPT session. That archive
was never committed to this repository and could not be located in the repo,
in any issue attachment, or via GitHub code search — confirmed independently
on 2026-11-30. Per owner instruction, this candidate is a **new,
specification-derived implementation**, not a reconstruction, and makes no
checksum-equivalence claim to that archive.

Separately, `docs/wow/engineering/WOW_REVIEWER_INCIDENT_2136_SIMPLIFICATION.md`
documents the actual current blocker on #2136 as a missing independent
semantic-reviewer *provider verdict* (`HOLD: HTTP_404`), not a missing quota
ledger. This candidate does not claim to fix that. Its purpose, per explicit
owner authorization, is narrower: make it *safe* for a future paid-provider
call to exist at all — by enforcing zero-spend-by-default, exactly-once
consumption, and no automatic retry of an ambiguous outcome — so that turning
on a provider route later cannot itself become a source of duplicate billing,
quota overrun, or silent double-spend. It issues no network calls and cannot,
by itself, enable paid inference.

## Source identity

| File | Role |
| --- | --- |
| `artifacts/wow-engine/migrations/20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql` | Schema: default-deny schema, 3 roles (owner/controller/auditor), reservation state machine, append-only audit |
| `artifacts/wow-engine/v17/reviewer_provider_quota_ledger.py` | Python ledger client: reserve / consume-before-transport / quarantine / recover-unsent / reconcile |
| `artifacts/wow-engine/tests/test_reviewer_provider_quota_ledger_postgres.py` | Real ephemeral-PostgreSQL regressions (contract, concurrency, crash-recovery, expiration, late-response, authorization) |
| `.github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml` | CI lane: ephemeral `postgres:17.6`, `psycopg[binary]==3.2.10`, `pytest==8.4.2`, OIDC-backed evidence, fails the job if any mandatory test is skipped |

SHA-256 checksums are computed per-run by the CI lane above
(`Persist hashed non-secret evidence` step) and recorded in the uploaded
`wow-reviewer-quota-ledger-postgres-proof-<head-sha>-<run-id>` artifact. This
manifest does not hardcode a checksum, since the candidate is expected to
revise before independent acceptance; the authoritative checksum is always the
one hashed at the exact reviewed head.

## Properties implemented (mapped to the issue-thread spec)

1. Shared provider/project scope locking — `pg_advisory_xact_lock` inside `fn_reserve()`, keyed on `(provider, project_scope)`. A transaction-scoped critical section, not a held lease: it serializes concurrent admission for the same scope and releases itself at COMMIT/ROLLBACK, so it cannot lock a caller out of its own next sequential call the way a TTL'd lease would. (An earlier revision of this candidate used a TTL'd lease here and it was wrong — see "Design correction" below.)
2. Stable logical request identity across entitlement renewals — `logical_request_key` UNIQUE; `fn_canonical_request_key()` derives it as a SHA-256 digest of repo/PR/head/base/diff/reviewer/provider/project/model/policy/entitlement/payload, so the identity is computed, not trusted from caller input.
3. Atomic aggregate quota reservation/consumption — `UPDATE ... WHERE reserved_count < limit_count` inside `fn_reserve()`, in the same transaction as duplicate-key detection, with `ON CONFLICT`/`unique_violation` handling so two truly simultaneous inserts for a brand-new key resolve deterministically.
4. Consume-before-transport enforcement — `fn_begin_consumption()` commits `CONSUMED` before any transport is permitted to occur.
5. Recovery of expired, provably-unsent reservations — `fn_recover_unsent()`, gated by the `expired_implies_never_consumed` CHECK constraint.
6. Stale reservation-token rejection — `reservation_token` reissued on every renewal; `fn_begin_consumption`/`fn_release` require the current token. Separately, `fn_acquire_scope_lock`/`fn_renew_scope_lock` + `provider_scope_lock.lock_epoch` provide a fenced, heartbeat-renewable leadership lease as a standalone primitive (e.g. "one active dispatcher per provider/project") — `fn_reserve` does not use it; it is a different problem from per-call admission locking.
7. Durable quarantine of consumed requests with uncertain outcomes — `fn_mark_uncertain_outcome()` → `UNKNOWN_QUARANTINE`, terminal until reconciled; covers both timeout and late-402 cases.
8. Conservative quota accounting / duplicate prevention — a live (non-terminal) `logical_request_key` always rejects a second `reserve()`; quota windows validate `[window_start, window_end)` and are scoped per `project_scope`, not just `provider`, for cross-project isolation.
9. Restricted database roles, default-deny access — `wow_quota_owner` (schema/function owner) / `wow_quota_controller` / `wow_quota_auditor`. Controller and auditor hold **no UPDATE/DELETE grant on any table** — all mutation goes through `SECURITY DEFINER` functions, so a raw-SQL bypass attempt fails server-side (`InsufficientPrivilege`) regardless of what the calling code does.
10. Append-only auditing + authenticated administrative reconciliation — `fn_audit()` always stamps `session_user` (the real authenticated login), never a caller-supplied string; `fn_reconcile_quarantine()` checks `pg_has_role(session_user, 'wow_quota_auditor', 'MEMBER')` itself and is granted EXECUTE only to the auditor role.

No code path in this module automatically retries a `CONSUMED` or
`UNKNOWN_QUARANTINE` request.

## Design correction (2026-11-30, hardening pass)

The first revision of this candidate modeled property 1 as a TTL'd lease
row acquired fresh on every `reserve()` call. That was wrong: the same
caller's very next sequential reservation would find its own still-live
lease and be rejected as if a different holder held it. Property 1's actual
requirement is a short critical section around admission, not a holder
lease — fixed by using `pg_advisory_xact_lock`, which exists only for the
duration of the transaction. The lease/fencing table is retained as a
separate, independently useful primitive (property 6's fencing/heartbeat
requirement) but is no longer called from `fn_reserve`.

## Test instructions

Requires an ephemeral, non-production PostgreSQL 17.x with the schema above
applied, and `WOW_REVIEWER_QUOTA_TEST_DSN` pointing at it:

```bash
python -m pip install 'psycopg[binary]==3.2.10' 'pytest==8.4.2'
psql "$DSN" -f artifacts/wow-engine/migrations/20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql
WOW_REVIEWER_QUOTA_TEST_DSN="$DSN" python -m pytest -q \
  artifacts/wow-engine/tests/test_reviewer_provider_quota_ledger_postgres.py
```

Without `WOW_REVIEWER_QUOTA_TEST_DSN` set, every test in that file is skipped
with an explicit reason — this sandbox has no local Postgres/Docker, so that
is the honest local result. The CI lane
(`.github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml`) sets the
DSN against an ephemeral `postgres:17.6` service and explicitly fails the job
if any test is skipped there, so "zero skipped" is only ever claimed from that
CI run, never from local execution.

## Dependencies

`psycopg[binary]==3.2.10`, `pytest==8.4.2` — pinned to match the existing
`wow-v17-release-fence-postgres-proof.yml` lane's versions for consistency.

## Owner / incident / acceptance criteria

- Owner: `gregoryharper84-ship-it`.
- Incident: #2136.
- Acceptance criteria before any integration into the live reviewer path:
  1. This CI lane green with zero skipped tests at the exact PR head.
  2. Independent SIRT/governed review of the schema and role boundaries (issue #2136 explicitly requires this before any live use).
  3. A separate, explicitly reviewed change proposing how/whether this ledger is actually invoked by the reviewer dispatcher — out of scope here. This candidate is schema + library only.
- Not authorized by this manifest: any change to `can_execute=false`, any wiring into `.github/scripts/wow_v28_reviewer_app_preflight.py` or any governance dispatcher, or any paid provider call.
