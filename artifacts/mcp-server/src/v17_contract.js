export const CAN_EXECUTE = false;
export const TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER";
export const BACKEND_DEFAULT = "https://wow-governed-probability-engine.onrender.com";
export const LLP_GATEWAY_DEFAULT = "https://iczfhsmjrrafhvcpmqhr.supabase.co";

const objectOutputSchema = {
  type: "object",
  additionalProperties: true,
};

const directionSchema = { type: "string", enum: ["MORE", "LESS"] };

// minLength counts characters, so "   " would pass it; the pattern requires at
// least one non-whitespace character so a blank-vs-whitespace identity fails at
// the host edge instead of reaching the backend ledger.
const nonBlankString = { type: "string", minLength: 1, pattern: "\\S" };

export const RECOMMENDATION_ENVELOPE_IDENTITY_FIELDS = Object.freeze([
  "research_run_id",
  "host_identity",
  "model_identity",
  "source_type",
]);

const pickRowSchema = {
  type: "object",
  additionalProperties: false,
  required: ["event_id", "event_start_time", "sport", "player", "stat_type", "line", "direction"],
  properties: {
    row_key: { type: ["string", "null"] },
    event_id: { type: "string" },
    event_start_time: { type: "string", format: "date-time" },
    sport: { type: "string" },
    player: { type: "string" },
    stat_type: { type: "string" },
    line: { type: "number" },
    direction: directionSchema,
    evidence: { type: ["object", "null"], additionalProperties: true },
    source_type: {
      type: "string",
      enum: ["SCREENSHOT", "PDF", "AUTONOMOUS_DISCOVERY", "PASTED_BOARD", "NORMALIZED"],
      default: "NORMALIZED",
    },
    platform: { type: ["string", "null"] },
    league: { type: ["string", "null"] },
    opponent: { type: ["string", "null"] },
    source_capture_timestamp: { type: ["string", "null"], format: "date-time" },
    seed: { type: "integer", default: 0 },
    money_lane_status: { type: "string", default: "PAYOUT_UNRESOLVED" },
    market_side_a: { type: ["object", "null"], additionalProperties: true },
    market_side_b: { type: ["object", "null"], additionalProperties: true },
  },
};

const receiptLookupRowSchema = {
  type: "object",
  additionalProperties: false,
  anyOf: [
    { required: ["prediction_id"] },
    { required: ["event_id", "player", "stat_type", "line", "direction"] },
  ],
  properties: {
    row_key: { type: ["string", "null"] },
    prediction_id: { type: ["string", "null"] },
    event_id: { type: ["string", "null"] },
    sport: { type: ["string", "null"] },
    player: { type: ["string", "null"] },
    team: { type: ["string", "null"] },
    opponent: { type: ["string", "null"] },
    stat_type: { type: ["string", "null"] },
    line: { type: ["number", "null"] },
    direction: { anyOf: [directionSchema, { type: "null" }] },
    event_start_min: { type: ["string", "null"], format: "date-time" },
    event_start_max: { type: ["string", "null"], format: "date-time" },
  },
};

function tool({ name, title, description, inputSchema, readOnly, idempotent = false }) {
  return {
    name,
    title,
    description,
    inputSchema,
    outputSchema: objectOutputSchema,
    annotations: {
      readOnlyHint: readOnly,
      destructiveHint: false,
      idempotentHint: idempotent,
      openWorldHint: true,
    },
  };
}

