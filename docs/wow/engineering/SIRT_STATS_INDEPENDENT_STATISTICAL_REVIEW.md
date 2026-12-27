# SIRT-Stats — Independent Statistical Review Capability

**Status:** implementation candidate; not deployed, not an active certification authority.  
**Parent:** #1563 (existing independent SIRT assurance).  
**First evidence lane:** NCAAB moneyline candidate under #1644.  
**Owner boundary:** SIRT independently examines evidence; Engineering builds/fits; Independent Verification proves acceptance; V17_TERMINAL_REDUCER retains sole terminal authority.

## Purpose

SIRT-Stats is a statistical-review function within the existing SIRT assurance workstream, not a second SIRT agent, scheduler, database, or approval chain. It independently recomputes descriptive forecast-quality metrics from exact, immutable, pregame prediction and official settlement evidence. It checks cohort identity, chronology against the immutable receipt lock, uniqueness, artifact/calibrator/dataset identity, probability validity, lower-bound consistency, runtime identity attestation bindings and optional read-only certification registry consistency.

The evaluator is a deterministic support tool. It is not itself the independent reviewer, does not authenticate source records merely because references are supplied, and never issues a certification decision.

## First implementation

`artifacts/wow-engine/v17/sirt_statistical_review.py` provides a pure, read-only evidence evaluator. It returns:
- Brier score and log loss;
- ten-bin equal-width ECE and bin-level reliability detail;
- descriptive calibration intercept and slope when independently estimable;
- mean calibrated probability, observed hit rate and calibration bias;
- distinct event-cluster count and contract-group count reported separately;
- event-cluster hit rate, lower-bound relative attainment, lower-bound reliability bins, and Wilson hit-rate intervals when observations are not dependent;
- exact cohort identity and evidence references;
- runtime identity attestation binding checks against a caller-supplied expected runtime code hash;
- optional comparison-only certification registry consistency results;
- typed blockers for duplicates, mixed artifacts/calibrators/datasets, invalid timestamps, temporal leakage, invalid probabilities/bounds, contradictory two-sided outcomes, missing evidence references, unproven reviewer separation, missing immutable receipt lock evidence, prediction after the immutable lock, model invocation after the immutable lock or after prediction creation, and feature capture after model invocation.

Each row must provide the immutable receipt lock timestamp `locked_at`. Feature capture must not be after model invocation. Model invocation and the prediction timestamp must not be after the immutable lock. The lock must be before event start. A missing or post-lock chronology is blocked.

Descriptive row metrics (Brier score, log loss, ECE and row-level hit rate) stay at row level. Contract groups describe distinct event contracts: `HOME`/`AWAY` sides are event-level, and other sides also key the contract subject by participant so different players or props on one event stay distinct. Lower-bound reliability bins and relative attainment use contract groups, so each line keeps its own lower-bound result. Inferential diagnostics use event clusters, not row count or contract-group count. When an event contributes more than one contract group (for example two lines on one event), or more than one side of one contract, independence-based inference is withheld pending an approved clustered method: Wilson intervals, per-bin Wilson intervals and calibration fit are not reported. Repeated event contracts use `WITHHELD_REPEATED_EVENT_DEPENDENCE` and `REPEATED_EVENT_DEPENDENCE`; dependent two-sided contracts keep `WITHHELD_DEPENDENT_GROUP` and `DEPENDENT_GROUP_FRACTIONAL_OUTCOMES`.

The Wilson diagnostic is descriptive, not a certification threshold, and is withheld for dependent event clusters. Hit rate divided by mean lower bound is relative attainment, not empirical coverage. Formal lower-bound coverage is not estimable from one cohort without known true probabilities. The tool does not invent minimum sample sizes, acceptable Brier/log-loss/ECE values, calibration tolerances, or lower-bound coverage targets. Those must come from an already approved, versioned lane policy and be applied by the independent reviewer.

## NCAAB first review

Use the exact NCAAB candidate and evidence lineage already tracked in #1644; do not create a substitute candidate or silently change artifact/calibrator hashes. The currently documented artifact and calibrator checksum disagreement remains a hard hold until the exact source-pinned replay reproduces both identities. The evaluator must not be used to convert a replay mismatch into a statistical pass.

The NCAAB packet must bind:
1. Candidate UUID, model family/version, feature schema and source policy.
2. Exact training dataset SHA-256, artifact checksum and calibrator checksum.
3. Frozen chronological train/calibration/test split counts and untouched test interval.
4. Prediction-level immutable receipts with exact event identity, pregame model/feature timestamps, immutable lock timestamp (`locked_at`) and exact version identity.
5. Independently verified official outcomes and settlement timestamps.
6. Same-cohort Brier, log loss, ECE, calibration bias and lower-bound reliability, plus sample sizes and uncertainty.
7. Counterexamples, season/time cohorts, source conflicts and any unresolved mismatch.
8. Independent reviewer identity distinct from implementation/model ownership.

## Decision protocol

The evaluator may return only:
- `REVIEW_EVIDENCE_COMPUTED`: the supplied rows passed structural checks and metrics were recomputed; independent judgment is still required.
- `BLOCKED_EVIDENCE_INVALID`: one or more required identity, chronology, source-reference, independence or numerical checks failed.

The SIRT reviewer separately records a signed assessment under #1563. Certification eligibility must be judged against the exact pre-existing approved policy for that model lane. If no approved policy exists or the evidence is insufficient, report `INSUFFICIENT_EVIDENCE`; do not invent thresholds.

## Separation and invariants

- SIRT does not train, tune, fit, calibrate, alter weights, alter thresholds, register, activate, publish, rank or deploy the reviewed model.
- Engineering cannot author the independent SIRT finding on its own implementation.
- Independent Verification remains separate from SIRT and Engineering.
- No new mandatory premerge SIRT gate is created for routine engineering.
- No new scheduler, service, secret, paid dependency, database table or production endpoint is introduced.
- `probability_publishable=false`, `can_execute=false`, and `V17_TERMINAL_REDUCER` remain unchanged.
