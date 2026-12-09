# WOW AMRT — Operating Status

**Date:** 2026-12-02
**Generation:** V17_ACTIVE
**Terminal authority:** V17_TERMINAL_REDUCER
**Execution:** `can_execute=false`; `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true`

```text
SOURCE_IMPLEMENTED_AND_WIRED         = true
LIVE_DISPATCH_PROVEN                 = false
LIVE_INDEPENDENT_CLOSURE_PROVEN      = false
SECOND_UNATTENDED_CYCLE_PROVEN       = false
```

The source package is wired into the existing protected Engineering worker. No
live dispatch, merge, deployment or production closure is claimed here: this
environment has no GitHub App, Render or Supabase credential, and none of those
actions were attempted.

---

## 1. Why the team could not advance

The audit's conclusion — "the missing proof is that the components operate
together" — is correct, but five concrete code-level causes were producing it.
Each is now fixed or explicitly bounded.

| # | Finding | Exact path | Effect |
| --- | --- | --- | --- |
| F1 | The two gateway incidents were never admitted. | `engineering_dispatch_manifest.json` did not contain #1021 or #2136, so `engineering_resident_supervisor.next_approved_issue()` could never return them and `amrt_protected_worker_adoption.main()` exited `AMRT_NOT_ADMITTED_NO_OP`. | The incident that reports "nothing dispatches" was itself undispatched. |
| F2 | A latent adoption deadlock for an admitted row. | #1841 had `amrt_owned=true` with no `amrt_accountable_owner`, so `admitted_context()` always raised `AMRT_ACCOUNTABLE_ISSUE_OWNER_UNVERIFIED`. | An admitted AMRT incident could never be adopted. |
| F3 | No durable stage reconstruction. | `release_verification()` required an in-memory `RoleReceipt` produced earlier in the *same* process. A new worker run restarted at HELD, and a repeated HELD had no bound. | Review and release could not resume; stalls were indistinguishable from diligence. |
| F4 | One audit row was stale. | #2936, #2937 and #2962 are **merged**, not outstanding. Merge SHAs `9240ca203873`, `d092e17d94b4`, `2fd7be845352` (verified 2026-12-02). | The P0 "Integration" blocker no longer reflects repository state. |
| F5 | Admission alone does not dispatch. | #1021 and #2136 already have open source PRs whose bodies contain `Incident: #1021` (21 PRs) and `Incident: #2136` (34 PRs); the issue timeline shows still more open cross-references because it counts any referencing PR. `engineering_resident_supervisor.pending_pr_for_issue()` therefore set `has_pending_pr`, and `dispatch_once()` returned `AWAITING_EXISTING_PR_REVIEW_OR_REPAIR` before any AMRT code ran. | Addressed in §2: an AMRT incident now dispatches when exactly one PR is bindable, and otherwise still holds. |

F1 is the direct answer to P0 — Writer admission. The controller did run on a
schedule; it just never had an AMRT-owned gateway incident to claim.

---

## 2. What changed

