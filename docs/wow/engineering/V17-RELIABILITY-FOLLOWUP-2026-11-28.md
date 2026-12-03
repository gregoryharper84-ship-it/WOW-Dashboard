# V17 reliability follow-up — integration repair selection (2026-11-28)

- status: IMPLEMENTED_PENDING_INDEPENDENT_REVIEW
- scope: integration dispatch selection only
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Why this lane

The strategic follow-up roadmap ranks engineering reliability first, then
governed model availability, then predictive quality. Before writing anything I
audited the repository so this work extends the ecosystem instead of rebuilding
it. The following capabilities the roadmap asks for **already exist** and were
not duplicated:

| Roadmap capability | Existing implementation |
| --- | --- |
| Authenticated writer admission | `v17/engineering_provider_worker_admission.py` |
| Provider circuit breakers / failover | `v17/engineering_provider_failover.py` (`circuit_breaker_active`, `resident_provider_admission`) |
| Bounded provider retries | `v17/amrt_closure_gate.py` (`provider_attempt`, `MAX_PROVIDER_ATTEMPTS`) |
| Stale-lease re-entry decision | `v17/amrt_closure_gate.py` (`lease_reentry`) |
| Dropped dispatcher-slot recovery | `v17/engineering_dispatch_slot_recovery.py` |
| QA/Release HOLD repair budgeting | `v17/engineering_recovery_planner.py` |
| Closure / exact-SHA receipt gate | `v17/amrt_closure_gate.py` (`closure_gate`) |
| Model-restoration acceptance | `v17/product_outcome_acceptance.py` |
| Per-sport failure taxonomy | `v17/mlb_prospective_failure_taxonomy.py`, `docs`-declared `MODEL_*` semantics |
| All-sport recovery proof preflight | `v17/all_sport_recovery_proof_matrix.py` |

One gap survived that audit: the dispatcher had no rule for *which* pull a repair
worker should target, and nothing stopped it from paying a worker to make a branch
current when an existing lane already does that for free.

## 1. Integration repair selection (#2)

`v17/pr_integration_reservation.py`

Given one inventory of open pull requests, the module selects at most one pull
that needs a real code repair, and reports whether a refresh is owed and who owns
it. It is **stateless**: one inventory in, one decision out. Cross-run
single-flight is the dispatcher job's concurrency group, not this module's claim.

Key rule: required-check success recorded against an **older** head never selects a
pull request. A stale green check is not evidence about the current head, which is
exactly how completed work kept re-entering the queue.

The controller still owns refresh, checks, merge and deployment; this module
returns `can_execute: false` and no merge authorization.

### Repair, not refresh

`wow-v17-engineering-pr-keep-current` already keeps open, non-draft
`wow-engineering[bot]` PRs current by calling `PUT /pulls/{n}/update-branch` with
`expected_head_sha` and a wow-engineering App token, precisely because an App-token
update starts the normal PR checks while a `GITHUB_TOKEN` update starts none. Its
`select_prs_to_update` is the single source of truth for that selection, and it
never retries a real conflict — a 409/422 becomes a typed `PR_UPDATE_CONFLICT`
comment routed to a human or the recovery planner.

Its selection is narrower than "behind main": it resolves candidates with the
exact login `wow-engineering[bot]` (`ENGINEERING_BOT_LOGIN`), open and non-draft,
reported `mergeable_state == "behind"`. An ordinary-author PR is never read by
that sweep, so the receipt must not credit it there. The selector imports
`ENGINEERING_BOT_LOGIN` from `engineering_pr_keep_current.py` rather than
re-declaring the login, so the credited owner and the lane that actually selects
the pull cannot drift apart.

Therefore **dispatching a paid provider worker merely to make a branch current
would duplicate an existing lane**. Dispatch is narrowed accordingly, and the
refresh owner is claimed only where the sweep would actually see the pull:

