# WOW V17 — Package I: Autonomous Engineering Restoration

Primary incidents: #1021 (engineering autonomy / persistent closure controller) and
#1988 (NBA props restoration lane). Offline, evidence-only control-plane work.

- `can_execute = false`
- `terminal_authority = V17_TERMINAL_REDUCER`
- No production configuration, credentials, spending, model fitting, database
  mutation, merge bypass, source writer, or protected release control was changed.
- No workflow was dispatched in production. Protected merge and deployment
  verification remain with the release authority.

## 1. Root causes found

1. **Automatic dispatch ignored the manifest RAPID P0 lane.** On a schedule or
   nightly-scan handoff, the provider dispatcher chose a provider and launched a
   worker with an empty target (`incident=AUTO`). The worker's automatic path
   only selected STANDARD P1 records. All 11 open manifest RAPID P0 records were
   excluded from that queue, so the worker reported `NO_ACTION`.
2. **STANDARD P1 was blocked by open P0 conflict keys and hold labels.** The
   live manifest queue (snapshot 2026-12-18) had 18/19 open approved records
   blocked: 2 held with `needs-owner`, every open P0 already referenced by at
   least one open PR (`Incident:` line), and STANDARD records deferred by
   `OPEN_P0_CONFLICT_KEYS`. The worker still said "empty queue" instead of
   BLOCKED_QUEUE, and the controller still launched providers.
3. **Repeated paid-provider launches against a blocked queue.** Runs
   `50176207573`, `50186115448`, and `50193834005` each dispatched an
   Anthropic worker with `lease=GLOBAL incident=AUTO` while the queue had no
   BUILD target. Child Claude runs `50176285709`, `50186198950`, and
   `50193883700` each ended in `NO_ACTION` (queue depth 18, no restoration
   target, inference skipped). This consumed runner capacity and provider
   routing attempts without producing a cycle.
4. **No queue-state distinction at the controller.** EMPTY_QUEUE, BLOCKED_QUEUE
   and unavailable execution provider were not separate typed controller
   outcomes. Provider failures could therefore cascade even when no target was
   dispatchable.
5. **Primary incident #1988 was not in the approved dispatch manifest**, so even
   a manifest-aware controller could not select it.
6. **Abandoned local writer heartbeats blocked recovery until lease expiry.**
   `assert_no_local_writer` blocked any future `lease_expires_at` even when the
   owning workflow run was already completed/cancelled, and no attempt
   accounting prevented unchanged failed/cancelled work from being re-launched.
7. **Successful PR delivery left a RUNNING heartbeat.** The worker heartbeat
   only released on failure/survival/NO_ACTION, so after a delivered PR the
   local writer lease stayed RUNNING until expiry (up to 3 hours), fencing
   authorized remote fallback and release receipts.

## 2. Chunk 1 — dispatch, admission and credit-aware provider routing

### New controller: `artifacts/wow-engine/v17/engineering_autonomous_dispatch.py`

Pure, deterministic module and CLI (`select`, `route`, `writer-state`,
`lifecycle`, `acceptance`). It never dispatches, writes GitHub, or spends.

**Queue diagnosis and single-target selection (`select_target`):**

- Reuses `engineering_dispatch_queue.build_queue` and manifest validation.
- Classifies `EMPTY_QUEUE` (no open approved records) separately from
  `BLOCKED_QUEUE` (records exist, each with typed reasons) and
  `TARGET_SELECTED`.
- Priority order: RAPID P0 before STANDARD P1, then `priority_rank`, then newest
  issue activity, then incident number. Only one target is selected.
- Typed block reasons include `AUTOMATION_HOLD_LABEL:<labels>`,
  `OPEN_P0_CONFLICT_KEYS:<keys>`, `EXISTING_PR:<numbers>` (only explicit
  `Incident:`/`Fixes:`/`Closes:`/`Resolves:` references count, including draft
  PRs as ownership claims), `WRITER_ACTIVE` (any active worker run, including
  legacy `incident=AUTO`), `AMRT_DISPATCH_NOT_READY`, `RAPID_LANE_INVALID`,
  `P0_DOMAIN_LEASE_MISSING`, `PRIOR_ATTEMPT_NO_NEW_EVIDENCE`,
  `PRIOR_ATTEMPT_UNVERIFIED`, `ATTEMPT_CAP_REACHED`, `RETRY_BACKOFF_ACTIVE`.
- **Diagnostic receipt reuse:** a completed success/failure run for the same
  incident is an attempt receipt. The same incident is not dispatched again
  until the issue gains new evidence (issue updated after the run ended).
- **Bounded retries:** at most 3 attempts per incident per 24-hour window;
  interrupted executions (`cancelled`, `timed_out`, `startup_failure`,
  `action_required`, `stale`) require a 15-minute backoff and are then
  recoverable with `RECOVERY_AFTER_INTERRUPTED_EXECUTION`. Malformed or
  incomplete run/issue timestamps fail closed for every record, including a
  fresh target with no prior run (`ISSUE_TIMESTAMP_UNVERIFIED`).
