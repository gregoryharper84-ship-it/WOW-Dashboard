# NBA receipt retry — 2026-12-01

- date: 2026-12-01
- typed_reason: NBA_SOURCE_TIMESTAMP_ATTESTATION_NOT_VERIFIED (existing downstream hold; no new code)
- mechanism: A replay of an identical raw capture and fitted feature hash legitimately reuses the immutable database receipt. Requiring that original timestamp to follow a new invocation's freeze incorrectly rejects it.
- detection point: independent advisory review on PR #2977 at 173a5d40e3fa394c714af61ad96617f262e0ef60.
- fix: preserve exact event/raw/feature identity checks; require receipt at or after the actual capture and strictly before tipoff; preserve original as_of. Do not change DB clock, source authorization, scorer or reducer.
- prevention artifact: tests/test_nba_server_hydration.py; isolated exact-blob regression: 1 failed, 24 passed before patch, 25 passed afterward. Tests use injected dependencies; full CI and live integration remain unproven.
- link: https://github.com/gregoryharper84-ship-it/WOW-Dashboard/pull/2977#discussion_r4762825628
- environment: connected Supabase project iczfhsmjrrafhvcpmqhr is validation; production identity still requires independent readback. Owner-source lease epoch 12 is not Engineering App admission.
- status: candidate only; no certification, publication, deployment or execution change.
