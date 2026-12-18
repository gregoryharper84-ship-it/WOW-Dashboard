"""Frozen byte-to-row extractor for NBA SportsDataverse schedule snapshots.

``SPORTSDATAVERSE_CSV_V1`` owns byte decoding, CSV parsing, admission and
normalization rules, row selection and the per-row payload digest. Ingestion
and replay must use this exact implementation so a stored object always
produces the bound training rows. Any behavior change needs a new extractor
version and code hash. Evidence only; can_execute stays false.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

EXTRACTOR_VERSION = "SPORTSDATAVERSE_CSV_V1"
PROVIDER = "SPORTSDATAVERSE_ESPN"
DATASET = "SCHEDULES"
MAX_RAW_SOURCE_BYTES = 32 * 1024 * 1024
SPORTSDATAVERSE_RELEASE_URLS = {
    "NBA": "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_schedules/nba_schedule_{year}.csv",
    "WNBA": "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_wnba_schedules/wnba_schedule_{year}.csv",
}
SPORTSDATAVERSE_REQUIRED_COLUMNS = {
    "game_id",
    "game_date",
    "game_date_time",
    "home_id",
    "away_id",
    "home_score",
    "away_score",
    "status_type_completed",
}


class NbaRawSourceExtractorError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def extractor_code_sha256() -> str:
    """Hash this frozen implementation's source file."""
    return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()


def decode_schedule_bytes(raw_bytes: bytes) -> str:
    """Decode exact response bytes as UTF-8 and apply the existing BOM rule."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise NbaRawSourceExtractorError("SPORTSDATAVERSE_ESPN_RAW_BYTES_INVALID")
    try:
        text = bytes(raw_bytes).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NbaRawSourceExtractorError("SPORTSDATAVERSE_ESPN_RAW_DECODE_FAILED") from exc
    return text.lstrip("\ufeff")


def parse_schedule_rows(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Decode and parse exact bytes; schema drift fails closed."""
    text = decode_schedule_bytes(raw_bytes)
    try:
        reader = csv.DictReader(io.StringIO(text))
        fieldnames = {str(value or "").strip() for value in (reader.fieldnames or [])}
        rows = [dict(row) for row in reader]
    except csv.Error as exc:
        raise NbaRawSourceExtractorError("SPORTSDATAVERSE_ESPN_PARSE_FAILED") from exc
    missing = sorted(SPORTSDATAVERSE_REQUIRED_COLUMNS - fieldnames)
    if missing:
        raise NbaRawSourceExtractorError(
            "SPORTSDATAVERSE_ESPN_SCHEMA_DRIFT:" + ",".join(missing)
        )
    if any(None in row for row in rows):
        raise NbaRawSourceExtractorError(
            "SPORTSDATAVERSE_ESPN_SCHEMA_DRIFT:extra_columns"
        )
    return rows


