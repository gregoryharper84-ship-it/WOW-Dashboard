# Incident #2136 — reviewer provider quota/reservation ledger: candidate manifest

Status: isolated, review-required candidate. **Not wired into the live reviewer
dispatcher**, but its P0–P4 ledger probes now run in the CI lane around the
2026-12-04 apply path (see "CI apply path and ledger probes" below). It is a
new capability, not a patch to any existing production ledger, and it does not
duplicate or supersede merged PR #2933 (which recovers a different reservation
entirely: a GitHub QA App *check* reservation, not a provider-call quota
window).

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
| `.github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml` | CI lane: ephemeral `postgres:17.6`, `psycopg[binary]==3.2.10`, `pytest==8.4.2`, checksummed (not signed) evidence, fails the job if any mandatory test is skipped or any probe recorded no evidence |
| `.github/scripts/wow_reviewer_quota_probes/01-probe-scaffold.sql` … `11-p4-capacity.sql` | The 11 ledger probes: `pre` measures the pre-fix state (P0/P1), `post` attests the backfill (P2a/P2b/P3/P4); each asserts by raising, never by printing a soft warning |
| `.github/scripts/wow_reviewer_quota_probes/run-probes.sh` | Probe runner: the `pre`/`post` step order in one reviewed file; refuses any `PGDATABASE` other than `wow_reviewer_quota_test` and requires `WOW_REVIEWER_QUOTA_PROBE_RUN` plus the deployer/auditor/controller DSNs |

SHA-256 checksums are computed per-run by the CI lane above
(`Persist hashed non-secret evidence` step) and recorded in the uploaded
`wow-reviewer-quota-ledger-postgres-proof-<head-sha>-<run-id>` artifact. This
manifest does not hardcode a checksum, since the candidate is expected to
revise before independent acceptance; the authoritative checksum is always the
one hashed at the exact reviewed head.

## CI apply path and ledger probes (2026-12-04)

The lane no longer applies the candidate in one pass and only then tests it.
It wraps the `20261204` accounting fix in probes, so the same run at the exact
reviewed head measures both sides of the repair on `postgres:17.6`:

1. checkout the exact PR head SHA, then assert it and record
   `release-evidence/source-identity.txt`;
2. install the pinned `psycopg[binary]==3.2.10` / `pytest==8.4.2`;
3. prepare the ephemeral deployer (`extensions` schema + pgcrypto, non-superuser
   `wow_ci_deployer` with `CREATEROLE`);
4. apply `20261130` and `20261201` **only**, as that deployer — the fix is not
   applied yet;
5. `ALTER ROLE wow_quota_auditor/wow_quota_controller … LOGIN`, so the probes
   and the regressions run under real authenticated, non-superuser sessions;
6. `run-probes.sh pre` — P0/P1;
7. apply `20261204` as the deployer;
8. `run-probes.sh post` — P2a/P2b/P3/P4;
9. the three PostgreSQL regression suites (unchanged);
10. the unchanged skip gate;
11. the probe evidence gate (new);
12. `source-hashes.txt` / `evidence-hashes.txt`, then the 30-day artifact
    upload (`if: always()`).

`run-probes.sh` runs the two phases in the same order on purpose: the probe
scaffold, its grants and the fixture must exist while the old accounting is
installed, and P1 must snapshot that state before anything touches the
counters.

| Probe | Session | Asserts |
| --- | --- | --- |
| `01-probe-scaffold.sql` | deployer | creates the `wow_probe.pre_20261204` scaffold; asserts by failing (no `PASS` line) |
| `02-probe-windows.sql` | auditor | creates the auditor's own probe windows; asserts by failing |
| `03-probe-grants.sql` | deployer | grants the probe-only privileges, checked as the deployer |
| `04-fixture.sql` | controller | seeds the incident fixture through the ledger's own API (four charges, one released never-sent, two consumed, one outstanding); fails on mismatch and ends `FIXTURE PASS … (3, 2)` |
| `05-p0-capacity-pre.sql` | controller | under the *old* accounting, 10 units fund exactly 10 sends, the 11th is refused with `WOW06`, counters end `(10, 10)` |
| `06-p1-snapshot.sql` | deployer | snapshots `reserved_count` against outstanding rows in one transaction (`SET LOCAL ROLE wow_quota_owner`); asserts by failing |
| `07-p1-assert.sql` | deployer | P1 asserts the old code never *under*-counts (`reserved_count` ≥ outstanding, divergence ≥ charged-and-consumed rows), which is what makes P2a attributable to the backfill; asserts by failing |
| `08-p2a-outstanding.sql` | auditor | on every window, `reserved_count` equals its outstanding `RESERVED` rows, in one statement, so a concurrent commit cannot make the two halves disagree |
| `09-p2b-consumed-untouched.sql` | auditor | `consumed_count`/`limit_count` unchanged on every quiescent window (no spend headroom was granted); windows that saw activity are excluded rather than blamed, all-excluded is `INCONCLUSIVE`, and the fixture window must be attested so the check cannot go vacuous |
| `10-p3-installed-definitions.sql` | auditor | reads back the *installed* `fn_reserve`/`fn_begin_consumption`, not just the files on `main` |
| `11-p4-capacity.sql` | controller | after the fix, 10 units still fund 10 sends, the 11th is refused with `WOW06`, counters end `(0, 10)` |

The P0 → P4 gap *is* the repair: `reserved_count` returns to 0 after each
completed cycle instead of holding the charge count, while the total admitted
stays ten. Each probe is `tee`'d to `release-evidence/probes/<name>.log`, and
the script refuses any `PGDATABASE` other than `wow_reviewer_quota_test`, so it
cannot point at the validation project or production.

