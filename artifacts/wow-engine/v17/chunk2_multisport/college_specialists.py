from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import numpy as np
from scipy.stats import nbinom, norm

from v17 import ncaab_sportsdataverse_candidate as existing_ncaab
from v17 import ncaaf_prop_challenger as existing_ncaaf_prop
from v17.nba_chunk2.chronological_validator import (
    CAN_EXECUTE,
    PROBABILITY_PUBLISHABLE,
    TERMINAL_AUTHORITY,
    ChronologicalValidationError,
    HoldoutMetrics,
    PlattCalibratorArtifact,
    assert_pregame_chronology,
    parse_utc,
    canonical_sha256,
    evaluate_holdout_predictions,
    fit_platt_calibrator,
    split_chronological_with_embargo,
)

REUSED_NCAAF_PROP_FAMILY = existing_ncaaf_prop.MODEL_FAMILY
REUSED_NCAAB_TEAM_FAMILY = existing_ncaab.MODEL_FAMILY

NCAAF_PROP_MARKETS = frozenset({"PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "TOUCHDOWNS"})
NCAAB_PROP_MARKETS = frozenset({"POINTS", "REBOUNDS", "ASSISTS", "PRA"})

COLLEGE_TEAM_FEATURES: Dict[str, Tuple[str, ...]] = {
    "NCAAF": ("power_rating_diff", "off_epa_diff", "def_epa_diff", "qb_grade_diff", "weather_wind_mph", "home_flag"),
    "NCAAB": ("adjo_diff", "adjd_diff", "adjt_proj", "rest_diff", "neutral_site_flag", "home_flag"),
}


def compute_qb_material_digest(event_id: str, home_qb_id: str, away_qb_id: str, wind_mph: float) -> str:
    return canonical_sha256({"event_id": event_id, "home_qb": home_qb_id, "away_qb": away_qb_id, "wind_bucket": int(wind_mph // 5)})


@dataclass(frozen=True)
class CollegeTeamObservation:
    league: str
    event_id: str
    captured_at_utc: str
    event_start_time_utc: str
    availability_verified: bool
    features: Mapping[str, float]
    spread_line: float
    total_line: float
    actual_home_points: int
    actual_away_points: int
    home_qb_id: str = ""
    away_qb_id: str = ""

    def material_state_digest(self) -> str:
        if self.league.upper() == "NCAAF":
            return compute_qb_material_digest(self.event_id, self.home_qb_id, self.away_qb_id, float(self.features.get("weather_wind_mph", 0.0)))
        return canonical_sha256({"event_id": self.event_id, "league": self.league.upper(), "neutral": self.features.get("neutral_site_flag", 0.0)})


@dataclass(frozen=True)
class CollegeTeamArtifact:
    artifact_id: str
    artifact_sha256: str
    league: str
    feature_names: Tuple[str, ...]
    scaler_mean: Tuple[float, ...]
    scaler_scale: Tuple[float, ...]
    margin_weights: Tuple[float, ...]
    margin_intercept: float
    margin_sigma: float
    total_weights: Tuple[float, ...]
    total_intercept: float
    total_sigma: float
    calibrators: Dict[str, PlattCalibratorArtifact]
    data_provenance_tag: str
    can_execute: bool = CAN_EXECUTE
    probability_publishable: bool = PROBABILITY_PUBLISHABLE
    terminal_authority: str = TERMINAL_AUTHORITY


def _validate_college_team(obs: CollegeTeamObservation, expected_league: str) -> datetime:
    lg = obs.league.strip().upper()
    if lg != expected_league:
        raise ChronologicalValidationError("LEAGUE_MISMATCH", f"Expected {expected_league}, got {lg}")
    _, start_dt = assert_pregame_chronology(obs.captured_at_utc, obs.event_start_time_utc)
    if not obs.availability_verified:
        raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"{lg} pregame availability/injury unverified")
    if lg == "NCAAF" and (not obs.home_qb_id.strip() or not obs.away_qb_id.strip()):
        raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "NCAAF starting QB identities required")
    for f in COLLEGE_TEAM_FEATURES[lg]:
        val = obs.features.get(f)
        if val is None or not math.isfinite(float(val)):
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"Missing/nonfinite feature {f}")
    return start_dt


def _ridge(X: np.ndarray, y: np.ndarray, l2: float = 3.0) -> Tuple[np.ndarray, float, float]:
    n, d = X.shape
    Xa = np.hstack([X, np.ones((n, 1))])
    reg = np.eye(d + 1) * l2
    reg[-1, -1] = 0.0
    th = np.linalg.solve(Xa.T @ Xa + reg, Xa.T @ y)
    sig = float(max(3.5, np.std(y - Xa @ th, ddof=1)))
    return th[:-1], float(th[-1]), sig


def _cdf_probs(mu: float, sigma: float, line: float) -> Tuple[float, float, float]:
    if abs(line - round(line)) < 1e-9:
        k = float(round(line))
        pm = float(1.0 - norm.cdf((k + 0.5 - mu) / sigma))
        pp = float(norm.cdf((k + 0.5 - mu) / sigma) - norm.cdf((k - 0.5 - mu) / sigma))
        pl = float(norm.cdf((k - 0.5 - mu) / sigma))
    else:
        pm, pp, pl = float(1.0 - norm.cdf((line - mu) / sigma)), 0.0, float(norm.cdf((line - mu) / sigma))
    return pm, pp, pl


def fit_college_team_specialist(
    league: str,
    observations: Sequence[CollegeTeamObservation],
    data_provenance_tag: str = "FIXTURE_CONTRACT_VALIDATION_ONLY",
) -> Tuple[CollegeTeamArtifact, Dict[str, HoldoutMetrics]]:
    lg = league.strip().upper()
    if lg not in COLLEGE_TEAM_FEATURES:
        raise ChronologicalValidationError("UNSUPPORTED_LEAGUE", f"Unsupported league {league!r}")
    fnames = COLLEGE_TEAM_FEATURES[lg]
    times = {id(o): _validate_college_team(o, lg) for o in observations}
    tr, cal, ho, _ = split_chronological_with_embargo(observations, lambda o: times[id(o)], 0.55, 0.25, 6)

    Xtr = np.array([[float(o.features[f]) for f in fnames] for o in tr], dtype=float)
    sm = np.mean(Xtr, axis=0)
    ss = np.where(np.std(Xtr, axis=0) > 1e-6, np.std(Xtr, axis=0), 1.0)
    Ztr = (Xtr - sm) / ss
    wm, bm, sigm = _ridge(Ztr, np.array([o.actual_home_points - o.actual_away_points for o in tr], dtype=float))
    wt, bt, sigt = _ridge(Ztr, np.array([o.actual_home_points + o.actual_away_points for o in tr], dtype=float))

    buckets: Dict[str, Tuple[List[float], List[float]]] = {}
    for o in cal:
        z = (np.array([float(o.features[f]) for f in fnames]) - sm) / ss
        mu_m, mu_t = float(z @ wm + bm), float(z @ wt + bt)
        am, at = float(o.actual_home_points - o.actual_away_points), float(o.actual_home_points + o.actual_away_points)
        for mkt, s1, s2, mu, sig, th, act in (
            ("MONEYLINE", "HOME", "AWAY", mu_m, sigm, 0.0, am),
            ("SPREAD", "HOME", "AWAY", mu_m, sigm, -float(o.spread_line), am),
            ("TOTAL", "OVER", "UNDER", mu_t, sigt, float(o.total_line), at),
        ):
            if abs(act - th) < 1e-9:
                continue
            p1, _, p2 = _cdf_probs(mu, sig, th)
            buckets.setdefault(f"{lg}_{mkt}__{s1}", ([], []))
            buckets[f"{lg}_{mkt}__{s1}"][0].append(p1)
            buckets[f"{lg}_{mkt}__{s1}"][1].append(1.0 if act > th else 0.0)
            buckets.setdefault(f"{lg}_{mkt}__{s2}", ([], []))
            buckets[f"{lg}_{mkt}__{s2}"][0].append(p2)
            buckets[f"{lg}_{mkt}__{s2}"][1].append(1.0 if act < th else 0.0)

    cals = {k: fit_platt_calibrator(k, ps, ys) for k, (ps, ys) in sorted(buckets.items())}
    body = {
        "league": lg,
        "feature_names": list(fnames),
        "scaler_mean": [round(float(v), 12) for v in sm],
        "scaler_scale": [round(float(v), 12) for v in ss],
        "margin_weights": [round(float(v), 12) for v in wm],
        "margin_intercept": round(float(bm), 12),
        "margin_sigma": round(sigm, 6),
        "total_weights": [round(float(v), 12) for v in wt],
        "total_intercept": round(float(bt), 12),
        "total_sigma": round(sigt, 6),
        "calibrators": {k: v.calibrator_sha256 for k, v in cals.items()},
        "provenance": data_provenance_tag,
    }
    sha = canonical_sha256(body)
    art = CollegeTeamArtifact(
        artifact_id=f"{lg}_TEAM_SPECIALIST_V1_{sha[:12]}", artifact_sha256=sha, league=lg, feature_names=fnames,
        scaler_mean=tuple(float(v) for v in sm), scaler_scale=tuple(float(v) for v in ss),
        margin_weights=tuple(float(v) for v in wm), margin_intercept=bm, margin_sigma=sigm,
        total_weights=tuple(float(v) for v in wt), total_intercept=bt, total_sigma=sigt,
        calibrators=cals, data_provenance_tag=data_provenance_tag,
    )

    ho_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for o in ho:
        am, at = float(o.actual_home_points - o.actual_away_points), float(o.actual_home_points + o.actual_away_points)
        for mkt, side, ln, act, th, is_gt in (
            ("MONEYLINE", "HOME", 0.0, am, 0.0, True), ("MONEYLINE", "AWAY", 0.0, am, 0.0, False),
            ("SPREAD", "HOME", o.spread_line, am, -o.spread_line, True), ("SPREAD", "AWAY", o.spread_line, am, -o.spread_line, False),
            ("TOTAL", "OVER", o.total_line, at, o.total_line, True), ("TOTAL", "UNDER", o.total_line, at, o.total_line, False),
        ):
            r = score_college_team_market(art, mkt, side, ln, o)
            ho_buckets.setdefault(f"{lg}_{mkt}__{side}", []).append({
                "calibrated_probability": r["calibrated_probability"],
                "calibrated_lower_bound": r["calibrated_probability_lower_bound"],
                "outcome": 1.0 if ((act > th) if is_gt else (act < th)) else 0.0,
                "is_push": abs(act - th) < 1e-9, "abstained": False,
            })
    return art, {k: evaluate_holdout_predictions(k, v) for k, v in sorted(ho_buckets.items())}


def score_college_team_market(
    artifact: CollegeTeamArtifact, market: str, side: str, line: float, obs: CollegeTeamObservation
) -> Dict[str, Any]:
    _validate_college_team(obs, artifact.league)
    mkt, s = market.strip().upper(), side.strip().upper()
    stratum = f"{artifact.league}_{mkt}__{s}"
    if stratum not in artifact.calibrators:
        raise ChronologicalValidationError("EXACT_STRATUM_CALIBRATOR_MISSING", f"Missing {stratum}")
    x = np.array([float(obs.features[f]) for f in artifact.feature_names])
    z = (x - np.asarray(artifact.scaler_mean)) / np.asarray(artifact.scaler_scale)
    if mkt == "TOTAL":
        mu = float(z @ np.asarray(artifact.total_weights) + artifact.total_intercept)
        pm, pp, pl = _cdf_probs(mu, artifact.total_sigma, float(line))
        raw_p = pm if s == "OVER" else pl
    else:
        mu = float(z @ np.asarray(artifact.margin_weights) + artifact.margin_intercept)
        th = 0.0 if mkt == "MONEYLINE" else -float(line)
        pm, pp, pl = _cdf_probs(mu, artifact.margin_sigma, th)
        raw_p = pm if s == "HOME" else pl
    cal_p, lb, ub = artifact.calibrators[stratum].calibrate(raw_p)
    return {
        "league": artifact.league, "event_id": obs.event_id, "market": mkt, "side": s, "line": float(line),
        "artifact_id": artifact.artifact_id, "material_state_digest": obs.material_state_digest(),
        "raw_probability": raw_p, "p_push_raw": pp, "calibrated_probability": cal_p,
        "calibrated_probability_lower_bound": lb, "calibrated_probability_upper_bound": ub,
        "can_execute": CAN_EXECUTE, "probability_publishable": PROBABILITY_PUBLISHABLE, "terminal_authority": TERMINAL_AUTHORITY,
    }


COLLEGE_PROP_PERIOD_SCOPE = "FULL_GAME"
COLLEGE_PROP_PROBABILITY_TARGET = "WIN_GIVEN_NON_PUSH"
_YARD_MARKETS = frozenset({"PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS"})


def exact_line_calibrator_key(league: str, market: str, direction: str, line: float) -> str:
    """Canonical exact-line calibrator identity (never adjacent-line fallback)."""
    line_f = 0.0 if float(line) == 0.0 else float(line)
    return f"{str(league).strip().upper()}_{str(market).strip().upper()}__{str(direction).strip().upper()}__LINE={line_f.hex()}"


def pooled_calibrator_key(league: str, market: str, direction: str) -> str:
    return f"{str(league).strip().upper()}_{str(market).strip().upper()}__{str(direction).strip().upper()}"


@dataclass(frozen=True)
class CollegePropFreshnessPolicy:
    """Caller-declared capture freshness limit for pregame scoring."""

    max_age_seconds: float

    def __post_init__(self) -> None:
        if not math.isfinite(float(self.max_age_seconds)) or float(self.max_age_seconds) <= 0.0:
            raise ChronologicalValidationError("INVALID_FRESHNESS_POLICY", "max_age_seconds must be finite > 0")


@dataclass(frozen=True)
class CollegePregamePropEvidence:
    """Pregame-only college prop inputs. Does not carry settlement/actual values."""

    league: str
    event_id: str
    player_id: str
    stat_type: str
    period_scope: str
    captured_at_utc: str
    event_start_time_utc: str
    availability_verified: bool
    expected_opportunity: float
    rate_per_opportunity: float
    opponent_adj_factor: float
    source_snapshot_id: str
    material_state_token: str = ""

    def material_state_digest(self) -> str:
        return canonical_sha256(
            {
                "league": self.league.strip().upper(),
                "event_id": self.event_id,
                "player_id": self.player_id,
                "stat_type": self.stat_type.strip().upper(),
                "period_scope": self.period_scope.strip().upper(),
                "source_snapshot_id": self.source_snapshot_id,
                "material_state_token": self.material_state_token,
                "expected_opportunity": round(float(self.expected_opportunity), 6),
                "rate_per_opportunity": round(float(self.rate_per_opportunity), 6),
                "opponent_adj_factor": round(float(self.opponent_adj_factor), 6),
            }
        )

    def validate(
        self,
        *,
        expected_league: str,
        expected_period: str,
        expected_stat_type: str,
        as_of: datetime,
        freshness: CollegePropFreshnessPolicy,
        expected_material_digest: str,
    ) -> datetime:
        lg = self.league.strip().upper()
        if lg != expected_league.strip().upper():
            raise ChronologicalValidationError("LEAGUE_MISMATCH", f"Expected {expected_league}, got {lg}")
        period = self.period_scope.strip().upper()
        if period != expected_period.strip().upper():
            raise ChronologicalValidationError("PERIOD_SCOPE_MISMATCH", f"Expected {expected_period}, got {period}")
        if period != COLLEGE_PROP_PERIOD_SCOPE:
            raise ChronologicalValidationError(
                "PERIOD_SCOPE_UNSUPPORTED",
                f"College prop scoring currently supports only {COLLEGE_PROP_PERIOD_SCOPE}",
            )
        mkt = self.stat_type.strip().upper()
        if mkt != expected_stat_type.strip().upper():
            raise ChronologicalValidationError("STAT_TYPE_MISMATCH", f"Evidence stat {mkt} != requested {expected_stat_type}")
        if not str(self.source_snapshot_id).strip():
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "source_snapshot_id is required")
        if self.availability_verified is not True:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"{lg} pregame availability/injury unverified")
        if not str(self.event_id).strip() or not str(self.player_id).strip():
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "event_id and player_id are required")
        for name, val in (
            ("expected_opportunity", self.expected_opportunity),
            ("rate_per_opportunity", self.rate_per_opportunity),
            ("opponent_adj_factor", self.opponent_adj_factor),
        ):
            if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)) or float(val) <= 0.0:
                raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"{name} must be finite > 0")

        cap_dt, start_dt = assert_pregame_chronology(self.captured_at_utc, self.event_start_time_utc)
        as_of_utc = parse_utc(as_of)
        # capture <= as_of < start
        if cap_dt > as_of_utc:
            raise ChronologicalValidationError("EVIDENCE_CAPTURE_AFTER_AS_OF", "captured_at must be <= as_of")
        if not (as_of_utc < start_dt):
            raise ChronologicalValidationError("AS_OF_NOT_BEFORE_EVENT_START", "as_of must be strictly before event start")
        age = (as_of_utc - cap_dt).total_seconds()
        if age > float(freshness.max_age_seconds):
            raise ChronologicalValidationError("EVIDENCE_STALE", f"capture age {age}s exceeds max_age_seconds={freshness.max_age_seconds}")
        digest = self.material_state_digest()
        if digest != str(expected_material_digest):
            raise ChronologicalValidationError(
                "MATERIAL_STATE_MISMATCH",
                "expected independently refreshed material digest does not match evidence digest",
            )
        return start_dt


