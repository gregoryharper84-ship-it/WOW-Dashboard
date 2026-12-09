# WOW Patch Build Packet — NBA PRA Intelligence Utilization

```yaml
change_id: WOW-PATCH-2026-12-07-NBA-PRA-INTELLIGENCE-UTILIZATION
canonical_incident: 433
objective: Complete research-only NBA PRA intelligence utilization so board Top-N cannot be presented from market discrepancy alone.
current_problem: Prior PRA Top-10 relied on PrizePicks-to-sportsbook discrepancies without completing player, matchup, personnel, capper, market-consensus, and mathematical intelligence layers; fitted-model scoring remained 0/N while model blockers were treated as permission to skip supporting research.
binding_authority: CLAUDE.md V17 invariants; prop_capability_manifest NBA PRA CANDIDATE_ONLY; can_execute=false
operating_mode: interactive
risk_class: R1
allowed_files:
  - artifacts/wow-engine/v17/nba_pra_sporting_intelligence.py
  - artifacts/wow-engine/v17/nba_pra_external_intelligence.py
  - artifacts/wow-engine/v17/nba_pra_model_intelligence.py
  - artifacts/wow-engine/v17/nba_pra_intelligence_utilization.py
  - artifacts/wow-engine/test_v17_nba_pra_intelligence_utilization.py
  - artifacts/wow-engine/v17/engineering-fixes/WOW-PATCH-2026-12-07-NBA-PRA-INTELLIGENCE-UTILIZATION.md
protected_files:
  - artifacts/wow-engine/v17/prop_capability_manifest.py
  - artifacts/wow-engine/prop_calibration_adapters.py
  - V17_TERMINAL_REDUCER / pick-request terminal contracts
schema_changes: none
api_contract_changes: none (library/research assessment surface only)
non_negotiable_invariants:
  - can_execute=false is unconditional
  - DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true
  - No downstream gate may erase an upstream blocker
  - Missing evidence fails closed
  - V17_TERMINAL_REDUCER remains sole global terminal authority
  - Research intelligence never becomes governed model probability
  - Dynamic Calibration / calibrated lower bound remain BLOCKED until certified artifacts exist
  - No secrets in code, prompts, logs, tests, or documentation
acceptance_tests:
  - Sporting layers compute L3/L5/L10, usage, minutes, pace-adjusted, home/away, rest/B2B, opponent history, blowout/script, and PRA covariance from supplied prior evidence or return typed NOT_VERIFIED
  - External layers attempt every authorized capper/scout/market source and record COMPLETE/PARTIAL/NOT_RETRIEVED/NOT_VERIFIED without fabricating tips
  - Model layer scores research candidates when joint residual payload is supplied, quantifies failure/tail/disagreement research metrics, and keeps calibration/publication BLOCKED
  - Orchestrator overall verdict is NOT_FULLY_QUALIFIED when any required layer is incomplete/blocked; high-confidence props stay 0 while calibration is blocked
  - can_execute remains false; governed_probability / calibrated_probability / calibrated_lower_bound stay None on research outputs
mandatory_regressions:
  - artifacts/wow-engine/test_v17_nba_pra_intelligence_utilization.py
fresh_production_verification: none — research library only; no production route promotion
rollback_condition: remove the four new modules + test; no schema/runtime coupling
publication_authority: none
hard_boundary_review: PASS
can_execute: false
```

## Hard-boundary notes

This patch does **not** promote `NBA_SCALAR_CANDIDATE_NOT_PROMOTED`, invent Dynamic Calibration artifacts, or relabel hit rates / no-vig / capper tips as governed probability. Blocked Full Model publication gates remain blocked with typed codes while supporting research layers become complete and auditable.
