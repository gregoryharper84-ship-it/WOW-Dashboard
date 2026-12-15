# WOW V17 — Lean Deployment V4

**Migration:** WOW-V17-DEPLOY-V4-20261103  
**Status:** WORKING_NOT_COMPLETE until exact-head CI, authorized admin cutover, merge, two-service live readback and SIRT/product acceptance.  
**Owners:** WOW Engineering + AMRT (source and delivery), repository owner (ruleset/Render configuration and protected merge), SIRT (independent production verification), Betting Intelligence (model/output acceptance).

## Verified baseline — November 3, 2026 (historical; Render triggers superseded 2026-11-25)

Live GitHub ruleset #24907422 is ACTIVE and presently enforces seven App-pinned contexts, strict base-up-to-date policy, PR-only, no deletion/non-fast-forward and no bypass actors.

Live Render contradicts the intended blueprint and the old API deploy controller:

| Role | Render service | Actual live auto-deploy |
|---|---|---|
| web | srv-da7sa9gu01pc73brt80g | commit |
| worker | srv-dapkbc0473hc73c1978g | off |

Both services were read back LIVE on SHA 3fbc4c5de96513a3a723b20cfcee962f0aaee368, but with different deployment triggers. `render.yaml` then declared `checksPass` for both, which is no longer the topology (see the update below). The historical `wow-v17-render-production-deploy.yml` is an additional API writer candidate, but its release journal deliberately refuses POST without independently attested credential scope and auto-deploy off. Never flip that hard hold to PASS or claim the API controller deployed the live services.

### Topology update — 2026-11-25

Native Render `checksPass` auto-deploy was retired (owner-approved redesign chunk 1, 2026-11-20; `render.yaml` native auto-deploy `off` from 2026-11-25). All four services in `render.yaml` now declare `autoDeployTrigger: "off"`, and the single production deploy writer is `.github/workflows/wow-v17-required-checks-deploy.yml` (`v17.required_checks_deploy`): once `wow-verify`/`wow-engine-verify` complete on `main`, it requires the three ruleset-required checks green on the exact current `main` SHA and no existing deploy of it, then POSTs one deploy per service and requires both LIVE on that SHA plus health.

The trigger readings in the table and paragraph above are the November 3 historical baseline only. The live service settings (`srv-da7sa9gu01pc73brt80g` web, `srv-dapkbc0473hc73c1978g` worker) still require independent readback; Git state does not prove production state. `wow-v17-render-production-deploy.yml` remains in the tree as the legacy web-only controller and is not the active writer; its release journal still refuses POST without independently attested credential scope.

## New architecture

**Source PR → exact-head GitHub regression/QA/Release checks → protected owner merge → `wow-v17-required-checks-deploy` POSTs one deploy per service once the three required checks are green on the exact `main` SHA → GET-only exact-SHA readback → SIRT acceptance → Betting Intelligence product acceptance.**

There is no Claude/Gemini security-review requirement and no trusted-governance artifact requirement in the target architecture. The migration is a conscious reduction of semantic assurance for a single-owner repository; it never manufactures an independent review PASS.

### Five pinned required checks

| Context | Expected GitHub App ID |
|---|---:|
| WOW required-three regression | 15368 |
| WOW governed probability backend | 15368 |
| WOW additional required regression | 15368 |
| WOW Independent QA exact-head | 5245832 |
| WOW Release Authority exact-head | 5245853 |

Remove ONLY:
- `Trusted exact-head engineering governance` (15368)
- `WOW Independent Security Review` (5245832)

Keep PR-only protection, strict exact-head base-policy, no bypass actors, signed provenance and all meaningful security-negative tests. P-class changes remain owner-authorized; automatic Morning-Green merging is limited to its existing restorative scope/changed-file guard.

### One live Render deployment mechanism

Both Render services must be explicitly PATCHed and independently read back to `autoDeployTrigger=off`, `branch=main`, canonical repo; the deploy itself then comes only from `wow-v17-required-checks-deploy`. The historical API deploy controller must be disabled as a workflow so it cannot compete with that single writer. Merely editing `render.yaml` or disabling the controller without inspecting the two actual service settings is not acceptance.

The new `wow-v17-lean-production-readback.yml` observes a genuine successful `wow-verify` run on protected main, then reads BOTH Render service configurations and their exact LIVE commits; it never calls POST/PATCH or asserts `production_verified=true`. It emits `PENDING_SIRT_INDEPENDENT_ACCEPTANCE` even when SHA/health match. Missing settings, stale main, foreign source run, partial web/worker parity and health failures emit typed HOLD.

SIRT independently verifies both deploy IDs and LIVE commits, production critical logs, genuine behavior, canaries, persistence, scorer/Action receipts and rollback readiness. Model publication is still separately controlled by certified fitted specialists and `V17_TERMINAL_REDUCER`.

### Optional main-scoped observers stay off the deploy gate

`schedule` and `workflow_run` workflows execute against the protected `main` tip, so GitHub attaches their job check runs to that SHA. **Historical, until 2026-11-25:** Render's `checksPass` trigger waited for a terminal successful conclusion of every check on the SHA it deploys, so an optional autonomous observer that ended red blocked deploys of already-merged commits it never touched (incident #2422). That trigger is retired and is not part of the current gate.