- Returns `can_execute=false`, `terminal_authority=V17_TERMINAL_REDUCER`.

**Credit-aware provider routing (`route_provider`):**

One shared policy module, `artifacts/wow-engine/v17/engineering_provider_routing.py`,
now owns the provider admission rules for both live routing and tests. It is a
pure module with a CLI (`openai`, `anthropic`, `gemini`) and never dispatches or
spends (`can_execute=false`, `V17_TERMINAL_REDUCER`). The live dispatcher shell
calls its CLI for OpenAI breaker/probe and Anthropic daily-cap/credit/re-probe
decisions; `route_provider` imports the same functions and `select_provider`.
The old duplicate shell `circuit-breaker` and `credential-restored-primary-probe`
calls and duplicated Python policy code were removed.

- OpenAI: billing/quota/auth failures are persistent breakers; only the bounded
  `OPENAI_API_KEY_MISSING` re-probe can retry primary after the 60-minute
  recheck interval with a present key. Transient rate-limit/upstream failures
  use the 120-minute cooldown. A non-provider failure holds with
  `OPENAI_NON_PROVIDER_FAILURE:<code>` even when a key is present.
- Anthropic: the shared policy applies the 2-run UTC daily cap first, then
  credit/billing/auth/rate-limit holds and the 1,440-minute bounded re-probe.
  A verified delivery refusal for a different exact incident allows one retry;
  same/missing target and unverified failures stay held. Exhausted credits never
  trigger a tight retry loop.
- Gemini: only if explicitly authorized by caller-verified enablement, spend cap
  and healthy canary/recovery evidence. Gemini routes finalize through the same
  lifecycle and validated receipt contract; because `engineering_receipts` has
  no `gemini` provider code, Gemini engineering receipts use its existing
  `automation` provider code.
- Independent fallback flag is true only when an authorized independent path is
  supplied; otherwise the result is deterministic SURVIVAL. A blocked/empty
  queue always returns NO_ACTION (provider `none`) before provider checks.
- Malformed provider status fails closed to the next authorized provider or
  SURVIVAL.

**Admission (`admit_writer`):** rejects selection-less or duplicate writers
(`DUPLICATE_WRITER_REJECTED`), validates incident/lease/epoch/expiry/authority
and provider admission (`PROVIDER_ADMITTED`), and admits exactly one source
writer.

### Provider dispatcher wiring

`.github/workflows/wow-v17-engineering-provider-dispatcher.yml` now runs
`Diagnose autonomous engineering queue and select single target` before
`Resolve provider action` on schedule, nightly-scan handoff, direct
worker-failure `workflow_run` handoffs, and manual `force_provider=auto`
without an explicit target:

