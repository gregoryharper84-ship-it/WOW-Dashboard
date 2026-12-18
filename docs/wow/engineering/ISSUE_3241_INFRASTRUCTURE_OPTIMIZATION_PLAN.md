# Issue #3241 — Infrastructure Stabilization & Restoration-First Scout Optimization

- **Status:** Source-only Chunk 1 implementation ready for exact-head review (no DB mutations, no cron changes, no production settings changes, no extra spending).
- **Governance:** `can_execute=false`, `probability_publishable=false`, `V17_TERMINAL_REDUCER` preserved.

## Live Read-Only Diagnostic Baseline (Verified 2026-12-17 / 2026-12-18 UTC)

- `pg_stat_statements` reset window: `2026-10-29 15:06:50 UTC` (~49 days cumulative).
- Existing compaction state: `COMPLETE_WITH_DEFERRED_LINKS` (completed `2026-12-11 14:39 UTC`; 3,450,082 observations compacted, 0 unmatched; 1,000 links compacted, 0 unmatched). Compactor is **not** duplicated or blindly restarted.
- Live `EXPLAIN` on `public.wow_d1_training_rows` (`WHERE sport='NHL' AND model_family='NHL_REGULAR_SEASON_LOGISTIC_V1' AND feature_schema_version='NHL_REGULAR_SEASON_FEATURES_V1' ORDER BY training_row_id LIMIT 1000 OFFSET 5000`):
  - Uses `wow_d1_training_rows_ncaaf_spread_lookup_idx` on `(sport, model_family, feature_schema_version, official_event_id)` and performs an in-memory `Sort (Sort Key: training_row_id)` + `OFFSET` discard on every page.

## Source-Only Optimizations Implemented

1. **D1 Frozen-Corpus Keyset Pagination + Bounded Immutable Cache** (`artifacts/wow-engine/v17/candidate_certification_evidence.py`)
   - Replaces `OFFSET` `.range(offset, offset + 999)` with keyset pagination `.gt("training_row_id", last_id).order("training_row_id").limit(1000)` (with automatic `.range()` fallback only for legacy mocks).
   - Adds a bounded LRU cache (32 entries) over append-only frozen corpora keyed by `(db_id, sport, league, model_family, feature_schema_version, corpus_bound)`, returning isolated dict copies so callers cannot mutate cached rows.
   - **Measured reduction (deterministic benchmark, 2,350 rows x 10 replays):** 3 queries vs 30 queries (**90.0% query reduction**, zero `OFFSET` scans).

2. **Scout `source_snapshots` & `candidate_source_links` Batch + Cross-Poll No-Op Avoidance** (`artifacts/wow-engine/v17/scout_brain_persistence.py`)
   - Deduplicates shared snapshots within a `persist_handoff` batch and across consecutive polls via a bounded LRU signature cache while **strictly preserving earliest `observed_at` chronology** (writes through whenever an earlier `observed_at` or changed payload/status/code arrives, and uses `least(existing.observed_at, excluded.observed_at)` in SQL).
   - **Measured reduction (10 candidates sharing a snapshot + repeat poll):** 1 write vs 10 writes within batch (**90.0% write reduction**), 0 writes on unchanged repeat poll (**100% no-op skip**), while earlier timestamps still write through.

3. **Scout Handoff Worker Adaptive Idle-Claim Backoff** (`artifacts/wow-engine/v17/scout_handoff_queue.py`)
   - Replaces fixed 2.0s idle polling (`1,921,420` cumulative calls over ~49 days) with `AdaptiveIdleClaimBackoff` (`2s -> 4s -> 8s -> 16s -> 30s` cap), resetting immediately to `2s` upon job claim or `wake_event` notification.
   - **Measured reduction (1-hour idle window):** 124 claim polls vs 1,800 fixed-2s polls (**93.1% polling reduction**) with zero added latency on active work.

## Non-Executed DDL Proposal (Requires Separate Owner Approval Before Any DB Execution)

```sql
-- DO NOT EXECUTE WITHOUT SEPARATE OWNER APPROVAL (#3241 Chunk 2/3)
-- Eliminates Sort(training_row_id) during keyset pagination on frozen corpus reads:
CREATE INDEX CONCURRENTLY IF NOT EXISTS wow_d1_training_rows_keyset_corpus_idx
  ON public.wow_d1_training_rows (sport, league, model_family, feature_schema_version, created_at, training_row_id);
```
