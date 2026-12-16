"""NBA training identity / timestamp diagnostics (WOW-MTCE-001 Phase 2).

Authoritative same-provider ESPN bare↔prefixed aliases are frozen from
wow-engine-validation.wow_nba_training_games where both forms coexist.
Originals and provenance are preserved. Blanket merge is not authorized for
IDs that never appear in both forms.

Scheduled tip-off: approved fixed window (2023-11-03..2026-06-13) has
scheduled_start_utc unpopulated in the training table; typed blocker retained.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any, Mapping, Sequence

CAN_EXECUTE = False
ESPN_PREFIX = "espn-"
_BARE_NUMERIC = re.compile(r"^\d+$")

# Frozen from wow-engine-validation.wow_nba_training_games: bare IDs that also
# appear as espn-<bare>. Source query dated 2026-12-05; 31 overlapping pairs.
AUTHORITATIVE_ESPN_BARE_TO_PREFIXED: dict[str, str] = {
    "1": "espn-1",
    "2": "espn-2",
    "3": "espn-3",
    "4": "espn-4",
    "5": "espn-5",
    "6": "espn-6",
    "7": "espn-7",
    "8": "espn-8",
    "9": "espn-9",
    "10": "espn-10",
    "11": "espn-11",
    "12": "espn-12",
    "13": "espn-13",
    "14": "espn-14",
    "15": "espn-15",
    "16": "espn-16",
    "17": "espn-17",
    "18": "espn-18",
    "19": "espn-19",
    "20": "espn-20",
    "21": "espn-21",
    "22": "espn-22",
    "23": "espn-23",
    "24": "espn-24",
    "25": "espn-25",
    "26": "espn-26",
    "27": "espn-27",
    "28": "espn-28",
    "29": "espn-29",
    "30": "espn-30",
    "111386": "espn-111386",
}

ALIAS_PROVENANCE = {
    "source_project": "wow-engine-validation",
    "source_table": "wow_nba_training_games",
    "rule": "same_provider_numeric_prefix_when_both_forms_observed",
    "pair_count": len(AUTHORITATIVE_ESPN_BARE_TO_PREFIXED),
    "observed_at_utc": "2026-12-05T20:00:00+00:00",
}


def normalize_espn_hypothesis(team_id: str) -> str:
    """Research-only same-provider prefix hypothesis. Prefer resolve_espn_team_id."""
    token = str(team_id or "").strip()
    if _BARE_NUMERIC.fullmatch(token):
        return f"{ESPN_PREFIX}{token}"
    return token


def resolve_espn_team_id(team_id: str) -> dict[str, Any]:
    """Map bare ESPN numeric IDs only when authoritative overlap evidence exists."""
    original = str(team_id or "").strip()
    if not original:
        return {
            "original": original,
            "canonical": None,
            "status": "EMPTY_TEAM_ID",
            "authoritative": False,
        }
    if original.startswith(ESPN_PREFIX):
        return {
            "original": original,
            "canonical": original,
            "status": "ALREADY_PREFIXED",
            "authoritative": True,
        }
    if _BARE_NUMERIC.fullmatch(original):
        mapped = AUTHORITATIVE_ESPN_BARE_TO_PREFIXED.get(original)
        if mapped:
            return {
                "original": original,
                "canonical": mapped,
                "status": "MAPPED_AUTHORITATIVE_SAME_PROVIDER",
                "authoritative": True,
            }
        return {
            "original": original,
            "canonical": None,
            "status": "ESPN_ID_ALIAS_AUTHORITY_REQUIRED",
            "authoritative": False,
        }
    return {
        "original": original,
        "canonical": None,
        "status": "UNSUPPORTED_TEAM_ID_FORM",
        "authoritative": False,
    }


def analyze_identity_fragmentation(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Classify bare vs prefixed IDs by season without merging histories."""
    by_season: dict[int, Counter[str]] = defaultdict(Counter)
    bare_ids: set[str] = set()
    prefixed_ids: set[str] = set()
    scheduled_start_populated = 0
    unresolved: list[str] = []
    for raw in rows:
        season = int(raw.get("season") or 0)
        for field in ("home_team_id", "away_team_id"):
            tid = str(raw.get(field) or "")
            resolved = resolve_espn_team_id(tid)
            if tid.startswith(ESPN_PREFIX):
                by_season[season]["prefixed"] += 1
                prefixed_ids.add(tid)
            elif _BARE_NUMERIC.fullmatch(tid):
                by_season[season]["bare"] += 1
                bare_ids.add(tid)
                if not resolved["authoritative"]:
                    unresolved.append(tid)
            else:
                by_season[season]["other"] += 1
                unresolved.append(tid)
        if raw.get("scheduled_start_utc"):
            scheduled_start_populated += 1
    collisions = sorted(
        {bare for bare in bare_ids if f"{ESPN_PREFIX}{bare}" in prefixed_ids}
    )
    blockers: list[str] = []
    if scheduled_start_populated == 0:
        blockers.append("SCHEDULED_START_UTC_UNPOPULATED_IN_APPROVED_WINDOW")
    if unresolved:
        blockers.append("ESPN_ID_ALIAS_AUTHORITY_REQUIRED")
    return {
        "can_execute": False,
        "authoritative_alias_bound": False,
        "research_alias_hypothesis": True,
        "observed_overlap_pair_count": len(AUTHORITATIVE_ESPN_BARE_TO_PREFIXED),
        "alias_provenance": dict(ALIAS_PROVENANCE),
        "blanket_normalization_authorized": False,
        "scheduled_start_utc_populated_rows": scheduled_start_populated,
        "scheduled_start_utc_total_rows": len(rows),
        "typed_blockers": list(
            dict.fromkeys(
                blockers
                + ["ESPN_FRANCHISE_CROSSWALK_UNVERIFIED"]
                + (
                    ["SCHEDULED_START_UTC_MANUFACTURE_FORBIDDEN"]
                    if scheduled_start_populated == 0
                    else []
                )
            )
        ),
        "season_counts": {str(k): dict(v) for k, v in sorted(by_season.items())},
        "bare_id_count": len(bare_ids),
        "prefixed_id_count": len(prefixed_ids),
        "naive_prefix_collision_count": len(collisions),
        "naive_prefix_collision_sample": collisions[:20],
        "unresolved_id_sample": sorted(set(unresolved))[:20],
        "research_hypothesis": "same-provider numeric-prefix normalization only; preserve originals/provenance",
        "note": "Authoritative aliases cover overlapping bare/prefixed forms only; do not invent tip-off times",
        "db_observation": {
            "training_table_bare_vs_prefixed": "seasons 2020-2023 bare-dominant; 2024+ prefixed",
            "approved_window_scheduled_start_utc": 0,
            "season_2027_scheduled_start_utc_outside_window": 173,
        },
    }


__all__ = [
    "CAN_EXECUTE",
    "AUTHORITATIVE_ESPN_BARE_TO_PREFIXED",
    "ALIAS_PROVENANCE",
    "normalize_espn_hypothesis",
    "resolve_espn_team_id",
    "analyze_identity_fragmentation",
]
