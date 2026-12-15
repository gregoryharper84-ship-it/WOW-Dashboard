"""Build the frozen NBA season-isolated challenger (Class C, #1950).

Deterministic: reads only the hash-pinned 2024-2026 corpus, which
``ensure_corpus`` finds locally or downloads and verifies.
Season 2024 is history only, 2025 is fitted, 2026 fits Platt: the split that was
replayed on the locked cohort in #3011. No 2027 game is read. can_execute=False.

Writes the model and the 2025-26 results it needs at capture time. After a
rebuild, update ARTIFACT_SHA256 and PRIOR_GAMES_SHA256 in the lane.

Usage: python scripts/fit_nba_season_isolated_challenger.py
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

import numpy as np

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from basketball_team_event_specialist import FEATURE_NAMES, TrainingGame, _fit_logistic, _sigmoid  # noqa: E402
from calibration import _fit_platt_1d  # noqa: E402
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS, apply_fit_corpus_regime  # noqa: E402
from nba_season_isolated_features import FEATURE_SCHEMA_VERSION, K_SHRINK, build_season_isolated_features  # noqa: E402
from v17 import nba_challenger_forward_shadow as lane  # noqa: E402
from v17.nba_team_event_empirical_corpus_retrieve import ensure_corpus, file_sha256  # noqa: E402

can_execute = False
FIT_SEASON, CALIBRATION_SEASON = 2025, 2026


def corpus_games() -> list[TrainingGame]:
    path = ensure_corpus()
    if file_sha256(path) != lane.CORPUS_SHA256:
        raise RuntimeError("NBA_CHALLENGER_CORPUS_DIGEST_MISMATCH")
    games = [
        TrainingGame(
            game_id=str(r["game_id"]), sport="NBA", season=int(r["season"]),
            game_date=date.fromisoformat(str(r["game_date"])[:10]),
            home_team_id=str(r["home_team_id"]), away_team_id=str(r["away_team_id"]),
            home_score=int(r["home_score"]), away_score=int(r["away_score"]),
            source_provider=str(r.get("source_provider") or "").strip().upper(),
        )
        for r in json.loads(Path(path).read_bytes())["rows"]
    ]
    return apply_fit_corpus_regime(games, NBA_STD_LAST3_SEASONS)


def prior_games_text(games: list[TrainingGame]) -> str:
    """One line per 2025-26 game: id, date, home, away, home score, away score."""
    last = sorted((g for g in games if g.season == CALIBRATION_SEASON), key=lambda g: (g.game_date, g.game_id))
    lines = [
        json.dumps([g.game_id, g.game_date.isoformat(), g.home_team_id, g.away_team_id, g.home_score, g.away_score],
                   separators=(",", ":"))
        for g in last
    ]
    return "[\n" + ",\n".join(lines) + "\n]\n"


def build(games: list[TrainingGame] | None = None) -> dict[str, Any]:
    games = corpus_games() if games is None else games
    season = {g.game_id: g.season for g in games}
    rows = build_season_isolated_features(games, "NBA")

    def part(year: int) -> tuple[np.ndarray, np.ndarray]:
        picked = [r for r in rows if season[r.game_id] == year]
        return np.asarray([r.values for r in picked], float), np.asarray([r.outcome for r in picked], float)

    x, y = part(FIT_SEASON)
    means, scales = x.mean(0), x.std(0)
    scales[scales < 1e-9] = 1.0
    intercept, beta = _fit_logistic((x - means) / scales, y)
    xc, yc = part(CALIBRATION_SEASON)
    a, b = _fit_platt_1d(_sigmoid(intercept + ((xc - means) / scales) @ beta), yc)
    return {
        "kind": "WOW_NBA_CHALLENGER_LOGIT_PLATT_V1",
        "challenger_id": lane.CHALLENGER_ID,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_names": list(FEATURE_NAMES),
        "shrinkage_games": K_SHRINK,
        "history_only_season": 2024,
        "fit_season": FIT_SEASON, "fit_rows": len(y),
        "calibration_season": CALIBRATION_SEASON, "calibration_rows": len(yc),
        "corpus_sha256": lane.CORPUS_SHA256,
        "prior_games_sha256": hashlib.sha256(prior_games_text(games).encode()).hexdigest(),
        "intercept": float(intercept), "coefficients": [float(v) for v in beta],
        "means": [float(v) for v in means], "scales": [float(v) for v in scales],
        "platt_a": float(a), "platt_b": float(b),
        "promoted": False, "active": False, "can_execute": False,
    }


def main() -> None:
    games = corpus_games()
    lane.PRIOR_GAMES_PATH.write_text(prior_games_text(games), encoding="utf-8")
    lane.ARTIFACT_PATH.write_text(json.dumps(build(games), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for path in (lane.PRIOR_GAMES_PATH, lane.ARTIFACT_PATH):
        print(hashlib.sha256(path.read_bytes()).hexdigest(), path.relative_to(ENGINE))


if __name__ == "__main__":
    main()