| File | Change |
| --- | --- |
| `artifacts/wow-engine/v17/amrt_operating_loop.py` | New. Reconstructs recovery state from durable evidence and returns exactly one typed next action (`admission`, `writer_claim`, `cycle_evidence_from_ledger`, `next_cycle`, `bounded_cycle`, `production_proof`). |
| `artifacts/wow-engine/v17/amrt_repair_binding.py` | New. Decides which existing PR, if any, an AMRT incident is repaired on. Mirrors the worker's own bind gate **and** its repair-diff policy, then returns `SELECTED`, `AMBIGUOUS`, `NONE` or `NOT_AMRT_OWNED`; the CLI writes `repair_pr`/`repair_head_sha` to `$GITHUB_OUTPUT`. Read-only. |
| `artifacts/wow-engine/v17/engineering_dispatch_manifest.json` | Admits #1021 (`P0_ENGINEERING_AUTONOMY`) and #2136 (`P0_TRUST_ROOT`) as P0/RAPID/Class B AMRT incidents with accountable owners and conflict keys; adds the missing accountable owner to #1841. |
| `artifacts/wow-engine/v17/amrt_protected_worker_adoption.py` | After the lease-fenced specialist receipts, reads the single open-PR inventory (shared with the resolver), the binder's verdict and the canonical ledger, computes the cycle decision, writes `artifacts/wow-engine/v17/.agent-handoff/amrt-cycle.json` and prints `AMRT_CYCLE:<stage>:<action>:<owner>`. |
| `artifacts/wow-engine/v17/amrt_team_registry.json` | Records the operating loop as `WIRED_INTO_EXISTING_PROTECTED_WORKER_PENDING_LIVE_RUN`. Top-level status stays `SOURCE_CANDIDATE_NOT_DEPLOYED`. |
| `.github/workflows/wow-v17-{chatgpt,claude}-engineering-worker.yml` | New read-only `Resolve AMRT repair target` step before the existing bind step; `repair_target` now falls back to its outputs (`inputs.repair_pr \|\| steps.amrt_target.outputs.repair_pr`). The implementation prompt reads `amrt-cycle.json` and proceeds only when the action is `DISPATCH_IMPLEMENTATION`. No new workflow, job, scheduler or writer. |
| `artifacts/wow-engine/v17/engineering_resident_supervisor.py` | `pending_pr_for_issue` internals factored into `_iter_open_prs`; new `bindable_repair_binding` and `get_pull_request_files`. An AMRT incident now dispatches when exactly one PR is bindable (or none references it) and holds otherwise. Read faults hold. |
| `artifacts/wow-engine/v17/amrt_repair_target_evidence.py` | New. Reads the bound repair target's exact `head.sha`, its ruleset-required check state at that head and a standing review decision, and returns loop evidence. CI classification is delegated to `required_checks_deploy.required_checks_state`, so the loop and the deploy gate agree on "green" (three ruleset checks, App `15368`, latest run at that exact SHA). A review decision is only ever negative: a standing `CHANGES_REQUESTED` from the newest submitted review per reviewer; `APPROVED` is never derived here. An unread inventory is reported unread, never passed. |
| `artifacts/wow-engine/v17/amrt_protected_worker_adoption.py` | When exactly one source PR is bindable, binds its stage evidence into the cycle packet before deciding. A failed read is published as `stage_evidence_hold` with a typed `AMRT_REPAIR_TARGET_EVIDENCE_HELD` line; it never falls through to an adoption. Four bounded reads added to the existing allowlist: the pull, its reviews, the required checks at that head, `main`'s head. |
| `.github/workflows/wow-v17-{chatgpt,claude}-engineering-worker.yml` | The implementation prompt now proceeds on `DISPATCH_IMPLEMENTATION`, or on `REPAIR_CI_FAILURE` or `REWORK_EXACT_HEAD` while a repair target is bound. `COLLECT_STAGE_EVIDENCE` and `ADOPT_EXISTING_SOURCE_PR` are explicitly non-dispatching, and every other action still holds with its stated reason. No gate, lease fence, diff guard or bind step was changed. |
| `artifacts/wow-engine/test_v17_amrt_operating_loop.py`, `..._cycle_binding.py`, `test_v17_amrt_repair_binding.py` | 100 tests, including the parametrized two-incident acceptance walk, every binding refusal, the trust-root policy resolving from an explicit repo root, and the `render.yaml`-only refusal. |

### The loop's precedence

```text
terminal truth
→ admission (exact repairable gap, never a silent skip)
→ writer authority (refuse; never self-acquire a lease)
→ branch currency and exact-head delivery
→ evidence completeness (ask for the source, never assume PASS)
→ required checks
→ independent QA (exact head, separate actor, negative regressions)
→ authorized release (never self-merge)
→ live production proof
→ independent closure
```

A later stage is unreachable while an earlier one is unproven. Each step is one
action, so a restarted process resumes where the ledger says it stopped.

### Stall bound

A blocker that repeats three times, or persists past six hours, becomes
`ESCALATE_OWNER_TRIAGE` for the accountable owner. Escalation is a request for
a decision; it never approves, merges, deploys or relaxes the gate that
produced the blocker.

---

## 3. What is proven, and how

From `artifacts/wow-engine`:

```bash
python -m pytest -q --noconftest \
  test_v17_amrt_closure_gate.py test_v17_amrt_operational_lanes.py \
  test_v17_amrt_receipt_bridge.py test_v17_amrt_specialist_agents.py \
  test_v17_amrt_specialist_integration.py test_v17_amrt_authenticated_worker_handoff.py \
  test_v17_amrt_protected_worker_adoption.py test_v17_amrt_team_registry.py \
  test_v17_amrt_worker_activation_contract.py test_v17_amrt_operating_loop.py \
  test_v17_amrt_operating_cycle_binding.py test_v17_engineering_receipts.py
python -m pytest -q --noconftest test_v17_engineering_resident_supervisor.py
```

`--noconftest` is used only because the full engine fixture set needs the
production dependency tree; these suites are pure and import no runtime
service.

Proven in CI-equivalent local runs:

- admission of a missing or partial manifest row produces a named, repairable
  gap and never a silent no-op;
- an expired or foreign lease is refused, and reclaim is requested from the
  conductor rather than self-acquired;
