# WOW SIRT acceptance packet — protected `main` `db5e6b7c` (2026-11-08)

**Status: EVIDENCE RECORDED — NOT ACCEPTED.**
The production readback receipt is bound below, but it is observation, not SIRT
acceptance. No independent signature exists yet, so this packet deliberately
leaves the deployment terminal at `PENDING_SIRT_INDEPENDENT_ACCEPTANCE`. The
implementing agent cannot sign its own release; signing here would manufacture
the one factor this repository reserves for independent parties.

```text
bound_sha                     = db5e6b7c8e97079dc52ede0e36cc2b0e6e5bbc8c
status                        = EVIDENCE_RECORDED_PENDING_INDEPENDENT_ACCEPTANCE
terminal                      = PENDING_SIRT_INDEPENDENT_ACCEPTANCE
independent_verification      = NOT_PERFORMED
production_acceptance_lanes   = PASSED_ENGINEERING_NOT_INDEPENDENT
production_verified           = false
can_execute                   = false
terminal_authority            = V17_TERMINAL_REDUCER
```

## Bound identity

| Field | Value |
| --- | --- |
| Source PR | #2523, 3 commits, 10 files, +537/−4 |
| Merge commit | `db5e6b7c8e97079dc52ede0e36cc2b0e6e5bbc8c` (parents `12d8e65e` + `f3115b9f`) |
| Merge method | merge commit after exact-head required checks |
| Engineering incident | #2422 |
| Protected ruleset | #24907422, active, no bypass actors |
| Required checks | WOW Independent QA exact-head (5245832), WOW Release Authority exact-head (5245853), WOW additional required regression, WOW governed probability backend, WOW required-three regression (15368) |

## Machine evidence, observed 2026-11-08

| Evidence | Observation |
| --- | --- |
| Release admission on `db5e6b7c` | 7 runs: 5 `success`, 2 neutral `skipped` (`--neutral-if-superseded --neutral-if-draft-target`), 0 failures |
| `wow-engine-verify` on `db5e6b7c` | shards 0–3, durable Agent Runtime integration, Render/Action contracts, governed probability backend all `success` |
| Deployment-truth job `128640154104` | `BOTH_SERVICES_LIVE_SHA_CONTAINED_IN_MAIN`; observed web+worker at `12d8e65e`, lag 4; `production_verified: false`, `can_execute: false` |
| Orchestrator run `42542393564` | readback `success`; spread-forward, spread-certification, priority-props and golden-full-slate `skipped` as already accepted for the same SHA and deploy IDs; receipt reconciliation `success` |
| Readback workflow `42451502788` (job `128641501478`) | `success`; receipt below |
| Closure evaluator input | `docs/wow/engineering/evidence/WOW_SIRT_CLOSURE_RECEIPT_db5e6b7c_20261108.json`, checked in, URL refs, replayable |
| Web service `srv-da7sa9gu01pc73brt80g` | live `db5e6b7c8e97079dc52ede0e36cc2b0e6e5bbc8c`, deploy `dep-dbo0k97avr4c73aubphg` |
| Worker service `srv-dapkbc0473hc73c1978g` | live `db5e6b7c8e97079dc52ede0e36cc2b0e6e5bbc8c`, deploy `dep-dbo0k97avr4c73aubr90` |
| Public health | `/health/live` HTTP 200; `/health` and `/governance` return `deployed_sha: db5e6b7c…` |

The readback is strict rather than a health ping: `classify_readback` requires a
unique `live` deploy per service whose commit **equals current `main`**, with
`branch=main`, canonical repo and `autoDeployTrigger=checksPass`; any mismatch,
extra live deploy, stale main or non-200 health raises a typed HOLD and the job
exits non-zero. It still reports `PENDING_SIRT_INDEPENDENT_ACCEPTANCE` when
SHA and health match (see `WOW_V17_LEAN_RELEASE_V4_20261103.md`).

Verbatim receipt:

```json
{"can_execute": false, "health_live": "HTTP_200", "model_ready": "UNVERIFIED", "observed_main_sha": "db5e6b7c8e97079dc52ede0e36cc2b0e6e5bbc8c", "production_verified": false, "status": "WEB_WORKER_LIVE_SHA_AND_HEALTH_OBSERVED", "target_sha": "db5e6b7c8e97079dc52ede0e36cc2b0e6e5bbc8c", "terminal": "PENDING_SIRT_INDEPENDENT_ACCEPTANCE", "web_deploy_id": "dep-dbo0k97avr4c73aubphg", "worker_deploy_id": "dep-dbo0k97avr4c73aubr90"}
```

## What this packet does not establish

- SIRT acceptance or independent verification. The readback is produced by the
  delivering system, so it cannot verify itself.
- Independent production acceptance. The orchestrator's engineering lanes did
  pass for this deployment: later runs of
  `wow-v17-post-deploy-verification-orchestrator.yml` dedupe them only when a
  prior successful run observed the same SHA **and** the same web/worker deploy
  IDs. That workflow states lane success is not production approval, and no
  SIRT signature is bound here.
- Model readiness, calibration, product acceptance or `production_verified=true`.
- Any execution authority. `can_execute=false` throughout.

## Formal closure evaluation

`assess_class_a_closure` was run on a receipt built from the evidence above with
`production_acceptance_status=ENGINEERING_LANES_PASSED_NOT_INDEPENDENT`,
`independent_verification_status=NOT_PERFORMED` and
`independent_verifier=NOT_ASSIGNED`. It returns `CLOSURE_BLOCKED`, not a
pending-terminal pass:

