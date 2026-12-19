from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from v17 import ncaab_sportsdataverse_candidate as ncaab
from v17.experiments import current_season_refit_challenger as base
from v17.experiments import ncaab_matched_history_challenger as exp
from v17.forward_evidence import EventIdentity
from v17.forward_evidence_adapters import NCAABResultFormAdapter

NAMES = ncaab.FEATURE_NAMES
SEASONS = (2023, 2024, 2025, 2026)


def _games(days=60, teams=20, seed=5):
    rng = np.random.default_rng(seed)
    strength = rng.normal(0, 6, teams)
    games = []
    for season in SEASONS:
        for day in range(days):
            order = rng.permutation(teams)
            for slot in range(teams // 2):
                h, a = int(order[2 * slot]), int(order[2 * slot + 1])
                hs = int(round(72 + strength[h] + 3 + rng.normal(0, 9)))
                as_ = int(round(72 + strength[a] + rng.normal(0, 9)))
                hs += hs == as_

                def box(score, team, side):
                    return {"team_id": str(team), "team_home_away": side, "team_score": score,
                            "total_rebounds": 30 + int(rng.integers(0, 9)), "turnovers": 9 + int(rng.integers(0, 7)),
                            "field_goal_pct": 40 + float(rng.normal(0, 4)),
                            "three_point_field_goal_pct": 33 + float(rng.normal(0, 5))}

                games.append({
                    "game_id": f"{season}{day:03d}{slot:02d}", "season": season,
                    "event_start": datetime(season - 1, 11, 5, 18, tzinfo=timezone.utc) + timedelta(days=day, minutes=slot),
                    "home_team_id": str(h), "away_team_id": str(a), "home_score": hs, "away_score": as_,
                    "home": box(hs, h, "home"), "away": box(as_, a, "away"),
                    "source_url": "x", "source_sha256": "0" * 64})
    return games


@pytest.fixture(scope="module")
def data():
    games = _games()
    live, seasons = exp.live_history_rows(games)
    full = {row.event_id: row for row in ncaab.build_training_rows(games)[0]}
    ordered = list(full.values())
    incumbent = base.fit_artifact(ordered[:1400], NAMES)
    return games, live, seasons, full, incumbent, ordered[1500].event_start_time


def test_rows_match_what_the_live_adapter_computes(data):
    games, live, seasons, *_ = data
    by_id = {row.event_id: row for row in live}
    target = next(g for g in reversed(games) if g["season"] == 2026 and g["game_id"].startswith("2026040"))
    now = target["event_start"] - timedelta(seconds=1)
    asked = []

    def fetch(wanted):
        asked.append(tuple(wanted))
        return [g for g in games if g["season"] in wanted]

    adapter = NCAABResultFormAdapter(fetch_schedule=lambda season: [], fetch_games=fetch)
    event = EventIdentity(target["game_id"], target["event_start"], target["home_team_id"],
                          target["away_team_id"], adapter.source, payload={})
    candidate = {"artifact_payload": {"intercept": 0.0, "coefficients": [0.0] * 18, "scaler_mean": [0.0] * 18,
                                      "scaler_scale": [1.0] * 18},
                 "calibrator_payload": {"method": "IDENTITY_RAW_PROBABILITY_V1", "bins": []}}
    forecast = adapter.score(event, adapter.load_context(None, now), candidate, now)
    assert asked == [(2025, 2026)]
    assert dict(forecast.features) == pytest.approx(dict(by_id[f"NCAAB:{target['game_id']}"].features))


def test_first_season_is_history_only_and_rows_are_chronological(data):
    _, live, seasons, *_ = data
    assert set(seasons) == {2024, 2025, 2026}
    starts = [row.event_start_time for row in live]
    assert starts == sorted(starts)


def test_older_seasons_cannot_change_a_row(data):
    games, live, *_ = data
    changed = [{**g, "home": {**g["home"], "team_score": 200}} if g["season"] == 2023 else g for g in games]
    after = {row.event_id: row.features for row in exp.live_history_rows(changed)[0]}
    touched = [row for row in live if row.features != after[row.event_id]]
    assert touched and all(row.event_id.startswith("NCAAB:2024") for row in touched)


def test_challenger_never_fits_a_game_after_the_incumbents_cutoff(data, monkeypatch):
    _, live, seasons, full, incumbent, floor = data
    real, seen = base.fit_artifact, []
    monkeypatch.setattr(base, "fit_artifact", lambda rows, names: (seen.append(rows), real(rows, names))[1])
    exp.run(live, seasons, full, incumbent, evaluate_from=floor, current_season=2026)
    assert len(seen) == 2
    assert all(row.event_start_time <= incumbent["last_training_event_start"] for rows in seen for row in rows)


def test_evaluation_may_not_overlap_the_fit(data):
    _, live, seasons, full, incumbent, _ = data
    with pytest.raises(ValueError, match="overlap"):
        exp.run(live, seasons, full, incumbent, evaluate_from=incumbent["last_training_event_start"], current_season=2026)


def test_report_is_inert_and_compares_identical_games(data):
    _, live, seasons, full, incumbent, floor = data
    report = exp.run(live, seasons, full, incumbent, evaluate_from=floor, current_season=2026)
    main = report["challenger_vs_incumbent"]
    assert main["pooled"]["n"] == main["replay_2025_26"]["n"] + main["current_2026_27"]["n"]
    assert report["decision"] == base.decide(main["pooled"], main["current_2026_27"])
    assert report["decision"]["automatic_promotion"] is False
    assert report["can_execute"] is False and report["probability_publishable"] is False
    assert set(exp.COUNTERS).isdisjoint(report["no_counters_artifact"]["feature_names"])
    gap = report["descriptive"]["counters_explain_history_gap"]
    assert gap["max_change_left_after_swapping_counters"] <= gap["max_change_full_training_history"]


def test_committed_report_follows_the_committed_protocol():
    import json
    from pathlib import Path

    folder = Path(__file__).resolve().parents[1] / "data"
    report = json.loads((folder / "wow_ncaab_matched_history_replay_report_v1.json").read_text(encoding="utf-8"))
    earlier = json.loads((folder / "wow_current_season_refit_replay_report_v1.json").read_text(encoding="utf-8"))
    main = report["challenger_vs_incumbent"]
    assert report["protocol"] == exp.PROTOCOL
    assert report["decision"] == base.decide(main["pooled"], main["current_2026_27"])
    assert report["decision"]["verdict"] == "NOT_SUPPORTED"
    assert report["incumbent"]["registered_parameter_max_difference"] <= 1e-12
    assert report["incumbent"]["artifact"] == earlier["NCAAB"]["incumbent"]["artifact"]
    assert all(earlier["sources"][name] == digest for name, digest in report["sources"].items())
    assert report["can_execute"] is False and report["probability_publishable"] is False
