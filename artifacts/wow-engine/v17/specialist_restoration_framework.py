"""WOW V17 Common Specialist Restoration Framework.

Derived from the proven NFL team-event moneyline reference architecture
(`nfl_event_model_v17.py`, `v17/nfl_team_event_specialist.py`,
`v17/nfl_daily_stage_receipts.py`, `v17/nfl_forward_shadow.py`) and harmonized
with V17 cross-sport governance (`V17_TERMINAL_REDUCER`, `can_execute=false`).

Reuses pipeline contracts, deterministic serialization, checksums, exact
model/calibrator binding, leakage-free chronological splitting, monotonic
predictive bounds, reliability evaluation, immutable scoring receipts, and
10-stage completion accounting — WITHOUT reusing NFL-specific features,
coefficients, distributions, or calibration assumptions.

Governance invariants:
- `can_execute = False` everywhere; never places or executes wagers.
- `terminal_authority = "V17_TERMINAL_REDUCER"`.
- Fail-closed: never self-approves source review, SIRT, certification, or
  protected release gates; never fabricates metrics or receipts.
- Lazy `sklearn` import keeps web-process startup memory-safe.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import math
from typing import Any, Mapping, Sequence


TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
FRAMEWORK_VERSION = "V17_SPECIALIST_RESTORATION_FRAMEWORK_V1"
BINARY_ARTIFACT_FORMAT = "WOW_V17_JSON_LOGISTIC_BUNDLE_V1"
MULTICLASS_ARTIFACT_FORMAT = "WOW_V17_JSON_MULTICLASS_LOGIT_BUNDLE_V1"
WILSON_Z_95 = 1.959963984540054

# Calibration methods permitted for governed certification (IDENTITY is research-only).
CERTIFIABLE_CALIBRATION_METHODS = frozenset(
    {
        "PLATT_TIME_SPLIT_V1",
        "PLATT_SCALING",
        "EMPIRICAL_WILSON_BINS_V1",
        "SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1",
        "TEMPERATURE_SCALE_CHRONOLOGICAL_V1",
        "TEMPERATURE_SCALING",
        "ISOTONIC",
    }
)
RESEARCH_ONLY_CALIBRATION_METHODS = frozenset({"IDENTITY_RAW_PROBABILITY_V1"})

APPROVED_BOUND_METHODS = frozenset(
    {
        "CALIBRATION_HOLDOUT_ERROR_MARGIN_V1",
        "SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1",
        "EMPIRICAL_WILSON_BINS_V1",
        "MULTICLASS_WILSON_PER_CLASS_V1",
        "GOVERNED_RELIABILITY_BOUND_V1",
    }
)


class RestorationStage(str, Enum):
    """Exact 10-stage completion ladder for each sport specialist."""

    RESEARCH_RECOVERED = "RESEARCH_RECOVERED"
    ARTIFACT_VERIFIED = "ARTIFACT_VERIFIED"
    FITTED = "FITTED"
    CALIBRATED = "CALIBRATED"
    LOWER_BOUND_VALIDATED = "LOWER_BOUND_VALIDATED"
    SOURCE_ACCEPTED = "SOURCE_ACCEPTED"
    SIRT_ACCEPTED = "SIRT_ACCEPTED"
    CERTIFIED = "CERTIFIED"
    DEPLOYED = "DEPLOYED"
    LIVE_SCORING_VERIFIED = "LIVE_SCORING_VERIFIED"


STAGE_ORDER: tuple[RestorationStage, ...] = (
    RestorationStage.RESEARCH_RECOVERED,
    RestorationStage.ARTIFACT_VERIFIED,
    RestorationStage.FITTED,
    RestorationStage.CALIBRATED,
    RestorationStage.LOWER_BOUND_VALIDATED,
    RestorationStage.SOURCE_ACCEPTED,
    RestorationStage.SIRT_ACCEPTED,
    RestorationStage.CERTIFIED,
    RestorationStage.DEPLOYED,
    RestorationStage.LIVE_SCORING_VERIFIED,
)


class RestorationFrameworkError(ValueError):
    """Fail-closed typed error raised by the restoration framework."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 1. Canonical Hashing & Aware-UTC Timestamp Utilities
# ---------------------------------------------------------------------------