The probe evidence gate runs `if: always()` after the skip gate. It fails the
job if any probe log is missing or empty, or if any of `04`–`11` recorded no
`PASS` line; `01`, `02`, `03` and `06` assert by failing, so they are checked
for evidence only. A failing probe therefore fails its own step, and the gate
fails the job again if the evidence is incomplete.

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

Requires an ephemeral, non-production PostgreSQL 17.x and the probe
environment below. This is the same order the CI lane runs, so a local replay
attests the same thing rather than a different one:

```bash
python -m pip install 'psycopg[binary]==3.2.10' 'pytest==8.4.2'

# run-probes.sh refuses any PGDATABASE other than this throwaway database.
export PGDATABASE=wow_reviewer_quota_test
# The regression suites TRUNCATE the ledger tables at setup, so their DSN must
# be allowed to (the CI lane uses the superuser for this one).
export ADMIN_DSN="postgresql://postgres:...@127.0.0.1:5432/wow_reviewer_quota_test"
export WOW_REVIEWER_QUOTA_PROBE_RUN="local-$(date +%s)"
export WOW_REVIEWER_QUOTA_DEPLOYER_DSN="postgresql://wow_ci_deployer:...@127.0.0.1:5432/wow_reviewer_quota_test"
export WOW_REVIEWER_QUOTA_AUDITOR_DSN="postgresql://wow_quota_auditor:...@127.0.0.1:5432/wow_reviewer_quota_test"
export WOW_REVIEWER_QUOTA_CONTROLLER_DSN="postgresql://wow_quota_controller:...@127.0.0.1:5432/wow_reviewer_quota_test"

# 1. Schema and B2 usage delta ONLY, as the deployer. The 20261204 fix is
#    applied below, after P0/P1 have measured the state it repairs.
psql "$WOW_REVIEWER_QUOTA_DEPLOYER_DSN" -v ON_ERROR_STOP=1 -f artifacts/wow-engine/migrations/20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql
psql "$WOW_REVIEWER_QUOTA_DEPLOYER_DSN" -v ON_ERROR_STOP=1 -f artifacts/wow-engine/migrations/20261201_reviewer_provider_quota_usage.sql

# 2. Real LOGIN roles for the auditor/controller (as the deployer or an
#    administrator), so probes and tests never run as a superuser standing in
#    for them.
psql "$ADMIN_DSN" -v ON_ERROR_STOP=1 -c "ALTER ROLE wow_quota_auditor LOGIN PASSWORD '...';"
psql "$ADMIN_DSN" -v ON_ERROR_STOP=1 -c "ALTER ROLE wow_quota_controller LOGIN PASSWORD '...';"

# 3. Pre-fix probes (P0/P1), then the fix, then the post-fix probes
#    (P2a/P2b/P3/P4).
.github/scripts/wow_reviewer_quota_probes/run-probes.sh pre
psql "$WOW_REVIEWER_QUOTA_DEPLOYER_DSN" -v ON_ERROR_STOP=1 -f artifacts/wow-engine/migrations/20261204_reviewer_provider_quota_outstanding_reservations.sql
.github/scripts/wow_reviewer_quota_probes/run-probes.sh post

WOW_REVIEWER_QUOTA_TEST_DSN="$ADMIN_DSN" \
WOW_REVIEWER_QUOTA_AUDITOR_DSN="$WOW_REVIEWER_QUOTA_AUDITOR_DSN" \
WOW_REVIEWER_QUOTA_CONTROLLER_DSN="$WOW_REVIEWER_QUOTA_CONTROLLER_DSN" \
python -m pytest -q \
  artifacts/wow-engine/tests/test_reviewer_provider_quota_ledger_postgres.py \
  artifacts/wow-engine/tests/test_reviewer_provider_meter_postgres.py \
  artifacts/wow-engine/tests/test_reviewer_provider_quota_accounting_invariants.py
```

All three migrations are still required, and in this order: applying only the
first (or the first two) leaves the ledger's counters and admission gate at
their previous definitions, while applying `20261204` before P0/P1 would
measure the repaired state as if it were the broken one. The 20261204 file is
the one that makes `reserved_count` mean "outstanding", `consumed_count` mean
"spent", and admits a call only while `reserved_count + consumed_count` is
under `limit_count`; it also reconciles existing windows to the reservations
they actually hold.

Without `WOW_REVIEWER_QUOTA_TEST_DSN` set, every test in those suites is
skipped with an explicit reason — this sandbox has no local Postgres/Docker, so
that is the honest local result — and `run-probes.sh` refuses to run at all
without its run id and three DSNs. The CI lane
(`.github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml`) sets all
of them against an ephemeral `postgres:17.6` service, fails the job if any test
is skipped there, and uploads `release-evidence/probes/*.log` as evidence — so
"zero skipped" and "P0–P4 PASS" are only ever claimed from that CI run at the
exact reviewed head, never from local execution.

## Dependencies

`psycopg[binary]==3.2.10`, `pytest==8.4.2` — pinned to match the existing
`wow-v17-release-fence-postgres-proof.yml` lane's versions for consistency.

## Owner / incident / acceptance criteria

- Owner: `gregoryharper84-ship-it`.
- Incident: #2136.
- Acceptance criteria before any integration into the live reviewer path:
  1. This CI lane green with zero skipped tests and every probe `PASS` with
     its log uploaded at the exact PR head.
  2. Independent SIRT/governed review of the schema and role boundaries (issue #2136 explicitly requires this before any live use).
  3. A separate, explicitly reviewed change proposing how/whether this ledger is actually invoked by the reviewer dispatcher — out of scope here. This candidate is the schema, the library and the CI probes only.
- Not authorized by this manifest: any change to `can_execute=false`, any wiring into `.github/scripts/wow_v28_reviewer_app_preflight.py` or any governance dispatcher, or any paid provider call.
