-- Probe scaffold (deployer). Kept in its own schema: nothing is granted inside
-- wow_reviewer_quota. The ledger roles this table is later granted to do not
-- exist until the 20261130 migration runs, which is why the grants live in
-- 03-probe-grants.sql instead of here.
CREATE SCHEMA IF NOT EXISTS wow_probe;
CREATE TABLE IF NOT EXISTS wow_probe.pre_20261204 (
    window_key      text PRIMARY KEY,
    limit_count     integer NOT NULL,
    pre_reserved    integer NOT NULL,
    pre_consumed    integer NOT NULL,
    pre_outstanding integer NOT NULL,
    pre_spent_rows  integer NOT NULL,
    pre_divergence  integer NOT NULL,
    captured_at     timestamptz NOT NULL
);
