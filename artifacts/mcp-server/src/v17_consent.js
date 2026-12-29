import { createHash, randomBytes } from 'node:crypto';
import { V17OAuthError } from './v17_oauth.js';
import {
  V17_HEALTH_ONLY_SCOPES,
  V17_HEALTH_TOOL_NAME,
  V17_OWNER_SCORING_SCOPES,
  V17_OWNER_SCORING_TOOLS,
} from './v17_contract.js';

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
// Supabase Auth issues authorization_id as a random alphanumeric string (32 chars), not a UUID.
const requestId = /^[A-Za-z0-9]{32,128}$/;

function exactScopeSet(grants, expected) {
  const actual = new Set(grants);
  const wanted = new Set(expected);
  return actual.size === grants.length && actual.size === wanted.size && [...wanted].every((scope) => actual.has(scope));
}

export function ownerConfig(config, env = process.env) {
  const owner = env.WOW_MCP_OAUTH_OWNER_SUBJECT;
  const client = env.WOW_MCP_OAUTH_OWNER_CLIENT_ID;
  const callback = env.WOW_MCP_OAUTH_CALLBACK;
  const key = env.WOW_MCP_SUPABASE_PUBLISHABLE_KEY;
  const scoringFlag = env.WOW_MCP_OAUTH_OWNER_SCORING;
  if (scoringFlag !== undefined && scoringFlag !== '' && scoringFlag !== '0' && scoringFlag !== '1') {
    throw Error('Invalid owner OAuth configuration');
  }
  const scoring = scoringFlag === '1';
  if (env.WOW_MCP_HEALTH_ONLY !== '1' || !uuid.test(owner) || !uuid.test(client) ||
      !/^sb_publishable_[A-Za-z0-9_-]+$/.test(key) ||
      !/^https:\/\/chatgpt\.com\/(?:connector_platform_oauth_redirect|connector\/oauth\/[a-zA-Z0-9_-]+)$/.test(callback) ||
      config.allowedClientIds.size !== 1 || !config.allowedClientIds.has(client) ||
      config.issuer !== 'https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1' ||
      config.jwksUrl !== config.issuer + '/.well-known/jwks.json' ||
      config.authorizationServers.join() !== config.issuer ||
      config.resourceUrl !== 'https://wow-v17-mcp-candidate-0979556.onrender.com/mcp' ||
      config.audience !== config.resourceUrl || config.scopesSupported.join() !== 'openid' ||
      config.permissionClaim !== 'app_metadata.wow_permissions') throw Error('Invalid owner OAuth configuration');
  return { owner, client, callback, key, issuer: config.issuer, scoring };
}

// Called only after successful signature and claim verification.
export function assertVerifiedOwner(ctx, config, binding) {
  const p = ctx.payload;
  const grants = p.app_metadata?.wow_permissions;
  if (ctx.subject !== binding.owner || ctx.clientId !== binding.client ||
      p.aud !== config.resourceUrl || !uuid.test(ctx.sessionId) || p.role !== 'authenticated' || p.is_anonymous !== false ||
      !Array.isArray(grants) || grants.some((scope) => typeof scope !== 'string')) {
    throw new V17OAuthError('MCP_OWNER_DENIED', 'Owner session required', {status:403});
  }
  const healthOnly = exactScopeSet(grants, V17_HEALTH_ONLY_SCOPES);
  const ownerScoring = binding.scoring === true && exactScopeSet(grants, V17_OWNER_SCORING_SCOPES);
  const allowedTokens = new Set(['openid', ...grants]);
  if ((!healthOnly && !ownerScoring) || [...ctx.permissions].some((scope) => !allowedTokens.has(scope))) {
    throw new V17OAuthError('MCP_OWNER_DENIED', 'Owner session required', {status:403});
  }
  return {
    ...ctx,
    permissions: new Set(grants),
    toolSurface: ownerScoring ? 'owner_scoring' : 'health_only',
    allowedTools: new Set(ownerScoring ? V17_OWNER_SCORING_TOOLS : [V17_HEALTH_TOOL_NAME]),
  };
}