- the full walk `REPAIR_ADMISSION → REPAIR_WRITER_IDENTITY →
  DISPATCH_IMPLEMENTATION → OPEN_EXACT_HEAD_PULL_REQUEST →
  COLLECT_STAGE_EVIDENCE → AWAIT_EXACT_HEAD_CI → REQUEST_INDEPENDENT_QA →
  AWAIT_AUTHORIZED_RELEASE → COMPLETE_PRODUCTION_PROOF →
  CLOSE_WITH_INDEPENDENT_PROOF` completes for **two different incidents** with
  distinct SHAs and lease epochs;
- a persisted QA receipt rebuilds a `RoleReceipt` and satisfies
  `release_verification()` in a new process — the F3 deadlock;
- independent QA is delegated to the canonical lane: a missing durable QA
  receipt blocks, a QA `HOLD` returns to QA (not to production), and a release
  without a durable receipt cannot close;
- the reviewed, CI and review SHAs must all equal the head QA signed, so a
  candidate cannot verify one commit and close another;
- one existing source PR is adopted instead of duplicated, and several open
  source PRs require an explicit owner selection;
- a typed failure without a reproduction routes to the investigator;
- an unchanged blocker escalates on the third repetition or after six hours;
- closure still requires the complete SHA chain, three distinct actors, one
  production run identity and every production readback;
- both edited workflows parse, and all 130 supervisor tests still pass;
- a bound repair target's head, required-check state and standing review
decision enter the same evidence packet, so a second run can tell `AWAIT_EXACT_HEAD_CI`
from `REPAIR_CI_FAILURE`, `REWORK_EXACT_HEAD`, `REFRESH_STALE_BRANCH` and
`REQUEST_INDEPENDENT_QA` instead of restating adoption;
- an unreadable check, review or pull read publishes a non-dispatching
`COLLECT_STAGE_EVIDENCE` hold (`AMRT_BOUND_TARGET_EVIDENCE_UNREAD` plus the typed
code) and never reports green; an unread `main` is not a current base; approval
is never derived from a REST review list;

Not proven: any of the above against live GitHub, Render or Supabase state. No
live read of an App-authored PR was performed from this environment.

The worker now reads the issue, the open-PR inventory (with its bindability
verdict), the bound target's stage evidence and the canonical ledger, so
admission, writer authority, source-PR selection, exact-head CI, review state,
QA, Release and production evidence can all be reconstructed across runs, and
the stall counter operates on real rows. Two limits remain deliberate. The
review decision is a negative signal only, so a green bound PR that nobody has
asked to change still reaches `REQUEST_INDEPENDENT_QA` and waits for the durable
QA receipt. And a repaired head resets the evidence chain: the new head needs
its own checks and its own QA signature. A live repeat is also bounded by the
resident supervisor's existing attempt cap (`ATTEMPT_KEY_PREFIX`, 3).

---

## 4. What must happen for the live acceptance test

The loop is wired; the remaining work is evidence supply, not new control
planes.

1. Merge this branch through the protected Class B path (independent review,
   QA, Release, authorized merge). Do not merge on local test results.
2. Confirm the Render deployed SHA equals the authorized merge SHA.
3. Nothing needs binding by hand. The supervisor holds an AMRT incident only
   when it has no single bindable repair target. That is the current state for
   #1021 and #2136: their only App-authored open PRs (#2940, #2953) are
   trust-root integration copies that the repair-diff policy refuses, and every
   other referencing PR is owner-authored. Those PRs need independent review and
   protected merge, not repair. Superseding them, or getting one App-authored
   non-trust-root PR open on the incident, is an owner action.
4. Once a bindable PR exists, one cycle does the whole thing with no further
   prompt. A bindable PR is App-authored, non-draft, based on `main`, at a known
   head, at most 100 changed files, and touching no `.github/`, `scripts/`,
   handoff or declared governance path. The supervisor dispatches; the worker's
   `Resolve AMRT repair target` step selects it with that same predicate; the
   existing `Validate bound repair target` step binds it through the existing
   `repair_pr`/`repair_head_sha` inputs; the agent edits that original branch.
   No second PR is ever opened for an incident that already has one: with zero
   or several bindable candidates the step holds with
   `AMRT_REPAIR_TARGET_HOLD:<state>:pr=<n>:<reasons>`.
5. Repair #1021 on an exact head, obtain independent exact-head QA with negative
   regressions, obtain authorized merge, deploy, then perform the production
   reads below.
6. Repeat for #2136 with no manual prompt, which is the second unattended cycle.

