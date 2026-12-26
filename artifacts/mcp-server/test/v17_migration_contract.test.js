import assert from "node:assert/strict";
import test from "node:test";

import {
  BACKEND_DEFAULT,
  CAN_EXECUTE,
  TERMINAL_AUTHORITY,
  V17_OPERATIONS,
  V17_OWNER_SCORING_TOOLS,
  V17_TOOLS,
  V17_TOOL_NAMES,
  assertV17Contract,
} from "../src/v17_contract.js";
import {
  V17GatewayError,
  decorateGatewayResult,
  errorPayload,
  invokeV17Operation,
} from "../src/v17_backend.js";
import { createV17McpServer, getV17VisibleTools } from "../src/v17_server.js";

const EXPECTED_TOOLS = [
  "getWowV17BackendHealth",
  "getWowV17Governance",
  "getWowV17HostContract",
  "getWowV17DetailedEvidenceContract",
  "getWowV17Capabilities",
  "getWowV17RundownMarketHealth",
  "getWowV17OddsApiMarketHealth",
  "getWowV17CompactEspnDiscovery",
  "scoreWowPickRequest",
  "scoreWowProp",
  "runWowV17DailySnapshot",
  "readWowV17DailySnapshotRowDetail",
  "scoreWowV17TeamEventFromWowHost",
  "lookupWowV17PredictionReceipts",
  "recordWowV17Recommendations",
  "settleWowV17Recommendations",
];

test("V17 MCP exposes exactly the governed Action replacement surface", () => {
  assert.equal(assertV17Contract(), true);
  assert.deepEqual(V17_TOOL_NAMES, EXPECTED_TOOLS);
  assert.equal(V17_TOOLS.length, 16);
  assert.equal(Object.keys(V17_OPERATIONS).length, 16);
});

test("migration invariants preserve terminal authority and no execution", () => {
  assert.equal(CAN_EXECUTE, false);
  assert.equal(TERMINAL_AUTHORITY, "V17_TERMINAL_REDUCER");
  assert.equal(BACKEND_DEFAULT, "https://wow-governed-probability-engine.onrender.com");

  const forbidden = /(place|submit|execute|route|approve|cancel).*(bet|wager|order)|(?:bet|wager|order).*(place|submit|execute|route|approve|cancel)/i;
  assert.deepEqual(V17_TOOL_NAMES.filter((name) => forbidden.test(name)), []);
});

test("read/write annotations do not mislabel stateful scoring as read-only", () => {
  const byName = Object.fromEntries(V17_TOOLS.map((entry) => [entry.name, entry]));
  for (const name of [
    "scoreWowPickRequest",
    "scoreWowProp",
    "runWowV17DailySnapshot",
    "scoreWowV17TeamEventFromWowHost",
    "recordWowV17Recommendations",
    "settleWowV17Recommendations",
  ]) {
    assert.equal(byName[name].annotations.readOnlyHint, false, name);
    assert.equal(byName[name].annotations.destructiveHint, false, name);
  }
  for (const name of [
    "getWowV17BackendHealth",
    "getWowV17Governance",
    "getWowV17HostContract",
    "getWowV17DetailedEvidenceContract",
    "getWowV17Capabilities",
    "getWowV17RundownMarketHealth",
    "getWowV17OddsApiMarketHealth",
    "getWowV17CompactEspnDiscovery",
    "readWowV17DailySnapshotRowDetail",
    "lookupWowV17PredictionReceipts",
  ]) {
    assert.equal(byName[name].annotations.readOnlyHint, true, name);
  }
});

test("Action operation IDs map to the existing V17 backend routes", () => {
  assert.deepEqual(V17_OPERATIONS.scoreWowPickRequest, {
    method: "POST",
    path: "/score-pick-request",
    scope: "wow.predictions.score",
    timeoutMs: 330000,
  });
  assert.equal(V17_OPERATIONS.lookupWowV17PredictionReceipts.path, "/v17/prediction-receipts/lookup");
  assert.equal(V17_OPERATIONS.runWowV17DailySnapshot.path, "/v17/daily-snapshot-run");
  assert.equal(V17_OPERATIONS.scoreWowV17TeamEventFromWowHost.path, "/score-team-event");
  assert.equal(V17_OPERATIONS.recordWowV17Recommendations.path, "/record-recommendations");
  assert.equal(V17_OPERATIONS.settleWowV17Recommendations.path, "/settle-recommendations");
});