// Executed in the browser. Credentials travel directly to the pinned Supabase origin.
export function signIn({issuer, key, ownerDigest, bindings}, id) {
  let selected;
  const form = document.querySelector('form');
  const status = document.querySelector('p');
  const choices = document.querySelector('section');
  let token;
  function fail() {
    token = undefined;
    form.hidden = choices.hidden = true;
    status.textContent = 'Request unavailable. Restart from ChatGPT.';
  }
  async function api(path, body) {
    const headers = {apikey:key, 'Content-Type':'application/json'};
    if (token) headers.Authorization = 'Bearer ' + token;
    const response = await fetch(issuer + path, {
      method: body ? 'POST' : 'GET', headers, body: JSON.stringify(body),
      credentials:'omit', redirect:'error', cache:'no-store', signal:AbortSignal.timeout(15000)
    });
    if (!response.ok) throw Error();
    return response.json();
  }
  function finish(result) {
    token = undefined;
    const url = new URL(result.redirect_url);
    if (!selected || url.origin + url.pathname !== selected.callback || url.username || url.password || url.hash ||
        !(url.searchParams.has('code') || url.searchParams.has('error'))) return fail();
    location.replace(url.href);
  }
  const path = '/oauth/authorizations/' + id;
  form.onsubmit = async event => {
    event.preventDefault();
    if (form.hidden) return;
    form.hidden = true;
    status.textContent = 'Checking request…';
    try {
      const data = Object.fromEntries(new FormData(form));
      form.reset();
      const login = await api('/token?grant_type=password', data);
      if (!login.access_token) return fail();
      token = login.access_token;
      const user = await api('/user');
      const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(user.id));
      const digest = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2,'0')).join('');
      if (digest !== ownerDigest || user.is_anonymous || !user.email_confirmed_at) return fail();
      const details = await api(path);
      if (details.redirect_url) {
        // An already-consented request is only usable if its redirect matches
        // one of the admitted bindings; no unregistered redirect is allowed.
        const redirect = new URL(details.redirect_url);
        selected = bindings.find(b => redirect.origin + redirect.pathname === b.callback);
        return finish(details);
      }
      selected = bindings.find(b => details.client?.id === b.client && details.redirect_uri === b.callback);
      if (details.authorization_id !== id || !selected ||
          details.user?.id !== user.id || details.scope !== 'openid') return fail();
      status.textContent = (selected.extension
        ? 'Allow the WOW Chrome extension to start bounded governed Daily scans and verify immutable receipts? Return to '
        : selected.scoring
        ? 'Allow ChatGPT WOW V17 MCP to identify you (openid), read backend health, and score governed pick requests plus read their immutable receipts? Return to '
        : 'Allow ChatGPT WOW V17 MCP to identify you (openid) and read backend health only? Return to ') + selected.callback;
      choices.hidden = false;
      for (const button of choices.querySelectorAll('button')) button.onclick = async () => {
        if (choices.hidden) return;
        choices.hidden = true;
        try { finish(await api(path + '/consent', {action:button.value})); }
        catch { fail(); }
      };
      setTimeout(fail, 120000);
    } catch { fail(); }
  };
}

export function consent(req, res, url, binding, extension = null) {
  const ids = url.searchParams.getAll('authorization_id');
  res.setHeader('Cache-Control','no-store');
  res.setHeader('Referrer-Policy','no-referrer');
  res.setHeader('X-Content-Type-Options','nosniff');
  if (req.method !== 'GET' || ids.length !== 1 || !requestId.test(ids[0])) {
    res.writeHead(400);
    return res.end('Invalid authorization request');
  }
  const { owner, issuer, key } = binding;
  const bindings = [binding, ...(extension ? [extension] : [])].map(({client,callback,scoring,extension})=>({client,callback,scoring:Boolean(scoring),extension:Boolean(extension)}));
  const publicConfig = {issuer,key,bindings,ownerDigest:createHash('sha256').update(owner).digest('hex')};
  const nonce = randomBytes(24).toString('base64');
  res.writeHead(200, {'Content-Type':'text/html; charset=utf-8',
    'Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; connect-src " +
      new URL(binding.issuer).origin + "; script-src 'nonce-" + nonce + "'"});
  res.end(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>WOW owner consent</title><main><h1>WOW V17</h1><p>Sign in with your verified owner account.</p>
    <form method="post"><label>Email <input required type="email" name="email" autocomplete="username"></label>
    <label>Password <input required type="password" name="password" autocomplete="current-password"></label>
    <button>Sign in</button></form><section hidden><button value="approve">Allow</button>
    <button value="deny">Deny</button></section></main>
    <script nonce="${nonce}">(${signIn})(${JSON.stringify(publicConfig)}, "${ids[0]}")</script>`);
}

