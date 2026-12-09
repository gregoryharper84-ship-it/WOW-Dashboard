# Offline prop source provenance — 2026-11-30

- date: 2026-11-30
- typed_reason: OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED
- mechanism: V17 enrollment trusted artifact-authored VERIFIED/AUTHORIZED strings and arbitrary fixture IDs; the trainer did not propagate an authenticated feeder-receipt provenance result. A fabricated real_closing_lines artifact could therefore appear enrollable without a server-side capture attestation or independently approved source rights.
- detection_point: PR #2936 review of wow/governance/v17_evidence_verifier.py::_validate_source_provenance and wow/training/calibrate_offline.py::run_calibration; connected validation Supabase readback showed zero source-capture attestations and no approved production-use rights record.
- fix: require a trusted server-side source-provenance verifier; bind the raw feeder receipt, run ID, Parquet SHA, capture/rights attestations, offer-settlement manifest digest, hashes and pregame timestamps; default absence to HOLD. The trainer refuses to fit without the verifier. Production registry and routes do not inject the test-only verifier.
- prevention_artifact: tests/test_v17_offline_producer_enrollment.py; tests/test_wow_si_offline_validation.py; artifacts/wow-engine/docs/failure_codes.md.
- link: https://github.com/gregoryharper84-ship-it/WOW-Dashboard/pull/2936

