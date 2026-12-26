"""Scoped soccer 1X2 research candidates from OpenFootball CC0 results.

Each supported competition is fit independently. Only prior settled results are
features; bookmaker prices are never acquired or consumed. The outcome space is
HOME/DRAW/AWAY and therefore uses the governed multiclass lifecycle rather than
a binary shortcut. Artifacts remain CANDIDATE-only pending lifecycle review.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from typing import Any

import requests

from v17.d1_candidate_dedupe import register_candidate_row
from v17.d1_identical_refresh import (
    IdenticalRefreshError,
    canonicalize_fit_rows_to_persisted_ledger,
    payloads_excluding_identical_refreshes,
    require_aligned_fit_inputs,
)
from v17.multiclass_candidate_lifecycle import (
    MulticlassCandidateError,
    MulticlassTrainingRow,
    train_multiclass_candidate,
)

CAN_EXECUTE = False
SPORT = "SOCCER"
MARKET_FAMILY = "OUTRIGHT_WINNER"
MODEL_FAMILY = "SOCCER_1X2_MULTINOMIAL_LOGIT_V1"
FEATURE_SCHEMA_VERSION = "SOCCER_RESULT_FORM_1X2_VERIFIED_UTC_V2"
SOURCE_POLICY_ID = "OPENFOOTBALL_CC0_RESULTS_VERIFIED_START_V2"
SOURCE_LICENSE = "CC0-1.0"
BASE_URL = "https://raw.githubusercontent.com/openfootball/football.json/master"
SEASONS = ("2021-22", "2022-23", "2023-24", "2024-25", "2025-26", "2026-27")
COMPETITIONS = {
    "EPL": "en.1",
    "BUNDESLIGA": "de.1",
    "LALIGA": "es.1",
    "SERIE_A": "it.1",
    "LIGUE_1": "fr.1",
}
FEATURE_NAMES = (
    "home_recent_points_per_game", "away_recent_points_per_game",
    "home_recent_goal_diff", "away_recent_goal_diff",
    "home_recent_win_rate", "away_recent_win_rate",
    "home_recent_draw_rate", "away_recent_draw_rate",
    "home_games_prior_log", "away_games_prior_log",
    "home_rest_days_capped", "away_rest_days_capped",
)


class SoccerCandidateUnavailable(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _hash_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _hash_json(payload: Any) -> str:
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _score(match: dict[str, Any]) -> tuple[int, int] | None:
    score = match.get("score")
    if isinstance(score, dict):
        score = score.get("ft")
    if isinstance(score, list) and len(score) >= 2 and all(isinstance(v, (int, float)) for v in score[:2]):
        return int(score[0]), int(score[1])
    return None


def _event_time(match: dict[str, Any]) -> datetime:
    """A clock string without a zone is not a verifiable pregame instant.

    Only an independently enriched, timezone-aware kickoff with a source receipt
    can enter fitted research. Neither a date-only row nor a guessed midday/UTC
    fallback may order features or synthesize model forecast cutoffs.
    """
    stamp = match.get("_verified_event_start_utc")
    receipt = match.get("_verified_start_receipt_id")
    if not isinstance(receipt, str) or not receipt.strip():
        raise SoccerCandidateUnavailable(
            "SOCCER_KICKOFF_UTC_EVIDENCE_MISSING", "independent UTC start receipt missing"
        )
    if not isinstance(stamp, str) or not stamp.strip():
        raise SoccerCandidateUnavailable(
            "SOCCER_KICKOFF_UTC_EVIDENCE_MISSING", "verified UTC timestamp missing"
        )
    try:
        instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SoccerCandidateUnavailable(
            "SOCCER_KICKOFF_UTC_INVALID", "verified kickoff timestamp malformed"
        ) from exc
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise SoccerCandidateUnavailable(
            "SOCCER_KICKOFF_UTC_INVALID", "naive kickoff is not verifiable UTC"
        )
    return instant.astimezone(timezone.utc)


def fetch_competition(code: str, *, seasons: tuple[str, ...] = SEASONS) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    matches: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for season in seasons:
        url = f"{BASE_URL}/{season}/{code}.json"
        response = requests.get(url, timeout=30)
        if response.status_code == 404:
            continue
        if response.status_code != 200:
            raise SoccerCandidateUnavailable("SOCCER_OPENFOOTBALL_HTTP_FAILED", f"{response.status_code}:{url}")
        digest = _hash_bytes(response.content)
        body = response.json()
        season_matches = body.get("matches") if isinstance(body, dict) else None
        if not isinstance(season_matches, list):
            raise SoccerCandidateUnavailable("SOCCER_OPENFOOTBALL_SCHEMA_INVALID", url)
        sources.append({"url": url, "sha256": digest, "season": season, "license": SOURCE_LICENSE})
        for raw in season_matches:
            if not isinstance(raw, dict) or _score(raw) is None:
                continue
            # Never copy reserved _verified_* keys from untrusted source JSON;
            # only a separate authenticated enrichment stage can add them.
            matches.append({
                "date": raw.get("date"), "time": raw.get("time"),
                "team1": raw.get("team1"), "team2": raw.get("team2"),
                "score": raw.get("score"), "round": raw.get("round"),
                "_season": season, "_source_sha256": digest, "_source_url": url,
            })
    if not matches:
        raise SoccerCandidateUnavailable("SOCCER_OPENFOOTBALL_EMPTY", code)
    return matches, sources


def _summary(history: list[dict[str, Any]], start: datetime):
    prior = [row for row in history if row["start"] < start]
    if len(prior) < 5:
        return None
    recent = prior[-10:]
    return {
        "points_per_game": sum(row["points"] for row in recent) / len(recent),
        "goal_diff": sum(row["goal_diff"] for row in recent) / len(recent),
        "win_rate": sum(1 for row in recent if row["points"] == 3) / len(recent),
        "draw_rate": sum(1 for row in recent if row["points"] == 1) / len(recent),
        "games_prior_log": math.log1p(len(prior)),
        "rest_days_capped": max(0.0, min(28.0, (start - prior[-1]["start"]).total_seconds() / 86400.0)),
        "prior_event_ids": [row["event_id"] for row in prior],
    }


def build_training_rows(matches: list[dict[str, Any]], *, competition: str) -> tuple[list[MulticlassTrainingRow], list[dict[str, Any]]]:
    ordered = sorted(matches, key=lambda row: (_event_time(row), str(row.get("team1") or ""), str(row.get("team2") or "")))
    histories: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rows: list[MulticlassTrainingRow] = []
    metadata: list[dict[str, Any]] = []
    for match in ordered:
        scored = _score(match)
        if scored is None:
            continue
        home, away = str(match.get("team1") or "").strip(), str(match.get("team2") or "").strip()
        if not home or not away:
            continue
        start = _event_time(match)
        hs, aws = _summary(histories[home], start), _summary(histories[away], start)
        home_goals, away_goals = scored
        event_id = _hash_json({"competition": competition, "date": start.isoformat(), "home": home, "away": away})[:32]
        if hs and aws:
            outcome = "HOME" if home_goals > away_goals else ("AWAY" if away_goals > home_goals else "DRAW")
            features = {
                "home_recent_points_per_game": hs["points_per_game"], "away_recent_points_per_game": aws["points_per_game"],
                "home_recent_goal_diff": hs["goal_diff"], "away_recent_goal_diff": aws["goal_diff"],
                "home_recent_win_rate": hs["win_rate"], "away_recent_win_rate": aws["win_rate"],
                "home_recent_draw_rate": hs["draw_rate"], "away_recent_draw_rate": aws["draw_rate"],
                "home_games_prior_log": hs["games_prior_log"], "away_games_prior_log": aws["games_prior_log"],
                "home_rest_days_capped": hs["rest_days_capped"], "away_rest_days_capped": aws["rest_days_capped"],
            }
            manifest = {
                "policy": SOURCE_POLICY_ID, "license": SOURCE_LICENSE, "competition": competition,
                "source_url": match["_source_url"], "source_sha256": match["_source_sha256"],
                "home_prior_event_ids": hs["prior_event_ids"], "away_prior_event_ids": aws["prior_event_ids"],
                "verified_start_utc": start.isoformat(),
                "verified_start_receipt_id": match["_verified_start_receipt_id"],
                "feature_as_of_kind": "HISTORICALLY_RECONSTRUCTED_NOT_ARCHIVED",
                "market_features_used": False, "outcome_space": ["HOME", "DRAW", "AWAY"],
            }
            manifest_sha = _hash_json(manifest)
            rows.append(MulticlassTrainingRow(
                event_id=f"{competition}:{event_id}", event_start_time=start.isoformat(),
                feature_as_of=(start - timedelta(seconds=1)).isoformat(), outcome=outcome,
                features=features, source_manifest_sha256=manifest_sha,
            ))
            metadata.append({"source_manifest": manifest})
        if home_goals == away_goals:
            hp = ap = 1
        elif home_goals > away_goals:
            hp, ap = 3, 0
        else:
            hp, ap = 0, 3
        histories[home].append({"event_id": event_id, "start": start, "points": hp, "goal_diff": home_goals - away_goals})
        histories[away].append({"event_id": event_id, "start": start, "points": ap, "goal_diff": away_goals - home_goals})
    if len(rows) < 500:
        raise SoccerCandidateUnavailable("SOCCER_CANDIDATE_SAMPLE_INSUFFICIENT", f"competition={competition};rows={len(rows)}")
    # Same-kickoff matches were walked in team-name order, but the multiclass
    # lifecycle requires (event_start_time, event_id) order. Features use only
    # strictly earlier matches and simultaneous matches never share a team, so
    # reordering ties leaves every row's features unchanged.
    order = sorted(range(len(rows)), key=lambda i: (rows[i].event_start_time, rows[i].event_id))
    return [rows[i] for i in order], [metadata[i] for i in order]


def _persist_rows(client: Any, competition: str, rows: list[MulticlassTrainingRow], metadata: list[dict[str, Any]]) -> None:
    try:
        require_aligned_fit_inputs(rows, metadata)
    except IdenticalRefreshError as exc:
        raise SoccerCandidateUnavailable(exc.code, str(exc)) from exc
    payloads = [{
        "sport": SPORT, "league": competition, "official_event_id": row.event_id,
        "event_start_time": row.event_start_time, "feature_as_of": row.feature_as_of,
        "feature_schema_version": FEATURE_SCHEMA_VERSION, "model_family": f"{MODEL_FAMILY}_{competition}",
        "features": dict(row.features), "outcome_json": {"outcome": row.outcome},
        "source_manifest": meta["source_manifest"], "source_manifest_sha256": row.source_manifest_sha256,
        "historical_reconstruction": True, "archived_pregame_snapshot": False,
        "market_features_used": False, "can_execute": False,
    } for row, meta in zip(rows, metadata)]
    try:
        payloads = payloads_excluding_identical_refreshes(
            client, payloads, outcome_conflict_code="SOCCER_TRAINING_ROW_OUTCOME_CONFLICT",
        )
    except IdenticalRefreshError as exc:
        raise SoccerCandidateUnavailable(exc.code, str(exc)) from exc
    for offset in range(0, len(payloads), 250):
        client.table("wow_d1_training_rows").upsert(
            payloads[offset:offset + 250],
            on_conflict="sport,official_event_id,feature_schema_version,source_manifest_sha256",
            ignore_duplicates=True,
        ).execute()


def train_and_persist_competition(client: Any, *, competition: str, code: str, training_code_sha: str) -> dict[str, Any]:
    matches, sources = fetch_competition(code)
    rows, metadata = build_training_rows(matches, competition=competition)
    family = f"{MODEL_FAMILY}_{competition}"
    try:
        rows, metadata = canonicalize_fit_rows_to_persisted_ledger(
            client, rows, metadata, sport=SPORT, league=competition,
            schema=FEATURE_SCHEMA_VERSION, model_family=family,
            outcome_json_for_row=lambda row: {"outcome": row.outcome},
            outcome_conflict_code="SOCCER_TRAINING_ROW_OUTCOME_CONFLICT",
        )
    except IdenticalRefreshError as exc:
        raise SoccerCandidateUnavailable(exc.code, str(exc)) from exc
    try:
        candidate = train_multiclass_candidate(
            rows, model_family=family, feature_names=FEATURE_NAMES,
            expected_classes=("HOME", "DRAW", "AWAY"), min_rows=500,
        )
    except MulticlassCandidateError as exc:
        raise SoccerCandidateUnavailable(exc.code, str(exc)) from exc
    _persist_rows(client, competition, rows, metadata)
    artifact = dict(candidate.artifact_payload)
    version = f"{family}_{candidate.dataset_hash[:16]}_{training_code_sha[:12]}"
    checksum = _hash_json(artifact)
    metrics = asdict(candidate.metrics) | {
        "research_screen_pass": candidate.research_screen_pass,
        "source_license": SOURCE_LICENSE, "market_features_used": False,
        "outcome_space": ["HOME", "DRAW", "AWAY"],
    }
    version = register_candidate_row(client, {
        "sport": SPORT, "league": competition, "market_family": MARKET_FAMILY,
        "model_family": family, "model_artifact_version": version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION, "source_policy_id": SOURCE_POLICY_ID,
        "training_dataset_hash": candidate.dataset_hash, "training_code_sha": training_code_sha,
        "artifact_checksum": checksum, "artifact_payload": artifact,
        "calibrator_payload": dict(candidate.calibrator_payload), "validation_metrics": metrics,
        "training_rows": candidate.metrics.train_n, "calibration_rows": candidate.metrics.calibration_n,
        "test_rows": candidate.metrics.test_n, "research_screen_pass": candidate.research_screen_pass,
        "source_review_status": "CC0_PUBLIC_DOMAIN_PROVENANCE_READY", "lifecycle_state": "CANDIDATE",
        "promoted": False, "active": False, "automatic_certification": False,
        "automatic_promotion": False, "probability_publishable": False, "can_execute": False,
    })
    return {
        "competition": competition, "model_artifact_version": version,
        "eligible_rows": len(rows), "source_assets": len(sources), "metrics": metrics,
        "research_screen_pass": candidate.research_screen_pass, "lifecycle_state": "CANDIDATE",
        "probability_publishable": False, "can_execute": False,
    }


def train_all(client: Any, *, training_code_sha: str) -> dict[str, Any]:
    code_sha = str(training_code_sha or "").strip().lower()
    if len(code_sha) < 7:
        raise SoccerCandidateUnavailable("SOCCER_TRAINING_CODE_SHA_REQUIRED", "training code SHA required")
    rows = [train_and_persist_competition(client, competition=name, code=code, training_code_sha=code_sha)
            for name, code in COMPETITIONS.items()]
    return {
        "ok": True, "code": "SOCCER_1X2_CANDIDATES_PERSISTED", "rows": rows,
        "research_screen_pass_n": sum(bool(row["research_screen_pass"]) for row in rows),
        "automatic_certification": False, "automatic_promotion": False,
        "probability_publishable": False, "can_execute": False,
    }


__all__ = ["CAN_EXECUTE", "COMPETITIONS", "FEATURE_SCHEMA_VERSION", "MODEL_FAMILY",
           "SOURCE_LICENSE", "SOURCE_POLICY_ID", "SoccerCandidateUnavailable", "build_training_rows",
           "fetch_competition", "train_all", "train_and_persist_competition"]