@dataclass(frozen=True)
class CollegePropObservation:
    league: str
    event_id: str
    player_id: str
    stat_type: str
    captured_at_utc: str
    event_start_time_utc: str
    availability_verified: bool
    expected_opportunity: float
    rate_per_opportunity: float
    opponent_adj_factor: float
    line: float
    direction: str
    actual_value: float
    period_scope: str = COLLEGE_PROP_PERIOD_SCOPE
    material_state_token: str = ""
    source_snapshot_id: str = "FIXTURE_SOURCE_SNAPSHOT"

    def as_pregame_evidence(self) -> CollegePregamePropEvidence:
        return CollegePregamePropEvidence(
            league=self.league,
            event_id=self.event_id,
            player_id=self.player_id,
            stat_type=self.stat_type,
            period_scope=self.period_scope,
            captured_at_utc=self.captured_at_utc,
            event_start_time_utc=self.event_start_time_utc,
            availability_verified=self.availability_verified,
            expected_opportunity=self.expected_opportunity,
            rate_per_opportunity=self.rate_per_opportunity,
            opponent_adj_factor=self.opponent_adj_factor,
            source_snapshot_id=self.source_snapshot_id,
            material_state_token=self.material_state_token,
        )


@dataclass(frozen=True)
class CollegePropArtifact:
    artifact_id: str
    artifact_sha256: str
    league: str
    period_scope: str
    supported_markets: Tuple[str, ...]
    dispersion_by_market: Dict[str, float]
    exact_line_calibrators: Dict[str, PlattCalibratorArtifact]
    diagnostic_pooled_calibrators: Dict[str, PlattCalibratorArtifact]
    probability_target: str
    data_provenance_tag: str
    can_execute: bool = CAN_EXECUTE
    probability_publishable: bool = PROBABILITY_PUBLISHABLE
    terminal_authority: str = TERMINAL_AUTHORITY

    @property
    def calibrators(self) -> Dict[str, PlattCalibratorArtifact]:
        """Backward-compatible alias: exact-line calibrators are authoritative."""
        return self.exact_line_calibrators


