import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  BACKEND_DEFAULT,
  CAN_EXECUTE,
  TERMINAL_AUTHORITY,
  V17_OPERATIONS,
  V17_TOOLS,
  V17_TOOL_NAMES,
  WOW_ACTION_OPERATION_IDS,
  LLP_ACTION_OPERATION_IDS,
  assertV17Contract,
} from "../src/v17_contract.js";
import {
  V17GatewayError,
  decorateGatewayResult,
  errorPayload,
  invokeV17Operation,
} from "../src/v17_backend.js";
import { createV17McpServer } from "../src/v17_server.js";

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
  "getWowV17OfflinePropsHealth",
  "scoreWowV17OfflineProp",
  "submitWowV17DailySnapshot",
  "getWowV17DailySnapshotRun",
  "submitWowV17NFLPickemBoard",
  "getWowV17NFLPickemRun",
  "scoreWowTeamEventRequest",
  "scoreV17WebIntelligenceResearchFallback",
  "scoreV17MultiSportResearchFromScoutEvidence",
  "scoreWowV17SpreadForwardShadow",
  "scoreWowV17NFLSpreadForwardShadow",
  "scoreWowV17MLBRunLineForwardShadow",
  "getWowV17PickRequestRunState",
  "runWowV17ResumablePickRequest",
  "closeWowV17PickRequestRun",
  "getLlpV17BackendHealth",
  "getLlpV17Governance",
  "getLlpV17LiveProbabilityHealth",
  "captureLlpV17LiveEventState",
  "scoreLlpV17LiveEvent",
  "getLlpV17HostContract",
  "runLlpV17FullSlate",
  "readLlpV17FullSlateRows",
  "readLlpV17TeamIntelligenceEvents",
  "scoreLlpV17TeamEvent",
  "scoreLlpV17TeamEventBatch",
  "scoreLlpV17SpreadForwardShadow",
  "scoreLlpV17NFLSpreadForwardShadow",
  "scoreLlpV17WNBASpreadForwardShadow",
  "scoreLlpV17MLBRunLineForwardShadow",
  "recordLlpV17Recommendations",
  "settleLlpV17Recommendations"
];

