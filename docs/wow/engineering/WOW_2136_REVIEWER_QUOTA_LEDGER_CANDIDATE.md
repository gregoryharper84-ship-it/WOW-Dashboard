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
| `artifacts/wow-engine/migrations/20261201_reviewer_provider_quota_usage.sql` | B2 delta: per-attempt `input_tokens`/`output_tokens`/`usage_attempt`, per-window token totals, `fn_complete_with_usage` |
| `artifacts/wow-engine/migrations/20261204_reviewer_provider_quota_outstanding_reservations.sql` | 2026-12-04 accounting fix: `reserved_count` = outstanding (`state = RESERVED`), `consumed_count` = spent, admission judges their sum; reconciles existing windows |
| `artifacts/wow-engine/v17/reviewer_provider_quota_ledger.py` | Python ledger client: reserve / consume-before-transport / quarantine / recover-unsent / reconcile |
| `artifacts/wow-engine/tests/test_reviewer_provider_quota_ledger_postgres.py` | Real ephemeral-PostgreSQL regressions (contract, concurrency, crash-recovery, expiration, late-response, authorization) |
| `.github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml` | CI lane: ephemeral `postgres:17.6`, `psycopg[binary]==3.2.10`, `pytest==8.4.2`, OIDC-backed evidence, fails the job if any mandatory test is skipped |

SHA-256 checksums are computed per-run by the CI lane above
(`Persist hashed non-secret evidence` step) and recorded in the uploaded
`wow-reviewer-quota-ledger-postgres-proof-<head-sha>-<run-id>` artifact. This
manifest does not hardcode a checksum, since the candidate is expected to
revise before independent acceptance; the authoritative checksum is always the
one hashed at the exact reviewed head.

## Properties implemented (mapped to the issue-thread spec, hardening pass 2)

1. Shared provider/project scope locking — two distinct mechanisms for two distinct problems. Per-call admission: `pg_advisory_xact_lock` inside `fn_reserve()`, a transaction-scoped critical section releasing at COMMIT/ROLLBACK. Quota-window *provisioning* is now an entitlement-authority action: `fn_ensure_quota_window()` requires `pg_has_role(session_user, 'wow_quota_auditor', 'MEMBER')` — the controller credential cannot create or size its own spending windows.
2. Stable logical request identity across entitlement renewals — `logical_request_key` is computed *inside* `fn_reserve()` from raw identity fields the caller supplies (repo/PR/head/base/diff/reviewer/provider/project/model/policy/payload); it is never accepted as a caller-chosen string.
3. Immutable operation identity vs. renewable entitlement identity — `entitlement` is a separate `reservation.current_entitlement` column, stored for audit/traceability and overwritten on renewal, but deliberately **excluded** from the identity hash. An earlier revision of this candidate included entitlement in the hash, which would have made the key change on every renewal — the opposite of property 2. Fixed; see "Design corrections" below.
4. Unambiguous canonical serialization — `fn_canonical_request_key()` hashes each field individually to a fixed 64-hex-char width (`encode(digest(field,'sha256'),'hex')`) before concatenating and hashing again, so no delimiter choice can create ambiguity (the original `concat_ws('|', ...)` design could shift field boundaries if any field contained `|`).
5. Quota-window validity enforced at both reservation and consumption — `fn_reserve()` checks `[window_start, window_end)` using `clock_timestamp()` read only after every lock it needs is held (see Phase B0 corrections); `fn_begin_consumption()` independently re-checks the window, catching the case where the window ended while the reservation's own `expires_at` was still in the future.
6. One durable in-flight operation per provider/project, across PRs/entrypoints — a partial unique index (`reservation (provider, project_scope) WHERE state IN ('RESERVED','CONSUMED')`) plus an explicit same-transaction check inside `fn_reserve()`. A new `COMPLETED` terminal state (distinct from `CONSUMED`) is what frees the slot after a known-good outcome — without it, a single successful call would permanently occupy the scope, since `CONSUMED` otherwise only ever advances to `UNKNOWN_QUARANTINE`.
7. Lease renewal bound to authenticated holder, current epoch, and unexpired lease — `fn_renew_scope_lock()` now requires `locked_by = session_user AND lock_epoch = $epoch AND locked_until >= clock_timestamp()` (read after the row lock is held), all three, not epoch alone.
8. Immutable reservation-attempt history — the reservation row is mutated in place on renewal (by design, so `get()` always reflects current state), but `fn_audit()` records every `RESERVE` attempt's full context (token, attempt_count, window, reserved_at, expires_at, every identity field that feeds the key — repo, PR, head/base SHA, diff digest, reviewer, provider, project, model, policy, payload digest — and the entitlement) to the append-only `audit_log`, so the complete attempt history is always reconstructable even though the row itself isn't.
9. Durable circuit breaking for HTTP 402 and ambiguous outcomes — `fn_circuit_open()` counts `UNKNOWN_QUARANTINE` rows for a provider/project with no corresponding `quarantine_resolution` row; at or above a caller-supplied threshold, `fn_reserve()` rejects with `CircuitOpenError`. The only way to close it is `fn_reconcile_quarantine()` — there is no automatic reset.
10. Restricted database roles, default-deny access — `wow_quota_owner` / `wow_quota_controller` / `wow_quota_auditor`; controller and auditor hold no UPDATE/DELETE grant on any table, and controller now additionally has no grant at all on quota-window provisioning or quarantine reconciliation.
11. Append-only auditing + authenticated administrative reconciliation — `fn_audit()` always stamps `session_user`, never a caller-supplied string.

