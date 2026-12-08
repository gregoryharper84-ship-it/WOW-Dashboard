# Scout History Snapshot Compaction Implementation Plan

> **For agentic workers:** Execute this plan inline in the isolated branch; use test-driven development and verify each task before advancing.

**Goal:** Stop the Python Scout persistence writer from duplicating full market evidence in `candidate_history.snapshot` while preserving the complete evidence in the existing normalized evidence tables.

**Architecture:** Match the already-deployed Edge Function contract: candidate history stores research metadata, evidence row count, and references to `observations`, `source_snapshots`, and `candidate_source_links`. Full market evidence remains unchanged in those three tables. The Python writer must not mutate the input row.

**Tech Stack:** Python, psycopg, pytest, GitHub Actions.

**Spec:** `artifacts/wow-engine/v17/supabase/functions/wow-v17-scout-brain-persist/index.ts` — `candidateWithoutEvidence` and the `historySnapshot` construction in `persistCandidates`.

## Global Constraints

- Preserve all full evidence in `observations.evidence_value`, `source_snapshots.payload`, and `candidate_source_links`.
- Keep research history metadata and evidence references in `candidate_history.snapshot`.
- Keep `probability=null` and `can_execute=false`.
- Do not delete, rewrite, or migrate existing database records.
- No new paid resources, no production deployment, no model or calibration changes.

## Review Focus

- A row with a single evidence object and a row with an evidence list both report the exact evidence count.
- Missing or malformed evidence produces a count of zero and does not fail persistence.
- An evidence slice must not leak into history metadata.
- The original input row and its nested evidence remain unchanged.
- Full evidence remains present in normalized observation and source-snapshot write parameters.

---

### Task 1: Align Python candidate-history persistence with the Edge contract

**Files:**
- Modify: `artifacts/wow-engine/v17/scout_brain_persistence.py`
- Test: `artifacts/wow-engine/test_v17_scout_brain_provenance.py`

**Interfaces:**
- Produce `candidate_history_snapshot(row: dict[str, Any]) -> dict[str, Any]`.
- Preserve the existing `persist_handoff` return contract and SQL schema.

- [ ] **Step 1: Write the failing persistence test.** Assert that the stored history JSON omits `market_evidence` and `evidence_slice`, retains candidate metadata, adds the evidence count/reference, and keeps full evidence in observation/source-snapshot parameters.
- [ ] **Step 2: Run the focused test and confirm it fails because the current history insert still contains full evidence.**
- [ ] **Step 3: Implement the minimal helper and use it only for the history snapshot parameter.**
- [ ] **Step 4: Run the focused test, then the complete WOW engine Python test suite.**
- [ ] **Step 5: Commit the verified change and open a PR linked to existing issue #1775.**

