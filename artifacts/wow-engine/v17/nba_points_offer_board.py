"""Store every two-sided NBA POINTS offer from the odds response already fetched (#1988).

The POINTS intake reads offers for all listed players, then freezes one snapshot per game,
because a snapshot also needs a separate player game-log request. This writes one insert-only
row per game and odds response with all of those offers. It makes no provider call, changes no
snapshot, score or publication rule, and never raises into the intake.

An offer whose player is not one exact starter in the lineup response keeps its typed reason
and no NBA id. A quote that conflicts with another from the same book, or is too old when the
row is frozen, is listed in ``excluded`` with its reason and has no price. Nothing drops out
silently. ``lineup_status`` is the provider's own word: only ``confirmed`` is confirmed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from typing import Any, Callable, Iterable, Mapping

CAN_EXECUTE = False
TABLE = "wow_v17_nba_points_offer_boards"
EVIDENCE_VERSION = "NBA_POINTS_OFFER_BOARD_V1"
SOURCE = "PROPLINE_NBA_EVENT_ODDS_V1"
# Hourly passes read odds up to 18 hours ahead. Only offers near tip are worth the storage.
NEAR_TIP = timedelta(minutes=60)
MATCHED = "MATCHED_STARTER"
AMBIGUOUS, STALE = "QUOTE_AMBIGUOUS", "QUOTE_STALE_AT_CAPTURE"
MAX_QUOTE_AGE = timedelta(minutes=10)  # at freeze time, as the #3430 protocol requires
# A second fetch of the same bytes is one observation, so its clocks stay out of the key.
_NOT_IN_KEY = ("official_tip_receipt", "odds_fetched_at", "lineup_fetched_at")
_READBACK = ("event_id", "propline_event_id", "odds_sha256", "lineup_sha256", "offers", "offer_count", "excluded",
             "matched_player_count", "evidence_version", "can_execute")

Resolve = Callable[[Mapping[str, Any]], tuple[Mapping[str, Any], Mapping[str, Any], str]]


def _utc(value: Any) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("TIMESTAMP_NOT_TZ_AWARE")
    return parsed.astimezone(timezone.utc)


def _provider_id(offer: Mapping[str, Any]) -> str | None:
    ids = {str(offer[side].get("player_id") or "").strip()[:48] for side in ("over", "under")} - {""}
    return ids.pop() if len(ids) == 1 else None


def _offer(offer: Mapping[str, Any], resolve: Resolve) -> dict[str, Any]:
    out = {"book": offer["book"], "player": offer["player"], "line": float(offer["line"]),
           "over_price": offer["over"]["price"], "under_price": offer["under"]["price"],
           "market_last_update": offer["market_last_update"],
           # The provider's own id, unverified: it lets a name-spelling hold be resolved later.
           "provider_player_id": _provider_id(offer),
           "identity": MATCHED, "nba_person_id": None, "team": None, "lineup_status": None}
    try:
        team, player, person_id = resolve(offer)
    except Exception as hold:  # the intake's typed identity hold; anything else is an error
        code = getattr(hold, "code", None)
        if not isinstance(code, str):
            raise
        return {**out, "identity": code}
    return {**out, "nba_person_id": person_id, "team": str(team.get("team_abbr") or "").strip().upper(),
            "lineup_status": str(player.get("status") or "")}


def board_row(*, game: Mapping[str, Any], offers: Iterable[Mapping[str, Any]], resolve: Resolve,
              odds_receipt: Mapping[str, Any], lineup_receipt: Mapping[str, Any], frozen_at: datetime,
              ambiguous: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """Build the row. ``game`` is the intake's game, already matched to the official schedule."""
    excluded = [{"book": a["book"], "player": a["player"], "line": float(a["line"]), "reason": AMBIGUOUS} for a in ambiguous]
    stored = []
    for offer in offers:
        if _utc(frozen_at) - _utc(offer["market_last_update"]) > MAX_QUOTE_AGE:
            excluded.append({"book": offer["book"], "player": offer["player"], "line": float(offer["line"]), "reason": STALE})
        else:
            stored.append(_offer(offer, resolve))
    row = {
        "event_id": f"NBA:{game['source_game_id']}", "propline_event_id": str(game["event_id"]),
        "official_tip": _utc(game["official_start_time_utc"]).isoformat(),
        "official_tip_receipt": dict(game["official_schedule_receipt"]),
        "source": SOURCE, "odds_sha256": odds_receipt["sha256"], "odds_bytes": odds_receipt["bytes"],
        "odds_fetched_at": _utc(odds_receipt["fetched_at"]).isoformat(),
        "lineup_sha256": lineup_receipt["sha256"], "lineup_fetched_at": _utc(lineup_receipt["fetched_at"]).isoformat(),
        "offers": stored, "offer_count": len(stored), "excluded": excluded,
        "matched_player_count": len({o["nba_person_id"] for o in stored} - {None}),
        "evidence_version": EVIDENCE_VERSION, "can_execute": False,
    }
    key = {name: value for name, value in row.items() if name not in _NOT_IN_KEY}
    row["board_sha256"] = sha256(json.dumps(key, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    row["frozen_at"] = _utc(frozen_at).isoformat()
    return row


def record_board(db: Any, *, game: Mapping[str, Any], offers: Iterable[Mapping[str, Any]], resolve: Resolve,
                 odds_receipt: Mapping[str, Any], lineup_receipt: Mapping[str, Any], now: datetime,
                 ambiguous: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """Store one board and read it back. Returns a short receipt; never raises."""
    event_id = f"NBA:{game.get('source_game_id')}"
    try:
        tip = _utc(game["official_start_time_utc"])
        if now >= tip:
            return {"event_id": event_id, "stored": "AFTER_TIP_NOT_STORED"}
        if tip - now > NEAR_TIP:
            return {"event_id": event_id, "stored": "NOT_NEAR_TIP"}
        row = board_row(game=game, offers=offers, resolve=resolve, odds_receipt=odds_receipt,
                        lineup_receipt=lineup_receipt, frozen_at=now, ambiguous=ambiguous)
        db.table(TABLE).upsert(row, on_conflict="board_sha256", ignore_duplicates=True).execute()
        back = db.table(TABLE).select("*").eq("board_sha256", row["board_sha256"]).limit(1).execute()
        stored = (getattr(back, "data", None) or [{}])[0]
        same = all(stored.get(name) == row[name] for name in _READBACK)
        return {"event_id": event_id, "stored": "READBACK_VERIFIED" if same else "READBACK_MISMATCH",
                "offers": row["offer_count"], "matched_players": row["matched_player_count"],
                "excluded": len(row["excluded"]),
                "board": row["board_sha256"][:12]}
    except Exception as exc:  # evidence only: the offer capture continues unchanged
        return {"event_id": event_id, "stored": f"FAILED_{type(exc).__name__}"[:64]}


__all__ = ["CAN_EXECUTE", "EVIDENCE_VERSION", "MATCHED", "TABLE", "board_row", "record_board"]
