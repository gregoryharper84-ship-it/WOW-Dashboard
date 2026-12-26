-- Grants for the probe table (deployer). The snapshot is written under
-- SET LOCAL ROLE wow_quota_owner and the post-backfill probes read it as the
-- auditor, so neither needs anything widened inside wow_reviewer_quota.
GRANT USAGE ON SCHEMA wow_probe TO wow_quota_owner, wow_quota_auditor;
GRANT SELECT, INSERT, UPDATE ON wow_probe.pre_20261204 TO wow_quota_owner;
GRANT SELECT ON wow_probe.pre_20261204 TO wow_quota_auditor;
