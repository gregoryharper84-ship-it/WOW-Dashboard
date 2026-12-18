# WOW V17 MCP Stage 3 — governed scoring connectivity

Status: `SOURCE_PROPOSAL / HOSTED_ACCEPTANCE_PENDING`

Change class: **Class B** integration and authorization boundary only. No model
mathematics, fitted artifacts, calibration, thresholds, terminal reduction, or
execution authority changes.

## Actual plugin registration and authorization boundary (observed 2026-12-18)

The existing ChatGPT plugin is registered in the **wow-engine-validation**
Supabase project (`iczfhsmjrrafhvcpmqhr`):

- OAuth client row (`auth.oauth_clients`): name `WOW V17 ChatGPT`,
  `client_type=public`, `token_endpoint_auth_method=none`,
  `grant_types=authorization_code,refresh_token`, redirect
  `https://chatgpt.com/connector/oauth/jO2I1IP21siP`, client id
  `5744184f-d830-4bcc-a0d5-98983abfb542`.
- Allowlist row (`wow_private.wow_mcp_oauth_client_permissions`): same client
  id, `enabled=true`, owner subject bound, resource audience
  `https://wow-v17-mcp-candidate-0979556.onrender.com/mcp`, Stage 2 permissions
  `["wow.runtime.read"]`.
- Supabase Auth custom access token hook functions present:
  `wow_private.wow_mcp_owner_health_hook` (Stage 2) and
  `wow_private.wow_mcp_custom_access_token_hook` (earlier general candidate).

The authorization boundary is split across three existing layers:

1. **Supabase Auth hook** mints the resource-restricted `aud` and signed
   `app_metadata.wow_permissions` only for the bound owner/client/session.
2. **WOW V17 MCP gateway** validates JWT signature, issuer, exact resource
   audience, expiry, client allowlist, subject, session, and exact permission
   set; it exposes only the tools allowed for that token's permission surface;
   the backend `WOW_ACTION_API_KEY` stays server-side only.
3. **Governed backend** keeps `can_execute=false`, `V17_TERMINAL_REDUCER`,
   fitted-specialist authority, and immutable prediction receipts.

## Stage 3 behavior

`WOW_MCP_OAUTH_OWNER_SCORING=1` is an explicit opt-in. `WOW_MCP_HEALTH_ONLY=1`
must remain set, so the gateway never disables health-only restriction globally.

- Restricted token grant: exact `["wow.runtime.read"]` → only
  `getWowV17BackendHealth`.
- Owner scoring grant: exact
  `["wow.runtime.read","wow.predictions.score","wow.predictions.read"]` → only
  `getWowV17BackendHealth`, `scoreWowPickRequest`, and
  `lookupWowV17PredictionReceipts`.
- Any other grant, extra scope, wrong subject/client/audience/session, or hidden
  operation call fails closed with `can_execute=false`.
- The owner scoring surface reuses the existing 31-operation WOW contract
  (`scoreWowPickRequest` → `POST /score-pick-request`,
  `lookupWowV17PredictionReceipts` → `POST /v17/prediction-receipts/lookup`) and
  preserves the 17-operation LLP gateway separation pinned by #3235.

## Review-only SQL

`artifacts/wow-engine/v17/sql/20261218_v17_owner_scoring.sql` adds
`wow_private.wow_mcp_owner_scoring_hook`. It accepts only the exact restricted
health grant or the exact owner scoring grant for the existing owner/client/aud
binding. It is **not applied** by merge. Updating the allowlist row, selecting
the hook in Supabase Auth, deploying the gateway, and setting
`WOW_MCP_OAUTH_OWNER_SCORING=1` (plus the existing server-side
`WOW_ACTION_API_KEY`) remain separate owner-authorized production actions.

## Validation

- Gateway Node tests cover authorized owner scoring, restricted health-only
  access, unauthorized identity/audience/grant rejection, hidden tool rejection,
  session surface upgrade rejection, backend Bearer injection, and no secret
  leakage.
- Python tests cover the review-only SQL pins, 31/17 operation separation,
  authentic fitted NFL and MLB prop execution from real artifact files, and
  immutable pregame receipt reconciliation through the existing lookup runtime.
- A disposable PostgreSQL contract applies the permission-claim, Stage 2, and
  Stage 3 SQL, then executes `wow_mcp_owner_scoring_hook` to verify exact health
  and owner-scoring grants, order-insensitive allowlist matching, fail-closed
  rejection, and least-privilege execute grants.
- `can_execute=false` and `V17_TERMINAL_REDUCER` remain invariant.
