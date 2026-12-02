import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { basename, extname } from "node:path";
import { once } from "node:events";

const build = new URL("../../artifacts/final-lock/dist/public/", import.meta.url);
const legacyPage = await readFile(new URL("../../index.html", import.meta.url), "utf8");
const requestsPage = await readFile(new URL("index.html", build));
const revision = process.env.WOW_PREVIEW_SHA;
if (!/^[a-f0-9]{40}$/.test(revision ?? "")) throw new Error("Set WOW_PREVIEW_SHA to the built commit SHA.");

const moneyline = [
  { sport: "NBA", away_team: "Boston Celtics", home_team: "New York Knicks", bets: [
    { type: "moneyline", line: -135, pick: "Boston Celtics", decision: "QUALIFIED" },
    { type: "spread", line: -3.5, pick: "Boston Fixture Spread", decision: "QUALIFIED" },
  ] },
  { sport: "NHL", away_team: "Toronto Maple Leafs", home_team: "Boston Bruins", bets: [
    { type: "moneyline", line: 110, pick: "Toronto Maple Leafs", decision: "QUALIFIED" },
  ] },
];

const fixtureLink = '<p style="padding:12px"><a href="/final-lock/">Open synthetic V17 prop fixture</a></p>';
const seededBoard = `<script>
  _teamsLLPGames = ${JSON.stringify(moneyline)};
  renderTeamsBoardOutput();
</script>`;
const csp = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'";

const server = createServer(async (req, res) => {
  const path = new URL(req.url, "http://localhost").pathname;
  function send(status, type, body) {
    res.writeHead(status, { "Content-Type": type, "Content-Security-Policy": csp, "Cache-Control": "no-store" });
    res.end(body);
  }
  function json(status, body) {
    send(status, "application/json", JSON.stringify(body));
  }

  try {
    if (req.method === "POST" && path === "/api/v17/score-pick-request") {
      let body = "";
      for await (const chunk of req) {
        body += chunk;
        if (body.length > 8192) return json(413, { code: "FIXTURE_REQUEST_TOO_LARGE" });
      }
      let request;
      try { request = JSON.parse(body); }
      catch { return json(400, { code: "INVALID_FIXTURE_JSON" }); }
      const row = request?.rows?.[0];
      if (request?.rows?.length !== 1 || !request.request_id || row?.sport !== "NBA" ||
          row.player !== "Fixture Guard" || row.stat_type !== "POINTS" || row.line !== 24.5 ||
          row.source_type !== "NORMALIZED" || !["fixture-ready", "fixture-hold"].includes(row.event_id)) {
        return json(400, { code: "UNRECOGNIZED_NBA_FIXTURE", can_execute: false });
      }
      const hold = row.event_id === "fixture-hold";
      return json(200, {
        request_id: request.request_id,
        can_execute: false,
        rows: [{
          row_key: row.row_key,
          terminal_status: hold ? "HOLD" : "MODEL_QUALIFIED",
          code: hold ? "NBA_LINEUP_EVIDENCE_MISSING" : "FIXTURE_RECEIPT",
          probability_publishable: !hold,
          rank_eligible: !hold,
          calibrated_probability: 0.61,
          calibrated_probability_lower_bound: 0.55,
          ...(!hold && { prediction_id: "nba-ui-fixture-prediction" }),
        }],
      });
    }

    if (req.method !== "GET") return json(405, { code: "FIXTURE_METHOD_NOT_ALLOWED" });
    if (path === "/__wow_nba_fixture") return json(200, { revision, mode: "synthetic-nba-browser", can_execute: false });
    if (path === "/") return send(200, "text/html; charset=utf-8", legacyPage
      .replace(/<body(?:\s[^>]*)?>/i, (tag) => tag + fixtureLink)
      .replace(/<\/body>/i, () => seededBoard + "</body>"));
    if (path === "/final-lock/") return send(200, "text/html; charset=utf-8", requestsPage);
    if (/^\/final-lock\/assets\/[\w.-]+$/.test(path)) {
      const file = basename(path);
      const types = { ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml" };
      if (types[extname(file)]) return send(200, types[extname(file)], await readFile(new URL("assets/" + file, build)));
    }
    return json(404, { code: "FIXTURE_ROUTE_NOT_FOUND" });
  } catch (error) {
    console.error(error);
    return json(500, { code: "FIXTURE_SERVER_ERROR", can_execute: false });
  }
});

server.listen(Number(process.env.WOW_PREVIEW_PORT ?? 4173), "127.0.0.1");
await once(server, "listening");
console.log("NBA browser fixture listening on port %d", server.address().port);
