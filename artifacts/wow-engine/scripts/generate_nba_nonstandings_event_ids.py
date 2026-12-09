"""Generate the hash-pinned NBA non-standings ESPN event-id manifest (#1950).

Class C fit-corpus evidence. Research/build input only: no database write,
artifact, registry change, promotion or publication. can_execute=False.

Inputs: SportsDataverse/ESPN NBA schedule release files, one per season
(season = ending year, so 2026 = 2025-26):
https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_schedules/nba_schedule_<season>.csv

An event is NON-STANDINGS when it is completed and
    season_type != 2  or  type_abbreviation != "STD"
which covers postseason (3), play-in (5, abbreviated STD), All-Star (2, ALLSTAR)
and the NBA Cup Championship (2, CC). Stored training rows carry no season_type,
so the trainer excludes these ids instead (bare ESPN ids; an "espn-" prefix is
stripped before matching).

Only complete seasons are accepted: each season must hold exactly
STANDINGS_GAMES_PER_SEASON completed STD regular-season games, otherwise the
generator fails closed. Output JSON is deterministic, so the pinned sha256 in
nba_fit_corpus_window.py can be re-derived from the same source files.

Usage (stdlib only; run with -I when reading downloaded files):
  python -I scripts/generate_nba_nonstandings_event_ids.py \
      --data-dir DIR --seasons 2024 2025 2026 --out data/nba_nonstandings_event_ids_2024_2026.json
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

can_execute = False
SCHEMA = "WOW_NBA_NONSTANDINGS_EVENT_IDS_V1"
SOURCE_URL = (
    "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
    "espn_nba_schedules/nba_schedule_{season}.csv"
)
STANDINGS_GAMES_PER_SEASON = 1230
RULE = "status_type_completed AND (season_type != 2 OR type_abbreviation != 'STD')"


class ManifestSourceError(ValueError):
    pass


def _completed(raw: dict[str, str]) -> bool:
    return str(raw.get("status_type_completed") or "").strip().lower() in {"1", "true", "yes"}


def _bare_event_id(raw: dict[str, str]) -> str:
    event_id = str(raw.get("game_id") or raw.get("id") or "").strip()
    event_id = event_id.removeprefix("espn-")
    if not event_id.isdigit():
        raise ManifestSourceError(f"NBA_NONSTANDINGS_SOURCE_EVENT_ID_INVALID {event_id!r}")
    return event_id


def season_entry(path: Path, season: int) -> dict:
    data = path.read_bytes()
    rows = list(csv.DictReader(data.decode("utf-8").splitlines()))
    completed = standings = 0
    excluded: set[str] = set()
    seen: set[str] = set()
    for raw in rows:
        if str(raw.get("season") or "").strip() != str(season):
            raise ManifestSourceError(f"NBA_NONSTANDINGS_SOURCE_SEASON_MISMATCH {path.name}")
        if not _completed(raw):
            continue
        event_id = _bare_event_id(raw)
        if event_id in seen:
            raise ManifestSourceError(f"NBA_NONSTANDINGS_SOURCE_DUPLICATE_EVENT {event_id}")
        seen.add(event_id)
        completed += 1
        season_type = str(raw.get("season_type") or "").strip()
        abbreviation = str(raw.get("type_abbreviation") or "").strip().upper()
        if season_type in {"2", "2.0"} and abbreviation == "STD":
            standings += 1
        else:
            excluded.add(event_id)
    if standings != STANDINGS_GAMES_PER_SEASON:
        raise ManifestSourceError(
            f"NBA_NONSTANDINGS_SEASON_INCOMPLETE season={season} standings_games={standings}"
        )
    return {
        "source_file": path.name,
        "source_url": SOURCE_URL.format(season=season),
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "completed_games": completed,
        "standings_games": standings,
        "excluded_count": len(excluded),
        "excluded_event_ids": sorted(excluded, key=int),
    }


def build_manifest(data_dir: Path, seasons: list[int]) -> str:
    body = {
        "schema": SCHEMA,
        "sport": "NBA",
        "season_convention": "season = ending year (2026 = 2025-26)",
        "exclusion_rule": RULE,
        "id_convention": "bare ESPN event id; strip any 'espn-' prefix before matching",
        "standings_games_per_season": STANDINGS_GAMES_PER_SEASON,
        "seasons": {
            str(season): season_entry(data_dir / f"nba_schedule_{season}.csv", season)
            for season in sorted(set(seasons))
        },
        "can_execute": False,
    }
    return json.dumps(body, indent=1, sort_keys=True) + "\n"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--seasons", type=int, nargs="+", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    text = build_manifest(args.data_dir, args.seasons)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print("MANIFEST_SHA256", hashlib.sha256(text.encode("utf-8")).hexdigest())


if __name__ == "__main__":
    main()
