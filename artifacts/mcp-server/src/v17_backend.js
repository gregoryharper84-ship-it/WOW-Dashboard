import {
  BACKEND_DEFAULT,
  CAN_EXECUTE,
  RECOMMENDATION_ENVELOPE_IDENTITY_FIELDS,
  TERMINAL_AUTHORITY,
  V17_OPERATIONS,
  V17_TOOLS,
} from "./v17_contract.js";

const PUBLIC_UNAUTHENTICATED_OPERATIONS = new Set([
  "getWowV17BackendHealth",
  "getWowV17Governance",
]);
const READ_ONLY_OPERATIONS = new Set(
  V17_TOOLS.filter((tool) => tool.annotations?.readOnlyHint === true).map((tool) => tool.name),
);
const DEFAULT_429_RETRY_DELAY_MS = 1000;
const MAX_429_RETRY_DELAY_MS = 5000;
const ACCEPTANCE_BACKEND_MARKER = "V17_MCP_ACCEPTANCE_ONLY";

export class V17GatewayError extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.name = "V17GatewayError";
    this.code = code;
    this.details = details;
  }
}

// Hosts may skip schema validation, so enforce the same non-blank rule at the
// gateway: a whitespace-only identity fails closed before any ledger write.
function assertRecommendationEnvelope(args) {
  const invalid = RECOMMENDATION_ENVELOPE_IDENTITY_FIELDS.filter(
    (name) => typeof args?.[name] !== "string" || args[name].trim() === "",
  );
  if (invalid.length) {
    throw new V17GatewayError(
      "MCP_REQUEST_ENVELOPE_INVALID",
      `recordWowV17Recommendations requires non-blank ${invalid.join(", ")}; the record call was rejected before any ledger write.`,
      { invalid_fields: invalid },
    );
  }
}

function baseUrl() {
  return (process.env.WOW_V17_BACKEND_URL || BACKEND_DEFAULT).replace(/\/$/, "");
}

function backendCredentialMode() {
  return (process.env.WOW_MCP_BACKEND_CREDENTIAL_MODE || "action").trim().toLowerCase();
}

function backendKey(mode = backendCredentialMode()) {
  if (mode === "acceptance") return process.env.WOW_MCP_ACCEPTANCE_API_KEY || "";
  return process.env.WOW_ACTION_API_KEY || "";
}

function timeoutFor(operation) {
  const envValue = Number(process.env.WOW_MCP_UPSTREAM_TIMEOUT_MS || "");
  if (Number.isFinite(envValue) && envValue > 0) return envValue;
  return operation.timeoutMs || 30000;
}

function interpolatePath(path, args, pathParams = []) {
  let resolved = path;
  for (const name of pathParams) {
    const value = args?.[name];
    if (value == null || value === "") {
      throw new V17GatewayError("MCP_INPUT_INVALID", `Missing required path parameter: ${name}`, { name });
    }
    resolved = resolved.replace(`{${name}}`, encodeURIComponent(String(value)));
  }
  return resolved;
}

