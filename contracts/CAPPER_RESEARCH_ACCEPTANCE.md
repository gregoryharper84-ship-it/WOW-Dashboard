# WOW-V2-CAPPER-MIN-001 — database and CI acceptance candidate

This is a continuation of PR #3093; no production migration or deploy. The
existing engine shard recursively discovers the new pytest module, which
runs the root offline tests and eleven real PostgreSQL cases against the
existing disposable CI service. Most PostgreSQL tests roll back on exit. The two-session cases commit synthetic
fixtures under the same CI-only advisory lock and remove only newly created
schema/roles on exit. All use fixed CI-only credentials and refuse other jobs.
A green general CI result is not sufficient: inspect the exact shard log for
the new module and real database test results.

The SQL is deliberately outside the migration directories. Fresh schema and
NOLOGIN roles fail on collisions. It implements issuer/ingest/reader
separation, structured-field constraints, role-specific grants and RLS,
append-only protections, identity and scope binding, persistent exclusions,
rights revocation, exact comparator arithmetic and false authority flags.
It does not establish upstream receipt issuer authenticity, event/participant
registry correctness, official-feed provenance,
platform settlement, actual deployment privileges, or a real capper cohort.
An admitted integration must bind these to existing trusted services and
verify concurrency, safe log/export handling, scope revocation and operating
roles before any deployment; never use the database owner as ingestion role.
Source data permissions remain independent of raw retention. Do not persist
raw private data. No betting execution or production promotion.

The unique capture-key arbiter appends a conflict exclusion atomically with a
successful competing capture insert. The first original revision alone is
eligible in the graded view; amendments remain auditable. The issuer-only, security-invoker issue_verified_capture routine reconciles
record-ID/provenance collisions, returns exact replays idempotently and appends
exclusions without rewriting originals. It is not an upstream receipt verifier;
the issuer must call it for normalized, independently attested input.
Separate slips/sources may repeat a sporting thesis, so deduplicate and cluster
before training; the graded view is not a certified independent training corpus.
Two-session commit/rollback and replay cases are included; passing exact-head
CI is required. Trusted issuer binding and independently verified real data
remain deployment acceptance gates.

The read-only cohort fingerprint binds ordered eligible rows and reports row,
unique-source-thesis and event counts separately. It requires a non-bypass-RLS
reader in a READ COMMITTED read-only transaction. It refuses more than 10,000
rows rather than silently truncating the cohort. Revalidation detects changes
including committed revocations; the receipt alone does not lock future fit or
promotion. Snapshot-only code returns no row payloads and has no production
authority. Local unittest suite must pass via
`python -m unittest discover -s tests -p 'test_capper*.py'`;
PostgreSQL and all exact-head hosted tests still require execution.
