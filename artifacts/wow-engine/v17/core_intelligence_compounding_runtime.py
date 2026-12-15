"""Persistence/runtime for WOW V17 compounding intelligence.

This runtime is deliberately out of band from scoring. It reads immutable Core
Intelligence observations plus frozen source receipts, appends market/signal/
specialist memory, opens challenger proposals, and audits inert D1 candidates.
"""
from __future__ import annotations

from dataclasses import fields
from decimal import Decimal
from math import isclose, isfinite
from typing import Any, Callable, Mapping
from uuid import NAMESPACE_URL, uuid5

from fastapi import Depends, FastAPI, Query

from v17.core_intelligence import LearningHypothesis, evaluate_challenger
from v17.core_intelligence_compounding import (
    AUTHORITY,
    CAN_EXECUTE,
    ChallengerProposal,
    MarketMemoryObservation,
    PromotionReview,
    SignalMemoryObservation,
    build_challenger_proposals,
    build_market_memory,
    evaluate_promotion_review,
    extract_signal_memories,
    summarize_markets,
    summarize_signals,
    summarize_specialists,
)
from v17.core_intelligence_event_runtime import capture_settled_event_observations
from v17.postmortem_training_bridge import attach_trainer_handoffs, build_handoff_ledger_rows
from v17.core_intelligence_runtime import (
    capture_settled_prop_observations,
    intelligence_summary,
    load_observations,
)

PAGE_SIZE = 1000
IN_FILTER_CHUNK_SIZE = 200
DEFAULT_MAX_OBSERVATIONS = 5000
CERTIFICATION_RECEIPT_TABLE = "wow_d1_certification_evidence_receipts"
CHALLENGER_EVALUATION_TABLE = "wow_intelligence_challenger_evaluations"
EVALUATION_IDENTITY_VERSION = "WOW17_D1_CHALLENGER_EVALUATION_V1"


class CompoundingIntelligenceBoundaryError(RuntimeError):
    def __init__(self, boundary: str, error: BaseException) -> None:
        super().__init__(f"{boundary}: {type(error).__name__}")
        self.boundary = boundary
        self.error_type = type(error).__name__
        self.__cause__ = error


def _db_call(boundary: str, call: Callable[[], Any]) -> Any:
    try:
        return call()
    except CompoundingIntelligenceBoundaryError:
        raise
    except Exception as exc:
        raise CompoundingIntelligenceBoundaryError(boundary, exc) from exc


def _chunks(values: list[str], size: int = IN_FILTER_CHUNK_SIZE) -> list[list[str]]:
    return [values[index:index + size] for index in range(0, len(values), size)]


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    return None


def _text(value: Any) -> str | None:
    value = str(value or "").strip()
    return value or None


def _upsert_append_only(db: Any, table: str, rows: list[dict[str, Any]], conflict: str) -> int:
    if not rows:
        return 0
    for offset in range(0, len(rows), 250):
        chunk = rows[offset:offset + 250]
        _db_call(
            f"{table}.append",
            lambda chunk=chunk: db.table(table).upsert(
                chunk, on_conflict=conflict, ignore_duplicates=True
            ).execute(),
        )
    return len(rows)


