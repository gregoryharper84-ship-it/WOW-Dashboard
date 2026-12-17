"""Research-only role-regime mixture with correlated negative-binomial marginals.

Consumes an immutable, caller-fitted artifact. It does not fit the artifact,
infer regime weights from market odds, calibrate probabilities, or promote a
specialist. Integer-line push mass is explicit.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from typing import Any

import numpy as np
from scipy.stats import nbinom, norm

CAN_EXECUTE = False
VERSION = "WOW_BASKETBALL_PRA_REGIME_NB_COPULA_V1"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
COMPONENTS = ("PTS", "REB", "AST")
STAT_COMPONENTS = {
    "PTS": ("PTS",), "POINTS": ("PTS",),
    "REB": ("REB",), "REBOUNDS": ("REB",),
    "AST": ("AST",), "ASSISTS": ("AST",),
    "PRA": ("PTS", "REB", "AST"),
}


class BasketballPraDistributionError(ValueError):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _utc(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("TIMESTAMP_INVALID")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("TIMESTAMP_INVALID")
    return parsed.astimezone(timezone.utc)


def _number(value: Any, *, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool):
        raise ValueError("NUMERIC_INVALID")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("NUMERIC_INVALID") from exc
    if not isfinite(result):
        raise ValueError("NUMERIC_INVALID")
    if minimum is not None and result < minimum:
        raise ValueError("NUMERIC_BELOW_MINIMUM")
    if maximum is not None and result > maximum:
        raise ValueError("NUMERIC_ABOVE_MAXIMUM")
    return result


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        char in "0123456789abcdef" for char in value
    )


def _verify_bound_evidence_digest(
    expected_sha256: Any,
    *,
    evidence_bytes: Any = None,
    evidence_payload: Any = None,
) -> bool:
    """Cryptographically bind expected SHA-256 to actual immutable evidence bytes or payload."""
    if not _is_sha256(expected_sha256):
        return False
    if evidence_bytes is not None:
        if not isinstance(evidence_bytes, (bytes, bytearray)) or len(evidence_bytes) == 0:
            return False
        return sha256(bytes(evidence_bytes)).hexdigest() == expected_sha256
    if evidence_payload is not None:
        if not isinstance(evidence_payload, Mapping) or len(evidence_payload) == 0:
            return False
        encoded = json.dumps(
            dict(evidence_payload), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return sha256(encoded).hexdigest() == expected_sha256
    return False


def artifact_digest(artifact: Mapping[str, Any]) -> str:
    payload = dict(artifact)
    payload.pop("artifact_sha256", None)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return sha256(encoded).hexdigest()


def _validate_regime(regime: Mapping[str, Any], *, role: str, decision_as_of: datetime | None = None):
    name = str(regime.get("name") or "").strip()
    if not name or str(regime.get("role") or "").upper() != role:
        raise ValueError("REGIME_ROLE_OR_NAME_INVALID")
    weight = _number(regime.get("weight"), minimum=0.0, maximum=1.0)
    minutes = _number(regime.get("minutes_mean"), minimum=0.01, maximum=70.0)
    minutes_std = _number(regime.get("minutes_std", 0.0), minimum=0.0, maximum=25.0)
    if (not str(regime.get("weight_source_id") or "").strip()
            or not _is_sha256(regime.get("weight_artifact_sha256"))
            or regime.get("weight_verification_status") != "PASS"):
        raise ValueError("REGIME_WEIGHT_PROVENANCE_MISSING")
    means_raw = regime.get("component_means")
    shapes_raw = regime.get("nb_shape")
    if not isinstance(means_raw, Mapping) or not isinstance(shapes_raw, Mapping):
        raise ValueError("REGIME_MARGINALS_MISSING")
    means = np.asarray([_number(means_raw.get(key), minimum=0.0) for key in COMPONENTS], dtype=float)
    shapes = np.asarray([_number(shapes_raw.get(key), minimum=0.000001) for key in COMPONENTS], dtype=float)
    rates: np.ndarray | None = None
    rates_raw = regime.get("component_rates_per_minute")
    if rates_raw is not None:
        if not isinstance(rates_raw, Mapping):
            raise ValueError("REGIME_RATES_INVALID")
        if (not str(regime.get("rate_source_id") or "").strip()
                or not _is_sha256(regime.get("rate_artifact_sha256"))
                or regime.get("rate_verification_status") != "PASS"):
            raise ValueError("REGIME_RATE_PROVENANCE_MISSING")
        if not _verify_bound_evidence_digest(
            regime.get("rate_artifact_sha256"),
            evidence_bytes=regime.get("rate_evidence_bytes"),
            evidence_payload=regime.get("rate_evidence_payload"),
        ):
            raise ValueError("REGIME_RATE_DIGEST_MISMATCH")
        rate_cutoff = _utc(regime.get("rate_fit_cutoff_utc"))
        if decision_as_of is not None and rate_cutoff > decision_as_of:
            raise ValueError("REGIME_RATE_FUTURE_CUTOFF")
        rates = np.asarray([_number(rates_raw.get(key), minimum=0.0) for key in COMPONENTS], dtype=float)
    corr = np.asarray(regime.get("copula_correlation"), dtype=float)
    if corr.shape != (3, 3) or not np.isfinite(corr).all():
        raise ValueError("COPULA_CORRELATION_INVALID")
    if not np.allclose(corr, corr.T, atol=1e-8) or not np.allclose(np.diag(corr), 1.0, atol=1e-8):
        raise ValueError("COPULA_CORRELATION_NOT_SYMMETRIC")
    np.linalg.cholesky(corr)
    return name, weight, minutes, minutes_std, means, rates, shapes, corr


def _opportunity_hold_receipt(
    *,
    sport: str,
    event_id: str,
    player_id: str,
    role: str,
    stat: str,
    line: float,
    direction: str,
    expected_digest: str,
    blocker: str,
    simulation_count: int,
    seed: int,
) -> dict[str, Any]:
    return {
        "status": "HOLD_OPPORTUNITY_UNSUPPORTED",
        "blocker": blocker,
        "sport": sport,
        "event_id": event_id,
        "player_id": player_id,
        "role": role,
        "stat_type": stat,
        "exact_line": line,
        "direction": direction,
        "model_family": VERSION,
        "simulation_count": simulation_count,
        "seed": seed,
        "P(MORE)": None,
        "P(PUSH)": None,
        "P(LESS)": None,
        "raw_candidate_probability": None,
        "conditional_probability_given_no_push": None,
        "artifact_sha256": expected_digest,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "calibrated_upper_bound": None,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def score_regime_nb_copula_candidate(
    candidate: Mapping[str, Any], *, simulation_count: int = 50_000, seed: int = 17
) -> dict[str, Any]:
    """Sample role-conditioned game regimes, then correlated NB P/R/A outcomes."""
    try:
        if not isinstance(candidate, Mapping):
            raise ValueError("CANDIDATE_INVALID")
        sport = str(candidate.get("sport") or "").upper()
        if sport not in {"NBA", "NCAAB"}:
            raise ValueError("SPORT_UNSUPPORTED")
        event_id = str(candidate.get("event_id") or "").strip()
        player_id = str(candidate.get("player_id") or "").strip()
        role = str(candidate.get("role") or "").upper()
        if not event_id or not player_id or role not in {"STARTER", "BENCH"}:
            raise ValueError("CANDIDATE_IDENTITY_INVALID")
        stat = str(candidate.get("stat_type") or "").upper()
        components = STAT_COMPONENTS.get(stat)
        if components is None:
            raise ValueError("STAT_UNSUPPORTED")
        line = _number(candidate.get("exact_line"), minimum=0.0)
        if abs(line * 2.0 - round(line * 2.0)) > 1e-8:
            raise ValueError("EXACT_LINE_MUST_BE_INTEGER_OR_HALF")
        direction = str(candidate.get("direction") or "").upper()
        if direction not in {"MORE", "LESS"}:
            raise ValueError("DIRECTION_INVALID")
        if isinstance(simulation_count, bool) or not isinstance(simulation_count, int) or simulation_count < 10_000:
            raise ValueError("SIMULATION_COUNT_BELOW_RESEARCH_MINIMUM")
        as_of = _utc(candidate.get("decision_as_of_utc"))
        event_start = _utc(candidate.get("event_start_utc"))
        if not as_of < event_start:
            raise ValueError("CANDIDATE_NOT_PREGAME")
        artifact = candidate.get("artifact")
        if not isinstance(artifact, Mapping):
            raise ValueError("FITTED_ARTIFACT_MISSING")
        if (artifact.get("version") != VERSION or artifact.get("sport") != sport
                or str(artifact.get("player_id") or "") != player_id
                or str(artifact.get("role") or "").upper() != role
                or not _is_sha256(artifact.get("source_snapshot_hash"))
                or artifact.get("source_use_authorized") is not True
                or artifact.get("verification_status") != "PASS"):
            raise ValueError("FITTED_ARTIFACT_IDENTITY_OR_PROVENANCE_INVALID")
        fit_cutoff = _utc(artifact.get("fit_cutoff_utc"))
        if fit_cutoff > as_of:
            raise ValueError("FITTED_ARTIFACT_CUTOFF_AFTER_DECISION")
        expected_digest = artifact_digest(artifact)
        if candidate.get("artifact_sha256") != expected_digest:
            raise ValueError("FITTED_ARTIFACT_DIGEST_MISMATCH")
        regimes_raw = artifact.get("regimes")
        if not isinstance(regimes_raw, Sequence) or isinstance(regimes_raw, (str, bytes)) or len(regimes_raw) < 2:
            raise ValueError("ROLE_REGIME_MIXTURE_INCOMPLETE")
        regimes = [_validate_regime(row, role=role, decision_as_of=as_of) for row in regimes_raw if isinstance(row, Mapping)]
        if len(regimes) != len(regimes_raw):
            raise ValueError("REGIME_ROW_INVALID")
        normalized_names = [row[0].upper() for row in regimes]
        if len(set(normalized_names)) != len(normalized_names):
            raise ValueError("DUPLICATE_REGIME_NAME")
        weights = np.asarray([row[1] for row in regimes], dtype=float)
        if np.any(weights <= 0) or abs(float(weights.sum()) - 1.0) > 1e-6:
            raise ValueError("REGIME_WEIGHTS_INVALID")

        has_empirical_rates = all(row[5] is not None for row in regimes)
        opp_adj = candidate.get("opportunity_adjustment")
        minutes_scale_override: float | None = None
        minutes_delta_override: float = 0.0
        extra_minutes_std: float = 0.0
        usage_multipliers = np.ones(3, dtype=float)
        applied_opportunity_factors: list[str] = []

        if opp_adj is not None:
            if not isinstance(opp_adj, Mapping):
                raise ValueError("OPPORTUNITY_ADJUSTMENT_INVALID")
            adj_kind = str(opp_adj.get("kind") or "").strip().upper()
            provenance_ok = (
                opp_adj.get("verification_status") == "PASS"
                and opp_adj.get("source_use_authorized") is True
                and _is_sha256(opp_adj.get("evidence_sha256"))
            )
            if not provenance_ok:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_ADJUSTMENT_PROVENANCE_UNVERIFIED",
                    simulation_count=simulation_count, seed=seed,
                )
            if not _verify_bound_evidence_digest(
                opp_adj.get("evidence_sha256"),
                evidence_bytes=opp_adj.get("evidence_bytes"),
                evidence_payload=opp_adj.get("evidence_payload"),
            ):
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_BYTES_OR_DIGEST_MISMATCH",
                    simulation_count=simulation_count, seed=seed,
                )
            try:
                obs_at = _utc(opp_adj.get("observed_at_utc"))
                avail_at = _utc(opp_adj.get("available_at_utc"))
            except ValueError:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_FUTURE_OR_INVALID_CHRONOLOGY",
                    simulation_count=simulation_count, seed=seed,
                )
            if not (obs_at <= avail_at <= as_of):
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_FUTURE_OR_INVALID_CHRONOLOGY",
                    simulation_count=simulation_count, seed=seed,
                )
            if opp_adj.get("regime_weights_override") is not None:
                override_map = opp_adj.get("regime_weights_override")
                if not isinstance(override_map, Mapping):
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker="OPPORTUNITY_REGIME_WEIGHT_OVERRIDE_INVALID",
                        simulation_count=simulation_count, seed=seed,
                    )
                try:
                    override_weights = np.asarray(
                        [_number(override_map.get(row[0]), minimum=0.0, maximum=1.0) for row in regimes],
                        dtype=float,
                    )
                except ValueError:
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker="OPPORTUNITY_REGIME_WEIGHT_OVERRIDE_INVALID",
                        simulation_count=simulation_count, seed=seed,
                    )
                if np.any(override_weights <= 0) or abs(float(override_weights.sum()) - 1.0) > 1e-6:
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker="OPPORTUNITY_REGIME_WEIGHT_OVERRIDE_INVALID",
                        simulation_count=simulation_count, seed=seed,
                    )
                weights = override_weights
                applied_opportunity_factors.append("REGIME_WEIGHT_SHIFT")

            needs_rates = any(
                opp_adj.get(k) is not None
                for k in ("expected_minutes_delta", "expected_minutes_scale", "usage_multipliers", "rotation_uncertainty_std")
            ) or adj_kind in {
                "MINUTES_SHIFT", "STARTER_BENCH_TRANSITION", "TEAMMATE_ABSENCE",
                "INJURY_RETURN", "TRADE_TEAM_DEBUT", "USAGE_REDISTRIBUTION",
                "ROTATION_UNCERTAINTY",
            }
            if needs_rates and not has_empirical_rates:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_ADJUSTMENT_UNSUPPORTED_WITHOUT_EMPIRICAL_RATES",
                    simulation_count=simulation_count, seed=seed,
                )
            if adj_kind == "TRADE_TEAM_DEBUT" and opp_adj.get("team_transition_cohort_verified") is not True:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="TRADE_DEBUT_TRANSITION_UNSUPPORTED",
                    simulation_count=simulation_count, seed=seed,
                )
            if opp_adj.get("expected_minutes_scale") is not None:
                minutes_scale_override = _number(opp_adj.get("expected_minutes_scale"), minimum=0.05, maximum=2.5)
                applied_opportunity_factors.append("MINUTES_SCALE")
            if opp_adj.get("expected_minutes_delta") is not None:
                minutes_delta_override = _number(opp_adj.get("expected_minutes_delta"), minimum=-40.0, maximum=40.0)
                applied_opportunity_factors.append("MINUTES_DELTA")
            if opp_adj.get("rotation_uncertainty_std") is not None:
                extra_minutes_std = _number(opp_adj.get("rotation_uncertainty_std"), minimum=0.0, maximum=20.0)
                applied_opportunity_factors.append("ROTATION_UNCERTAINTY")
            if opp_adj.get("usage_multipliers") is not None:
                um = opp_adj.get("usage_multipliers")
                if not isinstance(um, Mapping):
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker="OPPORTUNITY_USAGE_REDISTRIBUTION_UNSUPPORTED",
                        simulation_count=simulation_count, seed=seed,
                    )
                usage_multipliers = np.asarray(
                    [_number(um.get(key, 1.0), minimum=0.1, maximum=3.0) for key in COMPONENTS],
                    dtype=float,
                )
                applied_opportunity_factors.append("USAGE_REDISTRIBUTION")

        rng = np.random.default_rng(seed)
        chosen = rng.choice(len(regimes), size=simulation_count, p=weights)
        totals = np.zeros(simulation_count, dtype=np.int64)
        component_draws = np.zeros((simulation_count, 3), dtype=np.int64)
        regime_counts: dict[str, int] = {}
        weighted_minutes = 0.0
        independent_component_marginals: dict[str, dict[str, float]] = {
            key: {"expected_mean": 0.0} for key in COMPONENTS
        }
        for index, (name, _base_weight, minutes, minutes_std, means, rates, shapes, corr) in enumerate(regimes):
            weight = float(weights[index])
            eff_minutes = float(minutes)
            if minutes_scale_override is not None:
                eff_minutes *= minutes_scale_override
            eff_minutes = max(0.5, min(70.0, eff_minutes + minutes_delta_override))
            eff_std = max(float(minutes_std), extra_minutes_std)
            mask = np.flatnonzero(chosen == index)
            count = int(mask.size)
            regime_counts[name] = count
            weighted_minutes += weight * eff_minutes
            if rates is not None:
                eff_means = rates * eff_minutes * usage_multipliers
            else:
                eff_means = means
            for c_idx, key in enumerate(COMPONENTS):
                independent_component_marginals[key]["expected_mean"] += weight * float(eff_means[c_idx])
            if count == 0:
                continue
            latent = rng.standard_normal((count, 3)) @ np.linalg.cholesky(corr).T
            uniforms = np.clip(norm.cdf(latent), 1e-12, 1.0 - 1e-12)
            draws = np.zeros((count, 3), dtype=np.int64)
            if rates is not None and eff_std > 0.0:
                sim_minutes = np.clip(rng.normal(eff_minutes, eff_std, size=count), 0.5, 70.0)
            else:
                sim_minutes = None
            for component_index in range(3):
                shape = float(shapes[component_index])
                if sim_minutes is not None:
                    mu_vec = rates[component_index] * sim_minutes * usage_multipliers[component_index]
                    positive = mu_vec > 0.0
                    if np.any(positive):
                        prob_vec = shape / (shape + mu_vec[positive])
                        vals = nbinom.ppf(uniforms[positive, component_index], shape, prob_vec)
                        if not np.isfinite(vals).all():
                            raise ValueError("NEGATIVE_BINOMIAL_DRAW_INVALID")
                        draws[positive, component_index] = vals.astype(np.int64)
                else:
                    mu = float(eff_means[component_index])
                    if mu > 0:
                        probability = shape / (shape + mu)
                        values = nbinom.ppf(uniforms[:, component_index], shape, probability)
                        if not np.isfinite(values).all():
                            raise ValueError("NEGATIVE_BINOMIAL_DRAW_INVALID")
                        draws[:, component_index] = values.astype(np.int64)
            component_draws[mask] = draws
            if stat == "PRA":
                totals[mask] = draws.sum(axis=1)
            else:
                totals[mask] = draws[:, COMPONENTS.index(components[0])]
        if sum(regime_counts.values()) != simulation_count:
            raise ValueError("SIMULATION_COUNT_CONSERVATION_VIOLATED")
        p_more = float(np.mean(totals > line))
        p_push = float(np.mean(totals == line))
        p_less = float(np.mean(totals < line))
        selected = p_more if direction == "MORE" else p_less
        non_push = 1.0 - p_push
        for c_idx, key in enumerate(COMPONENTS):
            independent_component_marginals[key]["simulated_mean"] = float(np.mean(component_draws[:, c_idx]))
            independent_component_marginals[key]["simulated_std"] = float(np.std(component_draws[:, c_idx]))
        return {
            "status": "RESEARCH_ONLY_UNCALIBRATED", "sport": sport,
            "event_id": event_id, "player_id": player_id, "role": role,
            "stat_type": stat, "exact_line": line, "direction": direction,
            "model_family": VERSION, "simulation_count": simulation_count, "seed": seed,
            "opportunity_parameterization_mode": (
                "EMPIRICAL_PER_MINUTE_RATES" if has_empirical_rates else "CALLER_FITTED_FIXED_MARGINALS"
            ),
            "applied_opportunity_factors": applied_opportunity_factors,
            "independent_component_marginals": independent_component_marginals,
            "P(MORE)": p_more, "P(PUSH)": p_push, "P(LESS)": p_less,
            "raw_candidate_probability": selected,
            "conditional_probability_given_no_push": selected / non_push if non_push > 0 else None,
            "simulated_mean": float(np.mean(totals)), "simulated_std": float(np.std(totals)),
            "simulated_p10": float(np.quantile(totals, 0.10)),
            "simulated_p50": float(np.quantile(totals, 0.50)),
            "simulated_p90": float(np.quantile(totals, 0.90)),
            "simulated_component_means": {
                key: float(np.mean(component_draws[:, index])) for index, key in enumerate(COMPONENTS)
            },
            "weighted_minutes_mean": weighted_minutes, "regime_counts": regime_counts,
            "artifact_sha256": expected_digest, "calibrated_probability": None,
            "calibrated_lower_bound": None, "calibrated_upper_bound": None,
            "probability_publishable": False, "rank_eligible": False,
            "can_execute": False, "terminal_authority": TERMINAL_AUTHORITY,
        }
    except (ValueError, TypeError, KeyError, OverflowError, np.linalg.LinAlgError) as exc:
        code = exc.code if isinstance(exc, BasketballPraDistributionError) else str(exc)
        raise BasketballPraDistributionError(code or "REGIME_NB_COPULA_INVALID") from exc


def discrete_distribution_metrics(
    pmf: Sequence[float], *, actual_count: int, randomized_uniform: float
) -> dict[str, Any]:
    """Count-PMF CRPS and randomized discrete PIT for untouched holdout grading."""
    if not isinstance(pmf, Sequence) or isinstance(pmf, (str, bytes)) or not pmf:
        raise BasketballPraDistributionError("DISCRETE_PMF_INVALID")
    if isinstance(actual_count, bool) or not isinstance(actual_count, int) or actual_count < 0:
        raise BasketballPraDistributionError("ACTUAL_COUNT_INVALID")
    u = _number(randomized_uniform, minimum=0.0, maximum=1.0)
    probabilities = [_number(value, minimum=0.0, maximum=1.0) for value in pmf]
    if abs(sum(probabilities) - 1.0) > 1e-6:
        raise BasketballPraDistributionError("DISCRETE_PMF_NOT_NORMALIZED")
    cumulative = 0.0
    crps = 0.0
    before_actual = 0.0
    actual_mass = 0.0
    for count, probability in enumerate(probabilities):
        if count < actual_count:
            before_actual += probability
        if count == actual_count:
            actual_mass = probability
        cumulative += probability
        crps += (cumulative - float(count >= actual_count)) ** 2
    if actual_count >= len(probabilities):
        crps += actual_count - len(probabilities)
    return {
        "crps": crps, "randomized_discrete_pit": before_actual + u * actual_mass,
        "support_contains_actual": actual_count < len(probabilities),
        "distribution_status": "SCORED", "research_only": True,
    }


def grade_discrete_outcome(*, actual_count: int, exact_line: float, direction: str) -> dict[str, Any]:
    if isinstance(actual_count, bool) or not isinstance(actual_count, int) or actual_count < 0:
        raise BasketballPraDistributionError("ACTUAL_COUNT_INVALID")
    line = _number(exact_line, minimum=0.0)
    side = str(direction or "").upper()
    if side not in {"MORE", "LESS"}:
        raise BasketballPraDistributionError("DIRECTION_INVALID")
    push = actual_count == line
    margin = actual_count - line if side == "MORE" else line - actual_count
    hit = margin > 0
    return {"hit": hit, "push": push, "signed_margin": margin,
            "fragile_win": bool(hit and margin <= 1.0),
            "fragile_win_threshold": 1.0, "research_only": True}


__all__ = [
    "CAN_EXECUTE", "VERSION", "BasketballPraDistributionError", "artifact_digest",
    "score_regime_nb_copula_candidate", "discrete_distribution_metrics", "grade_discrete_outcome",
]
