"""NCAAB second forward-evidence track: dynamic team state without game counts (Class C).

Runs beside the frozen NCAAB_RESULT_FORM_LOGIT_V1 evaluation track and never
touches it. Research only: nothing here serves, publishes, promotes, certifies
or executes.

Why a V3 of the team-state model: V2 carries four features that count every
game since the corpus began (home/away ``games_prior`` and
``games_since_structural_change``). They only grow, so a model fitted at a mean
of about 53 is asked to score at about 170 and extrapolates: V2's favourites
were forecast 5.0 points too high in 2026-27. V3 removes those four and changes
nothing else (same rows, 60/20/20 split, solver and calibrator selection).

Training and live scoring share one history builder over every season since
``FIRST_SEASON``. Two seasons are not enough: opponent strength then differs
from training and the forecasts are measurably worse.

The candidate, registration and lower bound are frozen in
``data/ncaab_team_state_v3`` and ``data/forward_bound_calibrators`` and seeded
by one migration. Until that migration is applied the track is BLOCKED with
FORWARD_EVIDENCE_CHALLENGER_NOT_REGISTERED and downloads nothing.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from v17 import ncaab_sportsdataverse_candidate as ncaab
from v17 import team_state_challenger_training as team_state
from v17.forward_evidence import FREEZE_POLICY, EventIdentity, Forecast, ForwardEvidenceBlocked
from v17.forward_evidence_adapters import NCAABResultFormAdapter, _aware
from v17.team_state_intelligence import paired_matchup_features

CAN_EXECUTE = False
MODEL_FAMILY = "NCAAB_DYNAMIC_TEAM_STATE_LOGIT_V3"
FEATURE_SCHEMA_VERSION = "NCAAB_DYNAMIC_TEAM_STATE_FEATURES_V3"
SOURCE_POLICY_ID = "TEAM_STATE_DYNAMIC_PRIOR_ONLY_V1"
BOUND_CALIBRATOR_ID = "NCAAB_TEAM_STATE_V3_SELECTED_WILSON_LB_V1"
CANDIDATE_ID = "6f0b2b57-3c0e-4c55-9d0a-5b3e7a1c2d31"
REGISTRATION_ID = "b1d4e8a2-7f36-4a9c-8e15-2c6d9f0a4b73"
FIRST_SEASON = 2022
TRAINING_SEASONS = (2022, 2023, 2024, 2025, 2026)
EXPECTED_SEASON_GAMES = 31
MIN_PRIOR_GAMES = 5
UNBOUNDED_COUNT_FEATURES = frozenset(
    f"{side}_{name}" for side in ("home", "away") for name in ("games_prior", "games_since_structural_change"))
FROZEN_PATH = Path(__file__).resolve().parents[1] / "data" / "ncaab_team_state_v3" / "candidate.json"


def events_from_games(games: Sequence[Mapping[str, Any]],
                      sources: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """The team-state event shape (same fields as the V2 challenger's fit)."""
    by_sha = {row.get("sha256"): dict(row) for row in sources}
    return [{"event_id": f"NCAAB:{g['game_id']}", "event_start_time": g["event_start"].isoformat(),
             "season": g["season"], "home_team": g["home_team_id"], "away_team": g["away_team_id"],
             "home_score": float(g["home_score"]), "away_score": float(g["away_score"]),
             "source_manifest": by_sha.get(g.get("source_sha256"), {"source": "SportsDataverse"})}
            for g in games]


def training_rows(events: Sequence[Mapping[str, Any]]) -> tuple[list[Any], tuple[str, ...]]:
    rows, _, names = team_state.build_dynamic_binary_rows(
        events, expected_season_games=EXPECTED_SEASON_GAMES, min_prior_games=MIN_PRIOR_GAMES)
    missing = UNBOUNDED_COUNT_FEATURES - set(names)
    if missing:
        raise RuntimeError(f"NCAAB_TEAM_STATE_V3_FEATURE_CONTRACT_CHANGED:{sorted(missing)}")
    kept = tuple(name for name in names if name not in UNBOUNDED_COUNT_FEATURES)
    return [replace(row, features={name: row.features[name] for name in kept}) for row in rows], kept


# Fields of the frozen candidate that may change after the freeze. Everything
# else (artifact, dataset, calibrator, lifecycle, identity) must equal the file.
MUTABLE_REVIEW_FIELDS = frozenset({"source_review_status"})
SOURCE_REVIEW_STATES = frozenset({"REQUIRED", "PASS", "FAIL"})


@lru_cache(maxsize=1)
def frozen() -> dict[str, Any]:
    document = json.loads(FROZEN_PATH.read_text())
    candidate, registration = document["candidate"], document["registration"]
    if (team_state._hash(candidate["artifact_payload"]) != candidate["artifact_checksum"]
            or registration["artifact_checksum"] != candidate["artifact_checksum"]
            or registration["candidate_id"] != CANDIDATE_ID or candidate["candidate_id"] != CANDIDATE_ID
            or registration["registration_id"] != REGISTRATION_ID
            or UNBOUNDED_COUNT_FEATURES & set(candidate["artifact_payload"]["feature_names"])):
        raise ForwardEvidenceBlocked("NCAAB_TEAM_STATE_V3_FROZEN_FILE_INVALID")
    return document


class NCAABTeamStateChallengerAdapter(NCAABResultFormAdapter):
    """Same fixtures, results and event ids as V1; only the scorer differs."""

    cohort_role = "CHALLENGER"
    registration_id = REGISTRATION_ID
    bound_calibrator_id = BOUND_CALIBRATOR_ID
    bound_calibrator_sha256 = "7fb0892b4b8b1fec171e850595ed9d8ae0d18699278e2ebf72f855d1f5a17156"

    def __init__(self, fetch_schedule: Any = None, fetch_games: Any = None):
        super().__init__(fetch_schedule=fetch_schedule, fetch_games=fetch_games)
        self.model_family = MODEL_FAMILY
        self._history_cache: list[Mapping[str, Any]] | None = None

    def eligible_candidates(self, db: Any, now: datetime) -> Sequence[Mapping[str, Any]]:
        return []  # a challenger is seeded by its reviewed migration, never auto-frozen

    def verify_candidate(self, candidate: Mapping[str, Any], now: datetime) -> None:
        """The registered row must be the reviewed file, field for field, except the review state."""
        expected = frozen()["candidate"]
        if any(candidate.get(key) != value for key, value in expected.items() if key not in MUTABLE_REVIEW_FIELDS):
            raise ForwardEvidenceBlocked("NCAAB_TEAM_STATE_V3_CANDIDATE_MISMATCH")
        # Source review is decided after the freeze by an authorized reviewer, so it
        # is validated as its own field, never compared with the frozen file.
        review = candidate.get("source_review_status")
        if not isinstance(review, str) or review not in SOURCE_REVIEW_STATES:
            raise ForwardEvidenceBlocked("NCAAB_TEAM_STATE_V3_SOURCE_REVIEW_STATE_INVALID")
        if review == "FAIL":
            raise ForwardEvidenceBlocked("NCAAB_TEAM_STATE_V3_SOURCE_REVIEW_FAILED")
        if any(candidate.get(key) is not False for key in (
                "active", "promoted", "probability_publishable", "can_execute",
                "automatic_certification", "automatic_promotion")):
            raise ForwardEvidenceBlocked("NCAAB_TEAM_STATE_V3_LIFECYCLE_INVALID")
        if _aware(candidate.get("created_at")) > now:
            raise ForwardEvidenceBlocked("NCAAB_TEAM_STATE_V3_CANDIDATE_POST_AS_OF")

    def _games(self, now: datetime) -> list[Mapping[str, Any]]:
        if self._history_cache is None:
            keep = ("game_id", "event_start", "season", "home_team_id", "away_team_id", "home_score", "away_score")
            slim: list[Mapping[str, Any]] = []
            try:
                # One season at a time, keeping only what team state reads, so
                # the full history never sits in web memory as raw box rows.
                for season in range(FIRST_SEASON, self.season_for(now) + 1):
                    slim.extend({key: game[key] for key in keep} for game in self._fetch_games((season,)))
            except ForwardEvidenceBlocked:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ForwardEvidenceBlocked(
                    str(getattr(exc, "code", "") or "NCAAB_HISTORY_SOURCE_UNAVAILABLE")) from exc
            self._history_cache = slim
        return self._history_cache

    def load_context(self, db: Any, now: datetime) -> dict[str, list[dict[str, Any]]]:
        history: dict[str, list[dict[str, Any]]] = {}
        done = [game for game in self._games(now) if _aware(game["event_start"]) < now]
        for event in sorted(events_from_games(done), key=lambda r: (_aware(r["event_start_time"]), r["event_id"])):
            team_state._append_history(
                history, event, home=str(event["home_team"]), away=str(event["away_team"]),
                start=_aware(event["event_start_time"]), home_score=event["home_score"], away_score=event["away_score"])
        return history

    def score(self, event: EventIdentity, context: Any, candidate: Mapping[str, Any], now: datetime) -> Forecast:
        import numpy as np
        from v17.binary_candidate_lifecycle import _map_calibrator

        start = event.event_start_time_utc
        home, away = event.home_participant, event.away_participant
        prior = {team: [row for row in context.get(team, []) if _aware(row["event_time"]) < start]
                 for team in (home, away)}
        if min(len(rows) for rows in prior.values()) < MIN_PRIOR_GAMES:
            raise ForwardEvidenceBlocked("NCAAB_PRIOR_SAMPLE_INSUFFICIENT")
        _, _, home_state, away_state = team_state._states(
            prior, {"season": self.season_for(start)}, home, away, start, EXPECTED_SEASON_GAMES)
        paired = paired_matchup_features(home_state, away_state)
        artifact = candidate["artifact_payload"]
        features = {name: float(paired[name]) for name in artifact["feature_names"]}
        if not all(math.isfinite(value) for value in features.values()):
            raise ForwardEvidenceBlocked("NCAAB_TEAM_STATE_V3_FEATURE_INVALID")
        z = float(artifact["intercept"]) + math.fsum(
            coefficient * (features[name] - mean) / scale for name, coefficient, mean, scale in zip(
                artifact["feature_names"], artifact["coefficients"], artifact["scaler_mean"],
                artifact["scaler_scale"], strict=True))
        raw = 1 / (1 + math.exp(-z)) if z >= 0 else math.exp(z) / (1 + math.exp(z))
        p_home = float(_map_calibrator(np.asarray([raw]), candidate["calibrator_payload"])[0])
        digest = ncaab._json_hash({side: [[row["event_time"], row["point_diff"], row["opponent_strength_prior"]]
                                          for row in prior[team]] for side, team in (("home", home), ("away", away))})
        return Forecast(probabilities={"HOME": p_home, "AWAY": 1.0 - p_home}, features=features,
                        source_history_digest=digest)


def ncaab_challenger_evidence_after_maintenance(db: Any) -> dict[str, Any]:
    from v17.forward_evidence import run_forward_evidence

    return run_forward_evidence(db, NCAABTeamStateChallengerAdapter())


def build(training_code_sha: str) -> tuple[dict[str, Any], dict[str, Any]]:  # pragma: no cover - operator tool
    """Refit from the public release; returns (candidate document, bound document)."""
    from v17 import binary_candidate_lifecycle as binary
    from v17 import forward_bound_calibrator as fbc

    games, sources = ncaab.fetch_games(seasons=TRAINING_SEASONS)
    rows, names = training_rows(events_from_games(games, sources))
    fit = binary.train_binary_candidate(rows, model_family=MODEL_FAMILY, feature_names=names, min_rows=500)
    screen = team_state.evaluate_binary_research_screen(fit.metrics)
    artifact = json.loads(json.dumps(dict(fit.artifact_payload)))
    checksum = team_state._hash(artifact)
    version = f"{MODEL_FAMILY}_{fit.dataset_hash[:16]}_{training_code_sha[:12]}"
    candidate = {
        "candidate_id": CANDIDATE_ID, "sport": "NCAAB", "league": "NCAAB", "market_family": "OUTRIGHT_WINNER",
        "model_family": MODEL_FAMILY, "model_artifact_version": version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION, "source_policy_id": SOURCE_POLICY_ID,
        "training_dataset_hash": fit.dataset_hash, "training_code_sha": training_code_sha,
        "artifact_checksum": checksum, "artifact_payload": artifact,
        "calibrator_payload": json.loads(json.dumps(dict(fit.calibrator_payload))),
        "validation_metrics": json.loads(json.dumps(asdict(fit.metrics) | {"team_state_research_screen": screen})),
        "training_rows": fit.metrics.train_n, "calibration_rows": fit.metrics.calibration_n,
        "test_rows": fit.metrics.test_n, "research_screen_pass": bool(screen["passed"]),
        "source_review_status": "REQUIRED", "lifecycle_state": "CANDIDATE",
    }
    registration = {
        "registration_id": REGISTRATION_ID, "sport": "NCAAB", "league": "NCAAB", "market_family": "OUTRIGHT_WINNER",
        "cohort_role": "CHALLENGER", "outcome_space": "BINARY_HOME_AWAY", "model_family": MODEL_FAMILY,
        "candidate_table": "wow_d1_candidate_artifacts", "candidate_id": CANDIDATE_ID,
        "model_artifact_version": version, "artifact_checksum": checksum,
        "training_dataset_hash": fit.dataset_hash, "freeze_policy": FREEZE_POLICY,
    }
    bound = fbc.build_frozen(BOUND_CALIBRATOR_ID, registration, candidate, rows, fit_dataset_hash=fit.dataset_hash)
    return {"candidate": candidate, "registration": registration, "sources": sources,
            "probability_publishable": False, "can_execute": False}, bound


def seed_sql(document: Mapping[str, Any], bound: Mapping[str, Any]) -> str:
    """The seed migration body, generated so SQL and frozen files cannot drift."""
    def lit(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int):
            return str(value)
        if isinstance(value, (dict, list)):
            return "'" + json.dumps(value, sort_keys=True, separators=(",", ":")).replace("'", "''") + "'::jsonb"
        return "'" + str(value).replace("'", "''") + "'"

    provenance = {key: bound[key] for key in ("binding", "fit", "max_bins", "replay_untouched_test_block", "wilson_z")}
    calibrator = {"bound_calibrator_id": bound["bound_calibrator_id"], "registration_id": REGISTRATION_ID,
                  "artifact_checksum": document["candidate"]["artifact_checksum"], "method": bound["method"],
                  "mapping": bound["mapping"], "selected_side_rule": bound["selected_side_rule"],
                  "bins": bound["bins"], "bins_sha256": bound["bins_sha256"], "fit_provenance": provenance}
    out = []
    for table, row in (("wow_d1_candidate_artifacts", document["candidate"]),
                       ("wow_v17_forward_evidence_registrations", document["registration"]),
                       ("wow_v17_forward_bound_calibrators", calibrator)):
        out.append(f"insert into public.{table}\n  ({', '.join(row)})\nvalues\n  ("
                   + ",\n   ".join(lit(value) for value in row.values()) + ");\n")
    return "\n".join(out)


def main(argv: Sequence[str]) -> int:  # pragma: no cover - operator tool
    """python -m v17.ncaab_team_state_track TRAINING_CODE_SHA ENGINE_DIR (writes both frozen files)"""
    document, bound = build(argv[0])
    root = Path(argv[1]) / "data"
    for path, payload in ((root / "ncaab_team_state_v3" / "candidate.json", document),
                          (root / "forward_bound_calibrators" / f"{BOUND_CALIBRATOR_ID.lower()}.json", bound)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(document["candidate"]["artifact_checksum"], bound["bins_sha256"])
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys

    raise SystemExit(main(sys.argv[1:]))
