#!/usr/bin/env python3
"""Offline, shadow-only WNBA team-event research lane.

Uses season-type-pinned ESPN schedules for 2018-2025 and the already-frozen,
CC-BY-4.0 WNBA Stats 2026 snapshot for independent holdout settlement checks.
No Supabase writes, registry writes, promotion, publication, ranking, or execution.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
import traceback
import urllib.request
import numpy as np
from collections import defaultdict
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from basketball_team_event_specialist import TrainingGame, build_pregame_features, train_specialist
from calibration import phase_b_platt, _compute_metrics
from v17.basketball_team_event_calibration_artifact import build_shadow_binary_calibration_artifact
from v17.wnba_team_identity_aliases import espn_team_id_for_wnba_stats_tricode
from wnba_training_source import load_player_boxscores, load_player_game_logs, load_schedule, source_metadata

CAN_EXECUTE = False
SPORT = "WNBA"
ROUTE = "LLP_TEAM_BETTING_ENGINE"
MODEL_VERSION = "WOW_WNBA_TEAM_EVENT_LOGISTIC_V1_20261207_RESEARCH"
CALIBRATION_VERSION = "WOW_WNBA_TEAM_EVENT_PLATT_V1_20261207_SHADOW"
SCHEDULE_RELEASE = "espn_wnba_schedules"
SCHEDULE_LICENSE = "CC-BY-4.0"
ATTRIBUTION = "SportsDataverse; ESPN WNBA schedule data; CC BY 4.0"
HOLDOUT_BOOTSTRAP_REPLICATES = 5000
HOLDOUT_BOOTSTRAP_SEED = 20261207

# GitHub release asset IDs pin the individual public assets. SHA-256 is
# published for all years except 2023; that asset is pinned by asset ID + size
# and its computed SHA-256 is recorded in the receipt.
SCHEDULE_ASSETS: dict[int, dict[str, Any]] = {
    2018: {"asset_id": 654716800, "size": 322406, "sha256": "27dcf1d567e0c31a7f3950dade7712a3727df094ac6554a0081f3cf470c97503"},
    2019: {"asset_id": 654717771, "size": 321401, "sha256": "f539f53075306f36bfcc8c1e3223969c187b90c52bbd84aab018b30a02893f4d"},
    2020: {"asset_id": 654718919, "size": 212302, "sha256": "fe511af29b9cfdd6970cf40202bcfe76197112617ad1fb6332621170376fc4ad"},
    2021: {"asset_id": 654719889, "size": 309342, "sha256": "c23ce6acf647cb8649505c93c77348e0e0499bd50b27882b7e47ac8313c05670"},
    2022: {"asset_id": 654720777, "size": 352538, "sha256": "01b442bed1e899ca17b7a9662799fc94c3c4b2205d8d9d37aeb24e54e0572c28"},
    2023: {"asset_id": 165078583, "size": 343106, "sha256": None},
    2024: {"asset_id": 417936707, "size": 426630, "sha256": "62994931d49303abd00f4fd13d46718f6efb97928ae73974e0d3e8cc7015c48f"},
    2025: {"asset_id": 417940262, "size": 529430, "sha256": "b1fe7187113b9336b3a60bbeac6a193fb94883ce85f8f5a7f7821c1056bad988"},
}


class ResearchInputError(RuntimeError):
    pass


def _value(row: dict[str, str], *names: str) -> str:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return ""


def _int(value: Any, field: str) -> int:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ResearchInputError(f"INVALID_INTEGER:{field}:{value!r}") from exc
    if not math.isfinite(number) or number != int(number):
        raise ResearchInputError(f"INVALID_INTEGER:{field}:{value!r}")
    return int(number)


def _team_id(value: Any) -> str:
    raw = str(value or "").strip()
    if raw.startswith("espn-"):
        raw = raw[5:]
    try:
        number = float(raw)
    except (TypeError, ValueError) as exc:
        raise ResearchInputError(f"INVALID_ESPN_TEAM_ID:{value!r}") from exc
    if not math.isfinite(number) or number != int(number):
        raise ResearchInputError(f"INVALID_ESPN_TEAM_ID:{value!r}")
    return f"espn-{int(number)}"


def _game_date(row: dict[str, str]) -> date:
    raw = _value(row, "game_date", "gameDate")
    if not raw:
        raw = _value(row, "game_date_time", "start_date", "date")[:10]
    try:
        return date.fromisoformat(raw[:10])
    except ValueError as exc:
        raise ResearchInputError(f"INVALID_GAME_DATE:{raw!r}") from exc


def _start_time(row: dict[str, str]) -> datetime:
    raw = _value(row, "game_date_time", "start_date", "date")
    if not raw:
        raise ResearchInputError("SCHEDULE_START_TIME_MISSING")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ResearchInputError(f"SCHEDULE_START_TIME_INVALID:{raw!r}") from exc
    if parsed.tzinfo is None:
        raise ResearchInputError(f"SCHEDULE_START_TIME_NOT_TIMEZONE_AWARE:{raw!r}")
    return parsed.astimezone(timezone.utc)


def _season_type(row: dict[str, str]) -> int:
    # ESPN season_type is the authoritative season classification.
    # type_id/type_abbreviation/type_name describe event type and are not
    # substitutes for a missing season_type field.
    raw = _value(row, "season_type")
    if not raw:
        raise ResearchInputError("SCHEDULE_SEASON_TYPE_MISSING")
    try:
        return _int(raw, "season_type")
    except ResearchInputError:
        text_types = {
            "REG": 2, "REGULAR": 2, "REGULAR SEASON": 2, "STD": 2, "STANDARD": 2,
            "POST": 3, "POSTSEASON": 3, "PLAYOFFS": 3, "PLAYOFF": 3,
            "PRE": 1, "PRESEASON": 1, "PRE SEASON": 1,
        }
        mapped = text_types.get(raw.strip().upper().replace("_", " "))
        if mapped is not None:
            return mapped
        raise ResearchInputError(f"SCHEDULE_SEASON_TYPE_INVALID:{raw!r}")


def _completed(row: dict[str, str]) -> bool:
    raw = row.get("status_type_completed")
    if raw is not None and str(raw).strip() != "":
        return str(raw).strip().lower() in {"true", "1", "yes"}
    state = _value(row, "status_type_state").lower()
    name = _value(row, "status_type_name", "status_type_detail").lower()
    if state in {"post", "final"} or "final" in name:
        return True
    if state in {"pre", "in"} or "scheduled" in name:
        return False
    raise ResearchInputError("SCHEDULE_COMPLETION_STATUS_MISSING")

def _score_validity(row: dict[str, str]) -> tuple[bool, str | None, tuple[int, int] | None]:
    try:
        home_score = _int(_value(row, "home_score"), "home_score")
        away_score = _int(_value(row, "away_score"), "away_score")
    except ResearchInputError:
        return False, "SCORE_MISSING_OR_INVALID", None
    if home_score < 0 or away_score < 0 or home_score == away_score:
        return False, "SCORE_TIED_OR_NEGATIVE", (home_score, away_score)
    return True, None, (home_score, away_score)


def _csv_rows(payload: bytes) -> list[dict[str, str]]:
    try:
        return list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ResearchInputError("SCHEDULE_CSV_INVALID") from exc


def parse_matchup(team_abbreviation: str, matchup: str) -> tuple[str, str]:
    team = str(team_abbreviation or "").strip().upper()
    raw = re.sub(r"\s+", " ", str(matchup or "").strip().upper())
    match = re.fullmatch(r"([A-Z]{2,4})\s+(VS\.?|@)\s+([A-Z]{2,4})", raw)
    if not match or not team:
        raise ResearchInputError(f"WNBA_MATCHUP_IDENTITY_INVALID:{team!r}:{raw!r}")
    left, separator, right = match.groups()
    if left != team:
        raise ResearchInputError(f"WNBA_MATCHUP_TEAM_DISAGREEMENT:{team}:{raw}")
    if separator.startswith("VS"):
        return left, right
    return right, left


def is_regular_season_completed(row: dict[str, str]) -> bool:
    return _season_type(row) == 2 and _completed(row)


def _schedule_game(row: dict[str, str], expected_season: int) -> tuple[TrainingGame, datetime]:
    season_raw = _value(row, "season")
    season = _int(season_raw, "season") if season_raw else expected_season
    if season != expected_season:
        raise ResearchInputError(f"SCHEDULE_SEASON_MISMATCH:{season}:{expected_season}")
    if not is_regular_season_completed(row):
        raise ResearchInputError("SCHEDULE_ROW_NOT_REGULAR_COMPLETED")
    raw_game_id = _value(row, "id", "game_id")
    if not raw_game_id:
        raise ResearchInputError("SCHEDULE_EVENT_ID_MISSING")
    game_id = raw_game_id if raw_game_id.startswith("espn-") else f"espn-{raw_game_id}"
    home_id = _team_id(_value(row, "home_id", "home_team_id"))
    away_id = _team_id(_value(row, "away_id", "away_team_id"))
    if home_id == away_id:
        raise ResearchInputError(f"SCHEDULE_HOME_AWAY_IDENTITY_CONFLICT:{game_id}")
    score_valid, score_reason, scores = _score_validity(row)
    if not score_valid or scores is None:
        raise ResearchInputError(f"SCHEDULE_SETTLEMENT_INVALID:{game_id}:{score_reason}:{scores}")
    home_score, away_score = scores
    game = TrainingGame(
        game_id=game_id,
        sport=SPORT,
        season=season,
        game_date=_game_date(row),
        home_team_id=home_id,
        away_team_id=away_id,
        home_score=home_score,
        away_score=away_score,
        source_provider="SPORTSDATAVERSE_ESPN",
    )
    return game, _start_time(row)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _download_schedule_assets(schedule_dir: Path) -> dict[str, Any]:
    schedule_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
        "release": SCHEDULE_RELEASE,
        "provider": "SPORTSDATAVERSE_ESPN",
        "license_id": SCHEDULE_LICENSE,
        "attribution": ATTRIBUTION,
        "grants_model_capability": False,
        "probability_publishable": False,
        "assets": {},
    }
    release_api = f"https://api.github.com/repos/sportsdataverse/sportsdataverse-data/releases/tags/{SCHEDULE_RELEASE}"
    api_request = urllib.request.Request(release_api, headers={"Accept": "application/vnd.github+json", "User-Agent": "WOW-Research/1.0"})
    try:
        with urllib.request.urlopen(api_request, timeout=45) as response:
            release_doc = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise ResearchInputError(f"SCHEDULE_RELEASE_METADATA_UNAVAILABLE:{type(exc).__name__}") from exc
    release_assets = {int(asset["id"]): asset for asset in release_doc.get("assets", [])}
    for season, meta in SCHEDULE_ASSETS.items():
        name = f"wnba_schedule_{season}.csv"
        asset = release_assets.get(meta["asset_id"])
        if not asset or asset.get("name") != name or int(asset.get("size", -1)) != meta["size"]:
            raise ResearchInputError(f"SCHEDULE_RELEASE_ASSET_IDENTITY_MISMATCH:{season}")
        url = str(asset.get("browser_download_url") or "")
        expected_url_prefix = f"https://github.com/sportsdataverse/sportsdataverse-data/releases/download/{SCHEDULE_RELEASE}/"
        if not url.startswith(expected_url_prefix) or not url.endswith("/" + name):
            raise ResearchInputError(f"SCHEDULE_RELEASE_ASSET_URL_MISMATCH:{season}")
        published_digest = asset.get("digest")
        expected_sha = meta["sha256"]
        if expected_sha and published_digest and published_digest != f"sha256:{expected_sha}":
            raise ResearchInputError(f"SCHEDULE_RELEASE_METADATA_DIGEST_MISMATCH:{season}")
        path = schedule_dir / name
        if not path.is_file():
            request = urllib.request.Request(url, headers={"User-Agent": "WOW-Research/1.0"})
            try:
                with urllib.request.urlopen(request, timeout=90) as response:
                    payload = response.read()
            except Exception as exc:
                raise ResearchInputError(f"SCHEDULE_ASSET_DOWNLOAD_FAILED:{season}:{type(exc).__name__}") from exc
            path.write_bytes(payload)
        payload = path.read_bytes()
        actual_sha = _sha256(payload)
        if len(payload) != meta["size"]:
            raise ResearchInputError(f"SCHEDULE_ASSET_SIZE_MISMATCH:{season}:{len(payload)}:{meta['size']}")
        expected_sha = meta["sha256"]
        if expected_sha and actual_sha != expected_sha:
            raise ResearchInputError(f"SCHEDULE_ASSET_SHA256_MISMATCH:{season}:{actual_sha}:{expected_sha}")
        manifest["assets"][str(season)] = {
            "asset_id": meta["asset_id"],
            "name": name,
            "url": url,
            "size_bytes": len(payload),
            "sha256": actual_sha,
            "published_sha256": expected_sha,
            "release_api_digest": published_digest,
            "hash_verification": "PUBLISHED_SHA256_MATCH" if expected_sha else "PINNED_ASSET_ID_AND_SIZE_COMPUTED_SHA256",
            "regular_season_filter": "season_type_or_type_id_equals_2",
            "completed_filter": "status_type_completed_true_or_final_status",
        }
    return manifest


def _load_regular_season_file(path: Path, season: int) -> tuple[list[TrainingGame], dict[str, Any], dict[str, str]]:
    rows = _csv_rows(path.read_bytes())
    counts: dict[str, Any] = {"rows_total": len(rows), "regular_completed": 0, "postseason_excluded": 0, "other_type_excluded": 0, "unsettled_excluded": 0, "invalid_settlement_excluded": 0, "invalid_settlement_examples": []}
    games: list[TrainingGame] = []
    start_times: dict[str, str] = {}
    for row in rows:
        row_season = _value(row, "season")
        if row_season and _int(row_season, "season") != season:
            raise ResearchInputError(f"SCHEDULE_FILE_CONTAINS_WRONG_SEASON:{season}:{row_season}")
        stype = _season_type(row)
        if stype != 2:
            if stype == 3:
                counts["postseason_excluded"] += 1
            else:
                counts["other_type_excluded"] += 1
            continue
        if not _completed(row):
            counts["unsettled_excluded"] += 1
            continue
        score_valid, score_reason, scores = _score_validity(row)
        if not score_valid:
            counts["invalid_settlement_excluded"] += 1
            counts["invalid_settlement_examples"].append({
                "event_id": _value(row, "id", "game_id"),
                "reason": score_reason,
                "score": list(scores) if scores is not None else None,
                "date": _value(row, "game_date", "date")[:10],
            })
            continue
        game, start = _schedule_game(row, season)
        if game.game_id in start_times:
            raise ResearchInputError(f"DUPLICATE_SCHEDULE_EVENT_ID:{game.game_id}")
        games.append(game)
        start_times[game.game_id] = start.isoformat()
        counts["regular_completed"] += 1
    if not games:
        raise ResearchInputError(f"NO_REGULAR_SEASON_FINALS:{season}")
    return games, counts, start_times


def _load_2026_independent_settlement() -> tuple[list[TrainingGame], dict[str, Any], dict[str, str]]:
    metadata = source_metadata()
    log_rows = _csv_rows(load_player_game_logs())
    box_rows = _csv_rows(load_player_boxscores())
    schedule_rows = _csv_rows(load_schedule())

    native_events: dict[str, dict[str, str]] = {}
    malformed_matchups = 0
    for row in log_rows:
        game_id = _value(row, "game_id", "gameId")
        if not game_id:
            continue
        team = _value(row, "team_abbreviation", "team_abbr")
        matchup = _value(row, "matchup")
        if not team or not matchup:
            malformed_matchups += 1
            continue
        home, away = parse_matchup(team, matchup)
        game_date = _value(row, "game_date", "gameDate")[:10]
        if not game_date:
            raise ResearchInputError(f"WNBA_LOG_GAME_DATE_MISSING:{game_id}")
        candidate = {"game_date": game_date, "home_tricode": home, "away_tricode": away}
        prior = native_events.get(game_id)
        if prior and prior != candidate:
            raise ResearchInputError(f"WNBA_NATIVE_EVENT_IDENTITY_CONFLICT:{game_id}")
        native_events[game_id] = candidate
    if not native_events:
        raise ResearchInputError("WNBA_NATIVE_EVENT_INDEX_EMPTY")

    player_keys: set[tuple[str, str]] = set()
    team_points: dict[tuple[str, str], int] = defaultdict(int)
    boxscore_teams: dict[str, set[str]] = defaultdict(set)
    nonplayer_box_rows = 0
    missing_points_rows = 0
    for row in box_rows:
        game_id = _value(row, "game_id", "gameId")
        person_id = _value(row, "person_id", "personId")
        if not game_id or not person_id or person_id == "0":
            nonplayer_box_rows += 1
            continue
        key = (game_id, person_id)
        if key in player_keys:
            raise ResearchInputError(f"DUPLICATE_WNBA_PLAYER_GAME_KEY:{game_id}:{person_id}")
        player_keys.add(key)
        tricode = _value(row, "team_tricode", "team_abbreviation")
        team_id = espn_team_id_for_wnba_stats_tricode(tricode)
        points_raw = _value(row, "points", "pts")
        if points_raw == "":
            minutes = _value(row, "minutes", "min")
            if minutes not in {"", "0", "0:00", "00:00", "PT00M00.00S"}:
                raise ResearchInputError(f"WNBA_PLAYED_PLAYER_POINTS_MISSING:{game_id}:{person_id}")
            points = 0
            missing_points_rows += 1
        else:
            points = _int(points_raw, "player_points")
        if points < 0:
            raise ResearchInputError(f"WNBA_PLAYER_POINTS_NEGATIVE:{game_id}:{person_id}")
        team_points[(game_id, team_id)] += points
        boxscore_teams[game_id].add(team_id)

    boxscore_only_game_ids = sorted(set(boxscore_teams) - set(native_events))
    log_only_game_ids = sorted(set(native_events) - set(boxscore_teams))

    schedule_by_key: dict[tuple[str, str, str], tuple[TrainingGame, datetime]] = {}
    duplicate_schedule_keys = 0
    schedule_regular_final_n = 0
    invalid_schedule_settlements: list[dict[str, Any]] = []
    for row in schedule_rows:
        season_raw = _value(row, "season")
        if season_raw and _int(season_raw, "season") != 2026:
            continue
        stype = _season_type(row)
        if stype != 2 or not _completed(row):
            continue
        score_valid, score_reason, scores = _score_validity(row)
        if not score_valid:
            invalid_schedule_settlements.append({
                "event_id": _value(row, "id", "game_id"),
                "reason": score_reason,
                "score": list(scores) if scores is not None else None,
                "date": _value(row, "game_date", "date")[:10],
            })
            continue
        game, start = _schedule_game(row, 2026)
        key = (game.game_date.isoformat(), game.home_team_id, game.away_team_id)
        if key in schedule_by_key:
            duplicate_schedule_keys += 1
            continue
        schedule_by_key[key] = (game, start)
        schedule_regular_final_n += 1
    if duplicate_schedule_keys:
        raise ResearchInputError(f"WNBA_ESPN_SCHEDULE_DUPLICATE_EVENT_KEYS:{duplicate_schedule_keys}")

    verified: list[TrainingGame] = []
    unmatched: list[dict[str, str]] = []
    mismatches: list[dict[str, Any]] = []
    missing_boxscore: list[str] = []
    used_schedule_ids: set[str] = set()
    for native_id, event in sorted(native_events.items(), key=lambda item: (item[1]["game_date"], item[0])):
        home_id = espn_team_id_for_wnba_stats_tricode(event["home_tricode"])
        away_id = espn_team_id_for_wnba_stats_tricode(event["away_tricode"])
        key = (event["game_date"], home_id, away_id)
        match = schedule_by_key.get(key)
        if match is None:
            unmatched.append({"native_game_id": native_id, **event})
            continue
        game, _start = match
        if game.game_id in used_schedule_ids:
            raise ResearchInputError(f"WNBA_NATIVE_TO_ESPN_MANY_TO_ONE:{native_id}:{game.game_id}")
        used_schedule_ids.add(game.game_id)
        home_points = team_points.get((native_id, home_id))
        away_points = team_points.get((native_id, away_id))
        if home_points is None or away_points is None or boxscore_teams.get(native_id) != {home_id, away_id}:
            missing_boxscore.append(native_id)
            continue
        if home_points != game.home_score or away_points != game.away_score:
            mismatches.append({
                "native_game_id": native_id,
                "espn_game_id": game.game_id,
                "date": event["game_date"],
                "wnba_stats_score": [home_points, away_points],
                "espn_score": [game.home_score, game.away_score],
            })
            continue
        verified.append(game)
    audit = {
        "label_provider": "SPORTSDATAVERSE_ESPN",
        "independent_settlement_provider": "SPORTSDATAVERSE_WNBA_STATS",
        "source_bundle_id": metadata["bundle_id"],
        "license_id": metadata["license_id"],
        "source_asset_sha256": metadata["asset_sha256"],
        "native_log_rows": len(log_rows),
        "native_game_n": len(native_events),
        "boxscore_rows": len(box_rows),
        "identified_player_game_rows": len(player_keys),
        "nonplayer_box_rows_excluded": nonplayer_box_rows,
        "missing_points_rows_zero_minutes": missing_points_rows,
        "regular_season_final_schedule_rows": schedule_regular_final_n,
        "invalid_schedule_settlement_rows": len(invalid_schedule_settlements),
        "invalid_schedule_settlement_examples": invalid_schedule_settlements[:10],
        "verified_score_parity_games": len(verified),
        "unmatched_native_games": len(unmatched),
        "score_mismatch_games": len(mismatches),
        "missing_boxscore_games": len(missing_boxscore),
        "malformed_matchup_rows": malformed_matchups,
        "boxscore_games_without_valid_log_event": len(boxscore_only_game_ids),
        "log_games_without_player_boxscore": len(log_only_game_ids),
        "boxscore_only_examples": boxscore_only_game_ids[:10],
        "log_only_examples": log_only_game_ids[:10],
        "unmatched_examples": unmatched[:10],
        "mismatch_examples": mismatches[:10],
        "missing_boxscore_examples": missing_boxscore[:10],
        "event_time_coverage": "ALL_VERIFIED_HOLDOUT_EVENTS_HAVE_TIMEZONE_AWARE_START",
    }
    if not verified:
        raise ResearchInputError("WNBA_INDEPENDENT_HOLDOUT_EMPTY")
    start_times = {
        g.game_id: schedule_by_key[(g.game_date.isoformat(), g.home_team_id, g.away_team_id)][1].isoformat()
        for g in verified
    }
    return verified, audit, start_times


def _assign_time_folds(rows: list[Any], fold_count: int = 6) -> list[int]:
    dates = sorted({row.game_date for row in rows})
    if len(dates) < fold_count:
        raise ResearchInputError(f"CALIBRATION_UNIQUE_DATES_INSUFFICIENT:{len(dates)}")
    fold_by_date = {
        value: min(fold_count - 1, (index * fold_count) // len(dates))
        for index, value in enumerate(dates)
    }
    folds = [fold_by_date[row.game_date] for row in rows]
    if sorted(set(folds)) != list(range(fold_count)):
        raise ResearchInputError("CALIBRATION_FOLDS_NOT_CONTIGUOUS")
    return folds


def _metrics_dict(values: Any) -> dict[str, float]:
    return {
        "brier": float(values.brier),
        "log_loss": float(values.log_loss),
        "ece": float(values.ece),
        "calibration_bias": float(values.calibration_bias),
    }

def _binary_metrics(probabilities: Iterable[float], outcomes: Iterable[int]) -> dict[str, float]:
    # calibration._compute_metrics intentionally accepts NumPy arrays; normalize
    # all research-lane callers here so Python lists cannot trigger 1 - list.
    return _metrics_dict(
        _compute_metrics(
            np.asarray(list(probabilities), dtype=float),
            np.asarray(list(outcomes), dtype=float),
        )
    )


def _accuracy(probabilities: list[float], outcomes: list[int]) -> float:
    if not probabilities:
        raise ResearchInputError("METRIC_COHORT_EMPTY")
    return sum(int((p >= 0.5) == bool(y)) for p, y in zip(probabilities, outcomes)) / len(outcomes)


def _paired_bootstrap_metric_differences(
    calibrated: Iterable[float],
    raw: Iterable[float],
    baseline: Iterable[float],
    outcomes: Iterable[int],
    *,
    replicates: int = HOLDOUT_BOOTSTRAP_REPLICATES,
    seed: int = HOLDOUT_BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """Paired game-level bootstrap for descriptive holdout metric differences.

    The same sampled games are used for each model pair. This quantifies
    finite-sample uncertainty in aggregate metrics; it is not a predictive
    lower bound and does not account for repeated-team clustering.
    """
    calibrated_values = np.asarray(list(calibrated), dtype=float)
    raw_values = np.asarray(list(raw), dtype=float)
    baseline_values = np.asarray(list(baseline), dtype=float)
    labels = np.asarray(list(outcomes), dtype=float)
    n = int(labels.size)
    if n < 2:
        raise ResearchInputError("BOOTSTRAP_COHORT_TOO_SMALL")
    if any(values.shape != (n,) for values in (calibrated_values, raw_values, baseline_values)):
        raise ResearchInputError("BOOTSTRAP_VECTOR_LENGTH_MISMATCH")
    if int(replicates) < 100:
        raise ResearchInputError("BOOTSTRAP_REPLICATES_INVALID")
    if not np.isfinite(labels).all() or not np.isin(labels, [0.0, 1.0]).all():
        raise ResearchInputError("BOOTSTRAP_OUTCOME_INVALID")
    for values in (calibrated_values, raw_values, baseline_values):
        if not np.isfinite(values).all() or (values < 0.0).any() or (values > 1.0).any():
            raise ResearchInputError("BOOTSTRAP_PROBABILITY_INVALID")

    rng = np.random.default_rng(int(seed))
    sample_indices = rng.integers(0, n, size=(int(replicates), n))
    sampled_labels = labels[sample_indices]

    def compare(left: np.ndarray, right: np.ndarray) -> dict[str, Any]:
        left_samples = left[sample_indices]
        right_samples = right[sample_indices]
        left_brier = np.mean(np.square(left_samples - sampled_labels), axis=1)
        right_brier = np.mean(np.square(right_samples - sampled_labels), axis=1)
        clipped_left = np.clip(left_samples, 1e-15, 1.0 - 1e-15)
        clipped_right = np.clip(right_samples, 1e-15, 1.0 - 1e-15)
        left_log_loss = np.mean(
            -(sampled_labels * np.log(clipped_left)
              + (1.0 - sampled_labels) * np.log1p(-clipped_left)),
            axis=1,
        )
        right_log_loss = np.mean(
            -(sampled_labels * np.log(clipped_right)
              + (1.0 - sampled_labels) * np.log1p(-clipped_right)),
            axis=1,
        )
        left_accuracy = np.mean((left_samples >= 0.5) == sampled_labels, axis=1)
        right_accuracy = np.mean((right_samples >= 0.5) == sampled_labels, axis=1)

        def interval(values: np.ndarray) -> list[float]:
            low, high = np.quantile(values, [0.025, 0.975])
            return [float(low), float(high)]

        brier_delta = left_brier - right_brier
        log_loss_delta = left_log_loss - right_log_loss
        accuracy_delta = left_accuracy - right_accuracy
        brier_ci = interval(brier_delta)
        log_loss_ci = interval(log_loss_delta)
        accuracy_ci = interval(accuracy_delta)
        return {
            "brier_delta": float(np.mean(np.square(left - labels)) - np.mean(np.square(right - labels))),
            "brier_delta_ci95": brier_ci,
            "brier_interval_excludes_zero": bool(brier_ci[0] > 0.0 or brier_ci[1] < 0.0),
            "log_loss_delta": float(np.mean(
                -(labels * np.log(np.clip(left, 1e-15, 1.0 - 1e-15))
                  + (1.0 - labels) * np.log1p(-np.clip(left, 1e-15, 1.0 - 1e-15)))
            ) - np.mean(
                -(labels * np.log(np.clip(right, 1e-15, 1.0 - 1e-15))
                  + (1.0 - labels) * np.log1p(-np.clip(right, 1e-15, 1.0 - 1e-15)))
            )),
            "log_loss_delta_ci95": log_loss_ci,
            "log_loss_interval_excludes_zero": bool(log_loss_ci[0] > 0.0 or log_loss_ci[1] < 0.0),
            "accuracy_delta": float(np.mean((left >= 0.5) == labels) - np.mean((right >= 0.5) == labels)),
            "accuracy_delta_ci95": accuracy_ci,
            "accuracy_interval_excludes_zero": bool(accuracy_ci[0] > 0.0 or accuracy_ci[1] < 0.0),
        }

    return {
        "method": "PAIRED_GAME_BOOTSTRAP_PERCENTILE_95",
        "resampling_unit": "GAME",
        "n_games": n,
        "replicates": int(replicates),
        "seed": int(seed),
        "delta_convention": "left_minus_right; negative Brier/log_loss and positive accuracy favor left",
        "dependence_caveat": (
            "Repeated-team clustering is not modeled; intervals are descriptive only, "
            "not certification evidence or predictive lower bounds."
        ),
        "comparisons": {
            "calibrated_minus_raw": compare(calibrated_values, raw_values),
            "calibrated_minus_training_home_rate_baseline": compare(calibrated_values, baseline_values),
            "raw_minus_training_home_rate_baseline": compare(raw_values, baseline_values),
        },
    }


def _dataset_hash(games: Iterable[TrainingGame]) -> str:
    lines = [
        "|".join([
            g.game_id, str(g.season), g.game_date.isoformat(), g.home_team_id,
            g.away_team_id, str(g.home_score), str(g.away_score),
        ])
        for g in sorted(games, key=lambda x: (x.game_date, x.game_id))
    ]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _snapshot_manifest_path(metadata: dict[str, Any] | None = None) -> Path:
    source = metadata or source_metadata()
    return Path(__file__).resolve().parents[1] / source["snapshot_manifest_path"]


def _json_safe(value: Any) -> Any:
    import numpy as np
    from enum import Enum
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, np.ndarray):
        return _json_safe(value.tolist())
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        return _json_safe(asdict(value))
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def run_research(schedule_dir: Path, output_dir: Path) -> dict[str, Any]:
    schedule_manifest = _download_schedule_assets(schedule_dir)
    schedule_games: list[TrainingGame] = []
    schedule_audit: dict[str, Any] = {}
    schedule_start_times: dict[str, str] = {}
    for season in SCHEDULE_ASSETS:
        games, counts, times = _load_regular_season_file(schedule_dir / f"wnba_schedule_{season}.csv", season)
        schedule_games.extend(games)
        schedule_audit[str(season)] = counts
        schedule_start_times.update(times)

    game_ids = [g.game_id for g in schedule_games]
    if len(game_ids) != len(set(game_ids)):
        raise ResearchInputError("DUPLICATE_ESPN_GAME_IDS_ACROSS_SEASONS")

    holdout_games, settlement_audit, holdout_start_times = _load_2026_independent_settlement()
    all_games = schedule_games + holdout_games
    all_game_ids = [g.game_id for g in all_games]
    if len(all_game_ids) != len(set(all_game_ids)):
        raise ResearchInputError("DUPLICATE_GAME_IDS_ACROSS_TRAIN_CALIBRATION_HOLDOUT")

    features = build_pregame_features(all_games, SPORT)
    season_by_game = {g.game_id: g.season for g in all_games}
    train_rows = sorted((r for r in features if 2018 <= season_by_game[r.game_id] <= 2024), key=lambda r: (r.game_date, r.game_id))
    calibration_rows = sorted((r for r in features if season_by_game[r.game_id] == 2025), key=lambda r: (r.game_date, r.game_id))
    holdout_rows = sorted((r for r in features if season_by_game[r.game_id] == 2026), key=lambda r: (r.game_date, r.game_id))
    if len(train_rows) < 250:
        raise ResearchInputError(f"MODEL_INPUTS_INSUFFICIENT_TRAIN:{len(train_rows)}")
    if len(calibration_rows) < 200:
        raise ResearchInputError(f"MODEL_INPUTS_INSUFFICIENT_CALIBRATION:{len(calibration_rows)}")
    if len(holdout_rows) < 50:
        raise ResearchInputError(f"MODEL_INPUTS_INSUFFICIENT_HOLDOUT:{len(holdout_rows)}")

    model = train_specialist(train_rows, SPORT, model_artifact_version=MODEL_VERSION)
    calibration_raw = [min(1.0 - 1e-9, max(1e-9, model.raw_probability(row.values))) for row in calibration_rows]
    calibration_outcomes = [int(row.outcome) for row in calibration_rows]
    folds = _assign_time_folds(calibration_rows, 6)
    timestamps = [row.game_date.isoformat() + "T00:00:00+00:00" for row in calibration_rows]
    platt = phase_b_platt(calibration_raw, calibration_outcomes, folds, timestamps)
    if platt.result is None:
        raise ResearchInputError("MODEL_CALIBRATION_UNAVAILABLE:PLATT_TIME_SPLIT_NOT_AVAILABLE")
    oof_indices = [index for index, fold in enumerate(folds) if fold > 0]
    raw_calibration_oof_metrics = _binary_metrics(
        [calibration_raw[index] for index in oof_indices],
        [calibration_outcomes[index] for index in oof_indices],
    )
    calibration_artifact, calibration_checksum = build_shadow_binary_calibration_artifact(
        sport=SPORT,
        model_family=model.model_family,
        model_version=model.model_artifact_version,
        calibration_version=CALIBRATION_VERSION,
        raw_probabilities=calibration_raw,
        outcomes=calibration_outcomes,
        fold_assignments=folds,
        timestamps=timestamps,
        fit=platt,
    )

    holdout_raw = [min(1.0 - 1e-9, max(1e-9, model.raw_probability(row.values))) for row in holdout_rows]
    holdout_calibrated = [platt.coefficients.apply(p) for p in holdout_raw]
    holdout_outcomes = [int(row.outcome) for row in holdout_rows]
    holdout_metrics = _binary_metrics(holdout_calibrated, holdout_outcomes)
    raw_holdout_metrics = _binary_metrics(holdout_raw, holdout_outcomes)
    train_home_rate = sum(int(row.outcome) for row in train_rows) / len(train_rows)
    baseline_probabilities = [train_home_rate] * len(holdout_rows)
    baseline_metrics = _binary_metrics(baseline_probabilities, holdout_outcomes)
    holdout_metrics["accuracy"] = _accuracy(holdout_calibrated, holdout_outcomes)
    raw_holdout_metrics["accuracy"] = _accuracy(holdout_raw, holdout_outcomes)
    baseline_metrics["accuracy"] = _accuracy(baseline_probabilities, holdout_outcomes)
    holdout_bootstrap = _paired_bootstrap_metric_differences(
        holdout_calibrated,
        holdout_raw,
        baseline_probabilities,
        holdout_outcomes,
    )

    train_games = [g for g in all_games if 2018 <= g.season <= 2024]
    calibration_games = [g for g in all_games if g.season == 2025]
    holdout_hash = _dataset_hash(holdout_games)
    training_hash = _dataset_hash(train_games)
    calibration_hash = _dataset_hash(calibration_games)
    wnba_meta = source_metadata()
    snapshot_manifest_path = _snapshot_manifest_path(wnba_meta)
    snapshot_manifest_doc = json.loads(snapshot_manifest_path.read_text(encoding="utf-8"))
    schedule_manifest["historical_event_start_time_coverage"] = len(schedule_start_times)
    schedule_manifest["wnba_stats_holdout"] = {
        "attribution": "SportsDataverse WNBA Stats; CC BY 4.0",
        "snapshot_acquired_at": snapshot_manifest_doc.get("acquired_at"),
        "bundle_id": wnba_meta["bundle_id"],
        "provider": wnba_meta["provider"],
        "license_id": wnba_meta["license_id"],
        "license_url": wnba_meta["license_url"],
        "attribution_required": wnba_meta["attribution_required"],
        "grants_model_capability": wnba_meta["grants_model_capability"],
        "asset_sha256": wnba_meta["asset_sha256"],
        "snapshot_assets": snapshot_manifest_doc.get("assets", []),
        "settlement_audit": settlement_audit,
    }

    model_candidate = {
        **asdict(model),
        "training_dataset_sha256": training_hash,
        "training_seasons": list(range(2018, 2025)),
        "calibration_season": 2025,
        "external_holdout_season": 2026,
        "source_provider": "SPORTSDATAVERSE_ESPN",
        "independent_holdout_settlement_provider": "SPORTSDATAVERSE_WNBA_STATS",
        "lifecycle_state": "CANDIDATE_RESEARCH_ONLY",
        "certification_status": "NOT_SUBMITTED",
        "active": False,
        "promoted": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    calibration_candidate = {
        **calibration_artifact,
        "artifact_checksum": calibration_checksum,
        "calibration_dataset_sha256": calibration_hash,
        "external_holdout_dataset_sha256": holdout_hash,
        "lifecycle_state": "SHADOW_ONLY",
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
        "calibrated_lower_bound_status": "NOT_COMPUTED_PREDICTIVE_BOUNDS_V1_REQUIRED",
    }
    report = {
        "kind": "WOW_WNBA_TEAM_EVENT_RESEARCH_V1",
        "status": "WORKING_NOT_COMPLETE",
        "research_evaluation_status": "EVALUATED_SHADOW_ONLY",
        "sport": SPORT,
        "route": ROUTE,
        "market": "TEAM_EVENT_WINNER",
        "model_family": model.model_family,
        "model_artifact_version": model.model_artifact_version,
        "feature_schema_version": model.feature_schema_version,
        "feature_names": list(model.feature_names),
        "feature_time_semantics": "STRICT_PRIOR_CALENDAR_DATE_NO_SAME_DAY_RESULTS",
        "source_capture_timestamp_status": "HISTORICAL_SOURCE_CAPTURE_TIME_NOT_SUPPLIED; EVENT_START_TIMES_PINNED; PRIOR_DATE_FEATURES_ONLY",
        "training": {
            "seasons": list(range(2018, 2025)),
            "feature_rows": len(train_rows),
            "model_fit_rows": model.training_row_count,
            "internal_chronological_holdout_rows": model.holdout_row_count,
            "internal_holdout_brier": model.holdout_brier,
            "internal_holdout_log_loss": model.holdout_log_loss,
            "internal_holdout_accuracy": model.holdout_accuracy,
            "dataset_sha256": training_hash,
            "event_start_time_coverage": sum(1 for g in train_games if g.game_id in schedule_start_times),
        },
        "calibration": {
            "season": 2025,
            "rows": len(calibration_rows),
            "fold_count": len(set(folds)),
            "oof_evaluated_rows": sum(1 for fold in folds if fold > 0),
            "status": getattr(platt.result.calibration_status, "value", str(platt.result.calibration_status)),
            "raw_oof_metrics": raw_calibration_oof_metrics,
            "oof_metrics": _metrics_dict(platt.metrics),
            "coefficients": {"a": float(platt.coefficients.a), "b": float(platt.coefficients.b)},
            "fold_train_audit": {str(k): v for k, v in platt.fold_train_audit.items()},
            "dataset_sha256": calibration_hash,
            "event_start_time_coverage": sum(1 for g in calibration_games if g.game_id in schedule_start_times),
        },
        "external_holdout": {
            "season": 2026,
            "rows": len(holdout_rows),
            "date_start": min(row.game_date for row in holdout_rows).isoformat(),
            "date_end": max(row.game_date for row in holdout_rows).isoformat(),
            "raw_metrics": raw_holdout_metrics,
            "calibrated_metrics": holdout_metrics,
            "constant_training_home_rate_baseline": baseline_metrics,
            "paired_bootstrap_metric_differences": holdout_bootstrap,
            "dataset_sha256": holdout_hash,
            "independent_settlement": settlement_audit,
            "event_start_time_coverage": len(holdout_start_times),
            "source_snapshot_acquired_at": snapshot_manifest_doc.get("acquired_at"),
        },
        "season_type_audit": schedule_audit,
        "source_manifest": schedule_manifest,
        "calibrated_lower_bound_status": "NOT_COMPUTED_PREDICTIVE_BOUNDS_V1_REQUIRED",
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
        "retrospective_evaluation_only": True,
        "not_live_forecasts": True,
        "production_registration": "NOT_ATTEMPTED",
        "production_promotion": "NOT_ATTEMPTED",
        "independent_acceptance": "PENDING",
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "wnba_team_event_source_manifest.json").write_text(json.dumps(_json_safe(schedule_manifest), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output_dir / "wnba_team_event_model_candidate.json").write_text(json.dumps(_json_safe(model_candidate), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output_dir / "wnba_team_event_calibration_candidate.json").write_text(json.dumps(_json_safe(calibration_candidate), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output_dir / "wnba_team_event_research_report.json").write_text(json.dumps(_json_safe(report), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schedule-dir", type=Path, default=Path("artifacts/wow-engine/.cache/wnba-schedules"))
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/wow-engine/out/wnba-team-event"))
    args = parser.parse_args()
    try:
        report = run_research(args.schedule_dir, args.output_dir)
        print(json.dumps(_json_safe(report), indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        error = {
            "kind": "WOW_WNBA_TEAM_EVENT_RESEARCH_V1",
            "status": "BLOCKED",
            "failure": f"{type(exc).__name__}:{exc}",
            "failure_traceback": traceback.format_exc(),
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
            "retrospective_evaluation_only": True,
        }
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "wnba_team_event_research_report.json").write_text(json.dumps(error, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(error, indent=2, sort_keys=True), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
