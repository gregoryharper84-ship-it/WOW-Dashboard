"""Server-owned fitted NHL game-winner specialist.

This module restores the *fitted* NHL lane without inventing a new model. It
loads the exact ``NHL_REGULAR_SEASON_LOGISTIC_V1`` candidate artifact from the
shared governed D1 registry tables (``wow_d1_candidate_artifacts``) and applies
the chronological calibrator that was selected by the candidate lifecycle.

Two properties matter and are intentionally separate:

* The artifact is resolved **server-side**. A request can never supply its own
  coefficients, calibrator, model version, or calibrated bounds.
* Candidate status is not certification. Every package keeps
  ``probability_publishable=False`` and ``rank_eligible=False``. Publication is
  only possible after the existing certification gate is satisfied elsewhere.

Current-event features are rebuilt from prior settled first-party NHL rows in
``wow_d1_source_events`` using the same feature semantics as training. If the
prior-game timeline is unavailable, incomplete, or contains a conflicting
identity, the lane returns a typed hold instead of a probability.

No function here can execute a wager.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
from typing import Any, Iterable, Mapping

from v17.nhl_event_identity import team_abbreviation
from v17.nhl_provenance import (
    SOURCE_PAYLOAD_HASH_SCOPE,
    SOURCE_PROVENANCE_VERSION,
    provenance_envelope_hash,
)

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False

MODEL_FAMILY = "NHL_REGULAR_SEASON_LOGISTIC_V1"
FEATURE_SCHEMA_VERSION = "NHL_REGULAR_SEASON_FEATURES_V1"
SOURCE_POLICY_ID = "NHL_PUBLIC_WEB_API"
CANDIDATE_TABLE = "wow_d1_candidate_artifacts"
SOURCE_TABLE = "wow_d1_source_events"
TIMELINE_RECEIPT_TABLE = "wow_nhl_season_timeline_receipts"
REINGEST_LEASE_TABLE = "wow_nhl_source_reingest_leases"
# Maximum age of a persisted season timeline receipt before scoring fails closed.
# Narrows the missing-history window between settlement and the next re-ingest;
# it does not replace running re-ingest after settlement windows.
RECEIPT_MAX_AGE = timedelta(hours=24)
RECEIPT_FUTURE_SKEW = timedelta(minutes=5)
# Registry discovery page size. The previous single-page cap hid an older
# eligible candidate behind 25 newer ineligible rows; pages stay this size so
# one PostgREST response remains bounded while discovery continues.
NHL_FITTED_REGISTRY_PAGE_SIZE = 25
NHL_FITTED_REGISTRY_MAX_PAGES = 200
# No NHL game can be final within this interval of its scheduled start (60
# minutes of play plus two intermissions). An unsettled game that starts later
# than target - interval cannot settle before the target puck drop.
NHL_MIN_START_TO_FINAL = timedelta(minutes=90)
REINGEST_LEASE_TTL = timedelta(minutes=15)
SETTLED_SCHEDULE_STATES = frozenset({"FINAL", "OFF"})
UNSETTLED_SCHEDULE_STATES = frozenset({"FUT", "PRE", "SCHED", "LIVE", "CRIT"})
SCHEDULE_COVERAGE_SOURCE = "NHL_PUBLIC_WEB_API_SEASON_SCHEDULE"

# Exact training constants/feature order. A regression test asserts these stay
# identical to nhl_candidate_pipeline so the registry artifact cannot be fed a
# drifted feature schema.
FEATURE_NAMES = (
    "elo_delta",
    "win_pct_l10_delta",
    "goal_diff_l10_delta",
    "goals_for_l10_delta",
    "goals_against_l10_delta",
    "season_win_pct_delta",
    "rest_days_delta",
    "home_back_to_back",
    "away_back_to_back",
    "neutral_site",
)
ELO_K = 20.0
ELO_INITIAL = 1500.0
RECENT_WINDOW = 10
MIN_PRIOR_GAMES = 5
SPLIT_POLICY = "CHRONOLOGICAL_60_20_20"

IDENTITY_CALIBRATION_METHOD = "IDENTITY_RAW_PROBABILITY_V1"
EMPIRICAL_CALIBRATION_METHOD = "EMPIRICAL_WILSON_BINS_V1"

FULL_GAME_SETTLEMENT = "HOME_AWAY_INCLUDING_OT_SO"
SETTLEMENT_CONTRACT = "FULL_GAME_MONEYLINE_INCLUDING_OVERTIME_SHOOTOUT"
ACCEPTED_SETTLEMENT_BASES = frozenset({FULL_GAME_SETTLEMENT, SETTLEMENT_CONTRACT})
# Request/host labels that mean the same full-game OT/SO moneyline settlement.
REQUEST_FULL_GAME_OT_SO_BASES = frozenset(
    {
        FULL_GAME_SETTLEMENT,
        SETTLEMENT_CONTRACT,
        "FULL_GAME_INCLUDING_OVERTIME_AND_SHOOTOUT",
        "FULL_GAME_OUTRIGHT",
    }
)
CONFIRMED_GOALIE_STATUSES = frozenset({"CONFIRMED", "CONFIRMED_STARTER", "OFFICIAL_STARTER"})
MAX_EVIDENCE_AGE = timedelta(minutes=60)

_PAGE_SIZE = 1000
_MAX_SEASON_EVENTS = 5000

# Test/rollback seam. Production installs the trusted db-client provider once.
_REGISTRY_DB_PROVIDER: Any = None
_TIMELINE_RECEIPT_PROVIDER: Any = None


class NHLFittedSpecialistError(RuntimeError):
    """Typed fail-closed error carrying the exact blocker vocabulary."""

    def __init__(self, code: str, blockers: Iterable[str], detail: Any = None):
        """Store a typed NHL specialist failure code and blocker list."""
        self.code = str(code)
        self.blockers = tuple(dict.fromkeys(str(v) for v in blockers if v))
        self.detail = detail
        super().__init__(f"{self.code}:{','.join(self.blockers)}")


def _sha256(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def _aware(value: Any) -> datetime | None:
    """Parse a timestamp into an aware UTC datetime, or None if invalid."""
    token = str(value or "").strip()
    if not token:
        return None
    try:
        parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _number(value: Any) -> float | None:
    """Coerce a finite numeric value, or return None when malformed."""
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _probability(value: Any) -> float | None:
    """Clamp a probability into the open unit interval used by scoring."""
    parsed = _number(value)
    return parsed if parsed is not None and 0.0 < parsed < 1.0 else None


def _sigmoid(value: float) -> float:
    """Map a real-valued score through the logistic sigmoid."""
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exp_value = math.exp(value)
    return exp_value / (1.0 + exp_value)


def _hash64(value: Any) -> bool:
    """Hash ordered bytes into a stable 64-bit digest for provenance."""
    token = str(value or "").strip().lower()
    return len(token) == 64 and all(ch in "0123456789abcdef" for ch in token)


def install_nhl_fitted_registry_provider(provider: Any) -> None:
    global _REGISTRY_DB_PROVIDER
    _REGISTRY_DB_PROVIDER = provider


def reset_nhl_fitted_registry_provider() -> None:
    global _REGISTRY_DB_PROVIDER
    _REGISTRY_DB_PROVIDER = None


def install_nhl_timeline_receipt_provider(provider: Any) -> None:
    """Install a test-only server-side timeline receipt provider."""
    global _TIMELINE_RECEIPT_PROVIDER
    _TIMELINE_RECEIPT_PROVIDER = provider


def reset_nhl_timeline_receipt_provider() -> None:
    global _TIMELINE_RECEIPT_PROVIDER
    _TIMELINE_RECEIPT_PROVIDER = None


@dataclass(frozen=True)
class NHLFittedCandidate:
    candidate_id: str
    model_version: str
    model_family: str
    dataset_hash: str
    training_code_sha: str
    artifact_checksum: str
    created_at: datetime
    artifact: Mapping[str, Any]
    calibrator: Mapping[str, Any]
    metrics: Mapping[str, Any]
    training_rows: int
    calibration_rows: int
    test_rows: int
    research_screen_pass: bool
    source_review_status: str

    @property
    def publication_capable(self) -> bool:
        return False

    @property
    def selected_calibrator_method(self) -> str:
        """Return the selected calibrator method for the fitted candidate."""
        return str(self.calibrator.get("method") or "")

    @property
    def has_calibrated_bounds(self) -> bool:
        return self.selected_calibrator_method == EMPIRICAL_CALIBRATION_METHOD


@dataclass(frozen=True)
class NHLFeatureReconstruction:
    season: int
    official_event_id: str
    event_start_time: datetime
    feature_as_of: datetime
    home_team: str
    away_team: str
    features: Mapping[str, float]
    home_prior_games: int
    away_prior_games: int
    prior_event_count: int
    timeline_hash: str
    # Uncapped days since each team's previous settled official start. Derived
    # from the same server-owned timeline as rest_days_delta; None only for
    # reconstructions built before these fields existed.
    home_rest_days: float | None = None
    away_rest_days: float | None = None


def _verify_candidate(row: Mapping[str, Any]) -> NHLFittedCandidate:
    """Verify fitted-candidate registry fields fail-closed before scoring."""
    blockers: list[str] = []
    if str(row.get("sport") or "").upper() != "NHL":
        blockers.append("NHL_FITTED_ARTIFACT_SPORT_MISMATCH")
    if str(row.get("league") or "").upper() != "NHL":
        blockers.append("NHL_FITTED_ARTIFACT_LEAGUE_MISMATCH")
    if str(row.get("model_family") or "") != MODEL_FAMILY:
        blockers.append("NHL_FITTED_ARTIFACT_MODEL_FAMILY_MISMATCH")
    if str(row.get("feature_schema_version") or "") != FEATURE_SCHEMA_VERSION:
        blockers.append("NHL_FITTED_ARTIFACT_FEATURE_SCHEMA_MISMATCH")
    if str(row.get("source_policy_id") or "") != SOURCE_POLICY_ID:
        blockers.append("NHL_FITTED_ARTIFACT_SOURCE_POLICY_MISMATCH")
    if str(row.get("lifecycle_state") or "") != "CANDIDATE":
        blockers.append("NHL_FITTED_ARTIFACT_NOT_CANDIDATE_LIFECYCLE")
    if row.get("promoted") is not False or row.get("active") is not False:
        blockers.append("NHL_FITTED_ARTIFACT_ILLEGAL_PROMOTION_STATE")
    if row.get("probability_publishable") is not False or row.get("can_execute") is not False:
        blockers.append("NHL_FITTED_ARTIFACT_GOVERNANCE_FLAGS_INVALID")
    if row.get("research_screen_pass") is not True:
        blockers.append("NHL_FITTED_ARTIFACT_RESEARCH_SCREEN_NOT_PASS")
    if str(row.get("source_review_status") or "").upper() not in {"REQUIRED", "PENDING", "PASS"}:
        blockers.append("NHL_FITTED_ARTIFACT_SOURCE_REVIEW_STATUS_INVALID")

    artifact = row.get("artifact_payload")
    calibrator = row.get("calibrator_payload")
    metrics = row.get("validation_metrics")
    if not isinstance(artifact, Mapping):
        blockers.append("NHL_FITTED_ARTIFACT_PAYLOAD_MISSING")
        artifact = {}
    if not isinstance(calibrator, Mapping):
        blockers.append("NHL_FITTED_CALIBRATOR_PAYLOAD_MISSING")
        calibrator = {}
    if not isinstance(metrics, Mapping):
        blockers.append("NHL_FITTED_VALIDATION_METRICS_MISSING")
        metrics = {}

    checksum = str(row.get("artifact_checksum") or "").strip().lower()
    if not _hash64(checksum) or checksum != _sha256(dict(artifact)):
        blockers.append("NHL_FITTED_ARTIFACT_CHECKSUM_MISMATCH")
    dataset_hash = str(row.get("training_dataset_hash") or "").strip().lower()
    if not _hash64(dataset_hash):
        blockers.append("NHL_FITTED_DATASET_HASH_INVALID")
    training_code_sha = str(row.get("training_code_sha") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,64}", training_code_sha):
        blockers.append("NHL_FITTED_TRAINING_CODE_SHA_INVALID")

    if str(artifact.get("model_family") or "") != MODEL_FAMILY:
        blockers.append("NHL_FITTED_ARTIFACT_EMBEDDED_IDENTITY_MISMATCH")
    if str(artifact.get("artifact_format") or "") != "STANDARDIZED_LOGISTIC_JSON_V1":
        blockers.append("NHL_FITTED_ARTIFACT_FORMAT_UNSUPPORTED")
    if not isinstance(artifact.get("feature_names"), list) or tuple(artifact["feature_names"]) != FEATURE_NAMES:
        blockers.append("NHL_FITTED_ARTIFACT_FEATURE_ORDER_MISMATCH")
    coefficients = artifact.get("coefficients")
    means = artifact.get("scaler_mean")
    scales = artifact.get("scaler_scale")
    if (
        not isinstance(coefficients, list)
        or not isinstance(means, list)
        or not isinstance(scales, list)
        or len(coefficients) != len(FEATURE_NAMES)
        or len(means) != len(FEATURE_NAMES)
        or len(scales) != len(FEATURE_NAMES)
    ):
        blockers.append("NHL_FITTED_ARTIFACT_COEFFICIENTS_INVALID")
    else:
        for value in [*coefficients, *means, *scales, artifact.get("intercept")]:
            if _number(value) is None:
                blockers.append("NHL_FITTED_ARTIFACT_COEFFICIENTS_INVALID")
                break
        if any((_number(scale) or 0.0) == 0.0 for scale in scales):
            blockers.append("NHL_FITTED_ARTIFACT_SCALER_INVALID")
    if str(artifact.get("split_policy") or "") != SPLIT_POLICY:
        blockers.append("NHL_FITTED_ARTIFACT_SPLIT_POLICY_INVALID")

    stored_counts = (
        row.get("training_rows"),
        row.get("calibration_rows"),
        row.get("test_rows"),
    )
    fitted_counts = (
        metrics.get("train_n"),
        metrics.get("calibration_n"),
        metrics.get("test_n"),
    )
    counts_valid = (
        all(type(value) is int and value > 0 for value in stored_counts)
        and all(type(value) is int and value > 0 for value in fitted_counts)
        and stored_counts == fitted_counts
    )
    if not counts_valid:
        blockers.append("NHL_FITTED_ARTIFACT_PARTITION_MISMATCH")
    # Scientific candidate acceptance requires the recorded numerical
    # holdout/proper-score evidence, not just an artifact checksum and row count.
    # These are range-validity checks, not certification or performance floors.
    for metric in ("calibrated_brier", "raw_brier", "ece"):
        value = _number(metrics.get(metric))
        if value is None or not 0.0 <= value <= 1.0:
            blockers.append("NHL_FITTED_VALIDATION_METRICS_INVALID")
            break
    for metric in ("calibrated_log_loss", "raw_log_loss"):
        value = _number(metrics.get(metric))
        if value is None or value < 0.0:
            blockers.append("NHL_FITTED_VALIDATION_METRICS_INVALID")
            break
    # Never index or add unvalidated registry values. A malformed newest
    # candidate must yield a typed blocker and allow an older valid fallback.
    if not counts_valid or (
        type(artifact.get("train_end_index")) is not int
        or artifact.get("train_end_index") != stored_counts[0]
        or type(artifact.get("calibration_end_index")) is not int
        or artifact.get("calibration_end_index") != stored_counts[0] + stored_counts[1]
    ):
        blockers.append("NHL_FITTED_ARTIFACT_SPLIT_INDEX_MISMATCH")
    if metrics.get("market_features_used") is not False:
        blockers.append("NHL_FITTED_MARKET_FEATURES_FORBIDDEN")
    if metrics.get("historical_reconstruction") is not True:
        blockers.append("NHL_FITTED_HISTORICAL_RECONSTRUCTION_NOT_PROVEN")

    method = str(calibrator.get("method") or "")
    if method not in {IDENTITY_CALIBRATION_METHOD, EMPIRICAL_CALIBRATION_METHOD}:
        blockers.append("NHL_FITTED_CALIBRATOR_METHOD_UNSUPPORTED")
    # Reject unversioned / non-string calibrators during candidate selection so
    # an older valid candidate can be chosen. Do not invent a selection_version.
    selection_version = calibrator.get("selection_version")
    if not isinstance(selection_version, str) or not selection_version.strip():
        blockers.append("NHL_FITTED_CALIBRATOR_SELECTION_VERSION_MISSING")
    calibration_n = calibrator.get("training_n")
    if type(calibration_n) is not int or calibration_n < 30:
        blockers.append("NHL_FITTED_CALIBRATOR_SAMPLE_INSUFFICIENT")
    if method == EMPIRICAL_CALIBRATION_METHOD:
        bins = calibrator.get("bins")
        if not isinstance(bins, list) or not bins:
            blockers.append("NHL_FITTED_CALIBRATOR_BINS_MISSING")
        else:
            for entry in bins:
                if not isinstance(entry, Mapping):
                    blockers.append("NHL_FITTED_CALIBRATOR_BINS_INVALID")
                    break
                calibrated = _probability(entry.get("calibrated_probability"))
                lower = _probability(entry.get("wilson_lower"))
                upper = _probability(entry.get("wilson_upper"))
                raw_mean = _number(entry.get("raw_mean"))
                if (
                    calibrated is None or lower is None or upper is None
                    or raw_mean is None or not 0.0 <= raw_mean <= 1.0
                    or not lower <= calibrated <= upper
                ):
                    blockers.append("NHL_FITTED_CALIBRATOR_BINS_INVALID")
                    break

    created_at = _aware(row.get("created_at"))
    if created_at is None:
        blockers.append("NHL_FITTED_ARTIFACT_CREATED_AT_INVALID")

    if blockers:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            sorted(set(blockers)),
            {"candidate_id": row.get("candidate_id")},
        )
    return NHLFittedCandidate(
        candidate_id=str(row.get("candidate_id") or ""),
        model_version=str(row.get("model_artifact_version") or ""),
        model_family=str(row.get("model_family") or ""),
        dataset_hash=dataset_hash,
        training_code_sha=training_code_sha,
        artifact_checksum=checksum,
        created_at=created_at,
        artifact=dict(artifact),
        calibrator=dict(calibrator),
        metrics=dict(metrics),
        training_rows=int(stored_counts[0]),
        calibration_rows=int(stored_counts[1]),
        test_rows=int(stored_counts[2]),
        research_screen_pass=True,
        source_review_status=str(row.get("source_review_status") or "REQUIRED").upper(),
    )


def load_nhl_fitted_candidate(
    db: Any,
    *,
    as_of_utc: datetime | None = None,
) -> NHLFittedCandidate:
    """Resolve the newest eligible fitted NHL candidate from the governed registry.

    This is the only artifact-resolution path. Request evidence cannot override
    it, and a malformed row is skipped with its typed blockers reported when no
    eligible row remains.
    """
    if db is None:
        raise NHLFittedSpecialistError(
            "MODEL_UNAVAILABLE", ["NHL_FITTED_REGISTRY_UNAVAILABLE"]
        )
    as_of = as_of_utc or datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        raise ValueError("as_of_utc must be timezone-aware")
    select_columns = (
        "candidate_id,created_at,sport,league,model_family,model_artifact_version,"
        "feature_schema_version,source_policy_id,training_dataset_hash,"
        "training_code_sha,artifact_checksum,artifact_payload,calibrator_payload,"
        "validation_metrics,training_rows,calibration_rows,test_rows,"
        "research_screen_pass,source_review_status,lifecycle_state,promoted,"
        "active,probability_publishable,can_execute"
    )
    rejected: list[str] = []
    seen: set[tuple[str, str]] = set()
    rows_examined = 0
    pages_read = 0
    offset = 0
    while pages_read < NHL_FITTED_REGISTRY_MAX_PAGES:
        result = (
            db.table(CANDIDATE_TABLE)
            .select(select_columns)
            .eq("sport", "NHL")
            .eq("model_family", MODEL_FAMILY)
            .eq("lifecycle_state", "CANDIDATE")
            .eq("promoted", False)
            .eq("active", False)
            .eq("can_execute", False)
            .order("created_at", desc=True)
            .order("candidate_id", desc=True)
            .range(offset, offset + NHL_FITTED_REGISTRY_PAGE_SIZE - 1)
            .execute()
        )
        pages_read += 1
        batch = [
            dict(item)
            for item in (getattr(result, "data", None) or [])
            if isinstance(item, Mapping)
        ]
        if not batch:
            break
        advanced = False
        for row in batch:
            candidate_id = str(row.get("candidate_id") or "").strip()
            if not candidate_id:
                rejected.append("NHL_FITTED_ARTIFACT_CANDIDATE_ID_MISSING")
                rows_examined += 1
                advanced = True
                continue
            identity = (candidate_id, str(row.get("created_at") or ""))
            if identity in seen:
                continue
            seen.add(identity)
            advanced = True
            rows_examined += 1
            created_at = _aware(row.get("created_at"))
            if created_at is None or created_at > as_of + timedelta(minutes=5):
                rejected.append("NHL_FITTED_ARTIFACT_NOT_AVAILABLE_AS_OF")
                continue
            try:
                return _verify_candidate(row)
            except NHLFittedSpecialistError as exc:
                rejected.extend(exc.blockers)
        if not advanced:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_FITTED_REGISTRY_PAGE_STALLED"],
                {"rows_examined": rows_examined, "pages_read": pages_read},
            )
        if len(batch) < NHL_FITTED_REGISTRY_PAGE_SIZE:
            break
        offset += NHL_FITTED_REGISTRY_PAGE_SIZE
    else:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_FITTED_REGISTRY_SCAN_LIMIT"],
            {"rows_examined": rows_examined, "pages_read": pages_read},
        )
    raise NHLFittedSpecialistError(
        "MODEL_INPUTS_INSUFFICIENT",
        rejected or ["NHL_FITTED_ARTIFACT_UNAVAILABLE"],
        {"rows_examined": rows_examined, "pages_read": pages_read},
    )


def _project_source_event(row: Mapping[str, Any]) -> dict[str, Any]:
    """Project one source-event row into the reconstruction identity."""
    blockers: list[str] = []
    event_id = str(row.get("official_event_id") or "").strip()
    start = _aware(row.get("event_start_time"))
    home = str(row.get("home_participant") or "").strip().upper()
    away = str(row.get("away_participant") or "").strip().upper()
    outcome = row.get("outcome_json")
    if not isinstance(outcome, Mapping):
        blockers.append("NHL_SOURCE_OUTCOME_MISSING")
        outcome = {}
    home_score = outcome.get("home_score")
    away_score = outcome.get("away_score")
    season_value = str(row.get("season") or "").strip()
    if not season_value.isdigit():
        blockers.append("NHL_SOURCE_SEASON_UNVERIFIED")
    if not event_id or start is None or not home or not away or home == away:
        blockers.append("NHL_SOURCE_EVENT_IDENTITY_INVALID")
    if type(home_score) is not int or type(away_score) is not int or home_score < 0 or away_score < 0:
        blockers.append("NHL_SOURCE_SCORE_INVALID")
    if type(home_score) is int and type(away_score) is int and home_score == away_score:
        blockers.append("NHL_SOURCE_TIE_UNSUPPORTED")
    if outcome.get("positive_outcome") is not None and type(outcome.get("positive_outcome")) is not bool:
        blockers.append("NHL_SOURCE_OUTCOME_INVALID")
    game_type = outcome.get("game_type")
    neutral_site = outcome.get("neutral_site")
    game_state = str(outcome.get("game_state") or "").upper()
    provenance_version = str(outcome.get("provenance_version") or "")
    if type(game_type) is not int or game_type != 2:
        blockers.append("NHL_SOURCE_GAME_TYPE_UNVERIFIED")
    if type(neutral_site) is not bool:
        blockers.append("NHL_SOURCE_NEUTRAL_SITE_UNVERIFIED")
    if game_state not in {"FINAL", "OFF"}:
        blockers.append("NHL_SOURCE_GAME_STATE_UNVERIFIED")
    commitment = str(outcome.get("source_payload_commitment") or "").strip().lower()
    hash_scope = str(outcome.get("payload_hash_scope") or "")
    if provenance_version != SOURCE_PROVENANCE_VERSION:
        blockers.append("NHL_SOURCE_PROVENANCE_UNVERIFIED")
    if not _hash64(commitment):
        blockers.append("NHL_SOURCE_PAYLOAD_COMMITMENT_INVALID")
    if hash_scope != SOURCE_PAYLOAD_HASH_SCOPE:
        blockers.append("NHL_SOURCE_PAYLOAD_HASH_SCOPE_UNVERIFIED")
    if not _hash64(row.get("source_payload_sha256")):
        blockers.append("NHL_SOURCE_PAYLOAD_HASH_INVALID")
    if str(row.get("source_provider") or "") != SOURCE_POLICY_ID:
        blockers.append("NHL_SOURCE_PROVIDER_UNVERIFIED")
    if not str(row.get("source_uri") or "").startswith(
        "https://api-web.nhle.com/v1/club-schedule-season/"
    ):
        blockers.append("NHL_SOURCE_URI_UNVERIFIED")
    if not blockers:
        expected_hash = provenance_envelope_hash(
            official_event_id=event_id,
            season=season_value,
            event_start_time=start.isoformat(),
            home_team=home,
            away_team=away,
            home_score=int(home_score),
            away_score=int(away_score),
            game_type=game_type,
            game_state=game_state,
            neutral_site=neutral_site,
        )
        if expected_hash != str(row.get("source_payload_sha256") or "").strip().lower():
            blockers.append("NHL_SOURCE_PAYLOAD_HASH_MISMATCH")
    if blockers:
        raise NHLFittedSpecialistError("MODEL_INPUTS_INSUFFICIENT", blockers, {"event_id": event_id})
    return {
        "event_id": event_id,
        "start": start,
        "home": home,
        "away": away,
        "home_score": int(home_score),
        "away_score": int(away_score),
        "neutral_site": neutral_site,
        "game_type": game_type,
        "game_state": game_state,
        "provenance_version": provenance_version,
        "source_payload_sha256": str(row["source_payload_sha256"]).lower(),
    }


def load_nhl_season_events(db: Any, *, season: int) -> list[dict[str, Any]]:
    """Load the settled first-party NHL timeline for one season, paged."""
    if db is None:
        raise NHLFittedSpecialistError(
            "MODEL_UNAVAILABLE", ["NHL_FITTED_REGISTRY_UNAVAILABLE"]
        )
    columns = (
        "official_event_id,season,event_start_time,home_participant,away_participant,"
        "outcome_json,source_provider,source_uri,source_payload_sha256"
    )
    collected: list[dict[str, Any]] = []
    offset = 0
    while True:
        query = (
            db.table(SOURCE_TABLE)
            .select(columns)
            .eq("sport", "NHL")
            .eq("season", str(season))
            .order("event_start_time")
            .order("official_event_id")
            .order("source_payload_sha256")
        )
        page_method = getattr(query, "range", None)
        if callable(page_method):
            result = page_method(offset, offset + _PAGE_SIZE - 1).execute()
        else:  # narrow test doubles
            result = query.limit(_PAGE_SIZE).execute()
        batch = [dict(item) for item in (getattr(result, "data", None) or []) if isinstance(item, Mapping)]
        collected.extend(batch)
        if len(batch) < _PAGE_SIZE:
            break
        offset += _PAGE_SIZE
        if offset > _MAX_SEASON_EVENTS:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT", ["NHL_SOURCE_SEASON_TIMELINE_TOO_LARGE"]
            )
    return collected


def _recent_metrics(recent: deque[tuple[int, int, int]]) -> tuple[float, float, float, float]:
    """Aggregate recent win and goal differentials for form features."""
    n = len(recent)
    wins = sum(item[0] for item in recent)
    goals_for = sum(item[1] for item in recent)
    goals_against = sum(item[2] for item in recent)
    return wins / n, (goals_for - goals_against) / n, goals_for / n, goals_against / n


def _season_start_year(event_time: datetime) -> int:
    """Derive the NHL season start year from an event timestamp."""
    return event_time.year if event_time.month >= 7 else event_time.year - 1


def _season_id(start_year: int) -> int:
    return int(f"{int(start_year)}{int(start_year) + 1}")


def _supplied_season(value: Any) -> int | None:
    """Return an exact numeric season id, or None for malformed evidence."""
    if type(value) is int:
        return value
    if isinstance(value, str):
        text = value.strip()
        # Require ASCII digits: Unicode Nd can pass isdigit() and convert via int().
        if text and text.isascii() and text.isdigit():
            try:
                return int(text)
            except ValueError:
                return None
    return None


def _validated_target_season(value: Any, event_start: datetime) -> int:
    """Require caller season evidence to match the event-derived season."""
    target = _season_id(_season_start_year(event_start))
    if value in (None, ""):
        return target
    if _supplied_season(value) != target:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SEASON_IDENTITY_INVALID"],
        )
    return target


def _require_source_timeline_receipt(
    receipt: Mapping[str, Any] | None,
    *,
    season: int,
    prior_games: list[Mapping[str, Any]],
) -> None:
    """Fail closed unless an authoritative season-prior receipt matches storage.

    Stored V2 rows alone never prove missing games are absent. Elo depends on
    ratings propagated through non-target clubs, so the receipt must declare
    every settled regular-season event before the target — not only the two
    participating clubs.
    """
    if not isinstance(receipt, Mapping):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_MISSING"},
        )
    if receipt.get("provenance_complete") is not True:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_INCOMPLETE"},
        )
    if str(receipt.get("season") or "") != str(season):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SEASON_MISMATCH"},
        )
    expected_raw = receipt.get("settled_prior_event_ids")
    if not isinstance(expected_raw, (list, tuple, set, frozenset)):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_PRIOR_IDS_MISSING"},
        )
    expected = {str(item) for item in expected_raw}
    observed = {str(game.get("event_id") or "") for game in prior_games}
    observed.discard("")
    if observed != expected:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {
                "expected_n": len(expected),
                "observed_n": len(observed),
            },
        )


def reconstruct_nhl_pregame_features(
    events: Iterable[Mapping[str, Any]],
    *,
    official_event_id: str,
    event_start_time: Any,
    home_team: str,
    away_team: str,
    season: int | str | None = None,
    neutral_site: bool = False,
    source_timeline_receipt: Mapping[str, Any] | None = None,
) -> NHLFeatureReconstruction:
    """Replay prior settled games to the exact training feature vector.

    The state machine mirrors ``nhl_candidate_pipeline.reconstruct_training_rows``:
    per-season team state, Elo K=20, a 10-game recent window, and rest computed
    from the previous game start. The target event must not already be settled.

    ``source_timeline_receipt`` must prove the full settled-prior timeline is
    complete; rows currently stored in ``events`` are never treated as that
    proof.
    """
    event_id = str(official_event_id or "").strip()
    target_start = _aware(event_start_time)
    home = team_abbreviation(home_team)
    away = team_abbreviation(away_team)
    blockers: list[str] = []
    if not re.fullmatch(r"\d{10}", event_id):
        blockers.append("NHL_EVENT_IDENTITY_UNVERIFIED")
    if target_start is None:
        blockers.append("NHL_EVENT_TIME_INVALID")
        target_start = datetime.now(timezone.utc)
    if not home or not away or home == away:
        blockers.append("NHL_TEAM_IDENTITY_UNVERIFIED")
    expected_season = _season_id(_season_start_year(target_start))
    if season not in (None, "") and _supplied_season(season) != expected_season:
        blockers.append("NHL_SEASON_IDENTITY_INVALID")
    # Source-row persistence does not retain the raw neutral-site flag. Only an
    # explicit boolean may define the target feature; it is never inferred.
    if type(neutral_site) is not bool:
        blockers.append("NHL_NEUTRAL_SITE_UNVERIFIED")
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for raw in events:
        if not isinstance(raw, Mapping):
            blockers.append("NHL_SOURCE_EVENT_INVALID")
            continue
        grouped.setdefault(str(raw.get("official_event_id") or ""), []).append(raw)
    projected: dict[str, dict[str, Any]] = {}
    for raw_rows in grouped.values():
        provenanced = [
            raw for raw in raw_rows
            if isinstance(raw.get("outcome_json"), Mapping)
            and raw["outcome_json"].get("provenance_version") == SOURCE_PROVENANCE_VERSION
        ]
        # One authoritative V2 row supersedes a legacy sibling for the same
        # event. Without a V2 sibling the legacy row is still projected so its
        # typed provenance blocker is preserved rather than silently ignored.
        for raw in (provenanced or raw_rows):
            event = _project_source_event(raw)
            existing = projected.get(event["event_id"])
            if existing is not None:
                identity = (existing["start"], existing["home"], existing["away"],
                            existing["home_score"], existing["away_score"])
                candidate_identity = (event["start"], event["home"], event["away"],
                                      event["home_score"], event["away_score"])
                if identity != candidate_identity:
                    raise NHLFittedSpecialistError(
                        "MODEL_INPUTS_INSUFFICIENT",
                        ["NHL_SOURCE_EVENT_IDENTITY_CONFLICT"],
                        {"event_id": event["event_id"]},
                    )
                # A game appears in both clubs' schedules. Pick the smallest
                # payload hash so the timeline hash is reproducible across DB
                # row order.
                if event["source_payload_sha256"] < existing["source_payload_sha256"]:
                    projected[event["event_id"]] = event
                continue
            projected[event["event_id"]] = event
    if event_id in projected:
        raise NHLFittedSpecialistError(
            "MODEL_OUTPUT_INVALID",
            ["NHL_EVENT_ALREADY_SETTLED"],
            {"event_id": event_id},
        )
    if blockers:
        raise NHLFittedSpecialistError("MODEL_INPUTS_INSUFFICIENT", blockers, {"event_id": event_id})

    ordered = sorted(projected.values(), key=lambda item: (item["start"], item["event_id"]))
    prior_games = [game for game in ordered if game["start"] < target_start]
    _require_source_timeline_receipt(
        source_timeline_receipt,
        season=expected_season,
        prior_games=prior_games,
    )
    states: dict[str, dict[str, Any]] = {}
    def state(team: str) -> dict[str, Any]:
        return states.setdefault(
            team,
            {
                "elo": ELO_INITIAL,
                "wins": 0,
                "games": 0,
                "recent": deque(maxlen=RECENT_WINDOW),
                "last_start": None,
            },
        )

    prior_count = 0
    timeline: list[str] = []
    for game in ordered:
        if game["start"] >= target_start:
            continue
        home_state = state(game["home"])
        away_state = state(game["away"])
        home_win = game["home_score"] > game["away_score"]
        expected_home = 1.0 / (1.0 + math.pow(10.0, (away_state["elo"] - home_state["elo"]) / 400.0))
        delta = ELO_K * ((1.0 if home_win else 0.0) - expected_home)
        home_state["elo"] += delta
        away_state["elo"] -= delta
        home_state["wins"] += 1 if home_win else 0
        away_state["wins"] += 0 if home_win else 1
        home_state["games"] += 1
        away_state["games"] += 1
        home_state["recent"].append((1 if home_win else 0, game["home_score"], game["away_score"]))
        away_state["recent"].append((0 if home_win else 1, game["away_score"], game["home_score"]))
        home_state["last_start"] = game["start"]
        away_state["last_start"] = game["start"]
        prior_count += 1
        timeline.append(
            "|".join(
                [
                    game["event_id"],
                    game["start"].isoformat(),
                    game["home"],
                    game["away"],
                    str(game["home_score"]),
                    str(game["away_score"]),
                    game["source_payload_sha256"],
                ]
            )
        )

    home_state = state(str(home))
    away_state = state(str(away))
    if home_state["games"] < MIN_PRIOR_GAMES or away_state["games"] < MIN_PRIOR_GAMES:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_PRIOR_GAMES_INSUFFICIENT"],
            {
                "home_prior_games": home_state["games"],
                "away_prior_games": away_state["games"],
                "minimum": MIN_PRIOR_GAMES,
            },
        )
    home_rest = (target_start - home_state["last_start"]).total_seconds() / 86400.0
    away_rest = (target_start - away_state["last_start"]).total_seconds() / 86400.0
    if home_rest <= 0 or away_rest <= 0:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_CHRONOLOGY_INVALID"]
        )
    h_win10, h_gd10, h_gf10, h_ga10 = _recent_metrics(home_state["recent"])
    a_win10, a_gd10, a_gf10, a_ga10 = _recent_metrics(away_state["recent"])
    features = {
        "elo_delta": home_state["elo"] - away_state["elo"],
        "win_pct_l10_delta": h_win10 - a_win10,
        "goal_diff_l10_delta": h_gd10 - a_gd10,
        "goals_for_l10_delta": h_gf10 - a_gf10,
        "goals_against_l10_delta": h_ga10 - a_ga10,
        "season_win_pct_delta": (home_state["wins"] / home_state["games"])
        - (away_state["wins"] / away_state["games"]),
        "rest_days_delta": min(home_rest, 14.0) - min(away_rest, 14.0),
        "home_back_to_back": 1.0 if home_rest <= 1.5 else 0.0,
        "away_back_to_back": 1.0 if away_rest <= 1.5 else 0.0,
        "neutral_site": 1.0 if neutral_site else 0.0,
    }
    return NHLFeatureReconstruction(
        season=int(expected_season),
        official_event_id=event_id,
        event_start_time=target_start,
        feature_as_of=target_start - timedelta(seconds=1),
        home_team=str(home),
        away_team=str(away),
        features=features,
        home_prior_games=int(home_state["games"]),
        away_prior_games=int(away_state["games"]),
        prior_event_count=prior_count,
        timeline_hash=_sha256(timeline),
        home_rest_days=float(home_rest),
        away_rest_days=float(away_rest),
    )


def _apply_calibrator(raw: float, calibrator: Mapping[str, Any]) -> tuple[float, float | None, float | None]:
    """Apply a candidate calibrator to a raw model probability."""
    method = str(calibrator.get("method") or "")
    if method == IDENTITY_CALIBRATION_METHOD:
        return raw, None, None
    if method != EMPIRICAL_CALIBRATION_METHOD:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_FITTED_CALIBRATOR_METHOD_UNSUPPORTED"]
        )
    bins = [entry for entry in (calibrator.get("bins") or []) if isinstance(entry, Mapping)]
    if not bins:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_FITTED_CALIBRATOR_BINS_MISSING"]
        )
    chosen = min(bins, key=lambda entry: abs(float(entry["raw_mean"]) - raw))
    point = _probability(chosen.get("calibrated_probability"))
    lower = _probability(chosen.get("wilson_lower"))
    upper = _probability(chosen.get("wilson_upper"))
    if point is None or lower is None or upper is None:
        raise NHLFittedSpecialistError(
            "MODEL_OUTPUT_INVALID", ["NHL_FITTED_CALIBRATOR_BINS_INVALID"]
        )
    return point, min(lower, point), max(upper, point)


def score_nhl_fitted_candidate(
    candidate: NHLFittedCandidate,
    reconstruction: NHLFeatureReconstruction,
    *,
    event_key: str,
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    """Score one pregame event with the exact fitted artifact and calibrator."""
    for name in FEATURE_NAMES:
        if _number(reconstruction.features.get(name)) is None:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT", [f"NHL_FITTED_FEATURE_INVALID:{name}"]
            )
    artifact = candidate.artifact
    z = float(artifact["intercept"])
    for index, name in enumerate(FEATURE_NAMES):
        z += float(artifact["coefficients"][index]) * (
            (float(reconstruction.features[name]) - float(artifact["scaler_mean"][index]))
            / float(artifact["scaler_scale"][index])
        )
    raw_home = min(max(_sigmoid(z), 1e-6), 1.0 - 1e-6)
    calibrated_home, home_lower, home_upper = _apply_calibrator(raw_home, candidate.calibrator)
    calibrated_home = min(max(calibrated_home, 1e-6), 1.0 - 1e-6)
    calibrated_away = 1.0 - calibrated_home
    blockers: list[str] = []
    if home_lower is None or home_upper is None:
        away_lower = away_upper = None
        blockers.append("NHL_CALIBRATED_LOWER_BOUND_UNAVAILABLE")
        code = "MODEL_INPUTS_INSUFFICIENT"
    else:
        away_lower = min(max(1.0 - home_upper, 1e-6), 1.0 - 1e-6)
        away_upper = min(max(1.0 - home_lower, 1e-6), 1.0 - 1e-6)
        code = "SPORTING_PROBABILITY_SCORED_CANDIDATE"
    if home_lower is None:
        side = "home" if calibrated_home >= calibrated_away else "away"
    else:
        side = "home" if home_lower >= (away_lower or 0.0) else "away"
    selected = reconstruction.home_team if side == "home" else reconstruction.away_team
    selected_probability = calibrated_home if side == "home" else calibrated_away
    selected_lower = home_lower if side == "home" else away_lower
    selected_upper = home_upper if side == "home" else away_upper
    package = {
        "sport": "NHL",
        "league": "NHL",
        "candidate_family": "TEAM_EVENT",
        "controlling_specialist": "NHL_GAME_WIN_PROBABILITY_EXPERT_V1",
        "model_family": candidate.model_family,
        "model_version": candidate.model_version,
        "model_artifact_version": candidate.model_version,
        "model_artifact_checksum": candidate.artifact_checksum,
        "training_dataset_hash": candidate.dataset_hash,
        "training_code_sha": candidate.training_code_sha,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "source_policy_id": SOURCE_POLICY_ID,
        "official_event_id": reconstruction.official_event_id,
        "event_key": event_key,
        "event_start_time_utc": reconstruction.event_start_time.isoformat(),
        "home_team": reconstruction.home_team,
        "away_team": reconstruction.away_team,
        "selected_participant": selected,
        "selected_calibrated_probability": round(selected_probability, 6),
        "selected_calibrated_lower_bound": None if selected_lower is None else round(selected_lower, 6),
        "selected_calibrated_upper_bound": None if selected_upper is None else round(selected_upper, 6),
        "raw_home_probability": round(raw_home, 6),
        "raw_away_probability": round(1.0 - raw_home, 6),
        # Generic calibrated_* fields stay home-oriented for the registered
        # package contract; selected_calibrated_* carry the chosen side.
        "calibrated_probability": round(calibrated_home, 6),
        "calibrated_lower_bound": None if home_lower is None else round(home_lower, 6),
        "calibrated_upper_bound": None if home_upper is None else round(home_upper, 6),
        "calibrated_home_probability": round(calibrated_home, 6),
        "calibrated_home_lower_bound": None if home_lower is None else round(home_lower, 6),
        "calibrated_home_upper_bound": None if home_upper is None else round(home_upper, 6),
        "calibrated_away_probability": round(calibrated_away, 6),
        "calibrated_away_lower_bound": None if away_lower is None else round(away_lower, 6),
        "calibrated_away_upper_bound": None if away_upper is None else round(away_upper, 6),
        "calibration_method": candidate.selected_calibrator_method,
        "calibration_version": str(candidate.calibrator.get("selection_version") or ""),
        "calibration_status": "CANDIDATE",
        "calibration_health_status": (
            "RESEARCH_SCREEN_PASS" if candidate.research_screen_pass else "NOT_PASS"
        ),
        "calibration_history_present": True,
        "calibration_artifact_certified": False,
        "calibration_training_n": int(candidate.calibrator.get("training_n") or 0),
        "calibration_fit_end": candidate.created_at.isoformat(),
        "calibration_brier_score": _number(candidate.metrics.get("calibrated_brier")),
        "calibration_error": _number(candidate.metrics.get("ece")),
        "calibration_artifact_fingerprint": candidate.artifact_checksum,
        "calibration_source_data_hash": candidate.dataset_hash,
        "calibration_split_hash": _sha256(
            {
                "train_end": candidate.training_rows,
                "calibration_end": candidate.training_rows + candidate.calibration_rows,
                "dataset": candidate.dataset_hash,
            }
        ),
        "calibration_sample_scope": "NHL_HISTORICAL_TIME_SPLIT",
        "effective_sample_n": candidate.training_rows + candidate.calibration_rows,
        "immutable_model_timestamp": candidate.created_at.isoformat(),
        # Truthful provenance from registry + caller/source receipts — never invent.
        "candidate_id": candidate.candidate_id,
        "source_snapshot_id": str(evidence.get("source_snapshot_id") or "").strip(),
        "source_snapshot_timestamp": str(
            evidence.get("source_snapshot_timestamp") or ""
        ).strip(),
        "outcome_space": FULL_GAME_SETTLEMENT,
        "feature_reconstruction": {
            "season": reconstruction.season,
            "feature_as_of": reconstruction.feature_as_of.isoformat(),
            "home_prior_games": reconstruction.home_prior_games,
            "away_prior_games": reconstruction.away_prior_games,
            "prior_event_count": reconstruction.prior_event_count,
            "timeline_hash": reconstruction.timeline_hash,
            "market_features_used": False,
        },
        "evidence_consumed": {
            key: evidence.get(key)
            for key in (
                "official_event_id",
                "goalie_status",
                "goalie_status_observed_at",
                "goalie_identity_snapshot_id",
                "injury_report",
                "rest_travel",
                "settlement_basis",
                "source_snapshot_id",
                "source_snapshot_timestamp",
            )
        },
        "fitted_registry_scoring": True,
        "code": code,
        "blockers": blockers,
        "probability_publishable": False,
        "rank_eligible": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "event_prediction_id": (
            f"NHL:{candidate.model_version}:{reconstruction.official_event_id}"
        ),
        "prediction_id": (
            f"NHL:{candidate.model_version}:{reconstruction.official_event_id}"
        ),
        "can_execute": False,
    }
    return package


def _evidence(req: Any) -> dict[str, Any]:
    """Copy sport-specific evidence from the request into a plain dict."""
    value = getattr(req, "sport_specific_evidence", None)
    return dict(value) if isinstance(value, Mapping) else {}


SERVER_REST_TRAVEL_DERIVATION = "NHL_OFFICIAL_TIMELINE_PRIOR_START_V1"


def _server_rest_travel(
    reconstruction: NHLFeatureReconstruction, receipt: Mapping[str, Any]
) -> dict[str, Any]:
    """Rest evidence derived server-side from the reconstructed official timeline.

    The fitted model's rest features (``rest_days_delta`` and the two
    back-to-back flags) are computed from this same timeline. A caller mapping
    is never consumed by the model, so it cannot satisfy this input. Travel is
    not a model feature and is reported as not modeled, never inferred.
    """
    home_rest = reconstruction.home_rest_days
    away_rest = reconstruction.away_rest_days
    if not all(
        isinstance(v, float) and math.isfinite(v) and v > 0 for v in (home_rest, away_rest)
    ):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_REST_TRAVEL_UNAVAILABLE"]
        )
    return {
        "derivation": SERVER_REST_TRAVEL_DERIVATION,
        "source_policy_id": SOURCE_POLICY_ID,
        "timeline_hash": reconstruction.timeline_hash,
        "timeline_receipt_verified_at": str(receipt.get("verified_at") or "").strip() or None,
        "feature_as_of": reconstruction.feature_as_of.isoformat(),
        "home_rest_days": round(home_rest, 6),
        "away_rest_days": round(away_rest, 6),
        "home_back_to_back": bool(reconstruction.features.get("home_back_to_back")),
        "away_back_to_back": bool(reconstruction.features.get("away_back_to_back")),
        "travel": "NOT_MODELED",
        "caller_value_consumed": False,
        "market_features_used": False,
        "can_execute": False,
    }


def score_current_nhl_event(
    req: Any, *, db: Any = None, now_utc: datetime | None = None,
    certified_candidate: NHLFittedCandidate | None = None,
) -> dict[str, Any]:
    """Score one current NHL event; a receipt-bound override is backend-only.

    The public request schema never supplies this argument. Certified callers
    first verify the exact persisted candidate against the independently
    approved receipt, then pass that immutable object without global mutation.
    """
    evidence = _evidence(req)
    now = now_utc or datetime.now(timezone.utc)
    blockers: list[str] = []
    official_id = str(evidence.get("official_event_id") or getattr(req, "official_event_id", "") or "").strip()
    if not re.fullmatch(r"\d{10}", official_id):
        blockers.append("NHL_EVENT_IDENTITY_UNVERIFIED")
    target_start = _aware(getattr(req, "event_start_time_utc", None))
    if target_start is None:
        blockers.append("NHL_EVENT_TIME_INVALID")
    elif target_start <= now:
        blockers.append("NHL_EVENT_NOT_PREGAME")
    evidence_basis = evidence.get("settlement_basis")
    if not isinstance(evidence_basis, str) or evidence_basis not in ACCEPTED_SETTLEMENT_BASES:
        blockers.append("NHL_SETTLEMENT_BASIS_UNVERIFIED")
    request_basis = getattr(req, "settlement_basis", None)
    if request_basis not in (None, ""):
        if (
            not isinstance(request_basis, str)
            or request_basis.strip() not in REQUEST_FULL_GAME_OT_SO_BASES
        ):
            blockers.append("NHL_SETTLEMENT_BASIS_MISMATCH")
    goalie_status = str(evidence.get("goalie_status") or "").strip().upper()
    if goalie_status not in CONFIRMED_GOALIE_STATUSES:
        blockers.append("NHL_STARTING_GOALIE_NOT_CONFIRMED")
    observed_at = _aware(evidence.get("goalie_status_observed_at"))
    if observed_at is None or observed_at > now or (now - observed_at) > MAX_EVIDENCE_AGE:
        blockers.append("NHL_GOALIE_STATUS_STALE")
    if not str(evidence.get("goalie_identity_snapshot_id") or "").strip():
        blockers.append("NHL_GOALIE_IDENTITY_UNVERIFIED")
    injury_report = evidence.get("injury_report")
    if not isinstance(injury_report, Mapping) or not injury_report:
        blockers.append("NHL_INJURY_REPORT_UNAVAILABLE")
    # rest_travel is not a caller input: it is derived below from the same
    # server-owned official timeline that produces the model's rest features.
    if not str(evidence.get("source_snapshot_id") or "").strip():
        blockers.append("NHL_SOURCE_SNAPSHOT_MISSING")
    if blockers:
        raise NHLFittedSpecialistError("MODEL_INPUTS_INSUFFICIENT", sorted(set(blockers)))

    neutral_site = evidence.get("neutral_site")
    if type(neutral_site) is not bool:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_NEUTRAL_SITE_UNVERIFIED"]
        )
    season = _validated_target_season(evidence.get("season"), target_start)
    provider = db if db is not None else _REGISTRY_DB_PROVIDER
    if provider is None:
        raise NHLFittedSpecialistError(
            "MODEL_UNAVAILABLE", ["NHL_FITTED_REGISTRY_UNAVAILABLE"]
        )
    client = provider() if callable(provider) else provider
    if certified_candidate is not None and not isinstance(certified_candidate, NHLFittedCandidate):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_CERTIFIED_CANDIDATE_TYPE_INVALID"]
        )
    candidate = (
        certified_candidate if certified_candidate is not None
        else load_nhl_fitted_candidate(client, as_of_utc=now)
    )
    events = load_nhl_season_events(client, season=season)
    home_team = str(getattr(req, "home_team", "") or "")
    away_team = str(getattr(req, "away_team", "") or "")
    # Timeline completeness is server-owned. Caller evidence cannot supply or
    # override the receipt; tests install a provider seam instead.
    receipt = resolve_nhl_timeline_receipt(
        season=season,
        event_start_time=target_start,
        home_team=home_team,
        away_team=away_team,
        db=client,
        as_of_utc=now,
    )
    scoring_evidence = dict(evidence)
    # Caller snapshot provenance stays caller-owned; never borrow receipt time.
    snapshot_at = _aware(scoring_evidence.get("source_snapshot_timestamp"))
    if snapshot_at is None or snapshot_at > now or snapshot_at >= target_start:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_SNAPSHOT_TIMESTAMP_MISSING"],
        )
    reconstruction = reconstruct_nhl_pregame_features(
        events,
        official_event_id=official_id,
        event_start_time=target_start.isoformat(),
        home_team=home_team,
        away_team=away_team,
        season=season,
        neutral_site=neutral_site,
        source_timeline_receipt=receipt,
    )
    # Server-derived rest replaces any caller mapping before it can be echoed
    # as consumed evidence. Fails closed if the timeline cannot provide it.
    scoring_evidence["rest_travel"] = _server_rest_travel(reconstruction, receipt)
    package = score_nhl_fitted_candidate(
        candidate,
        reconstruction,
        event_key=str(getattr(req, "event_key", "") or f"NHL:{official_id}"),
        evidence=scoring_evidence,
    )
    verified_at = str(receipt.get("verified_at") or "").strip()
    if verified_at:
        package["timeline_receipt_verified_at"] = verified_at
    return package


def persist_nhl_season_timeline_receipt(
    db: Any, receipt: Mapping[str, Any], *, lease_token: str | None = None
) -> dict[str, Any]:
    """Persist a verified full-season timeline receipt for later scoring."""
    if db is None:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_STORE_UNAVAILABLE"},
        )
    if receipt.get("provenance_complete") is not True:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_INCOMPLETE"},
        )
    season = str(receipt.get("season") or "").strip()
    settled = receipt.get("settled_events")
    scheduled = receipt.get("scheduled_events")
    digest = str(receipt.get("schedule_digest") or "").strip().lower()
    if not season or not isinstance(settled, list) or not isinstance(scheduled, list):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_INVALID"},
        )
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SCHEDULE_DIGEST_MISSING"},
        )
    if str(receipt.get("season_scope") or "") != "FULL_SEASON":
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_PARTIAL_SCOPE"},
        )
    row = {
        "season": season,
        "provenance_complete": True,
        "season_scope": "FULL_SEASON",
        "settled_events": list(settled),
        "scheduled_events": list(scheduled),
        "schedule_digest": digest,
        "schedule_retrieved_at": str(receipt.get("schedule_retrieved_at") or ""),
        "verified_at": str(receipt.get("verified_at") or datetime.now(timezone.utc).isoformat()),
        "ingest_code_sha": str(receipt.get("ingest_code_sha") or ""),
        "source": str(receipt.get("source") or "NHL_SOURCE_REINGEST"),
        "can_execute": False,
    }
    # Protected ingestion always uses the token-fenced RPC; standalone
    # direct calls are retained for nonproduction fixture tests only.
    if lease_token is not None:
        rpc = getattr(db, "rpc", None)
        if not callable(rpc):
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT", ["NHL_SOURCE_REINGEST_LEASE_STORE_UNAVAILABLE"]
            )
        try:
            response = rpc("wow_nhl_persist_reingest_timeline", {
                "p_season": season, "p_token": lease_token, "p_receipt": row,
            }).execute()
        except Exception as exc:  # noqa: BLE001 - fail closed at DB boundary
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_SOURCE_TIMELINE_RECEIPT_PERSIST_FAILED"],
                {"error_type": type(exc).__name__},
            ) from exc
        data = getattr(response, "data", None)
        if isinstance(data, list) and len(data) == 1:
            data = data[0]
        if not isinstance(data, Mapping) or data.get("can_execute") is not False:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT", ["NHL_SOURCE_REINGEST_LEASE_OUTPUT_INVALID"]
            )
        if data.get("status") != "NHL_SEASON_TIMELINE_RECEIPT_PERSISTED":
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                [str(data.get("code") or "NHL_SOURCE_TIMELINE_RECEIPT_PERSIST_FAILED")],
            )
        return {
            "status": "NHL_SEASON_TIMELINE_RECEIPT_PERSISTED",
            "season": season, "settled_event_n": len(settled),
            "scheduled_event_n": len(scheduled), "schedule_digest": digest,
            "written": data.get("written"), "can_execute": False,
        }
    result = (
        db.table(TIMELINE_RECEIPT_TABLE)
        .upsert([row], on_conflict="season")
        .execute()
    )
    return {
        "status": "NHL_SEASON_TIMELINE_RECEIPT_PERSISTED",
        "season": season,
        "settled_event_n": len(settled),
        "scheduled_event_n": len(scheduled),
        "schedule_digest": digest,
        "written": len(getattr(result, "data", None) or []),
        "can_execute": False,
    }


def load_nhl_season_timeline_receipt(db: Any, *, season: int | str) -> dict[str, Any] | None:
    """Load the newest verified full-season timeline receipt for one season."""
    if db is None:
        return None
    query = (
        db.table(TIMELINE_RECEIPT_TABLE)
        .select(
            "season,provenance_complete,season_scope,settled_events,"
            "scheduled_events,schedule_digest,schedule_retrieved_at,"
            "verified_at,ingest_code_sha,source"
        )
        .eq("season", str(season))
        .order("verified_at", desc=True)
        .limit(1)
    )
    result = query.execute()
    rows = [dict(item) for item in (getattr(result, "data", None) or []) if isinstance(item, Mapping)]
    return rows[0] if rows else None


def timeline_receipt_for_target(
    stored: Mapping[str, Any],
    *,
    event_start_time: datetime,
    season: int | str,
    as_of_utc: datetime | None = None,
) -> dict[str, Any]:
    """Project a persisted season receipt onto priors strictly before the target."""
    if stored.get("provenance_complete") is not True:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_INCOMPLETE"},
        )
    if str(stored.get("season_scope") or "") != "FULL_SEASON":
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_PARTIAL_SCOPE"},
        )
    if str(stored.get("season") or "") != str(season):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SEASON_MISMATCH"},
        )
    digest = str(stored.get("schedule_digest") or "").strip().lower()
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SCHEDULE_DIGEST_MISSING"},
        )
    if not isinstance(stored.get("scheduled_events"), list):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SCHEDULE_COVERAGE_INVALID"},
        )
    settled = stored.get("settled_events")
    if not isinstance(settled, list):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_INVALID"},
        )
    now = as_of_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("as_of_utc must be timezone-aware")
    verified_at = _aware(stored.get("verified_at"))
    if (
        verified_at is None
        or verified_at > now + RECEIPT_FUTURE_SKEW
        or now - verified_at > RECEIPT_MAX_AGE
    ):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_STALE"},
        )
    prior_ids: set[str] = set()
    for item in settled:
        if not isinstance(item, Mapping):
            continue
        start = _aware(item.get("event_start_time"))
        if start is None or start >= event_start_time:
            continue
        event_id = str(item.get("official_event_id") or "").strip()
        if event_id:
            prior_ids.add(event_id)
    # The receipt is a point-in-time snapshot. A game still scheduled when
    # acquired may have settled before this target, changing rest, fatigue,
    # Elo and form. It must be re-ingested before the target can be scored.
    # A game on the same slate that cannot be final before the target puck
    # drop cannot change those inputs and does not hold the target.
    for item in stored["scheduled_events"]:
        if not isinstance(item, Mapping):
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
                {"reason": "SOURCE_TIMELINE_SCHEDULE_INVALID"},
            )
        scheduled_id = str(item.get("official_event_id") or "").strip()
        scheduled_start = _aware(item.get("event_start_time"))
        if not scheduled_id or scheduled_start is None:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
                {"reason": "SOURCE_TIMELINE_SCHEDULE_INVALID"},
            )
        if scheduled_start <= event_start_time - NHL_MIN_START_TO_FINAL and scheduled_id not in prior_ids:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
                {
                    "reason": "SOURCE_TIMELINE_PRIOR_GAME_UNSETTLED_IN_RECEIPT",
                    "official_event_id": scheduled_id,
                },
            )
    return {
        "provenance_complete": True,
        "season": str(season),
        "settled_prior_event_ids": sorted(prior_ids),
        "source": str(stored.get("source") or "NHL_SOURCE_REINGEST"),
        "verified_at": str(stored.get("verified_at") or ""),
    }


def build_independent_schedule_coverage(
    schedule_events: Iterable[Mapping[str, Any]],
    *,
    season: int | str,
    retrieved_at: str,
    source: str = SCHEDULE_COVERAGE_SOURCE,
) -> dict[str, Any]:
    """Build independent season-schedule coverage including unsettled games.

    Settled V2 rows alone cannot self-attest FULL_SEASON completeness. The
    official schedule denominator must be supplied separately and digest-bound.
    """
    season_token = str(season or "").strip()
    retrieved = str(retrieved_at or "").strip()
    if not season_token or not retrieved or _aware(retrieved) is None:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_SCHEDULE_COVERAGE_INVALID"},
        )
    by_id: dict[str, dict[str, str]] = {}
    for raw in schedule_events:
        if not isinstance(raw, Mapping):
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
                {"reason": "SOURCE_SCHEDULE_EVENT_INVALID"},
            )
        event_id = str(raw.get("official_event_id") or "").strip()
        start = _aware(raw.get("event_start_time"))
        state = str(raw.get("game_state") or "").strip().upper()
        game_type = raw.get("game_type")
        if not event_id or start is None:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
                {"reason": "SOURCE_SCHEDULE_EVENT_INVALID"},
            )
        if type(game_type) is not int or game_type != 2:
            continue
        if state not in SETTLED_SCHEDULE_STATES | UNSETTLED_SCHEDULE_STATES:
            continue
        item = {
            "official_event_id": event_id,
            "event_start_time": start.isoformat(),
            "game_state": state,
        }
        existing = by_id.get(event_id)
        if existing is not None and existing != item:
            raise NHLFittedSpecialistError(
                "MODEL_INPUTS_INSUFFICIENT",
                ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
                {
                    "reason": "SOURCE_SCHEDULE_EVENT_IDENTITY_CONFLICT",
                    "official_event_id": event_id,
                },
            )
        by_id[event_id] = item
    ordered = sorted(
        by_id.values(),
        key=lambda row: (row["event_start_time"], row["official_event_id"]),
    )
    settled = [row for row in ordered if row["game_state"] in SETTLED_SCHEDULE_STATES]
    scheduled = [
        row for row in ordered if row["game_state"] in UNSETTLED_SCHEDULE_STATES
    ]
    digest_payload = {
        "season": season_token,
        "events": [
            {
                "official_event_id": row["official_event_id"],
                "event_start_time": row["event_start_time"],
                "game_state": row["game_state"],
            }
            for row in ordered
        ],
    }
    digest = _sha256(digest_payload)
    return {
        "season": season_token,
        "settled_event_ids": [row["official_event_id"] for row in settled],
        "scheduled_or_unsettled_event_ids": [
            row["official_event_id"] for row in scheduled
        ],
        "all_event_ids": [row["official_event_id"] for row in ordered],
        "settled_events": [
            {
                "official_event_id": row["official_event_id"],
                "event_start_time": row["event_start_time"],
            }
            for row in settled
        ],
        "scheduled_events": [
            {
                "official_event_id": row["official_event_id"],
                "event_start_time": row["event_start_time"],
                "game_state": row["game_state"],
            }
            for row in scheduled
        ],
        "schedule_digest": digest,
        "schedule_retrieved_at": retrieved,
        "source": str(source or SCHEDULE_COVERAGE_SOURCE),
        "can_execute": False,
    }


def build_reingest_timeline_receipt(
    verified_rows: Iterable[Mapping[str, Any]],
    *,
    season: int | str,
    ingest_code_sha: str,
    schedule_coverage: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Build a persistable full-season receipt from verified V2 settled rows.

    FULL_SEASON requires independently sourced schedule coverage. A valid
    settled subset cannot self-attest completeness.
    """
    if not isinstance(schedule_coverage, Mapping):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SCHEDULE_COVERAGE_MISSING"},
        )
    if str(schedule_coverage.get("season") or "") != str(season):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SEASON_MISMATCH"},
        )
    expected_settled = {
        str(item).strip()
        for item in (schedule_coverage.get("settled_event_ids") or [])
        if str(item).strip()
    }
    digest = str(schedule_coverage.get("schedule_digest") or "").strip().lower()
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SCHEDULE_DIGEST_MISSING"},
        )
    scheduled_events = schedule_coverage.get("scheduled_events")
    if not isinstance(scheduled_events, list):
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_SCHEDULE_COVERAGE_INVALID"},
        )

    settled_events: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in verified_rows:
        if not isinstance(row, Mapping):
            continue
        event_id = str(row.get("official_event_id") or "").strip()
        if not event_id or event_id in seen:
            continue
        outcome = row.get("outcome_json")
        if not isinstance(outcome, Mapping):
            continue
        if outcome.get("provenance_version") != SOURCE_PROVENANCE_VERSION:
            continue
        if type(outcome.get("game_type")) is not int or outcome.get("game_type") != 2:
            continue
        if type(outcome.get("neutral_site")) is not bool:
            continue
        if str(outcome.get("game_state") or "").upper() not in SETTLED_SCHEDULE_STATES:
            continue
        start = _aware(row.get("event_start_time"))
        if start is None:
            continue
        seen.add(event_id)
        settled_events.append(
            {
                "official_event_id": event_id,
                "event_start_time": start.isoformat(),
            }
        )
    settled_events.sort(key=lambda item: (item["event_start_time"], item["official_event_id"]))
    observed = {item["official_event_id"] for item in settled_events}
    if observed != expected_settled:
        missing = sorted(expected_settled - observed)
        unexpected = sorted(observed - expected_settled)
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {
                "reason": "SOURCE_TIMELINE_SCHEDULE_COVERAGE_INCOMPLETE",
                "missing_settled_event_n": len(missing),
                "unexpected_settled_event_n": len(unexpected),
                "missing_settled_event_ids": missing[:20],
                "unexpected_settled_event_ids": unexpected[:20],
            },
        )
    return {
        "season": str(season),
        "provenance_complete": True,
        "season_scope": "FULL_SEASON",
        "settled_events": settled_events,
        "scheduled_events": [
            dict(item) for item in scheduled_events if isinstance(item, Mapping)
        ],
        "schedule_digest": digest,
        "schedule_retrieved_at": str(
            schedule_coverage.get("schedule_retrieved_at") or ""
        ),
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "ingest_code_sha": str(ingest_code_sha or ""),
        "source": "NHL_SOURCE_REINGEST",
        "can_execute": False,
    }



