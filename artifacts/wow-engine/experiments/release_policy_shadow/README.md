# WOW #2136: risk-tier shadow experiment

Current-main source-only evaluation of the existing #2721 design. The original selector is copied unchanged from 976e8de72d423d80c80508fbd4d34098f26102f6 for reproducibility; do not import it into production. This is not a second controller or an alternative active release gate. No workflow, ruleset, model registry or deployment changes.

Run: `cd artifacts/wow-engine/experiments/release_policy_shadow && python -m unittest -v test_release_policy_shadow`.

The caller must authenticate complete exact-head file/check/review inventories, derive allowlists and required check IDs from protected main, verify isolation/contract evidence independently, and reject any genuine security veto. Inputs in tests are synthetic. No tier 1 path is pre-authorized; unknown risk is tier 2. All results explicitly deny merge, publication, and execution authority. Before any live enforcement, integrate with the existing protected collector under #2136, bind policy and diff digests to actual check receipts, add latest-head race checks, validate historical and current PRs, and obtain independent exact-head trust-root approval. Statistical registry certification is separate. No production changes.