def _sim_college_prop(
    *,
    stat_type: str,
    expected_opportunity: float,
    rate_per_opportunity: float,
    opponent_adj_factor: float,
    disp: float,
    n_sims: int,
    seed: int,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    opp = np.clip(rng.normal(expected_opportunity, max(1.5, expected_opportunity * 0.14), size=n_sims), 0.5, None)
    mu = np.clip(opp * rate_per_opportunity * opponent_adj_factor, 0.05, None)
    if str(stat_type).upper() in _YARD_MARKETS:
        sigma = np.maximum(8.0, mu * math.sqrt(max(disp, 0.04)))
        return np.clip(rng.normal(mu, sigma), 0.0, None)
    r = 1.0 / max(disp, 0.02)
    return nbinom.rvs(r, r / (r + mu), random_state=rng).astype(float)


def _exact_path_draws(stat_type: str, draws: np.ndarray) -> np.ndarray:
    """Exact-path draw support: yard markets use official integer yards."""
    arr = np.asarray(draws, dtype=float)
    if arr.ndim != 1 or arr.size == 0 or not np.all(np.isfinite(arr)):
        raise ChronologicalValidationError("HOLDOUT_DISTRIBUTION_INVALID", "Finite nonempty draws required")
    if str(stat_type).upper() in _YARD_MARKETS:
        # Negative-yard clipping remains a research model limitation upstream of rounding.
        return np.rint(np.clip(arr, 0.0, None))
    return arr


def _three_way_mass(draws: np.ndarray, line: float) -> Tuple[float, float, float]:
    line_f = float(line)
    if not math.isfinite(line_f):
        raise ChronologicalValidationError("INVALID_LINE", f"Line must be finite, got {line!r}")
    p_more = float(np.mean(draws > line_f))
    p_less = float(np.mean(draws < line_f))
    p_push = float(np.mean(draws == line_f))
    if not all(math.isfinite(v) for v in (p_more, p_less, p_push)):
        raise ChronologicalValidationError("MODEL_OUTPUT_INVALID", "Non-finite three-way probability mass")
    if (p_more + p_less) <= 0.0:
        raise ChronologicalValidationError("MODEL_OUTPUT_INVALID", "p_more + p_less must be > 0 for WIN_GIVEN_NON_PUSH")
    return p_more, p_less, p_push


def _win_given_non_push_raw(side: str, p_more: float, p_less: float) -> float:
    denom = p_more + p_less
    return (p_more if side == "MORE" else p_less) / denom


def fit_college_prop_specialist(
    league: str,
    observations: Sequence[CollegePropObservation],
    data_provenance_tag: str = "FIXTURE_CONTRACT_VALIDATION_ONLY",
    n_sims: int = 1200,
    seed: int = 42,
) -> Tuple[CollegePropArtifact, Dict[str, HoldoutMetrics]]:
    lg = league.strip().upper()
    allowed = NCAAF_PROP_MARKETS if lg == "NCAAF" else NCAAB_PROP_MARKETS if lg == "NCAAB" else frozenset()
    if not allowed:
        raise ChronologicalValidationError("UNSUPPORTED_LEAGUE", f"Unsupported league {league!r}")

    times: Dict[int, datetime] = {}
    for o in observations:
        if o.league.strip().upper() != lg or o.stat_type.strip().upper() not in allowed:
            raise ChronologicalValidationError("UNSUPPORTED_COLLEGE_PROP", f"{o.league}:{o.stat_type}")
        if o.period_scope.strip().upper() != COLLEGE_PROP_PERIOD_SCOPE:
            raise ChronologicalValidationError(
                "PERIOD_SCOPE_UNSUPPORTED",
                f"Fitting requires {COLLEGE_PROP_PERIOD_SCOPE}, got {o.period_scope!r}",
            )
        try:
            actual_f = float(o.actual_value)
            line_f = float(o.line)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ChronologicalValidationError(
                "NONFINITE_SETTLEMENT_VALUE",
                f"actual_value/line must be finite for {o.event_id}:{o.stat_type}",
            ) from exc
        if not math.isfinite(actual_f) or not math.isfinite(line_f):
            raise ChronologicalValidationError(
                "NONFINITE_SETTLEMENT_VALUE",
                f"actual_value/line must be finite for {o.event_id}:{o.stat_type}",
            )
        _, sdt = assert_pregame_chronology(o.captured_at_utc, o.event_start_time_utc)
        if o.availability_verified is not True:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Availability unverified")
        times[id(o)] = sdt

    tr, cal, ho, _ = split_chronological_with_embargo(observations, lambda o: times[id(o)], 0.55, 0.25, 6)
    disp: Dict[str, float] = {}
    for mkt in sorted(allowed):
        vals = np.array([o.actual_value for o in tr if o.stat_type.upper() == mkt], dtype=float)
        if vals.size >= 3:
            mv = max(float(np.mean(vals)), 0.25)
            disp[mkt] = round(float(np.clip((float(np.var(vals)) - mv) / (mv ** 2), 0.04, 0.40)), 6)
        else:
            disp[mkt] = 0.12

    exact_buckets: Dict[str, Tuple[List[float], List[float]]] = {}
    pooled_buckets: Dict[str, Tuple[List[float], List[float]]] = {}
    for idx, o in enumerate(cal):
        mkt, side = o.stat_type.upper(), o.direction.upper()
        if side not in {"MORE", "LESS"}:
            raise ChronologicalValidationError("INVALID_DIRECTION", f"Direction must be MORE or LESS, got {o.direction!r}")
        draws = _exact_path_draws(
            mkt,
            _sim_college_prop(
                stat_type=mkt,
                expected_opportunity=o.expected_opportunity,
                rate_per_opportunity=o.rate_per_opportunity,
                opponent_adj_factor=o.opponent_adj_factor,
                disp=disp[mkt],
                n_sims=n_sims,
                seed=seed + idx,
            ),
        )
        p_more, p_less, _p_push = _three_way_mass(draws, o.line)
        raw_p = _win_given_non_push_raw(side, p_more, p_less)
        # Exact-line calibrators: calibration rows only, non-push labels only.
        if abs(float(o.actual_value) - float(o.line)) >= 1e-9:
            y = 1.0 if ((side == "MORE" and o.actual_value > o.line) or (side == "LESS" and o.actual_value < o.line)) else 0.0
            ek = exact_line_calibrator_key(lg, mkt, side, o.line)
            exact_buckets.setdefault(ek, ([], []))
            exact_buckets[ek][0].append(raw_p)
            exact_buckets[ek][1].append(y)
            pk = pooled_calibrator_key(lg, mkt, side)
            pooled_buckets.setdefault(pk, ([], []))
            pooled_buckets[pk][0].append(raw_p)
            pooled_buckets[pk][1].append(y)

    exact_cals = {k: fit_platt_calibrator(k, ps, ys) for k, (ps, ys) in sorted(exact_buckets.items()) if len(ps) >= 2}
    pooled_cals = {k: fit_platt_calibrator(f"DIAG_{k}", ps, ys) for k, (ps, ys) in sorted(pooled_buckets.items()) if len(ps) >= 2}
    body = {
        "league": lg,
        "period_scope": COLLEGE_PROP_PERIOD_SCOPE,
        "probability_target": COLLEGE_PROP_PROBABILITY_TARGET,
        "markets": sorted(allowed),
        "dispersion": disp,
        "exact_line_cals": {k: v.calibrator_sha256 for k, v in exact_cals.items()},
        "diagnostic_pooled_cals": {k: v.calibrator_sha256 for k, v in pooled_cals.items()},
    }
    sha = canonical_sha256(body)
    art = CollegePropArtifact(
        artifact_id=f"{lg}_PROP_SPECIALIST_V1_{sha[:12]}",
        artifact_sha256=sha,
        league=lg,
        period_scope=COLLEGE_PROP_PERIOD_SCOPE,
        supported_markets=tuple(sorted(allowed)),
        dispersion_by_market=disp,
        exact_line_calibrators=exact_cals,
        diagnostic_pooled_calibrators=pooled_cals,
        probability_target=COLLEGE_PROP_PROBABILITY_TARGET,
        data_provenance_tag=data_provenance_tag,
    )

    ho_b: Dict[str, List[Dict[str, Any]]] = {}
    for idx, o in enumerate(ho):
        mkt, side = o.stat_type.upper(), o.direction.upper()
        ev = o.as_pregame_evidence()
        as_of = parse_utc(o.captured_at_utc)  # fixture: capture instant as scoring as_of
        freshness = CollegePropFreshnessPolicy(max_age_seconds=6 * 3600)
        try:
            pred = score_college_prop_specialist(
                art,
                ev,
                o.stat_type,
                o.line,
                o.direction,
                as_of=as_of,
                freshness=freshness,
                expected_material_digest=ev.material_state_digest(),
                n_sims=n_sims,
                seed=seed + 5000 + idx,
            )
        except ChronologicalValidationError as exc:
            if exc.code == "EXACT_STRATUM_CALIBRATOR_MISSING":
                ho_b.setdefault(exact_line_calibrator_key(lg, mkt, side, o.line), []).append(
                    {
                        "calibrated_probability": 0.5,
                        "calibrated_lower_bound": 0.0,
                        "outcome": 0.0,
                        "is_push": False,
                        "abstained": True,
                        "actual_value": o.actual_value,
                    }
                )
                continue
            raise
        is_push = abs(float(o.actual_value) - float(o.line)) < 1e-9
        key = exact_line_calibrator_key(lg, mkt, side, o.line)
        ho_b.setdefault(key, []).append(
            {
                "calibrated_probability": pred["calibrated_probability"],
                "calibrated_lower_bound": pred["calibrated_probability_lower_bound"],
                "outcome": (
                    1.0
                    if (not is_push and ((side == "MORE" and o.actual_value > o.line) or (side == "LESS" and o.actual_value < o.line)))
                    else 0.0
                ),
                "is_push": is_push,
                "abstained": False,
                "sim_draws": pred["_sim_draws"],
                "actual_value": o.actual_value,
            }
        )
    return art, {k: evaluate_holdout_predictions(k, v) for k, v in sorted(ho_b.items())}


def score_college_prop_specialist(
    artifact: CollegePropArtifact,
    evidence: CollegePregamePropEvidence,
    stat_type: str,
    line: float,
    direction: str,
    *,
    as_of: datetime,
    freshness: CollegePropFreshnessPolicy,
    expected_material_digest: str,
    n_sims: int = 2000,
    seed: int = 42,
) -> Dict[str, Any]:
    """Pregame-only college prop inference from a fitted FULL_GAME artifact (non-serving).

    Uses exact-line WIN_GIVEN_NON_PUSH calibrators only. Pooled calibrators are diagnostic
    and never substitute for a missing exact-line stratum. Caller-controlled period overrides
    are rejected; artifact.period_scope is authoritative.
    """
    lg = artifact.league.strip().upper()
    if artifact.period_scope != COLLEGE_PROP_PERIOD_SCOPE:
        raise ChronologicalValidationError("PERIOD_SCOPE_UNSUPPORTED", f"Artifact period_scope must be {COLLEGE_PROP_PERIOD_SCOPE}")
    if artifact.probability_target != COLLEGE_PROP_PROBABILITY_TARGET:
        raise ChronologicalValidationError("PROBABILITY_TARGET_UNSUPPORTED", f"Unsupported target {artifact.probability_target}")

    mkt = str(stat_type or "").strip().upper()
    side = str(direction or "").strip().upper()
    evidence.validate(
        expected_league=lg,
        expected_period=artifact.period_scope,
        expected_stat_type=mkt,
        as_of=as_of,
        freshness=freshness,
        expected_material_digest=expected_material_digest,
    )
    if mkt not in set(artifact.supported_markets):
        raise ChronologicalValidationError("COLLEGE_PROP_UNSUPPORTED_MARKET", f"Unsupported {stat_type!r} for {lg}")
    if side not in {"MORE", "LESS"}:
        raise ChronologicalValidationError("INVALID_DIRECTION", f"Direction must be MORE or LESS, got {direction!r}")
    if not math.isfinite(float(line)):
        raise ChronologicalValidationError("INVALID_LINE", f"Line must be finite, got {line!r}")
    if mkt not in artifact.dispersion_by_market:
        raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"Missing dispersion for {mkt}")

    stratum = exact_line_calibrator_key(lg, mkt, side, line)
    if stratum not in artifact.exact_line_calibrators:
        raise ChronologicalValidationError("EXACT_STRATUM_CALIBRATOR_MISSING", f"Missing exact-line calibrator {stratum}")

    draws = _exact_path_draws(
        mkt,
        _sim_college_prop(
            stat_type=mkt,
            expected_opportunity=float(evidence.expected_opportunity),
            rate_per_opportunity=float(evidence.rate_per_opportunity),
            opponent_adj_factor=float(evidence.opponent_adj_factor),
            disp=float(artifact.dispersion_by_market[mkt]),
            n_sims=n_sims,
            seed=seed,
        ),
    )
    p_more, p_less, p_push = _three_way_mass(draws, line)
    raw_p = _win_given_non_push_raw(side, p_more, p_less)
    cp, lb, ub = artifact.exact_line_calibrators[stratum].calibrate(raw_p)
    return {
        "sport": lg,
        "event_id": evidence.event_id,
        "player_id": evidence.player_id,
        "stat_type": mkt,
        "period_scope": artifact.period_scope,
        "line": float(line),
        "direction": side,
        "artifact_id": artifact.artifact_id,
        "artifact_sha256": artifact.artifact_sha256,
        "calibrator_id": artifact.exact_line_calibrators[stratum].calibrator_id,
        "calibrator_key": stratum,
        "probability_target": artifact.probability_target,
        "material_state_digest": evidence.material_state_digest(),
        "source_snapshot_id": evidence.source_snapshot_id,
        "raw_probability": raw_p,
        "p_more_raw": p_more,
        "p_push_raw": p_push,
        "p_less_raw": p_less,
        "calibrated_probability": cp,
        "calibrated_probability_lower_bound": lb,
        "calibrated_probability_upper_bound": ub,
        "can_execute": CAN_EXECUTE,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
        "per_line_qualification_claimed": False,
        "unconditional_win_claimed": False,
        "_sim_draws": draws,
    }
