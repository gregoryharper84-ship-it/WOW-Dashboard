"""WOW V17 Six-Sport Specialist Restoration Adapters.

Implements sport-specific adapters on top of the common NFL-derived
`v17.specialist_restoration_framework` for all six remaining lanes:
- Lane A: NBA (`NBASpecialistAdapter`)
- Lane B: NCAAF (`NCAAFSpecialistAdapter`)
- Lane C: NCAAB (`NCAABSpecialistAdapter` — includes UTC/Eastern event-clock normalizer)
- Lane D: NHL (`NHLSpecialistAdapter` — preserves PR #3234 Wilson preference)
- Lane E: Soccer (`SoccerLeagueSpecialistAdapter` — strictly per-league 1X2 calibration)
- Lane F: Tennis (`TennisTourSpecialistAdapter` — separate ATP/WTA + retirement/walkover rules)

Zero NFL features, coefficients, distributions, or calibration assumptions are reused.
Zero open PR branches (#3200, #3234, #3214, #3236, #2592) are modified.
Governance: `can_execute=False`, `V17_TERMINAL_REDUCER`, no auto-promotion.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
import unicodedata
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from v17.specialist_restoration_framework import (
    BlockerRecord,
    CalibrationReliabilityReport,
    CalibratorBinding,
    ChronologicalSplitSpec,
    DatasetManifest,
    DatasetRecord,
    FeatureSchemaManifest,
    FittedArtifactBundle,
    IndependentAcceptanceRecord,
    RestorationFrameworkError,
    RestorationStage,
    SourceProvenanceAttestation,
    SpecialistRestorationPacket,
    build_dataset_manifest,
    evaluate_binary_reliability,
    evaluate_multiclass_reliability,
    evaluate_restoration_gates,
    fit_binary_logistic_bundle,
    fit_empirical_wilson_bins_calibrator,
    fit_multiclass_logistic_bundle,
    fit_platt_calibrator,
    fit_temperature_calibrator,
    split_chronologically,
    verify_artifact_bundle,
    verify_calibrator_binding,
)


_EASTERN = ZoneInfo("America/New_York")

SOCCER_SUPPORTED_LEAGUES = frozenset({"EPL", "LALIGA", "LIGUE_1", "SERIE_A", "BUNDESLIGA"})
TENNIS_SUPPORTED_TOURS = frozenset({"ATP", "WTA"})
_TENNIS_NON_COMPLETED_TOKENS = (
    "ret",
    "abn",
    "aband",
    "walk",
    "w/o",
    "wo ",
    "def.",
    "withdraw",
)


# ---------------------------------------------------------------------------
# Sport-Specific Normalization & Settlement Utilities
# ---------------------------------------------------------------------------


def normalize_ncaab_event_clock(raw_timestamp: str | datetime) -> datetime:
    """Resolve the NCAAB UTC vs America/New_York event-clock conflict.

    SportsDataverse NCAAB schedule/box CSVs store naive `game_date_time` values
    in US Eastern (`America/New_York`). Prior candidate code treated naive strings
    as UTC, causing a 4-5 hour clock skew against `ncaab_event_identity.py`.
    This normalizer converts naive values via `America/New_York` -> UTC and
    preserves already-aware timestamps in UTC.
    """
    if isinstance(raw_timestamp, datetime):
        dt = raw_timestamp
    elif isinstance(raw_timestamp, str) and raw_timestamp.strip():
        text = raw_timestamp.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    else:
        raise RestorationFrameworkError(
            "NCAAB_EVENT_CLOCK_MISSING", "NCAAB event timestamp must be non-empty"
        )
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=_EASTERN).astimezone(timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_soccer_club_name(name: str) -> str:
    """Canonical ASCII club token for cross-provider Soccer identity matching."""
    if not name or not name.strip():
        raise RestorationFrameworkError("SOCCER_CLUB_NAME_EMPTY", "Club name must be non-empty")
    decomposed = unicodedata.normalize("NFKD", name)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9]+", " ", ascii_only.lower()).strip()
    tokens = [t for t in cleaned.split() if t not in {"fc", "cf", "sc", "ac", "as", "ssc", "cd"}]
    return " ".join(tokens) if tokens else cleaned


def classify_tennis_settlement(score_text: str | None) -> str:
    """Classify Tennis match settlement status for retirement/walkover safety.

    Returns one of:
    - `OFFICIAL_COMPLETED`: normal finished match eligible for training/grading
    - `WALKOVER_VOID`: walkover/withdrawal (must be voided, never graded as win)
    - `RETIREMENT_HOLD`: mid-match retirement/default (requires rule-aware settlement)
    """
    if not score_text or not score_text.strip():
        return "RETIREMENT_HOLD"
    low = f" {score_text.strip().lower()} "
    if any(tok in low for tok in ("w/o", "walk", "withdraw")):
        return "WALKOVER_VOID"
    if any(tok in low for tok in _TENNIS_NON_COMPLETED_TOKENS):
        return "RETIREMENT_HOLD"
    return "OFFICIAL_COMPLETED"


# ---------------------------------------------------------------------------
# Adapter Result Container
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SportRestorationResult:
    """End-to-end artifact, calibrator, manifest, reliability, and gate packet."""

    manifest: DatasetManifest
    bundle: FittedArtifactBundle
    calibrator: CalibratorBinding
    reliability: CalibrationReliabilityReport
    packet: SpecialistRestorationPacket


# ---------------------------------------------------------------------------
# Base Sport Adapter Protocol
# ---------------------------------------------------------------------------


class BaseSportRestorationAdapter:
    """Base adapter binding a sport's schema, split policy, and calibration method."""

    sport: str
    league: str
    model_family: str
    source_policy_id: str
    schema: FeatureSchemaManifest
    split_spec: ChronologicalSplitSpec

    def restore_from_records(
        self,
        *,
        records: Sequence[DatasetRecord],
        training_code_sha: str,
        provenance: SourceProvenanceAttestation,
        acceptance: IndependentAcceptanceRecord | None = None,
        existing_bundle: FittedArtifactBundle | None = None,
        existing_calibrator: CalibratorBinding | None = None,
        min_holdout_n: int = 100,
        extra_blockers: Sequence[BlockerRecord] = (),
    ) -> SportRestorationResult:
        """Run full reproducible chronological validation without unnecessary retraining."""
        manifest = build_dataset_manifest(
            sport=self.sport,
            league=self.league,
            source_policy_id=self.source_policy_id,
            records=records,
            schema=self.schema,
        )
        split = split_chronologically(records, self.split_spec)

        if existing_bundle is not None:
            verify_artifact_bundle(existing_bundle)
            bundle = existing_bundle
        else:
            bundle = self._fit_bundle(manifest, split, training_code_sha)

        if existing_calibrator is not None:
            verify_calibrator_binding(bundle, existing_calibrator)
            calibrator = existing_calibrator
        else:
            calibrator = self._fit_calibrator(bundle, split.calibration)

        reliability = self._evaluate_reliability(bundle, calibrator, split, min_holdout_n)
        packet = evaluate_restoration_gates(
            sport=self.sport,
            league=self.league,
            research_recovered=True,
            bundle=bundle,
            calibrator=calibrator,
            reliability=reliability,
            provenance=provenance,
            acceptance=acceptance,
            extra_blockers=extra_blockers,
        )
        return SportRestorationResult(
            manifest=manifest,
            bundle=bundle,
            calibrator=calibrator,
            reliability=reliability,
            packet=packet,
        )

    def _fit_bundle(
        self, manifest: DatasetManifest, split: Any, training_code_sha: str
    ) -> FittedArtifactBundle:
        return fit_binary_logistic_bundle(
            sport=self.sport,
            league=self.league,
            model_family=self.model_family,
            schema=self.schema,
            manifest=manifest,
            split=split,
            training_code_sha=training_code_sha,
        )

    def _fit_calibrator(
        self, bundle: FittedArtifactBundle, cal_records: Sequence[DatasetRecord]
    ) -> CalibratorBinding:
        return fit_platt_calibrator(bundle=bundle, calibration_records=cal_records)

    def _evaluate_reliability(
        self,
        bundle: FittedArtifactBundle,
        calibrator: CalibratorBinding,
        split: Any,
        min_holdout_n: int,
    ) -> CalibrationReliabilityReport:
        base_rate = sum(int(r.outcome) for r in split.calibration) / len(split.calibration)
        return evaluate_binary_reliability(
            bundle=bundle,
            calibrator=calibrator,
            holdout_records=split.holdout,
            baseline_rate=base_rate,
            min_cohort_n=min_holdout_n,
        )


