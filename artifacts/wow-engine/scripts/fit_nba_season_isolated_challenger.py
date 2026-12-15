"""Build the frozen NBA season-isolated challenger (Class C, #1950).

Offline and deterministic: reads only the pinned 2024-2026 corpus in the repo.
Season 2024 is history only, 2025 is fitted, 2026 fits Platt: the split that was
replayed on the locked cohort in #3011. No 2027 game is read. can_execute=False.

Usage: python scripts/fit_nba_season_isolated_challenger.py [OUT.json]
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import numpy as np

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from basketball_team_event_specialist import FEATURE_NAMES, _fit_logistic, _sigmoid  # noqa: E402
from calibration import _fit_platt_1d  # noqa: E402
from nba_season_isolated_features import FEATURE_SCHEMA_VERSION, K_SHRINK, build_season_isolated_features  # noqa: E402
from v17 import nba_challenger_forward_shadow as lane  # noqa: E402

can_execute = False
FIT_SEASON, CALIBRATION_SEASON = 2025, 2026


def build() -> dict[str, Any]:
    games = lane.corpus_games()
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
        "intercept": float(intercept), "coefficients": [float(v) for v in beta],
        "means": [float(v) for v in means], "scales": [float(v) for v in scales],
        "platt_a": float(a), "platt_b": float(b),
        "promoted": False, "active": False, "can_execute": False,
    }


def main(argv: list[str]) -> None:
    out = Path(argv[0]) if argv else lane.ARTIFACT_PATH
    out.write_text(json.dumps(build(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main(sys.argv[1:])
