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
- Start from `.github/pull_request_template.md`. The `wow-pr-metadata-preflight` workflow validates one canonical `Incident: #<n>` line and one `WOW-Change-Class: A|B|C` line on every PR edit. If class A/B PRs omit the ordinary opt-in, it prints a notice with the exact line to add; it never enables the lane itself.

## Keep a PR current without auto-merge

The ordinary sweep refreshes any open, non-draft same-repository class A/B PR that is behind `main` and already has all five exact-head checks green. It dispatches `wow-v17-engineering-pr-keep-current.yml` with `pr_number` and `expected_head_sha`; that workflow independently re-verifies the five checks and updates the branch with the engineering App token. It never merges or enables auto-merge. Morning-Green PRs and opted-in ordinary PRs use their existing lanes.

For any other same-repository PR (including a draft), the repository owner can dispatch the sync-only lane from protected `main`:

```
gh workflow run wow-v17-engineering-pr-keep-current.yml --ref main \
  -f pr_number=<number> -f expected_head_sha=<current-head-sha>
```

This path requires owner authorization (or fresh exact-head five-check evidence for the Actions bot), verifies the resulting head ancestry, and never merges. Agents still never push to another PR branch.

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

`can_execute=false`.
