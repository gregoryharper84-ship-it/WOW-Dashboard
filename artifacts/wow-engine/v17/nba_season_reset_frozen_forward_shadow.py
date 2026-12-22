"""NBA season-reset frozen forward record (#1950).

Owner decision 2026-12-21: the first season-reset (``W3RESET_2024_2026``) model
is frozen and tracked prospectively on its own, like the frozen challenger.
Later daily season-reset fits are listed by identity and training cutoff but
never scored into this record.

Selection and review are fixed here before the first such model exists
(``FREEZE_RULE``, ``REVIEW_RULE``). The model is the earliest season-reset NBA
artifact. If that artifact fails any integrity check the lane holds; it never
falls back to a later fit. The first stored capture locks the identity, and any
later mismatch holds the lane.

Captures reuse the registered-candidate lane's loader, corpus binding, window
check, feature builder and Platt scoring, and are written to the challenger's
immutable table under their own ``challenger_id``. The challenger's grading
view filters on its own id, so its 300-game review is unaffected. The run is
scheduled after the maintenance response, so it does not add to that request.

Nothing here certifies, promotes, publishes, ranks or executes, and no model,
calibrator or registration is changed. can_execute=false.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import logging
import math
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

from nba_fit_corpus_window import fit_feature_schema_version, fit_regime_for_version
from v17 import nba_candidate_forward_shadow as incumbent_lane
from v17.nba_candidate_forward_shadow import NBACandidateForwardShadowError as FrozenRecordError

CAN_EXECUTE = False
LANE_ID = "NBA_SEASON_RESET_FROZEN_FIRST_FIT_V1"
VERSION_PREFIX = "NBA_TEAM_EVENT_LOGISTIC_V1_W3RESET_2024_2026_"
# The challenger's immutable table and grading view. Not imported from that
# lane, which only the maintenance hook may import; a test pins these names.
TABLE = "wow_nba_ml_challenger_forward_shadow"
SCHEMA_VERSION = "NBA_CHALLENGER_FORWARD_SHADOW_V1"
CHALLENGER_GRADES_VIEW = "wow_nba_ml_challenger_forward_grades"
CAPABILITY_STATUS = "INACTIVE_FROZEN_RECORD"
LOG_PREFIX = "WOW_NBA_SEASON_RESET_FROZEN_FORWARD_SHADOW"
BOUND_TABLE = "wow_v17_forward_bound_calibrators"

FREEZE_RULE = {
    "decided": "Greg, 2026-12-21",
    "model": "earliest NBA artifact whose version starts with " + VERSION_PREFIX
             + ", ordered by created_at then version",
    "valid_when": "artifact checksum, feature schema, linked Platt calibrator and corpus binding all pass",
    "if_invalid": "hold; never fall back to a later fit; replacement is an owner decision",
    "lock": "the first stored capture fixes the identity; a different identity holds the lane",
    "later_daily_fits": "listed by identity and training cutoff; never scored into this record",
}
REVIEW_RULE = {
    "cohort": "latest capture before tipoff per game, graded on official finals",
    "minimum_paired_games": 300,
    "primary": "paired Brier, frozen model minus registered candidate, same games",
    "supported_when": "mean <= -0.01 and the 95% interval upper bound < 0",
    "interval": "bootstrap clustered by game date, 5000 draws, seed 20261222",
    "looks": 1,
    "also_reported": [
        "log loss", "bias", "accuracy", "forecast vs actual by confidence",
        "home and away picks", "month", "paired against the frozen challenger",
        "games where the other model was right and this one wrong",
        "largest paired losses for counterexample review", "coverage of eligible games",
    ],
    "after_supported": "counterexample review and independent acceptance before any certification",
}
_PAGE = 1000
_LIST_LIMIT = 20
_CANDIDATE_ONLY = (
    "model_artifact_version", "model_artifact_checksum", "calibrator_version",
    "calibration_method", "candidate_capability_status",
)
_BINS = (0.5, 0.6, 0.7, 0.8, 0.9, 1.0000001)

_log = logging.getLogger("wow.v17.nba_season_reset_frozen_forward_shadow")


def _paged(query_fn: Callable[[int, int], Any]) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    start = 0
    while True:
        batch = list(query_fn(start, start + _PAGE - 1).execute().data or [])
        rows.extend(batch)
        if len(batch) < _PAGE:
            return rows
        start += _PAGE


def season_reset_artifacts(db: Any) -> list[Mapping[str, Any]]:
    """Every season-reset NBA artifact, oldest first (no payloads)."""
    rows = _paged(lambda a, b: (
        db.table(incumbent_lane.ARTIFACT_TABLE)
        .select("model_artifact_version,artifact_checksum,feature_schema_version,calibrator_id,"
                "train_start_date,train_end_date,holdout_row_count,holdout_brier,promoted,active,created_at")
        .eq("sport", "NBA").order("created_at").range(a, b)
    ))
    reset = [r for r in rows if str(r.get("model_artifact_version") or "").startswith(VERSION_PREFIX)]
    return sorted(reset, key=lambda r: (str(r.get("created_at") or ""), str(r["model_artifact_version"])))


def identity_sha256(candidate: Mapping[str, Any]) -> str:
    return incumbent_lane._sha256({
        "model_artifact_version": candidate["model_artifact_version"],
        "model_artifact_checksum": candidate["model_artifact_checksum"],
        "calibrator_version": candidate["calibrator_version"],
        "calibration_method": candidate["calibration_method"],
        "platt_a": candidate["platt_a"],
        "platt_b": candidate["platt_b"],
    })


def _first_capture(db: Any) -> Mapping[str, Any] | None:
    rows = list(
        db.table(TABLE).select("artifact_sha256,created_at").eq("challenger_id", LANE_ID)
        .order("created_at").limit(1).execute().data or []
    )
    return rows[0] if rows else None


def load_frozen(db: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The frozen model per ``FREEZE_RULE`` and the identity it is recorded under."""
    reset = season_reset_artifacts(db)
    if not reset:
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_MODEL_NOT_YET_FIT", "MODEL_UNAVAILABLE")
    first = reset[0]
    version = str(first["model_artifact_version"])
    if incumbent_lane._aware(first.get("created_at")) is None:
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_CREATED_AT_INVALID", "MODEL_SCORER_FAILED")
    calibrator_id = first.get("calibrator_id")
    if not calibrator_id:
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_CALIBRATOR_NOT_LINKED", "MODEL_INPUTS_INSUFFICIENT")
    cal = incumbent_lane._one(
        db.table(incumbent_lane.CALIBRATOR_TABLE).select("calibrator_version,model_artifact_version")
        .eq("sport", "NBA").eq("calibrator_id", calibrator_id).execute().data,
        "NBA_SEASON_RESET_FROZEN_CALIBRATOR_NOT_FOUND",
    )
    if cal.get("model_artifact_version") != version:
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_CALIBRATOR_MISMATCH", "MODEL_SCORER_FAILED")
    candidate = incumbent_lane.load_candidate_version(
        db, version, str(cal.get("calibrator_version") or ""), capability_status=CAPABILITY_STATUS,
    )
    identity = identity_sha256(candidate)
    locked = _first_capture(db)
    if locked is not None and locked.get("artifact_sha256") != identity:
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_IDENTITY_CHANGED", "MODEL_SCORER_FAILED")
    regime = fit_regime_for_version(version)
    freeze = {
        "lane_id": LANE_ID,
        "identity_sha256": identity,
        "model_artifact_version": version,
        "model_artifact_checksum": candidate["model_artifact_checksum"],
        "calibrator_version": candidate["calibrator_version"],
        "calibration_method": candidate["calibration_method"],
        "feature_schema_version": fit_feature_schema_version(regime),
        "train_start_date": first.get("train_start_date"),
        "train_end_date": first.get("train_end_date"),
        "training_dataset_hash": candidate["training_dataset_hash"],
        "artifact_created_at": str(first.get("created_at")),
        "locked_since": str(locked.get("created_at")) if locked else None,
    }
    return candidate, freeze