- Bounded, fail-closed inventory: open issues (`limit 1000`, reject
  `>=1000`) and open PRs (`limit 1000`, reject `>=1000`) are snapshotted
  directly. Worker runs across ChatGPT/Claude/Gemini workers use bounded
  time-window pagination through the GitHub Actions workflow-runs API instead
  of one newest-first `--limit 1000` list: a 90-day run-retention horizon
  (GitHub's public-repo maximum) is read in 30-day `created` windows, each
  paginated at 100 per page and failing closed with
  `WORKER_RUN_INVENTORY_TRUNCATED` at `>=1000` results in one window. Active
  runs (`queued`, `in_progress`, `waiting`, `requested`, `pending`) are
  fetched independently of the window and horizon, so an old active writer is
  never dropped; duplicate run ids at inclusive window boundaries are merged
  with the later (fresher) state. Any unreadable, malformed, short or
  truncated page stops before provider routing.
- Passes `selection_state`, `selection_reason`, `selected_incident` and
  `selected_lease_group` to the existing route step.
- Route step turns EMPTY_QUEUE/BLOCKED_QUEUE into typed `NO_ACTION` without
  calling any provider history API or launching a worker. TARGET_SELECTED sets
  the exact `target_incident` and domain `lease_group` for the existing
  provider-aware single-worker path (which already enforces the shared
  `wow-v17-engineering-implementation-single-writer` concurrency group, remote
  writer fence and receipt validation).
- OpenAI breaker/probe and Anthropic daily-cap/credit/re-probe decisions in the
  shell now call `engineering_provider_routing.py` (`openai` / `anthropic`)
  instead of re-implementing those rules inline. The shared Anthropic result
  also says which Claude failures allow the Gemini backup; the workflow no
  longer keeps its own credit-code list. Existing route reasons, notices,
  fail-closed checks and provider identity are preserved.
- Existing provider identity, failover, Gemini provenance, survival, receipt
  validation and concurrency controls are unchanged; `queue_state` is added to
  the route receipt and step summary.
- **Direct worker-failure failover gate:** non-success completions of the
  ChatGPT, Claude and Gemini engineering workers now run the same queue
  diagnosis before failover. The route step requires the controller to select
  the same incident as the failed source worker, and (when a selected reason is
  present) requires `RECOVERY_AFTER_INTERRUPTED_EXECUTION` or
  `NEW_EVIDENCE_AFTER_PRIOR_ATTEMPT`. Receipt reuse, attempt cap, hold labels,
  PR ownership, conflict keys and 15-minute interrupted backoff therefore block
  failover with typed `NO_ACTION` (`BLOCKED_QUEUE:...`). The selection step also
  publishes `blocked_failover`: incidents blocked solely by
  `PRIOR_ATTEMPT_NO_NEW_EVIDENCE` whose latest related worker run is a verified
  `failure`. The route step lets an authenticated fallback provider take over
  that exact incident and lease identity only when the failed source run id
  matches the published entry; any hold, existing PR, attempt cap, active
  writer or stale entry stays `NO_ACTION`. Different or unverified
  targets become `NO_ACTION` with `FAILOVER_SOURCE_TARGET_NOT_SELECTED` or
  `FAILOVER_TARGET_NOT_VERIFIED`. Verified interrupted recovery and new issue
  evidence still pass through the unchanged provider identity and single-writer
  routing. Gemini verified child targets must match the controller selection.

**Inventory cost and 1000-run limit assessment (review #7828012733):** the
previous per-worker `gh run list --limit 1000` plus `length < 1000` guard
permanently hard-stopped queue diagnosis once any worker accumulated 1000
retained runs (~42 days at 24 launches/day), because the list is newest-first
and truncation exited before routing. Windowed pagination removes total
history accumulation from the stop: only volume inside one 30-day window per
worker (`>=1000` runs, ~33/day) or one active status (`>=200` runs per
worker/status) is rejected, with worker, window/status and the typed
`WORKER_RUN_INVENTORY_TRUNCATED` code. Typical cost is 2 open-inventory calls
+ 3 workers × (3 window calls + 5 active-status calls) = **26 API requests**
per step run, each usually one response page. Hard request bound is 2 + 3 ×
(3×10 + 5×2) = **122 requests**, all fail-closed. The 90-day horizon covers
public-repo Actions run retention and therefore the full 24-hour attempt
window plus prior-attempt receipt reuse.

### Manifest admission

`artifacts/wow-engine/v17/engineering_dispatch_manifest.json` admits primary
incident #1988 as P0/RAPID (`NBA_PROPS_RESTORE`, `P0_NBA_RESTORE`,
`ALL_SPORTS_PROPS` conflict ownership, AMRT-owned, change class B,
`can_execute=false`). Existing priority ordering (#1021/#2136 first) and all
prior manifest contract tests are preserved.

## 3. Chunk 2 — recovery, lifecycle finalization and unattended acceptance

### Stale reservation and abandoned execution recovery

`engineering_remote_fallback.local_heartbeat_state` (used by
`assert_no_local_writer` in remote fallback, Cursor reservation/automation and
Cursor release) now classifies local RUNNING heartbeats:

- `EXPIRED`: past `lease_expires_at` → recoverable, existing behavior preserved.
- `ABANDONED`: future expiry, but GitHub API confirms the owning
  `workflow_run_id` is `completed` with a terminal abandoned conclusion
  (`failure`, `cancelled`, `timed_out`, `startup_failure`, `action_required`,
  `stale`) → recoverable because a completed run cannot still write.
- Everything else (active run, missing run id, API failure, missing/malformed
  expiry) stays ACTIVE/fail-closed (`CONCURRENT_WRITER`).

The controller's `writer-state` CLI exposes the same diagnosis as
`RECOVERABLE_LOCAL_WRITER` / `ACTIVE_LOCAL_WRITER` / `NO_LOCAL_WRITER` /
`INVALID_LOCAL_WRITER`.

### Writer release on delivery

Both workers now release the heartbeat lease immediately after a delivered PR:

- Claude worker: `JOB_STATUS=success`, `LEAD_ACTION=REPAIR`,
  `DELIVERY=PR_READY|DRAFT_PR_GATES_FAILED` → `worker_mode=SAFE_HOLD`,
  `lease_state=RELEASED_ON_DELIVERY`, `lease_expires_at=now`.
- ChatGPT worker: `JOB_STATUS=success`, `LEAD_ACTION=REPAIR`,
  `pr_delivery.outcome=success` → same release.
- Failure release (`RELEASED_ON_FAILURE`), survival, NO_ACTION and the existing
  success-without-delivery HOLD behavior remain unchanged.

### Lifecycle reducer and durable checkpoints

`reduce_lifecycle` validates and reduces the seven stages in order:

`INCIDENT_SELECTION → ADMISSION → IMPLEMENTATION_DISPATCH →
REGRESSION_VERIFICATION → PR_CREATION → ENGINEERING_RECEIPT → WRITER_RELEASE`

- A productive cycle requires all seven stages with matching incident id, lease
  group, worker run id, head SHA and PR number; regression exit 0 with tests;
  a receipt validated by `engineering_receipts.build_receipt` with
  `disposition=PR_CREATED`, provider/incident/PR/head/test evidence; and a
  released `SAFE_HOLD` heartbeat with future-expiry check passed.
- Any NO_ACTION selection (EMPTY_QUEUE/BLOCKED_QUEUE) is `NOT_PRODUCTIVE`, never
  a productive cycle.
- The reducer emits a durable checkpoint containing completed stages and
  verified fields (including `receipt_id`). A resumed run accepts that
  checkpoint (validated as a stage prefix with matching cycle/incident) and
  continues from the next stage without repeating completed work. A completed
  checkpoint alone cannot return `PRODUCTIVE_CYCLE`: all seven stages' evidence
  is still required and revalidated, and supplied evidence must match the
  checkpoint. Invalid/tampered checkpoints fail closed as `INVALID_CHECKPOINT`.

### Two productive unattended cycles (offline acceptance)

`python artifacts/wow-engine/v17/engineering_autonomous_dispatch.py acceptance`
runs deterministic offline cycles through the existing test framework:

1. **Cycle 1 (#1988, RAPID P0):** selected with `ELIGIBLE_RAPID_P0`; OpenAI
   quota breaker (`OPENAI_API_QUOTA_EXCEEDED`, age 5,000 min) routes to
   authorized Anthropic fallback; admission, dispatch, 12-test regression,
   PR #4001, validated engineering receipt, writer release
   (`RELEASED_ON_DELIVERY`) → `PRODUCTIVE_CYCLE`.
2. **Cycle 2 (#1021, RAPID P0):** interrupted execution (`timed_out`, 20 min
   ago) recovers after backoff with `RECOVERY_AFTER_INTERRUPTED_EXECUTION`;
   OpenAI primary routes; a checkpoint is saved after dispatch
   (`IMPLEMENTATION_DISPATCH`) and reloaded from disk; regression, PR #4002,
   receipt and writer release complete from the checkpoint →
   `PRODUCTIVE_CYCLE`, `resumed_from_checkpoint=true`.
3. **NO_ACTION check:** empty queue → `NOT_PRODUCTIVE`, productive false.

Acceptance result: `status=ACCEPTED`, `productive_cycles=2/2`,
`offline=true`, `live_dispatch_executed=false`, `can_execute=false`.

## 4. Before / after dispatch behavior

Live read-only snapshot (2026-12-18, 351 open non-PR issues, 561 open PRs, 557
worker runs):

| Condition | Before | After |
| --- | --- | --- |
| Open approved queue | 18 records: 11 RAPID P0 excluded from worker AUTO; 7 STANDARD all held/conflicting → worker NO_ACTION | 19 records (adds #1988): 12 P0 + 7 STANDARD → `BLOCKED_QUEUE:AUTOMATION_HOLD_LABEL,EXISTING_PR,OPEN_P0_CONFLICT_KEYS,PRIOR_ATTEMPT_NO_NEW_EVIDENCE` |
| Blocked/empty queue | Provider dispatcher launches auto worker (`incident=AUTO`); child NO_ACTION (3 Claude launches observed 22:46, 23:46, 00:36 UTC) | Queue step classifies, route emits typed `NO_ACTION` provider `none`; zero worker/provider launches |
| New eligible P0 (fixture/real manifest) | Not selectable by auto path | Exact target + domain lease (`P0_NBA_RESTORE` etc.) passed to existing single-writer worker |
| OpenAI quota exhausted | Dispatcher routes fallback but still launches without target | Selection gate first; target preserved; route blocks durable OpenAI breaker, uses authorized Anthropic/Gemini or deterministic SURVIVAL |
| OpenAI credit exhausted + Anthropic credit exhausted | Repeated provider routing cycles | Both providers blocked by credit/backoff rules; authorized independent fallback flag only, otherwise deterministic SURVIVAL; queue stays typed NO_ACTION when no target |
| Unchanged failed/timed-out incident | Could be re-launched each schedule/failure cycle | Receipt reuse blocks same evidence; cap 3/24h; interrupted recovery requires 15-min backoff |
| Abandoned local heartbeat | Fenced until 3-hour expiry | Recoverable when owning run is GitHub-verified completed/cancelled |
| Delivered PR | Heartbeat stays RUNNING until expiry | Heartbeat immediately `SAFE_HOLD` / `RELEASED_ON_DELIVERY` |

## 5. Regression and failure testing

Targeted suite (run from artifacts/wow-engine): python -m pytest -q ...

- New: `test_v17_engineering_autonomous_restoration.py` (42 tests) — eligible
  P0 selection, empty vs blocked, STANDARD/RAPID conflict filtering, existing PR
  ownership, active writer/duplicate writer rejection, receipt reuse, bounded
  retries/attempt cap, interrupted recovery/backoff, unverifiable timestamps on
  fresh and retried targets, exhausted credits, persistent quota, credential
  probe, Anthropic daily cap and bounded re-probe, transient cooldown, Gemini
  authorization and full lifecycle receipt, malformed provider state,
  expired/abandoned/unverified local heartbeat, Cursor reservation abandoned
  recovery, full lifecycle, tamper/incomplete rejection, completed checkpoint
  final-evidence validation, durable checkpoint resume, two-cycle acceptance,
  CLI, dispatcher/worker workflow wiring, executed shell route/selection steps,
  paginated worker-run windows, active-run preservation and fail-closed
  truncation, and the direct worker-failure failover gate (receipt reuse, interrupted
  backoff, attempt cap, verified interrupted recovery, new evidence, and source
  target mismatch).
- New: `test_v17_engineering_provider_routing.py` (12 tests) — shared policy
  is the only live rule set; OpenAI persistent quota, 60-minute key-missing
  probe, 120-minute transient cooldown, fail-closed non-provider failure;
  Anthropic cap precedence, credit block, 1,440-minute bounded re-probe,
  refusal-other-target, Gemini backup eligibility; malformed state fails
  closed; authorized Gemini fallback; CLI/Python and `route_provider`/selector
  parity.
- Existing adjacent suites: `test_v17_provider_workflow_identity.py`,
  `test_v17_overnight_provider_admission.py`,
  `test_v17_engineering_ai_resource_resilience.py`,
  `test_v17_dispatcher_provider_evidence_run.py`,
  `test_v17_worker_heartbeat_failed_run.py`,
  `test_v17_standard_queue_automation_hold.py`,
  `test_v17_open_issue_inventory_complete.py`,
  `test_v17_exact_p1_bootstrap.py`,
  `test_v17_multi_agent_engineering_workflows.py`,
  `test_v17_engineering_inference_independence.py`,
  `test_v17_p0_rapid_dispatch.py`,
  `test_v17_amrt_worker_activation_contract.py`,
  `test_v17_amrt_operating_loop.py`, `test_v17_amrt_repair_binding.py`,
  `test_v17_implementation_writer_pending_queue.py`,
  `test_v17_engineering_remote_fallback.py`,
  `test_v17_engineering_remote_writer_release.py`,
  `test_v17_cursor_exact_reservation_recovery.py`,
  `test_v17_queued_claude_delivery_reentry.py`,
  `test_v17_cross_lane_dispatch_fence.py`, `test_engineering_24x7_selector.py`,
  `test_v17_engineering_dispatch_slot_recovery.py`,
  `test_v17_chatgpt_engineering_worker_workflow.py`,
  `test_v17_provider_manual_lease_concurrency.py`.
- All passed (see PR for final run count).

### Owner coverage reconciliation (review #7828012733)

`governance_trust_roots()` includes the new controller, the shared provider
routing policy, and the selector it imports. Active `.github/CODEOWNERS` and
proposed `artifacts/wow-engine/v17/agent_identity/CODEOWNERS.proposed` both add
owner coverage for:

- `artifacts/wow-engine/v17/engineering_24x7_selector.py`
- `artifacts/wow-engine/v17/engineering_resume_evidence.py`
- `artifacts/wow-engine/v17/engineering_autonomous_dispatch.py`
- `artifacts/wow-engine/v17/engineering_provider_routing.py`

Existing active coverage entries, broad `/.github/`, `/.agents/` and `/.claude/`
rules, and owner tests are preserved. No protection is removed or weakened.

Protected controls preserved: provider-control receipt validation, remote writer
fence, single-writer concurrency group, deterministic survival, Gemini
provenance, `can_execute=false`, `V17_TERMINAL_REDUCER`, and worker failure lease
release all remain intact and tested.

## 6. Writer release confirmation

- No live source writer was acquired, modified or held by this change.
- Every offline productive cycle ends with an explicit `SAFE_HOLD` heartbeat
  and `lease_state=RELEASED_ON_DELIVERY`; no active writer or reservation is
  left behind by the acceptance harness.
- Worker heartbeat fix releases the local lease immediately after PR delivery;
  existing failure release remains unchanged.
- Remote reservation ledger (#1138) was read only; no comment, label, issue, PR,
  workflow dispatch or source file on main was modified outside this PR branch.

## 7. Estimated reduction in redundant agent launches

Assumptions grounded in the observed live queue and hourly schedule:

- On the current live queue (0 eligible BUILD targets: all open P0s already have
  open PR ownership or hold labels; all STANDARD records held/conflicting),
  controller-targeted worker launches drop from **~24/day** (one per hourly
  provider cycle, plus fallback handoffs) to **0/day** until the queue changes.
  The three observed consecutive Anthropic `NO_ACTION` launches are eliminated.
- For an incident whose failed/interrupted attempt has unchanged issue evidence,
  launches drop from **up to 24/day** (plus provider-fallback triggers) to
  **0/day** until new evidence arrives.
- Even with new issue evidence every cycle, the per-incident 3-per-24h cap and
  15-minute interrupted backoff bound retries at **≤3/day** (≥87.5% fewer than
  hourly retries under repeated failure/interruption).
- Provider-credit failures no longer spin new worker launches: persistent
  OpenAI quota/billing breakers and Anthropic 24h bounded re-probe replace
  immediate repeated attempts.
- Net estimate for the observed regime: **~100% reduction in blocked-queue
  worker launches (≈24+/day → 0)** and **≥87.5% reduction for actively failing
  eligible incidents (24/day → ≤3/day)**; no savings are claimed for genuine new
  eligible work, which remains dispatched once through the single writer.

## 8. Remaining blockers

- **Live demonstration of two productive cycles is blocked in this environment:**
  it requires real GitHub Actions dispatch, provider credentials, and paid
  model inference (plus production changes for the full merge/deploy path),
  which are explicitly out of scope. Two deterministic offline productive
  cycles are demonstrated through the acceptance mechanism instead; no live
  production dispatch was triggered.
- At the 2026-12-18 snapshot the live manifest queue had no eligible BUILD
  target: all 12 open P0s were owned by open PRs or held, and all 7 STANDARD
  records were held or blocked by open P0 conflict keys. The 2026-12-21 repair
  changes the controller outcome (§10): a held or PR-owned P0 no longer fences
  independent STANDARD work, recoverable automation holds are re-evaluated,
  and exactly one bindable existing Engineering App PR is selected for resume
  through the same single writer. Live confirmation of productive cycles still
  requires a scheduled GitHub Actions run with provider credentials.
- Protected merge, deployment verification and production health confirmation
  remain with the release authority; this repair changes no merge, release or
  deployment authority.
- Offline acceptance cycles are deterministic evidence, not live acceptance,
  and grant no merge authorization for any new head. Protected merge,
  deployment and production verification remain with the release authority.

## 9. Changed files

- `artifacts/wow-engine/v17/engineering_autonomous_dispatch.py` (new)
- `artifacts/wow-engine/v17/engineering_provider_routing.py` (new)
- `artifacts/wow-engine/v17/engineering_dispatch_manifest.json`
- `artifacts/wow-engine/v17/engineering_remote_fallback.py`
- `artifacts/wow-engine/v17/engineering_remote_writer_release.py`
- `artifacts/wow-engine/v17/cursor_automation_workflow.py`
- `.github/workflows/wow-v17-engineering-provider-dispatcher.yml`
- `.github/CODEOWNERS`
- `artifacts/wow-engine/v17/agent_identity/CODEOWNERS.proposed`
- `.github/workflows/wow-v17-claude-engineering-worker.yml`
- `.github/workflows/wow-v17-chatgpt-engineering-worker.yml`
- `artifacts/wow-engine/test_v17_engineering_autonomous_restoration.py` (new)
- `artifacts/wow-engine/test_v17_engineering_provider_routing.py` (new)
- `artifacts/wow-engine/test_v17_overnight_provider_admission.py`
- `artifacts/wow-engine/test_v17_provider_workflow_identity.py`
- `artifacts/wow-engine/test_v17_multi_agent_engineering_workflows.py`
- `docs/wow/engineering/WOW_PACKAGE_I_AUTONOMOUS_ENGINEERING_RESTORATION.md` (new)

## 10. Continuous autonomy repair (2026-12-21)

This repair changes only the existing controller, its workflow wiring and tests.
It adds no service, no provider and no spending authority. `can_execute=false`,
`V17_TERMINAL_REDUCER`, single-writer ownership and protected acceptance are
preserved.

| Blocker | Permanent correction |
| --- | --- |
| Existing PR | `select_target` normalizes open PRs with branch, head SHA, author, draft, base, changed-file count, changed paths, `updatedAt` and `statusCheckRollup`, then applies the shared worker bind predicate (`amrt_repair_binding.repair_refusals`). The rollup is reduced to the latest check per name/workflow so superseded failures do not count; only failed CheckRun conclusions or failed/error StatusContexts are repair evidence. Exactly one bindable PR **with failed-check evidence** is selected with `reason=RESUME_EXISTING_PR`, `repair_target={state:SELECTED,pr_number,head_sha,branch}`, `repair_evidence=<failed check names>`, `resume_existing_pr=true` and route receipt fields. A bindable PR with empty, passing or pending checks blocks with `EXISTING_PR_NO_REPAIR_EVIDENCE`; an absent or malformed rollup (bad row, status or timestamp) blocks with `EXISTING_PR_REPAIR_EVIDENCE_UNVERIFIED`, and independent eligible incidents can still be selected. Draft, owner-authored, fork, newer-base, missing-marker, unbounded-scope, protected-path, incomplete-file-list, ambiguous and non-bindable PRs stay `BLOCKED_QUEUE` with `EXISTING_PR` plus `EXISTING_PR_NOT_RESUMABLE:<code>` or `EXISTING_PR_AMBIGUOUS`, so no duplicate PR is opened. A failed check completed after the latest worker run counts as new evidence under the existing retry cap. Selection-stage lifecycle validation checks the repair target fields and requires non-empty `repair_evidence` (`SELECTION_REPAIR_EVIDENCE_INVALID`). The selection outputs flow through the route receipt (`repair_pr`, `repair_head_sha`) into the ChatGPT/Claude worker inputs; the route rejects partial, malformed, missing-resume or blocked-state repair targets. Before materializing the worktree, both workers run `amrt_repair_binding.py verify-evidence` to re-read the exact PR; a moved head (`REPAIR_TARGET_HEAD_MOVED`), closed/merged/draft/non-main/non-App PR (`REPAIR_TARGET_STALE_OR_UNTRUSTED`), absent/malformed/ambiguous rollup (`REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED`) or head with no current failed check (`REPAIR_TARGET_NO_REPAIR_EVIDENCE`) rejects the resume. The push-time recheck also rejects those stale trust states. Duplicate checks without a usable timestamp, a tied latest timestamp, or malformed CheckRun kind/status/conclusion fail closed; a timestamped newer queued rerun supersedes an older failure. The gate runs again immediately before push, because checks can turn green during the agent phase; Claude uses the protected-main copy. Both workers then push the new repair commit with a remote head guard: `--force-with-lease=<branch>:<verified head>` fails if another writer moved the PR branch. A lease failure after a moved remote head reports `REPAIR_REMOTE_HEAD_MOVED` (Claude: `CLAUDE_REPAIR_REMOTE_HEAD_MOVED`); other push failures report `REPAIR_GUARDED_PUSH_FAILED` (Claude: `CLAUDE_REPAIR_GUARDED_PUSH_FAILED`). An unreadable remote branch before, during or after the push reports `REPAIR_REMOTE_HEAD_UNVERIFIED` (Claude: `CLAUDE_REPAIR_REMOTE_HEAD_UNVERIFIED`). After push, each worker re-reads the remote branch and fails with `REPAIR_PUSHED_HEAD_MISMATCH` (Claude: `CLAUDE_REPAIR_PUSHED_HEAD_MISMATCH`) unless it equals the pushed commit. The same gate covers resolver-selected targets and manual `workflow_dispatch` `repair_pr`/`repair_head_sha` inputs. Explicit inputs are an authoritative pair: a partial pair fails incomplete and never borrows the missing half from resolver output, while a complete pair takes precedence and the resolver still fences duplicate writers. Only `DISPATCH` to OpenAI/Anthropic may carry a repair target: a repair-targeted Gemini/Cursor route becomes deterministic `SURVIVAL` with `REPAIR_TARGET_PROVIDER_UNSUPPORTED:<PROVIDER>` and a cleared target, and receipt validation enforces the same rule. |
| Automation hold | `engineering_dispatch_queue.py` splits holds into explicit owner holds (`needs-owner`, `security-hold`, `do-not-automate`, `duplicate`, `wontfix`) and recoverable automation holds (`blocked`, `no-autobuild`, `no-auto-build`). Explicit holds and unverified labels always block. Recoverable holds are re-evaluated every cycle and recorded as `recoverable_holds_reevaluated`. The worker `check-hold` uses the same split. |
| P0 conflicts | `standard_conflicts_with_rapid` accepts `rapid_p0_incident_ids`; `select_target` passes only P0 incidents that are themselves eligible. A held, PR-owned or otherwise blocked P0 no longer fences independent STANDARD work. |
| Previous unsuccessful attempt | `_prior_attempt_analysis` records a typed `diagnosis` (`classification`, previous run/conclusion, evidence time, `new_evidence`). Issue **or related PR** updates after the latest run count as new evidence (`NEW_EVIDENCE_AFTER_PRIOR_ATTEMPT`, with `FAILED_ATTEMPT` recovery evidence) and retry within the existing 3-attempt / 24h cap. Unchanged failures stay `PRIOR_ATTEMPT_NO_NEW_EVIDENCE`. |
| Writer unavailable | The selection CLI publishes `blocked_failover` for incidents blocked only by `PRIOR_ATTEMPT_NO_NEW_EVIDENCE` with a verified failed latest run. The dispatcher route step accepts that handoff only for the exact failed source workflow run id, then runs the existing authenticated fallback routing within existing quotas. |
| Independent QA failure | Shared #3249 repair is already merged at this HEAD. With existing PRs resumable through the bind predicate, the worker prompt now allows `ADOPT_EXISTING_SOURCE_PR` when the bound repair target names the existing authorized PR (both ChatGPT and Claude workers), so typed QA/Release HOLD repair reaches the original branch. The ChatGPT worker's "Bind independent HOLD evidence" step no longer fails when the exact head has no failed independent QA/Release check: it removes any stale packet, emits `REPAIR_HOLD_EVIDENCE_NOT_REQUIRED` and exits 0. An incomplete latest independent check emits `REPAIR_INDEPENDENT_CHECK_NOT_COMPLETED` and continues. A valid failed independent check still writes `repair-context.json`; malformed check payloads or summaries, missing codes and invalid app identity remain hard failures. The exact-head evidence gate runs first, so the non-fatal HOLD step only applies when another failed check still proves the head is repairable. |
| Stalled writer | `engineering_remote_fallback.ABANDONED_RUN_CONCLUSIONS` now includes any GitHub-verified completed conclusion (`success`, `failure`, `neutral`, `cancelled`, `timed_out`, `startup_failure`, `action_required`, `stale`). A finished run cannot still hold the writer lease, so a RUNNING heartbeat with future expiry is `ABANDONED` and `diagnose_local_writer` returns `RELEASE_STALE_HEARTBEAT`. Unknown conclusions still fail closed. |
| Successful workflow with zero work | A `success` run with no related PR and no issue/PR update after the run is classified `ZERO_WORK_SUCCESS` (`cycle_result=UNPRODUCTIVE`, `delivered=false`). After the existing 15-minute backoff it is selected with `reason=RECOVERY_AFTER_UNPRODUCTIVE_CYCLE` and `recovery={classification:ZERO_WORK_SUCCESS,trigger:RECOVERY_AFTER_UNPRODUCTIVE_CYCLE,resume_from:INVESTIGATE}`. It remains bounded by the existing retry cap. A `success` run with a related open PR keeps unchanged-receipt reuse. |

Additional wiring notes:

- Dispatcher PR inventory now fetches `isCrossRepository`, `changedFiles`, `files`,
  `updatedAt` and `statusCheckRollup` so the controller can apply the shared bind
  predicate and repair-evidence gate offline. The GitHub outputs add
  `selected_repair_pr`, `selected_repair_head_sha`, `eligible_p0_incidents` and
  `blocked_failover`. The route receipt and workflow outputs carry validated
  `repair_pr`/`repair_head_sha` values, and both worker dispatch commands pass
  them as `repair_pr`/`repair_head_sha` inputs. Failover recovery for a blocked
  incident passes no repair target, so the fallback worker resolves and then
  applies the same exact-head evidence gate.
- `amrt_repair_binding.py` now owns the shared `statusCheckRollup` parser used by
  the controller and the worker `verify-evidence` command. It reads only the
  `gh` fields (`__typename`, checker status/conclusion/state, `completedAt`,
  `startedAt`, `createdAt`) and fails closed on unknown kinds, states,
  conclusions or timestamp formats. The resolver itself is unchanged:
  bindability and repair evidence stay separate checks.
- The worker's `check-standard` fence must agree with the controller: otherwise a
  STANDARD target selected because every overlapping P0 is held or PR-owned would
  still be rejected by the worker. The selection CLI therefore publishes
  `eligible_p0_incidents` (`NONE` or comma-separated P0 incident ids), the
  dispatcher route step validates and forwards it to the ChatGPT/Claude workers,
  and the workers call `check-standard --eligible-p0-incidents`. `UNVERIFIED`
  (manual dispatch default or older callers) keeps the old all-open-P0 fence.
  The worker CLI rejects malformed tokens, unknown P0 ids and any claimed
  eligible P0 that its own verified labels show as explicitly owner-held;
  recoverable holds are re-evaluated.
- `select_target` still chooses one writer maximum. A delivery gate (QA, release
  authority, protected merge, deployment verification) remains unchanged; this
  repair only restores productive selection and bounded recovery.
- Offline checks run with `pytest --noconftest`: the new and updated tests in
  `test_v17_engineering_autonomous_restoration.py`,
  `test_v17_engineering_queue_selection_cli.py`,
  `test_v17_chatgpt_engineering_worker_workflow.py` and
  `test_v17_standard_queue_automation_hold.py` cover resume with verified failed
  checks, green/pending/absent/malformed rollups, superseded reruns, StatusContext
  failures, alternative incident selection, failed-check evidence timestamps,
  lifecycle evidence validation, worker HOLD-step success/skip/failure paths,
  exact-head evidence gate race (checks turn green, superseded rerun, head moves,
  missing-timestamp duplicate checks) and manual-dispatch rejection/acceptance
  and partial-input rejection in both workers, push-time gate recheck, guarded
  repair push with moved-remote (before and during push), rejected-lease,
  unreadable-remote and post-push mismatch/unreadable-result races, route
  repair-target forwarding/validation and provider restriction, receipt
  validation, refusals, hold split,
  eligible-P0 conflicts, PR evidence retry, zero-work recovery, CLI failover
  output, route failover acceptance/rejection and completed-success
  stale-heartbeat release. None of this is live acceptance; live provider,
  GitHub and Render evidence must come from scheduled production runs.
- Files changed by this repair:
  `artifacts/wow-engine/v17/amrt_repair_binding.py`,
  `artifacts/wow-engine/v17/engineering_autonomous_dispatch.py`,
  `artifacts/wow-engine/v17/engineering_dispatch_queue.py`,
  `artifacts/wow-engine/v17/engineering_remote_fallback.py`,
  `.github/workflows/wow-v17-engineering-provider-dispatcher.yml`,
  `.github/workflows/wow-v17-chatgpt-engineering-worker.yml`,
  `.github/workflows/wow-v17-claude-engineering-worker.yml`,
  `artifacts/wow-engine/test_v17_amrt_repair_binding.py`,
  `artifacts/wow-engine/test_v17_engineering_autonomous_restoration.py`,
  `artifacts/wow-engine/test_v17_engineering_queue_selection_cli.py`,
  `artifacts/wow-engine/test_v17_chatgpt_engineering_worker_workflow.py`,
  `artifacts/wow-engine/test_v17_claude_exact_head_fallback_workflow.py`,
  `artifacts/wow-engine/test_v17_provider_workflow_identity.py`,
  `artifacts/wow-engine/test_v17_standard_queue_automation_hold.py`.
