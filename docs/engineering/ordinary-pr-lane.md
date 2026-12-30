# Ordinary PR lane

Ordinary PRs can merge themselves through the existing Morning-Green coordinator, `wow-v17-morning-green-continuation` (added in #2753). There is no separate controller and no GitHub native auto-merge.

## Opt in

Put these lines in the PR body, each on its own line:

```
WOW-Ordinary-Auto-Merge: true
WOW-Change-Class: A
Incident: #<issue number>
```

- Use `WOW-Change-Class: B` for probability-adjacent infrastructure.
- Class C, trust-root and owner-approval PRs never use this lane.
- The `Incident:` line is what the QA check reads.

## What must hold at the exact head SHA

1. A diff guard (`v17/ordinary_merge_guard.py`, run from protected `main`) finds nothing that contradicts the declared class. It denies a PR that contains any of the following:
   - trust-root paths: `.github/**`, `.agents/**`, `.claude/**`, `render.yaml`, and agent instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`);
   - paths in `.github/morning-green-protected-paths.txt`;
   - file names about release, review, merge, deploy, auth, model, calibration, specialist, terminal, threshold, challenger or migration;
   - any change-impact gate beyond base regression;
   - a deleted test;
   - 300 or more files.
2. These five checks pass:
   - WOW required-three regression
   - WOW governed probability backend
   - WOW additional required regression
   - WOW Independent QA exact-head
   - WOW Release Authority exact-head
3. The branch is current: `mergeable_state` is `clean`.

The coordinator merges with `--match-head-commit`, then re-dispatches `main` CI so the required-checks deployer ships the result.

## What the lane decides

The guard can only deny. An ordinary PR it denies can still be merged by an agent under V27.

The lane trusts the author's declared class, the same way a manual agent merge does. It catches only the contradictions it can detect.

## Close the incident automatically

After the merge, the release verifier can mark a Class A or B repair `PRODUCTION_VERIFIED`, and the closure controller then closes the incident. Put `Terminal-Closure-Autonomous: true` in the PR body, and this line in a **commit message** of the PR:

```
Acceptance-Proof: #<incident> | <workflow>.yml | <job name> | <RECEIPT_IT_PRINTS>
```

Example: `Acceptance-Proof: #1152 | wow-v17-post-deploy-verification-orchestrator.yml | Verify production NCAAF spread forward shadow | SPREAD_FORWARD_PRODUCTION_CANARY_PASS | 12`

- The proof must be a production check that fails while the defect exists. The verifier cannot judge that; the author and reviewer must.
- The commit message is used because it is fixed by the reviewed head SHA. A proof in the PR body is ignored, since a body can be edited after the merge.
- The incident must be the one in the PR body. Program incidents such as #1021 are never closed this way.
- The receipt is one capitalized token that the job prints only on success. A green job is not enough.
- The optional last number is how many consecutive passes are needed (1 to 24, default 1).
- Only runs on code that contains the merge, started after it is seen live, count. The newest one must pass and be under 24 hours old.
- The generic nightly engineering scan is not accepted.

It also needs the diff guard above, no change to a governance trust root, Independent QA at the exact head, one named incident without a hold label, and no other open PR for that incident. Everything else waits for the owner. The rule is in `v17/release_acceptance.py`.

`can_execute=false`.
