#!/usr/bin/env bash
# Ordered ledger probes for the 2026-12-04 reviewer provider quota apply path.
#
# Incident #2136. These probes decide whether the accounting fix
# (20261204_reviewer_provider_quota_outstanding_reservations.sql) may be
# trusted on a database: P0/P1 measure the pre-fix state, then P2a/P2b/P3
# attest the backfill, and P4 proves a 10-unit window still funds exactly ten
# provider requests. Every probe raises on failure, so `set -e` turns a failed
# assertion into a failed step -- the lane can never be green on a bad backfill.
#
# Isolated local PostgreSQL only: the script refuses any database that is not
# the throwaway CI database, issues no network calls, and enables no live
# trading (can_execute=false; DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true).
#
# Usage: run-probes.sh pre|post
#   pre  -- while the pre-20261204 definitions are still installed
#   post -- after 20261204 has been applied
set -euo pipefail

phase="${1:-}"
case "$phase" in
  pre|post) ;;
  *)
    echo "usage: $(basename "$0") pre|post" >&2
    exit 2
    ;;
esac

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
evidence="${PROBE_EVIDENCE_DIR:-release-evidence/probes}"
run="${WOW_REVIEWER_QUOTA_PROBE_RUN:-}"
deployer="${WOW_REVIEWER_QUOTA_DEPLOYER_DSN:-}"
auditor="${WOW_REVIEWER_QUOTA_AUDITOR_DSN:-}"
controller="${WOW_REVIEWER_QUOTA_CONTROLLER_DSN:-}"

missing=""
for name in run deployer auditor controller; do
  [ -n "${!name}" ] || missing="${missing} ${name}"
done
if [ -n "$missing" ]; then
  echo "::error::missing probe environment:${missing} (WOW_REVIEWER_QUOTA_PROBE_RUN and the three ledger DSNs)" >&2
  exit 2
fi

if [ "${PGDATABASE:-}" != wow_reviewer_quota_test ]; then
  echo "::error::refusing to run: PGDATABASE is '${PGDATABASE:-}', not the isolated CI database wow_reviewer_quota_test" >&2
  exit 2
fi

mkdir -p "$evidence"

run_probe() {
  local name="$1" dsn="$2" file="$3"
  echo "::group::ledger probe ${name}"
  psql "$dsn" -X -v ON_ERROR_STOP=1 -v RUN="$run" -f "${root}/${file}" 2>&1 \
    | tee "${evidence}/${name}.log"
  echo "::endgroup::"
}

case "$phase" in
  pre)
    # Ordered, and ordered for a reason: the scaffold and its grants need the
    # roles the migrations create; the fixture and P0 must run while the old
    # accounting is installed; P1 snapshots exactly that state before anything
    # touches the counters.
    run_probe 01-probe-scaffold  "$deployer"   01-probe-scaffold.sql
    run_probe 02-probe-windows   "$auditor"    02-probe-windows.sql
    run_probe 03-probe-grants    "$deployer"   03-probe-grants.sql
    run_probe 04-fixture         "$controller" 04-fixture.sql
    run_probe 05-p0-capacity-pre "$controller" 05-p0-capacity-pre.sql
    run_probe 06-p1-snapshot     "$deployer"   06-p1-snapshot.sql
    run_probe 07-p1-assert       "$deployer"   07-p1-assert.sql
    ;;
  post)
    # Attestation is read-only as the auditor, except P4, which drives the
    # ledger as the controller because it has to consume real units.
    run_probe 08-p2a "$auditor"    08-p2a-outstanding.sql
    run_probe 09-p2b "$auditor"    09-p2b-consumed-untouched.sql
    run_probe 10-p3  "$auditor"    10-p3-installed-definitions.sql
    run_probe 11-p4  "$controller" 11-p4-capacity.sql
    ;;
esac