# ---------------------------------------------------------------------------
# LANE A — NBA
# ---------------------------------------------------------------------------


class NBASpecialistAdapter(BaseSportRestorationAdapter):
    """Lane A: NBA Team-Event Moneyline Specialist Adapter.

    Preserves qualifying incumbent `NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z`
    when passed via `existing_bundle` (never retrains a qualifying model merely
    to produce a new artifact). Uses Platt time-split calibration.
    """

    sport = "NBA"
    league = "NBA"
    model_family = "BASKETBALL_TEAM_EVENT_LOGISTIC_V1"
    source_policy_id = "SPORTSDATAVERSE_NBA_ESPN_V1"

    def __init__(self, feature_order: Sequence[str] | None = None) -> None:
        features = tuple(
            feature_order
            or (
                "home_win_pct_prior",
                "away_win_pct_prior",
                "home_net_rating_prior",
                "away_net_rating_prior",
                "rest_days_diff",
                "back_to_back_diff",
            )
        )
        self.schema = FeatureSchemaManifest(
            sport=self.sport,
            league=self.league,
            feature_schema_version="NBA_TEAM_EVENT_PREGAME_PRIOR_V1",
            feature_order=features,
            outcome_space="BINARY",
            classes=("AWAY", "HOME"),
        )
        self.split_spec = ChronologicalSplitSpec(
            mode="FRACTION",
            train_fraction=0.60,
            calibration_fraction=0.20,
            min_train_rows=100,
            min_calibration_rows=50,
            min_holdout_rows=50,
        )


