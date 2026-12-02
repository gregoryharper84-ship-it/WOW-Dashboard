"""WOW V17: read-only, sport/market-agnostic forward outcome-quality monitor.

Observability companion to the governed WOW V17 calibration and grading stack.
Computes accuracy, proper-score, calibration-error, lower-bound reliability,
probability-band stratification, Brier skill vs climatology, and time-window
drift diagnostics across settled binary predictions grouped by
(sport, market, model_id).

Explicitly non-authoritative:
- Never sets probability_publishable, certification, or calibration-health PASS.
- Never modifies probability behavior, thresholds, or database state.
- can_execute is always False; authority is always OBSERVABILITY_ONLY.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
from statistics import mean
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence

from v17.llp_postmortem_recalibration import brier_score, log_loss

CAN_EXECUTE = False
AUTHORITY = "OBSERVABILITY_ONLY"
PROBABILITY_PUBLISHABLE = False
CERTIFICATION_GRANTED = False
CALIBRATION_HEALTH_GATE_OVERRIDE = False

DEFAULT_MIN_SAMPLE_SIZE = 30
DEFAULT_ECE_BINS = 10
DEFAULT_DRIFT_WINDOW_DAYS = 14
DEFAULT_MIN_DRIFT_WINDOW_N = 10

STATUS_INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"
STATUS_OBSERVED_DIAGNOSTIC_ONLY = "OBSERVED_DIAGNOSTIC_ONLY"

ANOMALY_INVALID_PROBABILITY = "INVALID_PROBABILITY"
ANOMALY_INVALID_OUTCOME = "INVALID_OUTCOME"

PROBABILITY_BANDS: tuple[tuple[str, float, float], ...] = (
    ("heavy_favorite", 0.7, 1.0),
    ("moderate_favorite", 0.5, 0.7),
    ("underdog", 0.0, 0.5),
)


@dataclass(frozen=True)
class OutcomeQualityRecord:
    """Normalized prediction/outcome row for cross-sport outcome-quality reporting."""

    sport: str
    market: str
    model_id: str
    predicted_probability: Any
    outcome: Any = None  # 1/0, True/False, "WIN"/"LOSS"/"HIT"/"MISS", "PUSH", "VOID", or None (pending)
    push: bool = False
    void: bool = False
    calibrated_lower_bound: Any = None
    event_timestamp: Any = None
    prediction_id: str | None = None
    source_table: str | None = None


def _parse_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.utcoffset() is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def _normalize_as_of_utc(as_of_utc: datetime | None) -> datetime:
    if as_of_utc is None:
        return datetime.now(timezone.utc)
    if as_of_utc.utcoffset() is None:
        return as_of_utc.replace(tzinfo=timezone.utc)
    return as_of_utc.astimezone(timezone.utc)


def _strict_probability(value: Any) -> float | None:
    """Return float p if strictly inside (0, 1), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    p = float(value)
    if not math.isfinite(p) or not (0.0 < p < 1.0):
        return None
    return p