def _fetch_by_ids(db: Any, table: str, id_field: str, ids: list[str], select_fields: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for chunk in _chunks(ids):
        rows = _db_call(
            f"{table}.source_lookup",
            lambda chunk=chunk: db.table(table)
            .select(select_fields)
            .in_(id_field, chunk)
            .execute().data or [],
        )
        for raw in rows:
            if raw.get(id_field):
                out[str(raw[id_field])] = dict(raw)
    return out


def _source_receipts(db: Any, observations: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    prop_ids = [str(r["source_prediction_id"]) for r in observations if r.get("source_prediction_kind") == "PROP"]
    event_ids = [str(r["source_prediction_id"]) for r in observations if r.get("source_prediction_kind") == "EVENT"]

    prop_predictions = _fetch_by_ids(
        db, "wow_predictions", "prediction_id", prop_ids,
        "prediction_id,sport,market_type,market_family,stat_type,direction,controlling_specialist,"
        "model_family,model_artifact_version,raw_model_probability,independent_model_probability,"
        "calibrated_probability,market_prior_probability,market_prior_quality,market_prior_weight,"
        "reference_market_probability_raw,effective_sample_size,regime_probability_sum,"
        "regime_probabilities_json,primary_failure_path,failure_cause_tags"
    ) if prop_ids else {}
    prop_outcomes = _fetch_by_ids(
        db, "wow_outcomes", "prediction_id", prop_ids,
        "prediction_id,closing_market_probability"
    ) if prop_ids else {}

    event_predictions = _fetch_by_ids(
        db, "wow_event_predictions", "event_prediction_id", event_ids,
        "event_prediction_id,sport,league,market_family,controlling_specialist,model_version,model_artifact_id,"
        "projected_runs_home,projected_runs_away,tie_after_9_probability,home_wins_extras_given_tie,"
        "away_wins_extras_given_tie,market_prior_home_probability,market_prior_weight,market_prior_quality,"
        "favorite_side,favorite_failure_paths_json,largest_favorite_loss_path,favorite_failure_path_probability,"
        "underdog_upset_path_json,home_starter_status,away_starter_status,home_lineup_status,away_lineup_status"
    ) if event_ids else {}
    event_outcomes = _fetch_by_ids(
        db, "wow_event_outcomes", "event_prediction_id", event_ids,
        "event_prediction_id,closing_market_home_probability"
    ) if event_ids else {}
    return prop_predictions, prop_outcomes, event_predictions, event_outcomes


def _hypotheses_from_summary(summary: Mapping[str, Any]) -> list[LearningHypothesis]:
    allowed = {field.name for field in fields(LearningHypothesis)}
    out = []
    for raw in summary.get("hypotheses") or []:
        payload = {key: value for key, value in dict(raw).items() if key in allowed}
        out.append(LearningHypothesis(**payload))
    return out


def _score(value: Any) -> float | None:
    number = _float(value)
    return number if number is not None and isfinite(number) and number >= 0.0 else None


def _champion_comparison(metrics: Mapping[str, Any], *, test_rows: int) -> dict[str, Any] | None:
    """Return the trainer's incumbent comparison only when it is identified and same-size.

    Trainers persist the comparison nested under ``champion_comparison``. The
    naive research baseline (``baseline_brier``) is not an incumbent and is never
    substituted. Anything unidentified, unequal in size, or inconsistent with the
    candidate's own holdout score is treated as missing.
    """
    raw = metrics.get("champion_comparison")
    if not isinstance(raw, Mapping) or raw.get("same_validation_n") is not True:
        return None
    version = _text(raw.get("champion_model_artifact_version"))
    champion_n, candidate_n = raw.get("champion_validation_n"), raw.get("candidate_validation_n")
    if version is None or type(champion_n) is not int or type(candidate_n) is not int:
        return None
    if not (champion_n == candidate_n == test_rows > 0):
        return None
    champion_brier, candidate_brier = _score(raw.get("champion_brier")), _score(raw.get("candidate_brier"))
    own_brier = _score(metrics.get("calibrated_brier"))
    if champion_brier is None or candidate_brier is None or own_brier is None:
        return None
    if not isclose(candidate_brier, own_brier, rel_tol=0.0, abs_tol=1e-12):
        return None
    return {
        "champion_version": version,
        "champion_brier": champion_brier,
        "champion_log_loss": _score(raw.get("champion_log_loss")),
        "champion_ece": _score(raw.get("champion_ece")),
    }


def _receipt_identity(row: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(row.get("candidate_id") or "").strip().lower(),
        str(row.get("model_artifact_version") or "").strip(),
        str(row.get("training_dataset_hash") or "").strip().lower(),
        str(row.get("artifact_checksum") or "").strip().lower(),
    )


def _replay_passes(db: Any) -> set[tuple[str, str, str, str]]:
    """Exact candidate identities whose newest certification receipt replayed PASS.

    Rows are read newest first, so a later FAIL revokes an earlier PASS and
    truncation can only drop older receipts. The receipt's source status is
    ignored: a technical replay never grants independent source review.
    """
    rows = _db_call(
        f"{CERTIFICATION_RECEIPT_TABLE}.intelligence_review",
        lambda: db.table(CERTIFICATION_RECEIPT_TABLE)
        .select(
            "candidate_id,model_artifact_version,training_dataset_hash,artifact_checksum,"
            "replay_status,created_at"
        )
        .order("created_at", desc=True)
        .limit(PAGE_SIZE)
        .execute().data or [],
    )
    newest: dict[tuple[str, str, str, str], str] = {}
    for raw in rows:
        identity = _receipt_identity(raw)
        if all(identity):
            newest.setdefault(identity, str(raw.get("replay_status") or "").strip().upper())
    return {identity for identity, status in newest.items() if status == "PASS"}


def _evaluation_row(
    raw: Mapping[str, Any], review: PromotionReview, champion_version: str
) -> dict[str, Any]:
    """Build one append-only evaluation keyed by fitted content, not training commit."""
    evaluation = evaluate_challenger(
        challenger_id=review.challenger_id,
        cohort_key_value=f"{review.target_key}|CHAMPION:{champion_version}",
        holdout_n=review.holdout_n,
        champion_brier=review.champion_brier,
        challenger_brier=review.challenger_brier,
        champion_log_loss=review.champion_log_loss,
        challenger_log_loss=review.challenger_log_loss,
    ).as_dict()
    scores = (
        review.champion_brier, review.challenger_brier,
        review.champion_log_loss, review.challenger_log_loss,
    )
    evaluation["evaluation_id"] = str(uuid5(NAMESPACE_URL, "|".join((
        EVALUATION_IDENTITY_VERSION,
        evaluation["cohort_key"],
        str(raw.get("artifact_checksum") or "").strip().lower(),
        str(review.holdout_n),
        *("NONE" if score is None else f"{score:.12f}" for score in scores),
    ))))
    return evaluation


def _candidate_promotion_evidence(db: Any) -> tuple[list[PromotionReview], list[dict[str, Any]]]:
    rows = _db_call(
        "wow_d1_candidate_artifacts.intelligence_review",
        lambda: db.table("wow_d1_candidate_artifacts")
        .select(
            "candidate_id,sport,league,market_family,model_family,model_artifact_version,validation_metrics,"
            "training_dataset_hash,artifact_checksum,created_at,"
            "test_rows,research_screen_pass,source_review_status,lifecycle_state,promoted,active,"
            "automatic_certification,automatic_promotion,probability_publishable,can_execute"
        )
        .order("created_at", desc=True)
        .limit(1000)
        .execute().data or [],
    )
    replay_passes = _replay_passes(db)
    reviews: list[PromotionReview] = []
    evaluations: dict[str, dict[str, Any]] = {}
    for raw in rows:
        metrics = raw.get("validation_metrics") if isinstance(raw.get("validation_metrics"), Mapping) else {}
        test_rows = int(raw.get("test_rows") or 0)
        comparison = _champion_comparison(metrics, test_rows=test_rows)
        challenger_brier = (
            metrics.get("challenger_brier")
            if metrics.get("challenger_brier") is not None
            else metrics.get("calibrated_brier", metrics.get("test_brier"))
        )
        challenger_log = (
            metrics.get("challenger_log_loss")
            if metrics.get("challenger_log_loss") is not None
            else metrics.get("calibrated_log_loss", metrics.get("test_log_loss"))
        )
        target_key = "|".join((
            str(raw.get("sport") or "UNKNOWN_SPORT"),
            str(raw.get("league") or "UNKNOWN_LEAGUE"),
            str(raw.get("market_family") or "UNKNOWN_MARKET"),
            str(raw.get("model_family") or "UNKNOWN_MODEL"),
        ))
        champion = comparison or {}
        review = evaluate_promotion_review(
            challenger_id=str(raw.get("candidate_id") or raw.get("model_artifact_version") or "UNKNOWN_CANDIDATE"),
            target_key=target_key,
            holdout_n=test_rows,
            champion_brier=champion.get("champion_brier"),
            challenger_brier=challenger_brier,
            champion_log_loss=champion.get("champion_log_loss"),
            challenger_log_loss=challenger_log,
            champion_calibration_error=champion.get("champion_ece"),
            challenger_calibration_error=metrics.get("challenger_calibration_error", metrics.get("ece", metrics.get("calibrated_ece"))),
            source_review_pass=str(raw.get("source_review_status") or "").upper() == "PASS",
            certification_replay_pass=_receipt_identity(raw) in replay_passes,
        )
        reviews.append(review)
        if comparison is not None and review.brier_improvement is not None:
            evaluation = _evaluation_row(raw, review, comparison["champion_version"])
            # Rows are newest first: the oldest registration keeps the identity.
            evaluations[evaluation["evaluation_id"]] = evaluation
    return reviews, [evaluations[key] for key in sorted(evaluations)]


def run_compounding_memory_cycle(
    db: Any,
    *,
    min_samples: int = 30,
    max_observations: int = DEFAULT_MAX_OBSERVATIONS,
    base_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    observations_dc = load_observations(db, max_observations=max_observations)
    observations = [row.as_dict() for row in observations_dc]
    prop_predictions, prop_outcomes, event_predictions, event_outcomes = _source_receipts(db, observations)

    market_rows: list[MarketMemoryObservation] = []
    signal_rows: list[SignalMemoryObservation] = []
    specialist_inputs: list[dict[str, Any]] = []

    for observation in observations:
        source_id = str(observation.get("source_prediction_id") or "")
        kind = str(observation.get("source_prediction_kind") or "").upper()
        if kind == "PROP":
            prediction = prop_predictions.get(source_id)
            if prediction is None:
                continue
            outcome = prop_outcomes.get(source_id, {})
            specialist_id = _text(prediction.get("controlling_specialist")) or _text(observation.get("model_family"))
            opening = prediction.get("market_prior_probability")
            if opening is None:
                opening = prediction.get("reference_market_probability_raw")
            closing = outcome.get("closing_market_probability")
        elif kind == "EVENT":
            prediction = event_predictions.get(source_id)
            if prediction is None:
                continue
            outcome = event_outcomes.get(source_id, {})
            specialist_id = _text(prediction.get("controlling_specialist")) or _text(observation.get("model_family"))
            opening = prediction.get("market_prior_home_probability")
            closing = outcome.get("closing_market_home_probability")
        else:
            continue

        market_rows.append(build_market_memory(
            observation,
            opening_market_probability=opening,
            closing_market_probability=closing,
            specialist_id=specialist_id,
        ))
        signal_rows.extend(extract_signal_memories(
            observation, prediction, specialist_id=specialist_id
        ))
        specialist = dict(observation)
        specialist["specialist_id"] = specialist_id
        specialist_inputs.append(specialist)

    market_scorecards = summarize_markets(market_rows, min_samples=min_samples)
    signal_scorecards = summarize_signals(signal_rows, min_samples=max(10, min_samples // 2))
    specialist_scorecards = summarize_specialists(
        specialist_inputs, market_rows, min_samples=min_samples
    )

    summary = base_summary or intelligence_summary(
        db,
        min_samples=min_samples,
        max_observations=max_observations,
        persist_hypotheses=True,
    )
    hypotheses = _hypotheses_from_summary(summary)
    proposals = build_challenger_proposals(
        hypotheses=hypotheses,
        signal_scorecards=signal_scorecards,
        market_scorecards=market_scorecards,
        specialist_scorecards=specialist_scorecards,
    )
    # Attach deterministic handoffs to existing append-only proposal recipes.
    # A routed handoff is not a trained candidate or a promotion decision.
    proposal_rows, trainer_handoffs = attach_trainer_handoffs(proposals)
    trainer_handoff_ready_n = sum(row.get("handoff_status") == "ROUTED" for row in trainer_handoffs)
    trainer_handoff_hold_n = sum(row.get("handoff_status") == "HOLD" for row in trainer_handoffs)
    promotion_reviews, challenger_evaluations = _candidate_promotion_evidence(db)

    persisted = {
        "market_observations": _upsert_append_only(
            db, "wow_intelligence_market_observations",
            [r.as_dict() for r in market_rows], "market_memory_id"
        ),
        "signal_observations": _upsert_append_only(
            db, "wow_intelligence_signal_observations",
            [r.as_dict() for r in signal_rows], "signal_memory_id"
        ),
        "market_scorecards": _upsert_append_only(
            db, "wow_intelligence_market_scorecards",
            [r.as_dict() for r in market_scorecards], "snapshot_id"
        ),
        "signal_scorecards": _upsert_append_only(
            db, "wow_intelligence_signal_scorecards",
            [r.as_dict() for r in signal_scorecards], "snapshot_id"
        ),
        "specialist_scorecards": _upsert_append_only(
            db, "wow_intelligence_specialist_scorecards",
            [r.as_dict() for r in specialist_scorecards], "snapshot_id"
        ),
        "challenger_proposals": _upsert_append_only(
            db, "wow_intelligence_challenger_proposals",
            proposal_rows, "proposal_id"
        ),
        "trainer_handoffs": _upsert_append_only(
            db, "wow_intelligence_trainer_handoffs",
            build_handoff_ledger_rows(trainer_handoffs), "handoff_id"
        ),
        "promotion_reviews": _upsert_append_only(
            db, "wow_intelligence_promotion_reviews",
            [r.as_dict() for r in promotion_reviews], "review_id"
        ),
        "challenger_evaluations": _upsert_append_only(
            db, CHALLENGER_EVALUATION_TABLE, challenger_evaluations, "evaluation_id"
        ),
    }

    return {
        "status": "PASS",
        "authority": AUTHORITY,
        "can_execute": CAN_EXECUTE,
        "observation_n": len(observations),
        "market_memory_n": len(market_rows),
        "signal_memory_n": len(signal_rows),
        "market_scorecard_n": len(market_scorecards),
        "signal_scorecard_n": len(signal_scorecards),
        "specialist_scorecard_n": len(specialist_scorecards),
        "challenger_proposal_n": len(proposals),
        "trainer_handoff_n": len(trainer_handoffs),
        "trainer_handoff_ready_n": trainer_handoff_ready_n,
        "trainer_handoff_hold_n": trainer_handoff_hold_n,
        "trainer_handoff_ledger_write_attempt_n": persisted["trainer_handoffs"],
        "trainer_handoff_persistence_skip_n": len(trainer_handoffs) - persisted["trainer_handoffs"],
        "trainer_handoffs": trainer_handoffs,
        "challenger_evaluation_n": len(challenger_evaluations),
        "promotion_review_n": len(promotion_reviews),
        "promotion_eligible_n": sum(1 for row in promotion_reviews if row.eligible_for_governed_review),
        "persisted": persisted,
        "market_scorecards": [r.as_dict() for r in market_scorecards],
        "specialist_scorecards": [r.as_dict() for r in specialist_scorecards],
        "challenger_proposals": proposal_rows,
        "promotion_reviews": [r.as_dict() for r in promotion_reviews],
    }


def run_full_intelligence_cycle(
    db: Any,
    *,
    max_outcomes: int = 1000,
    max_observations: int = DEFAULT_MAX_OBSERVATIONS,
    min_samples: int = 30,
) -> dict[str, Any]:
    prop_capture = capture_settled_prop_observations(db, max_outcomes=max_outcomes)
    event_capture = capture_settled_event_observations(db, max_outcomes=max_outcomes)
    summary = intelligence_summary(
        db,
        min_samples=min_samples,
        max_observations=max_observations,
        persist_hypotheses=True,
    )
    compounding = run_compounding_memory_cycle(
        db,
        min_samples=min_samples,
        max_observations=max_observations,
        base_summary=summary,
    )
    return {
        "status": "PASS",
        "prop_capture": prop_capture,
        "event_capture": event_capture,
        "core": summary,
        "compounding": compounding,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def install_compounding_intelligence_routes(
    app: FastAPI,
    *,
    get_client_fn: Callable[[], Any],
    auth_dependency: Any | None = None,
) -> bool:
    if getattr(app.state, "v17_compounding_intelligence_routes_installed", False):
        return True
    dependencies = [Depends(auth_dependency)] if callable(auth_dependency) else []

    @app.post(
        "/v17/intelligence/full-cycle",
        operation_id="runWowV17FullIntelligenceCycle",
        dependencies=dependencies,
    )
    def full_cycle(
        max_outcomes: int = Query(default=1000, ge=1, le=5000),
        max_observations: int = Query(default=DEFAULT_MAX_OBSERVATIONS, ge=1, le=20000),
        min_samples: int = Query(default=30, ge=10, le=1000),
    ):
        return run_full_intelligence_cycle(
            get_client_fn(),
            max_outcomes=max_outcomes,
            max_observations=max_observations,
            min_samples=min_samples,
        )

    @app.get(
        "/v17/intelligence/compounding-summary",
        operation_id="getWowV17CompoundingIntelligenceSummary",
        dependencies=dependencies,
    )
    def compounding_summary(
        max_observations: int = Query(default=DEFAULT_MAX_OBSERVATIONS, ge=1, le=20000),
        min_samples: int = Query(default=30, ge=10, le=1000),
    ):
        return run_compounding_memory_cycle(
            get_client_fn(),
            max_observations=max_observations,
            min_samples=min_samples,
        )

    app.state.v17_compounding_intelligence_routes_installed = True
    return True


__all__ = [
    "CAN_EXECUTE",
    "CompoundingIntelligenceBoundaryError",
    "run_compounding_memory_cycle",
    "run_full_intelligence_cycle",
    "install_compounding_intelligence_routes",
]
