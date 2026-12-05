# Provider worker inventory admission — 2026-12-05

- Date: 2026-12-05 UTC
- Typed reason: `PROVIDER_WORKER_INVENTORY_UNVERIFIED`
- Mechanism: Full workflow run objects can exceed the reader's 1 MiB cap before admission sees the evidence. Real repository inventory contained 92 distinct worker records totaling 1,342,601 characters; projection retained the eight consumed fields at 25,241 characters. Exact workflow-specific response remains unobserved.
- Detection point: post-global-mutex provider breaker; runs 47475049552 and 47480345552, agent and implementation steps skipped.
- Fix candidate: project only the recognized run inventory endpoints, preserve row shape/order/count/identity and all existing state-machine guards; bounded redacted reader diagnostics. No change to provider quota, authorization, concurrency or protected review.
- Prevention artifact: test_v17_provider_worker_inventory_reader.py and test_v17_provider_worker_inventory_integration.py; 19 focused offline tests passed on exact production module with mocked transport and classifier stand-in. Full CI and authenticated runtime verification pending.
- Link: https://github.com/gregoryharper84-ship-it/WOW-Dashboard/issues/1021#issuecomment-7432265591
- Admission: owner-authenticated source only; atomic incident lease epoch 4. Independent Engineering App adoption and exact-head review required; not a production certification.