def _optional_lower_bound(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    lb = float(value)
    if not math.isfinite(lb) or not (0.0 <= lb <= 1.0):
        return None
    return lb


def _classify_outcome(record: OutcomeQualityRecord) -> tuple[str, float | None]:
    """Classify a record's settlement state into one of:
    ('PUSH', None), ('VOID', None), ('PENDING', None),
    ('BINARY', 0.0|1.0), ('INVALID_OUTCOME', None).
    """
    if record.void:
        return ("VOID", None)
    if record.push:
        return ("PUSH", None)

    raw = record.outcome
    if raw is None:
        return ("PENDING", None)
    if isinstance(raw, bool):
        return ("BINARY", 1.0 if raw else 0.0)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw == 1 or raw == 1.0:
            return ("BINARY", 1.0)
        if raw == 0 or raw == 0.0:
            return ("BINARY", 0.0)
        return ("INVALID_OUTCOME", None)
    if isinstance(raw, str):
        token = raw.strip().upper()
        if not token or token in ("PENDING", "UNSETTLED", "OPEN"):
            return ("PENDING", None)
        if token in ("PUSH", "TIE", "DRAW_PUSH"):
            return ("PUSH", None)
        if token in ("VOID", "CANCELLED", "CANCELED", "NO_ACTION", "DNP_VOID"):
            return ("VOID", None)
        if token in ("WIN", "HIT", "1", "TRUE"):
            return ("BINARY", 1.0)
        if token in ("LOSS", "MISS", "0", "FALSE"):
            return ("BINARY", 0.0)
    return ("INVALID_OUTCOME", None)


def _compute_ece_and_bins(
    rows: Sequence[tuple[float, float, float | None]],
    *,
    n_bins: int = DEFAULT_ECE_BINS,
) -> tuple[float, dict[str, Any]]:
    """Compute fixed-bin ECE and per-bin lower-bound reliability."""
    if not rows:
        return 0.0, {
            "available": False,
            "bins_evaluated": 0,
            "bins_below_lower_bound": 0,
            "fraction_bins_below_lower_bound": None,
            "bins": [],
        }

    bucketed: dict[int, list[tuple[float, float, float | None]]] = defaultdict(list)
    for p, y, lb in rows:
        idx = min(int(p * n_bins), n_bins - 1)
        bucketed[idx].append((p, y, lb))

    total = len(rows)
    ece = 0.0
    lb_bins_evaluated = 0
    lb_bins_below = 0
    bin_details: list[dict[str, Any]] = []

    for idx in sorted(bucketed.keys()):
        members = bucketed[idx]
        count = len(members)
        mean_p = mean(item[0] for item in members)
        obs_freq = mean(item[1] for item in members)
        ece += (count / total) * abs(obs_freq - mean_p)

        lb_members = [(item[1], item[2]) for item in members if item[2] is not None]
        mean_lb: float | None = None
        lb_obs_freq: float | None = None
        below_lb: bool | None = None
        if lb_members:
            mean_lb = mean(lb for _, lb in lb_members)
            lb_obs_freq = mean(y for y, _ in lb_members)
            below_lb = lb_obs_freq < mean_lb
            lb_bins_evaluated += 1
            if below_lb:
                lb_bins_below += 1

        bin_details.append(
            {
                "bin_index": idx,
                "bin_lower": round(idx / n_bins, 6),
                "bin_upper": round((idx + 1) / n_bins, 6),
                "n": count,
                "mean_predicted_p": round(mean_p, 6),
                "observed_frequency": round(obs_freq, 6),
                "abs_calibration_error": round(abs(obs_freq - mean_p), 6),
                "lower_bound_n": len(lb_members),
                "lower_bound_observed_frequency": (
                    round(lb_obs_freq, 6) if lb_obs_freq is not None else None
                ),
                "mean_calibrated_lower_bound": round(mean_lb, 6) if mean_lb is not None else None,
                "observed_below_lower_bound": below_lb,
            }
        )

    lb_summary = {
        "available": lb_bins_evaluated > 0,
        "bins_evaluated": lb_bins_evaluated,
        "bins_below_lower_bound": lb_bins_below,
        "fraction_bins_below_lower_bound": (
            round(lb_bins_below / lb_bins_evaluated, 6) if lb_bins_evaluated > 0 else None
        ),
        "bins": bin_details,
    }
    return ece, lb_summary


def _compute_band_stratification(
    rows: Sequence[tuple[float, float]],
) -> dict[str, dict[str, Any]]:
    total = len(rows)
    result: dict[str, dict[str, Any]] = {}
    for name, low, high in PROBABILITY_BANDS:
        if name == "heavy_favorite":
            members = [(p, y) for p, y in rows if p >= low]
        elif name == "moderate_favorite":
            members = [(p, y) for p, y in rows if low <= p < high]
        else:
            members = [(p, y) for p, y in rows if p < high]

        n = len(members)
        if n == 0:
            result[name] = {
                "range": f"[{low}, {high})" if name != "heavy_favorite" else f"[{low}, 1.0)",
                "n": 0,
                "share": 0.0,
                "hit_rate": None,
                "mean_predicted_p": None,
                "brier": None,
                "log_loss": None,
            }
        else:
            result[name] = {
                "range": f"[{low}, {high})" if name != "heavy_favorite" else f"[{low}, 1.0)",
                "n": n,
                "share": round(n / total, 6) if total > 0 else 0.0,
                "hit_rate": round(mean(y for _, y in members), 6),
                "mean_predicted_p": round(mean(p for p, _ in members), 6),
                "brier": round(mean(brier_score(p, y) for p, y in members), 6),
                "log_loss": round(mean(log_loss(p, y) for p, y in members), 6),
            }
    return result


def _compute_window_metrics(
    rows: Sequence[tuple[float, float, float | None]],
    *,
    n_bins: int,
) -> dict[str, float] | None:
    if not rows:
        return None
    hit_rate = mean(y for _, y, _ in rows)
    mean_p = mean(p for p, _, _ in rows)
    brier = mean(brier_score(p, y) for p, y, _ in rows)
    ll = mean(log_loss(p, y) for p, y, _ in rows)
    ece, _ = _compute_ece_and_bins(rows, n_bins=n_bins)
    return {
        "hit_rate": hit_rate,
        "mean_predicted_p": mean_p,
        "brier": brier,
        "log_loss": ll,
        "ece": ece,
    }


def _compute_drift(
    timestamped_rows: Sequence[tuple[datetime, float, float, float | None]],
    *,
    as_of_utc: datetime,
    drift_window_days: int,
    min_drift_window_n: int,
    n_bins: int,
) -> dict[str, Any]:
    cutoff = as_of_utc - timedelta(days=drift_window_days)
    recent = [(p, y, lb) for ts, p, y, lb in timestamped_rows if cutoff <= ts <= as_of_utc]
    prior = [(p, y, lb) for ts, p, y, lb in timestamped_rows if ts < cutoff]

    base: dict[str, Any] = {
        "window_days": drift_window_days,
        "cutoff_utc": cutoff.isoformat(),
        "min_window_n": min_drift_window_n,
        "recent_n": len(recent),
        "prior_n": len(prior),
    }

    if len(recent) < min_drift_window_n or len(prior) < min_drift_window_n:
        base.update(
            {
                "status": STATUS_INSUFFICIENT_SAMPLE,
                "brier_delta": None,
                "log_loss_delta": None,
                "hit_rate_delta": None,
                "mean_predicted_p_delta": None,
                "ece_delta": None,
            }
        )
        return base

    recent_m = _compute_window_metrics(recent, n_bins=n_bins)
    prior_m = _compute_window_metrics(prior, n_bins=n_bins)
    assert recent_m is not None and prior_m is not None

    base.update(
        {
            "status": STATUS_OBSERVED_DIAGNOSTIC_ONLY,
            "recent_brier": round(recent_m["brier"], 6),
            "prior_brier": round(prior_m["brier"], 6),
            "brier_delta": round(recent_m["brier"] - prior_m["brier"], 6),
            "log_loss_delta": round(recent_m["log_loss"] - prior_m["log_loss"], 6),
            "hit_rate_delta": round(recent_m["hit_rate"] - prior_m["hit_rate"], 6),
            "mean_predicted_p_delta": round(
                recent_m["mean_predicted_p"] - prior_m["mean_predicted_p"], 6
            ),
            "ece_delta": round(recent_m["ece"] - prior_m["ece"], 6),
        }
    )
    return base


def build_outcome_quality_report(
    records: Iterable[OutcomeQualityRecord],
    *,
    min_sample_size: int = DEFAULT_MIN_SAMPLE_SIZE,
    n_bins: int = DEFAULT_ECE_BINS,
    drift_window_days: int = DEFAULT_DRIFT_WINDOW_DAYS,
    min_drift_window_n: int = DEFAULT_MIN_DRIFT_WINDOW_N,
    as_of_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build a read-only, non-authoritative cross-sport outcome-quality report."""
    if isinstance(min_sample_size, bool) or min_sample_size < 1:
        raise ValueError("INVALID_MIN_SAMPLE_SIZE")
    if isinstance(n_bins, bool) or not (2 <= n_bins <= 100):
        raise ValueError("INVALID_ECE_BINS")
    if isinstance(drift_window_days, bool) or drift_window_days < 1:
        raise ValueError("INVALID_DRIFT_WINDOW_DAYS")
    if isinstance(min_drift_window_n, bool) or min_drift_window_n < 1:
        raise ValueError("INVALID_MIN_DRIFT_WINDOW_N")

    now_utc = _normalize_as_of_utc(as_of_utc)

    grouped: dict[tuple[str, str, str], list[OutcomeQualityRecord]] = defaultdict(list)
    total_rows_in = 0
    for rec in records:
        ts = _parse_utc(rec.event_timestamp)
        if ts is not None and ts > now_utc:
            continue
        total_rows_in += 1
        key = (
            (rec.sport or "UNKNOWN").strip().upper(),
            (rec.market or "UNKNOWN").strip().upper(),
            (rec.model_id or "UNKNOWN").strip(),
        )
        grouped[key].append(rec)

    groups_out: list[dict[str, Any]] = []
    total_binary = 0
    total_push = 0
    total_void = 0
    total_pending = 0
    total_invalid_p = 0
    total_invalid_outcome = 0

    for (sport, market, model_id) in sorted(grouped.keys()):
        items = grouped[(sport, market, model_id)]
        valid_binary: list[tuple[float, float, float | None]] = []
        timestamped_binary: list[tuple[datetime, float, float, float | None]] = []
        push_n = 0
        void_n = 0
        pending_n = 0
        invalid_p_n = 0
        invalid_outcome_n = 0
        anomalies: list[dict[str, Any]] = []

        for item in items:
            state, y = _classify_outcome(item)
            if state == "PUSH":
                push_n += 1
                continue
            if state == "VOID":
                void_n += 1
                continue
            if state == "PENDING":
                pending_n += 1
                continue
            if state == "INVALID_OUTCOME":
                invalid_outcome_n += 1
                anomalies.append(
                    {
                        "code": ANOMALY_INVALID_OUTCOME,
                        "prediction_id": item.prediction_id,
                        "raw_outcome": item.outcome,
                    }
                )
                continue

            p = _strict_probability(item.predicted_probability)
            if p is None:
                invalid_p_n += 1
                anomalies.append(
                    {
                        "code": ANOMALY_INVALID_PROBABILITY,
                        "prediction_id": item.prediction_id,
                        "raw_probability": item.predicted_probability,
                    }
                )
                continue

            assert y is not None
            lb = _optional_lower_bound(item.calibrated_lower_bound)
            valid_binary.append((p, y, lb))
            ts = _parse_utc(item.event_timestamp)
            if ts is not None:
                timestamped_binary.append((ts, p, y, lb))

        total_group = len(items)
        n = len(valid_binary)
        settled_n = n + push_n + void_n
        coverage = round(settled_n / total_group, 6) if total_group > 0 else 0.0
        binary_coverage = round(n / total_group, 6) if total_group > 0 else 0.0

        total_binary += n
        total_push += push_n
        total_void += void_n
        total_pending += pending_n
        total_invalid_p += invalid_p_n
        total_invalid_outcome += invalid_outcome_n

        status = STATUS_OBSERVED_DIAGNOSTIC_ONLY if n >= min_sample_size else STATUS_INSUFFICIENT_SAMPLE

        if n > 0:
            hit_rate = mean(y for _, y, _ in valid_binary)
            mean_p = mean(p for p, _, _ in valid_binary)
            brier = mean(brier_score(p, y) for p, y, _ in valid_binary)
            ll = mean(log_loss(p, y) for p, y, _ in valid_binary)
            climatology_brier = hit_rate * (1.0 - hit_rate)
            brier_skill = (
                round(1.0 - (brier / climatology_brier), 6)
                if climatology_brier > 0.0
                else None
            )
            ece, lb_reliability = _compute_ece_and_bins(valid_binary, n_bins=n_bins)
            bands = _compute_band_stratification([(p, y) for p, y, _ in valid_binary])
        else:
            hit_rate = None
            mean_p = None
            brier = None
            ll = None
            climatology_brier = None
            brier_skill = None
            ece = None
            lb_reliability = {
                "available": False,
                "bins_evaluated": 0,
                "bins_below_lower_bound": 0,
                "fraction_bins_below_lower_bound": None,
                "bins": [],
            }
            bands = _compute_band_stratification([])

        drift = _compute_drift(
            timestamped_binary,
            as_of_utc=now_utc,
            drift_window_days=drift_window_days,
            min_drift_window_n=min_drift_window_n,
            n_bins=n_bins,
        )

        groups_out.append(
            {
                "sport": sport,
                "market": market,
                "model_id": model_id,
                "status": status,
                "min_sample_size": min_sample_size,
                "n": n,
                "total_rows": total_group,
                "settled_n": settled_n,
                "push_n": push_n,
                "void_n": void_n,
                "pending_n": pending_n,
                "invalid_probability_n": invalid_p_n,
                "invalid_outcome_n": invalid_outcome_n,
                "coverage": coverage,
                "binary_coverage": binary_coverage,
                "hit_rate": round(hit_rate, 6) if hit_rate is not None else None,
                "mean_predicted_p": round(mean_p, 6) if mean_p is not None else None,
                "brier": round(brier, 6) if brier is not None else None,
                "brier_climatology": (
                    round(climatology_brier, 6) if climatology_brier is not None else None
                ),
                "brier_skill_vs_climatology": brier_skill,
                "log_loss": round(ll, 6) if ll is not None else None,
                "ece": round(ece, 6) if ece is not None else None,
                "lower_bound_reliability": lb_reliability,
                "probability_bands": bands,
                "drift": drift,
                "typed_anomalies": anomalies,
                "can_execute": CAN_EXECUTE,
                "authority": AUTHORITY,
                "probability_publishable": PROBABILITY_PUBLISHABLE,
            }
        )

    return {
        "as_of_utc": now_utc.isoformat(),
        "can_execute": CAN_EXECUTE,
        "authority": AUTHORITY,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "certification_granted": CERTIFICATION_GRANTED,
        "calibration_health_gate_override": CALIBRATION_HEALTH_GATE_OVERRIDE,
        "min_sample_size": min_sample_size,
        "n_bins": n_bins,
        "drift_window_days": drift_window_days,
        "reconciliation": {
            "total_rows_in": total_rows_in,
            "settled_binary_n": total_binary,
            "push_n": total_push,
            "void_n": total_void,
            "pending_n": total_pending,
            "invalid_probability_n": total_invalid_p,
            "invalid_outcome_n": total_invalid_outcome,
            "conserved": (
                total_rows_in
                == total_binary
                + total_push
                + total_void
                + total_pending
                + total_invalid_p
                + total_invalid_outcome
            ),
        },
        "groups": groups_out,
    }


# ---------------------------------------------------------------------------
# Read-only DB loaders (SELECT only; never writes to any table)
# ---------------------------------------------------------------------------


def _extract_rows(response: Any) -> list[Mapping[str, Any]]:
    data = getattr(response, "data", None)
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, Mapping)]


# PostgREST caps unranged selects (1,000 rows by default), which would silently
# truncate the cohort; every loader pages with a stable order instead.
PAGE_SIZE = 1000
OUTCOME_CHUNK_SIZE = 200


def _paginate(build: Callable[[], Any], *, order_by: str) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    start = 0
    while True:
        batch = _extract_rows(build().order(order_by).range(start, start + PAGE_SIZE - 1).execute())
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            return rows
        start += PAGE_SIZE


def load_nfl_forward_verified_grades_v2(
    db: Any,
    *,
    since_utc: datetime,
    until_utc: datetime | None = None,
) -> list[OutcomeQualityRecord]:
    def _build() -> Any:
        q = (
            db.table("wow_nfl_forward_verified_grades_v2")
            .select(
                "event_prediction_id,model_version,model_artifact_id,"
                "calibrated_probability,calibrated_lower_bound,outcome,event_start_time_utc"
            )
            .gte("event_start_time_utc", since_utc.isoformat())
        )
        if until_utc is not None:
            q = q.lte("event_start_time_utc", until_utc.isoformat())
        return q

    rows = _paginate(_build, order_by="event_prediction_id")
    records: list[OutcomeQualityRecord] = []
    for row in rows:
        model_id = str(row.get("model_version") or row.get("model_artifact_id") or "NFL_UNKNOWN")
        records.append(
            OutcomeQualityRecord(
                sport="NFL",
                market="MONEYLINE",
                model_id=model_id,
                predicted_probability=row.get("calibrated_probability"),
                outcome=row.get("outcome"),
                calibrated_lower_bound=row.get("calibrated_lower_bound"),
                event_timestamp=row.get("event_start_time_utc"),
                prediction_id=str(row.get("event_prediction_id") or ""),
                source_table="wow_nfl_forward_verified_grades_v2",
            )
        )
    return records


def load_nba_candidate_forward_verified_grades(
    db: Any,
    *,
    since_utc: datetime,
    until_utc: datetime | None = None,
) -> list[OutcomeQualityRecord]:
    def _build() -> Any:
        q = (
            db.table("wow_nba_candidate_forward_verified_grades")
            .select(
                "capture_id,model_artifact_version,home_win_probability,"
                "outcome,event_start_time_utc"
            )
            .gte("event_start_time_utc", since_utc.isoformat())
        )
        if until_utc is not None:
            q = q.lte("event_start_time_utc", until_utc.isoformat())
        return q

    rows = _paginate(_build, order_by="capture_id")
    records: list[OutcomeQualityRecord] = []
    for row in rows:
        records.append(
            OutcomeQualityRecord(
                sport="NBA",
                market="MONEYLINE",
                model_id=str(row.get("model_artifact_version") or "NBA_UNKNOWN"),
                predicted_probability=row.get("home_win_probability"),
                outcome=row.get("outcome"),
                event_timestamp=row.get("event_start_time_utc"),
                prediction_id=str(row.get("capture_id") or ""),
                source_table="wow_nba_candidate_forward_verified_grades",
            )
        )
    return records


def load_v17_forward_evidence_graded(
    db: Any,
    *,
    since_utc: datetime,
    until_utc: datetime | None = None,
) -> list[OutcomeQualityRecord]:
    def _build() -> Any:
        q = (
            db.table("wow_v17_forward_evidence_graded")
            .select(
                "capture_id,sport,market_family,outcome_space,model_artifact_version,"
                "probabilities,outcome,event_start_time_utc"
            )
            .gte("event_start_time_utc", since_utc.isoformat())
        )
        if until_utc is not None:
            q = q.lte("event_start_time_utc", until_utc.isoformat())
        return q

    rows = _paginate(_build, order_by="capture_id")
    records: list[OutcomeQualityRecord] = []
    for row in rows:
        if str(row.get("outcome_space") or "").upper() != "BINARY_HOME_AWAY":
            continue
        probs = row.get("probabilities") or {}
        home_p = probs.get("HOME") if isinstance(probs, Mapping) else None
        raw_outcome = str(row.get("outcome") or "").strip().upper()
        if raw_outcome == "HOME":
            binary_outcome: Any = 1
        elif raw_outcome == "AWAY":
            binary_outcome = 0
        else:
            binary_outcome = raw_outcome or None
        records.append(
            OutcomeQualityRecord(
                sport=str(row.get("sport") or "UNKNOWN"),
                market=str(row.get("market_family") or "UNKNOWN"),
                model_id=str(row.get("model_artifact_version") or "UNKNOWN"),
                predicted_probability=home_p,
                outcome=binary_outcome,
                event_timestamp=row.get("event_start_time_utc"),
                prediction_id=str(row.get("capture_id") or ""),
                source_table="wow_v17_forward_evidence_graded",
            )
        )
    return records


def load_wow_predictions_with_outcomes(
    db: Any,
    *,
    since_utc: datetime,
    until_utc: datetime | None = None,
) -> list[OutcomeQualityRecord]:
    def _build_preds() -> Any:
        q = (
            db.table("wow_predictions")
            .select(
                "prediction_id,sport,market_type,stat_type,model_artifact_version,"
                "controlling_specialist,calibrated_probability,"
                "calibrated_probability_lower_bound,event_start_time"
            )
            .gte("event_start_time", since_utc.isoformat())
        )
        if until_utc is not None:
            q = q.lte("event_start_time", until_utc.isoformat())
        return q

    preds = _paginate(_build_preds, order_by="prediction_id")
    if not preds:
        return []

    prediction_ids = sorted({str(p.get("prediction_id")) for p in preds if p.get("prediction_id")})
    outcomes_by_id: dict[str, Mapping[str, Any]] = {}
    for offset in range(0, len(prediction_ids), OUTCOME_CHUNK_SIZE):
        chunk = prediction_ids[offset:offset + OUTCOME_CHUNK_SIZE]
        for row in _paginate(
            lambda chunk=chunk: db.table("wow_outcomes")
            .select("prediction_id,hit,push,void,official_result")
            .in_("prediction_id", chunk),
            order_by="prediction_id",
        ):
            pid = str(row.get("prediction_id") or "")
            if pid:
                outcomes_by_id[pid] = row

    records: list[OutcomeQualityRecord] = []
    for pred in preds:
        pid = str(pred.get("prediction_id") or "")
        out = outcomes_by_id.get(pid)
        market = str(pred.get("stat_type") or pred.get("market_type") or "UNKNOWN")
        model_id = str(
            pred.get("model_artifact_version")
            or pred.get("controlling_specialist")
            or "UNKNOWN"
        )
        records.append(
            OutcomeQualityRecord(
                sport=str(pred.get("sport") or "UNKNOWN"),
                market=market,
                model_id=model_id,
                predicted_probability=pred.get("calibrated_probability"),
                outcome=(out.get("hit") if out is not None else None),
                push=bool(out.get("push")) if out is not None else False,
                void=bool(out.get("void")) if out is not None else False,
                calibrated_lower_bound=pred.get("calibrated_probability_lower_bound"),
                event_timestamp=pred.get("event_start_time"),
                prediction_id=pid,
                source_table="wow_predictions+wow_outcomes",
            )
        )
    return records


def load_all_readonly_sources(
    db: Any,
    *,
    days: int = 30,
    as_of_utc: datetime | None = None,
    sources: Sequence[str] | None = None,
) -> list[OutcomeQualityRecord]:
    now_utc = _normalize_as_of_utc(as_of_utc)
    since_utc = now_utc - timedelta(days=days)
    loaders = {
        "nfl_v2": load_nfl_forward_verified_grades_v2,
        "nba_v1": load_nba_candidate_forward_verified_grades,
        "v17_forward": load_v17_forward_evidence_graded,
        "wow_predictions": load_wow_predictions_with_outcomes,
    }
    selected = list(sources) if sources else list(loaders.keys())
    records: list[OutcomeQualityRecord] = []
    for name in selected:
        loader = loaders.get(name)
        if loader is None:
            raise ValueError(f"UNKNOWN_SOURCE:{name}")
        records.extend(loader(db, since_utc=since_utc, until_utc=now_utc))
    return records


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only WOW V17 cross-sport outcome-quality monitor (OBSERVABILITY_ONLY)."
    )
    parser.add_argument("--days", type=int, default=30, help="Lookback window in days (default: 30)")
    parser.add_argument(
        "--min-sample",
        type=int,
        default=DEFAULT_MIN_SAMPLE_SIZE,
        help=f"Minimum sample size for OBSERVED_DIAGNOSTIC_ONLY (default: {DEFAULT_MIN_SAMPLE_SIZE})",
    )
    parser.add_argument(
        "--drift-window-days",
        type=int,
        default=DEFAULT_DRIFT_WINDOW_DAYS,
        help=f"Recent window size in days for drift comparison (default: {DEFAULT_DRIFT_WINDOW_DAYS})",
    )
    parser.add_argument(
        "--source",
        action="append",
        dest="sources",
        help="Optional source filter (nfl_v2, nba_v1, v17_forward, wow_predictions). Repeatable.",
    )
    parser.add_argument(
        "--input-json",
        type=str,
        default=None,
        help="Optional path to a JSON list of normalized records (offline mode, no DB call).",
    )
    args = parser.parse_args(argv)

    if args.input_json:
        with open(args.input_json, "r", encoding="utf-8") as fh:
            raw_items = json.load(fh)
        records = [OutcomeQualityRecord(**item) for item in raw_items]
    else:
        from ledger import get_client

        db = get_client()
        records = load_all_readonly_sources(db, days=args.days, sources=args.sources)

    report = build_outcome_quality_report(
        records,
        min_sample_size=args.min_sample,
        drift_window_days=args.drift_window_days,
    )
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