def source_payload_sha256(raw_row: Mapping[str, Any]) -> str:
    """Digest one CSV row exactly as the existing training writer defined it."""
    return hashlib.sha256(
        json.dumps(
            {key: value for key, value in raw_row.items() if key != "_wow_source_observed_at"},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode()
    ).hexdigest()


def canonical_game_id(raw_row: Mapping[str, Any]) -> str:
    """Canonical training game ID for a raw CSV row, before admission."""
    event_id = str(raw_row.get("game_id") or raw_row.get("id") or "").strip()
    return f"espn-{event_id}" if event_id else ""


def index_raw_rows_by_game_id(raw_bytes: bytes) -> dict[str, list[dict[str, Any]]]:
    """Parse exact bytes once and group raw rows by canonical game ID.

    Grouping is only row selection; admission still decides whether a grouped
    row becomes a training observation. Cell values are never trimmed.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for raw_row in parse_schedule_rows(raw_bytes):
        game_id = canonical_game_id(raw_row)
        if game_id:
            grouped.setdefault(game_id, []).append(dict(raw_row))
    return grouped


def admit_schedule_rows(
    raw_rows: list[Mapping[str, Any]],
    *,
    sport: str,
    season: int,
    observed_at: str,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Admit and normalize candidate raw rows for one observation time.

    Returns ``(raw_row, normalized_row)`` pairs in source order. The caller
    enforces uniqueness per canonical game ID.
    """
    admitted: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for raw in raw_rows:
        stamped = dict(raw)
        # A provider cell can never supply observation time.
        stamped["_wow_source_observed_at"] = observed_at
        normalized = normalize_sportsdataverse_row(
            stamped,
            sport,
            observed_at,
            source_release_year=season,
        )
        if normalized is not None:
            admitted.append((dict(raw), normalized))
    return admitted


def normalize_sportsdataverse_row(
    raw: dict[str, Any],
    sport: str,
    retrieved_at: str,
    *,
    source_release_year: int | None = None,
) -> dict[str, Any] | None:
    """Admit observed settled outcomes only when source identity is consistent."""
    completed = str(raw.get("status_type_completed") or "").strip().lower() in {"1", "true", "yes"}
    # A completed flag can contradict an explicit postponed/cancelled status.
    # Never turn a non-settlement into an official training outcome.
    status_text = " ".join(
        str(raw.get(field) or "").strip().lower()
        for field in ("status_type_description", "status_type_name")
    ).replace("_", " ").replace("-", " ")
    if not completed or any(token in status_text for token in ("postpon", "cancel", "no contest")):
        return None
    # Optional status fields on older snapshots may be absent, but explicit
    # active/scheduled evidence must never be overridden by a completed flag.
    state = str(raw.get("status_type_state") or "").strip().lower()
    name = str(raw.get("status_type_name") or "").strip().upper()
    description = str(raw.get("status_type_description") or "").strip().lower()
    if (
        (state and state != "post")
        or (name and name != "STATUS_FINAL" and not name.startswith("STATUS_FINAL_"))
        or (description and description.split("/", 1)[0] != "final")
    ):
        return None
    # SportsDataverse includes preseason and postseason schedules in the same
    # source family. A completed game is not automatically a regular-season
    # training observation. Preserve older snapshots without this field.
    if "season_type" in raw:
        season_type = raw["season_type"]
        if isinstance(season_type, bool) or str(season_type).strip() not in {"2", "2.0"}:
            return None
    # ESPN also tags All-Star games and in-season cup championships (NBA Cup,
    # WNBA Commissioner's Cup) season_type=2. Only event type STD is a
    # regular-season standings game. Preserve older snapshots without it.
    if "type_abbreviation" in raw and str(raw["type_abbreviation"] or "").strip().upper() != "STD":
        return None
    event_id = str(raw.get("game_id") or raw.get("id") or "").strip()
    date_text = str(raw.get("game_date") or raw.get("date") or "")[:10]
    home_id = str(raw.get("home_id") or "").strip()
    away_id = str(raw.get("away_id") or "").strip()
    try:
        home_decimal = Decimal(str(raw.get("home_score")).strip())
        away_decimal = Decimal(str(raw.get("away_score")).strip())
        if any(
            not score.is_finite() or score < 0 or score != score.to_integral_value()
            for score in (home_decimal, away_decimal)
        ):
            return None
        home_score = int(home_decimal)
        away_score = int(away_decimal)
    except (TypeError, ValueError, OverflowError, InvalidOperation):
        return None
    if not event_id or not date_text or not home_id or not away_id or home_score == away_score:
        return None
    # A final flag proves completion only at the acquisition of that exact
    # snapshot. Neither a calendar rollover nor elapsed time proves a final.
    # Missing acquisition evidence must be reacquired, never backdated.
    try:
        game_day = date.fromisoformat(date_text)
        captured = datetime.fromisoformat(str(retrieved_at).replace("Z", "+00:00"))
        observed_text = str(raw.get("_wow_source_observed_at") or "")
        observed = datetime.fromisoformat(observed_text.replace("Z", "+00:00"))
        if captured.utcoffset() is None or observed.utcoffset() is None:
            return None
        tipoff_text = str(raw.get("game_date_time") or "").strip()
        tipoff = datetime.fromisoformat(tipoff_text.replace("Z", "+00:00"))
        # Admission keeps its existing ET assumption for a naive source timestamp, but an
        # assumed-zone instant is not recorded as scheduled-start evidence.
        tipoff_explicit_offset = tipoff.utcoffset() is not None
        if tipoff.utcoffset() is None:
            tipoff = tipoff.replace(tzinfo=ZoneInfo("America/New_York"))
        if (
            tipoff.astimezone(ZoneInfo("America/New_York")).date() != game_day
            or not tipoff.astimezone(timezone.utc) < observed.astimezone(timezone.utc)
            <= captured.astimezone(timezone.utc)
        ):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    normalized = sport.upper().strip()
    try:
        year = int(date_text[:4])
    except ValueError:
        return None
    # Missing season is different from the game's calendar year: October 2026
    # belongs to the NBA schedule release ending in 2027. The immutable source
    # release parameter must be the default whenever the CSV omits a season.
    try:
        season_text = str(raw.get("season") or "").strip()
        season_decimal = Decimal(season_text) if season_text else None
        if season_decimal is not None and (
            not season_decimal.is_finite()
            or season_decimal != season_decimal.to_integral_value()
        ):
            return None
        season = (
            int(season_decimal) if season_decimal is not None
            else int(source_release_year) if source_release_year is not None
            else year
        )
        release_year = int(source_release_year) if source_release_year is not None else season
        if season != release_year:
            return None
    except (ValueError, TypeError, OverflowError, InvalidOperation):
        return None
    source_url = SPORTSDATAVERSE_RELEASE_URLS[normalized].format(year=release_year)
    payload_sha = source_payload_sha256(raw)
    return {
        "game_id": f"espn-{event_id}",
        "season": season,
        "game_date": date_text,
        "status": str(raw.get("status_type_description") or raw.get("status_type_name") or "Final"),
        "home_team_id": f"espn-{home_id}",
        "away_team_id": f"espn-{away_id}",
        "home_score": home_score,
        "away_score": away_score,
        "home_win": home_score > away_score,
        "scheduled_start_utc": (
            tipoff.astimezone(timezone.utc).isoformat() if tipoff_explicit_offset else None
        ),
        "source_provider": PROVIDER,
        "source_endpoint": source_url,
        "source_retrieved_at": observed_text,
        "source_payload_sha256": payload_sha,
        "settled": True,
        "updated_at": observed_text,
    }


__all__ = [
    "DATASET",
    "EXTRACTOR_VERSION",
    "MAX_RAW_SOURCE_BYTES",
    "NbaRawSourceExtractorError",
    "PROVIDER",
    "SPORTSDATAVERSE_RELEASE_URLS",
    "SPORTSDATAVERSE_REQUIRED_COLUMNS",
    "admit_schedule_rows",
    "canonical_game_id",
    "decode_schedule_bytes",
    "extractor_code_sha256",
    "index_raw_rows_by_game_id",
    "normalize_sportsdataverse_row",
    "parse_schedule_rows",
    "source_payload_sha256",
]