test("backend key stays server-side and bearer auth is injected by the gateway", async () => {
  let observedUrl;
  let observedRequest;
  const fetchImpl = async (url, request) => {
    observedUrl = url;
    observedRequest = request;
    return new Response(JSON.stringify({ ok: true, can_execute: false }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };

  const result = await invokeV17Operation("getWowV17HostContract", {}, {
    fetchImpl,
    backendKey: "server-secret",
    baseUrl: "https://backend.example",
  });

  assert.equal(observedUrl, "https://backend.example/v17/host-contract");
  assert.equal(observedRequest.headers.Authorization, "Bearer server-secret");
  assert.equal(JSON.stringify(result).includes("server-secret"), false);
  assert.equal(result.mcp_gateway.can_execute, false);
});

test("Daily row detail substitutes run_id and forwards only bounded query fields", async () => {
  let observedUrl;
  const fetchImpl = async (url) => {
    observedUrl = url;
    return new Response(JSON.stringify({ ok: true, can_execute: false }), { status: 200 });
  };
  await invokeV17Operation(
    "readWowV17DailySnapshotRowDetail",
    { run_id: "run/abc", offset: 5, limit: 10, ignored: "do-not-forward" },
    { fetchImpl, backendKey: "secret", baseUrl: "https://backend.example" },
  );
  assert.equal(observedUrl, "https://backend.example/v17/daily-snapshot-run/run%2Fabc/rows?offset=5&limit=10");
});

test("all core governed model failures survive non-2xx responses without gateway relabeling", async () => {
  for (const status of [
    "MODEL_UNAVAILABLE",
    "MODEL_INPUTS_INSUFFICIENT",
    "MODEL_SCORER_FAILED",
    "MODEL_OUTPUT_INVALID",
  ]) {
    const fetchImpl = async () => new Response(
      JSON.stringify({ status, blocker: `${status}_DETAIL`, scoring_attempted: status !== "MODEL_UNAVAILABLE", can_execute: false }),
      { status: 422, headers: { "content-type": "application/json" } },
    );

    const result = await invokeV17Operation(
      "scoreWowPickRequest",
      { request_id: "req-1", rows: [{ row_key: "row-1" }] },
      { fetchImpl, backendKey: "secret", baseUrl: "https://backend.example" },
    );

    assert.equal(result.status, status);
    assert.equal(result.blocker, `${status}_DETAIL`);
    assert.equal(Object.prototype.hasOwnProperty.call(result, "gateway_status"), false);
    assert.equal(result.can_execute, false);
    assert.equal(result.mcp_gateway.can_execute, false);
  }
});

test("later market failure cannot erase an already valid sporting probability", async () => {
  const fetchImpl = async () => new Response(
    JSON.stringify({
      status: "MARKET_DATA_UNAVAILABLE",
      sporting_probability: 0.631,
      probability_publishable: true,
      rank_eligible: false,
      blockers: ["MARKET_DATA_UNAVAILABLE"],
      can_execute: false,
    }),
    { status: 409, headers: { "content-type": "application/json" } },
  );

  const result = await invokeV17Operation(
    "scoreWowV17TeamEventFromWowHost",
    { event_key: "acceptance" },
    { fetchImpl, backendKey: "secret", baseUrl: "https://backend.example" },
  );

  assert.equal(result.status, "MARKET_DATA_UNAVAILABLE");
  assert.equal(result.sporting_probability, 0.631);
  assert.equal(result.probability_publishable, true);
  assert.equal(result.rank_eligible, false);
});

test("non-governed upstream HTTP failures stay transport-layer failures", async () => {
  const fetchImpl = async () => new Response("bad gateway", { status: 502 });
  await assert.rejects(
    invokeV17Operation("getWowV17Capabilities", {}, { fetchImpl, backendKey: "secret", baseUrl: "https://backend.example" }),
    (error) => error instanceof V17GatewayError && error.code === "UPSTREAM_HTTP_FAILURE",
  );
});

test("backend authentication failure remains distinct from model failure", async () => {
  const fetchImpl = async () => new Response(JSON.stringify({ detail: "unauthorized" }), { status: 401 });
  await assert.rejects(
    invokeV17Operation("getWowV17Capabilities", {}, { fetchImpl, backendKey: "bad", baseUrl: "https://backend.example" }),
    (error) => error instanceof V17GatewayError && error.code === "BACKEND_AUTH_FAILED",
  );
});

test("upstream can_execute=true fails closed instead of being relayed", async () => {
  const fetchImpl = async () => new Response(
    JSON.stringify({ ok: true, nested: { can_execute: true } }),
    { status: 200, headers: { "content-type": "application/json" } },
  );
  await assert.rejects(
    invokeV17Operation("getWowV17Governance", {}, { fetchImpl, backendKey: "secret", baseUrl: "https://backend.example" }),
    (error) => error instanceof V17GatewayError && error.code === "MCP_GOVERNANCE_VIOLATION",
  );
});

test("transport ambiguity tells Pick Request callers to recover receipts before retry", async () => {
  const fetchImpl = async () => {
    const error = new Error("socket disconnected");
    error.name = "TypeError";
    throw error;
  };
  await assert.rejects(
    invokeV17Operation(
      "scoreWowPickRequest",
      { request_id: "req-2", rows: [] },
      { fetchImpl, backendKey: "secret", baseUrl: "https://backend.example" },
    ),
    (error) => {
      assert.equal(error.code, "ACTION_TRANSPORT_FAILURE");
      assert.equal(error.details.recovery_operation_id, "lookupWowV17PredictionReceipts");
      return true;
    },
  );
});

test("missing backend credential fails closed", async () => {
  await assert.rejects(
    invokeV17Operation("getWowV17Capabilities", {}, { backendKey: "", fetchImpl: async () => { throw new Error("should not run"); } }),
    (error) => error instanceof V17GatewayError && error.code === "BACKEND_AUTH_NOT_CONFIGURED",
  );
});

test("gateway decoration preserves backend payload and adds only safety metadata", () => {
  const out = decorateGatewayResult("getWowV17BackendHealth", { ok: true, runtime_generation: "V17_ACTIVE", can_execute: false });
  assert.equal(out.ok, true);
  assert.equal(out.runtime_generation, "V17_ACTIVE");
  assert.equal(out.mcp_gateway.terminal_authority, "V17_TERMINAL_REDUCER");
  assert.equal(out.mcp_gateway.can_execute, false);
});

test("error payload remains typed and non-executable", () => {
  const out = errorPayload(new V17GatewayError("ACTION_TRANSPORT_FAILURE", "network failed"), "scoreWowPickRequest");
  assert.equal(out.gateway_status, "ACTION_TRANSPORT_FAILURE");
  assert.equal(out.can_execute, false);
  assert.equal(out.mcp_gateway.can_execute, false);
});

test("MCP server factory loads using the installed protocol SDK", () => {
  const server = createV17McpServer({ backend: { backendKey: "test-only" } });
  assert.ok(server);
});


test("health-only candidate exposes the safe single-tool surface; normal production registry stays unchanged", () => {
  assert.deepEqual(getV17VisibleTools({ healthOnly: true }).map((entry) => entry.name), ["getWowV17BackendHealth"]);
  assert.equal(getV17VisibleTools({ healthOnly: true })[0].annotations.readOnlyHint, true);
  assert.deepEqual(getV17VisibleTools().map((entry) => entry.name), EXPECTED_TOOLS);
  const server = createV17McpServer({ healthOnly: true, backend: { backendKey: "test-only" } });
  assert.ok(server);
});

test("stage 3 owner scoring surface is exact and reuses the governed operation scopes", () => {
  assert.deepEqual(V17_OWNER_SCORING_TOOLS, [
    "getWowV17BackendHealth",
    "scoreWowPickRequest",
    "lookupWowV17PredictionReceipts",
  ]);
  assert.deepEqual(
    getV17VisibleTools({ allowedTools: V17_OWNER_SCORING_TOOLS }).map((entry) => entry.name),
    V17_OWNER_SCORING_TOOLS,
  );
  assert.deepEqual([...new Set(V17_OWNER_SCORING_TOOLS.map((name) => V17_OPERATIONS[name].scope))].sort(), [
    "wow.predictions.read",
    "wow.predictions.score",
    "wow.runtime.read",
  ]);
  assert.throws(() => getV17VisibleTools({ allowedTools: ["placeBet"] }), /MCP_VISIBLE_TOOL_UNKNOWN/);
});

test("read-only operations perform one bounded Retry-After retry on HTTP 429 while stateful scoring fails closed with receipt recovery", async () => {
  let healthCalls = 0;
  const slept = [];
  const healthResult = await invokeV17Operation(
    "getWowV17BackendHealth",
    {},
    {
      baseUrl: "https://backend.example",
      sleepImpl: async (ms) => { slept.push(ms); },
      fetchImpl: async () => {
        healthCalls += 1;
        if (healthCalls === 1) {
          return new Response("Too Many Requests", {
            status: 429,
            headers: { "retry-after": "2" },
          });
        }
        return new Response(JSON.stringify({ status: "ok", runtime_generation: "V17_ACTIVE", can_execute: false }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      },
    },
  );
  assert.equal(healthCalls, 2);
  assert.deepEqual(slept, [2000]);
  assert.equal(healthResult.status, "ok");
  assert.equal(healthResult.can_execute, false);

  let scoreCalls = 0;
  await assert.rejects(
    invokeV17Operation(
      "scoreWowPickRequest",
      { request_id: "req-429", rows: [{ row_key: "row-1" }] },
      {
        backendKey: "secret",
        baseUrl: "https://backend.example",
        sleepImpl: async () => { throw new Error("must not sleep or retry stateful scoring"); },
        fetchImpl: async () => {
          scoreCalls += 1;
          return new Response("Too Many Requests", {
            status: 429,
            headers: { "retry-after": "3" },
          });
        },
      },
    ),
    (error) => {
      assert.equal(error instanceof V17GatewayError, true);
      assert.equal(error.code, "BACKEND_RATE_LIMITED");
      assert.equal(error.details.upstream_status, 429);
      assert.equal(error.details.retry_after_ms, 3000);
      assert.equal(error.details.recovery_operation_id, "lookupWowV17PredictionReceipts");
      return true;
    },
  );
  assert.equal(scoreCalls, 1);
});

const GENERIC_JSON_429_BODIES = [
  { status: 429, message: "Too Many Requests" },
  { code: "RATE_LIMITED", message: "Too Many Requests" },
];

function json429(body, headers = {}) {
  return new Response(JSON.stringify(body), {
    status: 429,
    headers: { "content-type": "application/json", ...headers },
  });
}

for (const body of GENERIC_JSON_429_BODIES) {
  const label = JSON.stringify(body);

  test(`read-only health retries a generic JSON 429 once, then recovers: ${label}`, async () => {
    let calls = 0;
    const slept = [];
    const result = await invokeV17Operation("getWowV17BackendHealth", {}, {
      baseUrl: "https://backend.example",
      sleepImpl: async (ms) => { slept.push(ms); },
      fetchImpl: async () => {
        calls += 1;
        if (calls === 1) return json429(body, { "retry-after": "2" });
        return new Response(JSON.stringify({ status: "ok", can_execute: false }), { status: 200 });
      },
    });
    assert.equal(calls, 2);
    assert.deepEqual(slept, [2000]);
    assert.equal(result.status, "ok");
  });

  test(`read-only health fails typed after two generic JSON 429s: ${label}`, async () => {
    let calls = 0;
    const slept = [];
    await assert.rejects(
      invokeV17Operation("getWowV17BackendHealth", {}, {
        baseUrl: "https://backend.example",
        sleepImpl: async (ms) => { slept.push(ms); },
        fetchImpl: async () => { calls += 1; return json429(body); },
      }),
      (error) => {
        assert.equal(error instanceof V17GatewayError, true);
        assert.equal(error.code, "BACKEND_RATE_LIMITED");
        assert.equal(error.details.upstream_status, 429);
        assert.equal(error.details.recovery_operation_id, null);
        return true;
      },
    );
    assert.equal(calls, 2);
    assert.deepEqual(slept, [1000]);
  });

  test(`stateful scoring sends one request and keeps receipt recovery on a generic JSON 429: ${label}`, async () => {
    const sent = [];
    await assert.rejects(
      invokeV17Operation(
        "scoreWowPickRequest",
        { request_id: "req-json-429", rows: [{ row_key: "row-1" }] },
        {
          backendKey: "secret",
          baseUrl: "https://backend.example",
          sleepImpl: async () => { throw new Error("must not sleep or retry stateful scoring"); },
          fetchImpl: async (_url, request) => {
            sent.push(JSON.parse(request.body));
            return json429(body, { "retry-after": "1" });
          },
        },
      ),
      (error) => {
        assert.equal(error instanceof V17GatewayError, true);
        assert.equal(error.code, "BACKEND_RATE_LIMITED");
        assert.equal(error.details.retry_after_ms, 1000);
        assert.equal(error.details.recovery_operation_id, "lookupWowV17PredictionReceipts");
        assert.match(error.message, /same stable request_id and row_key/);
        assert.deepEqual(error.details.upstream_payload, body);
        return true;
      },
    );
    assert.deepEqual(sent, [{ request_id: "req-json-429", rows: [{ row_key: "row-1" }] }]);
  });
}

test("read-only health does not wait for a Retry-After above the bound", async () => {
  let calls = 0;
  await assert.rejects(
    invokeV17Operation("getWowV17BackendHealth", {}, {
      baseUrl: "https://backend.example",
      sleepImpl: async () => { throw new Error("must not sleep past the bound"); },
      fetchImpl: async () => { calls += 1; return json429({ status: 429 }, { "retry-after": "6" }); },
    }),
    (error) => error.code === "BACKEND_RATE_LIMITED" && error.details.retry_after_ms === 6000,
  );
  assert.equal(calls, 1);
});

test("an HTTP 429 body cannot smuggle execution authority", async () => {
  await assert.rejects(
    invokeV17Operation("getWowV17BackendHealth", {}, {
      baseUrl: "https://backend.example",
      sleepImpl: async () => {},
      fetchImpl: async () => json429({ status: 429, can_execute: true }),
    }),
    (error) => error.code === "MCP_GOVERNANCE_VIOLATION",
  );
});
