"""Frozen selected-side lower-bound calibrators for forward evidence (Class C).

A research candidate whose selected calibrator is the identity carries no
calibrated lower bound, so ``forward_evidence.forward_certification_gate``
fails closed with ``FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE``. This module
adds a lower bound without changing any candidate probability:

* Fit: ``EMPIRICAL_WILSON_BINS_V1`` (``binary_candidate_lifecycle._fit_calibrator``:
  10 equal-count bins, 95% Wilson interval) on the selected side of the
  candidate's own chronological calibration block. The selected side is the
  forward gate's definition: the higher-probability team, ties HOME. The
  untouched test block and every forward row stay out of the fit.
* Freeze: the bins, their sha256 and the fit provenance are committed as JSON.
  The migration registers the same bins in ``wow_v17_forward_bound_calibrators``,
  bound to one frozen forward-evidence registration.
* Map: nearest ``raw_mean`` bin (ties: lowest bin index), the lifecycle's own
  mapping. At capture the database guard derives ``selected_outcome`` and
  ``calibrated_lower_bound`` from the registered bins; the caller only names
  the calibrator.

Evidence only. Nothing here publishes, promotes, certifies or executes.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from v17 import binary_candidate_lifecycle as binary
from v17.forward_evidence import (
    HOLDOUT_REPLAY_DECISION, NHL_HOLDOUT_REPLAY_DECISION, NHL_HOLDOUT_REPLAY_ID,
    bound_bins_sha256, bound_lower_bound, holdout_rows_sha256,
)

CAN_EXECUTE = False
METHOD = "SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1"
MAPPING = "NEAREST_RAW_MEAN_V1"
SELECTED_SIDE_RULE = "HIGHER_PROBABILITY_TEAM_TIES_HOME_V1"
MAX_BINS = 10
WILSON_Z = 1.959963984540054
NCAAB_BOUND_CALIBRATOR_ID = "NCAAB_SELECTED_WILSON_LB_V1"
NCAAF_BOUND_CALIBRATOR_ID = "NCAAF_SELECTED_WILSON_LB_V1"
NHL_BOUND_CALIBRATOR_ID = "NHL_SELECTED_WILSON_LB_V1"
NCAAF_HOLDOUT_REPLAY_ID = "NCAAF_HOLDOUT_REPLAY_V1"
FROZEN_DIR = Path(__file__).resolve().parents[1] / "data" / "forward_bound_calibrators"


class ForwardBoundCalibratorError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def bins_sha256(bins: Sequence[Mapping[str, Any]]) -> str:
    """Same digest the forward-evidence run checks against the registered row."""
    return bound_bins_sha256(bins)


def selected_side(probabilities: Mapping[str, Any]) -> tuple[str, float]:
    home, away = float(probabilities["HOME"]), float(probabilities["AWAY"])
    if not (0.0 < home < 1.0 and 0.0 < away < 1.0):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_PROBABILITY_DOMAIN_INVALID")
    return ("HOME", home) if home >= away else ("AWAY", away)


def fit_selected_side(home_probabilities: Sequence[float], home_won: Sequence[int],
                      *, max_bins: int = MAX_BINS) -> list[dict[str, Any]]:
    """Wilson bins on the selected side of (home probability, home won) pairs."""
    p = np.asarray(home_probabilities, dtype=float)
    y = np.asarray(home_won, dtype=int)
    if p.shape != y.shape or p.ndim != 1:
        raise ForwardBoundCalibratorError("FORWARD_BOUND_FIT_SHAPE_INVALID")
    if not np.all((p > 0.0) & (p < 1.0)) or not np.all((y == 0) | (y == 1)):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_FIT_DOMAIN_INVALID")
    home_side = p >= 1.0 - p  # ties select HOME, as the forward gate does
    selected_p = np.where(home_side, p, 1.0 - p)
    selected_hit = np.where(home_side, y, 1 - y)
    fitted = binary._fit_calibrator(selected_p, selected_hit, max_bins=max_bins)
    bins = []
    for index, row in enumerate(fitted["bins"]):
        lower, upper = binary._wilson(int(row["wins"]), int(row["n"]), WILSON_Z)
        if not (0.0 < lower < 1.0):
            raise ForwardBoundCalibratorError("FORWARD_BOUND_WILSON_LOWER_DOMAIN_INVALID")
        bins.append({"bin_index": index, "raw_min": float(row["raw_min"]), "raw_max": float(row["raw_max"]),
                     "raw_mean": float(row["raw_mean"]), "n": int(row["n"]), "wins": int(row["wins"]),
                     "wilson_lower": float(lower), "wilson_upper": float(upper)})
    return bins


def lower_bound(
    probabilities: Mapping[str, Any],
    bins: Sequence[Mapping[str, Any]],
    *,
    clamp_to_probability: bool = False,
) -> tuple[str, float, float]:
    """(selected outcome, selected probability, calibrated lower bound).

    Mirrors the capture guard in the migration: nearest raw_mean, ties to the
    lowest bin index. When `clamp_to_probability=True`, enforces strict
    `lower_bound <= selected_probability` to prevent bin-edge exceedances.
    """
    if not bins:
        raise ForwardBoundCalibratorError("FORWARD_BOUND_CALIBRATOR_EMPTY")
    side, p = selected_side(probabilities)
    mapped_side, lower = bound_lower_bound(probabilities, bins)  # the one shared mapping
    if mapped_side != side:
        raise ForwardBoundCalibratorError("FORWARD_BOUND_SELECTED_SIDE_DISAGREEMENT")
    if clamp_to_probability and lower > p:
        lower = float(p)
    return side, p, lower


def validate_frozen(document: Mapping[str, Any]) -> dict[str, Any]:
    bins = list(document.get("bins") or [])
    if (document.get("method") != METHOD or document.get("mapping") != MAPPING
            or document.get("selected_side_rule") != SELECTED_SIDE_RULE or not bins):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_CALIBRATOR_SCHEMA_INVALID")
    if [int(row["bin_index"]) for row in bins] != list(range(len(bins))):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_CALIBRATOR_BIN_ORDER_INVALID")
    for row in bins:
        if not (0.5 <= float(row["raw_mean"]) < 1.0 and 0.0 < float(row["wilson_lower"]) < 1.0
                and 0 < int(row["wins"]) <= int(row["n"])):
            raise ForwardBoundCalibratorError("FORWARD_BOUND_CALIBRATOR_BIN_INVALID")
    if bins_sha256(bins) != document.get("bins_sha256"):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_CALIBRATOR_DIGEST_MISMATCH")
    if document.get("can_execute") is not False or document.get("probability_publishable") is not False:
        raise ForwardBoundCalibratorError("FORWARD_BOUND_CALIBRATOR_NOT_INERT")
    return dict(document)


def load_frozen(calibrator_id: str) -> dict[str, Any]:
    path = FROZEN_DIR / f"{calibrator_id.lower()}.json"
    document = json.loads(path.read_text())
    if document.get("bound_calibrator_id") != calibrator_id:
        raise ForwardBoundCalibratorError("FORWARD_BOUND_CALIBRATOR_ID_MISMATCH")
    return validate_frozen(document)


def _gap(home_p: np.ndarray, home_won: np.ndarray, bins: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    hits, lowers = [], []
    for p, y in zip(home_p, home_won):
        side, _, lb = lower_bound({"HOME": float(p), "AWAY": 1.0 - float(p)}, bins)
        hits.append(int(y) if side == "HOME" else 1 - int(y))
        lowers.append(lb)
    n = len(hits)
    return {"n": n, "selected_hit_rate": sum(hits) / n, "mean_lower_bound": sum(lowers) / n,
            "lower_bound_reliability_gap": sum(hits) / n - sum(lowers) / n}


def build_ncaab(registration: Mapping[str, Any], candidate: Mapping[str, Any],
                rows: Sequence[Any], *, fit_dataset_hash: str) -> dict[str, Any]:
    return build_frozen(NCAAB_BOUND_CALIBRATOR_ID, registration, candidate, rows,
                        fit_dataset_hash=fit_dataset_hash)


def _reproduced_candidate(registration: Mapping[str, Any], candidate: Mapping[str, Any],
                          rows: Sequence[Any]) -> tuple[np.ndarray, np.ndarray, int, int, float, float]:
    """The frozen candidate's own probabilities on its chronological history.

    Fails closed unless the rebuilt history reproduces the registered test raw
    Brier exactly. Returns (probability, home_won, train_end, calibration_end,
    test raw Brier, registered raw Brier).
    """
    artifact, calibrator = candidate["artifact_payload"], candidate["calibrator_payload"]
    if candidate.get("artifact_checksum") != registration.get("artifact_checksum"):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_REGISTRATION_ARTIFACT_MISMATCH")
    if list(rows) != sorted(rows, key=lambda row: row.event_start_time):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_ROWS_NOT_CHRONOLOGICAL")
    names = tuple(artifact["feature_names"])
    X, y = binary._matrix(rows, names)
    z = ((X - np.asarray(artifact["scaler_mean"])) / np.asarray(artifact["scaler_scale"])) @ np.asarray(
        artifact["coefficients"]) + float(artifact["intercept"])
    raw = 1.0 / (1.0 + np.exp(-z))
    p = binary._map_calibrator(raw, calibrator)
    train_end, cal_end = int(artifact["train_end_index"]), int(artifact["calibration_end_index"])
    if not (0 < train_end < cal_end < len(rows)):
        raise ForwardBoundCalibratorError("FORWARD_BOUND_SPLIT_INVALID")
    test_raw_brier = float(np.mean((raw[cal_end:] - y[cal_end:]) ** 2))
    # The rebuilt history must reproduce the registered candidate before its
    # calibration block is reused (the dataset hash also covers per-row source
    # manifest digests, which change when the publisher re-uploads a file).
    registered_brier = float((candidate.get("validation_metrics") or {}).get("raw_brier", math.nan))
    if not abs(test_raw_brier - registered_brier) <= 1e-12:
        raise ForwardBoundCalibratorError("FORWARD_BOUND_REBUILD_NOT_REPRODUCED")
    return p, y, train_end, cal_end, test_raw_brier, registered_brier


def build_frozen(calibrator_id: str, registration: Mapping[str, Any], candidate: Mapping[str, Any],
                 rows: Sequence[Any], *, fit_dataset_hash: str,
                 corpus: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Fit a bound calibrator from the frozen candidate's own calibration block.

    ``rows`` are the candidate's training rows in the chronological order
    ``train_binary_candidate`` used. Probabilities are the candidate's own
    captured probability: the standardized logistic artifact passed through
    its selected calibrator. The same method for every sport (no per-sport
    tuning): house Wilson bins, 10 equal-count bins, selected side.
    """
    p, y, train_end, cal_end, test_raw_brier, registered_brier = _reproduced_candidate(
        registration, candidate, rows)
    bins = fit_selected_side(p[train_end:cal_end], y[train_end:cal_end])
    return validate_frozen({
        "bound_calibrator_id": calibrator_id,
        "method": METHOD,
        "mapping": MAPPING,
        "selected_side_rule": SELECTED_SIDE_RULE,
        "max_bins": MAX_BINS,
        "wilson_z": WILSON_Z,
        "binding": {
            "sport": registration["sport"], "league": registration["league"],
            "market_family": registration["market_family"], "cohort_role": registration["cohort_role"],
            "registration_id": registration["registration_id"], "candidate_id": registration["candidate_id"],
            "model_artifact_version": registration["model_artifact_version"],
            "artifact_checksum": registration["artifact_checksum"],
            "candidate_calibrator_method": candidate["calibrator_payload"].get("method"),
        },
        "fit": {
            "block": "CANDIDATE_CHRONOLOGICAL_CALIBRATION_BLOCK",
            "index_start": train_end, "index_end_exclusive": cal_end, "n": cal_end - train_end,
            "first_event_start": rows[train_end].event_start_time,
            "last_event_start": rows[cal_end - 1].event_start_time,
            "rows_total": len(rows),
            "fit_dataset_hash": fit_dataset_hash,
            "registered_training_dataset_hash": registration.get("training_dataset_hash"),
            "test_block_used": False, "forward_rows_used": False,
            **({"corpus": dict(corpus)} if corpus else {}),
        },
        "replay_untouched_test_block": {
            "first_event_start": rows[cal_end].event_start_time,
            "last_event_start": rows[-1].event_start_time,
            "raw_brier": test_raw_brier,
            "registered_raw_brier": registered_brier,
            **_gap(p[cal_end:], y[cal_end:], bins),
        },
        "bins": bins,
        "bins_sha256": bins_sha256(bins),
        "probability_publishable": False,
        "can_execute": False,
    })