| Pull state | Author | Owner | Paid worker? |
| --- | --- | --- | --- |
| Behind main, no conflict | `wow-engineering[bot]` | `wow-v17-engineering-pr-keep-current` (App token → normal CI) | **No.** `refresh_owner` set, `refresh_owner_reason: KEEP_CURRENT_SELECTS_THIS_PULL` |
| Behind main, no conflict | any other author | **no automatic refresh owner** | **No.** `refresh_owner: null`, `refresh_owner_reason: NO_AUTOMATIC_REFRESH_OWNER_FOR_AUTHOR` |
| Real merge conflict (`DIRTY`) | any | Recovery / code repair | **Yes**, exact head via `repair_pr` / `repair_head_sha` |
| Required checks failing on current head | any | Recovery / code repair | **Yes**, exact head |
| Green, current, approved, no conflict | any | Nothing to do — not selectable | **No dispatch**; the lane has no work for it |

If the author evidence is absent, the owner stays unclaimed
(`refresh_owner_reason: AUTHOR_UNATTESTED`), and a behind pull whose merge state is
not attested as `behind` is likewise not credited
(`MERGE_STATE_NOT_ATTESTED_AS_BEHIND`).

So `requires_code_repair` — not `requires_refresh` — is the only thing that can
set `dispatch_repair`. Refresh-only pulls are still selected and reported, so
their age stays visible; they simply never spend provider credits, and an
ordinary-author behind pull is surfaced for a human/recovery decision rather
than auto-refreshed.

### Fail-closed evidence, per pull

`BEHIND` and `DIRTY` read `compare` for `behind_by`; a non-comparable merge state
(`UNKNOWN`, absent) is unattested. An unrecognised merge-state string, a missing
author, a missing `gh` head SHA or a stale check rollup is unattested too.

Unattested evidence **excludes that pull** and keeps its exact blocker in the
receipt's `excluded` list. It does not decide the run. GitHub reports merge state
lazily, so a single `UNKNOWN` pull would otherwise have disabled selection for the
whole inventory; instead the rest of the inventory is still evaluated, and the
workflow surfaces `excluded` as a count.

A run reports `BLOCKED_EVIDENCE` only when there is no usable inventory at all (an
unreadable or non-sequence payload). Duplicate PR numbers are excluded rather than
treated as a fatal ambiguity, since neither copy can be attested as *the* pull.
`dispatch_repair` is only ever true in `dispatch` mode, for a selected pull with
attested code-repair work, with a writing provider (`openai`/`anthropic`).

### Dispatcher wiring

`.github/workflows/wow-v17-engineering-provider-dispatcher.yml`

| Flag | Behaviour |
| --- | --- |
| `integration_selector: "off"` (default) | No GitHub evidence read; a `DISABLED` receipt is written so the artifact is always complete. Routing is byte-for-byte the previous path. |
| repo variable `WOW_INTEGRATION_RESERVATION_ENABLED=true` | Scheduled runs evaluate in `report` mode: selection receipt, no provider spend. The variable name is retained so an owner-visible setting does not silently change meaning. |
| `integration_selector: report` | Manual evaluation, no provider spend. |
| `integration_selector: dispatch` | Evaluation plus a scoped dispatch to the selected pull **when it needs a code repair**, using the workers' existing `repair_pr` / `repair_head_sha` inputs. A pure refresh is never dispatched. |

Why this is additive rather than a second controller:

- The step is `continue-on-error: true`, so a selector fault degrades to today's
  routing and never blocks provider admission. No gate reads its outcome.
- The existing OpenAI and Anthropic dispatch steps keep every original gate and
  only gain `&& steps.integration.outputs.dispatch_repair != 'true'`, so exactly
  one worker starts per run. Gemini, Cursor and SURVIVAL lanes are untouched.
- Repair dispatch reuses the sanctioned exact-head same-branch repair inputs; it
  does not merge, push, update branches or bypass branch protection.
- The single-writer mutex (`wow-v17-engineering-implementation-single-writer`) is
  unchanged, as is `can_execute: false` in every receipt.
- Receipt validation only tightens: an enabled receipt must be governance-clean
  (`can_execute == false`, `V17_TERMINAL_REDUCER`, boolean decision flags), and a
  claimed repair dispatch must have succeeded.

