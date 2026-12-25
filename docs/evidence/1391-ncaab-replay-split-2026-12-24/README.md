# #1391 NCAAB certification replay — real historical run (2026-12-24)

Research evidence only. Nothing here certifies, promotes, publishes or deploys a model.
`can_execute=false`. No database was written: the certification adapters ran against an
in-memory fake that records the receipt it would have inserted.

## What was replayed

| | V1 result-form | V3 team-state |
|---|---|---|
| Candidate | `364ee64c-4c82-4bf2-869b-c83e63f29b98` (created 2026-11-25T16:30:24Z) | `6f0b2b57-3c0e-4c55-9d0a-5b3e7a1c2d31` (created 2026-12-23T15:45:14Z) |
| Contract | `NCAAB_RESULT_FORM_LOGIT_V1` / `SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1` / `NCAAB_TEAM_FORM_PRIOR_V1` | `NCAAB_DYNAMIC_TEAM_STATE_LOGIT_V3` / `TEAM_STATE_DYNAMIC_PRIOR_ONLY_V1` / `NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V3` |
| Inputs | 28,142 frozen rows from `wow_d1_training_rows` (read-only export, `v1_rows_export.sql`); row-set sha256 `c94d8e548dd81e07536d99fb82a849a6b909dcc40cdc4f5e6d866fa8e19a7707` | 5 season files downloaded fresh; every sha256 equals its pin |
| Candidate row | `candidate_v1_364ee64c.json` (read-only select) | `candidate_v3_6f0b2b57.json` (read-only select) |

## Checksums

Pinned runtime `NCAAB_REPLAY_RUNTIME_PY311_OPENBLAS_HASWELL_1T_V1` (Python 3.11, numpy 2.4.6,
scipy 1.17.1, scikit-learn 1.9.1, OpenBLAS Haswell kernel, 1 thread), run in a fresh child process:

| | Expected (stored) | Pinned runtime | Match |
|---|---|---|---|
| V1 dataset | `c5e99b10…239033` | `c5e99b10…239033` | exact |
| V1 artifact | `c86e11cf…b07801` | `c86e11cf…b07801` | exact |
| V1 calibrator | `31845f68…238ad2` | `31845f68…238ad2` | exact |
| V3 dataset | `85f58f6d…b5f323` | `85f58f6d…b5f323` | exact |
| V3 artifact | `a56d3a07…beecf` | `a56d3a07…beecf` | exact |
| V3 calibrator | `c8c329de…9285` | `c8c329de…9285` | exact |

Status: V1 `REPLAY_REPRODUCED`, V3 `SOURCE_PINNED_REPLAY_REPRODUCED`, no mismatch codes.
Splits 16,885 / 5,628 / 5,629 for both.

## Cross-runtime comparison (same inputs, in-process, default OpenBLAS kernel = SkylakeX/AVX-512)

| | Artifact | Calibrator | Status |
|---|---|---|---|
| V1 | `c57b95fd…1589` (differs) | `9e08358a…9daa` (differs) | `REPLAY_MISMATCH_HOLD` |
| V3 | `c7ffb4ed…6aac9` (differs) | `779f3212…f14f3e` (differs) | `SOURCE_PINNED_REPLAY_MISMATCH_HOLD` |

Dataset hashes are identical on both kernels; only the fitted coefficients (about 1e-15) and
the float diagnostics in the calibrator's `selection` block, computed from those coefficients,
differ (both calibrators are `IDENTITY_RAW_PROBABILITY_V1`). The checksum comparison stays exact; the
runtime is pinned instead.

Database check (read-only): the two newest V1 candidates, `cec9482d-7a24-40a3-8c7b-7f9d1e125a0f`
(2026-12-11) and `ad334622-dd42-4f8e-a125-3057e2724965` (2026-12-14), store artifact
`c57b95fd…`, the SkylakeX result. Under this profile they hold with
`NCAAB_REPLAY_ARTIFACT_CHECKSUM_MISMATCH`. That is the fail-closed outcome; replaying them
would need a second, separately reviewed profile.

## Certification dispatch (exact contract routing)

Both candidates route to their own verifier and return `replay_status=PASS`,
`status=CERTIFICATION_EVIDENCE_FAILED`, blocker `SOURCE_REVIEW_REQUIRED`. The V3 receipt
carries `forward_gate_not_evaluated: true`; the 200-game forward gate is not touched.

## Re-run after the #3355 review repairs (2026-12-25)

Repairs from review comment 8050302457: V3 source review separated from frozen identity,
present/finite metric checks, typed runtime-output validation. Re-run on that code (verifier
file revisions V1 `8ac85eab3ef567acc9611e52d13bfb0a3c69ee83`, V3
`51b4496ca3e4d54f123d8bf3c38f30283b536c43`) and on a local merge of #3355 with the
reconciled #3258 (`5d16438c`, which drops #3258's own NCAAB replay paths):

| | V1 receipt | V3 receipt | Checksums |
|---|---|---|---|
| #3355 | `657394193bce…` | `f44f274f9f7e…` | all six exact, as above |
| #3355 + reconciled #3258 | `657394193bce…` | `f44f274f9f7e…` | all six exact, as above |

Pinned child runtime (recorded in each receipt): Python 3.11.15, numpy 2.4.6, scipy 1.17.1,
scikit-learn 1.9.1; OpenBLAS `Haswell`, 1 thread (numpy's 0.3.30 and scipy's 0.3.31.188.0
builds); OpenMP 1 thread; `OPENBLAS_CORETYPE=Haswell`, `OPENBLAS_NUM_THREADS=1`,
`OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, `PYTHONHASHSEED=0`. The parent process ran on the
default `SkylakeX` kernel. The default-kernel rows are unchanged (V1 `c57b95fd…`, V3 `c7ffb4ed…`).

`real_replay_result.json` is the #3355 run; `real_replay_result_combined_with_3258_reconciled.json`
is the combined run. Both used the same 28,142 exported rows (row-set sha256 `c94d8e54…`).

## Reproduce

From `artifacts/wow-engine`, Python 3.11, after exporting the rows into a directory:

    python ../../docs/evidence/1391-ncaab-replay-split-2026-12-24/run_real_replay.py <rows_dir> out.json

Each result file is that script's output, including the parent and child runtime identity.
`MANIFEST.txt` lists the sha256 of every file here.
