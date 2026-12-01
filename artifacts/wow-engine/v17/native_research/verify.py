"""Freshness and cross-source verification. Unverified or conflicting evidence fails closed."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Sequence

from .extract import ResultRow, team_key

# A past-dated match older than this with no recorded result makes a source stale.
RESULT_GRACE = timedelta(days=2)
# Longest normal gap between league rounds (international breaks included).
MAX_ROUND_GAP = timedelta(days=16)
MIN_OVERLAP = 10


def results_freshness(rows: Sequence[ResultRow], now: datetime) -> dict[str, Any]:
    today = now.date()
    scored = [r for r in rows if r.scored]
    unscored_past = [r for r in rows if not r.scored and r.day < today - RESULT_GRACE]
    latest = max((r.day for r in scored), default=None)
    if not rows:
        status = "UNKNOWN"
    elif unscored_past:
        status = "STALE"
    elif latest is None or latest < today - MAX_ROUND_GAP:
        status = "STALE"
    else:
        status = "FRESH"
    return {"status": status, "rows": len(rows), "scored": len(scored),
            "unscored_past_dated": len(unscored_past),
            "latest_result_date": latest.isoformat() if latest else None,
            "as_of_date": today.isoformat()}


_SEASON_RANGE = re.compile(r"(?<!\d)(\d{4})\s*[-\u2013\u2014_/]\s*(\d{2,4})(?!\d)")
_SINGLE_YEAR = re.compile(r"(?<!\d)(\d{4})(?!\d)")


def season_evidence(text: str, season: str | None) -> dict[str, Any]:
    """Whether a feed document is about the season we must hydrate.

    A source whose documentation names only a previous *span* season (2025-26) is
    not current-season evidence and is rejected before any rights assessment or
    hydration. A document that states no season stays unverified (the existing
    ceiling); it is never assumed current. Single-year seasons (NFL ``2026``) are
    only ever recognised as current: a bare four-digit year cannot prove a season
    and a copyright year must never cause a false rejection.
    """
    raw = str(season or "").strip()
    head = raw[:4]
    if not head.isdigit():
        return {"status": "SEASON_UNSTATED", "required": None, "observed": []}
    body = text or ""
    if re.fullmatch(r"\d{4}", raw):
        required = head
        observed = sorted({m.group(1) for m in _SINGLE_YEAR.finditer(body)})
        status = "CURRENT_SEASON_NAMED" if required in observed else "SEASON_UNSTATED"
        return {"status": status, "required": required, "observed": observed}
    required = f"{head}-{str(int(head) + 1)[-2:]}"
    observed = sorted({f"{start}-{end[-2:]}" for start, end in _SEASON_RANGE.findall(body)})
    prior = {token for token in observed if token.split("-")[0] < head}
    if required in observed:
        status = "CURRENT_SEASON_NAMED"
    elif observed and prior == set(observed):
        status = "PRIOR_SEASON_ONLY"
    elif observed:
        status = "OTHER_SEASON_ONLY"
    else:
        status = "SEASON_UNSTATED"
    return {"status": status, "required": required, "observed": observed}


def _similar(a: str, b: str) -> float:
    ta, tb = set(team_key(a).split()), set(team_key(b).split())
    if not ta or not tb:
        return 0.0
    if team_key(a) == team_key(b):
        return 1.0
    # Prefix-aware token overlap ("wolverhampton" ~ "wolverhampton wanderers").
    hits = sum(1 for x in ta if any(y.startswith(x) or x.startswith(y) for y in tb))
    return hits / max(len(ta), len(tb))


def cross_check(candidate: Sequence[ResultRow], reference: Sequence[ResultRow],
                *, min_overlap: int = MIN_OVERLAP) -> dict[str, Any]:
    """Compare scores on matches both sources record. Any confident disagreement is a conflict."""
    by_day: dict[date, list[ResultRow]] = {}
    for row in reference:
        if row.scored:
            by_day.setdefault(row.day, []).append(row)
    overlap = 0
    conflicts = []
    for row in candidate:
        if not row.scored:
            continue
        options = []
        for ref in by_day.get(row.day, []):
            score = min(_similar(row.home, ref.home), _similar(row.away, ref.away))
            if score >= 0.5:
                options.append((score, ref))
        if len(options) != 1:
            continue  # unmatched or ambiguous pairing: not evidence either way
        ref = options[0][1]
        overlap += 1
        if (row.home_goals, row.away_goals) != (ref.home_goals, ref.away_goals):
            conflicts.append({"date": row.day.isoformat(), "candidate": [row.home, row.away, row.home_goals,
                              row.away_goals], "reference": [ref.home, ref.away, ref.home_goals, ref.away_goals]})
    if conflicts:
        status = "CONFLICT"
    elif overlap < min_overlap:
        status = "INSUFFICIENT_OVERLAP"
    else:
        status = "CONSISTENT"
    return {"status": status, "overlap": overlap, "conflicts": conflicts[:20], "conflict_count": len(conflicts)}