Step 3 is the current live blocker, and it is an evidence problem rather than a
missing capability. Step 6 repeats it unattended. Everything after step 3 is
wired and tested. Once a single bindable PR exists, its exact head is bound into
the packet in the same run, so the worker no longer stalls on
`ADOPT_EXISTING_SOURCE_PR`: it dispatches the repair when checks are red or
review asks for rework, waits on `AWAIT_EXACT_HEAD_CI` while they run, refreshes
a branch behind `main`, and hands a green head to independent QA.
When the target's stage evidence cannot be read, the cycle publishes
`COLLECT_STAGE_EVIDENCE` with the typed code and
`AMRT_BOUND_TARGET_EVIDENCE_UNREAD`; no dispatching action is published for that
head, and a hold that repeats escalates to the accountable owner. An evidence
hold is never an authorization, and `ADOPT_EXISTING_SOURCE_PR` is no longer a
dispatching action anywhere in the worker.

### Durable evidence contract

A producer publishes its evidence under its own role in the existing
append-only table. Nothing is inferred from the existence of a row.

```jsonc
// role=independent_qa, qa_decision=PASS, head_sha=<exact head>
"tests": [{
  "amrt_role": "INDEPENDENT_QA",
  "amrt_state": "ROUTED",
  "actor": "<qa actor, distinct from the implementer>",
  "negative_regression_pass": true,
  "evidence_refs": ["..."],
  "amrt_evidence": {"qa": {
    "actor": "...", "head_sha": "<40 hex>", "decision": "PASS",
    "negative_regression_pass": true, "receipt_ref": "..."
  }}
}]
```

```jsonc
// role=release_verification
"amrt_evidence": {"release": {
  "actor": "...", "authorized": true,
  "merge_sha": "<40 hex>", "check_run_ref": "...", "receipt_ref": "..."
}}
```

```jsonc
// role=release_verification, after deployment and readback
"amrt_evidence": {"production": {
  "focused_tests_pass": true, "regression_tests_pass": true, "ci_green": true,
  "security_authorized": true, "independent_review_approved": true,
  "independent_qa_approved": true, "release_authorized": true,
  "production_db_identity_verified": true, "action_acceptance_pass": true,
  "persistence_readback_pass": true, "reconciliation_pass": true,
  "terminal_states_concordant": true,
  "reviewed_head_sha": "...", "ci_sha": "...", "review_sha": "...",
  "authorized_merge_sha": "...", "deployed_sha": "...", "action_sha": "...",
  "action_run_id": "...", "persistence_run_id": "...", "reconciliation_run_id": "...",
  "implementation_actor": "...", "review_actor": "...", "qa_actor": "...",
  "root_cause_evidence": "...", "release_receipt_ref": "..."
}}
```

`cycle_evidence_from_ledger()` assembles these blocks into loop evidence; the
change class comes from the admitted manifest row. The loop forces
`can_execute=false` and `V17_TERMINAL_REDUCER` regardless of what a caller
supplies. QA and Release blocks override the corresponding fields of a
candidate production block, so a closure receipt cannot assert an approval its
own QA verdict denies. A candidate closure receipt with no independent QA block
can never certify, and the reviewed, CI and review SHAs must each equal the
head QA signed — an internally consistent chain over a different commit is
still refused.

### Who publishes those blocks

Until now nothing did: `cycle_evidence_from_ledger()` had no producer, so the
loop could name `REQUEST_INDEPENDENT_QA` or `AWAIT_AUTHORIZED_RELEASE` but never
leave them. `amrt_evidence_producer.py` is the producer for the QA and Release
blocks, and it decides nothing. On every run the worker republishes what the
existing check path already decided at the bound head:

- `qa` — the independent QA App's own successful check run for
  `WOW Independent QA exact-head` at that exact head, with every ruleset
  required regression green at the same head. The App identity is pinned from
  the public `vars.WOW_QA_APP_ID`; a same-named check published by any other
  integration is refused, never read as this role's verdict.
- `release` — an actual merge of that same head into protected `main`, after
  that head's Release Authority check passed. `merge_sha` is the real merge
  commit. The Release check publishes `merge_or_release_authorized: false` by
  design, so its pass is never republished as release authority: an unmerged
  head, a head merged without independent QA at that head, a merge whose base
  is not `main`, or a Release App configured as the same App as QA (authority
  confirming its own QA is not independent) produces no Release block at all.
  The Release check must also have completed no later than `merged_at`, and
  `check_run_ref` names that exact run. Check-runs are read with
  `filter=latest`, so a re-run started after the merge would otherwise replace
  the run that gated it and be republished as pre-merge authority. The ruleset
  proves the check was required, not that the run being read is the one that
  was required. A post-merge re-run no longer has a pre-merge pass to fall back
  on, so the head stays unpublished rather than authorized.

