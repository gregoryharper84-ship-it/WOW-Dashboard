# #1739 / #2136 — End-to-end stale writer fencing (protected candidate)

**Status: source candidate only; NOT released or production verified.**

## Root cause and immutable safety invariants

GitHub Actions concurrency is only a scheduler. The #1138 issue-comment hold
ledger is telemetry, not a transactional lease. An external provider or manual
session with GitHub write credentials can bypass either. The V17 Supabase
validation database currently has an atomic per-incident lease, but not verified
fleet-wide write fencing; incident_id uniqueness is not lease_group exclusion.

Keep custom_gpt_identity=WOW_BETTING_ENGINE,
runtime_generation=V17_ACTIVE, terminal_authority=V17_TERMINAL_REDUCER,
can_execute=false, DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true.
No betting orders, probability semantics, self-approval, or reduced protection.

## Minimal integration of existing control plane

1. **One authority:** review and apply the companion SQL to the designated
   production lease database only after credential/project identity attestation.
   Do not create a second queue. The existing lease epoch stays monotonic.
2. **One narrow writer:** the authenticated Engineering App gateway holds
   GitHub mutation permission; Cursor, Claude, OpenAI, Copilot, Gemini, Flint,
   manual sessions and Render workers receive read-only access or produce
   source artifacts for it. Remove other protected source-write credentials and
   inventory direct token/branch/PR routes. Credential restriction is a hard
   deployment prerequisite; calling a Python gate() preflight is NOT enough.
3. **Atomic reservation:** the gateway binds incident, group, owner, epoch,
   operation, request UUID, epoch-qualified branch, exact SHA and payload digest
   via wow_engineering_begin_writer_mutation. It must not send a GitHub POST
   until the result is STARTED. An existing PENDING means reconcile-only,
   never resend. CONFIRMED means readback-only.
4. **Do not release while in flight:** DB trigger prevents relinquishing or
   reassigning a lease with a PENDING external mutation. GitHub API and DB are
   not a distributed transaction; if GitHub returns an ambiguous timeout,
   preserve PENDING and recover by exact authoritative GitHub readback.
5. **Separate read probes:** terminal-run verification remains read-only and
   never takes the mutation lease. The #1138 ledger remains a projection of
   canonical state, not a second control authority.
6. **Bounded recovery:** unmatched pending intents need durable owned re-entry
   and authenticated negative proof plus explicit governed resolution; never
   automatically clear an unknown in-flight request to escape a blocker.

## Independent acceptance matrix

- Same incident: two simultaneous claims; a paused stale Cursor writer versus
  a new Claude epoch; late finalizer after renewed ownership.
- Same GLOBAL group: different incidents cannot write simultaneously;
  truly disjoint P0_* domains may write independently.
- A provider still carrying a raw GitHub token must be unable to mutate the
  protected branch/PR. Test platform permissions, not merely internal mocks.
- CREATE_BRANCH, PUSH_REF, CREATE_PR and REPAIR_REF: immutable identity,
  exact head/body/PR readback, one accepted effect; repeat same UUID is
  idempotent. Worker PRs may be non-draft only for fenced CREATE_PR.
- GitHub success + lost ACK, delayed POST, branch-head drift, DB outage,
  cancelled runner and payload mismatch; no stale mutation or dropped incident.
- Existing legacy claim/renew/release RPCs must respect pending transaction
  fence, group conflicts and owner/epoch; no alternate RPC bypass.
- Genuine independent CODEOWNER/security + QA + Release exact-head approval,
  reviewed migration, protected merge, production endpoint and worker SHA,
  job/reconciliation receipts, SIRT negative production canary.

## Evidence and classification

engineering_fenced_writer.py is a token-isolated runner library, not a
provider-exposed proxy. Its unit tests are **offline**; they cannot prove
GitHub Apps permission restrictions, Supabase concurrency, or live outcome.
The SQL is deliberately REVIEW_ONLY and must not run against production
without independent review. Source PR is PR_CREATED, never FIXED_AND_VERIFIED
until deployment and adversarial acceptance are recorded.

## 2026-10-28 close-and-drain correction

The staged migration now persists immutable `(incident_id,epoch,owner,group)`
closure records. The existing CLI accepts `--operation CLOSE_EPOCH --receipt
<canonical receipt>` only in its existing protected worker context. It closes
admission without writing GitHub or releasing the lease. `DRAINING` exits
nonzero and preserves pending-intent reconciliation; only exact `DRAINED`
permits proceeding to the separately authenticated legacy release. New intent
IDs are rejected after closure, including after renewal; pending/confirmed IDs
are readback-only. Legacy release/takeover requires closure, no pending writes,
and an increased epoch on the next HELD ownership. Lease deletion and closure
mutation are denied. Nullable SQL authorization uses explicit fail-closed tests.

Read-only inspection of `iczfhsmjrrafhvcpmqhr` confirmed the legacy table
columns and claim/release/renew function definitions. It also showed existing
`service_role` DELETE/TRUNCATE/TRIGGER/REFERENCES privileges on the lease
table. The candidate explicitly revokes those privileges on all protocol
tables and UPDATE on closure records, including inherited default grants.
The candidate revokes direct DML on those protocol tables, leaving
service_role with SELECT on them and EXECUTE on the fenced RPCs. This is still
not an RPC-only security boundary: direct RPC calls remain privileged, so
keeping that credential out of providers and all untrusted code is a mandatory
cutover requirement. Database administrators remain privileged; these triggers
do not claim to constrain the table owner.

### Exact remaining activation work