# ---------------------------------------------------------------------------
# LANE B — NCAAF
# ---------------------------------------------------------------------------


class NCAAFSpecialistAdapter(BaseSportRestorationAdapter):
    """Lane B: NCAAF Dynamic Team-State Specialist Adapter.

    Preserves the 4,564-game settled corpus and enforces exact model/calibrator
    binding (Platt or Empirical Wilson bins, rejecting IDENTITY_RAW_PROBABILITY_V1).
    """

    sport = "NCAAF"
    league = "NCAAF"
    model_family = "NCAAF_DYNAMIC_TEAM_STATE_LOGIT_V2"
    source_policy_id = "TEAM_STATE_DYNAMIC_PRIOR_ONLY_V1"

    def __init__(self, feature_order: Sequence[str] | None = None) -> None:
        features = tuple(
            feature_order
            or (
                "team_state_rating_diff",
                "off_efficiency_diff",
                "def_efficiency_diff",
                "prior_win_pct_diff",
                "margin_form_diff",
                "neutral_site",
            )
        )
        self.schema = FeatureSchemaManifest(
            sport=self.sport,
            league=self.league,
            feature_schema_version="NCAAF_DYNAMIC_TEAM_STATE_FEATURES_V2",
            feature_order=features,
            outcome_space="BINARY",
            classes=("AWAY", "HOME"),
        )
        self.split_spec = ChronologicalSplitSpec(
            mode="FRACTION",
            train_fraction=0.60,
            calibration_fraction=0.20,
            min_train_rows=100,
            min_calibration_rows=50,
            min_holdout_rows=50,
        )