Each block is written once per head, as its own append-only row under its own
role; a block already durable at that head is not rewritten. Nothing that is
not a pass is published. The refusal is a typed code (`AMRT_QA_EVIDENCE_*`,
`AMRT_RELEASE_EVIDENCE_*`, `AMRT_RELEASE_NOT_MERGED`) printed as
`AMRT_EVIDENCE_HELD:<code>`, so absence stays absence — which the loop already
reads as "not yet signed". The QA and Release check workflows themselves are
unchanged and receive no credential; the producer runs where the existing AMRT
worker already holds the ledger writer.

A merge also closes the source PR, so it leaves the open-PR inventory. The
worker therefore resumes the delivered head from the row it published at that
head (`pr_number` + `head_sha`), read through the loop's own extraction rule so
only a block published under the QA role can resume it, and binds that same
typed delivery target to the cycle as `merged`. Without that, a merged repair
re-dispatches instead of proving release and production. The resumed head must
equal the merged PR's immutable head; a moved head is a typed hold.

The `production` block is still unpublished by anything. The producer advances
the loop to `COMPLETE_PRODUCTION_PROOF`; reaching
`CLOSE_WITH_INDEPENDENT_PROOF` additionally needs the post-deploy reads
(deployed SHA, Action acceptance, persistence readback, reconciliation)
published under `RELEASE_VERIFICATION`. That is a separate producer and is not
claimed here.

Both inventory reads are bounded and refuse rather than truncate: the open-PR
inventory is paged up to ten pages and raises
`AMRT_OPEN_PR_INVENTORY_NOT_EXHAUSTIVE` if it cannot be exhausted, and the ledger
read keeps the newest 50 rows for the incident and raises
`AMRT_LEDGER_READ_NOT_EXHAUSTIVE` beyond that.

There is exactly one definition of "an existing PR for this incident" and one
definition of "bindable". The resident supervisor, the worker's resolver step and
the operating loop all read the same `/pulls?state=open` inventory filtered by
the `Incident: #N` body marker, and all three apply `repair_refusals`. The loop
therefore cannot print `ADOPT_EXISTING_SOURCE_PR` for a PR the worker would
refuse, and the `bindable_source_prs` field it consumes is populated by the
worker on every cycle rather than being an unused hook.

The trust-root policy is resolved from an explicit repository root derived from
the module's own location (`REPO_ROOT`), never from the process working
directory. A cycle started inside `artifacts/wow-engine` previously resolved an
empty guard list, which made declared roots such as
`artifacts/wow-engine/github_actions_oidc.py` look repairable. An unresolvable
policy now refuses every path (`PR_TRUST_ROOT_POLICY_UNAVAILABLE`) instead of
degrading to "no protected paths". `render.yaml` is now a declared security trust root
(`DECLARED_SECURITY_TRUST_ROOTS`). The policy's workflow reference scan only
discovers paths carrying an `artifacts/`, `scripts/`, `.agents/` or `.github/`
prefix, so a root-level deploy manifest has to be declared explicitly. With the
declaration in place, the AMRT binding predicate, the ChatGPT worker's staged
diff guard and its pre-checkout PR file inventory all refuse a PR touching
`render.yaml`. Declaring it enlarges `governance_trust_roots`, so the two new
AMRT modules and `render.yaml` are recorded in both `.github/CODEOWNERS` and
`CODEOWNERS.proposed`; the owner-coverage checks are what caught the omission.

---

## 5. One deliberate priority trade-off

The manifest now orders #1021 and #2136 ahead of #1388, a live production OOM.
That is a routing decision requested in the audit this work answers: the
autonomy and trust-root failures are what prevent every other P0 from closing
without manual prompting. It changes only which admitted incident the single
existing writer picks up first; it changes no gate, no probability and no
release authority. If the owner prefers #1388 first, moving those two rows'
`priority_rank` restores the previous order with no code change.

## 6. Explicitly unchanged

- No new worker, scheduler, daemon, queue, database, table or credential.
- No probability, calibration, qualification or publication change.
- No self-approval: `handoff_to_existing_receipt` still refuses
  `FIXED_AND_VERIFIED`, and closure still names `INDEPENDENT_VERIFICATION`.
- No weakening of CI, CODEOWNERS, security or release gates.
- `can_execute=false` and `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true`
  remain authoritative everywhere.

If a live run returns `ESCALATE_OWNER_TRIAGE`, the correct response is an owner
decision on the named blocker — not a bypass of the gate that produced it.