| Existing route | Observed source path | Required cutover evidence |
|---|---|---|
| Owner-source adoption | `engineering_authorized_adoption.py::integrate` uses canonical lease and fenced `PUSH_REF`/`CREATE_PR` gateway | Attested protected workflow environment and live exact-head adoption evidence |
| Provider launch/recovery | `wow-v17-engineering-provider-dispatcher.yml`, `engineering_remote_fallback.py` | Provider artifacts/read-only access; revoke direct repository mutation permission, prove stale run is denied |
| Cursor finalization | `engineering_remote_writer_release.py`, source #2198/App #2217 | Close canonical epoch, drain/reconcile, authenticate provider terminal evidence, then release and project ledger state |
| Protected release | Existing QA/Release/merge and Render workflows | Genuine distinct-actor review, fresh exact-head checks/approval, deployed web+worker SHA and negative production canary |

The current increment switches owner-source adoption's GitHub push/PR mutations
to the canonical lease and fenced gateway, and switches ChatGPT/Claude worker
push and PR steps to the same durable fenced mutation intents. New worker
branches are epoch-qualified (`wow-engineering/fenced-<incident>-<epoch>-...`).
Bound repairs use `REPAIR_REF`, bound to the exact existing Engineering App PR,
expected old head SHA and matching `Incident:` marker. The worker CLI performs
one bounded same-owner reconcile retry for ambiguous GitHub responses or lost
confirmation; PENDING stays readback-only and a missing proof fails closed.
After a runner crash, an expired lease with no PENDING intent is reclaimable:
the claim RPC tombstones the dead epoch and takes over in one transaction.
Explicit governed resolution of unmatched PENDING intents is still required and
is not automatic. Do not apply
SQL alone: legacy releases would now deliberately fail until their worker
closes the canonical epoch. Preserve the Cursor hold until the complete
attested cutover.

### Remaining worker gateway and isolation gaps

- Provider launch/recovery and Cursor finalization are not cut over yet.
  Keep their direct write credentials revoked and preserve the Cursor hold
  until the complete attested cutover is complete.
- `service_role` can still call the fenced RPCs directly. Keep that
  credential out of providers, worker agents and all untrusted code.
- **Claude worker: isolated.** It runs as three jobs on three machines:
  `admit` (trusted: selection and lease claim), `multi-agent-engineering`
  (agents and the code they write) and `deliver` (trusted: push, PR, release).
  The agent job references no Supabase or App secret and has a read-only GitHub
  token. It hands over one commit as a git bundle.
  `engineering_trusted_delivery.py` accepts it only with the exact SHA, parent,
  author and message, and refuses workflow, agent-instruction, ownership and
  git-control paths, symlinks and nested repositories. Nothing from the bundle
  is checked out or run. The lease is not renewed while agents run. If that
  lease expires with no PENDING write, a later claim may tombstone the dead
  epoch and take over. `resume` still moves the same run to the next epoch
  before the push when no other writer has claimed it. It never reclaims an
  epoch that was closed, released or taken over.
- What the agent job can still do: read its own model credentials, choose what
  its review and QA answers say, and write Actions caches and artifacts. So its
  answers are claims, not evidence (CI, QA and Release review the PR), and the
  trusted jobs restore no cache. Other trusted workflows that restore a pip
  cache on `main` were not reviewed for this.
- **ChatGPT worker: isolated.** It uses the same three jobs as Claude:
  `admit`, `multi-agent-engineering`, and `deliver`. The agent job holds only
  model credentials. Delivery imports one commit bundle as data, runs the
  fenced mutation CLI with `python -I` and `--repo-dir`, and never checks out
  the candidate head in the privileged process.
- Readers of worker run evidence (dispatcher, worker admission, delivery ledger)
  accept both the three-job and the older one-job runs.
- The migration must be live before a worker runs this code: release calls
  `wow_engineering_close_writer_epoch`, which production does not have yet
  (read-only SQL, 2026-12-27). Apply the migration and merge in one window
  with no worker in flight.
- A store failure after the claim commit can leave a HELD lease. Recovery
  requires exact-identity close and release, or lease expiry.
- If the agent job dies, the Claude delivery job still runs and releases the
  lease. If the delivery job itself dies, every later claim runs
  `recover_orphans`. It confirms a dead run's PENDING intent only from exact
  GitHub readback (ref SHA, and PR identity plus body digest), under the
  original identity. It never resends or clears a write. An intent without
  that proof, such as a crash between the reservation and the GitHub call,
  stays PENDING and blocks its whole lease group. Resolving it needs an
  explicit governed procedure, which does not exist yet.
- Native multi-connection PostgreSQL tests need an isolated nonproduction
  DSN and attestation. Without them, those tests are skipped and are not
  concurrency evidence.

### Verification boundaries

- Existing offline gateway/CLI regressions include exact close identity,
  malformed responses, no GitHub mutation during close, and denied closure.
- Worker `PUSH_REF`, `CREATE_PR` and `REPAIR_REF` offline regressions cover a
  crash after durable begin, an ambiguous GitHub response with bounded
  same-owner retry, a lost confirmation, invalid repair provenance, payload
  mismatch, and deterministic retry identity. They prove no blind duplicate
  write, not live GitHub/Supabase behavior or recovery by a different run or
  owner.
- `test_v17_writer_epoch_postgres.py` executes the migration in the existing
  ephemeral local PostgreSQL proof job. It tests real two-connection ordering,
  pending recovery, expired ownership, epoch reuse, NULL inputs, role grants,
  deletion and closure immutability. Normal suites skip it without the explicit
  isolated DSN; a skipped test is never concurrency evidence.
- Local PostgreSQL WASM execution can validate SQL syntax and sequential
  behavior, but cannot certify native multi-connection races or live grants.
- Fresh assistant review is advisory code review, not signed Security,
  CODEOWNER, QA App or Release App approval. No existing approval transfers.