def _table_row(row: Mapping[str, Any], identity: str) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in _CANDIDATE_ONLY}
    out.update({"schema_version": SCHEMA_VERSION, "challenger_id": LANE_ID, "artifact_sha256": identity})
    return out


def capture(
    db: Any,
    *,
    schedule_rows_fn: Callable[[int], Iterable[Mapping[str, Any]]] | None = None,
    clock: Callable[[], datetime] | None = None,
    frozen: tuple[dict[str, Any], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Score the frozen model for games tipping off within the lookahead."""
    now_fn = clock or (lambda: datetime.now(timezone.utc))
    now = now_fn()
    candidate, freeze = frozen or load_frozen(db)
    if schedule_rows_fn is None:
        from v17.nba_event_identity import _schedule_rows
        schedule_rows_fn = _schedule_rows
    from v17.nba_event_identity import schedule_season_year
    years = sorted({schedule_season_year(now), schedule_season_year(now + incumbent_lane.LOOKAHEAD)})
    events, holds = incumbent_lane.upcoming_events(
        [row for year in years for row in schedule_rows_fn(year)], now=now)
    settled = incumbent_lane.load_settled_games(db) if events else []
    # Taken after history is read: nothing stored later can enter a capture.
    cutoff = now_fn()
    window = (
        incumbent_lane._verified_window_for_capture(db, candidate, settled, cutoff) if events else None
    )
    rows, more = incumbent_lane.build_capture_rows(
        candidate, events, settled, knowledge_cutoff=cutoff, verified_window=window)
    for code, n in more.items():
        holds[code] = holds.get(code, 0) + n
    table_rows = [_table_row(r, freeze["identity_sha256"]) for r in rows]
    key = ("official_event_id", "artifact_sha256", "feature_payload_sha256", "dataset_id")
    existing: set[tuple[Any, ...]] = set()
    if table_rows:
        existing = {
            tuple(r[k] for k in key)
            for r in db.table(TABLE).select(",".join(key))
            .in_("official_event_id", sorted({r["official_event_id"] for r in table_rows})).execute().data or []
        }
    new = [r for r in table_rows if tuple(r[k] for k in key) not in existing]
    if new:
        db.table(TABLE).insert(new).execute()
    return {
        "status": "COMPLETED", "model_artifact_version": freeze["model_artifact_version"],
        "identity_sha256": freeze["identity_sha256"], "events_in_window": len(events),
        "rows_scored": len(rows), "rows_inserted": len(new),
        "rows_already_captured": len(rows) - len(new), "holds": dict(sorted(holds.items())),
        "knowledge_cutoff": cutoff.isoformat(),
    }


# ---- scorecard -----------------------------------------------------------------

def _graded_rows(db: Any, view: str, columns: str) -> dict[str, Mapping[str, Any]]:
    rows = _paged(lambda a, b: db.table(view).select(columns).order("official_event_id").range(a, b))
    ids = [str(r["official_event_id"]) for r in rows]
    if len(ids) != len(set(ids)):
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_COMPARATOR_DUPLICATED", "MODEL_OUTPUT_INVALID")
    return {str(r["official_event_id"]): r for r in rows}


def _outcomes(db: Any, seasons: Iterable[int]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for season in sorted(set(seasons)):
        for r in _paged(lambda a, b, s=season: (
            db.table(incumbent_lane.TRAINING_TABLE)
            .select("game_id,season,game_date,scheduled_start_utc,home_team_id,away_team_id,"
                    "home_score,away_score,home_win,settled")
            .eq("settled", True).eq("season", s).order("game_id").range(a, b)
        )):
            out[str(r.get("game_id"))] = r
    return out


def _gradable(outcome: Mapping[str, Any]) -> bool:
    try:
        home, away = int(outcome["home_score"]), int(outcome["away_score"])
    except (KeyError, TypeError, ValueError):
        return False
    return (
        outcome.get("settled") is True and home >= 0 and away >= 0 and home != away
        and outcome.get("home_win") is (home > away)
    )


def grade(
    captures: Sequence[Mapping[str, Any]], outcomes: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Latest capture before tipoff per game, as the challenger's grading view does."""
    best: dict[str, Mapping[str, Any]] = {}
    for c in captures:
        o = outcomes.get(str(c.get("official_event_id")))
        created = incumbent_lane._aware(c.get("created_at"))
        start = incumbent_lane._aware(c.get("event_start_time_utc"))
        scheduled = incumbent_lane._aware(o.get("scheduled_start_utc")) if o else None
        if (
            o is None or created is None or start is None or created >= start
            or (scheduled is not None and created >= scheduled) or c.get("can_execute") is not False
            or c.get("home_team_id") != o.get("home_team_id") or c.get("away_team_id") != o.get("away_team_id")
            or not _gradable(o)
        ):
            continue
        key = str(c["official_event_id"])
        prior = best.get(key)
        if prior is None or (str(c["created_at"]), str(c.get("capture_id"))) > (
            str(prior["created_at"]), str(prior.get("capture_id"))
        ):
            best[key] = c
    return {
        gid: {
            "official_event_id": gid,
            "event_game_date": str(c.get("event_game_date")),
            "home_win_probability": float(c["home_win_probability"]),
            "outcome": 1 if outcomes[gid]["home_win"] else 0,
        }
        for gid, c in best.items()
    }


def _metrics(p: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    if not len(p):
        return {"n": 0}
    q = np.clip(p, 1e-12, 1 - 1e-12)
    picked_home = p > 0.5
    correct = np.where(p == 0.5, False, picked_home == (y == 1))
    return {
        "n": int(len(p)),
        "brier": float(np.mean((p - y) ** 2)),
        "log_loss": float(np.mean(-(y * np.log(q) + (1 - y) * np.log(1 - q)))),
        "bias": float(np.mean(p - y)),
        "accuracy": float(np.mean(correct)),
    }


def _reliability(p: np.ndarray, y: np.ndarray) -> list[dict[str, Any]]:
    side = np.maximum(p, 1 - p)
    won = np.where(p >= 0.5, y, 1 - y)
    out = []
    for low, high in zip(_BINS, _BINS[1:]):
        mask = (side >= low) & (side < high)
        if mask.any():
            out.append({
                "pick_probability": f"{low:.1f}-{min(high, 1.0):.1f}", "n": int(mask.sum()),
                "mean_forecast": float(side[mask].mean()), "win_rate": float(won[mask].mean()),
            })
    return out


def _paired(mine: Mapping[str, Mapping[str, Any]], theirs: Mapping[str, Mapping[str, Any]],
            *, decide: bool) -> dict[str, Any]:
    ids = sorted(set(mine) & set(theirs))
    if any(int(mine[i]["outcome"]) != int(theirs[i]["outcome"]) for i in ids):
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_PAIRED_OUTCOME_CONFLICT", "MODEL_OUTPUT_INVALID")
    out: dict[str, Any] = {"paired_n": len(ids)}
    if decide:
        out.update({"review_rule": REVIEW_RULE, "verdict": "COLLECTING"})
    if not ids:
        return out
    y = np.array([int(mine[i]["outcome"]) for i in ids], float)
    pm = np.array([float(mine[i]["home_win_probability"]) for i in ids])
    po = np.array([float(theirs[i]["home_win_probability"]) for i in ids])
    diff = (pm - y) ** 2 - (po - y) ** 2
    right_m = np.where(pm == 0.5, False, (pm > 0.5) == (y == 1))
    right_o = np.where(po == 0.5, False, (po > 0.5) == (y == 1))
    order = np.argsort(-diff)[:10]
    out.update({
        "frozen_brier": float(np.mean((pm - y) ** 2)), "other_brier": float(np.mean((po - y) ** 2)),
        "brier_diff": float(diff.mean()),
        "other_right_frozen_wrong": int((right_o & ~right_m).sum()),
        "frozen_right_other_wrong": int((right_m & ~right_o).sum()),
        "largest_losses": [
            {"official_event_id": ids[k], "event_game_date": str(mine[ids[k]]["event_game_date"]),
             "frozen": float(pm[k]), "other": float(po[k]), "home_win": int(y[k]),
             "brier_diff": float(diff[k])}
            for k in order if diff[k] > 0
        ],
    })
    if decide and len(ids) >= REVIEW_RULE["minimum_paired_games"]:
        _, day = np.unique([str(mine[i]["event_game_date"]) for i in ids], return_inverse=True)
        total, count = np.bincount(day, weights=diff), np.bincount(day)
        draws = np.random.default_rng(20261222).integers(0, len(total), (5000, len(total)))
        means = total[draws].sum(1) / count[draws].sum(1)
        low, high = (float(v) for v in np.percentile(means, [2.5, 97.5]))
        out["brier_diff_95ci"] = [low, high]
        out["verdict"] = "SUPPORTED_FOR_REVIEW" if out["brier_diff"] <= -0.01 and high < 0 else "NOT_SUPPORTED"
    return out


def _coverage(
    graded: Mapping[str, Any], outcomes: Mapping[str, Mapping[str, Any]], since: datetime | None,
) -> dict[str, Any]:
    """Settled games that started after the first capture and have no gradable capture."""
    if since is None:
        return {"eligible_n": 0, "graded_n": 0, "missing_n": 0, "missing": []}
    eligible = []
    for gid, o in outcomes.items():
        start = incumbent_lane._aware(o.get("scheduled_start_utc"))
        try:
            day = date.fromisoformat(str(o.get("game_date"))[:10])
        except ValueError:
            continue
        after = start > since if start is not None else day > since.date()
        if after and _gradable(o):
            eligible.append((str(o.get("game_date")), gid))
    missing = sorted(e for e in eligible if e[1] not in graded)
    return {
        "since": since.isoformat(), "eligible_n": len(eligible),
        "graded_n": len(eligible) - len(missing), "missing_n": len(missing),
        "missing": [{"official_event_id": gid, "game_date": day} for day, gid in missing[:_LIST_LIMIT]],
    }


def _lower_bound(db: Any, checksum: str) -> dict[str, Any]:
    rows = list(
        db.table(BOUND_TABLE).select("bound_calibrator_id").eq("artifact_checksum", checksum)
        .execute().data or []
    )
    if not rows:
        return {"status": "NOT_APPLICABLE", "reason": "no lower-bound calibrator exists for this artifact"}
    # A bound exists but this record does not evaluate it yet: say so loudly.
    return {"status": "BOUND_PRESENT_NOT_EVALUATED",
            "bound_calibrator_ids": sorted(str(r["bound_calibrator_id"]) for r in rows)}


def _lineage(reset: Sequence[Mapping[str, Any]], frozen_version: str | None) -> dict[str, Any]:
    newest = list(reversed(reset))[:_LIST_LIMIT]
    return {
        "season_reset_fits_n": len(reset),
        "pooled_into_record": False,
        "fits": [
            {
                "model_artifact_version": r.get("model_artifact_version"),
                "artifact_checksum": r.get("artifact_checksum"),
                "created_at": str(r.get("created_at")),
                "train_start_date": r.get("train_start_date"),
                "train_end_date": r.get("train_end_date"),
                "holdout_row_count": r.get("holdout_row_count"),
                "holdout_brier": r.get("holdout_brier"),
                "calibrator_linked": bool(r.get("calibrator_id")),
                "frozen": r.get("model_artifact_version") == frozen_version,
            }
            for r in newest
        ],
    }


def scorecard(db: Any, *, freeze: Mapping[str, Any] | None = None) -> dict[str, Any]:
    captures = _paged(lambda a, b: (
        db.table(TABLE)
        .select("capture_id,artifact_sha256,official_event_id,event_game_date,event_start_time_utc,"
                "home_team_id,away_team_id,home_win_probability,can_execute,created_at")
        .eq("challenger_id", LANE_ID).order("created_at").range(a, b)
    ))
    reset = season_reset_artifacts(db)
    out: dict[str, Any] = {
        "lineage": _lineage(reset, freeze.get("model_artifact_version") if freeze else None),
        "captures_n": len(captures),
    }
    if not captures:
        out.update({"graded_n": 0, "verdict": "COLLECTING", "review_rule": REVIEW_RULE})
        return out
    identities = {str(c.get("artifact_sha256")) for c in captures}
    if len(identities) != 1 or (freeze and identities != {freeze["identity_sha256"]}):
        raise FrozenRecordError("NBA_SEASON_RESET_FROZEN_IDENTITY_CHANGED", "MODEL_SCORER_FAILED")
    from v17.nba_event_identity import schedule_season_year
    seasons = {
        schedule_season_year(start) for start in
        (incumbent_lane._aware(c.get("event_start_time_utc")) for c in captures) if start is not None
    }
    outcomes = _outcomes(db, seasons)
    mine = grade(captures, outcomes)
    ids = sorted(mine)
    p = np.array([mine[i]["home_win_probability"] for i in ids], float)
    y = np.array([mine[i]["outcome"] for i in ids], float)
    home = p > 0.5
    months: dict[str, list[int]] = {}
    for k, i in enumerate(ids):
        months.setdefault(mine[i]["event_game_date"][:7], []).append(k)
    registered = _graded_rows(
        db, incumbent_lane.VERIFIED_VIEW, "official_event_id,model_artifact_version,home_win_probability,outcome")
    challenger = _graded_rows(
        db, CHALLENGER_GRADES_VIEW, "official_event_id,event_game_date,home_win_probability,outcome")
    vs_registered = _paired(mine, registered, decide=True)
    out.update({
        "graded_n": len(ids),
        "metrics": _metrics(p, y),
        "forecast_vs_actual": _reliability(p, y),
        "cohorts": {
            "home_pick": _metrics(p[home], y[home]),
            "away_pick": _metrics(p[~home], y[~home]),
            "by_month": {m: _metrics(p[k], y[k]) for m, k in sorted(months.items())},
        },
        "vs_registered_candidate": vs_registered,
        "vs_frozen_challenger": _paired(mine, challenger, decide=False),
        "verdict": vs_registered["verdict"],
        "review_rule": REVIEW_RULE,
        "coverage": _coverage(mine, outcomes, incumbent_lane._aware(captures[0].get("created_at"))),
    })
    if freeze:
        out["lower_bound"] = _lower_bound(db, str(freeze["model_artifact_checksum"]))
    return out


def _typed(stage: str, exc: Exception) -> dict[str, Any]:
    if isinstance(exc, FrozenRecordError):
        return {"status": "HELD" if stage == "freeze" else "FAILED",
                "reason_code": exc.code, "typed_failure": exc.typed_failure}
    return {"status": "FAILED", "typed_failure": "MODEL_SCORER_FAILED",
            "reason_code": f"NBA_SEASON_RESET_FROZEN_{stage.upper()}_{type(exc).__name__.upper()}"}


def run_nba_season_reset_frozen_forward_shadow(db: Any, **kwargs: Any) -> dict[str, Any]:
    """Freeze, capture, then score; each stage fails typed and alone.

    A held freeze skips capture but still reports lineage and any earlier record.
    """
    out: dict[str, Any] = {
        "lane": LANE_ID, "research_only": True, "freeze_rule": FREEZE_RULE,
        "automatic_certification": False, "automatic_promotion": False,
        "probability_publishable": False, "can_execute": CAN_EXECUTE,
    }
    frozen: tuple[dict[str, Any], dict[str, Any]] | None = None
    try:
        frozen = load_frozen(db)
        out["freeze"] = frozen[1]
    except Exception as exc:  # noqa: BLE001 - typed and isolated
        out["freeze"] = _typed("freeze", exc)
    if frozen is not None:
        try:
            out["capture"] = capture(db, frozen=frozen, **kwargs)
        except Exception as exc:  # noqa: BLE001 - typed and isolated
            out["capture"] = _typed("capture", exc)
    try:
        out["scorecard"] = scorecard(db, freeze=frozen[1] if frozen else None)
    except Exception as exc:  # noqa: BLE001 - typed and isolated
        out["scorecard"] = _typed("scorecard", exc)
    return out


def _run_and_log(db: Any) -> None:
    try:
        receipt = run_nba_season_reset_frozen_forward_shadow(db)
    except Exception as exc:  # noqa: BLE001 - never raise from a post-response task
        receipt = {"lane": LANE_ID, "status": "FAILED", "typed_failure": "MODEL_SCORER_FAILED",
                   "reason_code": f"NBA_SEASON_RESET_FROZEN_RUN_{type(exc).__name__.upper()}",
                   "can_execute": False}
    _log.warning(f"{LOG_PREFIX} {json.dumps(receipt, sort_keys=True, default=str)}")


def schedule_after_maintenance(
    background_tasks: Any, db: Any, candidate_receipt: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Queue the frozen record after the response, behind the same corpus check.

    Never raises. The receipt is written to the log under ``LOG_PREFIX``.
    """
    if candidate_receipt is None:
        return None
    base = {"lane": LANE_ID, "probability_publishable": False, "can_execute": False}
    if candidate_receipt.get("capture_corpus_verified") is not True:
        return {**base, "status": "SKIPPED", "reason_code": "NBA_CANDIDATE_CAPTURE_NOT_RUN"}
    try:
        background_tasks.add_task(_run_and_log, db)
    except Exception as exc:  # noqa: BLE001 - never fail maintenance on research capture
        return {**base, "status": "FAILED",
                "reason_code": f"NBA_SEASON_RESET_FROZEN_SCHEDULE_{type(exc).__name__.upper()}"}
    return {**base, "status": "SCHEDULED_AFTER_RESPONSE", "log_prefix": LOG_PREFIX}


__all__ = [
    "CAN_EXECUTE", "FREEZE_RULE", "LANE_ID", "LOG_PREFIX", "REVIEW_RULE", "VERSION_PREFIX",
    "capture", "grade", "identity_sha256", "load_frozen", "run_nba_season_reset_frozen_forward_shadow",
    "schedule_after_maintenance", "scorecard", "season_reset_artifacts",
]