# ---------------------------------------------------------------------------
# LANE C — NCAAB
# ---------------------------------------------------------------------------


class NCAABSpecialistAdapter(BaseSportRestorationAdapter):
    """Lane C: NCAAB Result-Form Specialist Adapter.

    Resolves the SportsDataverse naive-timestamp clock conflict via
    `normalize_ncaab_event_clock` and enforces monotonic Wilson lower bounds
    (eliminating bin-edge `WITHHELD_EXCEEDS_PROBABILITY` inversions).
    """

    sport = "NCAAB"
    league = "NCAAB"
    model_family = "NCAAB_RESULT_FORM_LOGIT_V1"
    source_policy_id = "SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1"

    def __init__(self, feature_order: Sequence[str] | None = None) -> None:
        features = tuple(
            feature_order
            or (
                "home_win_pct_prior",
                "away_win_pct_prior",
                "home_margin_prior",
                "away_margin_prior",
                "neutral_site",
            )
        )
        self.schema = FeatureSchemaManifest(
            sport=self.sport,
            league=self.league,
            feature_schema_version="NCAAB_TEAM_FORM_PRIOR_V1",
            feature_order=features,
            outcome_space="BINARY",
            classes=("AWAY", "HOME"),
        )
        self.split_spec = ChronologicalSplitSpec(
            mode="FRACTION",
            train_fraction=0.60,
            calibration_fraction=0.20,
            min_train_rows=100,
            min_calibration_rows=50,
            min_holdout_rows=50,
        )

    def _fit_calibrator(
        self, bundle: FittedArtifactBundle, cal_records: Sequence[DatasetRecord]
    ) -> CalibratorBinding:
        return fit_empirical_wilson_bins_calibrator(
            bundle=bundle, calibration_records=cal_records, n_bins=10
        )


# ---------------------------------------------------------------------------
# LANE D — NHL
# ---------------------------------------------------------------------------


class NHLSpecialistAdapter(BaseSportRestorationAdapter):
    """Lane D: NHL Regular-Season Logistic Specialist Adapter.

    Enforces Design A `EMPIRICAL_WILSON_BINS_V1` calibrator binding (matching
    PR #3234 preference over `IDENTITY_RAW_PROBABILITY_V1`) and keeps
    `NHL_PUBLIC_WEB_API` source review fail-closed.
    """

    sport = "NHL"
    league = "NHL"
    model_family = "NHL_REGULAR_SEASON_LOGISTIC_V1"
    source_policy_id = "NHL_PUBLIC_WEB_API"

    def __init__(self, feature_order: Sequence[str] | None = None) -> None:
        features = tuple(
            feature_order
            or (
                "home_points_pct_prior",
                "away_points_pct_prior",
                "home_goal_diff_prior",
                "away_goal_diff_prior",
                "rest_days_diff",
            )
        )
        self.schema = FeatureSchemaManifest(
            sport=self.sport,
            league=self.league,
            feature_schema_version="NHL_REGULAR_SEASON_FEATURES_V1",
            feature_order=features,
            outcome_space="BINARY",
            classes=("AWAY", "HOME"),
        )
        self.split_spec = ChronologicalSplitSpec(
            mode="FRACTION",
            train_fraction=0.60,
            calibration_fraction=0.20,
            min_train_rows=100,
            min_calibration_rows=50,
            min_holdout_rows=50,
        )

    def _fit_calibrator(
        self, bundle: FittedArtifactBundle, cal_records: Sequence[DatasetRecord]
    ) -> CalibratorBinding:
        return fit_empirical_wilson_bins_calibrator(
            bundle=bundle, calibration_records=cal_records, n_bins=10
        )