### Governance trust roots (CODEOWNERS)

Because the selector credits `wow-v17-engineering-pr-keep-current`, it imports
`ENGINEERING_BOT_LOGIN` from `engineering_pr_keep_current.py` instead of restating
the login. That import is real: `governance_trust_roots()` walks each governance
workflow's file references and their local import closure, so both
`pr_integration_reservation.py` (referenced by the dispatcher) and, through it,
`engineering_pr_keep_current.py` are owner-approval trust roots. Both are listed
in `.github/CODEOWNERS` and `v17/agent_identity/CODEOWNERS.proposed`; the drift tests
in `test_v17_agent_identity_policy.py` fail if either entry is removed. This adds a
reviewer to those files and weakens no gate.

## What was cut, and why

The first draft of this work also shipped a verified-decision-availability SLO
(`v17/verified_decision_availability.py`) and a deadline-aware recovery ordering
(`v17/deadline_aware_recovery_priority.py`), plus a reservation lifecycle inside
the selector. All three were removed before this could be enabled:

| Removed | Why |
| --- | --- |
| Reservation lifecycle: `--active-reservation-file`, `--reservation-seconds`, expiry, `CONTINUE_ACTIVE_RESERVATION`, `RELEASE_AND_REASSIGN`, moved-head release | No run ever passed a reservation in, so every one of those branches existed only for tests. The dispatcher's concurrency group already serialises runs, so the vocabulary promised single-flight the system did not implement. |
| `v17/verified_decision_availability.py` + tests | No production caller. A metric module nothing feeds is inventory, not capability. |
| `v17/deadline_aware_recovery_priority.py` + tests | No production caller; the hourly recovery cadence still orders its own work. |
| Per-pull `pulls` projection with its `status`/`blockers` fields, the `_STATE_BLOCKERS` map that fed it, `CAN_EXECUTE`, and 13 unused `__all__` names | Nothing read them. `excluded`, `waiting` and `starvation_risk` are the per-pull outputs the receipt and the dispatcher actually use. |
| The acceptance dimension: `accepted_head_sha`, the `READY` outcome, and `requires_fresh_acceptance` in the plan, the receipt, the step output and the receipt-validation `jq` | No caller ever supplied acceptance evidence: `github_pull_record` always set it to `null`, so `READY` was unreachable from the CLI and the flag gated nothing. A green, current, approved pull is now simply not selectable, which is the stricter rule. |
| Duplicated plan and receipt constructors (`_blocked`, `_disabled_receipt`) and the six non-selectable outcomes (`DRAFT`, `REVIEW_NOT_APPROVED`, `CHECKS_NOT_ON_CURRENT_HEAD`, `CHECKS_PENDING`, `CHECKS_MISSING`, `FRESH_ACCEPTANCE_REQUIRED`) | `_blocked` and `_disabled_receipt` were second hand-maintained copies of the two schemas and could drift from the primary ones. The six outcomes produced byte-identical output once the per-pull projection was gone; they collapse into one `WAITING` outcome that is never selectable. |
| The `plan_decision` receipt key | Always equal to `status` for `report`/`dispatch` runs. No consumer read it. |

Deliberately kept, because each is read or is the fail-closed rule itself: the
per-pull validators that only a direct caller can trip (an invalid draft flag, a
blank author, an unknown repository state) still exclude that pull with an exact
blocker rather than trusting it; `waiting` stays in the receipt as the audit view
of work the lane saw; and `github_pull_record` still carries the full unattested
record shape for a non-object row instead of returning a partial one.

Net effect: production modules 1,163 → 566 lines, their tests 946 → 730 lines, and
474 lines of module code deleted outright. The decision itself — the outcome table,
the candidate ordering and the owner attribution — is about 60 lines; the rest is
evidence validation, the fail-closed normaliser, the receipt and the CLI.

## Invariants held