def build_holdout_replay(replay_id: str, registration: Mapping[str, Any], candidate: Mapping[str, Any],
                         rows: Sequence[Any], *, fit_dataset_hash: str,
                         corpus: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Freeze the candidate's untouched chronological test block as replay rows.

    Owner decision 2026-12-08 19:58 UTC (Greg): these games may count toward the
    forward gate minimum as a labelled replay group. Probabilities are the frozen
    candidate's own (artifact plus its selected calibrator); outcomes are the
    recorded results. Neither the model nor the frozen bound was fit on them.
    """
    p, y, _train_end, cal_end, test_raw_brier, registered_brier = _reproduced_candidate(
        registration, candidate, rows)
    replay = [{"official_event_id": str(row.event_id),
               "event_start_time_utc": str(row.event_start_time),
               "probabilities": {"HOME": float(p[i]), "AWAY": 1.0 - float(p[i])},
               "outcome": "HOME" if int(y[i]) == 1 else "AWAY"}
              for i, row in enumerate(rows) if i >= cal_end]
    document = {
        "holdout_replay_id": replay_id,
        "owner_decision": HOLDOUT_REPLAY_DECISION,
        "binding": {
            "sport": registration["sport"], "league": registration["league"],
            "market_family": registration["market_family"], "cohort_role": registration["cohort_role"],
            "registration_id": registration["registration_id"], "candidate_id": registration["candidate_id"],
            "model_artifact_version": registration["model_artifact_version"],
            "artifact_checksum": registration["artifact_checksum"],
            "candidate_calibrator_method": candidate["calibrator_payload"].get("method"),
        },
        "block": {
            "name": "CANDIDATE_CHRONOLOGICAL_UNTOUCHED_TEST_BLOCK",
            "index_start": cal_end, "index_end_exclusive": len(rows), "n": len(replay),
            "first_event_start": replay[0]["event_start_time_utc"],
            "last_event_start": replay[-1]["event_start_time_utc"],
            "raw_brier": test_raw_brier, "registered_raw_brier": registered_brier,
            "fit_dataset_hash": fit_dataset_hash,
            "registered_training_dataset_hash": registration.get("training_dataset_hash"),
            "model_fit_used_block": False, "bound_fit_used_block": False, "captured_before_kickoff": False,
            **({"corpus": dict(corpus)} if corpus else {}),
        },
        "rows": replay,
        "rows_sha256": holdout_rows_sha256(replay),
        "probability_publishable": False,
        "can_execute": False,
    }
    return document


def build_nhl_holdout_replay(registration: Mapping[str, Any], candidate: Mapping[str, Any],
                             source_rows: Sequence[Mapping[str, Any]],
                             frozen_bound: Mapping[str, Any]) -> dict[str, Any]:
    """Offline only: accept exactly the original, uniquely identified fit corpus.

    Supply one original immutable training-row version per official event, not
    an arbitrary latest-version export. Matching metrics or coefficients alone
    cannot establish the original manifest identity. Nothing is written or
    pinned to the adapter; the resulting document requires protected acceptance.
    """
    from datetime import datetime
    from v17.candidate_certification_evidence import _hash
    from v17.nhl_certification_evidence import _validated_row

    family = "NHL_REGULAR_SEASON_LOGISTIC_V1"
    if (registration.get("sport") != "NHL" or registration.get("league") != "NHL"
            or registration.get("market_family") != "OUTRIGHT_WINNER"
            or registration.get("model_family") != family
            or candidate.get("sport") != "NHL" or candidate.get("league") != "NHL"
            or candidate.get("model_family") != family
            or any(candidate.get(key) != registration.get(key) for key in (
                "candidate_id", "model_artifact_version", "artifact_checksum", "training_dataset_hash"))
            or any(obj.get(flag) is not False for obj in (registration, candidate)
                   for flag in ("can_execute", "probability_publishable"))):
        raise ForwardBoundCalibratorError("NHL_HOLDOUT_REGISTRATION_MISMATCH")
    artifact = candidate["artifact_payload"]
    if _hash(artifact) != registration["artifact_checksum"]:
        raise ForwardBoundCalibratorError("NHL_HOLDOUT_ARTIFACT_DIGEST_MISMATCH")
    names = tuple(artifact["feature_names"])
    rows = []
    for record in source_rows:
        try:
            for key in ("event_start_time", "feature_as_of", "created_at"):
                clock = datetime.fromisoformat(str(record[key]).replace("Z", "+00:00"))
                if clock.utcoffset() is None:
                    raise ValueError("naive clock")
            candidate_clock = datetime.fromisoformat(str(candidate["created_at"]).replace("Z", "+00:00"))
            if candidate_clock.utcoffset() is None or clock > candidate_clock:
                raise ValueError("version after fit")
            if (record.get("sport") != "NHL" or record.get("league") != "NHL"
                    or record.get("model_family") != family
                    or record.get("feature_schema_version") != candidate.get("feature_schema_version")):
                raise ValueError("row identity")
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ForwardBoundCalibratorError("NHL_HOLDOUT_SOURCE_ROW_INVALID") from None
        row, blockers = _validated_row(record, names)
        if blockers or row is None:
            raise ForwardBoundCalibratorError("NHL_HOLDOUT_SOURCE_ROW_INVALID")
        rows.append(row)
    rows.sort(key=lambda row: (row.event_start_time, row.event_id))
    counts = tuple(candidate.get(key) for key in ("training_rows", "calibration_rows", "test_rows"))
    if (any(type(n) is not int or n <= 0 for n in counts)
            or sum(counts) != len(rows) or len({r.event_id for r in rows}) != len(rows)
            or artifact.get("train_end_index") != counts[0]
            or artifact.get("calibration_end_index") != counts[0] + counts[1]):
        raise ForwardBoundCalibratorError("NHL_HOLDOUT_CORPUS_PARTITION_INVALID")
    for i in (counts[0], counts[0] + counts[1]):
        if rows[i - 1].event_start_time >= rows[i].event_start_time:
            raise ForwardBoundCalibratorError("NHL_HOLDOUT_SPLIT_CLOCK_OVERLAP")
    actual_hash = binary._dataset_hash(rows, names, family)
    if actual_hash != registration["training_dataset_hash"]:
        raise ForwardBoundCalibratorError("NHL_HOLDOUT_ORIGINAL_CORPUS_DIGEST_MISMATCH")
    rebuilt = binary.train_binary_candidate(rows, model_family=family, feature_names=names)
    if (_hash(rebuilt.artifact_payload) != registration["artifact_checksum"]
            or _hash(rebuilt.calibrator_payload) != _hash(candidate["calibrator_payload"])):
        raise ForwardBoundCalibratorError("NHL_HOLDOUT_CANDIDATE_REPLAY_MISMATCH")
    bound = validate_frozen(frozen_bound)
    if (bound.get("bound_calibrator_id") != NHL_BOUND_CALIBRATOR_ID
            or any(bound["binding"].get(key) != registration.get(key) for key in (
                "registration_id", "candidate_id", "model_artifact_version", "artifact_checksum"))):
        raise ForwardBoundCalibratorError("NHL_HOLDOUT_BOUND_REGISTRATION_MISMATCH")
    fresh = build_frozen(NHL_BOUND_CALIBRATOR_ID, registration, candidate, rows,
                         fit_dataset_hash=actual_hash)
    if fresh["bins_sha256"] != bound["bins_sha256"]:
        raise ForwardBoundCalibratorError("NHL_HOLDOUT_BOUND_REPLAY_MISMATCH")
    document = build_holdout_replay(NHL_HOLDOUT_REPLAY_ID, registration, candidate, rows,
                                    fit_dataset_hash=actual_hash)
    document["owner_decision"] = NHL_HOLDOUT_REPLAY_DECISION
    return document


NHL_CORPUS_SQL = (
    "latest version per official_event_id of wow_d1_training_rows where sport='NHL' and league='NHL' "
    "and model_family='NHL_REGULAR_SEASON_LOGISTIC_V1' and feature_schema_version='NHL_REGULAR_SEASON_FEATURES_V1' "
    "and created_at <= candidate.created_at (candidate_certification_evidence._all_rows bound); "
    "features projected in artifact feature_names order; ordered by (event_start_time UTC, official_event_id)"
)
NCAAF_GAMES_SQL = (
    "wow_ncaaf_training_games where created_at <= candidate.created_at, the columns of "
    "ncaaf_result_form_candidate._load_games, ordered by (event_start_time, official_event_id)"
)


def _utc_iso(value: Any) -> str:
    from datetime import datetime, timezone

    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def nhl_rows_from_corpus(records: Sequence[Mapping[str, Any]], feature_names: Sequence[str]) -> list[Any]:
    """Training rows from the frozen NHL corpus export (``NHL_CORPUS_SQL``).

    Same normalization as ``nhl_certification_evidence._validated_row``: UTC
    ISO times, boolean outcome, finite non-boolean numeric features.
    """
    rows = []
    for record in records:
        outcome, values = record["y"], list(record["f"])
        if not isinstance(outcome, bool) or len(values) != len(feature_names) or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in values):
            raise ForwardBoundCalibratorError("FORWARD_BOUND_NHL_CORPUS_ROW_INVALID")
        rows.append(binary.BinaryTrainingRow(
            event_id=str(record["e"]), event_start_time=_utc_iso(record["s"]), feature_as_of=_utc_iso(record["a"]),
            positive_outcome=outcome, features={n: float(v) for n, v in zip(feature_names, values)},
            source_manifest_sha256=str(record["h"]).lower()))
    rows.sort(key=lambda row: (row.event_start_time, row.event_id))
    return rows


def main(argv: Sequence[str]) -> int:  # pragma: no cover - operator rebuild tool
    """python -m v17.forward_bound_calibrator REGISTRATION_AND_CANDIDATE_JSON OUT_JSON

    The input JSON is {"registration": {...}, "candidate": {...}} read from
    wow_v17_forward_evidence_registrations and wow_d1_candidate_artifacts.
    History is re-read from the public SportsDataverse release.
    """
    from v17 import ncaab_sportsdataverse_candidate as ncaab

    source = json.loads(Path(argv[0]).read_text())
    games, _ = ncaab.fetch_games()
    rows, _ = ncaab.build_training_rows(games)
    dataset_hash = binary._dataset_hash(rows, tuple(ncaab.FEATURE_NAMES), "NCAAB_RESULT_FORM_LOGIT_V1")
    document = build_ncaab(source["registration"], source["candidate"], rows, fit_dataset_hash=dataset_hash)
    Path(argv[1]).write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys

    raise SystemExit(main(sys.argv[1:]))
