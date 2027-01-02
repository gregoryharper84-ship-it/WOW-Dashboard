# Miami Weather P0 Recovery — Execution Plan

**Base:** `1b3b147b10b6d92e61effdc9ae9d9edc2a5ec284`  
**Scope:** Miami hourly `KXTEMPMIAH` only  
**Legacy PRs:** #2527 and #2528 are not merge candidates.

## Task 1 — Settlement identity tests and registry

- [x] Add tests for the five exact Kalshi index member IDs.
- [ ] Add tests for four-of-five acceptance, duplicate/unknown member rejection, incomplete status, and contributor-count mismatch.
- [x] Add contract tests that preserve `Synoptic Data` as the contract-named upstream provider while recording Kalshi as the index methodology authority.
- [x] Add migration contract tests for immutable, least-privilege station profile seeding.
- [x] Implement the station registry and structured contract identity fields.
- [x] Add a versioned migration with coordinates/elevations and explicit sensor metadata unknowns.
- [ ] Verify targeted weather tests and full repository CI.

## Task 2 — Fenced dispatch queue tests and implementation

- [x] Add tests for RPC-only claim/completion, fencing tokens, and stale-worker rejection.
- [x] Add SQL migration contract tests.
- [x] Implement queue table, global fencing-token sequence, unique active lease, atomic claim/finish RPCs, and authenticated Vault-backed cron dispatcher.
- [x] Integrate the queue path with the existing isolated cohort route without starting a second in-process writer.
- [ ] Reproduce the Worker A expiry / Worker B reclaim / Worker A completion race (database integration verification remains pending).
- [ ] Verify targeted tests and full repository CI.

## Task 3 — Acceptance and controlled rollout

- [ ] Open a clean draft PR against main.
- [ ] Obtain exact-head CI and independent QA / Release Authority acceptance.
- [ ] Apply migrations only after approval.
- [ ] Configure Vault/Render secrets only after approval; never print secret values.
- [ ] Deploy the approved SHA and read back queue, station registry, snapshots, and lease behavior.
- [ ] Keep shadow-only and `can_execute=false`; no probability publication until independent calibration certification.

## Current execution constraints

The connected GitHub capability can create isolated remote branches and PRs, but does not provide a local checkout/worktree or a local test runner. GitHub Actions is therefore the authoritative execution environment for the committed tests. Production migration/deployment actions remain gated.
