# WOW-V2-CAPPER-MIN-001 — database and CI acceptance candidate

This is a continuation of PR #3093; no production migration or deploy. The
existing engine shard recursively discovers the new pytest module, which
runs the 37 original root tests and four real PostgreSQL tests against the
existing disposable CI service. The PostgreSQL tests use transactions rolled
back on exit and fixed CI-only credentials; they refuse execution outside the existing regression-shards CI job.
A green general CI result is not sufficient: inspect the exact shard log for
the new module and real database test results.

The SQL is deliberately outside the migration directories. Fresh schema and
NOLOGIN roles fail on collisions. It implements issuer/ingest/reader
separation, structured-field constraints, role-specific grants and RLS,
append-only protections, identity and scope binding, persistent exclusions,
rights revocation, exact comparator arithmetic and false authority flags.
It does not establish upstream receipt issuer authenticity, event/participant
registry correctness, official-feed provenance, automatic conflict recording,
platform settlement, actual deployment privileges, or a real capper cohort.
An admitted integration must bind these to existing trusted services and
verify concurrency, safe log/export handling, scope revocation and operating
roles before any deployment; never use the database owner as ingestion role.
Source data permissions remain independent of raw retention. Do not persist
raw private data. No betting execution or production promotion.
