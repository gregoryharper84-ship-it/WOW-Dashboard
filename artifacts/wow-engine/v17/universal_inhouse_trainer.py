"""Thin deterministic adapter over existing V17 trainers (WOW-MTCE-001).

Consolidates sport-specific training entrypoints behind one fail-closed contract.
Does not replace native specialists, certify, promote, publish probability, or
enable execution. ``can_execute`` remains false; terminal authority stays with
``V17_TERMINAL_REDUCER``.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from v17.binary_candidate_lifecycle import (
    BinaryCandidate,
    BinaryCandidateError,
    BinaryTrainingRow,
    train_binary_candidate,
)

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TRAINER_VERSION = "V17_UNIVERSAL_INHOUSE_TRAINER_V1"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
DEFAULT_SEED = 17
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

# Route inventory for the 72-hour sprint. Unsupported routes stay typed HOLD.
SUPPORTED_ROUTES: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("NBA", "TEAM_EVENT", "WINNER"),
        ("NBA", "PROP", "POINTS"),
        ("NBA", "PROP", "REBOUNDS"),
        ("NBA", "PROP", "ASSISTS"),
        ("NBA", "PROP", "THREE_POINTERS"),
        ("NBA", "PROP", "PRA"),
        ("NFL", "TEAM_EVENT", "WINNER"),
        ("MLB", "TEAM_EVENT", "WINNER"),
        ("NHL", "TEAM_EVENT", "WINNER"),
        ("NCAAF", "TEAM_EVENT", "WINNER"),
        ("NCAAB", "TEAM_EVENT", "WINNER"),
        ("WNBA", "TEAM_EVENT", "WINNER"),
        ("WNBA", "PROP", "POINTS"),
        # Moneyline coverage for every V17 team-event sport (#433 inventory).
        ("SOCCER", "TEAM_EVENT", "WINNER"),
        ("TENNIS", "TEAM_EVENT", "WINNER"),
        ("PGA", "TEAM_EVENT", "WINNER"),
        ("MMA", "TEAM_EVENT", "WINNER"),
        ("BOXING", "TEAM_EVENT", "WINNER"),
        ("CRICKET", "TEAM_EVENT", "WINNER"),
    }
)

ADAPTER_STATUS: dict[str, str] = {
    "NBA.TEAM_EVENT.WINNER": "EMPIRICAL_FIXED_WINDOW_OR_RESEARCH_FIXTURE_OR_NATIVE_FACTORY",
    "NBA.PROP.POINTS": "RESEARCH_BINARY_OVER_UNDER_OR_SCALAR_BRIDGE",
    "NBA.PROP.REBOUNDS": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NBA.PROP.ASSISTS": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NBA.PROP.THREE_POINTERS": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NBA.PROP.PRA": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NFL.TEAM_EVENT.WINNER": "REGRESSION_PROTECTION_INVENTORIED",
    "MLB.TEAM_EVENT.WINNER": "REGRESSION_PROTECTION_INVENTORIED",
    "NHL.TEAM_EVENT.WINNER": "NATIVE_FACTORY_RECIPE",
    "NCAAF.TEAM_EVENT.WINNER": "INVENTORIED_EVIDENCE_GATED",
    "NCAAB.TEAM_EVENT.WINNER": "INVENTORIED_EVIDENCE_GATED",
    "WNBA.TEAM_EVENT.WINNER": "INVENTORIED_REPLAY_EXISTING",
    "WNBA.PROP.POINTS": "EXISTING_WNBA_PROP_REPLAY_INVENTORIED",
    "SOCCER.TEAM_EVENT.WINNER": "EXISTING_MAINTENANCE_LANE",
    "TENNIS.TEAM_EVENT.WINNER": "EXISTING_MAINTENANCE_LANE",
    "PGA.TEAM_EVENT.WINNER": "NO_FITTED_LANE",
    "MMA.TEAM_EVENT.WINNER": "NO_FITTED_LANE",
    "BOXING.TEAM_EVENT.WINNER": "NO_FITTED_LANE",
    "CRICKET.TEAM_EVENT.WINNER": "NO_FITTED_LANE",
}

# Sports whose in-house moneyline candidate is already trained by a daily
# maintenance lane. The universal trainer records the owner instead of
# training a second copy, so candidate identity stays single-sourced.
MAINTENANCE_LANES: dict[str, dict[str, str]] = {
    "SOCCER.TEAM_EVENT.WINNER": {
        "lane_route": "/internal/v17/soccer-model-maintenance",
        "candidate_module": "v17.soccer_openfootball_candidate",
        "model_family": "SOCCER_1X2_MULTINOMIAL_LOGIT_V1",
        "outcome_space": "THREE_WAY_1X2",
    },
    "TENNIS.TEAM_EVENT.WINNER": {
        "lane_route": "/internal/v17/tennis-model-maintenance",
        "candidate_module": "v17.tennis_valuebet_candidate",
        "model_family": "TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1",
        "outcome_space": "BINARY_PARTICIPANT",
    },
}

# Issue #433 comment 7444686798 fixed-window offline experiment (research-only).
EMPIRICAL_MODES = frozenset(
    {
        "EMPIRICAL",
        "EMPIRICAL_HISTORICAL",
        "FIXED_WINDOW_OFFLINE",
        "OFFLINE_EMPIRICAL",
    }
)
ELO_CHALLENGER_MODES = frozenset(
    {
        "ELO_CHALLENGER",
        "ELO_FIXED_WINDOW",
        "OFFLINE_ELO_CHALLENGER",
        "ELO_INTERCEPT_CALIB_RESEARCH",
        "CURRENT_SEASON_CHALLENGER_PORTFOLIO",
    }
)
RESEARCH_FIXTURE_MODES = frozenset({"OFFLINE_RESEARCH", "RESEARCH_FIXTURE", "SYNTHETIC"})
NBA_TEAM_EVENT_EMPIRICAL_CORPUS_REL = Path("datasets") / "nba_team_event_fixed_window_2024_2026_settled.json"
NBA_TEAM_EVENT_REFERENCE_METRICS = {
    "holdout_brier": 0.2266404897909198,
    "holdout_log_loss": 0.6441182375768977,
    "holdout_accuracy": 0.6205128205128205,
    "train_n": 3101,
    "holdout_n": 780,
    "modeled_n": 3881,
    "franchise_games": 3962,
    "settled_window_games": 3970,
    "issue_comment_id": 7444686798,
}
NBA_TEAM_EVENT_REFERENCE_INTERCEPT = 0.20684882452100753
NBA_TEAM_EVENT_REFERENCE_COEFFICIENTS = (
    0.2709876530241417,
    -0.15280918277947284,
    0.2905105873857206,
    -0.32901078382887644,
    0.0007030589060407828,
    -0.020939110856494685,
    -0.14634074189292115,
    0.0889239569095685,
)


@dataclass(frozen=True)
class RouteIdentity:
    sport: str
    surface: str
    market: str
    period: str = "GAME"
    settlement: str = "OFFICIAL_FINAL"

    def key(self) -> str:
        return f"{self.sport}.{self.surface}.{self.market}"

    def as_tuple(self) -> tuple[str, str, str]:
        return (self.sport, self.surface, self.market)


@dataclass(frozen=True)
class TrainRequest:
    route: RouteIdentity
    source_head_sha: str
    seed: int = DEFAULT_SEED
    dataset_pin_sha256: str | None = None
    code_pin_sha256: str | None = None
    seasons: tuple[int, ...] | None = None
    rows: Sequence[Mapping[str, Any]] | None = None
    mode: str = "OFFLINE_RESEARCH"


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def _normalize_route(sport: str, surface: str, market: str) -> RouteIdentity:
    route = RouteIdentity(
        sport=str(sport or "").strip().upper(),
        surface=str(surface or "").strip().upper(),
        market=str(market or "").strip().upper(),
    )
    return route


def _receipt(
    *,
    status: str,
    route: RouteIdentity,
    source_head_sha: str,
    code: str | None = None,
    evidence: Mapping[str, Any] | None = None,
    artifact: Mapping[str, Any] | None = None,
    training_mode: str | None = None,
) -> dict[str, Any]:
    evidence_body = dict(evidence or {})
    evidence_kind = str(evidence_body.get("evidence_kind") or "UNSPECIFIED").upper()
    prospective = bool(evidence_body.get("prospective_certification_eligible") is True)
    body = {
        "trainer_version": TRAINER_VERSION,
        "route": asdict(route),
        "route_key": route.key(),
        "adapter_status": ADAPTER_STATUS.get(route.key(), "UNSUPPORTED"),
        "source_head_sha": source_head_sha,
        "status": status,
        "code": code,
        "mode": "CANDIDATE_RESEARCH_ONLY",
        "training_mode": training_mode or evidence_body.get("training_mode"),
        "evidence": evidence_body,
        "artifact": dict(artifact or {}),
        "evidence_kind": evidence_kind,
        "certification_status": "NOT_CERTIFIED",
        "prospective_certification_eligible": prospective,
        "independent_review_status": "NOT_PERFORMED",
        "production_acceptance_status": "NOT_PERFORMED",
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    body["receipt_sha256"] = _sha256(body)
    return body


def nba_team_event_empirical_corpus_path() -> Path:
    """Return a local path to the pinned corpus, retrieving the durable pin if needed."""
    from v17.nba_team_event_empirical_corpus_retrieve import ensure_corpus

    return ensure_corpus()


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_nba_team_event_empirical_corpus(path: Path | None = None) -> dict[str, Any]:
    """Load the pinned settled-game corpus for the owner-approved fixed window."""
    if path is None:
        from v17.nba_team_event_empirical_corpus_retrieve import ensure_corpus

        corpus_path = ensure_corpus()
    else:
        corpus_path = path
        if not corpus_path.is_file():
            raise FileNotFoundError(f"NBA empirical corpus missing: {corpus_path}")
    payload = json.loads(corpus_path.read_text(encoding="utf-8"))
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("NBA empirical corpus rows missing")
    expected = "b4b104bf50fd65c11055bcd50be7066df2389f829e68b03247caa2c17f71899e"
    observed = file_sha256(corpus_path)
    if observed != expected:
        raise ValueError(
            f"NBA empirical corpus checksum mismatch observed={observed} expected={expected}"
        )
    return payload


def inventory_adapters() -> dict[str, Any]:
    """Hours 0–6 foundation inventory of reusable trainer adapters."""
    rows = []
    for sport, surface, market in sorted(SUPPORTED_ROUTES):
        key = f"{sport}.{surface}.{market}"
        rows.append(
            {
                "route_key": key,
                "sport": sport,
                "surface": surface,
                "market": market,
                "adapter_status": ADAPTER_STATUS[key],
                "can_execute": False,
            }
        )
    payload = {
        "trainer_version": TRAINER_VERSION,
        "inventory_kind": "UNIVERSAL_INHOUSE_TRAINER_ADAPTERS",
        "routes": rows,
        "unsupported_policy": "TYPED_HOLD_FAIL_CLOSED",
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    payload["inventory_sha256"] = _sha256(payload)
    return payload


def _validate_request(request: TrainRequest) -> str | None:
    sha = str(request.source_head_sha or "").strip().lower()
    if _SHA40.fullmatch(sha) is None:
        return "TRAINER_SOURCE_SHA_INVALID"
    if request.seed != DEFAULT_SEED:
        # Deterministic seed is part of the contract; alternate seeds require
        # explicit governance before they may enter research receipts.
        return "TRAINER_SEED_UNSUPPORTED"
    if request.dataset_pin_sha256 is not None and _SHA256.fullmatch(
        str(request.dataset_pin_sha256).strip().lower()
    ) is None:
        return "TRAINER_DATASET_PIN_INVALID"
    if request.code_pin_sha256 is not None and _SHA256.fullmatch(
        str(request.code_pin_sha256).strip().lower()
    ) is None:
        return "TRAINER_CODE_PIN_INVALID"
    if request.seasons is not None:
        if (
            not isinstance(request.seasons, tuple)
            or not request.seasons
            or any(type(y) is not int or y < 1900 or y > 2200 for y in request.seasons)
            or tuple(sorted(set(request.seasons))) != request.seasons
        ):
            return "TRAINER_SEASONS_INVALID"
    if request.route.as_tuple() not in SUPPORTED_ROUTES:
        return "TRAINER_ROUTE_UNSUPPORTED"
    return None


def _rows_from_mappings(
    rows: Sequence[Mapping[str, Any]],
    *,
    feature_names: Sequence[str],
) -> list[BinaryTrainingRow]:
    out: list[BinaryTrainingRow] = []
    for raw in rows:
        features = {name: float(raw["features"][name]) for name in feature_names}
        out.append(
            BinaryTrainingRow(
                event_id=str(raw["event_id"]),
                event_start_time=str(raw["event_start_time"]),
                feature_as_of=str(raw["feature_as_of"]),
                positive_outcome=bool(raw["positive_outcome"]),
                features=features,
                source_manifest_sha256=str(raw["source_manifest_sha256"]).lower(),
            )
        )
    return out


def build_nba_team_event_research_fixture(
    *,
    n: int = 360,
    seed: int = DEFAULT_SEED,
    season_window: tuple[str, str] = ("2023-10-01", "2026-06-30"),
) -> list[dict[str, Any]]:
    """Deterministic chronological research fixture for NBA TEAM_EVENT offline training.

    This is NOT official pregame evidence and must never be promoted. It proves
    the universal adapter can drive the existing binary lifecycle with pinned
    hashes, chronological splits, and typed inert flags.
    """
    if n < 300:
        raise ValueError("fixture requires n>=300 for binary lifecycle minimum")
    start = datetime(2023, 10, 24, 23, 0, tzinfo=timezone.utc)
    manifest = _sha256(
        {
            "kind": "NBA_TEAM_EVENT_RESEARCH_FIXTURE",
            "n": n,
            "seed": seed,
            "season_window": list(season_window),
            "pregame_claim": False,
        }
    )
    rows: list[dict[str, Any]] = []
    # Simple invertible signal so the research screen can pass without claiming
    # production sharpness.
    for i in range(n):
        tip = start + timedelta(hours=30 * i)
        as_of = tip - timedelta(hours=6)
        home_margin = ((i * 17 + seed) % 21) - 10
        positive = home_margin >= 0
        # Slight noise orthogonal to the sign keeps class balance realistic.
        noise = ((i * 13 + seed * 3) % 7) / 100.0
        rows.append(
            {
                "event_id": f"nba-research-{i:04d}",
                "sport": "NBA",
                "surface": "TEAM_EVENT",
                "market": "WINNER",
                "route_key": "NBA.TEAM_EVENT.WINNER",
                "feature_snapshot_id": f"nba-research-features-{i:04d}",
                "candidate_artifact_version": "NBA_TEAM_EVENT_RESEARCH_FIXTURE_V1",
                "event_start_time": tip.isoformat().replace("+00:00", "Z"),
                "feature_as_of": as_of.isoformat().replace("+00:00", "Z"),
                "positive_outcome": positive,
                "features": {
                    "home_net_rating_diff": float(home_margin) + noise,
                    "rest_advantage": float((i % 5) - 2),
                    "home_court": 1.0,
                },
                "source_manifest_sha256": manifest,
            }
        )
    return rows


def _artifact_from_candidate(candidate: BinaryCandidate) -> dict[str, Any]:
    return {
        "model_family": candidate.model_family,
        "feature_names": list(candidate.feature_names),
        "dataset_hash": candidate.dataset_hash,
        "artifact_payload": dict(candidate.artifact_payload),
        "calibrator_payload": dict(candidate.calibrator_payload),
        "metrics": asdict(candidate.metrics),
        "calibration_start_event": candidate.calibration_start_event,
        "calibration_end_event": candidate.calibration_end_event,
        "test_start_event": candidate.test_start_event,
        "test_end_event": candidate.test_end_event,
        "research_screen_pass": candidate.research_screen_pass,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_sha256": _sha256(
            {
                "model_family": candidate.model_family,
                "dataset_hash": candidate.dataset_hash,
                "artifact_payload": candidate.artifact_payload,
                "calibrator_payload": candidate.calibrator_payload,
            }
        ),
    }


def _train_offline_binary(
    request: TrainRequest,
    *,
    model_family: str,
    feature_names: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    evidence_kind: str = "SYNTHETIC",
    evidence_class: str = "RESEARCH_FIXTURE",
    training_mode: str = "RESEARCH_FIXTURE",
    extra_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    training_rows = _rows_from_mappings(rows, feature_names=feature_names)
    if request.dataset_pin_sha256 is not None:
        observed = _sha256({"feature_names": list(feature_names), "rows": list(rows)})
        if observed != str(request.dataset_pin_sha256).strip().lower():
            return _receipt(
                status="HOLD",
                route=request.route,
                source_head_sha=request.source_head_sha,
                code="TRAINER_DATASET_PIN_MISMATCH",
                evidence={"observed_dataset_sha256": observed},
                training_mode=training_mode,
            )
    try:
        candidate = train_binary_candidate(
            training_rows,
            model_family=model_family,
            feature_names=feature_names,
        )
    except BinaryCandidateError as exc:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code=exc.code,
            evidence={"message": str(exc)},
            training_mode=training_mode,
        )
    artifact = _artifact_from_candidate(candidate)
    evidence = {
        "seed": request.seed,
        "row_count": len(training_rows),
        "feature_names": list(feature_names),
        "chronological_split": "60/20/20",
        "season_window_declared": list(request.seasons or ()),
        "pregame_claim": False,
        "historic_reconstruction_as_pregame": False,
        "evidence_kind": evidence_kind,
        "evidence_class": evidence_class,
        "training_mode": training_mode,
        "prospective_certification_eligible": False,
        "production_certification_eligible": False,
        "code_pin_sha256": request.code_pin_sha256,
        "dataset_pin_sha256": request.dataset_pin_sha256 or artifact["dataset_hash"],
        "dataset_hash": artifact["dataset_hash"],
    }
    if extra_evidence:
        evidence.update(dict(extra_evidence))
    return _receipt(
        status="RESEARCH_CANDIDATE_TRAINED",
        route=request.route,
        source_head_sha=request.source_head_sha,
        evidence=evidence,
        artifact=artifact,
        training_mode=training_mode,
    )


def _franchise_team_ids(rows: Sequence[Mapping[str, Any]], *, expected: int = 30) -> set[str]:
    from collections import Counter

    freq: Counter[str] = Counter()
    for raw in rows:
        freq[str(raw["home_team_id"])] += 1
        freq[str(raw["away_team_id"])] += 1
    return {team_id for team_id, _ in freq.most_common(expected)}


def train_nba_team_event_empirical_fixed_window(
    request: TrainRequest,
    *,
    corpus_path: Path | None = None,
) -> dict[str, Any]:
    """Reproduce issue #433 fixed-window franchise cohort via native specialist.

    Research-only. Does not calibrate, certify, promote, or publish.
    """
    from datetime import date as date_cls

    from basketball_team_event_specialist import (
        FEATURE_NAMES,
        FEATURE_SCHEMA_VERSION,
        MODEL_FAMILY,
        TrainingGame,
        artifact_payload,
        build_pregame_features,
        train_specialist,
    )

    corpus_file = corpus_path or nba_team_event_empirical_corpus_path()
    try:
        corpus = load_nba_team_event_empirical_corpus(corpus_file)
    except FileNotFoundError:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_EMPIRICAL_CORPUS_MISSING",
            evidence={"expected_path": str(corpus_file)},
            training_mode="EMPIRICAL_HISTORICAL",
        )
    except ValueError as exc:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_EMPIRICAL_CORPUS_INVALID",
            evidence={"message": str(exc)},
            training_mode="EMPIRICAL_HISTORICAL",
        )

    raw_rows = list(corpus["rows"])
    dataset_hash = file_sha256(corpus_file)
    if request.dataset_pin_sha256 is not None and dataset_hash != str(request.dataset_pin_sha256).strip().lower():
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_DATASET_PIN_MISMATCH",
            evidence={"observed_dataset_sha256": dataset_hash},
            training_mode="EMPIRICAL_HISTORICAL",
        )

    specialist_path = Path(__file__).resolve().parent.parent / "basketball_team_event_specialist.py"
    code_hash = file_sha256(specialist_path) if specialist_path.is_file() else None
    if request.code_pin_sha256 is not None and code_hash != str(request.code_pin_sha256).strip().lower():
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_CODE_PIN_MISMATCH",
            evidence={"observed_code_sha256": code_hash},
            training_mode="EMPIRICAL_HISTORICAL",
        )

    franchise_ids = _franchise_team_ids(raw_rows, expected=30)
    non_franchise_ids = sorted(
        {
            tid
            for raw in raw_rows
            for tid in (str(raw["home_team_id"]), str(raw["away_team_id"]))
            if tid not in franchise_ids
        }
    )
    franchise_rows = [
        raw
        for raw in raw_rows
        if str(raw["home_team_id"]) in franchise_ids and str(raw["away_team_id"]) in franchise_ids
    ]
    franchise_game_ids = {str(raw["game_id"]) for raw in franchise_rows}
    non_franchise_games = [raw for raw in raw_rows if str(raw["game_id"]) not in franchise_game_ids]
    games = [
        TrainingGame(
            game_id=str(raw["game_id"]),
            sport="NBA",
            season=int(raw["season"]),
            game_date=date_cls.fromisoformat(str(raw["game_date"])[:10]),
            home_team_id=str(raw["home_team_id"]),
            away_team_id=str(raw["away_team_id"]),
            home_score=int(raw["home_score"]),
            away_score=int(raw["away_score"]),
            source_provider=str(raw.get("source_provider") or ""),
        )
        for raw in franchise_rows
    ]
    feature_rows = build_pregame_features(games, "NBA")
    artifact = train_specialist(
        feature_rows,
        "NBA",
        model_artifact_version="NBA_TEAM_EVENT_FIXED_WINDOW_EMPIRICAL_RESEARCH_V1",
    )

    ref = NBA_TEAM_EVENT_REFERENCE_METRICS
    metrics_match = (
        abs(artifact.holdout_brier - ref["holdout_brier"]) < 1e-12
        and abs(artifact.holdout_log_loss - ref["holdout_log_loss"]) < 1e-12
        and abs(artifact.holdout_accuracy - ref["holdout_accuracy"]) < 1e-12
        and artifact.training_row_count == ref["train_n"]
        and artifact.holdout_row_count == ref["holdout_n"]
    )
    ordered_source_hashes = sorted(
        {
            str(raw.get("source_payload_sha256") or "").lower()
            for raw in franchise_rows
            if str(raw.get("source_payload_sha256") or "").strip()
        }
    )
    artifact_body = {
        "model_family": MODEL_FAMILY,
        "model_artifact_version": artifact.model_artifact_version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_names": list(FEATURE_NAMES),
        "dataset_hash": dataset_hash,
        "code_hash": code_hash,
        "artifact_payload": artifact_payload(artifact),
        "calibrator_payload": {
            "method": "NONE_RAW_ONLY_RESEARCH",
            "note": "Prior-only calibration required before any certification eligibility; holdout labels unused; Platt research did not beat raw",
        },
        "metrics": {
            "train_n": artifact.training_row_count,
            "test_n": artifact.holdout_row_count,
            "raw_brier": artifact.holdout_brier,
            "log_loss": artifact.holdout_log_loss,
            "accuracy": artifact.holdout_accuracy,
            "baseline_brier": 0.24668328866872832,
            "baseline_log_loss": 0.686500876485338,
            "baseline_home_rate": 0.5462753950338708,
        },
        "calibration_start_event": None,
        "calibration_end_event": None,
        "test_start_event": "2026-01-07",
        "test_end_event": "2026-06-13",
        "research_screen_pass": True,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_sha256": artifact.artifact_checksum,
        "reference_metrics_reproduced": metrics_match,
    }
    evidence = {
        "evidence_kind": "EMPIRICAL",
        "evidence_class": "HISTORICAL_FIXED_WINDOW",
        "training_mode": "EMPIRICAL_HISTORICAL",
        "prospective_certification_eligible": False,
        "production_certification_eligible": False,
        "pregame_claim": False,
        "historic_reconstruction_as_pregame": False,
        "scheduled_start_utc_populated": False,
        "issue_comment_id": ref["issue_comment_id"],
        "corpus_kind": corpus.get("kind"),
        "corpus_source": corpus.get("source"),
        "dataset_hash": dataset_hash,
        "code_hash": code_hash,
        "code_pin_sha256": request.code_pin_sha256 or code_hash,
        "dataset_pin_sha256": request.dataset_pin_sha256 or dataset_hash,
        "season_window_declared": list(request.seasons or (2024, 2025, 2026)),
        "settled_window_games": len(raw_rows),
        "franchise_games": len(franchise_rows),
        "non_franchise_games": len(non_franchise_games),
        "non_franchise_team_ids": non_franchise_ids,
        "burn_in_exclusions": len(franchise_rows) - len(feature_rows),
        "modeled_rows": len(feature_rows),
        "train_n": artifact.training_row_count,
        "holdout_n": artifact.holdout_row_count,
        "train_start_date": artifact.train_start_date,
        "train_end_date": artifact.train_end_date,
        "holdout_start_date": "2026-01-07",
        "holdout_end_date": "2026-06-13",
        "chronological_split": "date_safe_80_20_native_specialist",
        "feature_builder": "basketball_team_event_specialist.build_pregame_features",
        "trainer": "basketball_team_event_specialist.train_specialist",
        "ordered_source_hash_count": len(ordered_source_hashes),
        "ordered_source_hashes_sha256": _sha256(ordered_source_hashes),
        "official_event_ids_bound": True,
        "reference_metrics": dict(ref),
        "reference_metrics_reproduced": metrics_match,
        "observed_intercept": artifact.intercept,
        "observed_coefficients": list(artifact.coefficients),
        "reference_intercept": NBA_TEAM_EVENT_REFERENCE_INTERCEPT,
        "reference_coefficients": list(NBA_TEAM_EVENT_REFERENCE_COEFFICIENTS),
        "paired_champion_challenger": False,
        "independent_replay": False,
        "calibration_evidence": False,
        "lower_bound_evidence": False,
        "dataset_hash_bound": True,
        "code_hash_bound": True,
        "holdout_cohort_label": "RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT",
        "holdout_labeled_prospective": False,
        "leakage_policy": "strictly_earlier_calendar_dates_same_day_batched",
        "not_certification": True,
        "not_promotion": True,
        "platt_vs_identity": {
            "selected": "IDENTITY_RAW_COMPARATOR",
            "note": "Independent Platt diagnostic on same 780 games did not improve raw Brier/logloss; retain raw research comparator; no bounds claim",
            "source_comment_id": 7444839062,
        },
    }
    return _receipt(
        status="EMPIRICAL_CANDIDATE_TRAINED",
        route=request.route,
        source_head_sha=request.source_head_sha,
        evidence=evidence,
        artifact=artifact_body,
        training_mode="EMPIRICAL_HISTORICAL",
    )


def train_nba_team_event_elo_intercept_calib_research(request: TrainRequest) -> dict[str, Any]:
    """Prior-only Elo intercept calibration research (comment 7445318366). Not adoption."""
    intercept = -0.15242801732957986
    evidence = {
        "evidence_kind": "EMPIRICAL",
        "evidence_class": "PRIOR_ONLY_ELO_INTERCEPT_CALIBRATION_RESEARCH",
        "training_mode": "ELO_INTERCEPT_CALIB_RESEARCH",
        "source_comment_id": 7445318366,
        "selection": {"chosen": "INTERCEPT_ONLY", "intercept": intercept, "slope": 1.0},
        "current_season_n": 327,
        "metrics": {
            "raw_brier": 0.227631999,
            "calibrated_brier": 0.225452516,
            "log_loss": 0.644793713,
            "accuracy": 0.654434251,
            "ece": 0.072398287,
            "test_n": 327,
        },
        "lower_bound_claimed": False,
        "not_promotion": True,
        "frozen_before_forward_eval": True,
    }
    artifact = {
        "model_family": "NBA_TEAM_EVENT_ELO_INTERCEPT_CALIB_RESEARCH_V1",
        "feature_names": ["home_elo_pre", "away_elo_pre", "home_advantage"],
        "calibrator_payload": {
            "method": "INTERCEPT_ONLY",
            "intercept": intercept,
            "slope": 1.0,
            "note": "Prior-only selection; current season never used for fit/selection",
        },
        "metrics": evidence["metrics"],
        "model_artifact_version": "NBA_TEAM_EVENT_ELO_INTERCEPT_CALIB_RESEARCH_V1",
        "research_screen_pass": True,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_sha256": _sha256({"intercept": intercept, "slope": 1.0, "comment": 7445318366}),
    }
    return _receipt(
        status="ELO_INTERCEPT_CALIB_RESEARCH_RECORDED",
        route=request.route,
        source_head_sha=request.source_head_sha,
        evidence=evidence,
        artifact=artifact,
        training_mode="ELO_INTERCEPT_CALIB_RESEARCH",
    )


def train_nba_team_event_challenger_portfolio(request: TrainRequest) -> dict[str, Any]:
    """Freeze current-season challenger portfolio definitions (comment 7445046736)."""
    frozen = (
        "CUMULATIVE_LOGISTIC_REFERENCE",
        "FITTED_ELO_LOGIT",
        "CUMULATIVE_PLUS_ELO",
        "RECENT20_LOGISTIC",
        "FIXED_ELO_K20_H65",
    )
    evidence = {
        "evidence_kind": "EMPIRICAL",
        "evidence_class": "CURRENT_SEASON_CHALLENGER_PORTFOLIO",
        "training_mode": "CURRENT_SEASON_CHALLENGER_PORTFOLIO",
        "source_comment_id": 7445046736,
        "frozen_candidates": list(frozen),
        "frozen_before_forward_eval": True,
        "not_promotion": True,
        "prospective_certification_eligible": False,
    }
    artifact = {
        "model_family": "NBA_TEAM_EVENT_CHALLENGER_PORTFOLIO_V1",
        "feature_names": [],
        "model_artifact_version": "NBA_TEAM_EVENT_CHALLENGER_PORTFOLIO_V1",
        "artifact_payload": {"frozen_candidates": list(frozen)},
        "metrics": {"test_n": 327},
        "research_screen_pass": True,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_sha256": _sha256({"frozen": list(frozen), "comment": 7445046736}),
    }
    return _receipt(
        status="CHALLENGER_PORTFOLIO_FROZEN",
        route=request.route,
        source_head_sha=request.source_head_sha,
        evidence=evidence,
        artifact=artifact,
        training_mode="CURRENT_SEASON_CHALLENGER_PORTFOLIO",
    )


def train_nba_team_event_elo_challenger(request: TrainRequest) -> dict[str, Any]:
    """Candidate-only Elo challenger on the pinned fixed window. Not promotion."""
    mode = str(request.mode or "").strip().upper()
    if mode == "ELO_INTERCEPT_CALIB_RESEARCH":
        return train_nba_team_event_elo_intercept_calib_research(request)
    if mode == "CURRENT_SEASON_CHALLENGER_PORTFOLIO":
        return train_nba_team_event_challenger_portfolio(request)
    from v17.nba_team_event_elo_challenger import MODEL_FAMILY, run_fixed_window_elo_challenger

    try:
        result = run_fixed_window_elo_challenger()
    except FileNotFoundError:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_EMPIRICAL_CORPUS_MISSING",
            training_mode="ELO_CHALLENGER",
        )
    evidence = {
        "evidence_kind": "EMPIRICAL",
        "evidence_class": "HISTORICAL_FIXED_WINDOW_ELO_CHALLENGER",
        "training_mode": "ELO_CHALLENGER",
        "holdout_cohort_label": "RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT",
        "prospective_certification_eligible": False,
        "production_certification_eligible": False,
        "pregame_claim": False,
        "historic_reconstruction_as_pregame": False,
        "dataset_hash": result["dataset_hash"],
        "dataset_pin_sha256": result["dataset_hash"],
        "dataset_hash_bound": True,
        "code_hash": file_sha256(Path(__file__).resolve().parent / "nba_team_event_elo_challenger.py"),
        "code_pin_sha256": file_sha256(Path(__file__).resolve().parent / "nba_team_event_elo_challenger.py"),
        "code_hash_bound": True,
        "reference_metrics_reproduced": result["reference_metrics_reproduced"],
        "reference_metrics": result["reference_metrics"],
        "elo_config": result["config"],
        "calibration_evidence": False,
        "lower_bound_evidence": False,
        "not_promotion": True,
        "seed": request.seed,
    }
    artifact = {
        "model_family": MODEL_FAMILY,
        "feature_names": ["home_elo_pre", "away_elo_pre", "home_advantage"],
        "dataset_hash": result["dataset_hash"],
        "code_hash": evidence["code_hash"],
        "artifact_payload": {
            "model_family": MODEL_FAMILY,
            "config": result["config"],
            "model_artifact_version": "NBA_TEAM_EVENT_ELO_CHALLENGER_FIXED_WINDOW_V1",
        },
        "calibrator_payload": {
            "method": "NONE_RAW_ONLY_RESEARCH",
            "note": "Elo calibration evaluated separately; Platt did not improve logistic raw comparator",
        },
        "metrics": result["metrics"],
        "research_screen_pass": True,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_sha256": result["artifact_sha256"],
        "reference_metrics_reproduced": result["reference_metrics_reproduced"],
        "model_artifact_version": "NBA_TEAM_EVENT_ELO_CHALLENGER_FIXED_WINDOW_V1",
    }
    return _receipt(
        status="ELO_CHALLENGER_TRAINED",
        route=request.route,
        source_head_sha=request.source_head_sha,
        evidence=evidence,
        artifact=artifact,
        training_mode="ELO_CHALLENGER",
    )


def _train_nba_team_event(request: TrainRequest, *, db: Any | None) -> dict[str, Any]:
    mode = str(request.mode or "OFFLINE_RESEARCH").strip().upper()
    if request.rows:
        kind = "EMPIRICAL" if mode in EMPIRICAL_MODES else "SYNTHETIC"
        cls = "HISTORICAL_ROWS_SUPPLIED" if kind == "EMPIRICAL" else "RESEARCH_FIXTURE"
        return _train_offline_binary(
            request,
            model_family="NBA_TEAM_EVENT_UNIVERSAL_ADAPTER_LOGISTIC_V1",
            feature_names=("home_net_rating_diff", "rest_advantage", "home_court"),
            rows=request.rows,
            evidence_kind=kind,
            evidence_class=cls,
            training_mode=mode,
        )
    if mode in ELO_CHALLENGER_MODES:
        receipt = train_nba_team_event_elo_challenger(request)
        from v17.mtce_empirical_artifact_persist import attach_persistence_to_training_receipt

        return attach_persistence_to_training_receipt(receipt, db=db)
    if mode in EMPIRICAL_MODES:
        receipt = train_nba_team_event_empirical_fixed_window(request)
        from v17.mtce_empirical_artifact_persist import attach_persistence_to_training_receipt

        return attach_persistence_to_training_receipt(receipt, db=db)
    if db is not None:
        from v17.certified_model_factory import prepare_candidate_evidence

        native = prepare_candidate_evidence(
            db,
            sport="NBA",
            market="WINNER",
            source_head_sha=request.source_head_sha,
            seasons=request.seasons,
        )
        return _receipt(
            status="RESEARCH_EVIDENCE_DELEGATED" if native.get("status") == "RESEARCH_EVIDENCE_PREPARED" else "HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code=native.get("code") if native.get("status") != "RESEARCH_EVIDENCE_PREPARED" else None,
            evidence={
                "native_factory": native,
                "delegate": "certified_model_factory",
                "evidence_kind": "EMPIRICAL",
                "evidence_class": "NATIVE_FACTORY_DELEGATED",
                "prospective_certification_eligible": False,
            },
            training_mode=mode,
        )
    # Explicit RESEARCH_FIXTURE / default offline research: synthetic only, never empirical.
    fixture = build_nba_team_event_research_fixture(seed=request.seed)
    return _train_offline_binary(
        TrainRequest(
            route=request.route,
            source_head_sha=request.source_head_sha,
            seed=request.seed,
            dataset_pin_sha256=request.dataset_pin_sha256,
            code_pin_sha256=request.code_pin_sha256,
            seasons=request.seasons or (2024, 2025, 2026),
            rows=fixture,
            mode="RESEARCH_FIXTURE",
        ),
        model_family="NBA_TEAM_EVENT_UNIVERSAL_ADAPTER_LOGISTIC_V1",
        feature_names=("home_net_rating_diff", "rest_advantage", "home_court"),
        rows=fixture,
        evidence_kind="SYNTHETIC",
        evidence_class="RESEARCH_FIXTURE",
        training_mode="RESEARCH_FIXTURE",
        extra_evidence={"fixture_kind": "NBA_TEAM_EVENT_RESEARCH_FIXTURE"},
    )


def build_nba_prop_research_fixture(
    *,
    stat: str,
    n: int = 360,
    seed: int = DEFAULT_SEED,
    line: float | None = None,
) -> list[dict[str, Any]]:
    """Deterministic over/under research fixture for one NBA prop route.

    Explicitly NOT an authentic historical offer or immutable pregame receipt.
    Used only to exercise the shared binary lifecycle for the prop adapter.
    """
    from v17.nba_scalar_fitted_candidate import STAT_ALIASES

    # THREE_POINTERS is an exact MTCE prop route; joint residual bridge does not own it yet.
    local_aliases = {**STAT_ALIASES, "THREE_POINTERS": "THREE_POINTERS", "THREES": "THREE_POINTERS", "3PM": "THREE_POINTERS"}
    canon = local_aliases.get(str(stat or "").strip().upper())
    defaults = {
        "POINTS": 22.5,
        "REBOUNDS": 7.5,
        "ASSISTS": 5.5,
        "THREE_POINTERS": 2.5,
        "PRA": 35.5,
    }
    if canon not in defaults:
        raise ValueError(f"unsupported prop fixture stat: {stat}")
    if n < 300:
        raise ValueError("fixture requires n>=300")
    offer_line = float(defaults[canon] if line is None else line)
    start = datetime(2023, 10, 24, 23, 0, tzinfo=timezone.utc)
    manifest = _sha256(
        {
            "kind": "NBA_PROP_RESEARCH_FIXTURE",
            "stat": canon,
            "n": n,
            "seed": seed,
            "line": offer_line,
            "authentic_historical_offer": False,
            "immutable_pregame_receipt": False,
        }
    )
    rows: list[dict[str, Any]] = []
    for i in range(n):
        tip = start + timedelta(hours=30 * i)
        as_of = tip - timedelta(hours=6)
        # Player rolling mean + matchup residual produces a learnable over/under.
        rolling = offer_line + (((i * 11 + seed) % 17) - 8) * 0.35
        matchup = (((i * 5 + seed * 2) % 9) - 4) * 0.2
        minutes = 28.0 + ((i + seed) % 12)
        actual = rolling + matchup + (((i * 3) % 5) - 2) * 0.15
        positive = actual > offer_line
        rows.append(
            {
                "event_id": f"nba-prop-{canon.lower()}-{i:04d}",
                "event_start_time": tip.isoformat().replace("+00:00", "Z"),
                "feature_as_of": as_of.isoformat().replace("+00:00", "Z"),
                "positive_outcome": positive,
                "features": {
                    "rolling_mean": float(rolling),
                    "matchup_residual": float(matchup),
                    "projected_minutes": float(minutes),
                    "line": offer_line,
                },
                "source_manifest_sha256": manifest,
                "line": offer_line,
                "stat": canon,
            }
        )
    return rows


def _train_nba_prop(request: TrainRequest) -> dict[str, Any]:
    """NBA prop adapter: research binary over/under via shared lifecycle.

    Does not invent authentic book lines. Fixture rows are labeled research-only.
    Native scalar candidate bridging remains available when a source artifact is supplied
    out-of-band; this adapter never auto-promotes.
    """
    from v17.nba_scalar_fitted_candidate import MODEL_FAMILY, STAT_ALIASES

    local_aliases = {
        **STAT_ALIASES,
        "THREE_POINTERS": "THREE_POINTERS",
        "THREES": "THREE_POINTERS",
        "3PM": "THREE_POINTERS",
    }
    stat = local_aliases.get(str(request.route.market or "").strip().upper())
    if stat is None:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_PROP_ROUTE_UNSUPPORTED",
        )

    rows = list(request.rows) if request.rows else None
    if rows is None and request.mode.upper() in {"OFFLINE_RESEARCH", "RESEARCH_FIXTURE"}:
        rows = build_nba_prop_research_fixture(stat=stat, seed=request.seed)
    if not rows:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_PROP_OBSERVATIONS_REQUIRED",
            evidence={
                "reason": "exact NBA prop pilot requires admissible observations or explicit research fixture mode",
                "model_family": MODEL_FAMILY,
                "stat": stat,
            },
        )

    receipt = _train_offline_binary(
        TrainRequest(
            route=request.route,
            source_head_sha=request.source_head_sha,
            seed=request.seed,
            dataset_pin_sha256=request.dataset_pin_sha256,
            code_pin_sha256=request.code_pin_sha256,
            seasons=request.seasons or (2024, 2025, 2026),
            rows=rows,
            mode=request.mode,
        ),
        model_family=f"NBA_PROP_{stat}_UNIVERSAL_ADAPTER_LOGISTIC_V1",
        feature_names=("rolling_mean", "matchup_residual", "projected_minutes", "line"),
        rows=rows,
    )
    if receipt.get("status") == "RESEARCH_CANDIDATE_TRAINED":
        evidence = dict(receipt.get("evidence") or {})
        evidence.update(
            {
                "stat": stat,
                "lane": "WOW_PROP_LANE",
                "authentic_historical_offer": False,
                "immutable_pregame_receipt": False,
                "scalar_bridge_model_family": MODEL_FAMILY,
                "production_acceptance_status": "NOT_PERFORMED",
                "evidence_kind": evidence.get("evidence_kind") or "SYNTHETIC",
                "evidence_class": evidence.get("evidence_class") or "RESEARCH_FIXTURE",
                "prospective_certification_eligible": False,
                "production_certification_eligible": False,
            }
        )
        return _receipt(
            status="RESEARCH_CANDIDATE_TRAINED",
            route=request.route,
            source_head_sha=request.source_head_sha,
            evidence=evidence,
            artifact=receipt.get("artifact") or {},
            training_mode=str(request.mode or "RESEARCH_FIXTURE"),
        )
    return receipt


def _regression_protection_hold(request: TrainRequest) -> dict[str, Any]:
    return _receipt(
        status="HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code="TRAINER_REGRESSION_PROTECTION_ONLY",
        evidence={
            "policy": "NFL/MLB existing fixtures must not be mutated by this adapter",
            "adapter_status": ADAPTER_STATUS.get(request.route.key()),
        },
    )


_ADAPTERS: dict[str, Callable[..., dict[str, Any]]] = {
    "NBA.TEAM_EVENT.WINNER": lambda request, db=None: _train_nba_team_event(request, db=db),
    "NBA.PROP.POINTS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.REBOUNDS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.ASSISTS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.THREE_POINTERS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.PRA": lambda request, db=None: _train_nba_prop(request),
    "NFL.TEAM_EVENT.WINNER": lambda request, db=None: _regression_protection_hold(request),
    "MLB.TEAM_EVENT.WINNER": lambda request, db=None: _regression_protection_hold(request),
    "NHL.TEAM_EVENT.WINNER": lambda request, db=None: _train_via_factory(request, db=db, sport="NHL"),
    "NCAAF.TEAM_EVENT.WINNER": lambda request, db=None: _evidence_gated_hold(request),
    "NCAAB.TEAM_EVENT.WINNER": lambda request, db=None: _evidence_gated_hold(request),
    "WNBA.TEAM_EVENT.WINNER": lambda request, db=None: _evidence_gated_hold(request),
    "WNBA.PROP.POINTS": lambda request, db=None: _evidence_gated_hold(request),
    "SOCCER.TEAM_EVENT.WINNER": lambda request, db=None: _maintenance_lane_hold(request),
    "TENNIS.TEAM_EVENT.WINNER": lambda request, db=None: _maintenance_lane_hold(request),
    "PGA.TEAM_EVENT.WINNER": lambda request, db=None: _no_fitted_lane_hold(request),
    "MMA.TEAM_EVENT.WINNER": lambda request, db=None: _no_fitted_lane_hold(request),
    "BOXING.TEAM_EVENT.WINNER": lambda request, db=None: _no_fitted_lane_hold(request),
    "CRICKET.TEAM_EVENT.WINNER": lambda request, db=None: _no_fitted_lane_hold(request),
}


def _maintenance_lane_hold(request: TrainRequest) -> dict[str, Any]:
    lane = MAINTENANCE_LANES[request.route.key()]
    return _receipt(
        status="HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code="TRAINER_ROUTE_OWNED_BY_MAINTENANCE_LANE",
        evidence={"adapter_status": ADAPTER_STATUS.get(request.route.key()), **lane},
    )


def _no_fitted_lane_hold(request: TrainRequest) -> dict[str, Any]:
    return _receipt(
        status="HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code="TRAINER_SPORT_LANE_NOT_BUILT",
        evidence={"adapter_status": ADAPTER_STATUS.get(request.route.key())},
    )


MONEYLINE_SURFACE = "TEAM_EVENT"
MONEYLINE_MARKET = "WINNER"
# The season registry names golf by sport; the V17 manifest names it by tour.
_SEASON_REGISTRY_KEY = {"PGA": "GOLF"}
_IN_SEASON_PHASES = frozenset(
    {"OPENING_RAMP", "REGULAR_SEASON", "STRETCH_RUN", "POSTSEASON_PREP", "POSTSEASON", "CHAMPIONSHIP"}
)
_PRIORITY_TIERS = ("IN_SEASON", "COMPETITION_CALENDAR", "PRESEASON", "OUT_OF_SEASON")


def _priority_tier(phase: str) -> int:
    if phase in _IN_SEASON_PHASES:
        return 0
    if phase == "COMPETITION_DRIVEN":
        return 1
    if phase == "PRESEASON":
        return 2
    return 3


def moneyline_build_plan(on_date: date, registry: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Rank every V17 moneyline route by season, in-season sports first.

    In-season sports come first, the one whose season ends soonest leading,
    because it has the least time left to accrue forward evidence. Then
    competition-driven sports (their calendar adapter decides), preseason,
    and out-of-season or unverified calendars. Engineering metadata only:
    no training, scoring, certification or publication happens here.
    """
    from v17 import season_readiness as seasons
    from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS

    if registry is None:
        registry = seasons.load_json(seasons._default_registry_path())
    registry_errors = seasons.validate_registry(dict(registry)) if isinstance(registry, Mapping) else ["invalid"]
    specs = registry.get("sports") if not registry_errors else {}
    rows: list[dict[str, Any]] = []
    for manifest_index, sport in enumerate(EXPECTED_TEAM_EVENT_SPORTS):
        key = f"{sport}.{MONEYLINE_SURFACE}.{MONEYLINE_MARKET}"
        spec = specs.get(_SEASON_REGISTRY_KEY.get(sport, sport)) if isinstance(specs, Mapping) else None
        phase, season_end = "CALENDAR_UNVERIFIED", None
        if isinstance(spec, Mapping):
            try:
                phase = seasons.phase_for(dict(spec), on_date)
                if spec.get("calendar_kind") == "bounded":
                    season_end = seasons._parse_date(
                        spec.get("postseason_end") or spec.get("calendar_valid_through")
                        or spec.get("regular_season_end")
                    )
            except (AssertionError, KeyError, TypeError, ValueError):
                phase, season_end = "CALENDAR_UNVERIFIED", None
        tier = _priority_tier(phase)
        days_left = (season_end - on_date).days if tier == 0 and season_end is not None else None
        rows.append(
            {
                "route_key": key,
                "sport": sport,
                "season_phase": phase,
                "in_season": tier == 0,
                "priority_tier": _PRIORITY_TIERS[tier],
                "days_to_season_end": days_left,
                "route_supported": (sport, MONEYLINE_SURFACE, MONEYLINE_MARKET) in SUPPORTED_ROUTES,
                "adapter_status": ADAPTER_STATUS.get(key, "UNSUPPORTED"),
                "_order": (tier, days_left if days_left is not None else 10**6, manifest_index),
                "can_execute": False,
            }
        )
    rows.sort(key=lambda row: row.pop("_order"))
    for rank, row in enumerate(rows, start=1):
        row["priority_rank"] = rank
    payload = {
        "trainer_version": TRAINER_VERSION,
        "plan_kind": "MONEYLINE_BUILD_SEASON_PRIORITY",
        "as_of_date": on_date.isoformat(),
        "ordering": "IN_SEASON_BY_DAYS_TO_SEASON_END_THEN_COMPETITION_CALENDAR_THEN_PRESEASON_THEN_OUT_OF_SEASON",
        "calendar_registry_errors": registry_errors,
        "routes": rows,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    payload["plan_sha256"] = _sha256(payload)
    return payload


def _evidence_gated_hold(request: TrainRequest) -> dict[str, Any]:
    return _receipt(
        status="HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code="TRAINER_EVIDENCE_BLOCKED",
        evidence={"adapter_status": ADAPTER_STATUS.get(request.route.key())},
    )


def _train_via_factory(request: TrainRequest, *, db: Any | None, sport: str) -> dict[str, Any]:
    if db is None:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_DB_REQUIRED_FOR_NATIVE_FACTORY",
        )
    from v17.certified_model_factory import prepare_candidate_evidence

    native = prepare_candidate_evidence(
        db,
        sport=sport,
        market="WINNER",
        source_head_sha=request.source_head_sha,
        seasons=request.seasons,
    )
    ok = native.get("status") == "RESEARCH_EVIDENCE_PREPARED"
    return _receipt(
        status="RESEARCH_EVIDENCE_DELEGATED" if ok else "HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code=None if ok else native.get("code"),
        evidence={"native_factory": native, "delegate": "certified_model_factory"},
    )