```json
{
  "blockers": [
    "INDEPENDENT_VERIFICATION_EVIDENCE_REF_MISSING",
    "INDEPENDENT_VERIFICATION_NOT_PASS",
    "INDEPENDENT_VERIFIER_MISSING",
    "PRODUCTION_ACCEPTANCE_EVIDENCE_REF_MISSING",
    "PRODUCTION_ACCEPTANCE_NOT_PASS"
  ],
  "can_execute": false,
  "closure_eligible_for_independent_review": false,
  "status": "CLOSURE_BLOCKED",
  "terminal_authority": "V17_TERMINAL_REDUCER"
}
```

The evaluator input is checked in, so the blockers above can be regenerated
from a clean checkout with no locally built receipt:

```bash
cd artifacts/wow-engine
python3 -c 'import json,sys; from v17.sirt_assurance import assess_class_a_closure; print(json.dumps(assess_class_a_closure(json.load(sys.stdin)), indent=2, sort_keys=True))' \
  < ../../docs/wow/engineering/evidence/WOW_SIRT_CLOSURE_RECEIPT_db5e6b7c_20261108.json
```

The checked-in receipt records the certified head `f3115b9f`, base `12d8e65e`
and merge/deployed revision `db5e6b7c`, with URL refs for diagnosis, tests,
review, certification, merge and deployment resolved in the table below. It
holds no production-acceptance or independent-verification evidence ref, sets
`independent_verifier` to `NOT_ASSIGNED`, `production_acceptance_status` to
`ENGINEERING_LANES_PASSED_NOT_INDEPENDENT` and
`independent_verification_status` to `NOT_PERFORMED`. Those empty independent
fields are what produce the five blockers, so the replay cannot report a pass
until an independent party supplies them; populating them from this packet
would be the self-certification it refuses. Use `python` in place of `python3`
only where that name already resolves to Python 3.

## Evidence ref resolution

Every evaluator ref is a URL, not a label. Each was re-read on 2026-12-07:

| Receipt field | Ref | Observable at that URL |
| --- | --- | --- |
| `diagnosis_evidence_ref` | https://github.com/gregoryharper84-ship-it/WOW-Dashboard/issues/2422 | Open P0 incident on the `checksPass` deploy gate; the incident identity the admission required |
| `tests_evidence_ref` | https://github.com/gregoryharper84-ship-it/WOW-Dashboard/actions/runs/42451048249 | `wow-engine-verify` on push to `main` at `db5e6b7c`, `success`, 05:30:40Z–05:33:33Z |
| `review_evidence_ref` | https://github.com/gregoryharper84-ship-it/WOW-Dashboard/pull/2523 | The source PR, head `f3115b9f`, merged as `db5e6b7c` |
| `certification_evidence_ref` | https://github.com/gregoryharper84-ship-it/WOW-Dashboard/runs/128639870107 | `WOW Release Authority exact-head` (App 5245853) on `f3115b9f`, `success` at 05:29:13Z, title `PASS at f3115b9f9188` |
| `merge_evidence_ref` | https://github.com/gregoryharper84-ship-it/WOW-Dashboard/commit/db5e6b7c8e97079dc52ede0e36cc2b0e6e5bbc8c | Merge commit, parents `12d8e65e` + `f3115b9f` |
| `deployment_evidence_ref` | https://github.com/gregoryharper84-ship-it/WOW-Dashboard/actions/runs/42451502788 | `wow-v17-lean-production-readback` on `db5e6b7c`, `success` at 05:37:26Z; emits the receipt above |

Two consequences the receipt now states explicitly:

- The certified head is `f3115b9f`, the exact head the App-pinned checks passed
  on, not the merge commit. The merge commit `db5e6b7c` carries the same tree,
  `b754e4bc17766ac3e6b78a7117c7b594cd1ffb0c`, so the deployed tree is the
  certified tree; the receipt therefore sets `candidate_head_sha =
  certified_head_sha = f3115b9f` and `merge_commit_sha = deployed_commit_sha =
  db5e6b7c`.
- Certification was not a single green tick. Check run `128639268701` at
  05:26:04Z was a `HOLD` (`RELEASE_QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS`,
  `RELEASE_QA_FAILED`); the incident identity was corrected and rerun
  `128639870107` passed at 05:29:13Z. Independent QA also passed on `f3115b9f`
  (check run `128639776777`, 05:28:42Z). Neither check confers production or
  SIRT acceptance.
- The certified base is contained, not merely named. `12d8e65e` is the second
  parent of `f3115b9f`; `git merge-base --is-ancestor 12d8e65e f3115b9f` exits
  0, `git rev-list --count f3115b9f..12d8e65e` is 0, and that merge landed at
  05:19:45Z, before the 05:26–05:29Z checks. Had it not been contained, the
  checks would have certified a tree that never held the base; the receipt
  would then have to record the real base and narrow certification to it.

## Signatures required before this becomes acceptance

| Role | Must independently establish | Status |
| --- | --- | --- |
| SIRT reviewer | both deploy IDs and LIVE commits, production critical logs, genuine behaviour, canaries, persistence, rollback readiness | NOT SIGNED |
| Independent Verification | exact-head test/review receipts and a verifier identity distinct from `implementation_owner` | NOT SIGNED |
| Post-deploy acceptance lanes | orchestrator lanes bound to `db5e6b7c` and its web/worker deploy IDs | PASSED (engineering); not a SIRT signature |

Until those exist, the deployment stays `PENDING_SIRT_INDEPENDENT_ACCEPTANCE`,
`production_verified=false`, `can_execute=false`, with `V17_TERMINAL_REDUCER`
as the sole terminal authority. Recording this packet does not weaken the
pending state or advance any release gate.
