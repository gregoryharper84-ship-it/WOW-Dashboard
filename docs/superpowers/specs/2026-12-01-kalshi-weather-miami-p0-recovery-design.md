# Miami Weather P0 Recovery — Design

## Decision

Build clean, isolated changes from current `main`; do not rebase or merge legacy PRs #2527 or #2528. Keep the work limited to the Miami hourly `KXTEMPMIAH` lane. Daily KMIA contracts remain a separate identity and calibration family.

## Settlement identity

Preserve three distinct identities instead of rewriting the immutable contract record:

- **Contract-named upstream source:** `Synoptic Data`, exactly as recorded in the market's rule text and series metadata.
- **Settlement methodology/authority:** `KALSHI` / `KALSHI_WEATHER_INDEX`, tied to the Kalshi Weather Index methodology and official published index.
- **Member observations:** the five ASOS members `KMIA1M`, `KOPF1M`, `KFLL1M`, `KFXE1M`, and `KPMP1M`. They are not independent settlement authorities.

The contract's `settlement_source_name` remains unchanged for historical fidelity. New structured fields carry the authority, source family, upstream provider, product identifier, and member station IDs. The canonical Kalshi index value remains the only settlement value. NOAA/ASOS/METAR inputs are predictive/corroborating evidence only. Embedded upstream observations in Kalshi snapshots are not re-used as a direct predictive feed without verified rights.

The Miami member registry stores ICAO IDs, coordinates, elevation, timezone, feed-level ASOS evidence, metadata source URLs, and explicit unknowns for sensor model/install dates. Unknown sensor hardware must remain null/UNVERIFIED rather than guessed.

The canonical hourly index may be accepted only when it has a normal or degraded published value, at least four unique registered members (80% of five), a contributor count consistent with the detail payload, and no unknown member. No station substitution or index reconstruction is permitted.

## Fenced collection queue

Use one durable queue and one global active lease. Claim is atomic under a transaction advisory lock and row lock; each claim receives a monotonically increasing global fencing token. Completion is an atomic RPC with all of:

- dispatch ID
- worker ID
- fencing token
- status = CLAIMED
- lease expiry strictly later than database clock

Expired leases can be reclaimed with a new token. A stale worker must receive LEASE_LOST and cannot mutate the row. Queue claim/finish use Supabase RPCs, not PostgREST update-then-select syntax.

The authenticated scheduled trigger reads the Render origin and cohort key from Vault at runtime. Missing secrets or a non-exact HTTPS origin fail closed without dispatch. The existing health-only cron is retired only by the reviewed migration.

## Safety and rollout

- No live trading, order APIs, or execution capability.
- `probability_publishable=false` and `can_execute=false` remain invariant.
- Do not apply migrations, set secrets, enable the cohort, or deploy before exact-head CI and independent QA/Release acceptance.
- No paid infrastructure or new Render service.
- Historical records remain immutable; any corrected identity is versioned and additive.
- Calibration remains blocked until point-in-time evidence is registered and the 30-sample candidate / 50-sample forward-validation gates are met.

## Verification

1. Unit tests cover the five-station registry, 4-of-5 degraded index acceptance, unknown/duplicate/missing members, and contract-source versus settlement-authority separation.
2. Queue tests prove atomic RPC usage and stale-worker rejection.
3. Migration contract tests pin RLS, least privilege, unique active lease, global token monotonicity, and exact lease predicates.
4. CI runs on the new branch from current main. Production verification follows only after approved merge and deployment.
