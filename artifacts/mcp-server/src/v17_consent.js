import { createHash, randomBytes } from 'node:crypto';
import { V17OAuthError } from './v17_oauth.js';

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
// Supabase Auth issues authorization_id as a random alphanumeric string (32 chars), not a UUID.
const requestId = /^[A-Za-z0-9]{32,128}$/;

// Fixed access profiles. Configuration picks one by name and can never supply its own
// permission list. Keep in step with 20261218_v17_owner_access_profiles.sql.
export const OWNER_PROFILES = Object.freeze({
  health: Object.freeze(['wow.runtime.read']),
  scoring: Object.freeze(['wow.evidence.read', 'wow.governance.read', 'wow.predictions.read',
    'wow.predictions.score', 'wow.runtime.read']),
});
// Each profile also needs its matching WOW_MCP_HEALTH_ONLY value, so no single setting widens access.
const PROFILE_HEALTH_ONLY = Object.freeze({ health: '1', scoring: '0' });
const PROFILE_ACCESS = Object.freeze({
  health: 'read backend health only?',
  scoring: 'run WOW scoring, which saves prediction receipts, and read WOW evidence, governance and receipts? ' +
    'It cannot record or settle recommendations, run daily jobs or place bets.',
});
export const SCORING_INSTRUCTIONS = 'This connection can score and read receipts. It cannot record, settle or publish ' +
  'recommendations. Report each result with its exact V17 status, including holds and typed failures, and do not present ' +
  'it as a recommendation: that needs a recorded row with display_authorized=true. can_execute=false.';

export function ownerConfig(config, env = process.env) {
  const owner = env.WOW_MCP_OAUTH_OWNER_SUBJECT;
  const client = env.WOW_MCP_OAUTH_OWNER_CLIENT_ID;
  const callback = env.WOW_MCP_OAUTH_CALLBACK;
  const key = env.WOW_MCP_SUPABASE_PUBLISHABLE_KEY;
  const profile = env.WOW_MCP_OAUTH_OWNER_PROFILE || 'health';
  const grants = Object.hasOwn(OWNER_PROFILES, profile) ? OWNER_PROFILES[profile] : null;
  if (!grants || env.WOW_MCP_HEALTH_ONLY !== PROFILE_HEALTH_ONLY[profile] || !uuid.test(owner) || !uuid.test(client) ||
      !/^sb_publishable_[A-Za-z0-9_-]+$/.test(key) ||
      !/^https:\/\/chatgpt\.com\/(?:connector_platform_oauth_redirect|connector\/oauth\/[a-zA-Z0-9_-]+)$/.test(callback) ||
      config.allowedClientIds.size !== 1 || !config.allowedClientIds.has(client) ||
      config.issuer !== 'https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1' ||
      config.jwksUrl !== config.issuer + '/.well-known/jwks.json' ||
      config.authorizationServers.join() !== config.issuer ||
      config.resourceUrl !== 'https://wow-v17-mcp-candidate-0979556.onrender.com/mcp' ||
      config.audience !== config.resourceUrl || config.scopesSupported.join() !== 'openid' ||
      config.permissionClaim !== 'app_metadata.wow_permissions') throw Error('Invalid owner OAuth configuration');
  return { owner, client, callback, key, issuer: config.issuer, profile, grants };
}

// Called only after successful signature and claim verification.
export function assertVerifiedOwner(ctx, config, binding) {
  const p = ctx.payload;
  const grants = p.app_metadata?.wow_permissions;
  if (ctx.subject !== binding.owner || ctx.clientId !== binding.client ||
      p.aud !== config.resourceUrl || !uuid.test(ctx.sessionId) || p.role !== 'authenticated' || p.is_anonymous !== false ||
      !Array.isArray(grants) || grants.length !== binding.grants.length || new Set(grants).size !== grants.length ||
      !grants.every(v => binding.grants.includes(v)) ||
      [...ctx.permissions].some(v => v !== 'openid' && !binding.grants.includes(v))) {
    throw new V17OAuthError('MCP_OWNER_DENIED', 'Owner session required', {status:403});
  }
  return { ...ctx, permissions: new Set(grants) };
}

// Executed in the browser. Credentials travel directly to the pinned Supabase origin.
export function signIn({issuer, client, callback, key, access, ownerDigest}, id) {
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
    if (url.origin + url.pathname !== callback || url.username || url.password || url.hash ||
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
      if (details.redirect_url) return finish(details);
      if (details.authorization_id !== id || details.client?.id !== client ||
          details.user?.id !== user.id || details.redirect_uri !== callback ||
          details.scope !== 'openid') return fail();
      status.textContent = 'Allow ChatGPT WOW V17 MCP to identify you (openid) and ' + access + ' Return to ' + callback;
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

export function consent(req, res, url, binding) {
  const ids = url.searchParams.getAll('authorization_id');
  res.setHeader('Cache-Control','no-store');
  res.setHeader('Referrer-Policy','no-referrer');
  res.setHeader('X-Content-Type-Options','nosniff');
  if (req.method !== 'GET' || ids.length !== 1 || !requestId.test(ids[0])) {
    res.writeHead(400);
    return res.end('Invalid authorization request');
  }
  const { owner, profile, grants, ...publicConfig } = binding;
  publicConfig.access = PROFILE_ACCESS[profile];
  publicConfig.ownerDigest = createHash('sha256').update(owner).digest('hex');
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