**Current gate:** `wow-v17-required-checks-deploy` evaluates exactly the three ruleset-required checks — `WOW additional required regression`, `WOW governed probability backend`, `WOW required-three regression` — on the exact current `main` SHA, and only their latest GitHub Actions (App 15368) run. `v17.required_checks_deploy.required_checks_state()` ignores every other check run and never counts another App's run, so a red optional observer can no longer block a deploy. A required check that is missing or still in progress yields `REQUIRED_CHECKS_PENDING_NO_DEPLOY`; any other conclusion yields `REQUIRED_CHECKS_FAILED_NO_DEPLOY`; neither POSTs a deploy.

The rules below stay binding even without the `checksPass` gate: they keep optional-observer check evidence truthful about the operation that owns it, and the regression contract pins them.

Rules for every non-authoritative observer (Scout persistence resume, Engineering adoption/repair discovery and writer, read-only readback):

- its check must conclude `success`; a genuine typed failure remains a FAIL/HOLD on the operation and source identity that own it, recorded in `$GITHUB_STEP_SUMMARY`;
- `jobs.<job_id>.continue-on-error` is not sufficient: the job check run still concludes `failure`. Every step of an optional observer job must be isolated with step-level `continue-on-error: true`;
- isolation may not create an action: steps that need a resolved source/target are guarded so no writer dispatch, comment, label, or adoption runs on empty input;
- never synthesize a receipt, promote a superseded or foreign target, cancel a required check, drop an unrecoverable row, or re-enable the retired API deploy controller;
- required merge gates (`wow-verify`, `wow-engine-verify`) and the protected contexts stay fail-closed and are never blanket-isolated.

The regression contract is `artifacts/wow-engine/tests/test_v17_optional_observer_checkspass_isolation.py` (its filename predates the retirement); a new optional observer must be added to its job list before it is enabled. Implemented by PR #2608 (FIX-2026-11-11-001).

## Coordinated cutover, owner-authenticated

1. Freeze the exact PR #2417 SHA and require the three native GitHub regressions PASS. Verify relevant security-negative tests and no unresolved hard findings. Do not trigger paid review.
2. Preserve live ruleset and Render web/worker setting backups. Generate the exact deterministic ruleset payload with `artifacts/wow-engine/v17/lean_release_ruleset_migration.py`; it refuses unknown ruleset drift. No apply mode exists in this planner.
3. Confirm BOTH Render services are PATCHed to `autoDeployTrigger=off` (setting only that field), verify the GET response for both, and confirm `wow-v17-required-checks-deploy` is enabled. The deploy is that workflow's POST once the three required checks are green on the exact current `main` SHA, not a native Render trigger. Render's Update Service API states that configuration changes do not themselves deploy.
4. Apply the exact seven-to-five protected GitHub ruleset via the authenticated repository-admin PUT API; immediately verify the five App-pinned contexts using `--verify-target`. Keep all other protections.
5. Set `WOW_QA_INDEPENDENT_REVIEW_ACTIVE=false`, `WOW_QA_ZERO_CREDIT_MODE=true` in repository AND any overriding `wow-qa` environment. Disable `wow-v17-simple-security-review.yml`, `wow-v17-trusted-governance-gate.yml`, `wow-v17-existing-pr-governance-review.yml`, the competing old `wow-v17-render-production-deploy.yml`, and the nonrequired paid `wow-v17-release-production-verification-agent.yml` after confirming native settings. The new GET-only observer must not turn an early Render PENDING into a failing branch CI check (it records a typed receipt and stays nonblocking). Do not delete historical artifacts.
6. Mark PR ready; obtain all five actual checks at final source SHA, verify no blocking findings, and perform the owner's exact-head protected merge. Never override missing/failed checks.
7. Verify the effective main SHA, GitHub push CI, BOTH Render LIVE deploy SHAs and IDs, read-only observer receipt, two canary cycles, worker behavior and real Action receipts. SIRT independently accepts. `COMPLETE` requires that independent proof; CI green alone is not production or model completion.

The owner-admin cutover helper shipped separately in the conversation performs readback and preflight before administration mutation; it does not place wagers or certify outcomes. It requires an exact-head explicit owner opt-in and valid Render credential.

### Failure and rollback

Any failed native required check, missing or foreign App, real security finding, stale PR head, render-service identity mismatch, wrong/live SHA or uncertain API response causes SAFE_HOLD. Keep before/after JSON and original settings for authorized rollback. Do not issue an untracked duplicate Render POST or force a merge.

If cutover fails after changing service settings but before GitHub ruleset acceptance, leave deployments in CI-gated safe hold and escalate the concrete stage. If ruleset has been changed but source cannot be approved, do NOT claim V4 activated; preserve live five-check protection and record the missing owner/QA/Release condition. Restoring seven checks is a separate authenticated owner decision.

**Invariant:** `can_execute=false`; `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true`; `V17_TERMINAL_REDUCER` sole probability terminal authority; SIRT read-only and never a deployer.
