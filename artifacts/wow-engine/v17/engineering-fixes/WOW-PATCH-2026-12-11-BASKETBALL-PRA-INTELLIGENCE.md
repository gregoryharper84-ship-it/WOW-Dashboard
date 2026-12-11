# WOW Patch — CBB + NBA PRA Context and Distributional Challenger

Status: CLASS_C_RESEARCH_ONLY / SYNTHETIC_REGRESSION_TESTS_REQUIRED / REAL_HOLDOUT_PENDING

## Objective

Extend the existing NBA PRA research intelligence and add an equivalent CBB context interface without creating a competing controlling specialist. Reuse the current NBA joint-residual candidate, contextual evidence seam, distribution contract, and existing slip/holdout research helpers.

## Implemented scope

- League-specific opponent efficiency and tempo features: NBA pace/offensive/defensive ratings; NCAAB adjusted offense, defense and tempo. No generic opponent multiplier or fitted coefficient is invented.
- Exact event binding: all context layers must identify the same target event, team, opponent and current role; historical box-score rows require source verification and availability timestamps.
- Symmetric team availability: both teams need fresh, source-verified reports and confirmed lineups. Unresolved major-usage questionable/doubtful players hold the game's rotation-linked research.
- Role-regime segmentation: starter and bench cohorts remain separate; teammate on/off cohorts are reported separately. Thin current-role samples do not fall back to pooled history. Empirical-Bayes shrinkage is emitted only with an explicitly verified prior artifact.
- Component-budget reconciliation: PTS, REB and AST are checked separately, only with complete roster coverage. PRA is never compared directly with team points.
- Exact-line freshness: an uploaded line that differs from the current line is marked stale and requires exact-line rescoring.
- Research challenger: role-conditioned competitive/blowout (and other caller-defined) regime mixture with correlated negative-binomial P/R/A marginals, explicit P(MORE), P(PUSH), P(LESS), CRPS, randomized discrete PIT and fragile-win diagnostics.
- Market hygiene: extreme American-odds quotes beyond the documented diagnostic threshold are excluded from no-vig consensus while remaining visible in the quote list.
- NCAAB wrapper: CBB is normalized to NCAAB; no fitted NCAAB prop model or probability authority is created.

## Important audit correction

The uploaded audit compared a sum of player PRA baselines with an implied team points total. That is not a valid budget contradiction: PRA includes points, rebounds and assists. The new reconciliation checks each component against its own complete team budget and refuses to treat PRA as a team-points total.

## Reused, not duplicated

- NBA empirical-residual fitted candidate and NBA contextual challenger remain existing assets.
- Existing learning_shadow.py remains the cross-slip research diagnostic and chronological paired holdout helper.
- Existing slip_portfolio_optimizer.py and portfolio_exposure_gate.py remain the portfolio enforcement owners.
- Existing V17_TERMINAL_REDUCER remains the only terminal authority.

## Explicit non-goals / release boundary

No source collector, provider, database migration, shared writer, probability registry, capability manifest, calibrator, production weight, serving route, terminal reducer, production setting, deployment or wager is changed. The new NB-copula artifact is caller-fitted and must be independently authenticated; this patch does not fit it from the uploaded 167-row review or claim a real holdout win.

All outputs keep can_execute=false, probability_publishable=false, rank_eligible=false, and calibrated probability/lower bound unset. NBA remains candidate-only; NCAAB remains build-required. Synthetic tests prove mechanics only, not sporting accuracy.
