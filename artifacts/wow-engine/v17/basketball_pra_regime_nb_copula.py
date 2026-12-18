"""Research-only role-regime mixture with correlated negative-binomial marginals.

Consumes an immutable, caller-fitted artifact. It does not fit the artifact,
infer regime weights from market odds, calibrate probabilities, or promote a
specialist. Integer-line push mass is explicit.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
from math import isfinite
import os
from typing import Any

import numpy as np
from scipy.stats import nbinom, norm

CAN_EXECUTE = False
VERSION = "WOW_BASKETBALL_PRA_REGIME_NB_COPULA_V1"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
COMPONENTS = ("PTS", "REB", "AST")
MIN_SIMULATION_COUNT = 10_000
MAX_SIMULATION_COUNT = 250_000
MAX_COMPONENT_DRAW = 10_000
ALLOWED_OPPORTUNITY_ADJUSTMENT_KINDS = frozenset({
    "BLOWOUT_SHIFT",
    "INJURY_RETURN",
    "MINUTES_SHIFT",
    "REGIME_WEIGHT_SHIFT",
    "ROTATION_UNCERTAINTY",
    "STARTER_BENCH_TRANSITION",
    "TEAMMATE_ABSENCE",
    "TRADE_TEAM_DEBUT",
    "USAGE_REDISTRIBUTION",
})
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


_VERIFIER_SEAL = object()
EVIDENCE_HMAC_KEY_ENV_VAR = "WOW_V17_BASKETBALL_EVIDENCE_HMAC_KEY"
TRUSTED_STORE_AUTHORITIES = frozenset({
    "SUPABASE_IMMUTABLE_EVIDENCE_STORE",
    "WOW_V17_TRUSTED_EVIDENCE_STORE",
})


def _resolve_server_evidence_hmac_key() -> bytes | None:
    """Resolve server-owned durable HMAC key from protected environment."""
    raw = os.environ.get(EVIDENCE_HMAC_KEY_ENV_VAR, "").strip()
    if len(raw.encode("utf-8")) < 16:
        return None
    return raw.encode("utf-8")


def _strict_no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("DUPLICATE_JSON_KEY")
        out[k] = v
    return out


def _strict_json_loads(raw_text: str) -> Any:
    return json.loads(raw_text, object_pairs_hook=_strict_no_duplicate_pairs)


def _canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        dict(payload), sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


@dataclass(frozen=True)
class TrustedEvidenceRecord:
    evidence_kind: str
    evidence_sha256: str
    source_id: str
    verification_status: str
    source_use_authorized: bool
    raw_bytes: bytes
    attestation_mac: str


class TrustedEvidenceStore:
    """Server-owned authenticated read-only evidence verification boundary.

    Caller-supplied raw bytes or dicts with self-consistent SHA-256 digests and
    PASS assertions are never trusted on their own; evidence must be independently
    retrieved and HMAC-verified against this sealed store.
    """

    def __init__(self, *, hmac_key: bytes, store_authority: str) -> None:
        if not isinstance(hmac_key, (bytes, bytearray)) or len(hmac_key) < 16:
            raise ValueError("TRUSTED_STORE_HMAC_KEY_INVALID")
        authority = str(store_authority or "").strip()
        if not authority or authority not in TRUSTED_STORE_AUTHORITIES:
            raise ValueError("TRUSTED_STORE_AUTHORITY_INVALID")
        self._seal = _VERIFIER_SEAL
        self._hmac_key = bytes(hmac_key)
        self._store_authority = authority
        self._records: dict[tuple[str, str], TrustedEvidenceRecord] = {}

    @classmethod
    def from_server_env(
        cls,
        *,
        store_authority: str = "WOW_V17_TRUSTED_EVIDENCE_STORE",
    ) -> "TrustedEvidenceStore":
        """Construct a sealed store bound strictly to the server-owned protected env key."""
        server_key = _resolve_server_evidence_hmac_key()
        if server_key is None:
            raise ValueError("TRUSTED_STORE_SERVER_KEY_MISSING")
        return cls(hmac_key=server_key, store_authority=store_authority)

    @property
    def store_authority(self) -> str:
        return self._store_authority

    def _compute_mac(
        self,
        *,
        evidence_kind: str,
        evidence_sha256: str,
        source_id: str,
        verification_status: str,
        source_use_authorized: bool,
        raw_bytes: bytes,
    ) -> str:
        msg = b"|".join([
            self._store_authority.encode("utf-8"),
            evidence_kind.encode("utf-8"),
            evidence_sha256.encode("utf-8"),
            source_id.encode("utf-8"),
            verification_status.encode("utf-8"),
            b"1" if source_use_authorized else b"0",
            raw_bytes,
        ])
        return hmac.new(self._hmac_key, msg, sha256).hexdigest()

    def register_verified_evidence(
        self,
        evidence_kind: str,
        evidence: Mapping[str, Any] | bytes | bytearray,
        *,
        source_id: str,
        verification_status: str = "PASS",
        source_use_authorized: bool = True,
    ) -> str:
        kind = str(evidence_kind or "").strip().upper()
        if kind not in {"OPPORTUNITY_ADJUSTMENT", "REGIME_RATE"}:
            raise ValueError("TRUSTED_EVIDENCE_KIND_INVALID")
        src = str(source_id or "").strip()
        if not src:
            raise ValueError("TRUSTED_EVIDENCE_SOURCE_ID_MISSING")
        if isinstance(evidence, (bytes, bytearray)):
            raw_bytes = bytes(evidence)
            decoded = _strict_json_loads(raw_bytes.decode("utf-8"))
        elif isinstance(evidence, Mapping):
            raw_bytes = _canonical_json_bytes(evidence)
            decoded = _strict_json_loads(raw_bytes.decode("utf-8"))
        else:
            raise ValueError("TRUSTED_EVIDENCE_INVALID")
        if not isinstance(decoded, dict) or len(decoded) == 0:
            raise ValueError("TRUSTED_EVIDENCE_EMPTY")
        if str(decoded.get("source_id") or "").strip() != src:
            raise ValueError("TRUSTED_EVIDENCE_SOURCE_ID_MISMATCH")
        if decoded.get("verification_status") != verification_status:
            raise ValueError("TRUSTED_EVIDENCE_STATUS_MISMATCH")
        if decoded.get("source_use_authorized") is not source_use_authorized:
            raise ValueError("TRUSTED_EVIDENCE_AUTHORIZATION_MISMATCH")
        digest = sha256(raw_bytes).hexdigest()
        mac = self._compute_mac(
            evidence_kind=kind,
            evidence_sha256=digest,
            source_id=src,
            verification_status=verification_status,
            source_use_authorized=source_use_authorized,
            raw_bytes=raw_bytes,
        )
        record = TrustedEvidenceRecord(
            evidence_kind=kind,
            evidence_sha256=digest,
            source_id=src,
            verification_status=verification_status,
            source_use_authorized=source_use_authorized,
            raw_bytes=raw_bytes,
            attestation_mac=mac,
        )
        key = (kind, digest)
        if key in self._records:
            existing = self._records[key]
            if existing.raw_bytes != raw_bytes or existing.attestation_mac != mac:
                raise ValueError("TRUSTED_EVIDENCE_CONFLICT")
            return digest
        self._records[key] = record
        return digest

    def retrieve_verified_evidence(
        self,
        evidence_sha256: Any,
        *,
        expected_kind: str,
    ) -> dict[str, Any] | None:
        if not _is_sha256(evidence_sha256):
            return None
        kind = str(expected_kind or "").strip().upper()
        record = self._records.get((kind, str(evidence_sha256)))
        if record is None:
            return None
        if sha256(record.raw_bytes).hexdigest() != record.evidence_sha256:
            return None
        expected_mac = self._compute_mac(
            evidence_kind=record.evidence_kind,
            evidence_sha256=record.evidence_sha256,
            source_id=record.source_id,
            verification_status=record.verification_status,
            source_use_authorized=record.source_use_authorized,
            raw_bytes=record.raw_bytes,
        )
        if not hmac.compare_digest(expected_mac, record.attestation_mac):
            return None
        if record.verification_status != "PASS" or record.source_use_authorized is not True:
            return None
        try:
            decoded = _strict_json_loads(record.raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return None
        if not isinstance(decoded, dict) or len(decoded) == 0:
            return None
        if (str(decoded.get("source_id") or "").strip() != record.source_id
                or decoded.get("verification_status") != "PASS"
                or decoded.get("source_use_authorized") is not True):
            return None
        return decoded


def _is_sealed_verifier(verifier: Any) -> bool:
    if not (isinstance(verifier, TrustedEvidenceStore) and getattr(verifier, "_seal", None) is _VERIFIER_SEAL):
        return False
    if verifier.store_authority not in TRUSTED_STORE_AUTHORITIES:
        return False
    server_key = _resolve_server_evidence_hmac_key()
    if server_key is None:
        return False
    return hmac.compare_digest(verifier._hmac_key, server_key)


def _parse_and_verify_bound_evidence(
    expected_sha256: Any,
    *,
    evidence_bytes: Any = None,
    evidence_payload: Any = None,
) -> dict[str, Any] | None:
    """Cryptographically bind expected SHA-256 and reject ambiguous dual representations."""
    if not _is_sha256(expected_sha256):
        return None
    if evidence_bytes is not None and evidence_payload is not None:
        raise ValueError("AMBIGUOUS_EVIDENCE_REPRESENTATION")
    if evidence_bytes is not None:
        if not isinstance(evidence_bytes, (bytes, bytearray)) or len(evidence_bytes) == 0:
            return None
        raw_bytes = bytes(evidence_bytes)
        if sha256(raw_bytes).hexdigest() != expected_sha256:
            return None
        try:
            decoded = _strict_json_loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            if str(exc) == "DUPLICATE_JSON_KEY":
                raise
            return None
        if not isinstance(decoded, dict) or len(decoded) == 0:
            return None
        return decoded
    if evidence_payload is not None:
        if not isinstance(evidence_payload, Mapping) or len(evidence_payload) == 0:
            return None
        try:
            encoded = _canonical_json_bytes(evidence_payload)
        except (TypeError, ValueError):
            return None
        if sha256(encoded).hexdigest() != expected_sha256:
            return None
        return _strict_json_loads(encoded.decode("utf-8"))
    return None


def _verify_bound_evidence_digest(
    expected_sha256: Any,
    *,
    evidence_bytes: Any = None,
    evidence_payload: Any = None,
) -> bool:
    """Cryptographically bind expected SHA-256 to actual immutable evidence bytes or payload."""
    return (
        _parse_and_verify_bound_evidence(
            expected_sha256,
            evidence_bytes=evidence_bytes,
            evidence_payload=evidence_payload,
        )
        is not None
    )


def _float_close(a: float, b: float, *, tol: float = 1e-12) -> bool:
    return isfinite(a) and isfinite(b) and abs(a - b) <= tol


def _validate_bound_opp_scalar(
    opp_adj: Mapping[str, Any],
    evidence: Mapping[str, Any],
    field: str,
    *,
    minimum: float,
    maximum: float,
) -> float | None:
    raw = opp_adj.get(field)
    ev_raw = evidence.get(field)
    if raw is None and ev_raw is None:
        return None
    if raw is None or ev_raw is None:
        raise ValueError("OPPORTUNITY_EVIDENCE_VALUE_MISMATCH")
    val = _number(raw, minimum=minimum, maximum=maximum)
    ev_val = _number(ev_raw, minimum=minimum, maximum=maximum)
    if not _float_close(val, ev_val):
        raise ValueError("OPPORTUNITY_EVIDENCE_VALUE_MISMATCH")
    return val


def _validate_bound_opp_mapping(
    opp_adj: Mapping[str, Any],
    evidence: Mapping[str, Any],
    field: str,
    keys: Sequence[str],
    *,
    minimum: float,
    maximum: float,
    default: float | None = None,
) -> dict[str, float] | None:
    raw = opp_adj.get(field)
    ev_raw = evidence.get(field)
    if raw is None and ev_raw is None:
        return None
    if not isinstance(raw, Mapping) or not isinstance(ev_raw, Mapping):
        raise ValueError("OPPORTUNITY_EVIDENCE_VALUE_MISMATCH")
    allowed_keys = set(keys)
    if not set(raw.keys()).issubset(allowed_keys) or not set(ev_raw.keys()).issubset(allowed_keys):
        raise ValueError("OPPORTUNITY_EVIDENCE_VALUE_MISMATCH")
    result: dict[str, float] = {}
    for k in keys:
        rv = raw.get(k, default) if default is not None else raw.get(k)
        ev_v = ev_raw.get(k, default) if default is not None else ev_raw.get(k)
        if rv is None or ev_v is None:
            raise ValueError("OPPORTUNITY_EVIDENCE_VALUE_MISMATCH")
        fv = _number(rv, minimum=minimum, maximum=maximum)
        fev = _number(ev_v, minimum=minimum, maximum=maximum)
        if not _float_close(fv, fev):
            raise ValueError("OPPORTUNITY_EVIDENCE_VALUE_MISMATCH")
        result[k] = fv
    return result


def artifact_digest(artifact: Mapping[str, Any]) -> str:
    payload = dict(artifact)
    payload.pop("artifact_sha256", None)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return sha256(encoded).hexdigest()


def _validate_regime(
    regime: Mapping[str, Any],
    *,
    sport: str,
    player_id: str,
    role: str,
    decision_as_of: datetime | None = None,
    evidence_verifier: TrustedEvidenceStore | None = None,
):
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
        rate_source_id = str(regime.get("rate_source_id") or "").strip()
        rate_sha = regime.get("rate_artifact_sha256")
        if (not rate_source_id
                or not _is_sha256(rate_sha)
                or regime.get("rate_verification_status") != "PASS"):
            raise ValueError("REGIME_RATE_PROVENANCE_MISSING")
        inline_bytes = regime.get("rate_evidence_bytes")
        inline_payload = regime.get("rate_evidence_payload")
        if inline_bytes is not None and inline_payload is not None:
            raise ValueError("REGIME_RATE_EVIDENCE_AMBIGUOUS_REPRESENTATION")
        if not _is_sealed_verifier(evidence_verifier):
            raise ValueError("REGIME_RATE_VERIFIER_UNAVAILABLE")
        rate_evidence = evidence_verifier.retrieve_verified_evidence(
            rate_sha, expected_kind="REGIME_RATE"
        )
        if rate_evidence is None:
            raise ValueError("REGIME_RATE_EVIDENCE_UNAUTHENTICATED")
        if inline_bytes is not None or inline_payload is not None:
            try:
                inline_parsed = _parse_and_verify_bound_evidence(
                    rate_sha,
                    evidence_bytes=inline_bytes,
                    evidence_payload=inline_payload,
                )
            except ValueError as exc:
                if str(exc) == "DUPLICATE_JSON_KEY":
                    raise ValueError("REGIME_RATE_EVIDENCE_DUPLICATE_KEYS") from exc
                raise ValueError("REGIME_RATE_EVIDENCE_AMBIGUOUS_REPRESENTATION") from exc
            if inline_parsed is None or _canonical_json_bytes(inline_parsed) != _canonical_json_bytes(rate_evidence):
                raise ValueError("REGIME_RATE_DIGEST_MISMATCH")
        rate_cutoff = _utc(regime.get("rate_fit_cutoff_utc"))
        if decision_as_of is not None and rate_cutoff > decision_as_of:
            raise ValueError("REGIME_RATE_FUTURE_CUTOFF")
        ev_sport = str(rate_evidence.get("sport") or "").strip().upper()
        if not ev_sport or ev_sport != sport:
            raise ValueError("REGIME_RATE_EVIDENCE_SPORT_MISMATCH")
        if (str(rate_evidence.get("source_id") or "").strip() != rate_source_id
                or rate_evidence.get("verification_status") != "PASS"
                or rate_evidence.get("source_use_authorized") is not True):
            raise ValueError("REGIME_RATE_PROVENANCE_MISMATCH")
        if (str(rate_evidence.get("player_id") or "").strip() != player_id
                or str(rate_evidence.get("role") or "").strip().upper() != role
                or str(rate_evidence.get("regime") or "").strip() != name):
            raise ValueError("REGIME_RATE_EVIDENCE_IDENTITY_MISMATCH")
        ev_cutoff = _utc(rate_evidence.get("rate_fit_cutoff_utc"))
        if ev_cutoff != rate_cutoff:
            raise ValueError("REGIME_RATE_EVIDENCE_CHRONOLOGY_MISMATCH")
        ev_rates = rate_evidence.get("component_rates_per_minute")
        if (not isinstance(ev_rates, Mapping)
                or set(rates_raw.keys()) != set(COMPONENTS)
                or set(ev_rates.keys()) != set(COMPONENTS)):
            raise ValueError("REGIME_RATE_EVIDENCE_MISMATCH")
        rates_list: list[float] = []
        for key in COMPONENTS:
            r_val = _number(rates_raw.get(key), minimum=0.0)
            ev_val = _number(ev_rates.get(key), minimum=0.0)
            if not _float_close(r_val, ev_val):
                raise ValueError("REGIME_RATE_EVIDENCE_MISMATCH")
            rates_list.append(r_val)
        rates = np.asarray(rates_list, dtype=float)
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
    candidate: Mapping[str, Any],
    *,
    simulation_count: int = 50_000,
    seed: int = 17,
    evidence_verifier: TrustedEvidenceStore | None = None,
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
        if isinstance(simulation_count, bool) or not isinstance(simulation_count, int) or simulation_count < MIN_SIMULATION_COUNT:
            raise ValueError("SIMULATION_COUNT_BELOW_RESEARCH_MINIMUM")
        if simulation_count > MAX_SIMULATION_COUNT:
            raise ValueError("SIMULATION_COUNT_ABOVE_RESEARCH_MAXIMUM")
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
        regimes = [
            _validate_regime(
                row,
                sport=sport,
                player_id=player_id,
                role=role,
                decision_as_of=as_of,
                evidence_verifier=evidence_verifier,
            )
            for row in regimes_raw if isinstance(row, Mapping)
        ]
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
            if adj_kind not in ALLOWED_OPPORTUNITY_ADJUSTMENT_KINDS:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_ADJUSTMENT_KIND_UNSUPPORTED",
                    simulation_count=simulation_count, seed=seed,
                )
            if opp_adj.get("evidence_bytes") is not None and opp_adj.get("evidence_payload") is not None:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_AMBIGUOUS_REPRESENTATION",
                    simulation_count=simulation_count, seed=seed,
                )
            opp_source_id = str(opp_adj.get("source_id") or "").strip()
            provenance_ok = (
                bool(opp_source_id)
                and opp_adj.get("verification_status") == "PASS"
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
            if not _is_sealed_verifier(evidence_verifier):
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_VERIFIER_UNAVAILABLE",
                    simulation_count=simulation_count, seed=seed,
                )
            opp_evidence = evidence_verifier.retrieve_verified_evidence(
                opp_adj.get("evidence_sha256"),
                expected_kind="OPPORTUNITY_ADJUSTMENT",
            )
            if opp_evidence is None:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_UNAUTHENTICATED",
                    simulation_count=simulation_count, seed=seed,
                )
            if opp_adj.get("evidence_bytes") is not None or opp_adj.get("evidence_payload") is not None:
                try:
                    inline_opp = _parse_and_verify_bound_evidence(
                        opp_adj.get("evidence_sha256"),
                        evidence_bytes=opp_adj.get("evidence_bytes"),
                        evidence_payload=opp_adj.get("evidence_payload"),
                    )
                except ValueError as exc:
                    blocker = (
                        "OPPORTUNITY_EVIDENCE_DUPLICATE_KEYS"
                        if str(exc) == "DUPLICATE_JSON_KEY"
                        else "OPPORTUNITY_EVIDENCE_AMBIGUOUS_REPRESENTATION"
                    )
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker=blocker,
                        simulation_count=simulation_count, seed=seed,
                    )
                if inline_opp is None or _canonical_json_bytes(inline_opp) != _canonical_json_bytes(opp_evidence):
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker="OPPORTUNITY_EVIDENCE_BYTES_OR_DIGEST_MISMATCH",
                        simulation_count=simulation_count, seed=seed,
                    )
            ev_sport = str(opp_evidence.get("sport") or "").strip().upper()
            adj_sport = str(opp_adj.get("sport") or "").strip().upper() if "sport" in opp_adj else sport
            if not ev_sport or ev_sport != sport or adj_sport != sport:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_SPORT_MISMATCH",
                    simulation_count=simulation_count, seed=seed,
                )
            if (str(opp_evidence.get("source_id") or "").strip() != opp_source_id
                    or opp_evidence.get("verification_status") != "PASS"
                    or opp_evidence.get("source_use_authorized") is not True):
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_PROVENANCE_MISMATCH",
                    simulation_count=simulation_count, seed=seed,
                )
            if (str(opp_evidence.get("event_id") or "").strip() != event_id
                    or str(opp_evidence.get("player_id") or "").strip() != player_id
                    or str(opp_evidence.get("role") or "").strip().upper() != role
                    or str(opp_evidence.get("kind") or "").strip().upper() != adj_kind):
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_IDENTITY_MISMATCH",
                    simulation_count=simulation_count, seed=seed,
                )
            try:
                obs_at = _utc(opp_adj.get("observed_at_utc"))
                avail_at = _utc(opp_adj.get("available_at_utc"))
                ev_obs_at = _utc(opp_evidence.get("observed_at_utc"))
                ev_avail_at = _utc(opp_evidence.get("available_at_utc"))
            except ValueError:
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_FUTURE_OR_INVALID_CHRONOLOGY",
                    simulation_count=simulation_count, seed=seed,
                )
            if not (obs_at == ev_obs_at and avail_at == ev_avail_at and obs_at <= avail_at <= as_of):
                return _opportunity_hold_receipt(
                    sport=sport, event_id=event_id, player_id=player_id, role=role,
                    stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                    blocker="OPPORTUNITY_EVIDENCE_FUTURE_OR_INVALID_CHRONOLOGY",
                    simulation_count=simulation_count, seed=seed,
                )
            if opp_adj.get("regime_weights_override") is not None or opp_evidence.get("regime_weights_override") is not None:
                try:
                    bound_override = _validate_bound_opp_mapping(
                        opp_adj,
                        opp_evidence,
                        "regime_weights_override",
                        [row[0] for row in regimes],
                        minimum=0.0,
                        maximum=1.0,
                    )
                except ValueError as exc:
                    blocker = (
                        "OPPORTUNITY_EVIDENCE_VALUE_MISMATCH"
                        if str(exc) == "OPPORTUNITY_EVIDENCE_VALUE_MISMATCH"
                        else "OPPORTUNITY_REGIME_WEIGHT_OVERRIDE_INVALID"
                    )
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker=blocker,
                        simulation_count=simulation_count, seed=seed,
                    )
                override_weights = np.asarray(
                    [bound_override[row[0]] for row in regimes],
                    dtype=float,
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
                opp_adj.get(k) is not None or opp_evidence.get(k) is not None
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
            if adj_kind == "TRADE_TEAM_DEBUT":
                if (opp_adj.get("team_transition_cohort_verified") is not True
                        or opp_evidence.get("team_transition_cohort_verified") is not True):
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker="TRADE_DEBUT_TRANSITION_UNSUPPORTED",
                        simulation_count=simulation_count, seed=seed,
                    )
            try:
                bound_scale = _validate_bound_opp_scalar(
                    opp_adj, opp_evidence, "expected_minutes_scale", minimum=0.05, maximum=2.5
                )
                if bound_scale is not None:
                    minutes_scale_override = bound_scale
                    applied_opportunity_factors.append("MINUTES_SCALE")
                bound_delta = _validate_bound_opp_scalar(
                    opp_adj, opp_evidence, "expected_minutes_delta", minimum=-40.0, maximum=40.0
                )
                if bound_delta is not None:
                    minutes_delta_override = bound_delta
                    applied_opportunity_factors.append("MINUTES_DELTA")
                bound_rot_std = _validate_bound_opp_scalar(
                    opp_adj, opp_evidence, "rotation_uncertainty_std", minimum=0.0, maximum=20.0
                )
                if bound_rot_std is not None:
                    extra_minutes_std = bound_rot_std
                    applied_opportunity_factors.append("ROTATION_UNCERTAINTY")
                bound_um = _validate_bound_opp_mapping(
                    opp_adj, opp_evidence, "usage_multipliers", COMPONENTS, minimum=0.1, maximum=3.0, default=1.0
                )
                if bound_um is not None:
                    usage_multipliers = np.asarray([bound_um[key] for key in COMPONENTS], dtype=float)
                    applied_opportunity_factors.append("USAGE_REDISTRIBUTION")
            except ValueError as exc:
                if str(exc) == "OPPORTUNITY_EVIDENCE_VALUE_MISMATCH":
                    return _opportunity_hold_receipt(
                        sport=sport, event_id=event_id, player_id=player_id, role=role,
                        stat=stat, line=line, direction=direction, expected_digest=expected_digest,
                        blocker="OPPORTUNITY_EVIDENCE_VALUE_MISMATCH",
                        simulation_count=simulation_count, seed=seed,
                    )
                raise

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
                        if np.any(vals < 0.0) or np.any(vals > MAX_COMPONENT_DRAW):
                            raise ValueError("NEGATIVE_BINOMIAL_DRAW_OVERFLOW")
                        draws[positive, component_index] = vals.astype(np.int64)
                else:
                    mu = float(eff_means[component_index])
                    if mu > 0:
                        probability = shape / (shape + mu)
                        values = nbinom.ppf(uniforms[:, component_index], shape, probability)
                        if not np.isfinite(values).all():
                            raise ValueError("NEGATIVE_BINOMIAL_DRAW_INVALID")
                        if np.any(values < 0.0) or np.any(values > MAX_COMPONENT_DRAW):
                            raise ValueError("NEGATIVE_BINOMIAL_DRAW_OVERFLOW")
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
