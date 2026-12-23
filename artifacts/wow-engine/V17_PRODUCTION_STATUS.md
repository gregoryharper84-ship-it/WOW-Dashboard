# WOW V17 production status

Updated: 2026-11-29

This is the current-status pointer for the governed WOW V17 system. Historical proposal, migration, review, and incident documents remain archival and must not override this file when they describe an older lifecycle state. The sport-by-sport table below was re-observed from live production on 2026-11-06; the remaining sections retain their earlier September observations unless separately re-verified.

## Current state

- Runtime: **V17 ACTIVE** when confirmed by production health.
- Production service: `wow-governed-probability-engine`.
- Production branch: `main`.
- Current live production SHA/deploy fields below are deployment attestations and must be reconciled from an exact Render receipt; a green deployment workflow conclusion alone is not proof of deployment.
- Global terminal reducer: `V17_TERMINAL_REDUCER`.
- `WOW_CAN_EXECUTE=false`.
- `WOW_DRY_RUN_ONLY=true`.
- No wager/order execution path is authorized.
- Deploy trigger: repository Blueprint declares `autoDeployTrigger: "off"` for the web service and the worker. Production deploys are posted by `.github/workflows/wow-v17-required-checks-deploy.yml`, which requires the three required checks green on the exact current `main` SHA, deploys once per service, and verifies `LIVE` plus `/health/live`. Native Render checks-pass auto-deploy was retired 2026-11-25 (PR #2872).
- `render.yaml` is not live state: the live Render trigger changes only when the Blueprint is synced, so the bullet above is confirmed by a deploy receipt, not by repository text alone.
- `wow-checkspass-probe` still exercises real `checksPass`, but it no longer mirrors the production service shape.

## Sport-by-sport capability (team/event bridges)

Observed from live production `GET /health` on `wow-governed-probability-engine`, 2026-11-06 UTC. The endpoint returned `team_event_bridge_summary = {"cataloged": 13, "registered": 7, "unsupported": 6}`.

`registered` means the bridge exists and resolves. It does **not** mean certified, and certification does not mean publishable: `probability_publishable` is `false` on all 13 bridges, and the service reports `can_execute = false`.

| Sport | Bridge | Certification identity | Operational readiness | Model development | Gating field(s) |
| --- | --- | --- | --- | --- | --- |
| MLB | UP | **CERTIFIED** | CERTIFIED_OPERATIONAL / READY | PRODUCTION_MODEL_PRESENT | Row scope only: `ROW_NOT_GLOBAL_CAPABILITY`. Cross-sport evidence `PRODUCER_NOT_ENROLLED` (`STARTERS_LINEUPS`) |
| NFL | UP | CANDIDATE_REGISTERED_UNCERTIFIED | CERTIFIED_OPERATIONAL / READY | PRODUCTION_MODEL_PRESENT | Certification identity uncertified. Cross-sport evidence `PRODUCER_NOT_ENROLLED` (`QB_MATERIAL_AVAILABILITY`) |
| WNBA | UP | CANDIDATE_REGISTERED_UNCERTIFIED | CANDIDATE_REGISTERED_UNCERTIFIED / REGISTERED_NOT_READY | CANDIDATE_PIPELINE_PRESENT | No production model. Cross-sport evidence `PRODUCER_NOT_ENROLLED` (`ROTATION_INJURY`) |
| NHL | UP | CANDIDATE_REGISTERED_UNCERTIFIED | CANDIDATE_REGISTERED_UNCERTIFIED / REGISTERED_NOT_READY | CANDIDATE_PIPELINE_PRESENT | No production model. Cross-sport evidence `PRODUCER_NOT_ENROLLED` (`GOALIE_SCRATCHES`) |
| SOCCER | UP | CANDIDATE_REGISTERED_UNCERTIFIED | CANDIDATE_REGISTERED_UNCERTIFIED / REGISTERED_NOT_READY | CANDIDATE_PIPELINE_PRESENT | No production model. Cross-sport evidence `PRODUCER_NOT_ENROLLED` (`STARTING_XI_AVAILABILITY`) |
| TENNIS | UP | CANDIDATE_REGISTERED_UNCERTIFIED | CANDIDATE_REGISTERED_UNCERTIFIED / REGISTERED_NOT_READY | CANDIDATE_PIPELINE_PRESENT | No production model. Cross-sport evidence `PRODUCER_NOT_ENROLLED` (`HEALTH_RETIREMENT`) |
| MMA | UP | CANDIDATE_REGISTERED_UNCERTIFIED | CANDIDATE_REGISTERED_UNCERTIFIED / REGISTERED_NOT_READY | BUILD_REQUIRED | Bridge registered with no model built. Cross-sport evidence `PRODUCER_NOT_ENROLLED` (`WEIGH_IN_BOUT`) |
| NBA | MODEL_UNAVAILABLE | NOT_CERTIFIED | NOT_CERTIFIED / UNAVAILABLE | CANDIDATE_PIPELINE_PRESENT | Bridge not registered: `MODEL_BRIDGE_NOT_REGISTERED` (`ROTATION_INJURY`) |
| NCAAF | MODEL_UNAVAILABLE | NOT_CERTIFIED | NOT_CERTIFIED / UNAVAILABLE | CANDIDATE_PIPELINE_PRESENT | Bridge not registered: `MODEL_BRIDGE_NOT_REGISTERED` (`QB_MATERIAL_AVAILABILITY`) |
| NCAAB | MODEL_UNAVAILABLE | NOT_CERTIFIED | NOT_CERTIFIED / UNAVAILABLE | CANDIDATE_PIPELINE_PRESENT | Bridge not registered: `MODEL_BRIDGE_NOT_REGISTERED` (`STARTERS_INJURY`) |
| PGA | MODEL_UNAVAILABLE | NOT_CERTIFIED | NOT_CERTIFIED / UNAVAILABLE | BUILD_REQUIRED | Bridge not registered: `MODEL_BRIDGE_NOT_REGISTERED` (`FIELD_WITHDRAWAL`) |
| BOXING | MODEL_UNAVAILABLE | NOT_CERTIFIED | NOT_CERTIFIED / UNAVAILABLE | BUILD_REQUIRED | Bridge not registered: `MODEL_BRIDGE_NOT_REGISTERED` (`WEIGH_IN_BOUT`) |
| CRICKET | MODEL_UNAVAILABLE | NOT_CERTIFIED | NOT_CERTIFIED / UNAVAILABLE | BUILD_REQUIRED | Bridge not registered: `MODEL_BRIDGE_NOT_REGISTERED` (`PLAYING_XI_AVAILABILITY`) |

Tallies from the same payload:

```text
certification_status:         CERTIFIED = 1 (MLB)
                              CANDIDATE_REGISTERED_UNCERTIFIED = 6 (NFL, WNBA, NHL, SOCCER, TENNIS, MMA)
                              NOT_CERTIFIED = 6 (NBA, NCAAF, NCAAB, PGA, BOXING, CRICKET)

operational_readiness_status: READY = 2 (MLB, NFL)
                              REGISTERED_NOT_READY = 5 (WNBA, NHL, SOCCER, TENNIS, MMA)
                              UNAVAILABLE = 6 (NBA, NCAAF, NCAAB, PGA, BOXING, CRICKET)

model_development.status:     PRODUCTION_MODEL_PRESENT = 2 (MLB, NFL)
                              CANDIDATE_PIPELINE_PRESENT = 7 (NBA, WNBA, NCAAF, NCAAB, NHL, SOCCER, TENNIS)
                              BUILD_REQUIRED = 4 (PGA, MMA, BOXING, CRICKET)

probability_publishable:      true = 0
                              false = 13
```

Reading the table:

- **MLB is the only certified bridge.** It holds `CERTIFIED` at the identity tier and `CERTIFIED_OPERATIONAL` / `READY` at the operational tier, but its publication scope is `ROW_NOT_GLOBAL_CAPABILITY`, so a certified bridge still does not publish globally. Certification is not publication.
- **NFL is not a typical candidate.** Its operational tier is `CERTIFIED_OPERATIONAL` / `READY` and its runtime artifact certifies (`NFL_ACTIVE_PROMOTED_CHAMPION_PROVEN`, model `NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb`, calibration `NFL_PLATT_TIME_SPLIT_V1_5d603a873fbb`), while its *certification identity* remains `CANDIDATE_REGISTERED_UNCERTIFIED`. Runtime-artifact certification and sport-certification identity are separate fields and must not be reported interchangeably.
- **Five bridges sit at `REGISTERED_NOT_READY`, not three.** Soccer, Tennis and MMA are joined by WNBA and NHL. MMA is the sharpest case of registered-but-unbuilt: bridge `UP`, `BUILD_REQUIRED`, no model.
- **Six bridges are unregistered and return `MODEL_UNAVAILABLE`** because the exact fitted bridge is absent, which is the only condition that warrants that code.
- **LPGA is not a catalogued bridge.** The manifest catalogues `PGA` only; any table listing a combined golf surface overstates coverage.

NFL forward-cohort detail is a calibration-route read, not a `/health` field, and is not asserted by this table. `MIN_FORWARD_GRADED = 100` in `v17/nfl_forward_shadow.py` remains the cohort floor for forward evidence.

This table is an observation of `/health`, not a deployment attestation: `/health` exposes no commit SHA, so deployed revision identity must still come from an exact Render receipt. Any earlier per-sport summary that described MLB as partial capability, or filed Soccer/Tennis/MMA under identity development, source development or backlog, is superseded above.

## Routing and probability contract

- WOW_BETTING_ENGINE owns player/prop/scalar intelligence.
- LLP_TEAM_BETTING_ENGINE owns team/event winner/favorite/underdog/upset intelligence.
- Scout and Research gather/reconcile evidence; they are not fitted probability publishers.
- Exactly one controlling specialist owns each row/event.
- Governed probability requires the correct fitted specialist and its valid probability/calibration/bound package.
- `MODEL_UNAVAILABLE` is reserved for true controlling-model capability absence. Input, scorer, output, host-Action, market, source-ingestion, and publication failures retain their own typed semantics.
- Missing market evidence must not erase a completed sporting probability when the backend contract preserves it.
- `can_execute=false` remains invariant.

## Production route verification

Direct production probing has established that `/score-pick-request` is mounted and bearer-protected. Exact deployment state is proven only by the governed Render receipt for the target protected-main SHA; non-main and stale-SHA workflow runs may conclude successfully while correctly emitting a typed no-deploy receipt.

Production health/runtime verification remain separate from live GPT editor acceptance and route-specific model capability.

## Repository governance

The canonical V17 Action contract is `artifacts/wow-engine/v17/openapi.wow-betting-engine.v17.yaml` and advertises:

- `/score-prop` -> `scoreWowProp`
- `/score-pick-request` -> `scoreWowPickRequest`

Legacy `scoreWowV17Prop` / `scoreWowV17PickRequest` identifiers remain compatibility aliases only where backend host routing explicitly accepts them.

Protected-main work includes the governed Scout publication boundary, current production canaries, live Action-surface preflight, and the PrizePicks multi-page ingestion contract. The current team/event publication guard fails closed unless the row proves publishability, rank eligibility, calibrated probability/lower-bound package, terminal approval, probability audit, event mutex, correct terminal authority, and `can_execute=false`.

## Custom GPT editor synchronization

**LIVE_GPT_EDITOR_SYNC = RESYNC_REQUIRED_AFTER_PR766__LIVE_ACTION_ACCEPTANCE_REQUIRED.**

Historical live editor evidence remains valid: a production save/reload + Action health acceptance was verified on 2026-09-16, and a later editor/schema update was user-confirmed on 2026-09-20. Those events predate subsequent repository host-contract changes and therefore do not prove current editor parity.

PR #766 changes `WOW_V17_CUSTOM_GPT_PRIZEPICKS_SKILL_ADDENDUM.txt` so a multi-page PDF must be reconciled page by page, a failed first render must receive the available page-level fallback, unreadable pages remain typed source-ingestion blockers, false `omitted rows = 0` completion is prohibited, and the user-facing prop table keeps distinct columns.

Repository merge/CI cannot save the OpenAI Custom GPT editor. Current editor parity becomes `VERIFIED` only after the current canonical instructions plus PrizePicks addendum are saved/reloaded in the production WOW editor and a fresh production chat proves `/health`, `scoreWowPickRequest`, immutable receipt lookup, the multi-page ingestion contract, required diagnostics, Bearer auth, and `can_execute=false`.

Authoritative detail: `artifacts/wow-engine/V17_CUSTOM_GPT_EDITOR_SYNC.md`.

## User-journey health

**USER_JOURNEY_HEALTH = FAIL — NO_END_TO_END_GOVERNED_PROP_RESULT.**

The golden production acceptance prompt remains:

```text
Use full model and provide me the best props across all sports.
```

`USER_JOURNEY_HEALTH` becomes PASS only after the production ChatGPT path invokes the live `scoreWowPickRequest` Action, acquires current prop inventory with explicit source typing, routes supported rows through the correct fitted specialists, preserves exact typed failures, returns governed probability/calibration/lower-bound packages where applicable, passes through `V17_TERMINAL_REDUCER`, and hands the actual governed result back to ChatGPT.

Green CI, backend health, route-mounted evidence, repository addendum changes, historical editor evidence, Scout discovery, or a local reconstruction cannot independently set this status to PASS.

Authoritative detail: `artifacts/wow-engine/V17_USER_JOURNEY_HEALTH.md`.

## Status language

Report these independently:

- `BACKEND_RUNTIME = V17 ACTIVE` when production health confirms it.
- `MODEL_CAPABILITY = route-specific backend result`.
- `REPOSITORY_GOVERNANCE = current protected-main CI state`.
- `LIVE_GPT_EDITOR_SYNC = RESYNC_REQUIRED_AFTER_PR766__LIVE_ACTION_ACCEPTANCE_REQUIRED` until editor resync plus live Action/multi-page acceptance passes.
- `USER_JOURNEY_HEALTH = FAIL` until the golden production canary passes.

## Per-sport production-model readiness (2026-11-11 audit)

The 2026-11-11 audit of the six reported sport lanes was checked against
repository evidence. No certification, calibration, forward-validation, or
publication-provenance claim was added, and no probability behavior changed.

| Sport | Audited limitation | Repository evidence |
| --- | --- | --- |
| NHL | Unverified starting goalies, missing pregame inputs, uncertified model | Two-provider confirmation contract and pregame evidence boundary exist but have no production caller; the NHL bridge accepts numerical goalie SV% without a confirmed-starter boundary; absent from `CERTIFIED_TEAM_EVENT_SPORTS`. |
| NBA | Incomplete source-to-scorer integration and certified calibration | Candidate/registry/bridge modules exist; no registered production bridge or certified calibration artifact; `calibration_mode=UNAVAILABLE`. |
| NFL | Forward validation, publication provenance, certification requirements | Runtime champion/calibrator loader exists and is reported by readiness health; static certification remains `CANDIDATE_REGISTERED_UNCERTIFIED`; forward-validation and provenance receipts are not supplied. |
| NCAAF | Certified live serving incomplete | Fitted provider/feature handoff modules exist; no registered production bridge or bound calibrator; `calibration_mode=UNAVAILABLE`. |
| NCAAB | Pregame model integration and independent validation incomplete | Pregame hydration/source-pinned replay modules exist; no registered production bridge or bound calibrator. |
| Tennis / Soccer | No verified production-ready specialist | Candidate/training modules only (`CANDIDATE_PIPELINE_PRESENT`); no certified production specialist or calibration artifact. |

`v17/sport_model_production_readiness.py` encodes these limits as typed,
fail-closed gates. A sport reads `PRODUCTION_READY` only when authoritative
bridge registration, scorer resolution, fitted-model certification, calibration
and hydration dependencies are all active **and** the sport-specific receipt
(for example an NHL confirmed-starting-goalie boundary) is supplied by a server
path. Observation flags can satisfy an evidence gate but can never satisfy a
certification gate; unsupplied evidence stays `BLOCKED` and is never collapsed
into `MODEL_UNAVAILABLE`. `can_execute=false` and
`probability_publishable=false` are invariant.

The register is observability only. It does not certify, promote, hydrate,
score, or publish any model. Tests:

```text
tests/test_v17_sport_model_production_readiness.py
```

Closing any row still requires real evidence: a promoted fitted artifact, a
PASS calibration/bounds package, current pregame inputs and, where governed, an
independent forward-validation/provenance receipt. Repository code cannot
manufacture that evidence.
