"""Exact PropLine NBA PRA settlement, default-deny pending #1563.

The pure verifier produces research diagnostics only. Canonical outcome
construction is permitted exclusively behind the code-reviewed final-stat
source permit. No direct NBA.com requests, paid endpoints, or promotion.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
import re

import httpx

RULE = "OFFICIAL_NBA_FULL_GAME_PTS_REB_AST_SUM"
COMPONENTS = ("points", "rebounds", "assists")
NUMERIC = (int, float, Decimal)

def _hold(code):
    return dict(status="HOLD", blocker=code, can_execute=False, probability_publishable=False,
                settlement_authorized=False, certification_granted=False)

def _utc(value):
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return t.astimezone(timezone.utc) if t.tzinfo is not None and t.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None

def _num(value, *, integral=False):
    if type(value) not in NUMERIC:
        return None
    try:
        n=Decimal(str(value))
        return n if n.is_finite() and n>=0 and (not integral or n==n.to_integral_value()) else None
    except (ValueError, ArithmeticError):
        return None

def _line(value):
    # Postgres numeric may be serialized as a decimal string. Provider stats
    # must still be JSON numbers; this exception applies to frozen lines only.
    if isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        try:
            return _num(Decimal(value))
        except ArithmeticError:
            return None
    return _num(value)


def _id(value, pattern):
    return isinstance(value,str) and re.fullmatch(pattern,value) is not None

def preflight(prediction, snapshot, *, observed_at):
    """Validate immutable pregame identity before any upstream access."""
    if not all(isinstance(x,dict) for x in (prediction,snapshot)):
        return _hold("MALFORMED_INPUT")
    p,s=prediction,snapshot
    if not p.get("prediction_id") or not p.get("source_snapshot_id"):
        return _hold("IMMUTABLE_PREDICTION_ID_REQUIRED")
    if p.get("evidence_source_kind")!="IMMUTABLE_PREGAME_SETTLED":
        return _hold("IMMUTABLE_FORWARD_MARKER_REQUIRED")
    shared=("source_snapshot_id","event_id","sport","stat_type","player")
    if any(not p.get(k) or p.get(k)!=s.get(k) for k in shared):
        return _hold("PREDICTION_SNAPSHOT_IDENTITY_CONFLICT")
    if p.get("sport")!="NBA" or p.get("stat_type")!="PRA" or p.get("direction") not in ("MORE","LESS"):
        return _hold("UNSUPPORTED_EXACT_ROUTE")
    line=_line(p.get("line"))
    if line is None or line!=_line(s.get("line")):
        return _hold("EXACT_LINE_CONFLICT")
    capture,model,lock,start,ss_start,observed=map(_utc,(s.get("captured_at"),p.get("model_timestamp"),
        p.get("locked_at"),p.get("event_start_time"),s.get("event_start_time"),observed_at))
    if None in (capture,model,lock,start,ss_start,observed) or start!=ss_start or not capture<=model<=lock<start<observed:
        return _hold("PREGAME_OR_OBSERVATION_CHRONOLOGY_INVALID")
    if s.get("hydration_status")!="PASS" or s.get("blockers")!=[] or s.get("can_execute") is not False:
        return _hold("SNAPSHOT_NOT_CLEARED")
    role=s.get("role_status"); ledger=s.get("opportunity_ledger")
    if not isinstance(role,dict) or not isinstance(ledger,dict):
        return _hold("FROZEN_ROLE_OR_OFFER_REQUIRED")
    availability=role.get("availability"); offer=ledger.get("quoted_offer")
    if not isinstance(availability,dict) or not isinstance(offer,dict):
        return _hold("FROZEN_ROLE_OR_OFFER_REQUIRED")
    official,player,provider,team,opp=(role.get(k) for k in ("official_game_id","player_id","propline_event_id","team","opponent"))
    if not (_id(official,r"[0-9]{10}") and _id(player,r"[1-9][0-9]{0,9}")
            and _id(provider,r"[A-Za-z0-9_-]{1,32}") and _id(team,r"[A-Z]{2,4}")
            and _id(opp,r"[A-Z]{2,4}") and team!=opp and p["event_id"]=="NBA:"+official):
        return _hold("FROZEN_PROVIDER_CROSSWALK_INVALID")
    if (availability.get("basis")!="CONFIRMED_STARTER" or availability.get("source")!="PROPLINE_NBA_LINEUPS_V1"
        or availability.get("fresh") is not True or availability.get("athlete_id")!=player
        or availability.get("event_id")!=official or availability.get("team")!=team):
        return _hold("FROZEN_AVAILABILITY_NOT_CONFIRMED")
    if (offer.get("provider")!="PROPLINE" or offer.get("propline_event_id")!=provider
        or offer.get("market_key")!="player_points_rebounds_assists" or _line(offer.get("line"))!=line
        or offer.get("settlement")!=RULE or offer.get("push_rule")!="EXACT_LINE_PUSH"):
        return _hold("FROZEN_OFFER_CONTRACT_CONFLICT")
    availability_time, quote_time = _utc(availability.get("captured_at")), _utc(offer.get("market_last_update"))
    if (availability_time is None or quote_time is None or availability_time > capture or quote_time > capture
        or _utc(role.get("official_game_start_utc")) != start or not offer.get("book")):
        return _hold("FROZEN_SOURCE_CHRONOLOGY_INVALID")
    for side in ("over", "under"):
        quote = offer.get(side)
        if not isinstance(quote, dict) or quote.get("player_id") != "nba:" + player:
            return _hold("FROZEN_TWO_SIDED_QUOTE_IDENTITY_CONFLICT")
        price = quote.get("price_american")
        if type(price) not in (int, float) or not (-100000 <= price <= -100 or 100 <= price <= 100000):
            return _hold("FROZEN_TWO_SIDED_QUOTE_PRICE_INVALID")
    return dict(status="IDENTITY_VERIFIED", provider_event_id=provider,
                player_id=player, team=team, start=start, line=line, observed=observed)


def evaluate(prediction, snapshot, payload, *, observed_at):
    """Return an isolated diagnostic grade, never a trusted settlement row."""
    identity = preflight(prediction, snapshot, observed_at=observed_at)
    if identity["status"] != "IDENTITY_VERIFIED":
        return identity
    if not isinstance(payload, dict):
        return _hold("MALFORMED_INPUT")
    p, d = prediction, payload
    provider, player, team, start, line, observed = (identity[k] for k in
        ("provider_event_id", "player_id", "team", "start", "line", "observed"))
    if d.get("id")!=provider or d.get("sport_key")!="basketball_nba" or _utc(d.get("commence_time"))!=start:
        return _hold("FINAL_EVENT_IDENTITY_CONFLICT")
    if d.get("status")!="final":
        return _hold("FINAL_STATUS_REQUIRED")
    rows=d.get("stats")
    if not isinstance(rows,list) or not all(isinstance(row,dict) for row in rows):
        return _hold("FINAL_STATS_SHAPE_INVALID")
    wanted=(*COMPONENTS,"minutes","points_rebounds_assists")
    values={}
    for row in rows:
        if row.get("player_id")!="nba:"+player or row.get("stat_type") not in wanted:
            continue
        k=row["stat_type"]
        if row.get("team_abbr")!=team or k in values:
            return _hold("FINAL_PLAYER_TEAM_OR_DUPLICATE_CONFLICT")
        number=_num(row.get("stat_value"),integral=k!="minutes")
        if number is None:
            return _hold("FINAL_STAT_INVALID")
        values[k]=number
    if any(k not in values for k in (*COMPONENTS,"minutes")):
        return _hold("FINAL_EXACT_COMPONENTS_REQUIRED")
    if values["minutes"]<=0:
        return _hold("PARTICIPATION_UNVERIFIED_NO_VOID_INFERENCE")
    result=sum(values[k] for k in COMPONENTS)
    if "points_rebounds_assists" in values and values["points_rebounds_assists"]!=result:
        return _hold("FINAL_COMPOSITE_CONFLICT")
    margin=(result-line) if p["direction"]=="MORE" else (line-result)
    try:
        canonical=json.dumps(d,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
    except (ValueError, TypeError, UnicodeError):
        return _hold("FINAL_PAYLOAD_HASH_INVALID")
    return dict(status="RESEARCH_RESULT", grade="WIN" if margin>0 else "LOSS" if margin<0 else "PUSH",
        actual_stat=int(result), signed_margin=str(margin), prediction_id=p["prediction_id"],
        source_snapshot_id=p["source_snapshot_id"], provider_event_id=provider,
        source="PROPLINE_DOCUMENTED_OFFICIAL_BOXSCORE_DERIVED_RESEARCH",
        observed_at=observed.isoformat(), payload_sha256=sha256(canonical).hexdigest(),
        can_execute=False, probability_publishable=False, settlement_authorized=False,
        certification_granted=False)


# No permit is granted by this draft. An exact reviewed #1563 acceptance
# covering this endpoint, automated access, outcome retention and derived
# models must be recorded by a later protected source change.
@dataclass(frozen=True)
class FinalStatsPermit:
    owner_receipt: str
    sirt_receipt: str
    decided_at: datetime
    automated_fetch: bool
    retention: bool
    derived_modeling: bool
    republication: bool


_REVIEWED_FINAL_STATS_PERMIT: FinalStatsPermit | None = None
SOURCE = "PROPLINE_NBA_FINAL_PLAYER_STATS"
BLOCKER = "PROPLINE_FINAL_STATS_SOURCE_UNAPPROVED"
KEY_ENV = "PROPLINE_API_KEY"
BASE = "https://api.prop-line.com/v1/sports/basketball_nba/events/"
MAX_EVENTS_PER_BATCH = 2


def ready(now=None):
    now = now or datetime.now(timezone.utc)
    p = _REVIEWED_FINAL_STATS_PERMIT
    return (isinstance(p, FinalStatsPermit) and isinstance(now, datetime)
            and now.utcoffset() is not None and isinstance(p.decided_at, datetime)
            and p.decided_at.utcoffset() is not None and p.decided_at <= now
            and isinstance(p.owner_receipt, str) and bool(p.owner_receipt.strip())
            and isinstance(p.sirt_receipt, str) and bool(p.sirt_receipt.strip())
            and p.automated_fetch is True and p.retention is True
            and p.derived_modeling is True and p.republication is False)


def source_url(snapshot):
    role = snapshot.get("role_status") if isinstance(snapshot, dict) else None
    event = role.get("propline_event_id") if isinstance(role, dict) else None
    if not _id(event, r"[A-Za-z0-9_-]{1,32}"):
        return None
    return BASE + event + "/stats"


def outcome_allowed(snapshot, outcome):
    url = source_url(snapshot)
    return (ready() and url is not None and outcome.get("settlement_source") == url
            and snapshot.get("sport") == "NBA" and snapshot.get("stat_type") == "PRA"
            and outcome.get("void") is False
            and _num(outcome.get("actual_stat"), integral=True) is not None)


class Batch:
    """Cache one response per event and bound the number of calls. No retries."""
    def __init__(self, *, http_get=httpx.get):
        self.http_get = http_get
        self.cache = {}
        self.blocked = False

    def grade(self, prediction, snapshot, *, now, settlement_result):
        if not ready():
            return _hold(BLOCKER)
        identity = preflight(prediction, snapshot, observed_at=now.isoformat())
        if identity["status"] != "IDENTITY_VERIFIED":
            return identity
        url = source_url(snapshot)
        if not url:
            return _hold("FROZEN_PROVIDER_CROSSWALK_INVALID")
        if url not in self.cache:
            if self.blocked or len(self.cache) >= MAX_EVENTS_PER_BATCH:
                return _hold("PROPLINE_FINAL_STATS_BATCH_BUDGET")
            key = str(os.environ.get(KEY_ENV) or "").strip()
            if not key:
                return _hold("PROPLINE_KEY_MISSING")
            try:
                response = self.http_get(url, headers={"X-API-Key": key, "Accept": "application/json"},
                                         timeout=10, follow_redirects=False)
                status = response.status_code
                if status != 200:
                    self.cache[url] = None
                    if status in (401, 403, 429):
                        self.blocked = True
                    return _hold("PROPLINE_FINAL_STATS_HTTP_NOT_OK")
                self.cache[url] = response.json()
            except Exception:
                # Do not serialize requests, exception messages or credentials.
                self.cache[url] = None
                return _hold("PROPLINE_FINAL_STATS_UNAVAILABLE")
        payload = self.cache[url]
        if payload is None:
            return _hold("PROPLINE_FINAL_STATS_UNAVAILABLE")
        result = evaluate(prediction, snapshot, payload, observed_at=now.isoformat())
        if result["status"] != "RESEARCH_RESULT":
            return result
        if not ready():
            return _hold(BLOCKER)
        outcome = settlement_result(prediction=prediction, actual_stat=float(result["actual_stat"]),
                                    source=url, now=now)
        if not outcome_allowed(snapshot, outcome):
            return _hold(BLOCKER)
        return dict(status="SETTLED", outcome=outcome, can_execute=False,
                    settlement_components_verified=True, payload_sha256=result["payload_sha256"])
