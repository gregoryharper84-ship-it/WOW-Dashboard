"""NBA moneyline challenger forward shadow: log its picks before tipoff (#1950).

Research-only evidence for the Class C season-isolated challenger. It scores the
same games, from the same settled finals, as the registered candidate's shadow
lane (``v17.nba_candidate_forward_shadow``) and writes to its own table, because
that lane grades the latest capture per game whichever model made it.

The model is frozen: ``data/nba_season_isolated_challenger_v1.json``, built by
``scripts/fit_nba_season_isolated_challenger.py`` from the hash-pinned 2024-2026
standings corpus. No game from the current season is ever fitted.

Decision rule, fixed before the first capture (``REVIEW_RULE``): one review at
300 paired games. Nothing here certifies, promotes, publishes, ranks or
executes, and the registered candidate is not changed. can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

from basketball_team_event_specialist import FEATURE_NAMES, TrainingGame
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS, apply_fit_corpus_regime
from nba_season_isolated_features import (
    FEATURE_SCHEMA_VERSION,
    build_season_isolated_features,
)
from v17 import nba_candidate_forward_shadow as incumbent_lane
from v17.nba_candidate_forward_shadow import (
    NBACandidateForwardShadowError as ShadowError,
    upcoming_events,
)

CAN_EXECUTE = False
ENGINE_ROOT = Path(__file__).resolve().parents[1]
CHALLENGER_ID = "NBA_SEASON_ISOLATED_FORM_LOGIT_PLATT_2024_2026_V1"
SCHEMA_VERSION = "NBA_CHALLENGER_FORWARD_SHADOW_V1"
TABLE = "wow_nba_ml_challenger_forward_shadow"
GRADES_VIEW = "wow_nba_ml_challenger_forward_grades"
ARTIFACT_PATH = ENGINE_ROOT / "data" / "nba_season_isolated_challenger_v1.json"
ARTIFACT_SHA256 = "29bfc175f4c7d971521b1b747855004752d16e66feaf841321b0b6dba28acb8f"
CORPUS_PATH = ENGINE_ROOT / "v17" / "datasets" / "nba_team_event_fixed_window_2024_2026_settled.json"
CORPUS_SHA256 = "b4b104bf50fd65c11055bcd50be7066df2389f829e68b03247caa2c17f71899e"
CURRENT_SEASON = 2027
REVIEW_RULE = {
    "metric": "paired Brier, challenger minus registered candidate, same games",
    "minimum_paired_games": 300,
    "supported_when": "mean <= -0.01 and the 95% interval upper bound < 0",
    "interval": "bootstrap clustered by game date, 5000 draws, seed 20261215",
    "looks": 1,
}
_PAGE = 1000


@dataclass(frozen=True)
class Challenger:
    intercept: float
    coefficients: tuple[float, ...]
    means: tuple[float, ...]
    scales: tuple[float, ...]
    platt_a: float
    platt_b: float
    artifact_sha256: str


def _fail(code: str, typed_failure: str) -> ShadowError:
    return ShadowError(code, typed_failure)


def _pinned_json(path: Path, sha256: str, code: str) -> Mapping[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _fail(f"{code}_UNAVAILABLE", "MODEL_UNAVAILABLE") from exc
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise _fail(f"{code}_DIGEST_MISMATCH", "MODEL_SCORER_FAILED")
    return json.loads(raw)


def load_challenger(path: Path = ARTIFACT_PATH, sha256: str = "") -> Challenger:
    digest = sha256 or ARTIFACT_SHA256
    body = _pinned_json(path, digest, "NBA_CHALLENGER_ARTIFACT")
    try:
        model = Challenger(
            intercept=float(body["intercept"]),
            coefficients=tuple(float(v) for v in body["coefficients"]),
            means=tuple(float(v) for v in body["means"]),
            scales=tuple(float(v) for v in body["scales"]),
            platt_a=float(body["platt_a"]),
            platt_b=float(body["platt_b"]),
            artifact_sha256=digest,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise _fail("NBA_CHALLENGER_ARTIFACT_INVALID", "MODEL_SCORER_FAILED") from exc
    width = len(FEATURE_NAMES)
    vectors = (model.coefficients, model.means, model.scales)
    numbers = (model.intercept, model.platt_a, model.platt_b, *(v for vec in vectors for v in vec))
    if (
        body.get("challenger_id") != CHALLENGER_ID
        or body.get("feature_schema_version") != FEATURE_SCHEMA_VERSION
        or tuple(body.get("feature_names") or ()) != tuple(FEATURE_NAMES)
        or body.get("corpus_sha256") != CORPUS_SHA256
        or body.get("can_execute") is not False
        or any(len(vec) != width for vec in vectors)
        or not all(math.isfinite(v) for v in numbers)
        or any(v <= 0 for v in model.scales)
    ):
        raise _fail("NBA_CHALLENGER_ARTIFACT_INVALID", "MODEL_SCORER_FAILED")
    return model


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-min(max(z, -35.0), 35.0)))


def score(model: Challenger, values: Sequence[float]) -> tuple[float, float]:
    """Raw and Platt-calibrated home-win probability."""
    if len(values) != len(FEATURE_NAMES) or not all(math.isfinite(float(v)) for v in values):
        raise _fail("NBA_CHALLENGER_FEATURES_INVALID", "MODEL_INPUTS_INSUFFICIENT")
    z = model.intercept + sum(
        c * (float(v) - m) / s
        for c, v, m, s in zip(model.coefficients, values, model.means, model.scales)
    )
    raw = min(max(_sigmoid(z), 1e-9), 1.0 - 1e-9)
    p = _sigmoid(model.platt_a + model.platt_b * math.log(raw / (1.0 - raw)))
    if not 0.0 < p < 1.0:
        raise _fail("NBA_CHALLENGER_PROBABILITY_INVALID", "MODEL_OUTPUT_INVALID")
    return raw, p


def corpus_games() -> list[TrainingGame]:
    """The pinned 2024-2026 standings games the model was fitted on."""
    body = _pinned_json(CORPUS_PATH, CORPUS_SHA256, "NBA_CHALLENGER_CORPUS")
    games = [
        TrainingGame(
            game_id=str(r["game_id"]), sport="NBA", season=int(r["season"]),
            game_date=date.fromisoformat(str(r["game_date"])[:10]),
            home_team_id=str(r["home_team_id"]), away_team_id=str(r["away_team_id"]),
            home_score=int(r["home_score"]), away_score=int(r["away_score"]),
            source_provider=str(r.get("source_provider") or "").strip().upper(),
        )
        for r in body["rows"]
    ]
    return apply_fit_corpus_regime(games, NBA_STD_LAST3_SEASONS)


@lru_cache(maxsize=1)
def _prior_season_games() -> tuple[TrainingGame, ...]:
    return tuple(g for g in corpus_games() if g.season == CURRENT_SEASON - 1)


def load_current_season_games(db: Any) -> list[tuple[TrainingGame, datetime]]:
    """This season's persisted finals with the instant WOW first stored each."""
    out: list[tuple[TrainingGame, datetime]] = []
    seen: set[str] = set()
    start = 0
    while True:
        batch = list(
            db.table(incumbent_lane.TRAINING_TABLE)
            .select("game_id,season,game_date,home_team_id,away_team_id,home_score,away_score,source_provider,created_at")
            .eq("settled", True).eq("season", CURRENT_SEASON).order("game_id")
            .range(start, start + _PAGE - 1).execute().data or []
        )
        for r in batch:
            gid = str(r.get("game_id") or "")
            stored = incumbent_lane._aware(r.get("created_at"))
            if not gid or gid in seen or stored is None:
                raise _fail("NBA_CHALLENGER_HISTORY_INVALID", "MODEL_INPUTS_INSUFFICIENT")
            seen.add(gid)
            out.append((TrainingGame(
                game_id=gid, sport="NBA", season=int(r["season"]),
                game_date=date.fromisoformat(str(r["game_date"])[:10]),
                home_team_id=str(r["home_team_id"]), away_team_id=str(r["away_team_id"]),
                home_score=int(r["home_score"]), away_score=int(r["away_score"]),
                source_provider=str(r.get("source_provider") or "").strip().upper(),
            ), stored))
        if len(batch) < _PAGE:
            return out
        start += _PAGE


