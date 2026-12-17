# NBA W3STD source provenance inventory — 2026-12-17

Incident: #1950 · Engineering PR lane: #3200 · This packet: prospective Class B capture only.
`can_execute=false` · `V17_TERMINAL_REDUCER` · no certification claims.

## Verdict

| Lane | Status |
|---|---|
| Historical raw-byte recovery for fitted W3STD corpus | **IMPOSSIBLE** with authentic evidence available today |
| Prospective immutable corpus capture | **IMPLEMENTABLE** (this branch) |
| Model certification / `SOURCE_PROVENANCE_NOT_CERTIFIED` clear | **BLOCKED** until real archives cover a future fitted corpus |

## How the two source flags are produced today

In `artifacts/wow-engine/v17/nba_team_event_certification_replay.py`, `_corpus_replay` currently emits:

- `source_payload_raw_bytes_persisted = False` (hardcoded)
- `source_payload_hash_independently_recomputable = False` (hardcoded)

Training rows in `wow_nba_training_games` store only metadata plus `source_payload_sha256`. That digest is the SHA-256 of the canonical sorted compact JSON of the original SportsDataverse CSV row (excluding `_wow_source_observed_at`) — see `normalize_sportsdataverse_game` in `basketball_event_hydration_runtime.py`. The preimage bytes are discarded at hydration time.

PR #3200 (Class C draft on `chatgpt/nba-w3std-forward-parity-20261215`) already fail-closes `pregame_corpus_ready` unless **both** flags are true. This packet does not compete with that writer; it supplies the missing archive path those flags can eventually read.

## Exists (authentic, read-only)

| Evidence | Where | Notes |
|---|---|---|
| Settled NBA training rows + `source_payload_sha256` | Supabase `wow_nba_training_games` (validation project `iczfhsmjrrafhvcpmqhr`: 9314 settled, all SDV) | Hash without preimage ≠ independent recomputation |
| Tip times on standings games | Same table (`scheduled_start_utc`) | Validation: 3931 with tip; **0** rows with `source_retrieved_at < scheduled_start_utc` |
| Forward source-capture attestations | `wow_v17_source_capture_attestations` | Validation: 60 NBA rows / 12 events; tipoff hash receipts only |
| NBA capture observations | `wow_v17_nba_capture_observations` | Validation: 2164 rows / 94 events; timing evidence, not training-row preimages |
| Feature payload hashes | `wow_nba_pregame_feature_rows` | Reconstructable features ≠ source raw bytes |
| Fantasy-score raw body cache pattern | `wow_fantasy_score_source_cache` | Reusable schema pattern; not NBA team-event training |
| #3200 fail-closed gate + expression tests | PR #3200 head | Preserves `SOURCE_PROVENANCE_NOT_CERTIFIED` |

## Missing (blocks certification)

| Missing item | Why it matters |
|---|---|
| `wow_nba_training_attestation_receipts` | Dedicated tipoff/settlement table absent (`to_regclass` null) |
| Immutable source **preimage** archives covering W3STD games | Without bytes, `source_payload_*` flags stay False |
| Official settlement attestation receipts for training corpus | Capture store has tipoff only |
| Pretip historical retrievals | Cannot be invented retroactively; validation pretip_retrieval = 0 |
| Repo `data/source_snapshots` NBA archives | Only WNBA schedule snapshot present under `data/source_snapshots/` |

## Prospective capture plan (this PR)

1. Add insert-only table `wow_nba_team_event_source_payload_archives` (migration candidate; **not applied** by this agent).
2. Persist exact UTF-8 preimage bytes that produce `source_payload_sha256` at NBA SDV hydration time when the table exists.
3. Certification replay reads archives and sets the two flags True **only** when every corpus game has a matching byte+hash proof; otherwise both stay False and `SOURCE_PROVENANCE_NOT_CERTIFIED` remains.
4. A new W3STD fit after archives mature can clear provenance; the existing `…133444Z` artifact stays immutable and is not backfilled.

## Separation of readiness

```text
MERGE_READY (engineering / #3200 Class C plumbing):
  candidate binding, windowed corpus reader, fail-closed provenance gate,
  insert-time holdout notes for NEW artifacts — awaiting hosted CI + review.

CERTIFICATION_BLOCKED (provenance):
  SOURCE_PROVENANCE_NOT_CERTIFIED until authentic raw bytes + independent
  hash recomputation + tipoff/settlement attestations cover the fitted corpus.
```
