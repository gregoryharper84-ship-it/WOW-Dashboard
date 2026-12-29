# WOW V17 cross-sport data inventory — hardened offline candidate
Date: 2026-12-19 CT
Status: SOURCE_PROPOSAL_LOCALLY_TESTED / NOT ADOPTED / NO PRODUCTION ACCEPTANCE

## Scope
Two proposed additive modules and unchanged original tests, plus negative and positive regression coverage. The source is the attached pasted implementation. This is an isolated candidate, not a branch or deployment. PR #3200 is open/draft at head ede83c26c9bfe3782c0d2e4d4cce8cf38d726dab; no changes were made to it. Both proposed module paths returned HTTP 404 on main, while AGENTS.md and CLAUDE.md were retrieved successfully.

## Triple D / learning record
- Dashboard truncation concealed calibration blockers: render every blocker. Keep the original failing assertion.
- A string-prefix filesystem containment check permitted sibling-prefix and symlink escape: reject noncanonical object keys and use resolved path component containment.
- Empty, over-counted, or only declared events could look archived: fail closed on empty/extra declared coverage and count only events whose complete declared objects match bytes and digest.
- Loose evidence inputs permitted coercion, blank identity and duplicate rows: strict boolean/count validation, normalized nonblank sports, reject duplicate sport/lane and empty inventories.
- Self-reported flags and a hash are not independent certification: an all-green row is AUDIT_NEEDED; only supplied data are evaluated, certified_ready stays zero, publication_authority is false, and the digest covers the advisory report envelope. Identity-prefixed calibrator methods are blocked. No change to model mathematics.
- Archive verification covers local bytes and declared metadata only, not source-rights approval or trusted timestamp proof. Historical backfill remains ineligible as pregame proof.

## Verification
Python 3.12.16; Pydantic 2.13.4; pytest 9.2.0. Original suite: 4 passed, 1 failed. Baseline with 11 added negatives: 4 passed, 12 failed. Final with four further tests: 20 passed. Original assertions unchanged.
From repository root or extracted package:
```sh
cd artifacts/wow-engine
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=. python -m pytest -q tests/test_v17_data_inventory_and_archive_manifest.py tests/test_v17_data_inventory_hardening.py
```
The supplied GitHub instructions use Python 3.11; confirm on that version and against existing repository tests and dependencies before adoption.

## Boundaries and integration limitations
The module consumes self-reported counts and flags rather than authentic signed or independently retrieved receipts. The manifest count does not establish a canonical expected event-ID roster. The verifier assumes a stable local archive during its read (not a hostile concurrent filesystem writer). A successful byte-integrity receipt is not rights approval, source timestamp attestation, SIRT acceptance, sport-wide coverage, publishability, or fitted model certification. The proposed schema/report semantics are changed from CERTIFIED_READY to AUDIT_NEEDED; confirm any consumer contract and method registry before adoption. No approved source, live exporter, archive bucket, model artifact, schema migration, database write, Render deployment, paid resource or protected merge was created. Keep PR #3200's sole writer and independent SIRT authority. Scope future adoption under the authorized repository writer after duplicate/conflict checks and Python 3.11 CI.

Governance: can_execute=false; V17_TERMINAL_REDUCER; DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true.

## Owner-source adoption preflight (2026-12-19)
Tracking incident: #3264 (parent #1562). Main source SHA: b9f97e446846796338dacbdce8071179ce1e7d11.
Local parity: isolated CPython 3.11.18 / Pydantic 2.13.4 / pytest 9.2.0, 30-second command bound:
```
....................                                                     [100%]
20 passed in 0.24s
```
The requested owner's macOS interpreter path was unavailable in the Linux workspace; this is equivalent interpreter-version local parity, not repository-hosted CI. All five additive paths were absent at pinned main. GitHub file inventories: #3200 (27 paths), #3260 (13 paths); zero overlap with proposed modules, tests, learning record, or trust-root files. No writer lease claimed. Only exact-head owner-source PR adoption is authorized; existing Engineering App mutex remains authoritative. No runtime or live data changes.