- `can_execute=false` in every return value and receipt; no live execution path.
- No probability, calibration, ranking or publication behavior is touched.
- No model absence is relabelled as an input problem, or the reverse.
- The Python module performs no network, merge, push, branch-update or deploy side
  effect; GitHub reads and the optional worker dispatch live only in the workflow
  step, and dispatch reuses the workers' existing exact-head repair inputs.
- Unattested or ambiguous evidence never selects a pull, and its exact reason is
  never dropped from the receipt.

## Verification

All runs are from `artifacts/wow-engine` with `PYTHONPATH=.`.

**Targeted — the selector and the identity it shares (82 passed):**

```
test_v17_pr_integration_reservation.py
test_v17_pr_integration_reservation_wiring.py
test_v17_dispatcher_integration_selector.py
test_v17_engineering_pr_keep_current.py   # shared ENGINEERING_BOT_LOGIN identity
-> 82 passed
```

The last file is in this set because the selector no longer restates the bot login;
it imports `ENGINEERING_BOT_LOGIN`, so keep-current's own contracts must stay green
for the owner credit to remain truthful.

**Governance — agent identity, trust roots and CODEOWNERS drift (217 passed):**

```
test_v17_agent_identity_policy.py
test_v17_claude_execution_outcome_diagnostic.py
test_v17_claude_native_bootstrap.py
test_v17_global_engineering_app_adoption.py
-> 217 passed
```

**Combined governance + selector wiring (the four governance files above plus the
three selector files) — 271 passed.**

**Broad — every workflow, dispatch and concurrency contract in the engine (33
files matching `test_*workflow*.py`, `test_*dispatch*.py`, `test_*concurrency*.py`):**

```
-> 386 passed, 22 subtests passed
```

**Adjacent contracts outside those globs (70 passed):**

```
test_v17_multi_agent_engineering_workflows.py   # also inside the 33 above
test_v17_engineering_ai_resource_resilience.py
test_v17_24h_completion_loop.py
test_v17_exact_p1_bootstrap.py
-> 70 passed
```

**No syntax or static breakage:** the dispatcher workflow parses as YAML and all 14
of its `run:` blocks pass `bash -n`; the selector module passes `py_compile`. The
workflow contract test also asserts that no reservation flag is wired.

**Both import paths resolve:** a package import yields
`pr_integration_reservation.ENGINEERING_BOT_LOGIN is
engineering_pr_keep_current.ENGINEERING_BOT_LOGIN`, and the workflow's exact
invocation (`PYTHONPATH=` empty, `python
artifacts/wow-engine/v17/pr_integration_reservation.py select --mode off`) exits 0.
The `except ImportError` fallback is load-bearing: a relative import alone under
direct execution raises `attempted relative import with no known parent package`.

**CODEOWNERS coverage includes both files.** Importing the login makes
`engineering_pr_keep_current.py` part of the governance trust-root closure, and the
selector was already one as a workflow reference. `.github/CODEOWNERS` and
`v17/agent_identity/CODEOWNERS.proposed` both list
`/artifacts/wow-engine/v17/pr_integration_reservation.py` and
`/artifacts/wow-engine/v17/engineering_pr_keep_current.py @gregoryharper84-ship-it`;
the drift tests in `test_v17_agent_identity_policy.py` (inside the 217) fail if
either entry is removed. Adding coverage assigns an extra required reviewer and
weakens no gate.

## Picker ownership: one component selects repair work (2026-12-03)

Two components claimed repair PR selection: this selector, and the picker inside
`wow-v17-24h-engineering-closure-loop.yml` that scanned for
`Morning-Green-Autonomous: true` and handed the oldest match to
`wow-v17-morning-green-continuation.yml`.

**Decision: the selector owns repair selection. The closure loop stood down.**

Why this direction and not the reverse:

- The loop's filter is a `gh api --jq` line. It never reads check runs, never
  pins a head at selection time, and cannot exclude an unattested pull, so it
  cannot tell a repair candidate from any other open PR. The selector reads
  attested evidence per pull, pins the selected head, records a receipt and
  fails closed (`INTEGRATION_SELECTOR_RECEIPT_INVALID`).