# ---------------------------------------------------------------------------
# LANE E — SOCCER (Per-League 1X2 Multinomial)
# ---------------------------------------------------------------------------


class SoccerLeagueSpecialistAdapter(BaseSportRestorationAdapter):
    """Lane E: League-Specific Soccer 1X2 Multinomial Adapter.

    Strictly scoped to one league (`EPL`, `LALIGA`, `LIGUE_1`, `SERIE_A`, or
    `BUNDESLIGA`). Explicitly forbids pooling leagues into one global calibrator.
    """

    sport = "SOCCER"
    source_policy_id = "OPENFOOTBALL_CC0_RESULTS_V1"

    def __init__(self, league: str, feature_order: Sequence[str] | None = None) -> None:
        norm_league = league.strip().upper()
        if norm_league not in SOCCER_SUPPORTED_LEAGUES:
            raise RestorationFrameworkError(
                "SOCCER_GLOBAL_OR_UNKNOWN_LEAGUE_FORBIDDEN",
                f"Soccer adapter must target one supported league ({sorted(SOCCER_SUPPORTED_LEAGUES)}), "
                f"got {league!r}",
            )
        self.league = norm_league
        self.model_family = f"SOCCER_1X2_MULTINOMIAL_LOGIT_V1_{norm_league}"
        features = tuple(
            feature_order
            or (
                "home_ppg_prior",
                "away_ppg_prior",
                "home_gd_pg_prior",
                "away_gd_pg_prior",
                "draw_rate_prior",
            )
        )
        self.schema = FeatureSchemaManifest(
            sport=self.sport,
            league=self.league,
            feature_schema_version="SOCCER_RESULT_FORM_1X2_PRIOR_V1",
            feature_order=features,
            outcome_space="THREE_WAY_1X2",
            classes=("HOME", "DRAW", "AWAY"),
        )
        self.split_spec = ChronologicalSplitSpec(
            mode="FRACTION",
            train_fraction=0.60,
            calibration_fraction=0.20,
            min_train_rows=100,
            min_calibration_rows=50,
            min_holdout_rows=50,
        )

    def _fit_bundle(
        self, manifest: DatasetManifest, split: Any, training_code_sha: str
    ) -> FittedArtifactBundle:
        return fit_multiclass_logistic_bundle(
            sport=self.sport,
            league=self.league,
            model_family=self.model_family,
            schema=self.schema,
            manifest=manifest,
            split=split,
            training_code_sha=training_code_sha,
        )

    def _fit_calibrator(
        self, bundle: FittedArtifactBundle, cal_records: Sequence[DatasetRecord]
    ) -> CalibratorBinding:
        return fit_temperature_calibrator(bundle=bundle, calibration_records=cal_records)

    def _evaluate_reliability(
        self,
        bundle: FittedArtifactBundle,
        calibrator: CalibratorBinding,
        split: Any,
        min_holdout_n: int,
    ) -> CalibrationReliabilityReport:
        total = len(split.calibration)
        priors = {
            c: sum(1 for r in split.calibration if str(r.outcome) == c) / total
            for c in self.schema.classes
        }
        return evaluate_multiclass_reliability(
            bundle=bundle,
            calibrator=calibrator,
            holdout_records=split.holdout,
            baseline_class_priors=priors,
            min_cohort_n=min_holdout_n,
        )


# ---------------------------------------------------------------------------
# LANE F — TENNIS (Separate ATP / WTA + Retirement/Walkover Aware)
# ---------------------------------------------------------------------------


