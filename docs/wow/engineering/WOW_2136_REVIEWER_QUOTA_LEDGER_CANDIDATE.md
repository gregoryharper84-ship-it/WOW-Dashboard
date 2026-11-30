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

1. Shared provider/project scope locking — `provider_scope_lock` table, `acquire_scope_lock`.
2. Stable logical request identity across entitlement renewals — `logical_request_key` UNIQUE, reused across `reserve()` renewals.
3. Atomic aggregate quota reservation/consumption — `UPDATE ... WHERE reserved_count < limit_count` single-statement admission.
4. Consume-before-transport enforcement — `begin_consumption()` commits `CONSUMED` before any transport is permitted to occur.
5. Recovery of expired, provably-unsent reservations — `recover_unsent()`, gated by the `expired_implies_never_consumed` CHECK constraint.
6. Stale reservation-token rejection — `reservation_token` reissued on every renewal; `begin_consumption`/`release` require the current token.
7. Durable quarantine of consumed requests with uncertain outcomes — `mark_uncertain_outcome()` → `UNKNOWN_QUARANTINE`, terminal until reconciled.
8. Conservative quota accounting / duplicate prevention — a live (non-terminal) `logical_request_key` always rejects a second `reserve()`.
9. Restricted database roles, default-deny access — `wow_quota_owner` / `wow_quota_controller` / `wow_quota_auditor`, `REVOKE ALL ... FROM PUBLIC` baseline.
10. Append-only auditing + authenticated administrative reconciliation — `audit_log` (no UPDATE/DELETE grant to anyone), `reconcile_quarantine()` restricted to the auditor role, itself audited.

No code path in this module automatically retries a `CONSUMED` or
`UNKNOWN_QUARANTINE` request.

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