- The handoff was already redundant: `wow-v17-morning-green-continuation.yml`
  wakes itself on every `wow-verify`/`wow-engine-verify` completion and sweeps
  on `7,27,47`, so `-f pr_number` only re-ran a lane that runs anyway.
- The loop's remaining lifecycle duty was not selection either. Refreshing a
  behind-main branch belongs to `wow-v17-morning-green-continuation`'s ordinary
  sweep, which dispatches `wow-v17-engineering-pr-keep-current.yml` with the
  wow-engineering App token exactly because a `GITHUB_TOKEN` update fires no
  follow-on `workflow_run`, so no QA/Release runs for it (observed on #2757). The
  loop's own `update-branch` used `github.token` and then exited, leaving the PR
  current but uncertified — a second, worse updater for pulls keep-current
  already owns, since `Morning-Green-Autonomous` PRs are authored by
  `wow-engineering[bot]`, which is precisely that sweep's filter.

What changed:

| Component | Before | After |
| --- | --- | --- |
| Selector (`pr_integration_reservation.py`) | Picked the repair pull when routed | Unchanged — the only picker |
| Closure loop action | `RESUME_REPAIR_PR` | `WAIT_FOR_EXISTING_REPAIR_PR` |
| Closure loop on `behind` | `update-branch` with `GITHUB_TOKEN` | Deleted — keep-current owns refresh with the App token |
| Closure loop on `dirty` | `BLOCKED_WITH_EXACT_REASON` | Deleted — conflicts are the selector's and auto-repair's |
| Closure loop otherwise | `gh workflow run … -f pr_number` | Deleted — the coordinator wakes itself on every verify completion |
| Closure loop lifecycle step | 45 lines, 3 branches, 1 write path | Deleted; 8 `run:` blocks remain |

Unchanged, deliberately: the `wow-v17-engineering-implementation-single-writer`
concurrency group and `cancel-in-progress: false`, every dispatch gate
(`action == 'DISPATCH'`, provider, `remote_fence`, `dispatch_repair != 'true'`),
and `can_execute: false` in both receipts. The loop still never starts new work
while its own PR is open; it now neither repairs nor refreshes that PR.
Pinned by `test_24h_loop_selects_nothing_and_writes_no_branch`: no
`update-branch`, no `gh pr close`, no `-f pr_number=`, no continuation handoff,
and both owners named where the decision is made. The selector-side pins were
already carried by `test_repair_dispatch_uses_the_workers_existing_exact_head_inputs`,
`test_selector_step_is_advisory_and_read_only` and
`test_single_writer_lease_and_no_merge_capability`, so the overlapping second
test from the first pass was deleted instead of kept as a duplicate.

Left alone: `wow-v17-engineering-auto-repair.yml` and
`wow-v17-rapid-repair.yml` still pass `repair_pr`/`repair_head_sha` for their own
incident-scoped lanes, and the experiment lane still repairs its own
`Model-Experiment-Autonomous` PR. Those are separate owners of separate PR
classes, not a second general picker.

## Not done (deliberately)

- No live workflow dispatch, deployment, route readback or production receipt:
  the flag is off by default and nothing here proves a scheduled run selects a
  real PR until an authorized run exists.
- `WOW_INTEGRATION_RESERVATION_ENABLED` is not set by this change; enabling it is
  an owner decision.
- No model fitting, calibration change, merge or deploy of the outstanding PO
  lanes (#2900, #2666/#2663, #2859, #2864, #2891).

## Next ranked work

1. Run one authorized `report` dispatch on protected main over the real open-PR
   inventory and read `selected_pull_number`. If it picks a pull a human would
   pick, twice, decide whether to enable the repository variable; if it picks an
   abandoned old pull, delete this lane instead of enabling it.
2. ~~Decide which component owns PR selection.~~ Resolved 2026-12-03: the
   selector owns it and the closure loop stood down to branch currentness only.
3. If a consumer for availability metrics appears, rebuild it against
   `product_outcome_acceptance` rather than a separate caller-supplied list.
