// WOW V17 PropsMadness Intelligence v3.0.6 — WOW-first, user-invoked read-only research.
(function(){
"use strict";
const E=window.WowEvidenceEngine, $=id=>document.getElementById(id);
const LOG_KEY="wow_propsmadness_v3_pick_log";
const WOW_PACKAGE_SCHEMA="wow.pm.candidate-package.v1";
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
let candidateQueue=[],wowSlips=[],loaded=null,stopRequested=false,busy=false,sessionLog=[],captureSeq=0;
const origins=new Set(["https://propsmadness.com","https://www.propsmadness.com"]);
function allowed(url){try{const u=new URL(url);return origins.has(u.origin)&&/^\/(nba|nfl|wnba|mlb)(?:\/|$)/.test(u.pathname)&&!u.username&&!u.password;}catch{return false;}}
function safeUrl(url){if(!allowed(url))return null;const u=new URL(url);for(const key of [...u.searchParams.keys()])if(!["player","market","match"].includes(key))u.searchParams.delete(key);u.hash="";return u.href;}
function status(message){$("scanStatus").textContent=message;}
function setField(id,value){$(id).value=value===null||value===undefined?"":String(value);}
function norm(s){return String(s||"").normalize("NFD").replace(/[\u0300-\u036f]/g,"").replace(/\s+/g," ").trim().toLowerCase();}
function normalizeWowCandidate(c,index){
 const player=String(c.player||c.player_name||'').trim(),league=String(c.league||c.sport||'').toUpperCase(),stat_type=String(c.stat_type||c.market||'').toUpperCase(),raw_line=String(c.raw_line??c.exact_line??c.line??'').trim(),side=String(c.direction||c.side||'').toUpperCase();
 const scoreReceipt=String(c.score_receipt_id||c.receipt_id||'').trim(),predictionId=String(c.prediction_id||'').trim(),receipt=scoreReceipt||predictionId,prob=c.probability??c.model_probability;
 if(!String(c.candidate_id||'').trim()||!player||!['NBA','NFL','WNBA','MLB'].includes(league)||!stat_type||!raw_line||!['MORE','LESS'].includes(side))throw Error('Candidate '+(index+1)+' missing player, supported PropsMadness league, market, exact line or MORE/LESS direction.');
 if(!receipt||typeof prob!=='number'||!Number.isFinite(prob)||prob<0||prob>1)throw Error('Candidate '+(index+1)+' requires an authentic score receipt ID and numeric model probability (0..1).');
 if(c.display_authorized!==true||c.rank_eligible!==true)throw Error('Candidate '+(index+1)+' is not explicitly display-authorized and rank-eligible by WOW.');
 const model=String(c.model_id||c.specialist_id||'').trim();if(!model)throw Error('Candidate '+(index+1)+' is missing model/specialist identity.');
 const url=safeUrl(c.propsmadness_url||c.url);
 return {source:'WOW_MODEL',candidate_id:String(c.candidate_id||'').trim(),player,league,stat_type,raw_line,board_line_hint:raw_line,direction:side,wow:{prediction_id:predictionId||null,score_receipt_id:scoreReceipt||null,receipt_id:c.receipt_id||null,model_id:model,probability:prob,calibrated_lower_bound:c.calibrated_lower_bound??null,calibration_status:c.calibration_status??null,rank_eligible:c.rank_eligible??null,terminal_status:c.terminal_status??null,event_id:c.event_id||null,game:c.game||c.matchup||null,model_timestamp:c.model_timestamp||c.scored_at||null},event_key:c.event_id||c.event_key||null,url,profile_path:c.profile_path||null,source_index:index,evalStatus:'WOW_IMPORTED'};
}
function validateWowPackage(pkg){
 if(!pkg||pkg.schema!==WOW_PACKAGE_SCHEMA||!Array.isArray(pkg.candidates)||!pkg.candidates.length||!Array.isArray(pkg.slips)||!pkg.slips.length)throw Error('Unsupported package. Expected schema '+WOW_PACKAGE_SCHEMA+' with non-empty candidates[] and slips[].');
 if(pkg.governance?.can_execute!==false||pkg.can_execute===true)throw Error('WOW package must explicitly declare governance.can_execute=false.');
 const rows=pkg.candidates.map(normalizeWowCandidate),ids=new Set();for(const r of rows){if(ids.has(r.candidate_id))throw Error('Duplicate candidate_id: '+r.candidate_id);ids.add(r.candidate_id);}
 if(new Set(rows.map(x=>x.league)).size!==1)throw Error('Import one league per verification batch; split NBA and NFL candidates into separate packages.');
 const slips=pkg.slips.map((slip,i)=>{const sid=String(slip.slip_id||'').trim(),refs=slip.candidate_ids;if(!sid||!Number.isInteger(slip.rank)||slip.rank<1||!Array.isArray(refs)||refs.length<2||new Set(refs).size!==refs.length)throw Error('Slip '+(i+1)+' requires slip_id, positive rank and at least two candidate_ids.');if(slip.display_authorized!==true||slip.rank_eligible!==true)throw Error('Slip '+sid+' is not explicitly display-authorized and rank-eligible by WOW.');if(refs.some(id=>!ids.has(id)))throw Error('Slip '+sid+' references an unknown candidate_id.');return {slip_id:sid,rank:slip.rank,candidate_ids:[...new Set(refs)],model_id:slip.model_id||null,score_receipt_id:slip.score_receipt_id||null,joint_probability:slip.joint_probability??null,calibrated_lower_bound:slip.calibrated_lower_bound??null,correlation_status:slip.correlation_status||null,display_authorized:true,rank_eligible:true};});
 if(new Set(slips.map(x=>x.slip_id)).size!==slips.length)throw Error('Duplicate slip_id in WOW package.');
 for(const row of rows)row.slip_ids=slips.filter(x=>x.candidate_ids.includes(row.candidate_id)).map(x=>x.slip_id);
 if(rows.some(x=>!x.slip_ids.length))throw Error('Every candidate must belong to at least one WOW-generated slip.');
 return {rows,slips};
}

async function getActiveTab(){return (await chrome.tabs.query({active:true,lastFocusedWindow:true}))[0]||null;}
function navigationMatches(actual,wanted){try{if(!allowed(actual)||!allowed(wanted))return false;const a=new URL(actual),w=new URL(wanted);return a.origin===w.origin&&a.pathname.replace(/\/$/,"")===w.pathname.replace(/\/$/,"")&&[...w.searchParams].every(([k,v])=>a.searchParams.get(k)===v);}catch{return false;}}
async function navigateAndWait(tabId,url){if(!allowed(url))throw Error("UNAPPROVED_NAVIGATION");await chrome.tabs.update(tabId,{url:safeUrl(url)});for(let j=0;j<50;j++){const tab=await chrome.tabs.get(tabId);if(tab.status==="complete"&&navigationMatches(tab.url,url)){await sleep(800);return;}await sleep(200);}throw Error("TAB_LOAD_TIMEOUT_OR_REDIRECT");}
async function runInTab(tabId,func,args=[]){const tab=await chrome.tabs.get(tabId);if(!allowed(tab.url))return {ok:false,reason:"ORIGIN_NOT_ALLOWED"};const out=await chrome.scripting.executeScript({target:{tabId},func,args});return out?.[0]?.result||{ok:false,reason:"PAGE_NOT_READABLE"};}
async function runDomScan(tabId){const data=await runInTab(tabId,scanPropsMadnessDom,[E.PROVIDERS]);if(!data?.ok)return data;const tab=await chrome.tabs.get(tabId);if(safeUrl(tab.url)!==safeUrl(data.url))return {ok:false,reason:"SNAPSHOT_NAVIGATION_MISMATCH"};data.tab_id=tabId;data.discovered=(data.discovered||[]).map(r=>({...r,source_ref:data.url,captured_at_utc:data.captured_at_utc}));return data;}
  function scanPropsMadnessDom(providers) {
    function cleanText(el) {
      return el ? String(el.textContent || "").replace(/\s+/g, " ").trim() : "";
    }
    const href = window.location.origin + window.location.pathname + (window.location.search ? '?'+new URLSearchParams(Array.from(new URLSearchParams(window.location.search)).filter(([k])=>['player','market','match'].includes(k))).toString() : '');
    if (!['https://propsmadness.com','https://www.propsmadness.com'].includes(window.location.origin)) return {ok:false,reason:'ORIGIN_NOT_ALLOWED'};
    if (!/^\/(nba|nfl|wnba|mlb)(?:\/|$)/i.test(window.location.pathname)) return {ok:false,reason:'LEAGUE_NOT_SUPPORTED'};
    const path = window.location.pathname.toLowerCase();
    const league = path.includes("/nfl") ? "NFL" : path.includes("/wnba") ? "WNBA" : path.includes("/mlb") ? "MLB" : "NBA";

    function parseOddsPair(text) {
      const m = text.match(/(?:O(?:ver)?\s*)?([+-]\d{3,4})\s*(?:\/|\||\s+U(?:nder)?\s*)\s*(?:U(?:nder)?\s*)?([+-]\d{3,4})/i);
      if (m) return { over_odds: Number(m[1]), under_odds: Number(m[2]) };
      return { over_odds: null, under_odds: null };
    }
    function parseHitsGames(text) {
      const m = text.match(/\b(\d{1,3})\s*\/\s*(\d{1,3})\b/);
      if (m) return { hits: Number(m[1]), games: Number(m[2]) };
      return { hits: null, games: null };
    }
    function parseLine(text) {
      const m = text.match(/\b(\d{1,3}\.5)\b/);
      return m ? Number(m[1]) : null;
    }

    const params = new URLSearchParams(window.location.search);

    // The site names markets one way on the board ("Pts") and another on the chart ("Points").
    // Deep links use "player-" + the chart name.
    const MARKET_BY_UNIT = {
      NBA: {
        "pts": "Points", "ast": "Assists", "reb": "Rebounds", "3pt": "Made Threes",
        "p+a": "Points + Assists", "p+r": "Points + Rebounds", "r+a": "Rebounds + Assists",
        "p+r+a": "Points + Rebounds + Assists", "pra": "Points + Rebounds + Assists", "dd": "Double Double", "td": "Triple Double"
      },
      WNBA: {
        "pts": "Points", "ast": "Assists", "reb": "Rebounds", "3pt": "Made Threes",
        "p+a": "Points + Assists", "p+r": "Points + Rebounds", "r+a": "Rebounds + Assists",
        "p+r+a": "Points + Rebounds + Assists", "pra": "Points + Rebounds + Assists", "dd": "Double Double", "td": "Triple Double"
      },
      MLB: {
        "h": "Hits", "hits": "Hits", "tb": "Total Bases", "hr": "Home Runs", "rbi": "Runs Batted In",
        "r": "Runs", "so": "Strikeouts", "ks": "Strikeouts", "bb": "Walks", "sb": "Stolen Bases",
        "pitcher ks": "Pitcher Strikeouts", "earned runs": "Earned Runs", "outs": "Pitching Outs"
      },
      NFL: {
        "pass yds": "Passing Yards", "pass td": "Passing Touchdowns", "pass cmp": "Passing Completions",
        "pass att": "Passing Attempts", "lpc": "Longest Passing Completion", "int": "Interceptions",
        "rush yds": "Rushing Yards", "rush att": "Rushing Attempts", "lng rush": "Longest Rush",
        "rec yds": "Receiving Yards", "rec": "Receptions", "lng rec": "Longest Reception",
        "r+r yds": "Rushing + Receiving Yards", "p+r yds": "Passing + Rushing Yards", "td": "Touchdowns"
      }
    };
    function marketSlug(name) {
      return String(name || "").toLowerCase().replace(/[()]/g, "").replace(/\s*\+\s*/g, "-").trim().replace(/\s+/g, "-");
    }
    function visibleText(el) {
      return el ? String(typeof el.innerText === "string" ? el.innerText : el.textContent || "").replace(/\s+/g, " ").trim() : "";
    }
    // The site keeps previously visited sections in the page, hidden. Never read those.
    function isShown(el) {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && !el.closest("[hidden],[aria-hidden=true]") && getComputedStyle(el).visibility !== "hidden" && getComputedStyle(el).display !== "none";
    }
    function injuryTag(text) {
      if (/\bdoubtful\b/i.test(text)) return "DOUBTFUL";
      if (/\bgame-time decision\b|\bquestionable\b|\bGTD\b/i.test(text)) return "GTD";
      if (/\bout\b/i.test(text)) return "OUT";
      return null;
    }
    const ODDS = "([+-]\\d{2,5}|N\\/A)";
    const toOdds = (v) => (v && v !== "N/A" ? Number(v) : null);

    // 1. Explore board rows. Only tables with Player and Line columns and no Result column
    // are prop boards; the chart's game log and the similar-players table are not.
    const discovered = [];
    const seenUrls = new Set();
    for (const table of Array.from(document.querySelectorAll("table"))) {
      if (!table.rows.length || !isShown(table)) continue;
      const head = Array.from(table.rows[0].cells).map((c) => cleanText(c).toLowerCase());
      const iPlayer = head.indexOf("player");
      const iLine = head.indexOf("line");
      const iGrade = head.indexOf("matchup");
      if (iPlayer < 0 || iLine < 0 || head.includes("result")) continue;
      // Single-market boards (/nfl/props/passing-yards) name the market in the address, not the row.
      const pageMarket = (path.match(/\/props\/([a-z0-9-]+)\/?$/) || [])[1] || null;

      for (const tr of Array.from(table.rows).slice(1).filter(isShown)) {
        const cells = Array.from(tr.cells);
        const link = cells[iPlayer] && cells[iPlayer].querySelector("a");
        const pairedOffer = visibleText(cells[iLine]).match(
          new RegExp("(\\d+(?:\\.\\d+)?\\+?)\\s*([A-Za-z0-9+ ]*?)\\s*O\\s*" + ODDS + "\\s*U\\s*" + ODDS));
        const lineText=visibleText(cells[iLine]);
        const simple=lineText.match(/(?:^|\s)(\d+(?:\.\d+)?\+?)\s*([A-Za-z0-9+ ]*?)(?=\s+(?:MORE|LESS|O[+-]|U[+-]|Goblin|Demon|Standard)\b|$)/i);
        const offer=pairedOffer||simple;
        if (!link || !offer) {
          discovered.push({source:"EXPLORE_UNPARSED",player:visibleText(cells[iPlayer])||"Unknown",league,
            stat_type:pageMarket?.replace(/-/g,"_").toUpperCase()||null,exact_line:null,observed_platform:null,
            offer_verified:false,available_directions:[],locked_free_preview:/\blocked\b|pro only|upgrade/i.test(visibleText(tr)),
            url:null,holdReason:"BOARD_ROW_UNPARSED"});
          continue;
        }

        const who = visibleText(cells[iPlayer]).replace(/\s+[A-Z]{2,3}\s+(?:vs|@)\s+[A-Z]{2,3}\b.*$/, "");
        const name = who.replace(/\s+(?:game-time decision|questionable|doubtful|probable|out)$/i, "");
        const photo = Array.from(tr.querySelectorAll("img"))
          .map((i) => (i.src.match(/\/images\/players\/(\d+)\./) || [])[1]).find(Boolean) || null;
        const market = MARKET_BY_UNIT[league][String(offer[2]||"").trim().toLowerCase()];
        const profilePath = (link.href.match(/^https?:\/\/[^/]+(\/(?:nba|nfl)\/players\/[a-z0-9-]+)/) || [])[1] || null;
        const slug = market ? marketSlug(market) : pageMarket;
        const recent = Array.from(tr.querySelectorAll("svg[aria-label]"))
          .map((g) => g.getAttribute("aria-label")).find((l) => /^Last \d+ games/i.test(l)) || "";
        const count = (w) => Number((recent.match(new RegExp("(\\d+) " + w)) || [])[1] || 0);
        const recentGames = count("over") + count("under") + count("push");
        const grade = iGrade >= 0 ? visibleText(cells[iGrade]) : "";
        // The row's own link is a profile page with no game chart, so build the chart page's address.
        const url = photo && slug
          ? `${window.location.origin}/${league.toLowerCase()}?player=${photo}&market=player-${slug}`
          : null;

        discovered.push({
          source: "EXPLORE",
          player: name.slice(0, 60),
          league,
          stat_type: slug ? slug.replace(/-/g, "_").toUpperCase() : (offer[2].toUpperCase() || null),
          exact_line: null, raw_line:null, observed_platform:null, available_directions:[], offer_verified:false, board_line_hint:offer[1],
          over_odds: null,
          under_odds: null,
          hits: null,
          games: null,
          matchup_grade: /^[ABCDF][+-]?$/.test(grade) ? grade : null,
          profile_path: profilePath,
          board_injury: who === name ? null : injuryTag(who),
          locked_free_preview: /\blocked\b|pro only|upgrade/i.test(visibleText(tr)),
          url
        });
        if (url) seenUrls.add(url);
      }
    }

    // Visible links are unverified discovery leads, never a substitute for a selected offer.
    for (const a of Array.from(document.querySelectorAll("a[href*='player=']")).filter(isShown)) {
      if (seenUrls.has(a.href)) continue;
      seenUrls.add(a.href);
      const u = new URL(a.href, window.location.origin);
      if (u.origin !== window.location.origin || !/^\/(nba|nfl)(?:\/|$)/.test(u.pathname)) continue;
      discovered.push({source:"SITE_LINK",player:visibleText(a).slice(0,80)||"Unknown",league,
        stat_type:u.searchParams.get("market")?.replace(/^player-/,"").replace(/-/g,"_").toUpperCase()||null,
        exact_line:null,raw_line:null,observed_platform:null,available_directions:[],offer_verified:false,
        locked_free_preview:false,url:u.href,holdReason:"DISCOVERY_ONLY — exact offer not verified"});
    }

    // 2. Player Breakdown: read the chart's accessibility table, cross-checked against the
    // chart's own description. Bar labels are not used: the site omits them on short bars.
    function readChart() {
      const hold = (reason) => ({ ok: false, reason });
      const NUM = /^-?\d+(\.\d+)?$/;
      const charts = Array.from(document.querySelectorAll('svg[role="img"][aria-label]'))
        .filter((g) => /^Bar chart of /i.test(g.getAttribute("aria-label")) && isShown(g));
      if (charts.length !== 1) return hold(charts.length ? "MULTIPLE_CHARTS" : "NO_GAME_CHART_ON_PAGE");
      const label = charts[0].getAttribute("aria-label").replace(/\s+/g, " ").trim();
      const tables = Array.from(document.querySelectorAll("table"))
        .filter((t) => /game-by-game detail for the chart above/i.test(cleanText(t.caption)) && isShown(t));
      if (tables.length !== 1) return hold("GAME_TABLE_NOT_FOUND");

      const rows = Array.from(tables[0].rows).filter(isShown).map((r) => Array.from(r.cells).map(visibleText));
      const head = (rows.shift() || []).map((h) => h.toLowerCase());
      const iResult = head.indexOf("result");
      const iLine = head.indexOf("line");
      const iOutcome = head.indexOf("over or under");
      const iDate = head.findIndex(h=>["date","game date"].includes(h));
      const iOpp = head.findIndex(h=>["opponent","opp","matchup","game"].includes(h));
      if (iResult < 0 || iLine < 0 || iOutcome < 0) return hold("GAME_TABLE_COLUMNS_CHANGED");

      const games = rows.filter((r) => NUM.test(r[iResult]));
      const upcoming = rows.find((r) => /^upcoming$/i.test(r[iOutcome]));
      if (games.length === 0) return hold("NO_COMPLETED_GAMES");
      const said = (w) => {const m=label.match(new RegExp("(\\d+) " + w));return m?Number(m[1]):null;};
      const listed = (w) => games.filter((r) => r[iOutcome].toLowerCase() === w).length;
      if (said("games?") !== games.length || said("over") !== listed("over") || said("under") !== listed("under")) {
        return hold("CHART_AND_TABLE_DISAGREE");
      }
      // In Closing Lines mode past rows carry their own lines, so use today's line only.
      const line = (label.match(/against a line of (-?\d+(?:\.\d+)?)/i) || [])[1] || (upcoming && upcoming[iLine]);
      const who = label.match(/^Bar chart of (.+) Player (.+?) by game\./i);
      if (!NUM.test(line || "")) return hold("CURRENT_LINE_NOT_FOUND");
      if (!who) return hold("CHART_LABEL_CHANGED");
      const records = games.map(r=>({game_id:iDate>=0 && iOpp>=0 && r[iDate] && r[iOpp] ? r[iDate]+"|"+r[iOpp] : null,
        completed:true,value:Number(r[iResult])}));
      const ids=records.map(r=>r.game_id);
      const idsOk=ids.every(Boolean)&&new Set(ids).size===ids.length;
      return {ok:true,player:who[1],market:who[2],line:Number(line),values:games.map(r=>Number(r[iResult])),
        records:idsOk?records:null,history_identity_verified:idsOk,history_missing:rows.length-games.length-(upcoming?1:0)};
    }

    // Volume is per minute in the NBA, and per attempt or target in the NFL.
    function workloadLabel(market) {
      if (league === "NBA") return "MINS";
      if (/^Passing (?!\+)/.test(market)) return "PASS ATT";
      if (/^Rushing (?!\+)/.test(market)) return "RUSH ATT";
      if (/^(Receiving|Receptions)/.test(market)) return "TGT";
      return null;
    }

    // The selected player's header: the smallest block holding both "HIT RATE" and the chart's player.
    function readHeader(player, market, chartLine) {
      const none={over_odds:null,under_odds:null,workload_avg:null,observed_platform:null,raw_line:null,
        exact_line:null,available_directions:[],offer_verified:false,offer_type:null,period:null,offer_reason:"EXACT_SELECTED_OFFER_NOT_FOUND"};
      const eq=s=>{const key=String(s||"").trim().toLowerCase();return providers&&Object.hasOwn(providers,key)?providers[key]:null;};
      const marker=e=>isShown(e)?eq(e.tagName==="IMG"?e.getAttribute("alt"):e.children.length===0?visibleText(e):""):null;
      const markers=root=>[root,...root.querySelectorAll("img,button,span,div,p")].filter(e=>marker(e));
      const esc=x=>String(x).replace(/[.*+?^${}()|[\]\\]/g,"\\$&");
      const units=Object.keys(MARKET_BY_UNIT[league]).filter(k=>MARKET_BY_UNIT[league][k].toLowerCase()===market.toLowerCase());
      const unitPattern=[market,...units].sort((a,b)=>b.length-a.length).map(esc).join("|");
      const scopeCandidates=Array.from(document.querySelectorAll("span, div, p, button"))
        .filter(e=>e.children.length===0&&/^hit rate$/i.test(cleanText(e))&&isShown(e));
      const scopes=[];
      for(const leaf of scopeCandidates){let el=leaf;for(let j=0;el&&j<9;j++,el=el.parentElement){
        if(visibleText(el).includes(player)&&markers(el).length){scopes.push(el);break;}
      }}
      if(scopes.length!==1)return {...none,offer_reason:scopes.length?"AMBIGUOUS_PLAYER_HEADER":"NO_SELECTED_PROVIDER_IN_PLAYER_HEADER"};
      const scope=scopes[0], text=visibleText(scope);
      const label=workloadLabel(market),work=label?text.match(new RegExp("\\b"+label+"\\s*(\\d+(?:\\.\\d+)?)","i")):null;
      none.workload_avg=work?Number(work[1]):null;
      // Look only at the selected player's bounded header. Multiple providers within that
      // header are ambiguous (e.g. open odds-comparison popover). Never use a page-wide name.
      const books=[...new Set(markers(scope).map(marker))];
      if(books.length!==1)return {...none,offer_reason:"AMBIGUOUS_PROVIDER_SCOPE"};
      const book=books[0], offers=[];
      for(const m of markers(scope)){
        let card=m;
        for(let j=0;card&&j<8;j++,card=card.parentElement){
          if(!scope.contains(card))break;
          if([...new Set(markers(card).map(marker))].length!==1)break;
          const raw=visibleText(card);
          const lines=[...raw.matchAll(new RegExp("(?:^|\\s)(\\d+(?:\\.\\d+)?\\+?)\\s*(?:"+unitPattern+")(?=\\s|$)","gi"))];
          const distinct=[...new Set(lines.map(x=>x[1]))];
          if(distinct.length>1)return {...none,offer_reason:"AMBIGUOUS_THRESHOLDS"};
          if(distinct.length!==1){if(card===scope)break;continue;}
          // Require explicit offered direction, or explicit priced O/U sides. N/A is not an offer.
          const token=distinct[0],line=Number(token.replace(/\+$/,""));
          if(!Number.isFinite(line)||line!==chartLine)return {...none,observed_platform:book,offer_reason:"OFFER_CHART_LINE_MISMATCH"};
          const over=raw.match(/(?:^|\s)(?:O|Over)\s*([+-]\d{3,5})(?=\s|$)/i);
          const under=raw.match(/(?:^|\s)(?:U|Under)\s*([+-]\d{3,5})(?=\s|$)/i);
          const dirs=[];
          const exactControl=label=>[card,...card.querySelectorAll("button,span,div")].some(e=>isShown(e)&&!e.disabled&&!e.closest("[disabled],[aria-disabled=true]")&&visibleText(e).toUpperCase()===label);
          const literalSides=raw.match(/\b(More(?:\s+Less)?|Less(?:\s+More)?)(?=\s+(?:Standard|Goblin|Demon|Full Game|First Half|First Quarter)\b|$)/i)?.[1]||"";
          if(over||exactControl("MORE")||/\bMORE\b/i.test(literalSides)||token.endsWith("+"))dirs.push("MORE");
          if(!token.endsWith("+")&&(under||exactControl("LESS")||/\bLESS\b/i.test(literalSides)))dirs.push("LESS");
          if(!dirs.length){if(card===scope)break;continue;}
          if(card.disabled||card.closest("[disabled],[aria-disabled=true]")||/\blocked\b|pro only|upgrade|unavailable|suspended/i.test(raw))return {...none,observed_platform:book,offer_reason:"OFFER_LOCKED_OR_UNAVAILABLE"};
          const types=[...new Set((raw.match(/\b(?:standard|goblin|demon)\b/gi)||[]).map(x=>x.toLowerCase()))];
          const offerType=types.length===1?types[0].toUpperCase():types.length===0&&!["PrizePicks","Underdog","Sleeper"].includes(book)&&over&&under?"SPORTSBOOK_QUOTE":null;
          const period=/\bfirst half\b|\b1st half\b/i.test(raw)?"FIRST_HALF":/\bfirst quarter\b|\b1st quarter\b/i.test(raw)?"FIRST_QUARTER":/\bfull game\b/i.test(raw)?"FULL_GAME":null;
          const obj={observed_platform:book,raw_line:token,exact_line:line,available_directions:dirs,offer_verified:true,
            offer_type:offerType,period,over_odds:over?Number(over[1]):null,under_odds:under?Number(under[1]):null,workload_avg:none.workload_avg,offer_reason:null};
          offers.push(obj); break;
        }
      }
      const keys=new Map(offers.map(o=>[JSON.stringify(o),o]));
      return keys.size===1?[...keys.values()][0]:{...none,observed_platform:book,offer_reason:keys.size?"AMBIGUOUS_OFFER":"NO_EXPLICIT_OFFER_DIRECTION"};
    }

    // Active filters show as chips above the chart, each with a lock button named after it.
    // With the Filters panel open the same name appears twice, so count each once.
    const activeFilters = Array.from(new Set(Array.from(document.querySelectorAll("button[aria-label]"))
      .filter((b) => isShown(b) && visibleText(b)
        && ["Lock ", "Unlock "].some((w) => b.getAttribute("aria-label") === w + visibleText(b)))
      .map(visibleText)));

    const chart = readChart();
    const header = chart.ok ? readHeader(chart.player, chart.market, chart.line) : { over_odds: null, under_odds: null, workload_avg: null };

    return {
      ok: true,
      can_execute: false,
      captured_at_utc: new Date().toISOString(),
      url: href,
      league,
      view_type: chart.ok ? "PLAYER_BREAKDOWN" : (/\/players\//.test(path) ? "PLAYER_PROFILE" : "BOARD"),
      discovered, coverage_note:"Visible rendered rows only; pagination/virtualized rows not established.",
      player_breakdown: {
        chart_ok: chart.ok,
        chart_reason: chart.ok ? null : chart.reason,
        // The site swaps a locked player for an unlocked one, so callers must check these.
        page_player_id: params.get("player"),
        page_market_slug: chart.ok ? "player-" + marketSlug(chart.market) : null,
        player: chart.ok ? chart.player : null,
        league,
        stat_type: chart.ok ? marketSlug(chart.market).replace(/-/g, "_").toUpperCase() : null,
        chart_line: chart.ok ? chart.line : null, exact_line: header.exact_line ?? null, raw_line:header.raw_line ?? null, observed_platform:header.observed_platform ?? null, available_directions:header.available_directions || [], offer_type:header.offer_type ?? null, period:header.period ?? null, offer_verified:header.offer_verified===true, offer_reason:header.offer_reason || null,
        over_odds: header.over_odds,
        under_odds: header.under_odds,
        workload_avg: header.workload_avg,
        active_filters: activeFilters,
        chart_values: chart.ok ? chart.values : [], chart_records:chart.ok?chart.records:null, history_identity_verified:chart.ok&&chart.history_identity_verified, history_missing:chart.ok?chart.history_missing:null, captured_at_utc:new Date().toISOString(), source_ref:href
      }
    };
  }

  async function setChartView(mode,expected) {
    const matchesContext=()=>{const p=new URLSearchParams(location.search);return ["https://propsmadness.com","https://www.propsmadness.com"].includes(location.origin)&&expected&&p.get("player")===expected.page_player_id&&p.get("market")===expected.page_market_slug;};
    if(!matchesContext())return {ok:false,reason:"CHART_CONTEXT_CHANGED"};
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const isShown = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !el.closest("[hidden],[aria-hidden=true]") && getComputedStyle(el).visibility!=="hidden"; };
    const textOf = (el) => String(el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    const buttons = () => Array.from(document.querySelectorAll("button")).filter(isShown);
    const button = (text) => {if(!matchesContext())return null;const matches=buttons().filter(b=>textOf(b)===text);return matches.length===1?matches[0]:null;};
    const chips = () => buttons().filter((b) => textOf(b)
      && ["Lock ", "Unlock "].some((w) => b.getAttribute("aria-label") === w + textOf(b))).map(textOf);
    const chartLabel = () => {
      if(!matchesContext())return null;
      const c = Array.from(document.querySelectorAll('svg[role="img"][aria-label^="Bar chart of "]')).find(isShown);
      return c ? c.getAttribute("aria-label") : null;
    };
    const until = async (test, ms = 4000) => {
      for (let t = 0; t < ms; t += 150) {
        if (test()) return true;
        await sleep(150);
      }
      return false;
    };
    // The chart redraws after each control; wait until its description stops changing.
    const settle = async () => {
      await sleep(600);
      let last = chartLabel();
      let same = 0;
      return await until(() => {
        const now = chartLabel();
        same = now !== null && now === last ? same + 1 : 0;
        last = now;
        return same >= 4;
      });
    };
    const fail = (reason) => ({ ok: false, reason });

    if (mode === "season") {
      if (chips().length) return fail("FILTERS_ALREADY_ON (clear them on the page first)");
      if (!button("Max")) {
        const open = button("Filters");
        if (!open) return fail("FILTERS_BUTTON_NOT_FOUND");
        open.click();
        if (!(await until(() => button("Max")))) return fail("GAMES_CONTROL_NOT_FOUND");
        if(!(await settle()))return fail("CHART_DID_NOT_SETTLE");
      }
      const seasons = buttons().filter((b) => /^\d\d\/\d\d$/.test(textOf(b)) && b.hasAttribute("aria-pressed"))
        .sort((a, b) => textOf(a).localeCompare(textOf(b)));
      const dateParts={};for(const part of new Intl.DateTimeFormat("en-US",{timeZone:"America/Chicago",year:"numeric",month:"numeric"}).formatToParts(new Date()))dateParts[part.type]=part.value;
      const month=Number(dateParts.month),year=Number(dateParts.year),nba=location.pathname.startsWith("/nba");
      const startYear=year-(month<(nba?10:9)?1:0);
      const currentLabel=String(startYear%100).padStart(2,"0")+"/"+String((startYear+1)%100).padStart(2,"0");
      const candidates=seasons.filter(b=>textOf(b)===currentLabel);
      const current=candidates.length===1?candidates[0]:null;
      if(!current)return fail("CURRENT_SEASON_CONTROL_UNVERIFIED");
      if (current.getAttribute("aria-pressed") !== "true") {
        if(!matchesContext())return fail("CHART_CONTEXT_CHANGED"); current.click();
        if(!(await settle()))return fail("CHART_DID_NOT_SETTLE");
      }
      if(!button("Max"))return fail("GAMES_CONTROL_NOT_UNIQUE"); button("Max").click();
      if(!(await settle()))return fail("CHART_DID_NOT_SETTLE");
      const max=button("Max"),selected=current.getAttribute("aria-pressed")==="true"||buttons().some(b=>textOf(b)===textOf(current)&&b.getAttribute("aria-pressed")==="true");
      if(!selected||!max||!(max.getAttribute("aria-pressed")==="true"||max.getAttribute("aria-selected")==="true"||max.getAttribute("data-state")==="on"))return fail("SEASON_MAX_SELECTION_UNVERIFIED");
      return { ok: true, season_label:textOf(current) };
    }

    if (mode === "expected_minutes") {
      if (!button("Minutes")) return fail("MINUTES_FILTER_NOT_FOUND");
      button("Minutes").click();
      if (!(await until(() => button("Expected")))) return fail("EXPECTED_MINUTES_NOT_OFFERED");
      if(!button("Expected"))return fail("EXPECTED_CONTROL_NOT_UNIQUE"); button("Expected").click();
      if (!(await until(() => chips().some((c) => /^Expected Minutes:/i.test(c))))) return fail("EXPECTED_MINUTES_NOT_APPLIED");
      if(!(await settle()))return fail("CHART_DID_NOT_SETTLE");
      return { ok: true };
    }
    return fail("UNKNOWN_VIEW");
  }

  async function readProfile(path, player) {
    const fail = (reason) => ({ ok: false, reason });
    const plain = (s) => String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/\s+/g, " ").trim().toLowerCase();
    if(!["https://propsmadness.com","https://www.propsmadness.com"].includes(location.origin))return fail("ORIGIN_NOT_ALLOWED");
    const doc=document;
    const h1 = doc.querySelector("h1");
    if (!h1 || ![plain(player),plain(player)+" props",plain(player)+" player props"].includes(plain(h1.innerText))) return fail("PROFILE_PLAYER_MISMATCH");


    const words = [];
    const walker = doc.createTreeWalker(doc.body, 4);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const par=node.parentElement;
      if(!par||par.closest("[hidden],[aria-hidden=true],script,style,noscript")||!par.getClientRects().length||getComputedStyle(par).visibility==="hidden"||h1.contains(node)||!(h1.compareDocumentPosition(node)&4))continue;
      const t = node.data.replace(/\s+/g, " ").trim();
      if (t) words.push(t);
    }
    // After the name: team · position · next game · status
    const dots = words.map((w, i) => (w === "\u00b7" ? i : -1)).filter((i) => i >= 0).slice(0, 3);
    if (dots.length < 3 || dots[2] > 12) return fail("PROFILE_LAYOUT_CHANGED");
    const game = words.slice(dots[1] + 1, dots[2]).join(" ");
    const status = words[dots[2] + 1] || "";
    if (!/^(?:vs|@)\s+[A-Z]{2,3}\b.*\bET$/.test(game)) return fail("NO_UPCOMING_GAME_LISTED");

    const rest = words.join(" ");
    const mins = rest.match(/expected minutes\s*(\d{1,2})\s*[\u2013-]\s*(\d{1,2})/i);
    const spread = rest.match(/\bspread\s*([+-]?\d+(?:\.\d+)?)\b/i);
    const season = rest.match(/season average is [^.]*(?:\.\d[^.]*)*? across (\d+) games/i);
    return {
      ok: true, game, status, captured_at_utc:new Date().toISOString(), source_ref:location.origin+location.pathname,
      expected_minutes: mins ? [Number(mins[1]), Number(mins[2])] : null,
      spread_abs: spread ? Math.abs(Number(spread[1])) : null,
      season_games: season ? Number(season[1]) : null
    };
  }

function sameProp(a,b){return !!a&&!!b&&a.chart_ok&&b.chart_ok&&norm(a.player)===norm(b.player)&&a.league===b.league&&a.page_player_id===b.page_player_id&&a.stat_type===b.stat_type&&a.chart_line===b.chart_line&&a.raw_line===b.raw_line&&a.observed_platform===b.observed_platform&&a.offer_type===b.offer_type&&a.period===b.period&&a.over_odds===b.over_odds&&a.under_odds===b.under_odds&&JSON.stringify(a.available_directions)===JSON.stringify(b.available_directions);}
function median(values){if(!Array.isArray(values)||!values.length)return null;const sorted=values.slice().sort((a,b)=>a-b),mid=Math.floor(sorted.length/2);return sorted.length%2?sorted[mid]:(sorted[mid-1]+sorted[mid])/2;}
function statusFromText(s){return /^active$/i.test(s||'')?'ACTIVE':/questionable|game.time decision|\bGTD\b|probable/i.test(s||'')?'GTD':/doubtful/i.test(s||'')?'DOUBTFUL':/\bout\b|injured|reserve|inactive|suspended/i.test(s||'')?'OUT':'UNCONFIRMED';}
function gameStatus(text,now=new Date()){
 const m=String(text||'').match(/\b(today|tonight|[A-Z][a-z]{2} \d{1,2})\s+(\d{1,2}):(\d{2})\s+(AM|PM) ET$/i);
 if(!m||Number(m[2])<1||Number(m[2])>12||Number(m[3])>59)return 'UNKNOWN';
 const et={};for(const p of new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(now))et[p.type]=p.value;
 if(!['today','tonight',(et.month+' '+et.day).toLowerCase()].includes(m[1].toLowerCase()))return 'UNKNOWN';
 const start=(Number(m[2])%12+(m[4].toUpperCase()==='PM'?12:0))*60+Number(m[3]);
 return Number(et.hour)*60+Number(et.minute)>=start?'STARTED':'PREGAME';
}
function profileUrl(pb,profilePath){try{
 const base=new URL(pb.source_ref),slug=norm(pb.player).replace(/[.'’]/g,'').replace(/\s+/g,'-');
 const u=new URL(profilePath||('/'+pb.league.toLowerCase()+'/players/'+slug),base.origin);
 return allowed(u.href)&&u.origin===base.origin&&new RegExp('^/'+pb.league.toLowerCase()+'/players/[a-z0-9-]+/?$').test(u.pathname)?u.href:null;
}catch{return null;}}
async function readPublicProfile(pb,path){
 const url=profileUrl(pb,path);if(!url)return {ok:false,reason:'PROFILE_PATH_UNVERIFIED'};
 let tab;
 try{tab=await chrome.tabs.create({url,active:false});if(!tab?.id)return {ok:false,reason:'PROFILE_TAB_UNAVAILABLE'};
  for(let k=0;k<35;k++){const observed=await chrome.tabs.get(tab.id);if(observed.status==='complete'&&safeUrl(observed.url)===safeUrl(url)){await sleep(500);return await runInTab(tab.id,readProfile,[null,pb.player]);}await sleep(200);}
  return {ok:false,reason:'PROFILE_RENDER_TIMEOUT'};
 }catch(e){return {ok:false,reason:'PROFILE_VIEW_UNAVAILABLE'};}
 finally{if(tab?.id)await chrome.tabs.remove(tab.id).catch(()=>{});}
}
function snapshotIdentity(pb){return JSON.stringify([pb.league,pb.page_player_id,norm(pb.player),pb.stat_type,pb.raw_line,pb.observed_platform,pb.offer_type,pb.period,pb.available_directions]);}
async function collectEvidence(tabId,first,item={}){
 const notes=[],snapshotId='capture-'+Date.now()+'-'+(++captureSeq);
 if(!first?.chart_ok)return {chart_ok:false,holdReason:'CHART_NOT_VERIFIED',notes};
 const originTab=await chrome.tabs.get(tabId);
 if(!allowed(originTab.url))return {chart_ok:false,holdReason:'ORIGIN_NOT_ALLOWED',notes};
 const initialBound=first.offer_verified===true&&first.page_player_id&&safeUrl(first.source_ref)===safeUrl(originTab.url);
 if(item.player&&norm(item.player)!==norm(first.player))return {chart_ok:false,holdReason:'PLAYER_IDENTITY_MISMATCH',notes};
 if(item.stat_type&&item.stat_type!==first.stat_type)return {chart_ok:false,holdReason:'MARKET_IDENTITY_MISMATCH',notes};
 if(!initialBound)notes.push(first.offer_reason||'Visible exact offer or player identity unresolved.');
 let season=null,filtered=null,precommitted=false;
 // Do not automatically change chart state when the visible exact offer is unresolved.
 if(initialBound){
  if(first.active_filters.length){filtered=first;notes.push('Existing filters observed; no precommitted baseline. Clear filters and rescan to capture a season cohort.');}
  else{
   const seasonView=await runInTab(tabId,setChartView,['season',{page_player_id:first.page_player_id,page_market_slug:first.page_market_slug}]);
   const seasonData=seasonView.ok?await runDomScan(tabId):null;
   if(seasonData?.ok&&sameProp(first,seasonData.player_breakdown)&&seasonData.player_breakdown.active_filters.length===0)season=seasonData.player_breakdown;
   else notes.push('Season cohort unavailable: '+(seasonView.reason||'chart identity changed'));
   if(season&&first.league==='NBA'){
    const filteredView=await runInTab(tabId,setChartView,['expected_minutes',{page_player_id:first.page_player_id,page_market_slug:first.page_market_slug}]);
    const d=filteredView.ok?await runDomScan(tabId):null;
    if(d?.ok&&sameProp(first,d.player_breakdown)&&d.player_breakdown.active_filters.length===1&&/^Expected Minutes:/i.test(d.player_breakdown.active_filters[0])){filtered=d.player_breakdown;precommitted=true;}
    else notes.push('Expected Minutes filter unverified: '+(filteredView.reason||'chip/identity mismatch'));
   }else if(first.league==='NFL')notes.push('NFL role-specific filter not automated; collect projected routes, targets, carries or attempts with supporting source.');
  }
 }
 const profile=await readPublicProfile(first,item.profile_path);
 if(!profile.ok)notes.push('Profile status unavailable: '+profile.reason);
 if(season&&profile.ok&&Number.isFinite(profile.season_games)&&Math.abs(season.chart_values.length-profile.season_games)>1){notes.push('Season games count disagrees with provider profile; season cohort withheld.');season=null;}
 // Reread selected offer in same tab after profile and chart changes.
 const final=await runDomScan(tabId),pb=final?.player_breakdown;
 const expectedFilters=filtered?.active_filters||season?.active_filters||first.active_filters;
 const bound=!!initialBound&&final?.ok&&sameProp(first,pb)&&pb.offer_verified===true&&safeUrl(pb.source_ref)===safeUrl(first.source_ref)&&JSON.stringify(pb.active_filters)===JSON.stringify(expectedFilters);
 const event=profile.ok?gameStatus(profile.game):'UNKNOWN',injury=profile.ok?statusFromText(profile.status):'UNCONFIRMED';
 const observedInjury=injury==='ACTIVE'&&item.board_injury?item.board_injury:injury;
 if(!bound)notes.push('Final offer/market/identity reread failed; capture cannot qualify.');
 if(event==='UNKNOWN')notes.push('Provider game date/status ambiguous; no official event crosswalk.');
 const seasonIds=new Set((season?.chart_records||[]).map(r=>r.game_id));
 const cohortOK=!!season?.chart_records&&!!filtered?.chart_records&&filtered.chart_records.every(r=>seasonIds.has(r.game_id));
 if(!cohortOK)notes.push('No verified overlapping game-identity cohorts; history counts may be unavailable.');
 const sAvg=season?.chart_values?.length?season.chart_values.reduce((a,v)=>a+v,0)/season.chart_values.length:null, range=profile.ok?profile.expected_minutes:null;
 const expectedRange=Array.isArray(range)&&range.length===2&&range.every(Number.isFinite)&&range[0]>=0&&range[1]>=range[0]&&range[1]<=48?range:null;
 if(first.league==='NBA'&&profile.spread_abs>=9.5)notes.push('Blowout split delta and both group counts require explicit visible evidence; not inferred.');
 return {...first,chart_ok:true,tab_id:tabId,snapshot_id:snapshotId,snapshot_identity:snapshotIdentity(first),source_ref:first.source_ref,captured_at_utc:bound?pb.captured_at_utc:first.captured_at_utc,
  final_active_filters:pb?.active_filters||null,capture_bound:bound, final_refresh_verified:bound&&profile.ok&&event==='PREGAME',offer_verified:first.offer_verified===true,
  season_records:season?.chart_records||null,filtered_records:filtered?.chart_records||null,
  season_median:median(season?.chart_values),filtered_median:median(filtered?.chart_values),
  filter_text:filtered?.active_filters?.join(', ')||null,extra_filter_count:filtered?filtered.active_filters.filter(x=>!/^Expected Minutes:/i.test(x)).length:null,
  filter_precommitted:precommitted,cohort_verified:cohortOK,expected_workload_range:expectedRange,
  expected_workload:first.league==='NBA'&&expectedRange?(expectedRange[0]+expectedRange[1])/2:null,
  season_rate:sAvg!==null&&season?.workload_avg>0?Number((sAvg/season.workload_avg).toFixed(4)):null,
  injury_status:observedInjury,event_status:event,event_started:event==='STARTED',game_text:profile.game||null,profile_source_ref:profile.source_ref||null,profile_capture_at_utc:profile.captured_at_utc||null,game_spread_abs:profile.ok?profile.spread_abs:null,
  official_identity_verified:false,settlement_verified:false,role_confirmed:false,workload_verified:false,source_occurrences:item.source_occurrences||1,notes};
}
function sideNumbers(ev,side){
 const p=E.parseThreshold(ev.raw_line,side), available=ev.available_directions?.includes(side);
 if(!p||!available)return {};
 const all=E.descriptiveCounts(ev.season_records,ev.raw_line,side),filtered=E.descriptiveCounts(ev.filtered_records,ev.raw_line,side);
 const tick=Number.isInteger(p.line)?1:p.line%1===.5?.5:null;
 const st=E.computeStressLine(p.line,side,{tick,operator:p.operator,market_kind:E.marketKind(ev.stat_type)});
 const sample=E.blowoutRequired(ev.league,ev.game_spread_abs)?ev.season_records:ev.filtered_records;
 const stress=st?E.descriptiveCounts(sample,ev.raw_line,side,{line_override:st.stressed_line}):null;
 return {base_counts:all,filtered_counts:filtered,stress_counts:stress,
   hits_with_low_min:all?.wins??null,games_with_low_min:all?.eligible??null,
   hits_without_low_min:filtered?.wins??null,games_without_low_min:filtered?.eligible??null,
   stress_test_hits:stress?.wins??null,stress_test_games:stress?.eligible??null,stress_line:st?.stressed_line??null,stress_tick:tick};
}
function pickSide(ev){const dirs=ev.available_directions||[];return dirs.length===1?dirs[0]:'';}
function describe(ev){const bits=[ev.player+' '+(ev.stat_type||'?')+' '+(ev.raw_line||'UNVERIFIED LINE'), 'Observed: '+(ev.observed_platform||'UNKNOWN')+' | Target: '+$('targetPlatform').value,'Available: '+((ev.available_directions||[]).join('/')||'UNKNOWN'), 'Status: '+(ev.injury_status||'UNCONFIRMED')+' / '+(ev.event_status||'UNKNOWN'),ev.game_text,ev.expected_workload_range?'Expected workload: '+ev.expected_workload_range.join('–'):null,ev.offer_reason,...(ev.notes||[])];return bits.filter(Boolean).join('\n');}
function renderQueue(){
 $('queueSection').hidden=!candidateQueue.length;
 $('queueTitle').textContent='2. Candidate Pool ('+candidateQueue.length+')';
 const box=$('queueList');box.textContent='';
 candidateQueue.forEach(item=>{
  const row=document.createElement('button');row.type='button';row.className='item queue-button tier-'+(item.evalStatus||'QUEUED');
  row.textContent='['+(item.evalStatus||'QUEUED')+'] '+(item.source==='WOW_MODEL'?'WOW · ':'')+item.player+' | '+(item.stat_type||'?')+' | '+(item.raw_line||'UNVERIFIED')+' '+(item.direction||'')+(item.slip_ids?.length?' | '+item.slip_ids.join(','):'')+' | '+(item.observed_platform||'PM pending')+(item.holdReason?' — '+item.holdReason:'');
  row.disabled=busy;row.addEventListener('click',()=>{loadCandidateIntoForm(item.evidence||item);status(item.holdReason||describe(item.evidence||item));});box.appendChild(row);
 });
}
function loadCandidateIntoForm(ev){
 loaded=ev;setField('dLeague',ev.league||$('dLeague').value);setField('fPlayer',ev.player);setField('fStat',ev.stat_type);setField('fLine',ev.raw_line);
 setField('fObserved',ev.observed_platform||'UNKNOWN');setField('fPeriod',ev.period||'UNVERIFIED');setField('fOffer',ev.offer_type||'UNVERIFIED');
 for(const [k,id] of Object.entries({over_odds:'fOverOdds',under_odds:'fUnderOdds',game_spread_abs:'fSpread',season_median:'fSeasonMed',filtered_median:'fFiltMed',expected_workload:'fExpWork',season_rate:'fRate',injury_status:'fInjury'}))setField(id,ev[k]??(id==='fInjury'?'UNCONFIRMED':null));
 for(const id of ['fConsensus','fCounter','fKill','fBlowoutDelta','fBlowoutN','fNonBlowoutN','fOpportunity','fLineup'])setField(id,null);
 $('fMatchup').value='UNVERIFIED';$('fSide').value=pickSide(ev);
 for(const opt of $('fSide').options)if(opt.value)opt.disabled=!(ev.available_directions||[]).includes(opt.value);
 fillSideFields();$('evalOutput').textContent='Research evidence only. Select an observed direction; no certified scoring connection.';
}
function resetForm(){loadCandidateIntoForm({});loaded=null;}
function fillSideFields(){const n=loaded?sideNumbers(loaded,$('fSide').value):{};for(const [k,id] of Object.entries({hits_with_low_min:'fHitsWith',games_with_low_min:'fGamesWith',hits_without_low_min:'fHitsNo',games_without_low_min:'fGamesNo',stress_test_hits:'fStressHits',stress_test_games:'fStressGames'}))setField(id,n[k]);}
$('fSide').addEventListener('change',fillSideFields);
function resultFor(ev,side,pass,extra={}){
 const parsed=E.parseThreshold(ev.raw_line,side);
 return E.evaluateCandidate({...ev,...sideNumbers(ev,side),...extra,exact_line:parsed?.line??null,side,pass_type:pass,target_platform:$('targetPlatform').value,season_efficiency_rate:ev.season_rate,hold_reason:ev.holdReason});
}
function currentCandidateMatches(item,pb){if(!pb?.chart_ok||norm(item.player)!==norm(pb.player)||item.league!==pb.league||item.stat_type!==pb.stat_type)return false;
 if(item.board_line_hint!==undefined&&item.board_line_hint!==null&&String(item.board_line_hint)!==String(pb.raw_line))return false;
 try{const u=new URL(item.url);return !!u.searchParams.get('player')&&u.searchParams.get('player')===pb.page_player_id&&u.searchParams.get('market')===pb.page_market_slug;}catch{return false;}}
function queueFrom(rows,max){
 const map=new Map(),out=[];let duplicates=0;
 rows.forEach((r,index)=>{const url=safeUrl(r.url),item={...r,url};const k=JSON.stringify([r.league,r.event_key||null,norm(r.player),r.stat_type,r.raw_line??r.board_line_hint??null,r.direction??null,r.candidate_id??null,r.observed_platform??null,r.offer_type??null,r.period??null,url,r.source==='EXPLORE_UNPARSED'?index:null]);
 if(map.has(k)){duplicates++;map.get(k).source_occurrences++;return;}item.source_occurrences=1;map.set(k,item);out.push(item);});
 out.sort((a,b)=>Number(!!a.locked_free_preview)-Number(!!b.locked_free_preview));
 out.forEach((r,j)=>{if(j>=max)r.evalStatus='DEFERRED_BATCH_LIMIT';});
 return {items:out,duplicates};
}
const maxQueue=()=>Math.max(1,Math.min(25,Math.trunc(Number($('maxQueue').value)||12)));
function setBusy(value){busy=value;for(const id of ['btnImportWow','btnExportHandoff','btnDiscoverSite','btnSelfGen','btnScanCurrent','btnAutoVerify','btnClearQueue','btnEvaluate','targetPlatform','dLeague','passType','maxQueue','fRetain'])$(id).disabled=value;$('btnStopVerify').disabled=!value;renderQueue();}
async function task(fn){if(busy)return;stopRequested=false;setBusy(true);try{await fn();}catch(err){status('Operation held: '+String(err?.message||err).slice(0,300));}finally{setBusy(false);}}
async function getSiteTab(league){const active=await getActiveTab();if(active?.id&&allowed(active.url))return active;return chrome.tabs.create({url:'https://propsmadness.com/'+league.toLowerCase(),active:true});}
function centralDate(now=new Date()){const p={};for(const x of new Intl.DateTimeFormat('en-US',{timeZone:'America/Chicago',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(now))p[x.type]=x.value;return p.year+p.month+p.day;}
const ESPN_MARKETS={points:'POINTS',rebounds:'REBOUNDS',assists:'ASSISTS',passingYards:'PASSING_YARDS',rushingYards:'RUSHING_YARDS',receivingYards:'RECEIVING_YARDS'};
$('btnImportWow').addEventListener('click',()=>task(async()=>{
 let pkg;try{pkg=JSON.parse($('wowImportJson').value);}catch{throw Error('WOW package is not valid JSON.');}
 const validated=validateWowPackage(pkg),rows=validated.rows,q=queueFrom(rows,maxQueue());wowSlips=validated.slips;candidateQueue=q.items;resetForm();renderQueue();$('dLeague').value=rows[0].league;
 status('Imported '+rows.length+' WOW-scored candidates; '+q.duplicates+' duplicates reconciled. WOW probabilities and receipts remain immutable. Verify on PropsMadness next.');
}));
$('btnExportHandoff').addEventListener('click',async()=>{
 if(!exportAllowed())return;
 const rows=candidateQueue.filter(x=>x.source==='WOW_MODEL').map(x=>({candidate:{candidate_id:x.candidate_id,slip_ids:x.slip_ids||[],player:x.player,league:x.league,market:x.stat_type,exact_line:x.raw_line,direction:x.direction,event_id:x.event_key,...(x.wow||{})},propsmadness:{status:x.pmEvidenceVerdict||'NOT_VERIFIED',observed_platform:x.observed_platform||null,observed_line:x.raw_line_observed||x.evidence?.raw_line||null,offer_type:x.evidence?.offer_type||null,period:x.evidence?.period||null,available_directions:x.evidence?.available_directions||[],evidence:x.evidence?{captured_at_utc:x.evidence.captured_at_utc,source_ref:x.evidence.source_ref,observed_platform:x.evidence.observed_platform,raw_line:x.evidence.raw_line,offer_type:x.evidence.offer_type,period:x.evidence.period,available_directions:x.evidence.available_directions,injury_status:x.evidence.injury_status,event_status:x.evidence.event_status,expected_workload_range:x.evidence.expected_workload_range,season_records:x.evidence.season_records,filtered_records:x.evidence.filtered_records,notes:x.evidence.notes}:null,research_evaluations:x.results||[],hold_reason:x.holdReason||null}}));
 if(!rows.length){status('No imported WOW candidates to export.');return;}
 const slipHandoffs=wowSlips.map(s=>({...s,pm_evidence_status:s.candidate_ids.every(id=>pmEvidenceBacked(candidateQueue.find(x=>x.candidate_id===id)))?'PM_EVIDENCE_BACKED':'PM_EVIDENCE_INCOMPLETE'}));
 const blob=new Blob([JSON.stringify({schema:'wow.pm.evidence-handoff.v1',slips:slipHandoffs,governance:{can_execute:false,authority:'V17_TERMINAL_REDUCER',probability_authority:'WOW_MODEL_ONLY'},created_at_utc:new Date().toISOString(),rows},null,2)],{type:'application/json'}),u=URL.createObjectURL(blob),a=document.createElement('a');a.href=u;a.download='wow_propsmadness_evidence_handoff_'+centralDate()+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);status('Exported '+rows.length+' WOW candidate evidence records. PM evidence does not modify model probabilities.');
});
$('btnDiscoverSite').addEventListener('click',()=>task(async()=>{
 const league=$('dLeague').value,tab=await getSiteTab(league),url='https://propsmadness.com/'+league.toLowerCase()+'/props';status('Reading visible '+league+' Explore rows...');
 await navigateAndWait(tab.id,url);let data=await runDomScan(tab.id),rows=data?.discovered||[];
 if(rows.length<3&&!stopRequested){await navigateAndWait(tab.id,'https://propsmadness.com/'+league.toLowerCase());const second=await runDomScan(tab.id);rows=rows.concat(second?.discovered||[]);}
 wowSlips=[];const q=queueFrom(rows,maxQueue());candidateQueue=q.items;resetForm();renderQueue();status('Visible rows '+rows.length+'; unique '+q.items.length+'; duplicates '+q.duplicates+'; queued '+q.items.filter(x=>x.evalStatus!=='DEFERRED_BATCH_LIMIT').length+'. Remaining rows deferred; full board/pagination coverage not verified.');
}));
$('btnSelfGen').addEventListener('click',()=>task(async()=>{
 const league=$('dLeague').value,day=centralDate(),sport=league==='NBA'?'basketball/nba':'football/nfl';status('Reading public ESPN pregame team leaders for '+day+' CT...');
 const resp=await fetch('https://site.api.espn.com/apis/site/v2/sports/'+sport+'/scoreboard?dates='+day,{credentials:'omit'});if(!resp.ok)throw Error('ESPN HTTP '+resp.status);
 const data=await resp.json(),rows=[];let skipped=0;
 for(const ev of data.events||[]){const start=Date.parse(ev.date||'');if(!Number.isFinite(start)||start<=Date.now()||centralDate(new Date(start))!==day||ev.status?.type?.state!=='pre'||!['STATUS_SCHEDULED','STATUS_PRE_GAME'].includes(ev.status?.type?.name)){skipped++;continue;}
  for(const team of ev.competitions?.[0]?.competitors||[])for(const cat of team.leaders||[])for(const l of (cat.leaders||[]).slice(0,1)){
   const name=l.athlete?.displayName||l.athlete?.fullName;if(!name)continue;
   rows.push({source:'SELF_GEN_ESPN',player:name,team:team.team?.abbreviation||'',league,stat_type:ESPN_MARKETS[cat.name]||null,event_key:'ESPN:'+ev.id,event_start_hint:ev.date,url:null,holdReason:'Unverified target offer; exact player/market resolution required'});
  }
 }
 wowSlips=[];const q=queueFrom(rows,maxQueue());candidateQueue=q.items;resetForm();renderQueue();status('ESPN leads '+rows.length+'; unique '+q.items.length+'; duplicates '+q.duplicates+'; '+skipped+' non-pregame/unknown games skipped. Leads are not offers; remaining rows deferred.');
}));
$('btnScanCurrent').addEventListener('click',()=>task(async()=>{
 const tab=await getActiveTab();if(!tab?.id||!allowed(tab.url))throw Error('Switch to an authorized PropsMadness tab.');
 const data=await runDomScan(tab.id);if(!data?.ok)throw Error(data?.reason||'Page unreadable');
 if(data.player_breakdown?.chart_ok){status('Reading selected player’s visible chart, exact offer and provider profile...');const ev=await collectEvidence(tab.id,data.player_breakdown);loadCandidateIntoForm(ev);status(describe(ev));}
 else {const q=queueFrom(data.discovered||[],maxQueue());candidateQueue=q.items;resetForm();renderQueue();status('Visible rows '+(data.discovered||[]).length+'; unique '+q.items.length+'; duplicate '+q.duplicates+'. No complete-board claim. '+(data.player_breakdown?.chart_reason||''));}
}));
async function appendLog(entries){entries=entries.map(e=>({...e,result:["WATCH_EARLY","WATCH","STRONG"].includes(e.status)?"PENDING_RESEARCH_SETTLEMENT":null,closing_line:null,settlement_verified:false,calibration_eligible:false}));sessionLog.push(...entries);if($('fRetain').checked){const old=await loadPersisted();await chrome.storage.local.set({[LOG_KEY]:old.concat(entries)});sessionLog=sessionLog.filter(x=>!entries.includes(x));}await renderLog();}
async function logHold(item,reason,pass){item.evalStatus='RESEARCH_HOLD_STATUS';item.holdReason=reason;await appendLog([E.evaluateCandidate({...item,pass_type:pass,target_platform:$('targetPlatform').value,hold_reason:reason})]);}
$('btnAutoVerify').addEventListener('click',()=>task(async()=>{
 const pass=$('passType').value,league=$('dLeague').value;let done=0,held=0;const ready=candidateQueue.filter(x=>!x.processed&&x.league===league).slice(0,maxQueue());
 if(!ready.length){status('No '+league+' rows queued.');return;}
 const tab=await getSiteTab(league);
 // Resolve missing links ONLY by exact player and stat on visible PropsMadness board.
 if(ready.some(x=>!x.url&&(x.source==='SELF_GEN_ESPN'||x.source==='WOW_MODEL'))){
  await navigateAndWait(tab.id,'https://propsmadness.com/'+league.toLowerCase()+'/props');const board=(await runDomScan(tab.id))?.discovered||[];
  for(const x of ready){if(x.url||!x.stat_type)continue;let matches=board.filter(r=>r.url&&r.league===x.league&&norm(r.player)===norm(x.player)&&r.stat_type===x.stat_type);
   if(x.source==='WOW_MODEL')matches=matches.filter(r=>String(r.board_line_hint??r.raw_line??'')===String(x.raw_line));
   if(matches.length===1){x.url=safeUrl(matches[0].url);x.profile_path=matches[0].profile_path;x.locked_free_preview=matches[0].locked_free_preview;}
   else if(x.source==='WOW_MODEL'){x.holdReason=matches.length?'AMBIGUOUS_PM_PLAYER_MARKET_LINE':'EXACT_PM_PLAYER_MARKET_LINE_NOT_FOUND';}
  }
 }
 for(const item of ready){
  if(stopRequested)break;status('Verifying '+(done+1)+'/'+ready.length+': '+item.player);
  try{
   if(item.locked_free_preview||!item.url||!item.stat_type){await logHold(item,item.holdReason||(item.locked_free_preview?'FREE_PREVIEW_LOCKED':'EXACT_PLAYER_MARKET_LINK_UNRESOLVED'),pass);held++;continue;}
   await navigateAndWait(tab.id,item.url);
   let pb=null;for(let k=0;k<8&&!stopRequested;k++){const d=await runDomScan(tab.id);if(currentCandidateMatches(item,d?.player_breakdown)){pb=d.player_breakdown;break;}await sleep(300);}
   if(!pb){await logHold(item,item.holdReason||'PLAYER_OR_MARKET_IDENTITY_MISMATCH',pass);if(item.source==='WOW_MODEL')item.pmEvidenceVerdict='UNVERIFIED';held++;continue;}
   const ev=await collectEvidence(tab.id,pb,item);item.evidence=ev;item.observed_platform=ev.observed_platform;item.raw_line_observed=ev.raw_line;item.holdReason=ev.offer_reason||null;
   const dirs=ev.available_directions||[];
   if(item.source==='WOW_MODEL'&&String(ev.raw_line)!==String(item.raw_line)){await logHold(item,'WOW_LINE_PM_LINE_MISMATCH',pass);item.pmEvidenceVerdict='CONFLICT_LINE';held++;continue;}
   if(item.source==='WOW_MODEL'&&!dirs.includes(item.direction)){await logHold(item,'WOW_DIRECTION_NOT_OFFERED_ON_PM',pass);item.pmEvidenceVerdict='CONFLICT_DIRECTION';held++;continue;}
   if(!ev.chart_ok||!dirs.length){await logHold(item,ev.holdReason||ev.offer_reason||'NO_OBSERVED_DIRECTION',pass);item.pmEvidenceVerdict='UNVERIFIED';held++;continue;}
   const sides=item.source==='WOW_MODEL'?[item.direction]:dirs;
   const results=sides.map(side=>resultFor(ev,side,pass,{kill_trigger:'Exact line, role, injury or status change invalidates capture'}));
   if(item.source==='WOW_MODEL'){
    const identityAndSettlement=ev.official_identity_verified===true&&ev.settlement_verified===true&&results.every(r=>r.official_identity_verified===true&&r.settlement_verified===true&&r.event_id===item.official_event_id&&r.player_id===item.official_player_id&&!!item.official_event_id&&!!item.official_player_id);
    item.pmEvidenceVerdict=ev.observed_platform!==$('targetPlatform').value?'PLATFORM_MISMATCH':identityAndSettlement?'EXACT_OFFER_EVIDENCE_CAPTURED':'EXACT_OFFER_CAPTURED_UNRECONCILED';
    if(item.pmEvidenceVerdict==='PLATFORM_MISMATCH'){await logHold(item,'PM_PROVIDER_MISMATCH: observed '+(ev.observed_platform||'UNKNOWN')+', target '+$('targetPlatform').value,pass);held++;continue;}
    for(const r of results){r.pm_research_status=r.status;r.status='RESEARCH_EVIDENCE_ONLY';r.wow_candidate={...item.wow,player:item.player,league:item.league,stat_type:item.stat_type,raw_line:item.raw_line,direction:item.direction,official_event_id:item.official_event_id,official_player_id:item.official_player_id};r.pm_evidence_verdict=item.pmEvidenceVerdict;r.probability_authority='WOW_MODEL_ONLY';r.wow_probability_immutable=true;}
   }
   item.evalStatus=results.map(r=>r.side+':'+(r.pm_research_status||r.status)).join(' / ');item.results=results;
   if(results.every(r=>r.status==='RESEARCH_HOLD_STATUS'))held++;
   await appendLog(results);
  }catch(e){await logHold(item,'CAPTURE_FAILED: '+String(e?.message||e).slice(0,160),pass);held++;}
  finally{done++;item.processed=true;renderQueue();}
 }
 const remaining=candidateQueue.filter(x=>!x.processed);remaining.forEach((x,j)=>x.evalStatus=j<maxQueue()?'QUEUED':'DEFERRED_BATCH_LIMIT');renderQueue();status((stopRequested?'Stopped':'Verification ended')+': '+done+'/'+ready.length+' batch rows processed, '+held+' held, '+remaining.length+' total unprocessed. Click Auto-Verify for the next batch. All directions separately recorded where available. Research only.');
}));
$('btnStopVerify').addEventListener('click',()=>{stopRequested=true;status('Stopping after current read; unprocessed rows retained.');});
$('btnClearQueue').addEventListener('click',()=>{if(!busy){candidateQueue=[];wowSlips=[];renderQueue();resetForm();status('Queue cleared; log preserved.');}});
$('btnCalcStress').addEventListener('click',()=>{
 const p=E.parseThreshold($('fLine').value,$('fSide').value),tick=p?(Number.isInteger(p.line)?1:p.line%1===.5?.5:null):null;
 const s=p&&E.computeStressLine(p.line,$('fSide').value,{tick,operator:p.operator,market_kind:E.marketKind($('fStat').value)});
 $('evalOutput').textContent=s?'Hypothetical adverse threshold: '+s.stressed_line+' (not an offered line).':'Generic stress unavailable for unresolved, inclusive or unsupported market.';
});
$('btnEvaluate').addEventListener('click',()=>task(async()=>{
 const side=$('fSide').value,pass=$('passType').value;
 const manual={player:$('fPlayer').value,stat_type:$('fStat').value,league:$('dLeague').value,raw_line:$('fLine').value,side};
 const ev=loaded;
 if(!ev||!ev.chart_ok||!side||!ev.available_directions?.includes(side)||norm(ev.player)!==norm(manual.player)||ev.stat_type!==manual.stat_type||ev.league!==manual.league||ev.raw_line!==manual.raw_line){
  const r=E.evaluateCandidate({...manual,target_platform:$('targetPlatform').value,pass_type:pass,hold_reason:'FORM_NOT_BOUND_TO_EXACT_CAPTURE'});showResult(r);await appendLog([r]);return;
 }
 const tab=await getActiveTab();let recheck=null,profile=null;
 if(tab?.id===ev.tab_id&&allowed(tab.url)){profile=await readPublicProfile(ev,null);recheck=(await runDomScan(tab.id))?.player_breakdown;}
 const bound=sameProp(ev,recheck)&&safeUrl(ev.source_ref)===safeUrl(recheck?.source_ref)&&recheck?.offer_verified===true&&JSON.stringify(ev.final_active_filters)===JSON.stringify(recheck?.active_filters);
 // Recheck status; allow only the same fresh original cohort. Fresh offer read does not refresh old evidence.
 const age=Date.now()-Date.parse(ev.captured_at_utc),fresh=Number.isFinite(age)&&age>=0&&age<=120000;
 const updated={...ev,capture_bound:bound&&fresh,final_refresh_verified:bound&&fresh&&profile?.ok&&gameStatus(profile.game)==='PREGAME',injury_status:profile?.ok?statusFromText(profile.status):'UNCONFIRMED',event_status:profile?.ok?gameStatus(profile.game):'UNKNOWN'};
 const r=resultFor(updated,side,pass,{manual_override:true,consensus_line:$('fConsensus').value,blowout_minute_delta:$('fBlowoutDelta').value,blowout_group_n:$('fBlowoutN').value,non_blowout_group_n:$('fNonBlowoutN').value,opportunity_notes:$('fOpportunity').value,lineup_notes:$('fLineup').value,counter_case:$('fCounter').value,kill_trigger:$('fKill').value,matchup_vote:$('fMatchup').value});
 showResult(r);await appendLog([r]);
}));
function showResult(r){$('evalOutput').textContent=[r.status+' — RESEARCH ONLY | can_execute=false',r.player+' '+(r.raw_line||'UNVERIFIED')+' '+(r.side||'')+' | '+(r.observed_platform||'UNKNOWN')+' vs target '+(r.target_platform||'UNKNOWN'),'Market: '+r.market_status+' | WOW coverage not queried','Base: '+r.hits_with_low_min+' | Filtered: '+r.hits_without_low_min,'Stress: '+(r.stress_test?.stressed_line??'N/A'),...(r.blockers||[]).map(x=>'HOLD: '+x),...(r.warnings||[]).map(x=>'NOTE: '+x)].join('\n');}
async function loadPersisted(){const data=await chrome.storage.local.get(LOG_KEY);return Array.isArray(data[LOG_KEY])?data[LOG_KEY]:[];}
async function logs(){return (await loadPersisted()).concat(sessionLog);}
async function renderLog(){const entries=await logs();$('settledCounter').textContent='Research only · 100 eligible settlements = review checkpoint (not unlock)';const box=$('logList');box.textContent='';for(const e of entries.slice(-30).reverse()){const div=document.createElement('div');div.className='item';div.textContent=[e.status,e.player,e.side,e.raw_line??e.exact_line,e.stat_type,e.observed_platform||'UNKNOWN PROVIDER'].filter(x=>x!==null&&x!==undefined).join(' | ');box.appendChild(div);}if(!entries.length)box.textContent='No research rows logged.';}
function exportAllowed(){if(!$('fRetain').checked){status('Confirm evidence retention/export rights first. Existing local log is unchanged.');return false;}return true;}
$('btnExportJson').addEventListener('click',async()=>{if(!exportAllowed())return;const blob=new Blob([JSON.stringify({governance:E.GOVERNANCE,entries:await logs(),coverage:{scope:'visible rows only; no complete-board claim',total_unique:candidateQueue.length,processed:candidateQueue.filter(x=>x.processed).length,rows:candidateQueue.map(x=>({source:x.source,player:x.player,league:x.league,stat_type:x.stat_type,board_line_hint:x.board_line_hint??null,raw_line:x.raw_line??null,direction:x.direction??null,wow:x.wow??null,pm_evidence_verdict:x.pmEvidenceVerdict??null,observed_platform:x.observed_platform??null,source_occurrences:x.source_occurrences||1,status:x.evalStatus||'QUEUED',reason:x.holdReason||null}))}},null,2)],{type:'application/json'}),u=URL.createObjectURL(blob),a=document.createElement('a');a.href=u;a.download='wow_propsmadness_research_'+centralDate()+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);});
$('btnCopyMd').addEventListener('click',async()=>{if(!exportAllowed())return;const es=await logs(),clean=x=>String(x??'').replace(/[\r\n|]/g,' ');const rows=es.map(e=>'| '+[e.captured_at_utc,e.league,e.player,e.stat_type,e.raw_line??e.exact_line,e.side,e.observed_platform,e.status,e.hits_with_low_min].map(clean).join(' | ')+' |');await navigator.clipboard.writeText(['| Time | League | Player | Market | Exact threshold | Direction | Observed platform | Research status | Hits |','|---|---|---|---|---|---|---|---|---|',...rows].join('\n'));status('Copied '+es.length+' research rows.');});
$('targetPlatform').addEventListener('change',()=>{resetForm();$('evalOutput').textContent='Target platform changed. Rescan the exact visible selected offer.';});

// Authenticated native Daily transport; WOW chooses candidates, PropsMadness independently verifies supported offers.
function wowCandidateToQueue(c,index){
 const league=String(c.league||'').toUpperCase(),player=String(c.player||'').trim(),market=String(c.stat_type||c.market||'').trim().toUpperCase(),line=String(c.exact_line??c.raw_line??'').trim(),direction=String(c.direction||'').toUpperCase();
 if(!c.candidate_id||!c.receipt_id||!player||!league||!market||!line||!['MORE','LESS'].includes(direction)||c.receipt_verified!==true||c.rank_eligible!==true||c.display_authorized!==true||typeof c.probability!=='number'||!Number.isFinite(c.probability)||!c.model_id)throw Error('WOW candidate '+(index+1)+' failed receipt, identity, direction or probability validation.');
 return {source:'WOW_MODEL',candidate_id:String(c.candidate_id),player,league,stat_type:market,raw_line:line,board_line_hint:line,direction,event_key:c.event_id||null,official_event_id:c.official_event_id||null,official_player_id:c.official_player_id||null,period:c.period||null,offer_type:c.offer_type||null,url:safeUrl(c.propsmadness_url),profile_path:c.profile_path||null,processed:false,pmEvidenceVerdict:'NOT_VERIFIED',evalStatus:'WOW_MODEL_VERIFIED_PM_PENDING',wow:{prediction_id:c.prediction_id||c.receipt_id,score_receipt_id:c.score_receipt_id||c.receipt_id,receipt_id:c.receipt_id,model_id:c.model_id,probability:c.probability,calibrated_lower_bound:c.calibrated_lower_bound??null,calibration_status:c.calibration_status??null,rank_eligible:true,terminal_status:'NATIVE_RECEIPT_VERIFIED',event_id:c.event_id||null,model_timestamp:c.model_timestamp||null,model_artifact_version:c.model_artifact_version||null,feature_snapshot_hash:c.feature_snapshot_hash||null,certification_id:c.certification_id||null},pmUnsupported:!(['NFL','NBA','WNBA','MLB'].includes(league)&&c.propsmadness_required===true)};
}
async function verifyLeagueQueue(league){
 $('dLeague').value=league;
 while(candidateQueue.some(x=>!x.processed&&x.league===league)){
  if(stopRequested)break;
  const before=candidateQueue.filter(x=>!x.processed&&x.league===league).length;
  $('btnAutoVerify').click();
  for(let n=0;n<1800&&busy;n++)await sleep(250);
  if(busy)throw Error('PROPSMADNESS_VERIFICATION_TIMEOUT_'+league);
  const after=candidateQueue.filter(x=>!x.processed&&x.league===league).length;
  if(after>=before)throw Error('PROPSMADNESS_VERIFICATION_NO_PROGRESS_'+league);
 }
}
function pmEvidenceBacked(item,now=Date.now()){
 if(item?.pmEvidenceVerdict!=='EXACT_OFFER_EVIDENCE_CAPTURED'||item.evidence?.capture_bound!==true||item.evidence?.offer_verified!==true||item.evidence?.event_status!=='PREGAME'||item.evidence?.official_identity_verified!==true||item.evidence?.settlement_verified!==true)return false;
 const captured=Date.parse(item.evidence.captured_at_utc);
 if(!Number.isFinite(captured)||captured>now||now-captured>120000)return false;
 if(!item.official_event_id||!item.official_player_id||!Array.isArray(item.results)||!item.results.length)return false;
 return item.results.every(r=>{
  const observed=Date.parse(r.source_capture_at_utc);
  return r.pm_research_status!=='RESEARCH_HOLD_STATUS'&&r.pm_research_status!=='EXCLUDED'&&
   r.official_identity_verified===true&&r.settlement_verified===true&&
   r.event_id===item.official_event_id&&r.player_id===item.official_player_id&&
   r.player===item.player&&r.league===item.league&&r.stat_type===item.stat_type&&
   Number(r.exact_line)===Number(item.raw_line)&&r.side===item.direction&&
   r.period===item.evidence.period&&r.offer_type===item.evidence.offer_type&&
   Number.isFinite(observed)&&observed<=now&&now-observed<=120000;
 });
}
function renderNativeScan(scan){
 const rows=candidateQueue.slice().sort((a,b)=>(b.wow?.probability||0)-(a.wow?.probability||0));
 const slips=Array.isArray(scan.slips)?scan.slips:[];
 const lines=['Native status: '+(scan.native_run_status||scan.run_status),'Model-qualified candidates: '+rows.length,'Verified PM offers: '+rows.filter(x=>pmEvidenceBacked(x)).length,'Exact offers captured but not fully reconciled: '+rows.filter(x=>x.pmEvidenceVerdict==='EXACT_OFFER_CAPTURED_UNRECONCILED').length,'PM holds: '+rows.filter(x=>x.processed&&x.pmEvidenceVerdict!=='EXACT_OFFER_EVIDENCE_CAPTURED').length,'WOW-only sports: '+rows.filter(x=>x.pmUnsupported).length,'Model slip proposals: '+slips.length,'Proposal status: '+(scan.proposal_status||'NOT_REQUESTED'),'','MODEL SLIPS'];
 for(const slip of slips){
  const ids=Array.isArray(slip.candidate_ids)?slip.candidate_ids:[];
  const backed=ids.length>=2&&ids.every(id=>pmEvidenceBacked(candidateQueue.find(x=>x.candidate_id===id)));
  lines.push((slip.rank?'#'+slip.rank+' ':'')+(slip.slip_id||slip.card_id||'MODEL_SLIP')+' · '+(slip.status||'HELD')+' · '+(backed?'PM_EVIDENCE_BACKED':'PM_EVIDENCE_INCOMPLETE'));
  for(const id of ids){const c=candidateQueue.find(x=>x.candidate_id===id);if(c)lines.push('  '+c.league+' · '+c.player+' · '+c.stat_type+' '+c.direction+' '+c.raw_line);}
  if(slip.blockers?.length)lines.push('  blockers: '+slip.blockers.join(', '));
 }
 if(scan.proposal_held?.length)lines.push('','SLIP PROPOSAL HOLDS',...scan.proposal_held.slice(0,20).map(h=>(h.sport||'ALL')+': '+(h.reason||'HELD')));
 if(scan.native_blockers?.length)lines.push('','NATIVE BLOCKERS',...scan.native_blockers);
 if(scan.held?.length)lines.push('','NATIVE HOLDS',...scan.held.slice(0,30).map(h=>(h.sport||'UNKNOWN')+': '+h.reason));
 lines.push('','TOP CANDIDATES');
 for(const x of rows.slice(0,20))lines.push((x.wow?.probability*100).toFixed(1)+'% · '+x.league+' · '+x.player+' · '+x.stat_type+' '+x.direction+' '+x.raw_line+' · '+(x.pmEvidenceVerdict||'PM_PENDING')+(x.holdReason?' · '+x.holdReason:''));
 return lines.join('\\n');
}
$('btnOneClickScan').addEventListener('click',async()=>{
 const out=$('oneClickResults'),st=$('oneClickStatus'),button=$('btnOneClickScan');
 if(button.disabled)return;button.disabled=true;
 st.textContent='Connecting to WOW…';out.textContent='No candidates published.';
 try {
  const session={identity:chrome.identity,store:chrome.storage.session};
  let token=await window.WowOwnerSession.getToken(session);
  const run=()=>window.WowScanClient.run({store:chrome.storage.local,token,progress:status=>{st.textContent='WOW scan: '+String(status||'RUNNING');}});
  let scan;try{scan=await run();}catch(e){if(e?.message!=='WOW_SCAN_HTTP_401')throw e;await session.store.remove(window.WowOwnerSession.KEY);token=await window.WowOwnerSession.getToken(session);scan=await run();}
  if(scan.pending===true){const mins=Math.floor((scan.elapsed_ms||0)/60000),secs=Math.floor(((scan.elapsed_ms||0)%60000)/1000);st.textContent='SCAN STILL RUNNING · '+mins+'m '+secs+'s';out.textContent='The existing WOW scan is still processing. Click Scan All Sports again to resume this same scan; no duplicate scan will be submitted.\\nScan ID: '+scan.scan_id+'\\nNo picks published yet.';return;}
  if(!Array.isArray(scan.candidates))throw Error('NATIVE_CANDIDATE_LIST_MISSING');
  candidateQueue=scan.candidates.map(wowCandidateToQueue).sort((a,b)=>(b.wow.probability||0)-(a.wow.probability||0));
  wowSlips=Array.isArray(scan.slips)?scan.slips:[];
  candidateQueue.filter(x=>x.pmUnsupported).forEach(x=>{x.processed=true;x.pmEvidenceVerdict='WOW_ONLY_PM_UNSUPPORTED';x.evalStatus='WOW_ONLY_PM_UNSUPPORTED';});
  const q=queueFrom(candidateQueue,maxQueue());candidateQueue=q.items;renderQueue();
  st.textContent='WOW completed. Checking exact PropsMadness offers for NFL, NBA, WNBA and MLB…';
  for(const league of ['NFL','NBA','WNBA','MLB'])if(candidateQueue.some(x=>!x.processed&&x.league===league))await verifyLeagueQueue(league);
  out.textContent=renderNativeScan(scan);
  st.textContent='Scan complete. WOW selected candidates; PropsMadness independently checked supported offers. Research only.';
 }catch(e){st.textContent='HOLD — '+String(e?.message||e);out.textContent=renderNativeScan({run_status:'HELD',held:[],native_blockers:[String(e?.message||e)]});}
 finally{button.disabled=false;}
});

renderLog().catch(()=>status('Local log unavailable; capture not persisted.'));
})();