No code path in this module automatically retries a `CONSUMED`, `UNKNOWN_QUARANTINE`, or circuit-open request.

## Phase B0 corrections (2026-11-30, #2136)

Each was first reproduced as a failing regression against real PostgreSQL, then fixed:

- **Clock/fencing race**: every time-sensitive decision used `now()`, which is the transaction start time. It does not advance while a statement waits on a lock, nor while a caller keeps a transaction open, so a call that began before a deadline could act after it: admit into an ended window (`fn_reserve`), consume an expired reservation or an ended window (`fn_begin_consumption`), revive an expired lease (`fn_renew_scope_lock`), or grant a lease that was already expired (`fn_acquire_scope_lock`). All now lock first and read `clock_timestamp()` only after every lock is held. `fn_recover_unsent` uses the same rule, so "consumable" and "recoverable as unsent" are exact complements under one row lock. Regressions cover both a caller-held open transaction and a real second session holding the advisory lock, the reservation row, the window row, or the lease row past the deadline (the blocked wait is confirmed via `pg_stat_activity` before release).
- **Lock order**: `fn_reserve` took the `quota_window` row before the reservation row, the opposite of `fn_begin_consumption`/`fn_release`/`fn_recover_unsent`. It now uses reservation → window like every other function.
- **Incomplete audit context**: `RESERVE` did not record the identity fields behind the one-way key hash. It now does, and a regression recomputes the key from the audit row alone.
- **Client contract**: `State` omitted `COMPLETED`; `get()` left its read transaction open (which also froze `now()` for the next call on that connection); `acquire_scope_lock`/`renew_scope_lock`/`circuit_open` left the connection in an aborted transaction on any server error. All fixed with regressions.

## Phase B1 (2026-11-30, #2136): shared provider meter

- `.github/scripts/wow_reviewer_provider_meter.py` meters every provider request from both reviewer entrypoints (`wow_simple_security_review.py`, `wow_v28_gemini_qa_bridge.py`) inside their single shared HTTP function, consume-before-transport. Scopes are `<reviewer>:catalog` and `<reviewer>:inference`, each with its own auditor-provisioned window. No ledger DSN, no active window, or any ledger refusal is a typed `PROVIDER_QUOTA_*` availability failure before any byte is sent (both providers refused → existing owner-review path).
- Portability fix: identity hashing now uses core `sha256(convert_to(..., 'UTF8'))` instead of pgcrypto `public.digest(text::bytea)`. On Supabase (pgcrypto in `extensions`) every reservation failed, and any backslash in an identity field raised `invalid input syntax for type bytea`. The CI lane now installs pgcrypto in `extensions` like Supabase.
- Deployability fix: as merged, the migration only applied as a superuser. Supabase's deployer is a non-superuser `CREATEROLE` role, so it failed at the first `OWNER TO wow_quota_owner` ("must be able to SET ROLE"), then on schema `CREATE` and on grants for objects it no longer owned. The migration now grants the deployer `SET` (never `INHERIT`) on the owner role, gives the owner `CREATE` on its schema, and creates every object as the owner. The CI lane now applies it as a non-superuser `CREATEROLE` deployer, exactly as on Supabase.