function buildQuery(args, names = []) {
  const params = new URLSearchParams();
  for (const name of names) {
    const value = args?.[name];
    if (value == null) continue;
    params.set(name, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

async function readResponseBody(response) {
  const text = await response.text();
  if (!text) return { payload: {}, wasJson: true };
  try {
    return { payload: JSON.parse(text), wasJson: true };
  } catch {
    return { payload: { raw_text: text }, wasJson: false };
  }
}

function hasGovernedMarkers(payload) {
  if (!isPlainObject(payload)) return false;
  return [
    "status",
    "code",
    "blocker",
    "blockers",
    "rank_eligible",
    "probability_publishable",
    "scoring_attempted",
    "prediction_id",
    "can_execute",
  ].some((key) => Object.prototype.hasOwnProperty.call(payload, key));
}

export function assertNoExecutionAuthority(payload) {
  const queue = [payload];
  while (queue.length) {
    const current = queue.shift();
    if (isPlainObject(current)) {
      if (current.can_execute === true) {
        throw new V17GatewayError(
          "MCP_GOVERNANCE_VIOLATION",
          "Upstream attempted to grant execution authority; the MCP gateway failed closed.",
        );
      }
      for (const value of Object.values(current)) {
        if (isPlainObject(value) || Array.isArray(value)) queue.push(value);
      }
    } else if (Array.isArray(current)) {
      for (const value of current) {
        if (isPlainObject(value) || Array.isArray(value)) queue.push(value);
      }
    }
  }
}

function gatewayMeta(operationName) {
  return {
    adapter: "WOW_V17_MCP_GATEWAY",
    operation_id: operationName,
    terminal_authority: TERMINAL_AUTHORITY,
    can_execute: CAN_EXECUTE,
    dry_run_only: true,
    wager_execution_supported: false,
  };
}

export function decorateGatewayResult(operationName, payload) {
  assertNoExecutionAuthority(payload);
  if (payload && typeof payload === "object" && !Array.isArray(payload)) {
    return { ...payload, mcp_gateway: gatewayMeta(operationName) };
  }
  return { upstream_result: payload, mcp_gateway: gatewayMeta(operationName) };
}

export async function invokeV17Operation(operationName, args = {}, options = {}) {
  const operation = V17_OPERATIONS[operationName];
  if (!operation) {
    throw new V17GatewayError("MCP_TOOL_NOT_REGISTERED", `Unknown WOW V17 MCP operation: ${operationName}`);
  }

  if (operationName === "recordWowV17Recommendations") {
    assertRecommendationEnvelope(args);
  }

  const credentialMode = options.backendCredentialMode ?? backendCredentialMode();
  if (!new Set(["action", "acceptance"]).has(credentialMode)) {
    throw new V17GatewayError(
      "BACKEND_AUTH_MODE_INVALID",
      `Unsupported backend credential mode: ${credentialMode}`,
    );
  }
  const key = options.backendKey ?? backendKey(credentialMode);
  const authRequired = !PUBLIC_UNAUTHENTICATED_OPERATIONS.has(operationName);
  if (!key && authRequired) {
    throw new V17GatewayError(
      "BACKEND_AUTH_NOT_CONFIGURED",
      credentialMode === "acceptance"
        ? "WOW_MCP_ACCEPTANCE_API_KEY is not configured on the MCP gateway. The acceptance credential must remain server-side."
        : "WOW_ACTION_API_KEY is not configured on the MCP gateway. The backend credential must remain server-side.",
    );
  }

  const path = interpolatePath(operation.path, args, operation.pathParams || []);
  const query = buildQuery(args, operation.query || []);
  const url = `${options.baseUrl || baseUrl()}${path}${query}`;
  const headers = {
    Accept: "application/json",
    "User-Agent": "wow-v17-mcp-gateway/1.0",
  };
  if (key) {
    headers.Authorization = `Bearer ${key}`;
    if (credentialMode === "acceptance") {
      headers["X-WOW-MCP-Acceptance"] = ACCEPTANCE_BACKEND_MARKER;
    }
  }

  const request = {
    method: operation.method,
    headers,
    signal: AbortSignal.timeout(options.timeoutMs || timeoutFor(operation)),
  };

  if (operation.method !== "GET") {
    headers["Content-Type"] = "application/json";
    request.body = JSON.stringify(args ?? {});
  }

  const fetchImpl = options.fetchImpl || globalThis.fetch;
  if (typeof fetchImpl !== "function") {
    throw new V17GatewayError("MCP_RUNTIME_FETCH_UNAVAILABLE", "Global fetch is unavailable in this Node runtime.");
  }

  const sleepImpl = options.sleepImpl || ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
  const maxRetryDelayMs = Number.isFinite(options.maxRetryDelayMs) ? options.maxRetryDelayMs : MAX_429_RETRY_DELAY_MS;
  const defaultRetryDelayMs = Number.isFinite(options.defaultRetryDelayMs)
    ? options.defaultRetryDelayMs
    : DEFAULT_429_RETRY_DELAY_MS;
  const canAutoRetry429 = READ_ONLY_OPERATIONS.has(operationName);

  function parseRetryAfterMs(responseHeaders) {
    const raw = responseHeaders?.get?.("retry-after");
    if (!raw) return null;
    const trimmed = String(raw).trim();
    if (/^\d+(?:\.\d+)?$/.test(trimmed)) {
      return Math.max(0, Math.ceil(Number(trimmed) * 1000));
    }
    const parsedDate = Date.parse(trimmed);
    if (Number.isFinite(parsedDate)) {
      return Math.max(0, parsedDate - Date.now());
    }
    return null;
  }

  const maxAttempts = canAutoRetry429 ? 2 : 1;
  let response;
  let payload;
  let wasJson;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const attemptRequest = {
      ...request,
      signal: AbortSignal.timeout(options.timeoutMs || timeoutFor(operation)),
    };
    try {
      response = await fetchImpl(url, attemptRequest);
    } catch (error) {
      const timeout = error?.name === "TimeoutError" || error?.name === "AbortError";
      throw new V17GatewayError(
        timeout ? "ACTION_TRANSPORT_TIMEOUT" : "ACTION_TRANSPORT_FAILURE",
        `WOW V17 backend request failed before a terminal response: ${error?.message || String(error)}`,
        {
          operation_id: operationName,
          recovery_operation_id:
            operationName === "scoreWowPickRequest" ? "lookupWowV17PredictionReceipts" : null,
        },
      );
    }

    ({ payload, wasJson } = await readResponseBody(response));

    // HTTP 429 is authoritative: no WOW V17 backend route returns a governed
    // terminal envelope with it, so a JSON body carrying a generic status or code
    // key is still a rate limit, never a model result.
    if (response.status === 429) {
      assertNoExecutionAuthority(payload);
      const retryAfterMs = parseRetryAfterMs(response.headers);
      const delayMs = retryAfterMs ?? defaultRetryDelayMs;
      if (canAutoRetry429 && attempt < maxAttempts && delayMs <= maxRetryDelayMs) {
        await sleepImpl(delayMs);
        continue;
      }
      throw new V17GatewayError(
        "BACKEND_RATE_LIMITED",
        `WOW V17 backend rate-limited ${operationName} with HTTP 429.${
          operationName === "scoreWowPickRequest"
            ? " Call lookupWowV17PredictionReceipts with the same stable request_id and row_key before retrying."
            : ""
        }`,
        {
          operation_id: operationName,
          upstream_status: 429,
          retry_after_ms: retryAfterMs,
          recovery_operation_id:
            operationName === "scoreWowPickRequest" ? "lookupWowV17PredictionReceipts" : null,
          upstream_payload: payload,
        },
      );
    }
    break;
  }

  if (response.status === 401 || response.status === 403) {
    throw new V17GatewayError(
      "BACKEND_AUTH_FAILED",
      `WOW V17 backend rejected the server-held credential with HTTP ${response.status}.`,
      { operation_id: operationName, upstream_status: response.status },
    );
  }

  if (!response.ok) {
    if (wasJson && hasGovernedMarkers(payload)) {
      return decorateGatewayResult(operationName, payload);
    }
    throw new V17GatewayError(
      "UPSTREAM_HTTP_FAILURE",
      `WOW V17 backend returned non-governed HTTP ${response.status}.`,
      {
        operation_id: operationName,
        upstream_status: response.status,
        upstream_payload: payload,
      },
    );
  }

  return decorateGatewayResult(operationName, payload);
}

export function errorPayload(error, operationName) {
  if (error instanceof V17GatewayError) {
    return {
      ok: false,
      gateway_status: error.code,
      message: error.message,
      details: error.details,
      can_execute: false,
      mcp_gateway: gatewayMeta(operationName),
    };
  }
  return {
    ok: false,
    gateway_status: "MCP_GATEWAY_INTERNAL_ERROR",
    message: error?.message || String(error),
    can_execute: false,
    mcp_gateway: gatewayMeta(operationName),
  };
}
