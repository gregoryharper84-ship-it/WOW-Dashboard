/** Review-only health-mode acceptance. No scoring, recommendation, or settlement calls. */
const HEALTH = 'getWowV17BackendHealth';
const TERMINAL = 'V17_TERMINAL_REDUCER';
function requirePass(ok, code) { if (!ok) throw new Error(code); }
export function validateRemoteUrl(raw) {
  let u; try { u = new URL(raw); } catch { throw new Error('MCP_SMOKE_URL_INVALID'); }
  requirePass(u.protocol === 'https:' && u.pathname === '/mcp' && !u.username && !u.password && !u.search && !u.hash, 'MCP_SMOKE_URL_INVALID');
  return u;
}
export function verifyGatewayHealth(health) {
  requirePass(health?.ok === true && health?.health_only === true, 'MCP_SMOKE_HEALTH_ONLY_NOT_VERIFIED');
  requirePass(health.can_execute === false && health.terminal_authority === TERMINAL, 'MCP_SMOKE_GOVERNANCE_INVALID');
  requirePass(['oauth', 'shared-token'].includes(health.auth_mode), 'MCP_SMOKE_AUTH_NOT_ENABLED');
  if (health.auth_mode === 'oauth') requirePass(health.oauth_configured === true, 'MCP_SMOKE_OAUTH_NOT_CONFIGURED');
}
export async function runHealthOnlySmoke({ remoteUrl, token, fetchImpl, connect }) {
  const url = validateRemoteUrl(remoteUrl);
  requirePass(typeof token === 'string' && token.length > 0 && token.trim() === token && !/[\r\n]/.test(token), 'MCP_SMOKE_TOKEN_REQUIRED');
  const healthUrl = new URL('/healthz', url);
  const response = await fetchImpl(healthUrl, {method:'GET', redirect:'error', signal:AbortSignal.timeout(15000)});
  requirePass(response.ok, 'MCP_SMOKE_HEALTH_HTTP_FAILED');
  const gateway = await response.json();
  verifyGatewayHealth(gateway);
  // A separate anonymous HTTP request must fail before any MCP session.
  const anonymous = await fetchImpl(url, {method:'POST', redirect:'error', headers:{'Content-Type':'application/json','Accept':'application/json, text/event-stream'}, body:'{}',signal:AbortSignal.timeout(15000)});
  requirePass(anonymous.status === 401, 'MCP_SMOKE_ANONYMOUS_NOT_DENIED');
  let client;
  try {
    client = await connect(url, token);
    const listing = await client.listTools();
    requirePass(Array.isArray(listing?.tools) && listing.tools.length === 1 && !listing.nextCursor && listing.tools[0]?.name === HEALTH && listing.tools[0]?.annotations?.readOnlyHint === true, 'MCP_SMOKE_TOOL_SURFACE_MISMATCH');
    // Never call a hidden scorer, even as a negative test, on a hosted gateway.
    const result = await client.callTool({name:HEALTH,arguments:{}});
    const payload = result?.structuredContent;
    requirePass(result?.isError !== true && payload?.status === 'ok', 'MCP_SMOKE_BACKEND_HEALTH_FAILED');
    requirePass(payload.can_execute === false && payload.mcp_gateway?.can_execute === false && payload.mcp_gateway?.terminal_authority === TERMINAL, 'MCP_SMOKE_BACKEND_GOVERNANCE_INVALID');
    return {ok:true, acceptance:'REMOTE_MCP_HEALTH_ONLY_READS_VERIFIED',auth_mode:gateway.auth_mode,tool_count:1,anonymous_denied:true,backend_health:'ok',protected_parity_verified:false,scoring_attempted:false,can_execute:false};
  } finally { if (client) await client.close(); }
}