## Phase B2 (2026-12-01, #2136): bounded output and actual token usage

- **Bounded output:** the shared meter refuses any inference request without an explicit output cap (Anthropic `max_tokens`, Gemini `generationConfig.maxOutputTokens`) of 1..`OUTPUT_TOKEN_CEILING` (16384), before admission. `WOW_REVIEWER_MAX_OUTPUT_TOKENS` can only lower the ceiling; a malformed value refuses everything. Both Gemini paths now send `maxOutputTokens=16384` (Claude already sent 6144); truncation still fails closed because `finishReason` must be `STOP`.
- **Actual usage:** `migrations/20261201_reviewer_provider_quota_usage.sql` adds per-row `input_tokens`/`output_tokens`/`usage_attempt` and per-window `input_tokens_used`/`output_tokens_used`. `fn_complete_with_usage` records the provider-reported counts atomically with `CONSUMED → COMPLETED` (write-once per attempt, non-negative, `WOW13 usage_invalid` otherwise). Gemini thinking tokens count as output; Anthropic cache tokens count as input. Missing or malformed usage is never invented: the call completes with usage NULL and logs `PROVIDER_USAGE_UNREPORTED`.
- Catalog calls carry no usage; their budget is the separate `<reviewer>:catalog` call-count window (B1).

## GitHub read allowance (2026-12-01, #2136)

- Reviewer GitHub reads (PR, files, diff) use a read-only QA App installation token (contents, pull requests and checks: read) minted per run (#2956), so they no longer share the repository `GITHUB_TOKEN` hourly allowance. Check publication is unchanged and still uses the separate checks-only QA App token.

## Phase B4 (2026-12-01, #2136): Gemini reviewer attestation canary

- Gemini (`gemini-3.5-flash`, free tier) publishes the semantic verdict through the security review: a PASS was published on #2960, a REJECT is sticky per SHA, and findings are logged (#2961). The dedicated Reviewer App installation and Gemini credential pass the zero-inference preflight.
- B4 runs the QA bridge path (review → Reviewer App attestation → verify) once, as an owner-allowlisted exact-head canary. Global activation (`WOW_QA_INDEPENDENT_REVIEW_ACTIVE`) stays off until the canary passes, the evaluation is complete, and repeated same-SHA inference is bounded.

Timestamps that only *record* an event (`audit_log.at`, column defaults, `quarantined_at`) still use `now()`; none of them drives a decision.

## Design corrections (2026-11-30, hardening pass 2)

Each of these was caught by actually running the code against ephemeral Postgres in CI, not by inspection, before being fixed:

- **Entitlement-in-identity bug**: the hardening-pass-1 `fn_canonical_request_key` took an `entitlement` parameter and hashed it into the key. That directly contradicts property 2 (identity must survive entitlement renewal) — fixed by removing entitlement from the hash entirely and tracking it as a separate, non-identity column.
- **CONSUMED-is-a-dead-end bug**: the hardening-pass-1 design treated `CONSUMED` as occupying the per-scope in-flight slot with no way back out except quarantine. A single successful (non-ambiguous) call would therefore permanently lock that provider/project. Fixed by adding an explicit `COMPLETED` terminal state and `fn_mark_completed()`.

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
# Apply all three, in filename order. Every one is required: applying only the
# first (or the first two) leaves the ledger's counters and admission gate at
# their previous definitions. The 20261204 file is the one that makes
# reserved_count mean "outstanding", consumed_count mean "spent", and admits a
# call only while reserved_count + consumed_count is under limit_count. It also
# reconciles existing windows to the reservations they actually hold.
psql "$DSN" -v ON_ERROR_STOP=1 -f artifacts/wow-engine/migrations/20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql
psql "$DSN" -v ON_ERROR_STOP=1 -f artifacts/wow-engine/migrations/20261201_reviewer_provider_quota_usage.sql
psql "$DSN" -v ON_ERROR_STOP=1 -f artifacts/wow-engine/migrations/20261204_reviewer_provider_quota_outstanding_reservations.sql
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