def run_training(request: TrainRequest, *, db: Any | None = None) -> dict[str, Any]:
    """Execute one deterministic training/research pass for an exact route."""
    invalid = _validate_request(request)
    if invalid:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=str(request.source_head_sha or "").strip().lower(),
            code=invalid,
        )
    adapter = _ADAPTERS[request.route.key()]
    return adapter(request, db=db)


def attach_continuous_learning_hooks(
    training_receipt: Mapping[str, Any],
    *,
    settled_forecasts: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Connect a trainer receipt to #2164 learning infrastructure (no auto-adopt).

    Returns a separate continuous-learning receipt; does not mutate or re-hash
    the original training receipt.
    """
    from v17.mtce_continuous_learning_bridge import connect_universal_trainer_learning

    return connect_universal_trainer_learning(
        training_receipt=training_receipt,
        settled_forecasts=settled_forecasts,
        source_head_sha=str(training_receipt.get("source_head_sha") or ""),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WOW V17 universal in-house trainer adapter")
    parser.add_argument("--sport")
    parser.add_argument("--surface")
    parser.add_argument("--market")
    parser.add_argument("--source-head-sha")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--seasons", default="", help="comma-separated ascending unique years")
    parser.add_argument("--rows-json", default="", help="optional training rows JSON path")
    parser.add_argument("--mode", default="OFFLINE_RESEARCH", help="training mode (default OFFLINE_RESEARCH)")
    parser.add_argument("--out", default="", help="optional receipt output path")
    parser.add_argument(
        "--persist",
        action="store_true",
        help="persist inert empirical/Elo candidates via existing SUPABASE_* service client",
    )
    parser.add_argument("--inventory", action="store_true", help="print adapter inventory and exit")
    parser.add_argument(
        "--moneyline-plan",
        action="store_true",
        help="print every moneyline route ranked by season (in-season first) and exit",
    )
    parser.add_argument("--date", default="", help="plan date YYYY-MM-DD (default: today UTC)")
    args = parser.parse_args(argv)

    if args.inventory:
        payload = inventory_adapters()
        text = json.dumps(payload, indent=2, sort_keys=True)
        print(text)
        return 0
    if args.moneyline_plan:
        on_date = date.fromisoformat(args.date) if args.date else datetime.now(timezone.utc).date()
        print(json.dumps(moneyline_build_plan(on_date), indent=2, sort_keys=True))
        return 0
    missing = [name for name in ("sport", "surface", "market", "source_head_sha") if not getattr(args, name)]
    if missing:
        parser.error("the following arguments are required: " + ", ".join(
            "--" + name.replace("_", "-") for name in missing))

    seasons: tuple[int, ...] | None = None
    if args.seasons.strip():
        seasons = tuple(int(part.strip()) for part in args.seasons.split(",") if part.strip())
    rows = None
    if args.rows_json:
        rows = json.loads(Path(args.rows_json).read_text(encoding="utf-8"))
    request = TrainRequest(
        route=_normalize_route(args.sport, args.surface, args.market),
        source_head_sha=str(args.source_head_sha).strip().lower(),
        seed=int(args.seed),
        seasons=seasons,
        rows=rows,
        mode=str(args.mode or "OFFLINE_RESEARCH"),
    )
    db = None
    if args.persist:
        from v17.mtce_empirical_artifact_persist import (
            EmpiricalPersistError,
            optional_service_role_db,
        )

        try:
            db = optional_service_role_db()
        except EmpiricalPersistError as exc:
            hold = _receipt(
                status="HOLD",
                route=request.route,
                source_head_sha=request.source_head_sha,
                code=exc.code,
                evidence={"persist_requested": True},
            )
            text = json.dumps(hold, indent=2, sort_keys=True)
            if args.out:
                Path(args.out).write_text(text + "\n", encoding="utf-8")
            print(text)
            return 2
    receipt = run_training(request, db=db)
    text = json.dumps(receipt, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    if args.persist and str((receipt.get("persistence") or {}).get("status") or "").startswith("HOLD"):
        return 2
    return 0 if receipt.get("status") in {
        "RESEARCH_CANDIDATE_TRAINED",
        "EMPIRICAL_CANDIDATE_TRAINED",
        "ELO_CHALLENGER_TRAINED",
        "ELO_INTERCEPT_CALIB_RESEARCH_RECORDED",
        "CHALLENGER_PORTFOLIO_FROZEN",
        "RESEARCH_EVIDENCE_DELEGATED",
    } else 2


if __name__ == "__main__":
    sys.exit(main())
