import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from scipy.stats import gamma, nbinom, norm, poisson

Sport = Literal["nba", "nfl"]


@dataclass(frozen=True)
class PropScoreResult:
    sport: Sport
    market: str
    line: float
    projected_mean: float
    eff_sigma: float
    distribution: str
    p_over: float
    p_under: float
    p_push: float
    fair_over_odds: int
    fair_under_odds: int
    gate_status: str
    artifact_run_id: str
    can_execute: bool = False
    terminal_authority: str = "V17_TERMINAL_REDUCER"


def prob_to_american(p: float) -> int:
    p = min(max(p, 0.005), 0.995)
    return int(round(-100.0 * p / (1.0 - p))) if p >= 0.5 else int(round(100.0 * (1.0 - p) / p))


class OfflinePropInputError(ValueError):
    """Unsupported or non-finite inputs; never a numerical score."""


def _finite_input(value: float | int | bool, label: str) -> None:
    try:
        valid = math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        valid = False
    if not valid:
        raise OfflinePropInputError(f"OFFLINE_PROP_NONFINITE_INPUT:{label}")


class OfflineCalibratedPropScorer:
    """Read-only scorer consuming WOW offline calibration artifacts (dry-run / non-executing)."""

    def __init__(self, artifact_paths: dict[Sport, Path]):
        self._artifacts: dict[Sport, dict] = {}
        for sport, path in artifact_paths.items():
            data = json.loads(path.read_text())
            if data.get("can_execute") is not False:
                raise ValueError(f"Governance violation in {path}: can_execute must be false.")
            if data.get("terminal_authority") != "V17_TERMINAL_REDUCER":
                raise ValueError(f"Governance violation in {path}: unexpected terminal_authority.")
            self._artifacts[sport] = data

    def score_prop(
        self,
        sport: Sport,
        market: str,
        features: dict[str, float | int | bool | None],
        line: float,
        allow_shadow_unverified: bool = False,
        *,
        require_complete_features: bool = False,
    ) -> PropScoreResult:
        """Score one prop from a frozen offline artifact.

        When ``require_complete_features`` is True (research/canonical publication
        boundary), a missing or null active feature fails closed as
        ``OFFLINE_PROP_MISSING_INPUT`` instead of silently filling the training
        median. Genuine numeric zero remains admissible. Default False preserves
        the incumbent median-fill path for existing offline consumers.
        """
        art = self._artifacts[sport]
        m_cfg = art["markets"].get(market)
        if not m_cfg:
            raise KeyError(f"Market '{market}' not found in {sport.upper()} calibration artifact.")
        if not m_cfg.get("gate_passed") and not allow_shadow_unverified:
            raise PermissionError(
                f"Market '{sport}:{market}' is {m_cfg.get('status')} and blocked from scoring."
            )

        _finite_input(line, "line")
        for feature, value in features.items():
            if value is not None:
                _finite_input(value, feature)
        dist = m_cfg.get("distribution", "ridge_hetero_normal")
        # Continuous fitted artifacts have not been validated for discrete pushes.
        # Preserve the existing half-point CDF exactly, and hold all other lines
        # until a separately validated settlement adapter is available.
        if dist != "ridge_nb2" and line % 1 != 0.5:
            raise OfflinePropInputError("OFFLINE_PROP_SETTLEMENT_LINE_UNSUPPORTED")

        linear_eta = float(m_cfg["intercept"])
        for feat in m_cfg["active_features"]:
            raw_val = features.get(feat)
            if raw_val is None:
                if require_complete_features:
                    raise OfflinePropInputError(f"OFFLINE_PROP_MISSING_INPUT:{feat}")
                val = float(m_cfg["impute_medians"][feat])
            else:
                val = float(raw_val)
            z = (val - float(m_cfg["scaler_mean"][feat])) / max(float(m_cfg["scaler_scale"][feat]), 1e-8)
            linear_eta += z * float(m_cfg["std_coefs"][feat])

        _finite_input(linear_eta, "linear_predictor")
        mu = max(0.05, linear_eta)

        if dist == "ridge_nb2":
            alpha = float(m_cfg.get("nb2_alpha", 0.0))
            eff_sigma = math.sqrt(mu + alpha * (mu ** 2))
            is_whole = abs(line - round(line)) < 1e-9
            k_floor = int(math.floor(line))
            if alpha <= 1e-4:
                p_over = float(1.0 - poisson.cdf(k_floor, mu))
                p_push = float(poisson.pmf(k_floor, mu)) if is_whole else 0.0
            else:
                r = 1.0 / alpha
                p_nb = r / (r + mu)
                p_over = float(1.0 - nbinom.cdf(k_floor, r, p_nb))
                p_push = float(nbinom.pmf(k_floor, r, p_nb)) if is_whole else 0.0
            p_under = max(0.0, 1.0 - p_over - p_push)
        elif dist == "ridge_gamma":
            eff_sigma = math.sqrt(
                max(float(m_cfg["var_floor"]), float(m_cfg["var_b0"]) + float(m_cfg["var_b1"]) * mu)
            )
            var_s = max(eff_sigma ** 2, 1e-4)
            k = (mu ** 2) / var_s
            theta = var_s / mu
            p_over = float(1.0 - gamma.cdf(line, a=k, scale=theta))
            p_push = 0.0
            p_under = 1.0 - p_over
        else:
            eff_sigma = math.sqrt(
                max(float(m_cfg["var_floor"]), float(m_cfg["var_b0"]) + float(m_cfg["var_b1"]) * mu)
            )
            p_over = float(1.0 - norm.cdf((line - mu) / max(eff_sigma, 1e-6)))
            p_push = 0.0
            p_under = 1.0 - p_over

        denom = max(p_over + p_under, 1e-6)
        return PropScoreResult(
            sport=sport,
            market=market,
            line=line,
            projected_mean=round(mu, 3),
            eff_sigma=round(eff_sigma, 3),
            distribution=dist,
            p_over=round(p_over, 5),
            p_under=round(p_under, 5),
            p_push=round(p_push, 5),
            fair_over_odds=prob_to_american(p_over / denom),
            fair_under_odds=prob_to_american(p_under / denom),
            gate_status=m_cfg["status"],
            artifact_run_id=art["source_run_id"],
            can_execute=False,
            terminal_authority="V17_TERMINAL_REDUCER",
        )