def event_feature_values(
    history: Iterable[TrainingGame], event: Mapping[str, Any],
) -> tuple[float, ...] | None:
    """The training feature builder, run on history plus this unplayed game.

    The game's own score never enters its features, so a placeholder result is
    safe, and using the builder itself rules out train/serve drift.
    """
    target = TrainingGame(
        game_id=event["official_event_id"], sport="NBA", season=CURRENT_SEASON,
        game_date=event["event_game_date"], home_team_id=event["home_team_id"],
        away_team_id=event["away_team_id"], home_score=1, away_score=0,
        source_provider="UNPLAYED_PLACEHOLDER",
    )
    earlier = [g for g in history if g.game_date < event["event_game_date"]]
    for row in build_season_isolated_features([*earlier, target], "NBA"):
        if row.game_id == target.game_id:
            return tuple(float(v) for v in row.values)
    return None


def build_rows(
    model: Challenger,
    events: Sequence[Mapping[str, Any]],
    current: Sequence[tuple[TrainingGame, datetime]],
    *,
    knowledge_cutoff: datetime,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    known = [g for g, stored in current if stored <= knowledge_cutoff]
    history = [*_prior_season_games(), *known]
    rows: list[dict[str, Any]] = []
    holds: dict[str, int] = {}

    def hold(code: str) -> None:
        holds[code] = holds.get(code, 0) + 1

    for event in events:
        if knowledge_cutoff >= event["event_start_time_utc"]:
            hold("NOT_PRE_TIPOFF")
            continue
        if _season_of(event["event_start_time_utc"]) != CURRENT_SEASON:
            hold("CHALLENGER_SEASON_NOT_COVERED")
            continue
        values = event_feature_values(history, event)
        if values is None:
            hold("MODEL_INPUTS_INSUFFICIENT")
            continue
        raw, p = score(model, values)
        teams = {event["home_team_id"], event["away_team_id"]}
        used = sorted(
            (g.game_id, g.game_date.isoformat(), g.home_team_id, g.away_team_id, g.home_score, g.away_score)
            for g in history
            if g.game_date < event["event_game_date"] and teams & {g.home_team_id, g.away_team_id}
        )
        features = dict(zip(FEATURE_NAMES, values))
        rows.append({
            "schema_version": SCHEMA_VERSION,
            "challenger_id": CHALLENGER_ID,
            "artifact_sha256": model.artifact_sha256,
            "official_event_id": event["official_event_id"],
            "event_game_date": event["event_game_date"].isoformat(),
            "event_start_time_utc": event["event_start_time_utc"].isoformat(),
            "home_team_id": event["home_team_id"],
            "away_team_id": event["away_team_id"],
            "raw_home_win_probability": raw,
            "home_win_probability": p,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "features": features,
            "feature_payload_sha256": incumbent_lane._sha256({
                "id": event["official_event_id"], "home": event["home_team_id"],
                "away": event["away_team_id"], "features": features,
            }),
            "dataset_id": incumbent_lane._sha256(used),
            "history_max_game_date": max((u[1] for u in used), default=None),
            "source_snapshot_id": event["source_snapshot_id"],
            "source_observed_at": min(event["source_observed_at"], knowledge_cutoff).isoformat(),
            "knowledge_cutoff": knowledge_cutoff.isoformat(),
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        })
    return rows, holds


def _season_of(start: datetime) -> int:
    from v17.nba_event_identity import schedule_season_year
    return schedule_season_year(start)


def capture(
    db: Any,
    *,
    schedule_rows_fn: Callable[[int], Iterable[Mapping[str, Any]]] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    now_fn = clock or (lambda: datetime.now(timezone.utc))
    model = load_challenger()
    if schedule_rows_fn is None:
        from v17.nba_event_identity import _schedule_rows
        schedule_rows_fn = _schedule_rows
    now = now_fn()
    years = sorted({_season_of(now), _season_of(now + incumbent_lane.LOOKAHEAD)})
    events, holds = upcoming_events([row for y in years for row in schedule_rows_fn(y)], now=now)
    current = load_current_season_games(db) if events else []
    # Taken after history is read: nothing stored later can enter a pick.
    cutoff = now_fn()
    rows, more = build_rows(model, events, current, knowledge_cutoff=cutoff)
    for code, n in more.items():
        holds[code] = holds.get(code, 0) + n
    key = ("official_event_id", "artifact_sha256", "feature_payload_sha256", "dataset_id")
    existing: set[tuple[str, ...]] = set()
    if rows:
        existing = {
            tuple(r[k] for k in key)
            for r in db.table(TABLE).select(",".join(key))
            .in_("official_event_id", [r["official_event_id"] for r in rows]).execute().data or []
        }
    new = [r for r in rows if tuple(r[k] for k in key) not in existing]
    if new:
        db.table(TABLE).insert(new).execute()
    return {
        "status": "COMPLETED", "challenger_id": CHALLENGER_ID, "events_in_window": len(events),
        "rows_scored": len(rows), "rows_inserted": len(new),
        "rows_already_captured": len(rows) - len(new), "holds": dict(sorted(holds.items())),
        "knowledge_cutoff": cutoff.isoformat(),
    }


def _all_rows(db: Any, view: str, columns: str) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    start = 0
    while True:
        batch = list(
            db.table(view).select(columns).order("official_event_id")
            .range(start, start + _PAGE - 1).execute().data or []
        )
        rows.extend(batch)
        if len(batch) < _PAGE:
            break
        start += _PAGE
    ids = [r["official_event_id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise _fail("NBA_CHALLENGER_GRADE_EVENT_DUPLICATED", "MODEL_OUTPUT_INVALID")
    return rows


def paired_scorecard(db: Any) -> dict[str, Any]:
    """Challenger against the registered candidate on the games both picked."""
    mine = {r["official_event_id"]: r for r in _all_rows(
        db, GRADES_VIEW, "official_event_id,event_game_date,home_win_probability,outcome")}
    theirs = {r["official_event_id"]: r for r in _all_rows(
        db, incumbent_lane.VERIFIED_VIEW, "official_event_id,model_artifact_version,home_win_probability,outcome")}
    ids = sorted(set(mine) & set(theirs))
    out: dict[str, Any] = {
        "graded_n": len(mine), "paired_n": len(ids), "review_rule": REVIEW_RULE, "verdict": "COLLECTING",
    }
    if any(int(mine[i]["outcome"]) != int(theirs[i]["outcome"]) for i in ids):
        raise _fail("NBA_CHALLENGER_PAIRED_OUTCOME_CONFLICT", "MODEL_OUTPUT_INVALID")
    if not ids:
        return out
    y = np.array([int(mine[i]["outcome"]) for i in ids], float)
    pc = np.array([float(mine[i]["home_win_probability"]) for i in ids])
    pi = np.array([float(theirs[i]["home_win_probability"]) for i in ids])
    diff = (pc - y) ** 2 - (pi - y) ** 2
    out.update({
        "challenger_brier": float(np.mean((pc - y) ** 2)),
        "registered_candidate_brier": float(np.mean((pi - y) ** 2)),
        "registered_candidate_versions": sorted({str(theirs[i]["model_artifact_version"]) for i in ids}),
        "brier_diff": float(diff.mean()),
    })
    if len(ids) >= REVIEW_RULE["minimum_paired_games"]:
        _, day = np.unique([str(mine[i]["event_game_date"]) for i in ids], return_inverse=True)
        total, count = np.bincount(day, weights=diff), np.bincount(day)
        draws = np.random.default_rng(20261215).integers(0, len(total), (5000, len(total)))
        means = total[draws].sum(1) / count[draws].sum(1)
        low, high = (float(v) for v in np.percentile(means, [2.5, 97.5]))
        out["brier_diff_95ci"] = [low, high]
        out["verdict"] = "SUPPORTED_FOR_REVIEW" if out["brier_diff"] <= -0.01 and high < 0 else "NOT_SUPPORTED"
    return out


def run_nba_challenger_forward_shadow(db: Any, **kwargs: Any) -> dict[str, Any]:
    """Capture then compare; each stage fails typed and alone."""
    out: dict[str, Any] = {
        "lane": "NBA_CHALLENGER_FORWARD_SHADOW", "research_only": True,
        "automatic_certification": False, "automatic_promotion": False,
        "probability_publishable": False, "can_execute": CAN_EXECUTE,
    }
    for stage, fn in (("capture", lambda: capture(db, **kwargs)), ("scorecard", lambda: paired_scorecard(db))):
        try:
            out[stage] = fn()
        except ShadowError as exc:
            out[stage] = {"status": "FAILED", "reason_code": exc.code, "typed_failure": exc.typed_failure}
        except Exception as exc:  # noqa: BLE001 - infrastructure failure, typed and isolated
            out[stage] = {
                "status": "FAILED", "typed_failure": "MODEL_SCORER_FAILED",
                "reason_code": f"NBA_CHALLENGER_{stage.upper()}_{type(exc).__name__.upper()}",
            }
    return out