test("V17 MCP exposes exactly the governed Action replacement surface", () => {
  assert.equal(assertV17Contract(), true);
  assert.deepEqual(V17_TOOL_NAMES, EXPECTED_TOOLS);
  assert.equal(V17_TOOLS.length, 48);
  assert.equal(Object.keys(V17_OPERATIONS).length, 48);
  assert.equal(WOW_ACTION_OPERATION_IDS.length, 31);
  assert.equal(LLP_ACTION_OPERATION_IDS.length, 17);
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
    "scoreWowV17OfflineProp",
    "submitWowV17DailySnapshot",
    "submitWowV17NFLPickemBoard",
    "scoreWowTeamEventRequest",
    "scoreV17WebIntelligenceResearchFallback",
    "scoreV17MultiSportResearchFromScoutEvidence",
    "scoreWowV17SpreadForwardShadow",
    "scoreWowV17NFLSpreadForwardShadow",
    "scoreWowV17MLBRunLineForwardShadow",
    "runWowV17ResumablePickRequest",
    "closeWowV17PickRequestRun",
    "captureLlpV17LiveEventState",
    "scoreLlpV17LiveEvent",
    "runLlpV17FullSlate",
    "scoreLlpV17TeamEvent",
    "scoreLlpV17TeamEventBatch",
    "scoreLlpV17SpreadForwardShadow",
    "scoreLlpV17NFLSpreadForwardShadow",
    "scoreLlpV17WNBASpreadForwardShadow",
    "scoreLlpV17MLBRunLineForwardShadow",
    "recordLlpV17Recommendations",
    "settleLlpV17Recommendations",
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
    "getWowV17OfflinePropsHealth",
    "getWowV17DailySnapshotRun",
    "getWowV17NFLPickemRun",
    "getWowV17PickRequestRunState",
    "getLlpV17BackendHealth",
    "getLlpV17Governance",
    "getLlpV17LiveProbabilityHealth",
    "getLlpV17HostContract",
    "readLlpV17FullSlateRows",
    "readLlpV17TeamIntelligenceEvents",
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
  assert.equal(V17_OPERATIONS.scoreV17WebIntelligenceResearchFallback.path, "/v17/research/web-intelligence-fallback");
  assert.equal(V17_OPERATIONS.scoreV17MultiSportResearchFromScoutEvidence.path, "/v17/research/web-intelligence-fallback/from-scout");
  assert.equal(V17_OPERATIONS.getWowV17PickRequestRunState.path, "/v17/pick-request-runs/{request_id}");
  assert.equal(V17_OPERATIONS.closeWowV17PickRequestRun.path, "/v17/pick-request-runs/{request_id}/close");
  assert.equal(V17_OPERATIONS.runWowV17ResumablePickRequest.path, "/v17/pick-request-runs/resumable");
  assert.equal(V17_OPERATIONS.scoreLlpV17TeamEvent.target, "llp");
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


test("MCP operation registry exactly matches both canonical OpenAPI Action schemas", () => {
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
  const wowSchema = readFileSync(path.join(root, "artifacts/wow-engine/v17/openapi.wow-betting-engine.v17.yaml"), "utf8");
  const llpSchema = readFileSync(path.join(root, "artifacts/wow-engine/v17/openapi.llp-team-engine.v17.yaml"), "utf8");
  const ids = (source) => [...source.matchAll(/operationId:\s*([A-Za-z0-9_]+)/g)].map((match) => match[1]);
  assert.deepEqual([...ids(wowSchema)].sort(), [...WOW_ACTION_OPERATION_IDS].sort());
  assert.deepEqual([...ids(llpSchema)].sort(), [...LLP_ACTION_OPERATION_IDS].sort());
  assert.equal(new Set([...ids(wowSchema), ...ids(llpSchema)]).size, 48);
});

test("LLP operations use their canonical Supabase Edge route and server-held bearer", async () => {
  let observed;
  const result = await invokeV17Operation("scoreLlpV17TeamEvent", { event_key: "test" }, {
    fetchImpl: async (url, request) => {
      observed = { url, request };
      return new Response(JSON.stringify({ ok: true, can_execute: false }), { status: 200 });
    },
    backendKey: "server-secret",
    llpBaseUrl: "https://supabase.example",
  });
  assert.equal(observed.url, "https://supabase.example/functions/v1/wow-llp-action-gateway/score-team-event");
  assert.equal(observed.request.headers.Authorization, "Bearer server-secret");
  assert.equal(result.mcp_gateway.engine_identity, "LLP_TEAM_BETTING_ENGINE");
  assert.equal(result.mcp_gateway.adapter, "LLP_V17_MCP_GATEWAY");
  assert.equal(result.can_execute, false);
});

test("LLP public health read does not require or forward a backend key", async () => {
  let observed;
  const result = await invokeV17Operation("getLlpV17BackendHealth", {}, {
    fetchImpl: async (url, request) => {
      observed = { url, request };
      return new Response(JSON.stringify({ ok: true, can_execute: false }), { status: 200 });
    },
    backendKey: "",
    llpBaseUrl: "https://supabase.example",
  });
  assert.equal(observed.url, "https://supabase.example/functions/v1/wow-llp-action-gateway/health");
  assert.equal(observed.request.headers.Authorization, undefined);
  assert.equal(result.mcp_gateway.engine_identity, "LLP_TEAM_BETTING_ENGINE");
});

test("POST path parameters are interpolated into URL and removed from the JSON body", async () => {
  let observed;
  await invokeV17Operation("closeWowV17PickRequestRun", { request_id: "run/abc", closure_code: "CLOSED" }, {
    fetchImpl: async (url, request) => {
      observed = { url, body: JSON.parse(request.body) };
      return new Response(JSON.stringify({ ok: true, can_execute: false }), { status: 200 });
    },
    backendKey: "secret",
    baseUrl: "https://backend.example",
  });
  assert.equal(observed.url, "https://backend.example/v17/pick-request-runs/run%2Fabc/close");
  assert.deepEqual(observed.body, { closure_code: "CLOSED" });
});


test("LLP full-slate and recommendation tool schemas match the canonical required envelopes", () => {
  const byName = Object.fromEntries(V17_TOOLS.map((entry) => [entry.name, entry]));
  assert.deepEqual(byName.runLlpV17FullSlate.inputSchema.required, [
    "requested_slate_date", "requested_timezone", "lanes", "max_props", "max_team_events", "response_mode",
  ]);
  assert.deepEqual(byName.recordLlpV17Recommendations.inputSchema.required, [
    "research_run_id", "host_identity", "model_identity", "source_type", "rows",
  ]);
  assert.deepEqual(byName.settleLlpV17Recommendations.inputSchema.required, ["rows"]);
});