def acquire_nhl_reingest_season_lease(
    db: Any,
    *,
    season: int | str,
    lease_token: str,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Acquire only through one database-atomic, server-clock season RPC.

    A client SELECT+UPSERT fallback can grant two conflicting writers.
    now_utc remains for compatibility but never overrides PostgreSQL time.
    """
    del now_utc
    season_token = str(season or "").strip()
    token = str(lease_token or "").strip()
    if not season_token or not token:
        return {"status": "BLOCKED", "code": "NHL_SOURCE_REINGEST_LEASE_INVALID", "can_execute": False}
    rpc = getattr(db, "rpc", None)
    if not callable(rpc):
        return {"status": "BLOCKED", "code": "NHL_SOURCE_REINGEST_LEASE_STORE_UNAVAILABLE", "can_execute": False}
    try:
        response = rpc("wow_nhl_claim_reingest_lease", {
            "p_season": season_token, "p_token": token,
        }).execute()
    except Exception as exc:  # noqa: BLE001 - RPC is an external atomic boundary
        return {
            "status": "BLOCKED",
            "code": "NHL_SOURCE_REINGEST_LEASE_STORE_UNAVAILABLE",
            "detail": {"error_type": type(exc).__name__, "retryable": True},
            "can_execute": False,
        }
    data = getattr(response, "data", None)
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    if not isinstance(data, Mapping) or data.get("can_execute") is not False:
        return {"status": "BLOCKED", "code": "NHL_SOURCE_REINGEST_LEASE_OUTPUT_INVALID", "can_execute": False}
    status = str(data.get("status") or "")
    if (
        status == "NHL_SOURCE_REINGEST_LEASE_ACQUIRED"
        and str(data.get("season") or "") == season_token
        and str(data.get("lease_token") or "") == token
        and _aware(data.get("expires_at")) is not None
    ):
        return {
            "status": status, "season": season_token, "lease_token": token,
            "expires_at": str(data["expires_at"]), "can_execute": False,
        }
    return {
        "status": "BLOCKED",
        "code": str(data.get("code") or "NHL_SOURCE_REINGEST_LEASE_OUTPUT_INVALID")
        if status == "BLOCKED" else "NHL_SOURCE_REINGEST_LEASE_OUTPUT_INVALID",
        "detail": {"season": season_token, "retryable": True},
        "can_execute": False,
    }


def release_nhl_reingest_season_lease(
    db: Any, *, season: int | str, lease_token: str
) -> dict[str, Any]:
    """Release only the exact token through a database-owned atomic RPC."""
    rpc = getattr(db, "rpc", None)
    if not callable(rpc):
        return {"status": "NHL_SOURCE_REINGEST_LEASE_RELEASE_SKIPPED", "can_execute": False}
    try:
        response = rpc("wow_nhl_release_reingest_lease", {
            "p_season": str(season or "").strip(), "p_token": str(lease_token or "").strip(),
        }).execute()
        data = getattr(response, "data", None)
        if isinstance(data, list) and len(data) == 1:
            data = data[0]
        if isinstance(data, Mapping) and data.get("can_execute") is False:
            if data.get("status") in {
                "NHL_SOURCE_REINGEST_LEASE_RELEASED",
                "NHL_SOURCE_REINGEST_LEASE_RELEASE_SKIPPED",
            }:
                return dict(data)
    except Exception:  # noqa: BLE001 - terminal release must not mask original failure
        pass
    return {"status": "NHL_SOURCE_REINGEST_LEASE_RELEASE_SKIPPED", "can_execute": False}

def resolve_nhl_timeline_receipt(
    *,
    season: int,
    event_start_time: datetime,
    home_team: str = "",
    away_team: str = "",
    session: Any = None,
    db: Any = None,
    as_of_utc: datetime | None = None,
) -> dict[str, Any]:
    """Resolve the server-side season timeline receipt for scoring.

    Scoring never fetches club schedules. It uses a verified receipt persisted
    by full-season re-ingest, or a test-only provider seam.
    """
    del session  # retained for provider/call-site compatibility; unused on score path
    if _TIMELINE_RECEIPT_PROVIDER is not None:
        return _TIMELINE_RECEIPT_PROVIDER(
            season=season,
            event_start_time=event_start_time,
            home_team=home_team,
            away_team=away_team,
            session=None,
            db=db,
            as_of_utc=as_of_utc,
        )
    stored = load_nhl_season_timeline_receipt(db, season=season)
    if stored is None:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": "SOURCE_TIMELINE_RECEIPT_MISSING"},
        )
    return timeline_receipt_for_target(
        stored,
        event_start_time=event_start_time,
        season=season,
        as_of_utc=as_of_utc,
    )


def build_official_season_timeline_receipt(
    *,
    season: int,
    event_start_time: datetime,
    session: Any = None,
) -> dict[str, Any]:
    """Build a full-season settled-prior receipt from official NHL schedules.

    Elo for the target clubs depends on ratings propagated through other clubs,
    so the receipt covers every settled regular-season game before the target.
    """
    from nhl_candidate_pipeline import NHLCandidateError, fetch_historical_games

    start_year = int(str(season)[:4]) if len(str(season)) >= 4 else _season_start_year(event_start_time)
    fetch_kwargs: dict[str, Any] = {} if session is None else {"session": session}
    try:
        games = fetch_historical_games(
            [start_year],
            strict=True,
            **fetch_kwargs,
        )
    except NHLCandidateError as exc:
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_SOURCE_TIMELINE_INCOMPLETE"],
            {"reason": str(exc.code)},
        ) from exc
    prior_ids: set[str] = set()
    for game in games:
        start = _aware(game.event_start_time)
        if start is None or start >= event_start_time:
            continue
        if int(getattr(game, "game_type", 2) or 2) != 2:
            continue
        prior_ids.add(str(game.game_id))
    return {
        "provenance_complete": True,
        "season": str(season),
        "settled_prior_event_ids": sorted(prior_ids),
        "source": "NHL_PUBLIC_WEB_API_SEASON_SCHEDULE",
    }


def build_official_club_timeline_receipt(
    *,
    season: int,
    event_start_time: datetime,
    home_team: str = "",
    away_team: str = "",
    session: Any = None,
) -> dict[str, Any]:
    """Compatibility wrapper; timeline completeness is season-wide for Elo."""
    del home_team, away_team
    return build_official_season_timeline_receipt(
        season=season,
        event_start_time=event_start_time,
        session=session,
    )


def _fitted_http_failure(req: Any, exc: NHLFittedSpecialistError):
    """Translate a native fitted-specialist hold into the shared bridge shape."""
    from v17.team_event_bridge_runtime import _model_failure_detail

    status_code = {
        "MODEL_UNAVAILABLE": 409,
        "MODEL_INPUTS_INSUFFICIENT": 422,
        "MODEL_OUTPUT_INVALID": 500,
    }.get(exc.code, 500)
    blocker = exc.blockers[0] if exc.blockers else "NHL_FITTED_SPECIALIST_BLOCKED"
    return _model_failure_detail(
        req,
        code=exc.code,
        blocker=blocker,
        status_code=status_code,
        extra={
            "blockers": list(exc.blockers),
            "model_invoked": exc.code != "MODEL_UNAVAILABLE",
            "detail": exc.detail,
        },
    )


def score_nhl_fitted_team_event(req: Any, **_kwargs: Any) -> dict[str, Any]:
    """Bridge-compatible scorer; extra bridge kwargs are intentionally ignored."""
    try:
        return score_current_nhl_event(req)
    except NHLFittedSpecialistError as exc:
        # The registered bridge calls this function directly rather than going
        # through _score_one, so preserve the native typed blocker here.
        raise _fitted_http_failure(req, exc) from exc


__all__ = [
    "ACCEPTED_SETTLEMENT_BASES",
    "REQUEST_FULL_GAME_OT_SO_BASES",
    "CAN_EXECUTE",
    "CANDIDATE_TABLE",
    "CONFIRMED_GOALIE_STATUSES",
    "FEATURE_NAMES",
    "FEATURE_SCHEMA_VERSION",
    "MODEL_FAMILY",
    "NHLFeatureReconstruction",
    "NHLFittedCandidate",
    "NHLFittedSpecialistError",
    "PROBABILITY_PUBLISHABLE",
    "SOURCE_POLICY_ID",
    "SOURCE_TABLE",
    "RECEIPT_FUTURE_SKEW",
    "RECEIPT_MAX_AGE",
    "TIMELINE_RECEIPT_TABLE",
    "REINGEST_LEASE_TABLE",
    "REINGEST_LEASE_TTL",
    "SCHEDULE_COVERAGE_SOURCE",
    "SETTLED_SCHEDULE_STATES",
    "UNSETTLED_SCHEDULE_STATES",
    "acquire_nhl_reingest_season_lease",
    "build_independent_schedule_coverage",
    "build_official_club_timeline_receipt",
    "build_official_season_timeline_receipt",
    "build_reingest_timeline_receipt",
    "install_nhl_fitted_registry_provider",
    "install_nhl_timeline_receipt_provider",
    "load_nhl_fitted_candidate",
    "load_nhl_season_events",
    "load_nhl_season_timeline_receipt",
    "persist_nhl_season_timeline_receipt",
    "reconstruct_nhl_pregame_features",
    "release_nhl_reingest_season_lease",
    "reset_nhl_fitted_registry_provider",
    "reset_nhl_timeline_receipt_provider",
    "resolve_nhl_timeline_receipt",
    "score_current_nhl_event",
    "score_nhl_fitted_candidate",
    "score_nhl_fitted_team_event",
    "timeline_receipt_for_target",
]
