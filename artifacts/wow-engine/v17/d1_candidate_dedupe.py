"""Register a research candidate only when the fit actually changed.

Candidate versions embed the training commit, so re-fitting unchanged data after
any merge registered another copy of the same model. A fit is skipped only when
the newest registration in its lane has the same identity fields and the same
numbers within FLOAT_TOLERANCE.

Only the newest row is compared. Readers treat it as the current fit, so a fit
that returns to older content must register again.

Research registry only: this never certifies, promotes, publishes or executes.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from math import isclose
from numbers import Integral, Real
from typing import Any

CAN_EXECUTE = False
CANDIDATE_TABLE = "wow_d1_candidate_artifacts"
LOG_PREFIX = "WOW_D1_CANDIDATE_REGISTRATION"

# Repeat fits of the same data differ by at most 4.4e-07 in production (likely
# host floating point); genuine refits differ by whole units.
FLOAT_TOLERANCE = 1e-6

_LANE_FIELDS = ("sport", "league", "market_family", "model_family")
_FIT_FIELDS = (
    "feature_schema_version", "source_policy_id", "training_dataset_hash",
    "source_review_status", "research_screen_pass", "lifecycle_state",
    "training_rows", "calibration_rows", "test_rows",
    "artifact_payload", "calibrator_payload", "validation_metrics",
)

logger = logging.getLogger(__name__)


def _equivalent(left: Any, right: Any) -> bool:
    """Compare JSON-like values: exact, except for float rounding noise."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, Integral) and isinstance(right, Integral):
        return int(left) == int(right)
    if isinstance(left, Real) and isinstance(right, Real):
        return isclose(float(left), float(right), rel_tol=0.0, abs_tol=FLOAT_TOLERANCE)
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(_equivalent(left[key], right[key]) for key in left)
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(map(_equivalent, left, right))
    return type(left) is type(right) and left == right


def newest_equivalent_candidate(db: Any, row: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the lane's newest registration when ``row`` is the same fit."""
    query = db.table(CANDIDATE_TABLE).select(
        ",".join(("candidate_id", "model_artifact_version", *_FIT_FIELDS))
    )
    for field in _LANE_FIELDS:
        query = query.eq(field, row.get(field))
    newest = query.order("created_at", desc=True).limit(1).execute().data or []
    if not newest or not all(_equivalent(newest[0].get(field), row.get(field)) for field in _FIT_FIELDS):
        return None
    return {
        "status": "ALREADY_REGISTERED_EQUIVALENT",
        "candidate_id": newest[0].get("candidate_id"),
        "model_artifact_version": newest[0].get("model_artifact_version"),
        "lifecycle_state": newest[0].get("lifecycle_state"),
    }


def log_registration(status: str, row: Mapping[str, Any], registered_version: Any) -> None:
    """Record every fit. An unchanged registry no longer means training stopped.

    Logged at WARNING because production does not emit INFO records.
    """
    logger.warning(
        "%s status=%s model_family=%s league=%s registered_version=%s training_code_sha=%s can_execute=false",
        LOG_PREFIX, status, row.get("model_family"), row.get("league"),
        registered_version, row.get("training_code_sha"),
    )


def register_candidate_row(client: Any, row: Mapping[str, Any]) -> str:
    """Register ``row`` unless it repeats the newest fit; return the registered version."""
    version = str(row["model_artifact_version"])
    # Runner captures cannot read the database. The backend endpoint that
    # persists the captured batch makes the decision instead.
    if getattr(client, "write_capture_only", False) is not True:
        existing = newest_equivalent_candidate(client, row)
        if existing is not None:
            registered = str(existing["model_artifact_version"])
            log_registration(existing["status"], row, registered)
            return registered
    client.table("wow_d1_candidate_artifacts").upsert(
        dict(row), on_conflict="model_artifact_version", ignore_duplicates=True
    ).execute()
    log_registration("CANDIDATE_REGISTERED", row, version)
    return version


__all__ = [
    "CANDIDATE_TABLE", "CAN_EXECUTE", "FLOAT_TOLERANCE", "LOG_PREFIX",
    "log_registration", "newest_equivalent_candidate", "register_candidate_row",
]