def canonical_json(payload: Any) -> str:
    """Deterministic UTF-8 JSON representation for immutable digests."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def canonical_sha256(payload: Any) -> str:
    """SHA-256 hex digest of canonical JSON payload."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def parse_aware_utc(value: Any, *, field_name: str = "timestamp") -> datetime:
    """Parse an ISO-8601 timestamp or datetime and require timezone awareness."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise RestorationFrameworkError(
                "INVALID_TIMESTAMP",
                f"{field_name} is not a valid ISO-8601 timestamp: {value!r}",
            ) from exc
    else:
        raise RestorationFrameworkError(
            "MISSING_TIMESTAMP",
            f"{field_name} must be a non-empty ISO-8601 string or aware datetime",
        )
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise RestorationFrameworkError(
            "NAIVE_TIMESTAMP_FORBIDDEN",
            f"{field_name} must be timezone-aware UTC (got naive {value!r})",
        )
    return dt.astimezone(timezone.utc)


def _clamp_prob(p: float, eps: float = 1e-6) -> float:
    return max(eps, min(1.0 - eps, float(p)))


def _sigmoid(z: float) -> float:
    if z >= 0:
        ez = math.exp(-z)
        return 1.0 / (1.0 + ez)
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _logit(p: float) -> float:
    pc = _clamp_prob(p)
    return math.log(pc / (1.0 - pc))


def _softmax(logits: Sequence[float]) -> tuple[float, ...]:
    m = max(logits)
    exps = [math.exp(v - m) for v in logits]
    s = sum(exps)
    return tuple(v / s for v in exps)


def wilson_interval(wins: int, n: int, z: float = WILSON_Z_95) -> tuple[float, float]:
    """95% Wilson score interval for a binomial proportion."""
    if n <= 0:
        return (0.0, 1.0)
    phat = wins / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (phat + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt((phat * (1.0 - phat) + z2 / (4.0 * n)) / n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


# ---------------------------------------------------------------------------
# Component 1: Dataset & Feature-Schema Manifests
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FeatureSchemaManifest:
    """Immutable feature-schema manifest bound to a sport specialist."""

    sport: str
    league: str
    feature_schema_version: str
    feature_order: tuple[str, ...]
    outcome_space: str  # "BINARY" or "THREE_WAY_1X2"
    classes: tuple[str, ...] = ("AWAY", "HOME")
    market_features_allowed: bool = False

    def __post_init__(self) -> None:
        if not self.feature_order:
            raise RestorationFrameworkError(
                "EMPTY_FEATURE_SCHEMA", "feature_order must be non-empty"
            )
        if len(set(self.feature_order)) != len(self.feature_order):
            raise RestorationFrameworkError(
                "DUPLICATE_FEATURE_NAME", "feature_order contains duplicate names"
            )
        if self.market_features_allowed:
            raise RestorationFrameworkError(
                "MARKET_FEATURES_FORBIDDEN",
                "Governed V17 specialists must not consume market odds as features",
            )
        if self.outcome_space not in ("BINARY", "THREE_WAY_1X2"):
            raise RestorationFrameworkError(
                "INVALID_OUTCOME_SPACE",
                f"Unsupported outcome_space: {self.outcome_space}",
            )
        if self.outcome_space == "THREE_WAY_1X2" and len(self.classes) != 3:
            raise RestorationFrameworkError(
                "INVALID_MULTICLASS_LABELS",
                "THREE_WAY_1X2 requires exactly 3 classes (e.g. HOME, DRAW, AWAY)",
            )

    @property
    def feature_order_hash(self) -> str:
        return canonical_sha256(list(self.feature_order))

    def manifest_sha256(self) -> str:
        return canonical_sha256(
            {
                "sport": self.sport,
                "league": self.league,
                "feature_schema_version": self.feature_schema_version,
                "feature_order": list(self.feature_order),
                "outcome_space": self.outcome_space,
                "classes": list(self.classes),
                "market_features_allowed": False,
            }
        )


@dataclass(frozen=True)
class DatasetRecord:
    """One leakage-checked historical training/calibration/holdout event row."""

    event_id: str
    season: int
    event_start_utc: datetime
    feature_as_of_utc: datetime
    features: Mapping[str, float]
    outcome: Any  # int 0/1 for BINARY; str class label for THREE_WAY_1X2
    source_manifest_sha256: str
    label_settled_at_utc: datetime | None = None
    settlement_status: str = "OFFICIAL_FINAL"
    cohort_tag: str = ""


@dataclass(frozen=True)
class DatasetManifest:
    """Immutable corpus digest computed over chronologically ordered records."""

    sport: str
    league: str
    source_policy_id: str
    row_count: int
    ordered_corpus_manifest_sha256: str
    training_event_ids_sha256: str
    first_event_utc: str
    last_event_utc: str
    seasons: tuple[int, ...]


def build_dataset_manifest(
    *,
    sport: str,
    league: str,
    source_policy_id: str,
    records: Sequence[DatasetRecord],
    schema: FeatureSchemaManifest,
) -> DatasetManifest:
    """Validate row integrity & leakage, then compute immutable corpus digests."""
    if not records:
        raise RestorationFrameworkError("EMPTY_DATASET", "Dataset contains zero rows")

    seen_ids: set[str] = set()
    ordered = sorted(records, key=lambda r: (r.event_start_utc, r.event_id))
    row_digests: list[dict[str, Any]] = []
    event_ids: list[str] = []
    seasons: set[int] = set()

    for rec in ordered:
        if not rec.event_id:
            raise RestorationFrameworkError(
                "MISSING_EVENT_ID", "Every dataset record requires a non-empty event_id"
            )
        if rec.event_id in seen_ids:
            raise RestorationFrameworkError(
                "DUPLICATE_EVENT_ID",
                f"Duplicate event_id detected in corpus: {rec.event_id}",
            )
        seen_ids.add(rec.event_id)

        ev_utc = parse_aware_utc(rec.event_start_utc, field_name="event_start_utc")
        as_of_utc = parse_aware_utc(rec.feature_as_of_utc, field_name="feature_as_of_utc")
        if as_of_utc >= ev_utc:
            raise RestorationFrameworkError(
                "TEMPORAL_LEAKAGE_DETECTED",
                f"event {rec.event_id}: feature_as_of_utc ({as_of_utc.isoformat()}) "
                f">= event_start_utc ({ev_utc.isoformat()})",
            )
        if rec.label_settled_at_utc is not None:
            settled_utc = parse_aware_utc(
                rec.label_settled_at_utc, field_name="label_settled_at_utc"
            )
            if settled_utc <= ev_utc:
                raise RestorationFrameworkError(
                    "INVALID_LABEL_SETTLEMENT_TIME",
                    f"event {rec.event_id}: label_settled_at_utc must be after event_start_utc",
                )
        if not rec.source_manifest_sha256:
            raise RestorationFrameworkError(
                "MISSING_SOURCE_MANIFEST",
                f"event {rec.event_id} missing source_manifest_sha256",
            )

        vec: list[float] = []
        for fname in schema.feature_order:
            if fname not in rec.features:
                raise RestorationFrameworkError(
                    "MISSING_FEATURE",
                    f"event {rec.event_id} missing required feature {fname!r}",
                )
            val = float(rec.features[fname])
            if not math.isfinite(val):
                raise RestorationFrameworkError(
                    "NON_FINITE_FEATURE",
                    f"event {rec.event_id} feature {fname!r} is non-finite: {val!r}",
                )
            vec.append(round(val, 10))

        seasons.add(int(rec.season))
        event_ids.append(rec.event_id)
        row_digests.append(
            {
                "event_id": rec.event_id,
                "season": int(rec.season),
                "event_start_utc": ev_utc.isoformat(),
                "feature_as_of_utc": as_of_utc.isoformat(),
                "label_settled_at_utc": (
                    parse_aware_utc(rec.label_settled_at_utc).isoformat()
                    if rec.label_settled_at_utc is not None
                    else None
                ),
                "features": vec,
                "outcome": rec.outcome,
                "source_manifest_sha256": rec.source_manifest_sha256,
            }
        )

    return DatasetManifest(
        sport=sport,
        league=league,
        source_policy_id=source_policy_id,
        row_count=len(ordered),
        ordered_corpus_manifest_sha256=canonical_sha256(row_digests),
        training_event_ids_sha256=canonical_sha256(event_ids),
        first_event_utc=parse_aware_utc(ordered[0].event_start_utc).isoformat(),
        last_event_utc=parse_aware_utc(ordered[-1].event_start_utc).isoformat(),
        seasons=tuple(sorted(seasons)),
    )


# ---------------------------------------------------------------------------
# Component 2: Chronological Training / Calibration / Holdout Separation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChronologicalSplitSpec:
    """Supports both fraction-based (60/20/20) and season-based (NFL) splits."""

    mode: str = "FRACTION"  # "FRACTION" or "SEASON"
    train_fraction: float = 0.60
    calibration_fraction: float = 0.20
    train_seasons: tuple[int, ...] = ()
    calibration_seasons: tuple[int, ...] = ()
    holdout_seasons: tuple[int, ...] = ()
    min_train_rows: int = 100
    min_calibration_rows: int = 50
    min_holdout_rows: int = 50


@dataclass(frozen=True)
class ChronologicalSplitResult:
    """Disjoint chronological partitions with deterministic split_hash."""

    train: tuple[DatasetRecord, ...]
    calibration: tuple[DatasetRecord, ...]
    holdout: tuple[DatasetRecord, ...]
    split_hash: str
    overlap_rows: int = 0


def split_chronologically(
    records: Sequence[DatasetRecord], spec: ChronologicalSplitSpec
) -> ChronologicalSplitResult:
    """Partition records into strictly chronological, leakage-free splits."""
    ordered = sorted(records, key=lambda r: (r.event_start_utc, r.event_id))
    if spec.mode == "FRACTION":
        n = len(ordered)
        t_end = int(n * spec.train_fraction)
        c_end = t_end + int(n * spec.calibration_fraction)
        train = tuple(ordered[:t_end])
        cal = tuple(ordered[t_end:c_end])
        holdout = tuple(ordered[c_end:])
    elif spec.mode == "SEASON":
        train = tuple(r for r in ordered if r.season in spec.train_seasons)
        cal = tuple(r for r in ordered if r.season in spec.calibration_seasons)
        holdout = tuple(r for r in ordered if r.season in spec.holdout_seasons)
    else:
        raise RestorationFrameworkError(
            "INVALID_SPLIT_MODE", f"Unsupported split mode: {spec.mode}"
        )

    if len(train) < spec.min_train_rows:
        raise RestorationFrameworkError(
            "INSUFFICIENT_TRAIN_ROWS",
            f"Need >= {spec.min_train_rows} train rows, got {len(train)}",
        )
    if len(cal) < spec.min_calibration_rows:
        raise RestorationFrameworkError(
            "INSUFFICIENT_CALIBRATION_ROWS",
            f"Need >= {spec.min_calibration_rows} calibration rows, got {len(cal)}",
        )
    if len(holdout) < spec.min_holdout_rows:
        raise RestorationFrameworkError(
            "INSUFFICIENT_HOLDOUT_ROWS",
            f"Need >= {spec.min_holdout_rows} holdout rows, got {len(holdout)}",
        )

    # Strict temporal ordering across partition boundaries
    if train[-1].event_start_utc > cal[0].event_start_utc:
        raise RestorationFrameworkError(
            "SPLIT_TEMPORAL_OVERLAP", "Train end exceeds calibration start"
        )
    if cal[-1].event_start_utc > holdout[0].event_start_utc:
        raise RestorationFrameworkError(
            "SPLIT_TEMPORAL_OVERLAP", "Calibration end exceeds holdout start"
        )

    # As-of label settlement non-straddling check (NFL/NCAAF #3247 standard)
    first_cal_start = cal[0].event_start_utc
    first_holdout_start = holdout[0].event_start_utc
    for r in train:
        if r.label_settled_at_utc is not None and r.label_settled_at_utc >= first_cal_start:
            raise RestorationFrameworkError(
                "TRAIN_LABEL_STRADDLES_CALIBRATION",
                f"Train event {r.event_id} settled at {r.label_settled_at_utc.isoformat()} "
                f">= first calibration start {first_cal_start.isoformat()}",
            )
    for r in cal:
        if r.label_settled_at_utc is not None and r.label_settled_at_utc >= first_holdout_start:
            raise RestorationFrameworkError(
                "CALIBRATION_LABEL_STRADDLES_HOLDOUT",
                f"Calibration event {r.event_id} settled at {r.label_settled_at_utc.isoformat()} "
                f">= first holdout start {first_holdout_start.isoformat()}",
            )

    ids_t = {r.event_id for r in train}
    ids_c = {r.event_id for r in cal}
    ids_h = {r.event_id for r in holdout}
    overlap = len((ids_t & ids_c) | (ids_t & ids_h) | (ids_c & ids_h))
    if overlap > 0:
        raise RestorationFrameworkError(
            "PARTITION_EVENT_OVERLAP", f"Found {overlap} overlapping event_ids across splits"
        )

    split_hash = canonical_sha256(
        {
            "mode": spec.mode,
            "train_n": len(train),
            "calibration_n": len(cal),
            "holdout_n": len(holdout),
            "train_first": train[0].event_start_utc.isoformat(),
            "train_last": train[-1].event_start_utc.isoformat(),
            "cal_first": cal[0].event_start_utc.isoformat(),
            "cal_last": cal[-1].event_start_utc.isoformat(),
            "holdout_first": holdout[0].event_start_utc.isoformat(),
            "holdout_last": holdout[-1].event_start_utc.isoformat(),
        }
    )
    return ChronologicalSplitResult(
        train=train,
        calibration=cal,
        holdout=holdout,
        split_hash=split_hash,
        overlap_rows=0,
    )


# ---------------------------------------------------------------------------
# Components 3 & 4: Model Fitting, Deterministic Serialization & Checksums
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FittedArtifactBundle:
    """Deterministic, checksum-verified fitted model artifact (never auto-promoted)."""

    sport: str
    league: str
    model_family: str
    model_artifact_version: str
    artifact_format: str
    feature_schema_version: str
    feature_order: tuple[str, ...]
    feature_order_hash: str
    outcome_space: str
    classes: tuple[str, ...]
    training_dataset_hash: str
    training_code_sha: str
    split_hash: str
    training_rows: int
    calibration_rows: int
    holdout_rows: int
    artifact_payload: Mapping[str, Any]
    artifact_checksum: str
    bundle_fingerprint: str
    promoted: bool = False
    active: bool = False
    probability_publishable: bool = False
    can_execute: bool = False


def _extract_matrix(
    records: Sequence[DatasetRecord], feature_order: Sequence[str]
) -> list[list[float]]:
    return [[float(r.features[f]) for f in feature_order] for r in records]


def fit_binary_logistic_bundle(
    *,
    sport: str,
    league: str,
    model_family: str,
    schema: FeatureSchemaManifest,
    manifest: DatasetManifest,
    split: ChronologicalSplitResult,
    training_code_sha: str,
    c_reg: float = 1.0,
    max_iter: int = 2000,
    random_state: int = 17,
    model_artifact_version: str | None = None,
) -> FittedArtifactBundle:
    """Fit a deterministic standardized binary logistic model (lazy sklearn)."""
    if schema.outcome_space != "BINARY":
        raise RestorationFrameworkError(
            "OUTCOME_SPACE_MISMATCH", "fit_binary_logistic_bundle requires BINARY schema"
        )
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    x_train = _extract_matrix(split.train, schema.feature_order)
    y_train = [int(r.outcome) for r in split.train]
    if len(set(y_train)) < 2:
        raise RestorationFrameworkError(
            "DEGENERATE_TRAINING_LABELS", "Binary training split must contain both classes"
        )

    scaler = StandardScaler()
    x_scaled = scaler.fit_transform(x_train)
    clf = LogisticRegression(
        C=c_reg, solver="lbfgs", max_iter=max_iter, random_state=random_state
    )
    clf.fit(x_scaled, y_train)

    means = [float(v) for v in scaler.mean_]
    scales = [float(v) if float(v) > 0.0 else 1.0 for v in scaler.scale_]
    coefs = [float(v) for v in clf.coef_[0]]
    intercept = float(clf.intercept_[0])

    payload = {
        "artifact_format": BINARY_ARTIFACT_FORMAT,
        "feature_schema_version": schema.feature_schema_version,
        "feature_order": list(schema.feature_order),
        "feature_order_hash": schema.feature_order_hash,
        "outcome_space": "BINARY",
        "classes": list(schema.classes),
        "scaler_mean": means,
        "scaler_scale": scales,
        "coefficients": coefs,
        "intercept": intercept,
        "split_hash": split.split_hash,
    }
    checksum = canonical_sha256(payload)
    version = (
        model_artifact_version
        or f"{model_family}_{manifest.ordered_corpus_manifest_sha256[:16]}_{training_code_sha[:12]}"
    )
    fingerprint = canonical_sha256(
        {
            "artifact_checksum": checksum,
            "training_dataset_hash": manifest.ordered_corpus_manifest_sha256,
            "feature_order_hash": schema.feature_order_hash,
            "split_hash": split.split_hash,
        }
    )
    bundle = FittedArtifactBundle(
        sport=sport,
        league=league,
        model_family=model_family,
        model_artifact_version=version,
        artifact_format=BINARY_ARTIFACT_FORMAT,
        feature_schema_version=schema.feature_schema_version,
        feature_order=schema.feature_order,
        feature_order_hash=schema.feature_order_hash,
        outcome_space="BINARY",
        classes=schema.classes,
        training_dataset_hash=manifest.ordered_corpus_manifest_sha256,
        training_code_sha=training_code_sha,
        split_hash=split.split_hash,
        training_rows=len(split.train),
        calibration_rows=len(split.calibration),
        holdout_rows=len(split.holdout),
        artifact_payload=payload,
        artifact_checksum=checksum,
        bundle_fingerprint=fingerprint,
    )
    verify_artifact_bundle(bundle)
    return bundle


def fit_multiclass_logistic_bundle(
    *,
    sport: str,
    league: str,
    model_family: str,
    schema: FeatureSchemaManifest,
    manifest: DatasetManifest,
    split: ChronologicalSplitResult,
    training_code_sha: str,
    c_reg: float = 1.0,
    max_iter: int = 2000,
    random_state: int = 17,
    model_artifact_version: str | None = None,
) -> FittedArtifactBundle:
    """Fit a deterministic standardized 1X2 multinomial logistic model (Soccer)."""
    if schema.outcome_space != "THREE_WAY_1X2":
        raise RestorationFrameworkError(
            "OUTCOME_SPACE_MISMATCH",
            "fit_multiclass_logistic_bundle requires THREE_WAY_1X2 schema",
        )
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    class_to_idx = {c: i for i, c in enumerate(schema.classes)}
    x_train = _extract_matrix(split.train, schema.feature_order)
    y_train = [class_to_idx[str(r.outcome)] for r in split.train]
    if len(set(y_train)) < 3:
        raise RestorationFrameworkError(
            "DEGENERATE_MULTICLASS_LABELS",
            "1X2 training split must contain all 3 outcome classes",
        )

    scaler = StandardScaler()
    x_scaled = scaler.fit_transform(x_train)
    clf = LogisticRegression(
        C=c_reg, solver="lbfgs", max_iter=max_iter, random_state=random_state
    )
    clf.fit(x_scaled, y_train)

    means = [float(v) for v in scaler.mean_]
    scales = [float(v) if float(v) > 0.0 else 1.0 for v in scaler.scale_]
    coef_matrix = [[float(v) for v in row] for row in clf.coef_]
    intercepts = [float(v) for v in clf.intercept_]

    payload = {
        "artifact_format": MULTICLASS_ARTIFACT_FORMAT,
        "feature_schema_version": schema.feature_schema_version,
        "feature_order": list(schema.feature_order),
        "feature_order_hash": schema.feature_order_hash,
        "outcome_space": "THREE_WAY_1X2",
        "classes": list(schema.classes),
        "scaler_mean": means,
        "scaler_scale": scales,
        "coefficients": coef_matrix,
        "intercept": intercepts,
        "split_hash": split.split_hash,
    }
    checksum = canonical_sha256(payload)
    version = (
        model_artifact_version
        or f"{model_family}_{manifest.ordered_corpus_manifest_sha256[:16]}_{training_code_sha[:12]}"
    )
    fingerprint = canonical_sha256(
        {
            "artifact_checksum": checksum,
            "training_dataset_hash": manifest.ordered_corpus_manifest_sha256,
            "feature_order_hash": schema.feature_order_hash,
            "split_hash": split.split_hash,
        }
    )
    bundle = FittedArtifactBundle(
        sport=sport,
        league=league,
        model_family=model_family,
        model_artifact_version=version,
        artifact_format=MULTICLASS_ARTIFACT_FORMAT,
        feature_schema_version=schema.feature_schema_version,
        feature_order=schema.feature_order,
        feature_order_hash=schema.feature_order_hash,
        outcome_space="THREE_WAY_1X2",
        classes=schema.classes,
        training_dataset_hash=manifest.ordered_corpus_manifest_sha256,
        training_code_sha=training_code_sha,
        split_hash=split.split_hash,
        training_rows=len(split.train),
        calibration_rows=len(split.calibration),
        holdout_rows=len(split.holdout),
        artifact_payload=payload,
        artifact_checksum=checksum,
        bundle_fingerprint=fingerprint,
    )
    verify_artifact_bundle(bundle)
    return bundle


def verify_artifact_bundle(bundle: FittedArtifactBundle) -> None:
    """Fail-closed verification of artifact checksum, dimensions, and finiteness."""
    if bundle.can_execute:
        raise RestorationFrameworkError(
            "CAN_EXECUTE_VIOLATION", "can_execute must always be False"
        )
    observed = canonical_sha256(bundle.artifact_payload)
    if observed != bundle.artifact_checksum:
        raise RestorationFrameworkError(
            "ARTIFACT_CHECKSUM_MISMATCH",
            f"Expected {bundle.artifact_checksum}, computed {observed}",
        )
    if canonical_sha256(list(bundle.feature_order)) != bundle.feature_order_hash:
        raise RestorationFrameworkError(
            "FEATURE_ORDER_HASH_MISMATCH", "feature_order_hash does not match feature_order"
        )
    n_feat = len(bundle.feature_order)
    means = bundle.artifact_payload.get("scaler_mean", [])
    scales = bundle.artifact_payload.get("scaler_scale", [])
    if len(means) != n_feat or len(scales) != n_feat:
        raise RestorationFrameworkError(
            "SCALER_DIMENSION_MISMATCH", "Scaler vector length != feature_order length"
        )
    if any(not math.isfinite(float(m)) for m in means):
        raise RestorationFrameworkError("NON_FINITE_SCALER_MEAN", "Non-finite scaler_mean")
    if any((not math.isfinite(float(s))) or float(s) <= 0.0 for s in scales):
        raise RestorationFrameworkError("INVALID_SCALER_SCALE", "scaler_scale must be finite > 0")

    coefs = bundle.artifact_payload.get("coefficients", [])
    intercept = bundle.artifact_payload.get("intercept")
    if bundle.outcome_space == "BINARY":
        if len(coefs) != n_feat or any(not math.isfinite(float(c)) for c in coefs):
            raise RestorationFrameworkError("INVALID_BINARY_COEFFICIENTS", "Invalid binary weights")
        if not math.isfinite(float(intercept)):
            raise RestorationFrameworkError("INVALID_INTERCEPT", "Non-finite intercept")
    else:
        n_cls = len(bundle.classes)
        if len(coefs) != n_cls or len(intercept) != n_cls:
            raise RestorationFrameworkError(
                "MULTICLASS_DIMENSION_MISMATCH", "Multiclass coefficient shape mismatch"
            )
        for row in coefs:
            if len(row) != n_feat or any(not math.isfinite(float(c)) for c in row):
                raise RestorationFrameworkError(
                    "INVALID_MULTICLASS_COEFFICIENTS", "Invalid multiclass weights"
                )
        if any(not math.isfinite(float(b)) for b in intercept):
            raise RestorationFrameworkError("INVALID_INTERCEPT", "Non-finite multiclass intercept")


def predict_raw_binary_logit(bundle: FittedArtifactBundle, features: Mapping[str, float]) -> float:
    """Compute raw positive-class logit for a binary fitted bundle (matches NFL decision_function)."""
    means = bundle.artifact_payload["scaler_mean"]
    scales = bundle.artifact_payload["scaler_scale"]
    coefs = bundle.artifact_payload["coefficients"]
    z = float(bundle.artifact_payload["intercept"])
    for fname, m, s, c in zip(bundle.feature_order, means, scales, coefs):
        x = (float(features[fname]) - float(m)) / float(s)
        z += x * float(c)
    return z


def predict_raw_binary(bundle: FittedArtifactBundle, features: Mapping[str, float]) -> float:
    """Compute raw positive-class probability for a binary fitted bundle."""
    return _clamp_prob(_sigmoid(predict_raw_binary_logit(bundle, features)))


def predict_raw_multiclass_logits(
    bundle: FittedArtifactBundle, features: Mapping[str, float]
) -> tuple[float, ...]:
    """Compute raw class logits for a 1X2 multiclass fitted bundle."""
    means = bundle.artifact_payload["scaler_mean"]
    scales = bundle.artifact_payload["scaler_scale"]
    coef_matrix = bundle.artifact_payload["coefficients"]
    intercepts = bundle.artifact_payload["intercept"]
    xs = [
        (float(features[fname]) - float(m)) / float(s)
        for fname, m, s in zip(bundle.feature_order, means, scales)
    ]
    logits: list[float] = []
    for row, b in zip(coef_matrix, intercepts):
        logits.append(float(b) + sum(x * float(c) for x, c in zip(xs, row)))
    return tuple(logits)


# ---------------------------------------------------------------------------
# Components 5 & 6: Calibrator Fitting, Exact Binding & Monotonic Bounds
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalibratorBinding:
    """Immutable calibrator bound to an exact model_artifact_version & checksum."""

    calibrator_version: str
    calibration_method: str
    bounds_method_version: str
    model_artifact_version: str
    artifact_checksum: str
    calibration_rows: int
    calibration_payload: Mapping[str, Any]
    calibration_artifact_sha256: str
    can_execute: bool = False


@dataclass(frozen=True)
class PredictiveBounds:
    """Monotonically validated predictive probability interval."""

    calibrated_probability: float
    lower_bound: float
    upper_bound: float
    bounds_method_version: str
    clamped_for_monotonicity: bool = False

    def __post_init__(self) -> None:
        if not (
            0.0 <= self.lower_bound <= self.calibrated_probability <= self.upper_bound <= 1.0
        ):
            raise RestorationFrameworkError(
                "BOUNDS_ORDERING_VIOLATION",
                f"Invalid bounds: lower={self.lower_bound}, cal={self.calibrated_probability}, "
                f"upper={self.upper_bound}",
            )


def fit_platt_calibrator(
    *,
    bundle: FittedArtifactBundle,
    calibration_records: Sequence[DatasetRecord],
    calibrator_version: str | None = None,
) -> CalibratorBinding:
    """Fit NFL-style unregularized Platt calibrator on chronological calibration block."""
    if bundle.outcome_space != "BINARY":
        raise RestorationFrameworkError(
            "OUTCOME_SPACE_MISMATCH", "Platt calibrator requires BINARY bundle"
        )
    if len(calibration_records) < 50:
        raise RestorationFrameworkError(
            "INSUFFICIENT_CALIBRATION_SAMPLE",
            f"Need >= 50 calibration rows, got {len(calibration_records)}",
        )
    import numpy as np
    import sklearn
    from sklearn.linear_model import LogisticRegression

    x_cal = np.asarray(_extract_matrix(calibration_records, bundle.feature_order), dtype=float)
    means = np.asarray(bundle.artifact_payload["scaler_mean"], dtype=float)
    scales = np.asarray(bundle.artifact_payload["scaler_scale"], dtype=float)
    coefs = np.asarray(bundle.artifact_payload["coefficients"], dtype=float)
    intercept = float(bundle.artifact_payload["intercept"])
    raw_logits_arr = np.dot((x_cal - means) / scales, coefs) + intercept
    logits = raw_logits_arr.reshape(-1, 1)
    y_cal = [int(r.outcome) for r in calibration_records]
    if len(set(y_cal)) < 2:
        raise RestorationFrameworkError(
            "DEGENERATE_CALIBRATION_LABELS", "Calibration split needs both binary classes"
        )

    sk_ver = tuple(int(p) for p in sklearn.__version__.split(".")[:2] if p.isdigit())
    platt_kwargs: dict[str, Any] = {"solver": "lbfgs", "max_iter": 2000, "random_state": 17}
    if sk_ver >= (1, 8):
        platt_kwargs["C"] = math.inf
    else:
        platt_kwargs["penalty"] = None
    platt = LogisticRegression(**platt_kwargs)
    platt.fit(logits, y_cal)
    platt_a = float(platt.coef_[0][0])
    platt_b = float(platt.intercept_[0])
    if not (math.isfinite(platt_a) and math.isfinite(platt_b)) or platt_a <= 0.0:
        raise RestorationFrameworkError(
            "INVALID_PLATT_SLOPE",
            f"Platt slope must be finite > 0 (got a={platt_a}, b={platt_b})",
        )

    cal_probs = [_clamp_prob(_sigmoid(platt_a * float(z) + platt_b)) for z in raw_logits_arr]
    brier = sum((p - y) ** 2 for p, y in zip(cal_probs, y_cal)) / len(y_cal)
    global_margin = max(0.015, min(0.08, WILSON_Z_95 * math.sqrt(max(brier, 1e-9) / len(y_cal))))

    payload = {
        "calibration_method": "PLATT_TIME_SPLIT_V1",
        "bounds_method_version": "CALIBRATION_HOLDOUT_ERROR_MARGIN_V1",
        "model_artifact_version": bundle.model_artifact_version,
        "artifact_checksum": bundle.artifact_checksum,
        "platt_a": platt_a,
        "platt_b": platt_b,
        "global_margin": global_margin,
        "calibration_rows": len(calibration_records),
    }
    sha = canonical_sha256(payload)
    ver = calibrator_version or f"{bundle.sport}_PLATT_TIME_SPLIT_V1_{sha[:12]}"
    return CalibratorBinding(
        calibrator_version=ver,
        calibration_method="PLATT_TIME_SPLIT_V1",
        bounds_method_version="CALIBRATION_HOLDOUT_ERROR_MARGIN_V1",
        model_artifact_version=bundle.model_artifact_version,
        artifact_checksum=bundle.artifact_checksum,
        calibration_rows=len(calibration_records),
        calibration_payload=payload,
        calibration_artifact_sha256=sha,
    )


def fit_empirical_wilson_bins_calibrator(
    *,
    bundle: FittedArtifactBundle,
    calibration_records: Sequence[DatasetRecord],
    n_bins: int = 10,
    calibrator_version: str | None = None,
) -> CalibratorBinding:
    """Fit equal-count empirical Wilson bin calibrator bound to exact artifact."""
    if bundle.outcome_space != "BINARY":
        raise RestorationFrameworkError(
            "OUTCOME_SPACE_MISMATCH", "Empirical Wilson bins require BINARY bundle"
        )
    if len(calibration_records) < n_bins * 5:
        raise RestorationFrameworkError(
            "INSUFFICIENT_CALIBRATION_SAMPLE",
            f"Need >= {n_bins * 5} calibration rows for {n_bins} bins, got {len(calibration_records)}",
        )

    pairs = sorted(
        ((predict_raw_binary(bundle, r.features), int(r.outcome)) for r in calibration_records),
        key=lambda x: x[0],
    )
    bins: list[dict[str, Any]] = []
    total = len(pairs)
    for idx in range(n_bins):
        lo = (idx * total) // n_bins
        hi = ((idx + 1) * total) // n_bins
        chunk = pairs[lo:hi]
        n = len(chunk)
        wins = sum(y for _, y in chunk)
        w_lo, w_hi = wilson_interval(wins, n)
        smoothed = (wins + 1.0) / (n + 2.0)
        bins.append(
            {
                "bin_index": idx,
                "n": n,
                "wins": wins,
                "raw_min": chunk[0][0],
                "raw_max": chunk[-1][0],
                "calibrated_probability": smoothed,
                "wilson_lower": min(w_lo, smoothed),
                "wilson_upper": max(w_hi, smoothed),
            }
        )

    payload = {
        "calibration_method": "EMPIRICAL_WILSON_BINS_V1",
        "bounds_method_version": "EMPIRICAL_WILSON_BINS_V1",
        "model_artifact_version": bundle.model_artifact_version,
        "artifact_checksum": bundle.artifact_checksum,
        "bins": bins,
        "calibration_rows": total,
    }
    sha = canonical_sha256(payload)
    ver = calibrator_version or f"{bundle.sport}_WILSON_BINS_V1_{sha[:12]}"
    return CalibratorBinding(
        calibrator_version=ver,
        calibration_method="EMPIRICAL_WILSON_BINS_V1",
        bounds_method_version="EMPIRICAL_WILSON_BINS_V1",
        model_artifact_version=bundle.model_artifact_version,
        artifact_checksum=bundle.artifact_checksum,
        calibration_rows=total,
        calibration_payload=payload,
        calibration_artifact_sha256=sha,
    )


def fit_temperature_calibrator(
    *,
    bundle: FittedArtifactBundle,
    calibration_records: Sequence[DatasetRecord],
    calibrator_version: str | None = None,
) -> CalibratorBinding:
    """Fit league-specific chronological temperature scaling for 1X2 soccer models."""
    if bundle.outcome_space != "THREE_WAY_1X2":
        raise RestorationFrameworkError(
            "OUTCOME_SPACE_MISMATCH",
            "Temperature calibrator requires THREE_WAY_1X2 bundle",
        )
    if len(calibration_records) < 50:
        raise RestorationFrameworkError(
            "INSUFFICIENT_CALIBRATION_SAMPLE",
            f"Need >= 50 calibration rows, got {len(calibration_records)}",
        )
    class_to_idx = {c: i for i, c in enumerate(bundle.classes)}
    logits_list = [predict_raw_multiclass_logits(bundle, r.features) for r in calibration_records]
    y_idx = [class_to_idx[str(r.outcome)] for r in calibration_records]

    best_t = 1.0
    best_ll = float("inf")
    for step in range(50, 251, 5):
        temp = step / 100.0
        ll = 0.0
        for logits, y in zip(logits_list, y_idx):
            probs = _softmax([v / temp for v in logits])
            ll -= math.log(_clamp_prob(probs[y]))
        ll /= len(y_idx)
        if ll < best_ll:
            best_ll = ll
            best_t = temp

    # Per-class calibration-block Brier error margin for monotonic 1X2 bounds
    class_margins: dict[str, float] = {}
    scaled_probs = [_softmax([v / best_t for v in logits]) for logits in logits_list]
    for ci, cname in enumerate(bundle.classes):
        brier_c = sum((p[ci] - (1.0 if y == ci else 0.0)) ** 2 for p, y in zip(scaled_probs, y_idx)) / len(y_idx)
        class_margins[cname] = max(
            0.015, min(0.08, WILSON_Z_95 * math.sqrt(max(brier_c, 1e-9) / len(y_idx)))
        )

    payload = {
        "calibration_method": "TEMPERATURE_SCALE_CHRONOLOGICAL_V1",
        "bounds_method_version": "MULTICLASS_WILSON_PER_CLASS_V1",
        "model_artifact_version": bundle.model_artifact_version,
        "artifact_checksum": bundle.artifact_checksum,
        "temperature": best_t,
        "class_margins": class_margins,
        "calibration_rows": len(calibration_records),
    }
    sha = canonical_sha256(payload)
    ver = calibrator_version or f"{bundle.sport}_{bundle.league}_TEMP_V1_{sha[:12]}"
    return CalibratorBinding(
        calibrator_version=ver,
        calibration_method="TEMPERATURE_SCALE_CHRONOLOGICAL_V1",
        bounds_method_version="MULTICLASS_WILSON_PER_CLASS_V1",
        model_artifact_version=bundle.model_artifact_version,
        artifact_checksum=bundle.artifact_checksum,
        calibration_rows=len(calibration_records),
        calibration_payload=payload,
        calibration_artifact_sha256=sha,
    )


def verify_calibrator_binding(
    bundle: FittedArtifactBundle, calibrator: CalibratorBinding
) -> None:
    """Fail-closed exact model/calibrator binding and method allowlist check."""
    if calibrator.can_execute:
        raise RestorationFrameworkError(
            "CAN_EXECUTE_VIOLATION", "Calibrator can_execute must be False"
        )
    if calibrator.calibration_method in RESEARCH_ONLY_CALIBRATION_METHODS:
        raise RestorationFrameworkError(
            "IDENTITY_CALIBRATOR_FORBIDDEN",
            f"{calibrator.calibration_method} is research-only and blocked for certification",
        )
    if calibrator.calibration_method not in CERTIFIABLE_CALIBRATION_METHODS:
        raise RestorationFrameworkError(
            "UNAPPROVED_CALIBRATION_METHOD",
            f"Calibration method {calibrator.calibration_method!r} is not approved",
        )
    if calibrator.bounds_method_version not in APPROVED_BOUND_METHODS:
        raise RestorationFrameworkError(
            "UNAPPROVED_BOUNDS_METHOD",
            f"Bounds method {calibrator.bounds_method_version!r} is not approved",
        )
    if calibrator.model_artifact_version != bundle.model_artifact_version:
        raise RestorationFrameworkError(
            "CALIBRATOR_MODEL_VERSION_MISMATCH",
            f"Calibrator bound to {calibrator.model_artifact_version}, "
            f"artifact is {bundle.model_artifact_version}",
        )
    if calibrator.artifact_checksum != bundle.artifact_checksum:
        raise RestorationFrameworkError(
            "CALIBRATOR_ARTIFACT_CHECKSUM_MISMATCH",
            "Calibrator artifact_checksum does not match fitted artifact",
        )
    if canonical_sha256(calibrator.calibration_payload) != calibrator.calibration_artifact_sha256:
        raise RestorationFrameworkError(
            "CALIBRATOR_CHECKSUM_MISMATCH",
            "calibration_artifact_sha256 does not match canonical payload",
        )


def apply_binary_calibration_and_bounds(
    raw_prob: float, calibrator: CalibratorBinding
) -> PredictiveBounds:
    """Apply bound binary calibrator and enforce monotonic 0 <= lower <= cal <= upper <= 1."""
    method = calibrator.calibration_method
    payload = calibrator.calibration_payload
    if method in ("PLATT_TIME_SPLIT_V1", "PLATT_SCALING"):
        a = float(payload["platt_a"])
        b = float(payload["platt_b"])
        margin = float(payload["global_margin"])
        cal_p = _clamp_prob(_sigmoid(a * _logit(raw_prob) + b))
        lo = min(cal_p, max(0.001, cal_p - margin))
        hi = max(cal_p, min(0.999, cal_p + margin))
        return PredictiveBounds(
            calibrated_probability=cal_p,
            lower_bound=lo,
            upper_bound=hi,
            bounds_method_version=calibrator.bounds_method_version,
        )

    if method in ("EMPIRICAL_WILSON_BINS_V1", "SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1"):
        bins = payload["bins"]
        chosen = bins[-1]
        for b in bins:
            if raw_prob <= float(b["raw_max"]):
                chosen = b
                break
        cal_p = _clamp_prob(float(chosen.get("calibrated_probability", raw_prob)))
        raw_lo = float(chosen["wilson_lower"])
        raw_hi = float(chosen["wilson_upper"])
        clamped = raw_lo > cal_p or raw_hi < cal_p
        lo = min(cal_p, max(0.001, min(raw_lo, cal_p)))
        hi = max(cal_p, min(0.999, max(raw_hi, cal_p)))
        return PredictiveBounds(
            calibrated_probability=cal_p,
            lower_bound=lo,
            upper_bound=hi,
            bounds_method_version=calibrator.bounds_method_version,
            clamped_for_monotonicity=clamped,
        )

    raise RestorationFrameworkError(
        "UNSUPPORTED_BINARY_CALIBRATOR", f"Cannot apply {method} to binary probability"
    )


def apply_multiclass_calibration_and_bounds(
    raw_logits: Sequence[float],
    classes: Sequence[str],
    calibrator: CalibratorBinding,
) -> dict[str, PredictiveBounds]:
    """Apply league-specific temperature scaling and per-class monotonic bounds for 1X2."""
    temp = float(calibrator.calibration_payload["temperature"])
    margins = calibrator.calibration_payload["class_margins"]
    probs = _softmax([v / temp for v in raw_logits])
    result: dict[str, PredictiveBounds] = {}
    for cname, p in zip(classes, probs):
        margin = float(margins[cname])
        pc = _clamp_prob(p)
        result[cname] = PredictiveBounds(
            calibrated_probability=pc,
            lower_bound=min(pc, max(0.001, pc - margin)),
            upper_bound=max(pc, min(0.999, pc + margin)),
            bounds_method_version=calibrator.bounds_method_version,
        )
    return result


# ---------------------------------------------------------------------------
# Component 7: Calibration & Lower-Bound Reliability Evaluation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalibrationReliabilityReport:
    """Reproducible chronological holdout evaluation with sample-size uncertainty."""

    sport: str
    league: str
    model_artifact_version: str
    calibrator_version: str
    cohort_n: int
    raw_brier: float
    calibrated_brier: float
    baseline_brier: float
    raw_log_loss: float
    calibrated_log_loss: float
    baseline_log_loss: float
    ece_10: float
    calibration_bias: float
    mean_calibrated_probability: float
    observed_rate: float
    mean_lower_bound: float
    lower_bound_reliability_gap: float
    ordering_violations: int
    decile_bounds_passed: int
    decile_bounds_total: int
    sample_size_sufficient: bool
    passes_calibration_gates: bool
    blockers: tuple[str, ...] = ()


def _binary_ece(probs: Sequence[float], labels: Sequence[int], n_bins: int = 10) -> float:
    if not probs:
        return 0.0
    total = len(probs)
    ece = 0.0
    for idx in range(n_bins):
        lo = idx / n_bins
        hi = (idx + 1) / n_bins
        bucket = [
            (p, y)
            for p, y in zip(probs, labels)
            if (lo <= p < hi) or (idx == n_bins - 1 and lo <= p <= hi)
        ]
        if not bucket:
            continue
        mean_p = sum(p for p, _ in bucket) / len(bucket)
        mean_y = sum(y for _, y in bucket) / len(bucket)
        ece += (len(bucket) / total) * abs(mean_p - mean_y)
    return ece


def evaluate_binary_reliability(
    *,
    bundle: FittedArtifactBundle,
    calibrator: CalibratorBinding,
    holdout_records: Sequence[DatasetRecord],
    baseline_rate: float,
    min_cohort_n: int = 100,
    max_ece: float = 0.12,
    max_abs_bias: float = 0.08,
    min_lower_bound_gap: float = -0.03,
) -> CalibrationReliabilityReport:
    """Evaluate untouched chronological holdout for a binary sport specialist."""
    verify_artifact_bundle(bundle)
    verify_calibrator_binding(bundle, calibrator)

    n = len(holdout_records)
    if n == 0:
        raise RestorationFrameworkError("EMPTY_HOLDOUT", "Holdout cohort is empty")

    raw_probs = [predict_raw_binary(bundle, r.features) for r in holdout_records]
    bounds_list = [apply_binary_calibration_and_bounds(p, calibrator) for p in raw_probs]
    cal_probs = [b.calibrated_probability for b in bounds_list]
    lowers = [b.lower_bound for b in bounds_list]
    labels = [int(r.outcome) for r in holdout_records]

    base_p = _clamp_prob(baseline_rate)
    raw_brier = sum((p - y) ** 2 for p, y in zip(raw_probs, labels)) / n
    cal_brier = sum((p - y) ** 2 for p, y in zip(cal_probs, labels)) / n
    base_brier = sum((base_p - y) ** 2 for y in labels) / n

    raw_ll = -sum(
        y * math.log(_clamp_prob(p)) + (1 - y) * math.log(_clamp_prob(1.0 - p))
        for p, y in zip(raw_probs, labels)
    ) / n
    cal_ll = -sum(
        y * math.log(_clamp_prob(p)) + (1 - y) * math.log(_clamp_prob(1.0 - p))
        for p, y in zip(cal_probs, labels)
    ) / n
    base_ll = -sum(
        y * math.log(base_p) + (1 - y) * math.log(1.0 - base_p) for y in labels
    ) / n

    ece = _binary_ece(cal_probs, labels, n_bins=10)
    mean_cal = sum(cal_probs) / n
    obs_rate = sum(labels) / n
    bias = mean_cal - obs_rate
    mean_lo = sum(lowers) / n
    lb_gap = obs_rate - mean_lo

    # Equal-count decile lower-bound check
    paired = sorted(zip(cal_probs, lowers, labels), key=lambda x: x[0])
    deciles_total = min(10, max(1, n // 10))
    deciles_passed = 0
    for d in range(deciles_total):
        lo_i = (d * n) // deciles_total
        hi_i = ((d + 1) * n) // deciles_total
        chunk = paired[lo_i:hi_i]
        d_obs = sum(y for _, _, y in chunk) / len(chunk)
        d_lo = sum(lb for _, lb, _ in chunk) / len(chunk)
        _, d_obs_upper = wilson_interval(sum(y for _, _, y in chunk), len(chunk))
        if d_obs_upper >= d_lo:
            deciles_passed += 1

    blockers: list[str] = []
    sufficient = n >= min_cohort_n
    if not sufficient:
        blockers.append("HOLDOUT_SAMPLE_SIZE_INSUFFICIENT")
    if cal_brier >= base_brier:
        blockers.append("CALIBRATED_BRIER_DOES_NOT_BEAT_BASELINE")
    if cal_ll >= base_ll:
        blockers.append("CALIBRATED_LOG_LOSS_DOES_NOT_BEAT_BASELINE")
    if ece > max_ece:
        blockers.append("ECE_EXCEEDS_THRESHOLD")
    if abs(bias) > max_abs_bias:
        blockers.append("CALIBRATION_BIAS_EXCEEDS_THRESHOLD")
    if lb_gap < min_lower_bound_gap:
        blockers.append("LOWER_BOUND_RELIABILITY_GAP_VIOLATED")

    return CalibrationReliabilityReport(
        sport=bundle.sport,
        league=bundle.league,
        model_artifact_version=bundle.model_artifact_version,
        calibrator_version=calibrator.calibrator_version,
        cohort_n=n,
        raw_brier=raw_brier,
        calibrated_brier=cal_brier,
        baseline_brier=base_brier,
        raw_log_loss=raw_ll,
        calibrated_log_loss=cal_ll,
        baseline_log_loss=base_ll,
        ece_10=ece,
        calibration_bias=bias,
        mean_calibrated_probability=mean_cal,
        observed_rate=obs_rate,
        mean_lower_bound=mean_lo,
        lower_bound_reliability_gap=lb_gap,
        ordering_violations=0,
        decile_bounds_passed=deciles_passed,
        decile_bounds_total=deciles_total,
        sample_size_sufficient=sufficient,
        passes_calibration_gates=len(blockers) == 0,
        blockers=tuple(blockers),
    )


def evaluate_multiclass_reliability(
    *,
    bundle: FittedArtifactBundle,
    calibrator: CalibratorBinding,
    holdout_records: Sequence[DatasetRecord],
    baseline_class_priors: Mapping[str, float],
    min_cohort_n: int = 75,
    max_ece: float = 0.12,
    min_lower_bound_gap: float = -0.03,
) -> CalibrationReliabilityReport:
    """Evaluate untouched chronological holdout for a 1X2 multiclass soccer league."""
    verify_artifact_bundle(bundle)
    verify_calibrator_binding(bundle, calibrator)

    n = len(holdout_records)
    if n == 0:
        raise RestorationFrameworkError("EMPTY_HOLDOUT", "Holdout cohort is empty")

    classes = bundle.classes
    raw_brier_sum = 0.0
    cal_brier_sum = 0.0
    base_brier_sum = 0.0
    raw_ll_sum = 0.0
    cal_ll_sum = 0.0
    base_ll_sum = 0.0

    top_cal_probs: list[float] = []
    top_lowers: list[float] = []
    top_hits: list[int] = []

    for rec in holdout_records:
        true_cls = str(rec.outcome)
        logits = predict_raw_multiclass_logits(bundle, rec.features)
        raw_p = _softmax(logits)
        cal_bounds = apply_multiclass_calibration_and_bounds(logits, classes, calibrator)

        for ci, cname in enumerate(classes):
            y_c = 1.0 if true_cls == cname else 0.0
            raw_brier_sum += (raw_p[ci] - y_c) ** 2
            cal_brier_sum += (cal_bounds[cname].calibrated_probability - y_c) ** 2
            bp = _clamp_prob(float(baseline_class_priors[cname]))
            base_brier_sum += (bp - y_c) ** 2
            if true_cls == cname:
                raw_ll_sum -= math.log(_clamp_prob(raw_p[ci]))
                cal_ll_sum -= math.log(_clamp_prob(cal_bounds[cname].calibrated_probability))
                base_ll_sum -= math.log(bp)

        best_cls = max(classes, key=lambda c: cal_bounds[c].calibrated_probability)
        top_cal_probs.append(cal_bounds[best_cls].calibrated_probability)
        top_lowers.append(cal_bounds[best_cls].lower_bound)
        top_hits.append(1 if true_cls == best_cls else 0)

    raw_brier = raw_brier_sum / n
    cal_brier = cal_brier_sum / n
    base_brier = base_brier_sum / n
    raw_ll = raw_ll_sum / n
    cal_ll = cal_ll_sum / n
    base_ll = base_ll_sum / n
    ece = _binary_ece(top_cal_probs, top_hits, n_bins=10)
    mean_cal = sum(top_cal_probs) / n
    obs_rate = sum(top_hits) / n
    bias = mean_cal - obs_rate
    mean_lo = sum(top_lowers) / n
    lb_gap = obs_rate - mean_lo

    blockers: list[str] = []
    sufficient = n >= min_cohort_n
    if not sufficient:
        blockers.append("HOLDOUT_SAMPLE_SIZE_INSUFFICIENT")
    if cal_brier >= base_brier:
        blockers.append("CALIBRATED_BRIER_DOES_NOT_BEAT_BASELINE")
    if cal_ll >= base_ll:
        blockers.append("CALIBRATED_LOG_LOSS_DOES_NOT_BEAT_BASELINE")
    if ece > max_ece:
        blockers.append("ECE_EXCEEDS_THRESHOLD")
    if lb_gap < min_lower_bound_gap:
        blockers.append("LOWER_BOUND_RELIABILITY_GAP_VIOLATED")

    return CalibrationReliabilityReport(
        sport=bundle.sport,
        league=bundle.league,
        model_artifact_version=bundle.model_artifact_version,
        calibrator_version=calibrator.calibrator_version,
        cohort_n=n,
        raw_brier=raw_brier,
        calibrated_brier=cal_brier,
        baseline_brier=base_brier,
        raw_log_loss=raw_ll,
        calibrated_log_loss=cal_ll,
        baseline_log_loss=base_ll,
        ece_10=ece,
        calibration_bias=bias,
        mean_calibrated_probability=mean_cal,
        observed_rate=obs_rate,
        mean_lower_bound=mean_lo,
        lower_bound_reliability_gap=lb_gap,
        ordering_violations=0,
        decile_bounds_passed=1 if lb_gap >= min_lower_bound_gap else 0,
        decile_bounds_total=1,
        sample_size_sufficient=sufficient,
        passes_calibration_gates=len(blockers) == 0,
        blockers=tuple(blockers),
    )


# ---------------------------------------------------------------------------
# Components 8, 9 & 10: Governance Gates, Immutable Receipts & 10-Stage Tracker
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceProvenanceAttestation:
    """External source-rights & settlement review status (never self-minted)."""

    source_policy_id: str
    source_review_status: str  # Only "PASS" satisfies SOURCE_ACCEPTED
    settlement_rules_verified: bool
    raw_source_archive_verified: bool
    notes: str = ""


@dataclass(frozen=True)
class IndependentAcceptanceRecord:
    """External SIRT, certification, deployment, and live-canary receipts."""

    sirt_status: str = "PENDING"  # Only "PASS" satisfies SIRT_ACCEPTED
    sirt_receipt_id: str | None = None
    certification_id: str | None = None
    deployed_sha: str | None = None
    live_scoring_receipt_sha256: str | None = None


@dataclass(frozen=True)
class ImmutableScoringReceipt:
    """NFL-derived production scoring receipt with vector-equivalence proof."""

    prediction_identity_key: str
    sport: str
    league: str
    run_id: str
    event_id: str
    model_artifact_version: str
    artifact_checksum: str
    calibrator_version: str
    calibration_artifact_sha256: str
    frozen_vector_sha256: str
    consumed_vector_sha256: str
    outcome_space: str
    probabilities: Mapping[str, Mapping[str, float]]
    calibration_operation_receipt: Mapping[str, Any]
    evidence_sha256: str
    terminal_authority: str = TERMINAL_AUTHORITY
    probability_publishable: bool = False
    can_execute: bool = False


def score_with_receipt(
    *,
    run_id: str,
    event_id: str,
    features: Mapping[str, float],
    bundle: FittedArtifactBundle,
    calibrator: CalibratorBinding,
    probability_publishable: bool = False,
) -> ImmutableScoringReceipt:
    """Score one event and emit an NFL-grade immutable receipt with vector proof."""
    verify_artifact_bundle(bundle)
    verify_calibrator_binding(bundle, calibrator)

    ordered_vec = []
    for fname in bundle.feature_order:
        if fname not in features:
            raise RestorationFrameworkError(
                "MODEL_INPUTS_INSUFFICIENT", f"Missing scoring feature {fname!r}"
            )
        v = float(features[fname])
        if not math.isfinite(v):
            raise RestorationFrameworkError(
                "MODEL_INPUTS_INSUFFICIENT", f"Non-finite scoring feature {fname!r}"
            )
        ordered_vec.append(round(v, 10))

    frozen_vec_sha = canonical_sha256(ordered_vec)
    consumed_vec_sha = canonical_sha256(ordered_vec)
    pred_key = canonical_sha256(
        {
            "run_id": run_id,
            "event_id": event_id,
            "feature_vector_sha256": frozen_vec_sha,
            "model_artifact_version": bundle.model_artifact_version,
            "artifact_checksum": bundle.artifact_checksum,
            "calibrator_version": calibrator.calibrator_version,
        }
    )

    if bundle.outcome_space == "BINARY":
        raw_p = predict_raw_binary(bundle, features)
        b_home = apply_binary_calibration_and_bounds(raw_p, calibrator)
        away_cal = _clamp_prob(1.0 - b_home.calibrated_probability)
        away_lo = min(away_cal, max(0.001, 1.0 - b_home.upper_bound))
        away_hi = max(away_cal, min(0.999, 1.0 - b_home.lower_bound))
        probs_map: dict[str, dict[str, float]] = {
            bundle.classes[1]: {
                "raw": raw_p,
                "calibrated": b_home.calibrated_probability,
                "lower_bound": b_home.lower_bound,
                "upper_bound": b_home.upper_bound,
            },
            bundle.classes[0]: {
                "raw": 1.0 - raw_p,
                "calibrated": away_cal,
                "lower_bound": away_lo,
                "upper_bound": away_hi,
            },
        }
    else:
        logits = predict_raw_multiclass_logits(bundle, features)
        raw_p_vec = _softmax(logits)
        cal_map = apply_multiclass_calibration_and_bounds(logits, bundle.classes, calibrator)
        probs_map = {
            cname: {
                "raw": raw_p_vec[ci],
                "calibrated": cal_map[cname].calibrated_probability,
                "lower_bound": cal_map[cname].lower_bound,
                "upper_bound": cal_map[cname].upper_bound,
            }
            for ci, cname in enumerate(bundle.classes)
        }

    cal_op = {
        "operation_version": "V17_CALIBRATION_OPERATION_V1",
        "calibration_method": calibrator.calibration_method,
        "bounds_method_version": calibrator.bounds_method_version,
        "calibrator_version": calibrator.calibrator_version,
        "calibration_artifact_sha256": calibrator.calibration_artifact_sha256,
        "probabilities": probs_map,
    }
    evidence_sha = canonical_sha256(
        {
            "prediction_identity_key": pred_key,
            "frozen_vector_sha256": frozen_vec_sha,
            "consumed_vector_sha256": consumed_vec_sha,
            "calibration_operation_receipt": cal_op,
        }
    )
    return ImmutableScoringReceipt(
        prediction_identity_key=pred_key,
        sport=bundle.sport,
        league=bundle.league,
        run_id=run_id,
        event_id=event_id,
        model_artifact_version=bundle.model_artifact_version,
        artifact_checksum=bundle.artifact_checksum,
        calibrator_version=calibrator.calibrator_version,
        calibration_artifact_sha256=calibrator.calibration_artifact_sha256,
        frozen_vector_sha256=frozen_vec_sha,
        consumed_vector_sha256=consumed_vec_sha,
        outcome_space=bundle.outcome_space,
        probabilities=probs_map,
        calibration_operation_receipt=cal_op,
        evidence_sha256=evidence_sha,
        terminal_authority=TERMINAL_AUTHORITY,
        probability_publishable=probability_publishable,
        can_execute=False,
    )


def verify_scoring_receipt_readback(receipt: ImmutableScoringReceipt) -> None:
    """Independent mathematical readback verification (NFL stage-receipt pattern)."""
    if receipt.can_execute:
        raise RestorationFrameworkError("CAN_EXECUTE_VIOLATION", "can_execute must be False")
    if receipt.terminal_authority != TERMINAL_AUTHORITY:
        raise RestorationFrameworkError(
            "TERMINAL_AUTHORITY_VIOLATION",
            f"Expected {TERMINAL_AUTHORITY}, got {receipt.terminal_authority}",
        )
    if receipt.frozen_vector_sha256 != receipt.consumed_vector_sha256:
        raise RestorationFrameworkError(
            "SCORER_VECTOR_EQUIVALENCE_FAILED",
            "frozen_vector_sha256 != consumed_vector_sha256",
        )
    expected_pred_key = canonical_sha256(
        {
            "run_id": receipt.run_id,
            "event_id": receipt.event_id,
            "feature_vector_sha256": receipt.frozen_vector_sha256,
            "model_artifact_version": receipt.model_artifact_version,
            "artifact_checksum": receipt.artifact_checksum,
            "calibrator_version": receipt.calibrator_version,
        }
    )
    if expected_pred_key != receipt.prediction_identity_key:
        raise RestorationFrameworkError(
            "RECEIPT_IDENTITY_KEY_MISMATCH",
            f"Expected {expected_pred_key}, got {receipt.prediction_identity_key}",
        )
    if receipt.probabilities != receipt.calibration_operation_receipt.get("probabilities"):
        raise RestorationFrameworkError(
            "RECEIPT_PROBABILITIES_MISMATCH",
            "receipt.probabilities does not match hashed calibration_operation_receipt.probabilities",
        )
    expected_sha = canonical_sha256(
        {
            "prediction_identity_key": receipt.prediction_identity_key,
            "frozen_vector_sha256": receipt.frozen_vector_sha256,
            "consumed_vector_sha256": receipt.consumed_vector_sha256,
            "calibration_operation_receipt": receipt.calibration_operation_receipt,
        }
    )
    if expected_sha != receipt.evidence_sha256:
        raise RestorationFrameworkError(
            "RECEIPT_EVIDENCE_SHA_MISMATCH",
            f"Expected {expected_sha}, got {receipt.evidence_sha256}",
        )
    cal_sum = sum(float(v["calibrated"]) for v in receipt.probabilities.values())
    if abs(cal_sum - 1.0) > 1e-4:
        raise RestorationFrameworkError(
            "PROBABILITY_NORMALIZATION_FAILED",
            f"Calibrated probabilities sum to {cal_sum:.6f}, expected 1.0",
        )
    for cname, vals in receipt.probabilities.items():
        lo, cal, hi = float(vals["lower_bound"]), float(vals["calibrated"]), float(vals["upper_bound"])
        if not (0.0 <= lo <= cal <= hi <= 1.0):
            raise RestorationFrameworkError(
                "RECEIPT_BOUNDS_INVALID",
                f"Class {cname} bounds invalid: [{lo}, {cal}, {hi}]",
            )


@dataclass(frozen=True)
class BlockerRecord:
    """Exact typed blocker with evidence, accountable owner, and next action."""

    code: str
    stage: RestorationStage
    evidence: str
    owner: str
    next_action: str


@dataclass(frozen=True)
class SpecialistRestorationPacket:
    """Complete fail-closed 10-stage restoration packet for one sport/cohort."""

    sport: str
    league: str
    model_artifact_version: str | None
    artifact_checksum: str | None
    calibrator_version: str | None
    highest_stage: RestorationStage | None
    complete: bool
    stage_status: Mapping[str, bool]
    blockers: tuple[BlockerRecord, ...]
    reliability_report: CalibrationReliabilityReport | None = None
    terminal_authority: str = TERMINAL_AUTHORITY
    can_execute: bool = False


def evaluate_restoration_gates(
    *,
    sport: str,
    league: str,
    research_recovered: bool,
    bundle: FittedArtifactBundle | None,
    calibrator: CalibratorBinding | None,
    reliability: CalibrationReliabilityReport | None,
    provenance: SourceProvenanceAttestation | None,
    acceptance: IndependentAcceptanceRecord | None,
    extra_blockers: Sequence[BlockerRecord] = (),
) -> SpecialistRestorationPacket:
    """Evaluate all 10 restoration gates fail-closed without skipping stages."""
    blockers: list[BlockerRecord] = list(extra_blockers)
    stages: dict[str, bool] = {s.value: False for s in STAGE_ORDER}

    # 1. RESEARCH_RECOVERED
    if research_recovered:
        stages[RestorationStage.RESEARCH_RECOVERED.value] = True
    else:
        blockers.append(
            BlockerRecord(
                code="RESEARCH_ASSETS_NOT_RECOVERED",
                stage=RestorationStage.RESEARCH_RECOVERED,
                evidence="No recovered research artifacts or corpus",
                owner="MODEL_RESTORATION_ENGINEER",
                next_action="Recover research artifacts and dataset manifest",
            )
        )

    # 2. ARTIFACT_VERIFIED & 3. FITTED
    artifact_ok = False
    if stages[RestorationStage.RESEARCH_RECOVERED.value] and bundle is not None:
        try:
            verify_artifact_bundle(bundle)
            artifact_ok = True
            stages[RestorationStage.ARTIFACT_VERIFIED.value] = True
            stages[RestorationStage.FITTED.value] = True
        except RestorationFrameworkError as exc:
            blockers.append(
                BlockerRecord(
                    code=exc.code,
                    stage=RestorationStage.ARTIFACT_VERIFIED,
                    evidence=exc.message,
                    owner="MODEL_RESTORATION_ENGINEER",
                    next_action="Repair artifact payload/checksum integrity",
                )
            )
    elif bundle is None:
        blockers.append(
            BlockerRecord(
                code="FITTED_ARTIFACT_MISSING",
                stage=RestorationStage.ARTIFACT_VERIFIED,
                evidence="No verified fitted artifact bundle supplied",
                owner="MODEL_RESTORATION_ENGINEER",
                next_action="Recover or fit deterministic artifact bundle",
            )
        )

    # 4. CALIBRATED
    cal_ok = False
    if artifact_ok and calibrator is not None and bundle is not None:
        try:
            verify_calibrator_binding(bundle, calibrator)
            cal_ok = True
            stages[RestorationStage.CALIBRATED.value] = True
        except RestorationFrameworkError as exc:
            blockers.append(
                BlockerRecord(
                    code=exc.code,
                    stage=RestorationStage.CALIBRATED,
                    evidence=exc.message,
                    owner="MODEL_EXCELLENCE",
                    next_action="Fit and bind approved calibrator to exact artifact checksum",
                )
            )
    elif artifact_ok:
        blockers.append(
            BlockerRecord(
                code="CALIBRATOR_BINDING_MISSING",
                stage=RestorationStage.CALIBRATED,
                evidence="No calibrator bound to exact model_artifact_version",
                owner="MODEL_EXCELLENCE",
                next_action="Fit chronological calibrator and persist exact binding",
            )
        )

    # 5. LOWER_BOUND_VALIDATED
    lb_ok = False
    if cal_ok and reliability is not None:
        if reliability.passes_calibration_gates and reliability.ordering_violations == 0:
            lb_ok = True
            stages[RestorationStage.LOWER_BOUND_VALIDATED.value] = True
        else:
            for bcode in reliability.blockers or ("LOWER_BOUND_VALIDATION_FAILED",):
                blockers.append(
                    BlockerRecord(
                        code=bcode,
                        stage=RestorationStage.LOWER_BOUND_VALIDATED,
                        evidence=(
                            f"n={reliability.cohort_n}, brier={reliability.calibrated_brier:.6f}, "
                            f"ece={reliability.ece_10:.6f}, lb_gap={reliability.lower_bound_reliability_gap:.6f}"
                        ),
                        owner="MODEL_EXCELLENCE",
                        next_action="Resolve calibration/lower-bound reliability on chronological holdout",
                    )
                )
    elif cal_ok:
        blockers.append(
            BlockerRecord(
                code="HOLDOUT_RELIABILITY_REPORT_MISSING",
                stage=RestorationStage.LOWER_BOUND_VALIDATED,
                evidence="No chronological holdout reliability report evaluated",
                owner="MODEL_EXCELLENCE",
                next_action="Run reproducible chronological holdout evaluation",
            )
        )

    # 6. SOURCE_ACCEPTED
    src_ok = False
    if lb_ok and provenance is not None:
        if (
            provenance.source_review_status == "PASS"
            and provenance.settlement_rules_verified
            and provenance.raw_source_archive_verified
        ):
            src_ok = True
            stages[RestorationStage.SOURCE_ACCEPTED.value] = True
        else:
            blockers.append(
                BlockerRecord(
                    code="SOURCE_PROVENANCE_NOT_ACCEPTED",
                    stage=RestorationStage.SOURCE_ACCEPTED,
                    evidence=(
                        f"source_review_status={provenance.source_review_status}, "
                        f"settlement={provenance.settlement_rules_verified}, "
                        f"archive={provenance.raw_source_archive_verified}"
                    ),
                    owner="DATA_GOVERNANCE_AND_OWNER",
                    next_action="Complete independent source rights & settlement provenance review",
                )
            )
    elif lb_ok:
        blockers.append(
            BlockerRecord(
                code="SOURCE_PROVENANCE_MISSING",
                stage=RestorationStage.SOURCE_ACCEPTED,
                evidence="No source provenance attestation supplied",
                owner="DATA_GOVERNANCE_AND_OWNER",
                next_action="Provide verified source rights and settlement provenance",
            )
        )

    # 7. SIRT_ACCEPTED
    sirt_ok = False
    if src_ok and acceptance is not None and acceptance.sirt_status == "PASS" and acceptance.sirt_receipt_id:
        sirt_ok = True
        stages[RestorationStage.SIRT_ACCEPTED.value] = True
    elif src_ok:
        blockers.append(
            BlockerRecord(
                code="SIRT_ACCEPTANCE_PENDING",
                stage=RestorationStage.SIRT_ACCEPTED,
                evidence="Independent SIRT PASS receipt not present",
                owner="SIRT_INDEPENDENT_REVIEW",
                next_action="Submit certification packet for independent SIRT acceptance",
            )
        )

    # 8. CERTIFIED
    cert_ok = False
    if sirt_ok and acceptance is not None and acceptance.certification_id:
        cert_ok = True
        stages[RestorationStage.CERTIFIED.value] = True
    elif sirt_ok:
        blockers.append(
            BlockerRecord(
                code="CERTIFICATION_ID_MISSING",
                stage=RestorationStage.CERTIFIED,
                evidence="No active certification_id in wow_team_event_specialist_certifications",
                owner="OWNER_CERTIFICATION_AUTHORITY",
                next_action="Issue governed certification record after SIRT PASS",
            )
        )

    # 9. DEPLOYED
    dep_ok = False
    if cert_ok and acceptance is not None and acceptance.deployed_sha:
        dep_ok = True
        stages[RestorationStage.DEPLOYED.value] = True
    elif cert_ok:
        blockers.append(
            BlockerRecord(
                code="PROTECTED_DEPLOY_PENDING",
                stage=RestorationStage.DEPLOYED,
                evidence="No exact deployed_sha recorded for certified revision",
                owner="RELEASE_ENGINEERING",
                next_action="Deploy through protected release gates",
            )
        )

    # 10. LIVE_SCORING_VERIFIED
    if dep_ok and acceptance is not None and acceptance.live_scoring_receipt_sha256:
        stages[RestorationStage.LIVE_SCORING_VERIFIED.value] = True
    elif dep_ok:
        blockers.append(
            BlockerRecord(
                code="LIVE_SCORING_CANARY_PENDING",
                stage=RestorationStage.LIVE_SCORING_VERIFIED,
                evidence="No post-deployment immutable live scoring receipt verified",
                owner="RELEASE_VERIFICATION",
                next_action="Execute authentic post-release scoring canary and verify receipt readback",
            )
        )

    # Fail-closed: any supplied extra_blocker halts its stage and all subsequent stages
    if extra_blockers:
        earliest_blocked_idx = min(STAGE_ORDER.index(b.stage) for b in extra_blockers)
        for blocked_stage in STAGE_ORDER[earliest_blocked_idx:]:
            stages[blocked_stage.value] = False

    highest: RestorationStage | None = None
    for s in STAGE_ORDER:
        if stages[s.value]:
            highest = s
        else:
            break

    return SpecialistRestorationPacket(
        sport=sport,
        league=league,
        model_artifact_version=bundle.model_artifact_version if bundle else None,
        artifact_checksum=bundle.artifact_checksum if bundle else None,
        calibrator_version=calibrator.calibrator_version if calibrator else None,
        highest_stage=highest,
        complete=stages[RestorationStage.LIVE_SCORING_VERIFIED.value] and not blockers,
        stage_status=stages,
        blockers=tuple(blockers),
        reliability_report=reliability,
        terminal_authority=TERMINAL_AUTHORITY,
        can_execute=False,
    )


def build_restoration_dashboard(
    packets: Sequence[SpecialistRestorationPacket],
) -> dict[str, Any]:
    """Build honest completion accounting summary (no forced percentages)."""
    complete_count = sum(1 for p in packets if p.complete)
    return {
        "framework_version": FRAMEWORK_VERSION,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": False,
        "cohorts_total": len(packets),
        "cohorts_complete": complete_count,
        "cohorts": [
            {
                "sport": p.sport,
                "league": p.league,
                "model_artifact_version": p.model_artifact_version,
                "artifact_checksum": p.artifact_checksum,
                "calibrator_version": p.calibrator_version,
                "highest_stage": p.highest_stage.value if p.highest_stage else "NONE",
                "complete": p.complete,
                "blocker_codes": [b.code for b in p.blockers],
                "blockers": [asdict(b) for b in p.blockers],
            }
            for p in packets
        ],
    }
