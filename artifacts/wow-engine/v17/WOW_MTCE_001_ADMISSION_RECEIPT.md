# WOW-MTCE-001 — Authenticated worker admission receipt

```text
incident_id = WOW-MTCE-001
issue = #433
kickoff = 2026-12-05
can_execute = false
terminal_authority = V17_TERMINAL_REDUCER
```

## Bug reproduced

**Symptom:** Sprint handoff recorded, then “existing automation lookup returned HTTP 404”; autonomous execution marked unverified.

**Reproduction (this Cursor cloud agent):**

1. Resolve WOW-Dashboard Cloud Agent environment id `b51c9aed-c9b1-11f1-bec7-b2318963e0b6`.
2. Call Cursor Automations `get-automation` with that same UUID.
3. Observe: `Automation not found (or not accessible to this run's principal)` — equivalent HTTP 404.

**Root cause:** The looked-up id is a **Cloud Agent environment** id, not a **Cursor Automation** UUID. No accessible Automation object exists for that id, so AutomationsService correctly returns not-found. This is not a WOW model, registry, or certification defect.

**Non-bug:** `can_execute=false` is a permanent V17 safety invariant (see `docs/wow/GENERATION_STATUS.md` and issue #433). It must not be flipped to unblock training/certification research.

## Admission decision

```text
admission_status = ADMITTED_VIA_CURSOR_CLOUD_AGENT
writer = Cursor cloud agent bc-64274399-0df6-4d87-ba42-62470ba1e77f
environment = gregoryharper84-ship-it/WOW-Dashboard (b51c9aed-c9b1-11f1-bec7-b2318963e0b6)
baseline_main_sha = 84c42ec170984d2365e15266468e11625a18f39f
working_branch = cursor/wow-mtce-001-universal-trainer-e77f
automation_lookup = NOT_REQUIRED_FOR_THIS_WRITER
duplicate_controller = false
```

Authenticated single-writer admission for this sprint proceeds through the existing Cursor cloud agent + WOW-Dashboard environment path (and existing GitHub/Render/Supabase resources). A missing Cursor Automation must not idle the inventory/training/certification work; route ongoing controller gaps to #1021 without blocking offline research receipts.

## Constraints preserved

- `$0` incremental spend
- No fabricated probability / unauthorized data / manual weight edits
- No self-certification or auto-promotion
- NFL/MLB regression fixtures remain protection-only holds in the universal adapter
- Candidate training only until governed review
