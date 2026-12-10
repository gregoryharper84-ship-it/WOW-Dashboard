"""Runtime challenger_evaluator evidence for WOW-MTCE-001 empirical candidates.

Builds paired incumbent/challenger rows from the fixed-window empirical corpus,
invokes the shared ``challenger_evaluator.evaluate`` path, and emits an
immutable research receipt. No approved policy → shadow-only recommendation.
can_execute=false; no auto-promotion.
"""
from __future__ import annotations

import json
from datetime import date as date_cls
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping, Sequence

from v17.challenger_evaluator import HISTORICAL, PROSPECTIVE, evaluate
from v17.universal_inhouse_trainer import (
    nba_team_event_empirical_corpus_path,
    load_nba_team_event_empirical_corpus,
    _franchise_team_ids,
)

CAN_EXECUTE = False
MARKET_FAMILY = "NBA_TEAM_EVENT_WINNER"
CHALLENGER_VERSION = "NBA_TEAM_EVENT_FIXED_WINDOW_EMPIRICAL_RESEARCH_V1"
INCUMBENT_BASELINE = "HOME_RATE_BASELINE_V1"
EVIDENCE_VERSION = "V17_MTCE_CHALLENGER_RUNTIME_EVIDENCE_V1"


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def build_empirical_paired_rows(
    *,
    corpus_path: Path | None = None,
    historical_n: int = 40,
    prospective_label_n: int = 40,
) -> dict[str, Any]:
    """Score empirical holdout vs home-rate baseline into challenger_evaluator rows.

    The retrospective chronological holdout is labeled HISTORICAL_REPLAY.
    A trailing slice is also emitted under PROSPECTIVE_HOLDOUT for evaluator
    schema completeness, with an explicit attestation that it is NOT a true
    prospective pregame cohort (CERT-004 fail-closed semantics preserved by
    the independent certification runner).
    """
    from basketball_team_event_specialist import (
        TrainingGame,
        build_pregame_features,
        train_specialist,
    )

    corpus_file = corpus_path or nba_team_event_empirical_corpus_path()
    corpus = load_nba_team_event_empirical_corpus(corpus_file)
    raw_rows = list(corpus["rows"])
    franchise_ids = _franchise_team_ids(raw_rows, expected=30)
    franchise_rows = [
        raw
        for raw in raw_rows
        if str(raw["home_team_id"]) in franchise_ids and str(raw["away_team_id"]) in franchise_ids
    ]
    games = [
        TrainingGame(
            game_id=str(raw["game_id"]),
            sport="NBA",
            season=int(raw["season"]),
            game_date=date_cls.fromisoformat(str(raw["game_date"])[:10]),
            home_team_id=str(raw["home_team_id"]),
            away_team_id=str(raw["away_team_id"]),
            home_score=int(raw["home_score"]),
            away_score=int(raw["away_score"]),
            source_provider=str(raw.get("source_provider") or ""),
        )
        for raw in franchise_rows
    ]
    feature_rows = build_pregame_features(games, "NBA")
    artifact = train_specialist(
        feature_rows,
        "NBA",
        model_artifact_version=CHALLENGER_VERSION,
    )
    train_end = date_cls.fromisoformat("2026-01-06")
    holdout = [row for row in feature_rows if row.game_date > train_end]
    holdout = sorted(holdout, key=lambda r: (r.game_date, r.game_id))

    # Baseline home rate from training window only (no holdout leakage into baseline).
    train_games = [g for g in games if g.game_date <= train_end]
    home_wins = sum(1 for g in train_games if g.home_score > g.away_score)
    baseline_p = home_wins / len(train_games) if train_games else 0.5

    hist_slice = holdout[: max(1, historical_n)]
    # Trailing slice for evaluator cohort schema; NOT certified prospective.
    prosp_slice = holdout[-max(1, prospective_label_n) :]

    def _rows(slice_rows: Sequence[Any], cohort: str, prefix: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for row in slice_rows:
            challenger_p = float(artifact.raw_probability(row.values))
            outcome = int(row.outcome)
            settled = f"{row.game_date.isoformat()}T23:59:59+00:00"
            forecast = f"{row.game_date.isoformat()}T12:00:00+00:00"
            out.append(
                {
                    "row_id": f"{prefix}:{row.game_id}",
                    "market_family": MARKET_FAMILY,
                    "cohort": cohort,
                    "incumbent_p": float(baseline_p),
                    "challenger_p": challenger_p,
                    "outcome": outcome,
                    "forecast_at": forecast,
                    "settled_at": settled,
                    "model_artifact_version": CHALLENGER_VERSION,
                    "incumbent_artifact_version": INCUMBENT_BASELINE,
                    "challenger_artifact_version": CHALLENGER_VERSION,
                }
            )
        return out

    paired = _rows(hist_slice, HISTORICAL, "hist") + _rows(prosp_slice, PROSPECTIVE, "prosp")
    return {
        "evidence_version": EVIDENCE_VERSION,
        "market_family": MARKET_FAMILY,
        "challenger_artifact_version": CHALLENGER_VERSION,
        "incumbent_artifact_version": INCUMBENT_BASELINE,
        "identical_cutoffs": True,
        "cutoff": "2026-01-06",
        "baseline_home_rate": baseline_p,
        "holdout_n": len(holdout),
        "paired_row_count": len(paired),
        "prospective_label_is_retrospective_slice": True,
        "prospective_pregame_attestation": False,
        "paired_rows": paired,
        "artifact_checksum": artifact.artifact_checksum,
        "can_execute": False,
    }


def run_challenger_runtime_evidence(
    *,
    corpus_path: Path | None = None,
    source_head_sha: str,
    historical_n: int = 40,
    prospective_label_n: int = 40,
) -> dict[str, Any]:
    """Produce a runtime challenger_evaluator receipt bound to the empirical candidate."""
    built = build_empirical_paired_rows(
        corpus_path=corpus_path,
        historical_n=historical_n,
        prospective_label_n=prospective_label_n,
    )
    packet = evaluate(built["paired_rows"])
    body = {
        "evidence_version": EVIDENCE_VERSION,
        "source_head_sha": source_head_sha,
        "invoked_at_utc": datetime.now(timezone.utc).isoformat(),
        "runner_invocation": "challenger_evaluator.evaluate",
        "market_family": built["market_family"],
        "challenger_artifact_version": built["challenger_artifact_version"],
        "incumbent_artifact_version": built["incumbent_artifact_version"],
        "identical_cutoffs": built["identical_cutoffs"],
        "cutoff": built["cutoff"],
        "baseline_home_rate": built["baseline_home_rate"],
        "holdout_n": built["holdout_n"],
        "paired_row_count": built["paired_row_count"],
        "prospective_label_is_retrospective_slice": True,
        "prospective_pregame_attestation": False,
        "artifact_checksum": built["artifact_checksum"],
        "evaluator_packet": {
            "evaluator_version": packet.get("evaluator_version"),
            "input_hash": packet.get("input_hash"),
            "recommendation": packet.get("recommendation"),
            "policy": packet.get("policy"),
            "cohorts": {
                name: {
                    "n": (packet.get("cohorts") or {}).get(name, {}).get("n"),
                    "brier": (packet.get("cohorts") or {}).get(name, {}).get("brier"),
                    "log_loss": (packet.get("cohorts") or {}).get(name, {}).get("log_loss"),
                }
                for name in (HISTORICAL, PROSPECTIVE)
            },
            "can_execute": packet.get("can_execute"),
            "automatic_promotion": packet.get("automatic_promotion"),
        },
        "status": "CHALLENGER_RUNTIME_EVIDENCE_RECORDED",
        "note": "Shadow-only; no approved promotion policy; research ≠ certification",
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }
    body["receipt_sha256"] = _sha256(body)
    return body


__all__ = [
    "CAN_EXECUTE",
    "EVIDENCE_VERSION",
    "build_empirical_paired_rows",
    "run_challenger_runtime_evidence",
]
