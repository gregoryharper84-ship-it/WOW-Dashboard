import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import { runHealthOnlySmoke } from './v17_health_smoke.js';

async function connect(url, token) {
  const client = new Client({name:'wow-v17-health-only-acceptance',version:'1.0.0'},{capabilities:{}});
  const transport = new StreamableHTTPClientTransport(url,{requestInit:{headers:{Authorization:`Bearer ${token}`},redirect:'error'}});
  try { await client.connect(transport); return client; }
  catch (error) { try { await client.close(); } catch {} throw error; }
}
try {
  const result = await runHealthOnlySmoke({remoteUrl:process.env.WOW_MCP_REMOTE_URL,token:process.env.WOW_MCP_AUTH_TOKEN,fetchImpl:fetch,connect});
  console.log(`WOW_V17_REMOTE_HEALTH_ACCEPTANCE ${JSON.stringify(result)}`);
} catch (error) {
  // Never print token, response body, URL, transport exception or arbitrary upstream message.
  const reason = /^MCP_SMOKE_[A-Z_]+$/.test(error?.message || '') ? error.message : 'MCP_SMOKE_TRANSPORT_OR_PROTOCOL_FAILED';
  console.error(`WOW_V17_REMOTE_HEALTH_ACCEPTANCE ${JSON.stringify({ok:false,reason,protected_parity_verified:false,scoring_attempted:false,can_execute:false})}`);
  process.exitCode=1;
}
