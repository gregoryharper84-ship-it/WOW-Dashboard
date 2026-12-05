"""Thin deterministic adapter over existing V17 trainers (WOW-MTCE-001).

Consolidates sport-specific training entrypoints behind one fail-closed contract.
Does not replace native specialists, certify, promote, publish probability, or
enable execution. ``can_execute`` remains false; terminal authority stays with
``V17_TERMINAL_REDUCER``.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from v17.binary_candidate_lifecycle import (
    BinaryCandidate,
    BinaryCandidateError,
    BinaryTrainingRow,
    train_binary_candidate,
)

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TRAINER_VERSION = "V17_UNIVERSAL_INHOUSE_TRAINER_V1"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
DEFAULT_SEED = 17
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

# Route inventory for the 72-hour sprint. Unsupported routes stay typed HOLD.
SUPPORTED_ROUTES: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("NBA", "TEAM_EVENT", "WINNER"),
        ("NBA", "PROP", "POINTS"),
        ("NBA", "PROP", "REBOUNDS"),
        ("NBA", "PROP", "ASSISTS"),
        ("NBA", "PROP", "THREE_POINTERS"),
        ("NBA", "PROP", "PRA"),
        ("NFL", "TEAM_EVENT", "WINNER"),
        ("MLB", "TEAM_EVENT", "WINNER"),
        ("NHL", "TEAM_EVENT", "WINNER"),
        ("NCAAF", "TEAM_EVENT", "WINNER"),
        ("NCAAB", "TEAM_EVENT", "WINNER"),
        ("WNBA", "TEAM_EVENT", "WINNER"),
        ("WNBA", "PROP", "POINTS"),
    }
)

ADAPTER_STATUS: dict[str, str] = {
    "NBA.TEAM_EVENT.WINNER": "OFFLINE_BINARY_LIFECYCLE_OR_NATIVE_FACTORY",
    "NBA.PROP.POINTS": "RESEARCH_BINARY_OVER_UNDER_OR_SCALAR_BRIDGE",
    "NBA.PROP.REBOUNDS": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NBA.PROP.ASSISTS": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NBA.PROP.THREE_POINTERS": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NBA.PROP.PRA": "RESEARCH_BINARY_OVER_UNDER_FIXTURE",
    "NFL.TEAM_EVENT.WINNER": "REGRESSION_PROTECTION_INVENTORIED",
    "MLB.TEAM_EVENT.WINNER": "REGRESSION_PROTECTION_INVENTORIED",
    "NHL.TEAM_EVENT.WINNER": "NATIVE_FACTORY_RECIPE",
    "NCAAF.TEAM_EVENT.WINNER": "INVENTORIED_EVIDENCE_GATED",
    "NCAAB.TEAM_EVENT.WINNER": "INVENTORIED_EVIDENCE_GATED",
    "WNBA.TEAM_EVENT.WINNER": "INVENTORIED_REPLAY_EXISTING",
    "WNBA.PROP.POINTS": "EXISTING_WNBA_PROP_REPLAY_INVENTORIED",
}


@dataclass(frozen=True)
class RouteIdentity:
    sport: str
    surface: str
    market: str
    period: str = "GAME"
    settlement: str = "OFFICIAL_FINAL"

    def key(self) -> str:
        return f"{self.sport}.{self.surface}.{self.market}"

    def as_tuple(self) -> tuple[str, str, str]:
        return (self.sport, self.surface, self.market)


@dataclass(frozen=True)
class TrainRequest:
    route: RouteIdentity
    source_head_sha: str
    seed: int = DEFAULT_SEED
    dataset_pin_sha256: str | None = None
    code_pin_sha256: str | None = None
    seasons: tuple[int, ...] | None = None
    rows: Sequence[Mapping[str, Any]] | None = None
    mode: str = "OFFLINE_RESEARCH"


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def _normalize_route(sport: str, surface: str, market: str) -> RouteIdentity:
    route = RouteIdentity(
        sport=str(sport or "").strip().upper(),
        surface=str(surface or "").strip().upper(),
        market=str(market or "").strip().upper(),
    )
    return route


def _receipt(
    *,
    status: str,
    route: RouteIdentity,
    source_head_sha: str,
    code: str | None = None,
    evidence: Mapping[str, Any] | None = None,
    artifact: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    body = {
        "trainer_version": TRAINER_VERSION,
        "route": asdict(route),
        "route_key": route.key(),
        "adapter_status": ADAPTER_STATUS.get(route.key(), "UNSUPPORTED"),
        "source_head_sha": source_head_sha,
        "status": status,
        "code": code,
        "mode": "CANDIDATE_RESEARCH_ONLY",
        "evidence": dict(evidence or {}),
        "artifact": dict(artifact or {}),
        "certification_status": "NOT_CERTIFIED",
        "independent_review_status": "NOT_PERFORMED",
        "production_acceptance_status": "NOT_PERFORMED",
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    body["receipt_sha256"] = _sha256(body)
    return body


def inventory_adapters() -> dict[str, Any]:
    """Hours 0–6 foundation inventory of reusable trainer adapters."""
    rows = []
    for sport, surface, market in sorted(SUPPORTED_ROUTES):
        key = f"{sport}.{surface}.{market}"
        rows.append(
            {
                "route_key": key,
                "sport": sport,
                "surface": surface,
                "market": market,
                "adapter_status": ADAPTER_STATUS[key],
                "can_execute": False,
            }
        )
    payload = {
        "trainer_version": TRAINER_VERSION,
        "inventory_kind": "UNIVERSAL_INHOUSE_TRAINER_ADAPTERS",
        "routes": rows,
        "unsupported_policy": "TYPED_HOLD_FAIL_CLOSED",
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    payload["inventory_sha256"] = _sha256(payload)
    return payload


def _validate_request(request: TrainRequest) -> str | None:
    sha = str(request.source_head_sha or "").strip().lower()
    if _SHA40.fullmatch(sha) is None:
        return "TRAINER_SOURCE_SHA_INVALID"
    if request.seed != DEFAULT_SEED:
        # Deterministic seed is part of the contract; alternate seeds require
        # explicit governance before they may enter research receipts.
        return "TRAINER_SEED_UNSUPPORTED"
    if request.dataset_pin_sha256 is not None and _SHA256.fullmatch(
        str(request.dataset_pin_sha256).strip().lower()
    ) is None:
        return "TRAINER_DATASET_PIN_INVALID"
    if request.code_pin_sha256 is not None and _SHA256.fullmatch(
        str(request.code_pin_sha256).strip().lower()
    ) is None:
        return "TRAINER_CODE_PIN_INVALID"
    if request.seasons is not None:
        if (
            not isinstance(request.seasons, tuple)
            or not request.seasons
            or any(type(y) is not int or y < 1900 or y > 2200 for y in request.seasons)
            or tuple(sorted(set(request.seasons))) != request.seasons
        ):
            return "TRAINER_SEASONS_INVALID"
    if request.route.as_tuple() not in SUPPORTED_ROUTES:
        return "TRAINER_ROUTE_UNSUPPORTED"
    return None


def _rows_from_mappings(
    rows: Sequence[Mapping[str, Any]],
    *,
    feature_names: Sequence[str],
) -> list[BinaryTrainingRow]:
    out: list[BinaryTrainingRow] = []
    for raw in rows:
        features = {name: float(raw["features"][name]) for name in feature_names}
        out.append(
            BinaryTrainingRow(
                event_id=str(raw["event_id"]),
                event_start_time=str(raw["event_start_time"]),
                feature_as_of=str(raw["feature_as_of"]),
                positive_outcome=bool(raw["positive_outcome"]),
                features=features,
                source_manifest_sha256=str(raw["source_manifest_sha256"]).lower(),
            )
        )
    return out


def build_nba_team_event_research_fixture(
    *,
    n: int = 360,
    seed: int = DEFAULT_SEED,
    season_window: tuple[str, str] = ("2023-10-01", "2026-06-30"),
) -> list[dict[str, Any]]:
    """Deterministic chronological research fixture for NBA TEAM_EVENT offline training.

    This is NOT official pregame evidence and must never be promoted. It proves
    the universal adapter can drive the existing binary lifecycle with pinned
    hashes, chronological splits, and typed inert flags.
    """
    if n < 300:
        raise ValueError("fixture requires n>=300 for binary lifecycle minimum")
    start = datetime(2023, 10, 24, 23, 0, tzinfo=timezone.utc)
    manifest = _sha256(
        {
            "kind": "NBA_TEAM_EVENT_RESEARCH_FIXTURE",
            "n": n,
            "seed": seed,
            "season_window": list(season_window),
            "pregame_claim": False,
        }
    )
    rows: list[dict[str, Any]] = []
    # Simple invertible signal so the research screen can pass without claiming
    # production sharpness.
    for i in range(n):
        tip = start + timedelta(hours=30 * i)
        as_of = tip - timedelta(hours=6)
        home_margin = ((i * 17 + seed) % 21) - 10
        positive = home_margin >= 0
        # Slight noise orthogonal to the sign keeps class balance realistic.
        noise = ((i * 13 + seed * 3) % 7) / 100.0
        rows.append(
            {
                "event_id": f"nba-research-{i:04d}",
                "event_start_time": tip.isoformat().replace("+00:00", "Z"),
                "feature_as_of": as_of.isoformat().replace("+00:00", "Z"),
                "positive_outcome": positive,
                "features": {
                    "home_net_rating_diff": float(home_margin) + noise,
                    "rest_advantage": float((i % 5) - 2),
                    "home_court": 1.0,
                },
                "source_manifest_sha256": manifest,
            }
        )
    return rows


def _artifact_from_candidate(candidate: BinaryCandidate) -> dict[str, Any]:
    return {
        "model_family": candidate.model_family,
        "feature_names": list(candidate.feature_names),
        "dataset_hash": candidate.dataset_hash,
        "artifact_payload": dict(candidate.artifact_payload),
        "calibrator_payload": dict(candidate.calibrator_payload),
        "metrics": asdict(candidate.metrics),
        "calibration_start_event": candidate.calibration_start_event,
        "calibration_end_event": candidate.calibration_end_event,
        "test_start_event": candidate.test_start_event,
        "test_end_event": candidate.test_end_event,
        "research_screen_pass": candidate.research_screen_pass,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "artifact_sha256": _sha256(
            {
                "model_family": candidate.model_family,
                "dataset_hash": candidate.dataset_hash,
                "artifact_payload": candidate.artifact_payload,
                "calibrator_payload": candidate.calibrator_payload,
            }
        ),
    }


def _train_offline_binary(
    request: TrainRequest,
    *,
    model_family: str,
    feature_names: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    training_rows = _rows_from_mappings(rows, feature_names=feature_names)
    if request.dataset_pin_sha256 is not None:
        observed = _sha256({"feature_names": list(feature_names), "rows": list(rows)})
        if observed != str(request.dataset_pin_sha256).strip().lower():
            return _receipt(
                status="HOLD",
                route=request.route,
                source_head_sha=request.source_head_sha,
                code="TRAINER_DATASET_PIN_MISMATCH",
                evidence={"observed_dataset_sha256": observed},
            )
    try:
        candidate = train_binary_candidate(
            training_rows,
            model_family=model_family,
            feature_names=feature_names,
        )
    except BinaryCandidateError as exc:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code=exc.code,
            evidence={"message": str(exc)},
        )
    artifact = _artifact_from_candidate(candidate)
    evidence = {
        "seed": request.seed,
        "row_count": len(training_rows),
        "feature_names": list(feature_names),
        "chronological_split": "60/20/20",
        "season_window_declared": list(request.seasons or ()),
        "pregame_claim": False,
        "historic_reconstruction_as_pregame": False,
        "code_pin_sha256": request.code_pin_sha256,
        "dataset_pin_sha256": request.dataset_pin_sha256 or artifact["dataset_hash"],
    }
    return _receipt(
        status="RESEARCH_CANDIDATE_TRAINED",
        route=request.route,
        source_head_sha=request.source_head_sha,
        evidence=evidence,
        artifact=artifact,
    )


def _train_nba_team_event(request: TrainRequest, *, db: Any | None) -> dict[str, Any]:
    if request.rows:
        return _train_offline_binary(
            request,
            model_family="NBA_TEAM_EVENT_UNIVERSAL_ADAPTER_LOGISTIC_V1",
            feature_names=("home_net_rating_diff", "rest_advantage", "home_court"),
            rows=request.rows,
        )
    if db is not None:
        from v17.certified_model_factory import prepare_candidate_evidence

        native = prepare_candidate_evidence(
            db,
            sport="NBA",
            market="WINNER",
            source_head_sha=request.source_head_sha,
            seasons=request.seasons,
        )
        return _receipt(
            status="RESEARCH_EVIDENCE_DELEGATED" if native.get("status") == "RESEARCH_EVIDENCE_PREPARED" else "HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code=native.get("code") if native.get("status") != "RESEARCH_EVIDENCE_PREPARED" else None,
            evidence={"native_factory": native, "delegate": "certified_model_factory"},
            artifact={},
        )
    # Default offline research path: pinned fixture for NBA 2023–24..2025–26 window.
    fixture = build_nba_team_event_research_fixture(seed=request.seed)
    return _train_offline_binary(
        TrainRequest(
            route=request.route,
            source_head_sha=request.source_head_sha,
            seed=request.seed,
            dataset_pin_sha256=request.dataset_pin_sha256,
            code_pin_sha256=request.code_pin_sha256,
            seasons=request.seasons or (2024, 2025, 2026),
            rows=fixture,
            mode=request.mode,
        ),
        model_family="NBA_TEAM_EVENT_UNIVERSAL_ADAPTER_LOGISTIC_V1",
        feature_names=("home_net_rating_diff", "rest_advantage", "home_court"),
        rows=fixture,
    )


def build_nba_prop_research_fixture(
    *,
    stat: str,
    n: int = 360,
    seed: int = DEFAULT_SEED,
    line: float | None = None,
) -> list[dict[str, Any]]:
    """Deterministic over/under research fixture for one NBA prop route.

    Explicitly NOT an authentic historical offer or immutable pregame receipt.
    Used only to exercise the shared binary lifecycle for the prop adapter.
    """
    from v17.nba_scalar_fitted_candidate import STAT_ALIASES

    # THREE_POINTERS is an exact MTCE prop route; joint residual bridge does not own it yet.
    local_aliases = {**STAT_ALIASES, "THREE_POINTERS": "THREE_POINTERS", "THREES": "THREE_POINTERS", "3PM": "THREE_POINTERS"}
    canon = local_aliases.get(str(stat or "").strip().upper())
    defaults = {
        "POINTS": 22.5,
        "REBOUNDS": 7.5,
        "ASSISTS": 5.5,
        "THREE_POINTERS": 2.5,
        "PRA": 35.5,
    }
    if canon not in defaults:
        raise ValueError(f"unsupported prop fixture stat: {stat}")
    if n < 300:
        raise ValueError("fixture requires n>=300")
    offer_line = float(defaults[canon] if line is None else line)
    start = datetime(2023, 10, 24, 23, 0, tzinfo=timezone.utc)
    manifest = _sha256(
        {
            "kind": "NBA_PROP_RESEARCH_FIXTURE",
            "stat": canon,
            "n": n,
            "seed": seed,
            "line": offer_line,
            "authentic_historical_offer": False,
            "immutable_pregame_receipt": False,
        }
    )
    rows: list[dict[str, Any]] = []
    for i in range(n):
        tip = start + timedelta(hours=30 * i)
        as_of = tip - timedelta(hours=6)
        # Player rolling mean + matchup residual produces a learnable over/under.
        rolling = offer_line + (((i * 11 + seed) % 17) - 8) * 0.35
        matchup = (((i * 5 + seed * 2) % 9) - 4) * 0.2
        minutes = 28.0 + ((i + seed) % 12)
        actual = rolling + matchup + (((i * 3) % 5) - 2) * 0.15
        positive = actual > offer_line
        rows.append(
            {
                "event_id": f"nba-prop-{canon.lower()}-{i:04d}",
                "event_start_time": tip.isoformat().replace("+00:00", "Z"),
                "feature_as_of": as_of.isoformat().replace("+00:00", "Z"),
                "positive_outcome": positive,
                "features": {
                    "rolling_mean": float(rolling),
                    "matchup_residual": float(matchup),
                    "projected_minutes": float(minutes),
                    "line": offer_line,
                },
                "source_manifest_sha256": manifest,
                "line": offer_line,
                "stat": canon,
            }
        )
    return rows


def _train_nba_prop(request: TrainRequest) -> dict[str, Any]:
    """NBA prop adapter: research binary over/under via shared lifecycle.

    Does not invent authentic book lines. Fixture rows are labeled research-only.
    Native scalar candidate bridging remains available when a source artifact is supplied
    out-of-band; this adapter never auto-promotes.
    """
    from v17.nba_scalar_fitted_candidate import MODEL_FAMILY, STAT_ALIASES

    local_aliases = {
        **STAT_ALIASES,
        "THREE_POINTERS": "THREE_POINTERS",
        "THREES": "THREE_POINTERS",
        "3PM": "THREE_POINTERS",
    }
    stat = local_aliases.get(str(request.route.market or "").strip().upper())
    if stat is None:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_PROP_ROUTE_UNSUPPORTED",
        )

    rows = list(request.rows) if request.rows else None
    if rows is None and request.mode.upper() in {"OFFLINE_RESEARCH", "RESEARCH_FIXTURE"}:
        rows = build_nba_prop_research_fixture(stat=stat, seed=request.seed)
    if not rows:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_PROP_OBSERVATIONS_REQUIRED",
            evidence={
                "reason": "exact NBA prop pilot requires admissible observations or explicit research fixture mode",
                "model_family": MODEL_FAMILY,
                "stat": stat,
            },
        )

    receipt = _train_offline_binary(
        TrainRequest(
            route=request.route,
            source_head_sha=request.source_head_sha,
            seed=request.seed,
            dataset_pin_sha256=request.dataset_pin_sha256,
            code_pin_sha256=request.code_pin_sha256,
            seasons=request.seasons or (2024, 2025, 2026),
            rows=rows,
            mode=request.mode,
        ),
        model_family=f"NBA_PROP_{stat}_UNIVERSAL_ADAPTER_LOGISTIC_V1",
        feature_names=("rolling_mean", "matchup_residual", "projected_minutes", "line"),
        rows=rows,
    )
    if receipt.get("status") == "RESEARCH_CANDIDATE_TRAINED":
        evidence = dict(receipt.get("evidence") or {})
        evidence.update(
            {
                "stat": stat,
                "lane": "WOW_PROP_LANE",
                "authentic_historical_offer": False,
                "immutable_pregame_receipt": False,
                "scalar_bridge_model_family": MODEL_FAMILY,
                "production_acceptance_status": "NOT_PERFORMED",
            }
        )
        return _receipt(
            status="RESEARCH_CANDIDATE_TRAINED",
            route=request.route,
            source_head_sha=request.source_head_sha,
            evidence=evidence,
            artifact=receipt.get("artifact") or {},
        )
    return receipt


def _regression_protection_hold(request: TrainRequest) -> dict[str, Any]:
    return _receipt(
        status="HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code="TRAINER_REGRESSION_PROTECTION_ONLY",
        evidence={
            "policy": "NFL/MLB existing fixtures must not be mutated by this adapter",
            "adapter_status": ADAPTER_STATUS.get(request.route.key()),
        },
    )


_ADAPTERS: dict[str, Callable[..., dict[str, Any]]] = {
    "NBA.TEAM_EVENT.WINNER": lambda request, db=None: _train_nba_team_event(request, db=db),
    "NBA.PROP.POINTS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.REBOUNDS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.ASSISTS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.THREE_POINTERS": lambda request, db=None: _train_nba_prop(request),
    "NBA.PROP.PRA": lambda request, db=None: _train_nba_prop(request),
    "NFL.TEAM_EVENT.WINNER": lambda request, db=None: _regression_protection_hold(request),
    "MLB.TEAM_EVENT.WINNER": lambda request, db=None: _regression_protection_hold(request),
    "NHL.TEAM_EVENT.WINNER": lambda request, db=None: _train_via_factory(request, db=db, sport="NHL"),
    "NCAAF.TEAM_EVENT.WINNER": lambda request, db=None: _evidence_gated_hold(request),
    "NCAAB.TEAM_EVENT.WINNER": lambda request, db=None: _evidence_gated_hold(request),
    "WNBA.TEAM_EVENT.WINNER": lambda request, db=None: _evidence_gated_hold(request),
    "WNBA.PROP.POINTS": lambda request, db=None: _evidence_gated_hold(request),
}


def _evidence_gated_hold(request: TrainRequest) -> dict[str, Any]:
    return _receipt(
        status="HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code="TRAINER_EVIDENCE_BLOCKED",
        evidence={"adapter_status": ADAPTER_STATUS.get(request.route.key())},
    )


def _train_via_factory(request: TrainRequest, *, db: Any | None, sport: str) -> dict[str, Any]:
    if db is None:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=request.source_head_sha,
            code="TRAINER_DB_REQUIRED_FOR_NATIVE_FACTORY",
        )
    from v17.certified_model_factory import prepare_candidate_evidence

    native = prepare_candidate_evidence(
        db,
        sport=sport,
        market="WINNER",
        source_head_sha=request.source_head_sha,
        seasons=request.seasons,
    )
    ok = native.get("status") == "RESEARCH_EVIDENCE_PREPARED"
    return _receipt(
        status="RESEARCH_EVIDENCE_DELEGATED" if ok else "HOLD",
        route=request.route,
        source_head_sha=request.source_head_sha,
        code=None if ok else native.get("code"),
        evidence={"native_factory": native, "delegate": "certified_model_factory"},
    )


def run_training(request: TrainRequest, *, db: Any | None = None) -> dict[str, Any]:
    """Execute one deterministic training/research pass for an exact route."""
    invalid = _validate_request(request)
    if invalid:
        return _receipt(
            status="HOLD",
            route=request.route,
            source_head_sha=str(request.source_head_sha or "").strip().lower(),
            code=invalid,
        )
    adapter = _ADAPTERS[request.route.key()]
    return adapter(request, db=db)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WOW V17 universal in-house trainer adapter")
    parser.add_argument("--sport", required=True)
    parser.add_argument("--surface", required=True)
    parser.add_argument("--market", required=True)
    parser.add_argument("--source-head-sha", required=True)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--seasons", default="", help="comma-separated ascending unique years")
    parser.add_argument("--rows-json", default="", help="optional training rows JSON path")
    parser.add_argument("--mode", default="OFFLINE_RESEARCH", help="training mode (default OFFLINE_RESEARCH)")
    parser.add_argument("--out", default="", help="optional receipt output path")
    parser.add_argument("--inventory", action="store_true", help="print adapter inventory and exit")
    args = parser.parse_args(argv)

    if args.inventory:
        payload = inventory_adapters()
        text = json.dumps(payload, indent=2, sort_keys=True)
        print(text)
        return 0

    seasons: tuple[int, ...] | None = None
    if args.seasons.strip():
        seasons = tuple(int(part.strip()) for part in args.seasons.split(",") if part.strip())
    rows = None
    if args.rows_json:
        rows = json.loads(Path(args.rows_json).read_text(encoding="utf-8"))
    request = TrainRequest(
        route=_normalize_route(args.sport, args.surface, args.market),
        source_head_sha=str(args.source_head_sha).strip().lower(),
        seed=int(args.seed),
        seasons=seasons,
        rows=rows,
        mode=str(args.mode or "OFFLINE_RESEARCH"),
    )
    receipt = run_training(request)
    text = json.dumps(receipt, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if receipt.get("status") in {"RESEARCH_CANDIDATE_TRAINED", "RESEARCH_EVIDENCE_DELEGATED"} else 2


if __name__ == "__main__":
    sys.exit(main())