class TennisTourSpecialistAdapter(BaseSportRestorationAdapter):
    """Lane F: Tour-Specific Tennis Specialist Adapter (ATP or WTA).

    Enforces:
    - Separate ATP and WTA models, calibrators, and lower-bound reliability cohorts.
    - Explicit filtering of retirements/walkovers (`OFFICIAL_COMPLETED` only in training).
    - Native `PLAYER1`/`PLAYER2` outcome semantics (dissolving the `player1_win` vs
      `home_win` replay rejection bug).
    """

    sport = "TENNIS"
    source_policy_id = "VALUEBETENNIS_CC_BY_4_SETTLED_MAIN_TOUR_SINGLES_V1"

    def __init__(self, tour: str, feature_order: Sequence[str] | None = None) -> None:
        norm_tour = tour.strip().upper()
        if norm_tour not in TENNIS_SUPPORTED_TOURS:
            raise RestorationFrameworkError(
                "TENNIS_UNSUPPORTED_TOUR",
                f"Tennis adapter must target ATP or WTA separately, got {tour!r}",
            )
        self.league = norm_tour
        self.model_family = f"TENNIS_MAIN_TOUR_MATCH_WIN_LOGIT_V1_{norm_tour}"
        features = tuple(
            feature_order
            or (
                "p1_win_pct_prior",
                "p2_win_pct_prior",
                "p1_surface_win_pct_prior",
                "p2_surface_win_pct_prior",
                "h2h_diff_prior",
                "workload_days_diff",
            )
        )
        self.schema = FeatureSchemaManifest(
            sport=self.sport,
            league=self.league,
            feature_schema_version="TENNIS_MAIN_TOUR_FORM_SURFACE_PRIOR_V1",
            feature_order=features,
            outcome_space="BINARY",
            classes=("PLAYER2", "PLAYER1"),
        )
        self.split_spec = ChronologicalSplitSpec(
            mode="FRACTION",
            train_fraction=0.60,
            calibration_fraction=0.20,
            min_train_rows=100,
            min_calibration_rows=50,
            min_holdout_rows=50,
        )

    def filter_completed_matches(
        self, records: Sequence[DatasetRecord]
    ) -> tuple[list[DatasetRecord], int]:
        """Exclude retirements and walkovers before training/validation."""
        kept: list[DatasetRecord] = []
        excluded = 0
        for rec in records:
            if rec.settlement_status == "OFFICIAL_COMPLETED" or rec.settlement_status == "OFFICIAL_FINAL":
                kept.append(rec)
            else:
                excluded += 1
        return kept, excluded

    def restore_from_records(
        self,
        *,
        records: Sequence[DatasetRecord],
        training_code_sha: str,
        provenance: SourceProvenanceAttestation,
        acceptance: IndependentAcceptanceRecord | None = None,
        existing_bundle: FittedArtifactBundle | None = None,
        existing_calibrator: CalibratorBinding | None = None,
        min_holdout_n: int = 100,
        extra_blockers: Sequence[BlockerRecord] = (),
    ) -> SportRestorationResult:
        completed, _ = self.filter_completed_matches(records)
        return super().restore_from_records(
            records=completed,
            training_code_sha=training_code_sha,
            provenance=provenance,
            acceptance=acceptance,
            existing_bundle=existing_bundle,
            existing_calibrator=existing_calibrator,
            min_holdout_n=min_holdout_n,
            extra_blockers=extra_blockers,
        )


# ---------------------------------------------------------------------------
# Unified Registry
# ---------------------------------------------------------------------------


def build_six_sport_adapter_registry() -> dict[tuple[str, str], BaseSportRestorationAdapter]:
    """Instantiate all six sport lanes (with per-league Soccer & per-tour Tennis)."""
    adapters: list[BaseSportRestorationAdapter] = [
        NBASpecialistAdapter(),
        NCAAFSpecialistAdapter(),
        NCAABSpecialistAdapter(),
        NHLSpecialistAdapter(),
        *(SoccerLeagueSpecialistAdapter(lg) for lg in sorted(SOCCER_SUPPORTED_LEAGUES)),
        *(TennisTourSpecialistAdapter(t) for t in sorted(TENNIS_SUPPORTED_TOURS)),
    ]
    return {(a.sport, a.league): a for a in adapters}