export const V17_TOOLS = [
  tool({
    name: "getWowV17BackendHealth",
    title: "WOW V17 Backend Health",
    description: "Read production V17 runtime health. This never creates or substitutes a sporting probability.",
    readOnly: true,
    idempotent: true,
    inputSchema: { type: "object", additionalProperties: false, properties: {} },
  }),
  tool({
    name: "getWowV17Governance",
    title: "WOW V17 Governance",
    description: "Read active V17 governance/version state, including terminal authority and execution safety.",
    readOnly: true,
    idempotent: true,
    inputSchema: { type: "object", additionalProperties: false, properties: {} },
  }),
  tool({
    name: "getWowV17HostContract",
    title: "WOW V17 Host Contract",
    description: "Read the canonical V17 host/lane routing contract.",
    readOnly: true,
    idempotent: true,
    inputSchema: { type: "object", additionalProperties: false, properties: {} },
  }),
  tool({
    name: "getWowV17DetailedEvidenceContract",
    title: "WOW V17 Detailed Evidence Contract",
    description: "Read the evidence boundary. Market evidence and evidence-only fields never become sporting-model authority.",
    readOnly: true,
    idempotent: true,
    inputSchema: { type: "object", additionalProperties: false, properties: {} },
  }),
  tool({
    name: "getWowV17Capabilities",
    title: "WOW V17 Capabilities",
    description: "Read the specialist/certification capability matrix. This does not fabricate missing model capability.",
    readOnly: true,
    idempotent: true,
    inputSchema: { type: "object", additionalProperties: false, properties: {} },
  }),
  tool({
    name: "getWowV17RundownMarketHealth",
    title: "WOW V17 TheRundown Health",
    description: "Read TheRundown market-provider health. Market health never substitutes for fitted sporting probability.",
    readOnly: true,
    idempotent: true,
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        sport_key: { type: "string", default: "baseball_mlb" },
        date: { type: "string" },
      },
    },
  }),
  tool({
    name: "getWowV17OddsApiMarketHealth",
    title: "WOW V17 Odds API Health",
    description: "Read fallback market-provider health without exposing credentials or creating sporting probabilities.",
    readOnly: true,
    idempotent: true,
    inputSchema: { type: "object", additionalProperties: false, properties: {} },
  }),
  tool({
    name: "getWowV17CompactEspnDiscovery",
    title: "WOW V17 ESPN Discovery",
    description: "Read bounded identity-only ESPN discovery. Provider identities carry no prediction authority.",
    readOnly: true,
    idempotent: true,
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        sport_key: { type: "string", default: "baseball_mlb" },
        date: { type: "string" },
        page: { type: "integer", minimum: 1, default: 1 },
        page_size: { type: "integer", minimum: 1, maximum: 250, default: 100 },
      },
    },
  }),
  tool({
    name: "scoreWowPickRequest",
    title: "WOW V17 Score Pick Request",
    description: "Canonical player/scalar prop batch bridge. Preserve stable request_id and row_key across recovery. Never use market probability or narrative reasoning as the governed model probability.",
    readOnly: false,
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["rows"],
      properties: {
        request_id: { type: ["string", "null"] },
        response_mode: { type: "string", enum: ["COMPACT", "FULL"], default: "COMPACT" },
        rows: { type: "array", minItems: 1, maxItems: 50, items: pickRowSchema },
      },
    },
  }),
  tool({
    name: "scoreWowProp",
    title: "WOW V17 Score One Prop",
    description: "Governed one-off player/scalar prop route. Do not use for team/event winners.",
    readOnly: false,
    inputSchema: {
      type: "object",
      additionalProperties: true,
      required: ["event_id", "event_start_time", "sport", "stat_type", "line", "direction", "source_snapshot_id"],
      properties: {
        requester_host_identity: { type: "string", enum: ["WOW_BETTING_ENGINE"], default: "WOW_BETTING_ENGINE" },
        event_id: { type: "string" },
        event_start_time: { type: "string", format: "date-time" },
        sport: { type: "string" },
        league: { type: ["string", "null"] },
        player: { type: ["string", "null"] },
        stat_type: { type: "string" },
        line: { type: "number" },
        direction: directionSchema,
        source_snapshot_id: { type: "string" },
        seed: { type: "integer", default: 0 },
        evidence: { type: ["object", "null"], additionalProperties: true },
      },
    },
  }),
  tool({
    name: "runWowV17DailySnapshot",
    title: "WOW V17 Daily Snapshot",
    description: "Run the canonical bounded Daily orchestration on the governed backend. COMPACT is preferred; retrieve row detail separately.",
    readOnly: false,
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["requested_slate_date", "requested_timezone"],
      properties: {
        requested_slate_date: { type: "string", format: "date" },
        requested_timezone: { type: "string" },
        lanes: { type: "array", items: { type: "string", enum: ["PROPS", "MONEYLINE"] }, default: ["PROPS", "MONEYLINE"] },
        max_props: { type: "integer", minimum: 0, maximum: 12, default: 6 },
        max_team_events: { type: "integer", minimum: 0, maximum: 12, default: 6 },
        response_mode: { type: "string", enum: ["COMPACT", "FULL"], default: "COMPACT" },
      },
    },
  }),
  tool({
    name: "readWowV17DailySnapshotRowDetail",
    title: "WOW V17 Daily Row Detail",
    description: "Read one bounded page of full per-row evidence for a completed Daily run.",
    readOnly: true,
    idempotent: true,
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["run_id"],
      properties: {
        run_id: { type: "string" },
        offset: { type: "integer", minimum: 0, default: 0 },
        limit: { type: "integer", minimum: 1, maximum: 25, default: 5 },
      },
    },
  }),
  tool({
    name: "scoreWowV17TeamEventFromWowHost",
    title: "WOW V17 Team Event",
    description: "Governed team/event ingress. Backend resolves LLP_TEAM_BETTING_ENGINE and the registered sport specialist; unsupported lanes fail closed.",
    readOnly: false,
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: [
        "requester_host_identity", "research_run_id", "requested_slate_date", "requested_timezone",
        "scan_stage", "candidate_family", "decision_intent", "event_key", "official_event_id",
        "event_start_time_utc", "sport", "league", "market_family", "settlement_basis",
        "home_team", "away_team", "source_snapshot_id"
      ],
      properties: {
        requester_host_identity: { type: "string" },
        research_run_id: { type: "string" },
        requested_slate_date: { type: "string", format: "date" },
        requested_timezone: { type: "string" },
        scan_stage: { type: "string", enum: ["PREGAME"] },
        candidate_family: { type: "string", enum: ["TEAM_EVENT", "OUTRIGHT_WINNER", "MONEYLINE", "FAVORITE", "UNDERDOG", "UPSET", "MATCH_WINNER", "FIGHT_WINNER"] },
        decision_intent: { type: "string", enum: ["WINNER", "FAVORITE", "UNDERDOG", "UPSET", "BEST_SIDE"] },
        event_key: { type: "string" },
        official_event_id: { type: "string" },
        event_start_time_utc: { type: "string", format: "date-time" },
        sport: { type: "string" },
        league: { type: "string" },
        market_family: { type: "string", enum: ["OUTRIGHT_WINNER"] },
        settlement_basis: { type: "string" },
        home_team: { type: "string" },
        away_team: { type: "string" },
        source_snapshot_id: { type: "string" },
        latest_material_update_timestamp: { type: ["string", "null"], format: "date-time" },
        market_prior: { type: ["object", "null"], additionalProperties: true },
        sport_specific_evidence: { type: "object", additionalProperties: true },
      },
    },
  }),
  tool({
    name: "lookupWowV17PredictionReceipts",
    title: "WOW V17 Prediction Receipt Lookup",
    description: "Read immutable prediction receipts after timeout/disconnect ambiguity. Receipt lookup is the required recovery path before any retry.",
    readOnly: true,
    idempotent: true,
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["rows"],
      properties: {
        request_id: { type: ["string", "null"] },
        rows: { type: "array", minItems: 1, maxItems: 50, items: receiptLookupRowSchema },
      },
    },
  }),
  tool({
    name: "recordWowV17Recommendations",
    title: "WOW V17 Record Recommendations",
    description: "Persist governed recommendation records before display. This is stateful but never executes a wager or market order.",
    readOnly: false,
    inputSchema: {
      type: "object",
      additionalProperties: true,
      required: [...RECOMMENDATION_ENVELOPE_IDENTITY_FIELDS, "rows"],
      properties: {
        research_run_id: nonBlankString,
        host_identity: nonBlankString,
        model_identity: nonBlankString,
        source_type: nonBlankString,
        rows: { type: "array", items: { type: "object", additionalProperties: true } },
      },
    },
  }),
  tool({
    name: "settleWowV17Recommendations",
    title: "WOW V17 Settle Recommendations",
    description: "Record post-event settlement against linked recommendation records. This never places, modifies, or cancels a wager.",
    readOnly: false,
    inputSchema: {
      type: "object",
      additionalProperties: true,
      required: ["rows"],
      properties: { rows: { type: "array", items: { type: "object", additionalProperties: true } } },
    },
  }),
  tool({name:"getWowV17OfflinePropsHealth",title:"WOW Offline Props Health",description:"Read offline-prop producer and enrollment health.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"properties":{}}}),
  tool({name:"scoreWowV17OfflineProp",title:"WOW Offline Prop Score",description:"Dry-run offline calibrated prop scoring; backend gates remain authoritative.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","market","line"],"properties":{"sport":{"type":"string","enum":["nba","nfl"]},"market":{"type":"string","minLength":1},"line":{"type":"number"},"features":{"type":"object","additionalProperties":true}}}}),
  tool({name:"submitWowV17DailySnapshot",title:"WOW Submit Daily Snapshot",description:"Submit durable asynchronous WOW Daily work.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["requested_slate_date","requested_timezone"],"properties":{"requested_slate_date":{"type":"string","format":"date"},"requested_timezone":{"type":"string","minLength":1,"maxLength":64},"lanes":{"type":"array","items":{"type":"string","enum":["PROPS","MONEYLINE"]}},"max_props":{"type":"integer","minimum":0,"maximum":12},"max_team_events":{"type":"integer","minimum":0,"maximum":12},"response_mode":{"type":"string","enum":["COMPACT","FULL"]},"idempotency_key":{"type":["string","null"],"minLength":8,"maxLength":128}}}}),
  tool({name:"getWowV17DailySnapshotRun",title:"WOW Daily Run State",description:"Read durable Daily run state by run_id.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"required":["run_id"],"properties":{"run_id":{"type":"string","minLength":1}}}}),
  tool({name:"submitWowV17NFLPickemBoard",title:"WOW Submit NFL Pick'em Board",description:"Queue a durable governed NFL Pick'em board.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"properties":{"requested_slate_dates":{"type":"array","minItems":0,"maxItems":7,"items":{"type":"string","format":"date"}},"requested_season":{"type":["integer","null"],"minimum":2000,"maximum":2100},"requested_week":{"type":["integer","null"],"minimum":1,"maximum":18},"requested_timezone":{"type":"string"},"expected_game_count":{"type":"integer","minimum":1,"maximum":32},"strategy_mode":{"type":"string","enum":["MAX_EXPECTED_CORRECT"]},"idempotency_key":{"type":["string","null"],"minLength":8,"maxLength":128}}}}),
  tool({name:"getWowV17NFLPickemRun",title:"WOW NFL Pick'em Run State",description:"Read durable NFL Pick'em run state by run_id.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"required":["run_id"],"properties":{"run_id":{"type":"string","minLength":1}}}}),
  tool({name:"scoreWowTeamEventRequest",title:"WOW Score Team Event Batch",description:"Score a bounded batch through the governed LLP specialist route.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["rows"],"properties":{"rows":{"type":"array","minItems":1,"maxItems":100,"items":{"type":"object","additionalProperties":true}}}}}),
  tool({name:"scoreV17WebIntelligenceResearchFallback",title:"WOW Web Intelligence Research Fallback",description:"Submit evidence-only web research; no fitted probability or rank authority.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","official_event_id","event_start_time_utc","market_type","selection","model_status"],"properties":{"sport":{"type":"string","minLength":2},"official_event_id":{"type":"string","minLength":1},"event_start_time_utc":{"type":"string","format":"date-time"},"market_type":{"type":"string","minLength":3},"selection":{"type":"string","minLength":1},"line":{"type":["number","null"]},"model_status":{"type":"string","minLength":3},"evidence":{"type":"array","maxItems":100,"items":{"type":"object","additionalProperties":true}},"market_quotes":{"type":"array","maxItems":25,"items":{"type":"object","additionalProperties":true}}}}}}),
  tool({name:"scoreV17MultiSportResearchFromScoutEvidence",title:"WOW Multi-Sport Scout Research",description:"Submit Scout evidence for research review only.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["candidate","model_status","market_type","selection"],"properties":{"candidate":{"type":"object","additionalProperties":true},"model_status":{"type":"string","minLength":3},"market_type":{"type":"string","minLength":3,"maxLength":40},"selection":{"type":"string","minLength":1,"maxLength":200},"line":{"type":["number","null"]},"market_quotes":{"type":"array","maxItems":25,"items":{"type":"object","additionalProperties":true}}}}}}),
  tool({name:"scoreWowV17SpreadForwardShadow",title:"WOW NCAAF Spread Forward Shadow",description:"Research-only NCAAF exact-line shadow; no certification or publication.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","event_id","event_start_time","home_team","away_team","home_spread","season"],"properties":{"sport":{"type":"string","enum":["NCAAF"]},"event_id":{"type":"string"},"event_start_time":{"type":"string","format":"date-time"},"home_team":{"type":"string"},"away_team":{"type":"string"},"home_spread":{"type":"number"},"season":{"type":"integer"}}}}),
  tool({name:"scoreWowV17NFLSpreadForwardShadow",title:"WOW NFL Spread Forward Shadow",description:"Research-only NFL exact-line shadow; no certification or publication.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","event_id","event_start_time","home_team","away_team","home_spread"],"properties":{"sport":{"type":"string","enum":["NFL"]},"event_id":{"type":"string"},"event_start_time":{"type":"string","format":"date-time"},"home_team":{"type":"string"},"away_team":{"type":"string"},"home_spread":{"type":"number"}}}}),
  tool({name:"scoreWowV17MLBRunLineForwardShadow",title:"WOW MLB Run-Line Forward Shadow",description:"Research-only MLB run-line shadow from immutable pregame state.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","score_snapshot_id","home_run_line"],"properties":{"sport":{"type":"string","enum":["MLB"]},"score_snapshot_id":{"type":"string"},"home_run_line":{"type":"number"}}}}),
  tool({name:"getWowV17PickRequestRunState",title:"WOW Pick Request Run State",description:"Read durable resumable Pick Request state by request_id.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"required":["request_id"],"properties":{"request_id":{"type":"string","minLength":1},"offset":{"type":"integer","minimum":0},"limit":{"type":"integer","minimum":1,"maximum":250},"include_outcomes":{"type":"boolean"}}}}),
  tool({name:"runWowV17ResumablePickRequest",title:"WOW Resumable Pick Request",description:"Run or continue a durable bounded prop Pick Request.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["request_id"],"properties":{"request_id":{"type":"string","minLength":1},"rows":{"type":"array","items":{"type":"object","additionalProperties":true}},"response_mode":{"type":"string","enum":["COMPACT","FULL"]},"batch_size":{"type":"integer","minimum":1,"maximum":50},"max_batches":{"type":"integer","minimum":1,"maximum":25}}}}),
  tool({name:"closeWowV17PickRequestRun",title:"WOW Close Pick Request Run",description:"Close a durable Pick Request run with an explicit closure code.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["request_id","closure_code"],"properties":{"request_id":{"type":"string","minLength":1},"closure_code":{"type":"string","minLength":1},"closure_reason":{"type":"string","maxLength":2000},"reopen_allowed":{"type":"boolean"},"closure_metadata":{"type":"object","additionalProperties":true}}}}),
  tool({name:"getLlpV17BackendHealth",title:"LLP Backend Health",description:"Read LLP runtime health through its canonical Supabase Edge gateway.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"properties":{}}}),
  tool({name:"getLlpV17Governance",title:"LLP Governance",description:"Read LLP V17 governance and capability state.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"properties":{}}}),
  tool({name:"getLlpV17LiveProbabilityHealth",title:"LLP Live Probability Health",description:"Read governed live-event capability; route presence never implies certification.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"properties":{}}}),
  tool({name:"captureLlpV17LiveEventState",title:"LLP Capture Live Event State",description:"Capture immutable server-owned raw state; this operation never produces probability.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","league","official_event_id","home_team","away_team"],"properties":{"sport":{"type":"string"},"league":{"type":"string"},"official_event_id":{"type":"string"},"home_team":{"type":"string"},"away_team":{"type":"string"}}}}),
  tool({name:"scoreLlpV17LiveEvent",title:"LLP Score Live Event",description:"Score only from the exact immutable server-owned live snapshot.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["research_run_id","official_event_id","sport","league","exact_selection","event_status","settlement_rule","source_snapshot_id","live_snapshot_timestamp","latest_material_update_at","market_role","market_role_source","market_role_timestamp","market_role_confidence"],"properties":{"research_run_id":{"type":"string"},"official_event_id":{"type":"string"},"sport":{"type":"string"},"league":{"type":"string"},"exact_selection":{"type":"string"},"event_status":{"type":"string","enum":["IN_PROGRESS"]},"settlement_rule":{"type":"string"},"source_snapshot_id":{"type":"string"},"live_snapshot_timestamp":{"type":"string","format":"date-time"},"latest_material_update_at":{"type":"string","format":"date-time"},"market_role":{"type":"string","enum":["UNDERDOG","FAVORITE","EVEN","CONFLICT"]},"market_role_source":{"type":"string"},"market_role_timestamp":{"type":"string","format":"date-time"},"market_role_confidence":{"type":"number","minimum":0,"maximum":1}}}}),
  tool({name:"getLlpV17HostContract",title:"LLP Host Contract",description:"Read the canonical LLP host and lane-routing contract.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"properties":{}}}),
  tool({name:"runLlpV17FullSlate",title:"LLP Full-Slate Moneyline",description:"Run the governed all-sports LLP moneyline slate; preserve typed holds.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["requested_slate_date","requested_timezone","lanes","max_props","max_team_events","response_mode"],"properties":{"requested_slate_date":{"type":"string","format":"date"},"requested_timezone":{"type":"string","minLength":1,"maxLength":64},"lanes":{"type":"array","minItems":1,"maxItems":1,"items":{"type":"string","enum":["MONEYLINE"]}},"max_props":{"type":"integer","enum":[0]},"max_team_events":{"type":"integer","minimum":1,"maximum":12},"response_mode":{"type":"string","enum":["COMPACT"]}}}}),
  tool({name:"readLlpV17FullSlateRows",title:"LLP Full-Slate Row Readback",description:"Read a bounded page of persisted LLP full-slate evidence.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"required":["run_id"],"properties":{"run_id":{"type":"string","minLength":1},"offset":{"type":"integer","minimum":0},"limit":{"type":"integer","minimum":1,"maximum":25}}}}),
  tool({name:"readLlpV17TeamIntelligenceEvents",title:"LLP Team Intelligence Readback",description:"Read-only projection of saved Daily team-event receipts.",readOnly:true,idempotent:true,inputSchema:{"type":"object","additionalProperties":false,"required":["run_id"],"properties":{"run_id":{"type":"string","minLength":1},"offset":{"type":"integer","minimum":0},"limit":{"type":"integer","minimum":1,"maximum":25}}}}),
  tool({name:"scoreLlpV17TeamEvent",title:"LLP Score Team Event",description:"Score an exact team/event outright-winner request through LLP.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":true,"required":["requester_host_identity","research_run_id","requested_slate_date","requested_timezone","scan_stage","candidate_family","decision_intent","event_key","official_event_id","event_start_time_utc","sport","league","market_family","settlement_basis","home_team","away_team","source_snapshot_id"],"properties":{"requester_host_identity":{"type":"string","enum":["LLP_TEAM_BETTING_ENGINE"]},"research_run_id":{"type":"string"},"requested_slate_date":{"type":"string","format":"date"},"requested_timezone":{"type":"string"},"scan_stage":{"type":"string","enum":["PREGAME"]},"candidate_family":{"type":"string","enum":["TEAM_EVENT","OUTRIGHT_WINNER","MONEYLINE","FAVORITE","UNDERDOG","UPSET","MATCH_WINNER","FIGHT_WINNER"]},"decision_intent":{"type":"string","enum":["WINNER","FAVORITE","UNDERDOG","UPSET","BEST_SIDE"]},"event_key":{"type":"string"},"official_event_id":{"type":"string"},"event_start_time_utc":{"type":"string","format":"date-time"},"sport":{"type":"string"},"league":{"type":"string"},"market_family":{"type":"string","enum":["OUTRIGHT_WINNER"]},"settlement_basis":{"type":"string"},"home_team":{"type":"string"},"away_team":{"type":"string"},"source_snapshot_id":{"type":"string"}}}}),
  tool({name:"scoreLlpV17TeamEventBatch",title:"LLP Score Team Event Batch",description:"Dispatch a bounded batch of team/event rows.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["rows"],"properties":{"rows":{"type":"array","minItems":1,"maxItems":100,"items":{"type":"object","additionalProperties":true}}}}}),
  tool({name:"scoreLlpV17SpreadForwardShadow",title:"LLP NCAAF Spread Forward Shadow",description:"Research-only NCAAF exact-line spread shadow.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","event_id","event_start_time","home_team","away_team","home_spread","season"],"properties":{"sport":{"type":"string","enum":["NCAAF"]},"event_id":{"type":"string"},"event_start_time":{"type":"string","format":"date-time"},"home_team":{"type":"string"},"away_team":{"type":"string"},"home_spread":{"type":"number"},"season":{"type":"integer"}}}}),
  tool({name:"scoreLlpV17NFLSpreadForwardShadow",title:"LLP NFL Spread Forward Shadow",description:"Research-only NFL exact-line spread shadow.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","event_id","event_start_time","home_team","away_team","home_spread"],"properties":{"sport":{"type":"string","enum":["NFL"]},"event_id":{"type":"string"},"event_start_time":{"type":"string","format":"date-time"},"home_team":{"type":"string"},"away_team":{"type":"string"},"home_spread":{"type":"number"}}}}),
  tool({name:"scoreLlpV17WNBASpreadForwardShadow",title:"LLP WNBA Spread Forward Shadow",description:"Research-only WNBA exact-line spread shadow.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","event_id","event_start_time","home_team","away_team","home_spread"],"properties":{"sport":{"type":"string","enum":["WNBA"]},"event_id":{"type":"string"},"event_start_time":{"type":"string","format":"date-time"},"home_team":{"type":"string"},"away_team":{"type":"string"},"home_spread":{"type":"number"}}}}),
  tool({name:"scoreLlpV17MLBRunLineForwardShadow",title:"LLP MLB Run-Line Forward Shadow",description:"Research-only MLB exact run-line shadow.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["sport","score_snapshot_id","home_run_line"],"properties":{"sport":{"type":"string","enum":["MLB"]},"score_snapshot_id":{"type":"string"},"home_run_line":{"type":"number"}}}}),
  tool({name:"recordLlpV17Recommendations",title:"LLP Record Recommendations",description:"Persist LLP recommendation records before display; never execute wagers.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["research_run_id","host_identity","model_identity","source_type","rows"],"properties":{"research_run_id":{"type":"string","minLength":1},"request_id":{"type":["string","null"]},"host_identity":{"type":"string","minLength":1},"model_identity":{"type":"string","minLength":1},"source_type":{"type":"string","minLength":1},"source_conversation_ref":{"type":["string","null"]},"rows":{"type":"array","minItems":1,"maxItems":50,"items":{"type":"object","additionalProperties":true}}}}}),
  tool({name:"settleLlpV17Recommendations",title:"LLP Settle Recommendations",description:"Record settlement against linked LLP recommendation records.",readOnly:false,idempotent:false,inputSchema:{"type":"object","additionalProperties":false,"required":["rows"],"properties":{"rows":{"type":"array","minItems":1,"maxItems":50,"items":{"type":"object","additionalProperties":true}}}}}),
];

export const V17_OPERATIONS = Object.freeze({
  getWowV17BackendHealth: { method: "GET", path: "/health", scope: "wow.runtime.read" },
  getWowV17Governance: { method: "GET", path: "/governance", scope: "wow.governance.read" },
  getWowV17HostContract: { method: "GET", path: "/v17/host-contract", scope: "wow.governance.read" },
  getWowV17DetailedEvidenceContract: { method: "GET", path: "/v17/detailed-evidence-contract", scope: "wow.evidence.read" },
  getWowV17Capabilities: { method: "GET", path: "/v17/capabilities", scope: "wow.governance.read" },
  getWowV17RundownMarketHealth: { method: "GET", path: "/v17/market-health/rundown", scope: "wow.evidence.read", query: ["sport_key", "date"] },
  getWowV17OddsApiMarketHealth: { method: "GET", path: "/v17/market-health/odds-api", scope: "wow.evidence.read" },
  getWowV17CompactEspnDiscovery: { method: "GET", path: "/v17/discovery/espn-compact", scope: "wow.evidence.read", query: ["sport_key", "date", "page", "page_size"] },
  scoreWowPickRequest: { method: "POST", path: "/score-pick-request", scope: "wow.predictions.score", timeoutMs: 330000 },
  scoreWowProp: { method: "POST", path: "/score-prop", scope: "wow.predictions.score", timeoutMs: 180000 },
  runWowV17DailySnapshot: { method: "POST", path: "/v17/daily-snapshot-run", scope: "wow.daily.run", timeoutMs: 330000 },
  readWowV17DailySnapshotRowDetail: { method: "GET", path: "/v17/daily-snapshot-run/{run_id}/rows", scope: "wow.predictions.read", pathParams: ["run_id"], query: ["offset", "limit"] },
  scoreWowV17TeamEventFromWowHost: { method: "POST", path: "/score-team-event", scope: "wow.predictions.score", timeoutMs: 180000 },
  lookupWowV17PredictionReceipts: { method: "POST", path: "/v17/prediction-receipts/lookup", scope: "wow.predictions.read", timeoutMs: 30000 },
  recordWowV17Recommendations: { method: "POST", path: "/record-recommendations", scope: "wow.recommendations.write", timeoutMs: 30000 },
  settleWowV17Recommendations: { method: "POST", path: "/settle-recommendations", scope: "wow.settlements.write", timeoutMs: 30000 },

  getWowV17OfflinePropsHealth:{method:"GET",path:"/api/v17/offline-props/health",scope:"wow.evidence.read",target:"wow"},
  scoreWowV17OfflineProp:{method:"POST",path:"/api/v17/offline-props/score",scope:"wow.predictions.score",target:"wow",timeoutMs:180000},
  submitWowV17DailySnapshot:{method:"POST",path:"/v17/daily-snapshot-submit",scope:"wow.daily.run",target:"wow",timeoutMs:30000},
  getWowV17DailySnapshotRun:{method:"GET",path:"/v17/daily-snapshot-run/{run_id}",scope:"wow.predictions.read",target:"wow",pathParams:["run_id"]},
  submitWowV17NFLPickemBoard:{method:"POST",path:"/v17/nfl-pickem-submit",scope:"wow.daily.run",target:"wow",timeoutMs:330000},
  getWowV17NFLPickemRun:{method:"GET",path:"/v17/nfl-pickem-run/{run_id}",scope:"wow.predictions.read",target:"wow",pathParams:["run_id"]},
  scoreWowTeamEventRequest:{method:"POST",path:"/score-team-event-request",scope:"wow.predictions.score",target:"wow",timeoutMs:330000},
  scoreV17WebIntelligenceResearchFallback:{method:"POST",path:"/v17/research/web-intelligence-fallback",scope:"wow.evidence.read",target:"wow",timeoutMs:180000},
  scoreV17MultiSportResearchFromScoutEvidence:{method:"POST",path:"/v17/research/web-intelligence-fallback/from-scout",scope:"wow.evidence.read",target:"wow",timeoutMs:180000},
  scoreWowV17SpreadForwardShadow:{method:"POST",path:"/internal/v17/spread-forward-shadow",scope:"wow.predictions.score",target:"wow",timeoutMs:180000},
  scoreWowV17NFLSpreadForwardShadow:{method:"POST",path:"/internal/v17/nfl-spread-forward-shadow",scope:"wow.predictions.score",target:"wow",timeoutMs:180000},
  scoreWowV17MLBRunLineForwardShadow:{method:"POST",path:"/internal/v17/mlb-run-line-forward-shadow",scope:"wow.predictions.score",target:"wow",timeoutMs:180000},
  getWowV17PickRequestRunState:{method:"GET",path:"/v17/pick-request-runs/{request_id}",scope:"wow.predictions.read",target:"wow",pathParams:["request_id"],query:["offset","limit","include_outcomes"]},
  runWowV17ResumablePickRequest:{method:"POST",path:"/v17/pick-request-runs/resumable",scope:"wow.predictions.score",target:"wow",timeoutMs:330000},
  closeWowV17PickRequestRun:{method:"POST",path:"/v17/pick-request-runs/{request_id}/close",scope:"wow.predictions.score",target:"wow",pathParams:["request_id"],timeoutMs:30000},
  getLlpV17BackendHealth:{method:"GET",path:"/functions/v1/wow-llp-action-gateway/health",scope:"llp.runtime.read",target:"llp"},
  getLlpV17Governance:{method:"GET",path:"/functions/v1/wow-llp-action-gateway/governance",scope:"llp.governance.read",target:"llp"},
  getLlpV17LiveProbabilityHealth:{method:"GET",path:"/functions/v1/wow-llp-action-gateway/live-probability/health",scope:"llp.governance.read",target:"llp"},
  captureLlpV17LiveEventState:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/capture-live-event-state",scope:"llp.predictions.score",target:"llp",timeoutMs:180000},
  scoreLlpV17LiveEvent:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/score-live-event",scope:"llp.predictions.score",target:"llp",timeoutMs:180000},
  getLlpV17HostContract:{method:"GET",path:"/functions/v1/wow-llp-action-gateway/v17/host-contract",scope:"llp.governance.read",target:"llp"},
  runLlpV17FullSlate:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/v17/daily-snapshot-run",scope:"llp.daily.run",target:"llp",timeoutMs:330000},
  readLlpV17FullSlateRows:{method:"GET",path:"/functions/v1/wow-llp-action-gateway/v17/daily-snapshot-run/{run_id}/rows",scope:"llp.predictions.read",target:"llp",pathParams:["run_id"],query:["offset","limit"]},
  readLlpV17TeamIntelligenceEvents:{method:"GET",path:"/functions/v1/wow-llp-action-gateway/v17/llp-team-intelligence/{run_id}/events",scope:"llp.predictions.read",target:"llp",pathParams:["run_id"],query:["offset","limit"]},
  scoreLlpV17TeamEvent:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/score-team-event",scope:"llp.predictions.score",target:"llp",timeoutMs:180000},
  scoreLlpV17TeamEventBatch:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/score-team-event-request",scope:"llp.predictions.score",target:"llp",timeoutMs:330000},
  scoreLlpV17SpreadForwardShadow:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/internal/v17/spread-forward-shadow",scope:"llp.predictions.score",target:"llp",timeoutMs:180000},
  scoreLlpV17NFLSpreadForwardShadow:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/internal/v17/nfl-spread-forward-shadow",scope:"llp.predictions.score",target:"llp",timeoutMs:180000},
  scoreLlpV17WNBASpreadForwardShadow:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/internal/v17/wnba-spread-forward-shadow",scope:"llp.predictions.score",target:"llp",timeoutMs:180000},
  scoreLlpV17MLBRunLineForwardShadow:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/internal/v17/mlb-run-line-forward-shadow",scope:"llp.predictions.score",target:"llp",timeoutMs:180000},
  recordLlpV17Recommendations:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/record-recommendations",scope:"llp.recommendations.write",target:"llp",timeoutMs:30000},
  settleLlpV17Recommendations:{method:"POST",path:"/functions/v1/wow-llp-action-gateway/settle-recommendations",scope:"llp.settlements.write",target:"llp",timeoutMs:30000},
});

export const WOW_ACTION_OPERATION_IDS=Object.freeze(["getWowV17BackendHealth","getWowV17Governance","getWowV17OfflinePropsHealth","scoreWowV17OfflineProp","getWowV17HostContract","getWowV17DetailedEvidenceContract","getWowV17Capabilities","getWowV17RundownMarketHealth","getWowV17OddsApiMarketHealth","getWowV17CompactEspnDiscovery","scoreWowProp","submitWowV17DailySnapshot","getWowV17DailySnapshotRun","runWowV17DailySnapshot","readWowV17DailySnapshotRowDetail","submitWowV17NFLPickemBoard","getWowV17NFLPickemRun","scoreWowPickRequest","scoreWowV17TeamEventFromWowHost","scoreWowTeamEventRequest","scoreV17WebIntelligenceResearchFallback","scoreV17MultiSportResearchFromScoutEvidence","scoreWowV17SpreadForwardShadow","scoreWowV17NFLSpreadForwardShadow","scoreWowV17MLBRunLineForwardShadow","lookupWowV17PredictionReceipts","recordWowV17Recommendations","settleWowV17Recommendations","getWowV17PickRequestRunState","runWowV17ResumablePickRequest","closeWowV17PickRequestRun"]);
export const LLP_ACTION_OPERATION_IDS=Object.freeze(["getLlpV17BackendHealth","getLlpV17Governance","getLlpV17LiveProbabilityHealth","captureLlpV17LiveEventState","scoreLlpV17LiveEvent","getLlpV17HostContract","runLlpV17FullSlate","readLlpV17FullSlateRows","readLlpV17TeamIntelligenceEvents","scoreLlpV17TeamEvent","scoreLlpV17TeamEventBatch","scoreLlpV17SpreadForwardShadow","scoreLlpV17NFLSpreadForwardShadow","scoreLlpV17WNBASpreadForwardShadow","scoreLlpV17MLBRunLineForwardShadow","recordLlpV17Recommendations","settleLlpV17Recommendations"]);
export const V17_TOOL_NAMES = Object.freeze(V17_TOOLS.map((entry) => entry.name));

export function assertV17Contract() {
  const tools = new Set(V17_TOOL_NAMES);
  const ops = new Set(Object.keys(V17_OPERATIONS));
  if (tools.size !== V17_TOOLS.length) throw new Error("DUPLICATE_MCP_TOOL_NAME");
  if (tools.size !== 48 || ops.size !== 48 || tools.size !== ops.size || [...tools].some((name) => !ops.has(name))) {
    throw new Error("MCP_OPERATION_MAP_MISMATCH");
  }
  if (WOW_ACTION_OPERATION_IDS.length !== 31 || LLP_ACTION_OPERATION_IDS.length !== 17) throw new Error("MCP_CANONICAL_ACTION_COUNT_MISMATCH");
  if ([...WOW_ACTION_OPERATION_IDS, ...LLP_ACTION_OPERATION_IDS].some((name) => !tools.has(name))) throw new Error("MCP_CANONICAL_ACTION_OPERATION_MISSING");
  if (LLP_ACTION_OPERATION_IDS.some((name) => V17_OPERATIONS[name]?.target !== "llp")) throw new Error("LLP_OPERATION_TARGET_MISMATCH");
  if (WOW_ACTION_OPERATION_IDS.some((name) => (V17_OPERATIONS[name]?.target || "wow") !== "wow")) throw new Error("WOW_OPERATION_TARGET_MISMATCH");
  if (CAN_EXECUTE !== false || TERMINAL_AUTHORITY !== "V17_TERMINAL_REDUCER") {
    throw new Error("V17_GOVERNANCE_INVARIANT_BROKEN");
  }
  const forbidden = /(place|submit|execute|route|approve|cancel).*(bet|wager|order)|(?:bet|wager|order).*(place|submit|execute|route|approve|cancel)/i;
  const unsafe = V17_TOOL_NAMES.filter((name) => forbidden.test(name));
  if (unsafe.length) throw new Error(`WAGER_EXECUTION_TOOL_FORBIDDEN:${unsafe.join(",")}`);
  return true;
}

assertV17Contract();
