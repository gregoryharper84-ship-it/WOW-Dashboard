from __future__ import annotations

import pathlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from v17.chunk2_multisport import CAN_EXECUTE, PROBABILITY_PUBLISHABLE, TERMINAL_AUTHORITY
from v17.chunk2_multisport.college_specialists import (
    COLLEGE_PROP_PERIOD_SCOPE,
    CollegePregamePropEvidence,
    CollegePropFreshnessPolicy,
    CollegePropObservation,
    CollegeTeamObservation,
    exact_line_calibrator_key,
    fit_college_prop_specialist,
    fit_college_team_specialist,
    score_college_prop_specialist,
    score_college_team_market,
)
from v17.chunk2_multisport.nhl_prop_6market_specialist import (
    NHL_6_MARKETS,
    NHLPregamePlayerEvidence,
    NHLPropObservation,
    fit_nhl_6market_specialist,
    score_nhl_6market_prop,
    simulate_nhl_joint_draws,
)
from v17.chunk2_multisport.registered_sports_inventory import ALL_13_SPORTS, build_13_sport_inventory
from v17.nba_chunk2.chronological_validator import ChronologicalValidationError


def _college_team_rows(league: str, n: int = 70) -> list[CollegeTeamObservation]:
    rng = np.random.default_rng(101 if league == "NCAAF" else 202)
    t0 = datetime(2026, 9, 5, 17, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        sdt = t0 + timedelta(days=i)
        cdt = sdt - timedelta(hours=2)
        if league == "NCAAF":
            feats = {"power_rating_diff": float(rng.normal(0, 7)), "off_epa_diff": float(rng.normal(0, 0.15)),
                     "def_epa_diff": float(rng.normal(0, 0.15)), "qb_grade_diff": float(rng.normal(0, 10)),
                     "weather_wind_mph": float(rng.uniform(2, 18)), "home_flag": 1.0}
            mu_m, mu_t, sp, tot = 2.5 + 0.6 * feats["power_rating_diff"], 52.0 - 0.3 * feats["weather_wind_mph"], -2.5, 51.5
        else:
            feats = {"adjo_diff": float(rng.normal(0, 8)), "adjd_diff": float(rng.normal(0, 8)),
                     "adjt_proj": float(rng.normal(68.5, 3.0)), "rest_diff": float(rng.choice([-1, 0, 1])),
                     "neutral_site_flag": 0.0, "home_flag": 1.0}
            mu_m, mu_t, sp, tot = 3.2 + 0.5 * (feats["adjo_diff"] - feats["adjd_diff"]), 142.0 + 1.4 * (feats["adjt_proj"] - 68.5), -3.5, 142.5
        am = int(round(float(rng.normal(mu_m, 9.5))))
        at = max(14, int(round(float(rng.normal(mu_t, 10.5)))))
        hp = max(7, (at + am) // 2)
        rows.append(CollegeTeamObservation(
            league=league, event_id=f"{league}_EVT_{i:03d}", captured_at_utc=cdt.isoformat(),
            event_start_time_utc=sdt.isoformat(), availability_verified=True, features=feats,
            spread_line=sp, total_line=tot, actual_home_points=hp, actual_away_points=max(7, at - hp),
            home_qb_id="QB_H1" if league == "NCAAF" else "", away_qb_id="QB_A1" if league == "NCAAF" else "",
        ))
    return rows


def _college_prop_rows(league: str, n: int = 50) -> list[CollegePropObservation]:
    rng = np.random.default_rng(303 if league == "NCAAF" else 404)
    t0 = datetime(2026, 9, 5, 17, 0, tzinfo=timezone.utc)
    cfg = (
        [("PASSING_YARDS", 32.0, 7.6, 239.5), ("RUSHING_YARDS", 16.0, 4.9, 76.5), ("RECEIVING_YARDS", 7.0, 11.2, 74.5), ("TOUCHDOWNS", 16.0, 0.06, 0.5)]
        if league == "NCAAF"
        else [("POINTS", 30.0, 0.55, 16.5), ("REBOUNDS", 30.0, 0.22, 6.5), ("ASSISTS", 30.0, 0.14, 3.5), ("PRA", 30.0, 0.91, 26.5)]
    )
    rows = []
    for i in range(n):
        sdt = t0 + timedelta(days=i)
        cdt = sdt - timedelta(hours=2)
        for mkt, opp, rate, ln in cfg:
            val = float(max(0.0, rng.normal(opp * rate, max(12.0, opp * rate * 0.25)))) if "YARDS" in mkt else float(rng.poisson(max(0.2, opp * rate)))
            for side in ("MORE", "LESS"):
                rows.append(CollegePropObservation(
                    league=league, event_id=f"{league}_P_{i:03d}", player_id=f"{league}_PL_1", stat_type=mkt,
                    captured_at_utc=cdt.isoformat(), event_start_time_utc=sdt.isoformat(), availability_verified=True,
                    expected_opportunity=opp, rate_per_opportunity=rate, opponent_adj_factor=1.0, line=ln, direction=side, actual_value=val,
                ))
    return rows


def _nhl_prop_rows(n: int = 48) -> list[NHLPropObservation]:
    rng = np.random.default_rng(505)
    t0 = datetime(2026, 10, 12, 23, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        sdt = t0 + timedelta(days=i)
        cdt = sdt - timedelta(hours=1)
        ev = NHLPregamePlayerEvidence(
            event_id=f"NHL_EVT_{i:03d}", player_id="NHL_PL_1", team_id="DAL", opponent_team_id="COL",
            position_group="F", captured_at_utc=cdt.isoformat(), event_start_time_utc=sdt.isoformat(),
            data_source_id="NHL_OFFICIAL_API_GAMECENTER", availability_verified=True, line_combo_verified=True,
            starting_goalie_confirmed=True, opposing_starting_goalie_id="G_OPP_1", team_starting_goalie_id="G_DAL_1",
            ev_toi_proj=16.5, pp_toi_proj=3.5, pp_unit=1, sog_per_60=10.5, goal_conv_rate=0.13,
            assists_per_60=2.1, blocks_per_60=3.4, opp_shots_against_factor=1.03, opp_goalie_sv_pct=0.905,
            goalie_expected_shots_faced=29.0, goalie_expected_sv_pct=0.912,
        )
        sog = float(rng.poisson(3.4))
        goals = float(rng.binomial(int(sog), 0.13))
        assists = float(rng.poisson(0.75))
        pts = goals + assists
        blks = float(rng.poisson(1.2))
        saves = float(rng.binomial(int(max(12, rng.poisson(29.0))), 0.912))
        actuals = {"SHOTS_ON_GOAL": (sog, 2.5), "GOALS": (goals, 0.5), "ASSISTS": (assists, 0.5),
                   "POINTS": (pts, 0.5), "BLOCKED_SHOTS": (blks, 1.5), "GOALIE_SAVES": (saves, 26.5)}
        for mkt, (val, ln) in actuals.items():
            for side in ("MORE", "LESS"):
                rows.append(NHLPropObservation(evidence=ev, stat_type=mkt, line=ln, direction=side, actual_value=val))
    return rows


def test_college_ncaaf_and_ncaab_team_and_prop_specialists_plus_qb_invalidation() -> None:
    assert CAN_EXECUTE is False and PROBABILITY_PUBLISHABLE is False and TERMINAL_AUTHORITY == "V17_TERMINAL_REDUCER"
    cfb_obs = _college_team_rows("NCAAF", 65)
    cfb_art, cfb_m = fit_college_team_specialist("NCAAF", cfb_obs)
    cbb_art, cbb_m = fit_college_team_specialist("NCAAB", _college_team_rows("NCAAB", 65))
    assert len(cfb_m) == 6 and len(cbb_m) == 6

    # QB change must mutate material_state_digest; missing QB must fail closed
    base = cfb_obs[-1]
    swapped_qb = replace(base, home_qb_id="QB_BACKUP_2")
    r1 = score_college_team_market(cfb_art, "SPREAD", "HOME", -2.5, base)
    r2 = score_college_team_market(cfb_art, "SPREAD", "HOME", -2.5, swapped_qb)
    assert r1["material_state_digest"] != r2["material_state_digest"]
    with pytest.raises(ChronologicalValidationError) as exc:
        score_college_team_market(cfb_art, "MONEYLINE", "HOME", 0.0, replace(base, home_qb_id=""))
    assert exc.value.code == "MODEL_INPUTS_INSUFFICIENT"

    cfb_p_art, cfb_p_m = fit_college_prop_specialist("NCAAF", _college_prop_rows("NCAAF", 45), n_sims=600)
    cbb_p_art, cbb_p_m = fit_college_prop_specialist("NCAAB", _college_prop_rows("NCAAB", 45), n_sims=600)
    assert len(cfb_p_art.calibrators) == 8 and len(cbb_p_art.calibrators) == 8
    assert any("NCAAF_PASSING_YARDS" in k and "MORE" in k for k in cfb_p_m)
    assert any("NCAAB_PRA" in k and "MORE" in k for k in cbb_p_m)


def test_nhl_6market_props_physical_coherence_goalie_digest_and_rights_guard() -> None:
    rows = _nhl_prop_rows(48)
    art, metrics = fit_nhl_6market_specialist(rows, n_sims=800)
    assert len(art.supported_markets) == 6 and len(art.calibrators) == 12
    for mkt in NHL_6_MARKETS:
        assert f"NHL_{mkt}__MORE" in metrics and f"NHL_{mkt}__LESS" in metrics

    ev = rows[-1].evidence
    draws = simulate_nhl_joint_draws(ev, art.dispersion_by_market, n_sims=2000, seed=7)
    assert np.all(draws["GOALS"] <= draws["SHOTS_ON_GOAL"])
    assert np.allclose(draws["POINTS"], draws["GOALS"] + draws["ASSISTS"])

    # Goalie swap mutates material_state_digest; unconfirmed goalie or MoneyPuck fails closed
    s1 = score_nhl_6market_prop(art, ev, "SHOTS_ON_GOAL", 2.5, "MORE", n_sims=800)
    s2 = score_nhl_6market_prop(art, replace(ev, opposing_starting_goalie_id="G_BACKUP_99"), "SHOTS_ON_GOAL", 2.5, "MORE", n_sims=800)
    assert s1["material_state_digest"] != s2["material_state_digest"]

    with pytest.raises(ChronologicalValidationError) as exc_g:
        score_nhl_6market_prop(art, replace(ev, starting_goalie_confirmed=False), "GOALIE_SAVES", 26.5, "MORE")
    assert exc_g.value.code == "MODEL_INPUTS_INSUFFICIENT"

    with pytest.raises(ChronologicalValidationError) as exc_mp:
        score_nhl_6market_prop(art, replace(ev, data_source_id="MONEYPUCK_FREE"), "SHOTS_ON_GOAL", 2.5, "MORE")
    assert exc_mp.value.code == "NONCOMMERCIAL_SOURCE_FORBIDDEN"


def test_13_sport_inventory_and_real_on_disk_holdout_replay_audits() -> None:
    engine_root = pathlib.Path(__file__).resolve().parents[1]
    inv = build_13_sport_inventory(engine_root)
    assert inv["total_registered_sports"] == 13
    assert set(inv["sports"].keys()) == set(ALL_13_SPORTS)
    assert inv["can_execute"] is False and inv["terminal_authority"] == "V17_TERMINAL_REDUCER"
    audits = inv["real_holdout_replay_audits"]
    assert audits["NCAAF"]["status"] == "REAL_HOLDOUT_REPLAY_AUDITED"
    assert audits["NCAAF"]["total_replay_rows"] == 801
    assert audits["NCAAF"]["selected_side_audit"]["ece_delta"] < 0.0
    assert audits["NHL"]["status"] == "REAL_HOLDOUT_REPLAY_AUDITED"
    assert audits["NHL"]["total_replay_rows"] == 1226
    assert audits["NHL"]["selected_side_audit"]["brier_delta"] < 0.0


def test_college_prop_exact_line_full_game_score_contract() -> None:
    art, metrics = fit_college_prop_specialist("NCAAF", _college_prop_rows("NCAAF", 48), n_sims=500)
    assert art.period_scope == COLLEGE_PROP_PERIOD_SCOPE
    assert art.probability_target == "WIN_GIVEN_NON_PUSH"
    assert art.exact_line_calibrators
    assert art.diagnostic_pooled_calibrators  # diagnostic only; never used for exact score

    # Prefer a PASSING_YARDS observation whose exact-line stratum was fitted.
    obs = next(o for o in _college_prop_rows("NCAAF", 48) if o.stat_type == "PASSING_YARDS")
    # Use a line that exists in exact calibrators when possible.
    yard_keys = [k for k in art.exact_line_calibrators if "PASSING_YARDS" in k]
    assert yard_keys
    # Reconstruct line from key hex suffix.
    sample_key = yard_keys[0]
    line_hex = sample_key.split("LINE=")[1]
    line = float.fromhex(line_hex)
    side = "MORE" if "__MORE__" in sample_key else "LESS"
    ev = CollegePregamePropEvidence(
        league="NCAAF",
        event_id=obs.event_id,
        player_id=obs.player_id,
        stat_type="PASSING_YARDS",
        period_scope=COLLEGE_PROP_PERIOD_SCOPE,
        captured_at_utc=obs.captured_at_utc,
        event_start_time_utc=obs.event_start_time_utc,
        availability_verified=True,
        expected_opportunity=obs.expected_opportunity,
        rate_per_opportunity=obs.rate_per_opportunity,
        opponent_adj_factor=obs.opponent_adj_factor,
        source_snapshot_id="FIXTURE_SOURCE_SNAPSHOT",
        material_state_token=obs.material_state_token,
    )
    as_of = datetime.fromisoformat(obs.captured_at_utc)
    freshness = CollegePropFreshnessPolicy(max_age_seconds=6 * 3600)
    scored = score_college_prop_specialist(
        art,
        ev,
        "PASSING_YARDS",
        line,
        side,
        as_of=as_of,
        freshness=freshness,
        expected_material_digest=ev.material_state_digest(),
        n_sims=500,
        seed=7,
    )
    assert scored["period_scope"] == COLLEGE_PROP_PERIOD_SCOPE
    assert scored["probability_target"] == "WIN_GIVEN_NON_PUSH"
    assert scored["calibrator_key"] == exact_line_calibrator_key("NCAAF", "PASSING_YARDS", side, line)
    assert scored["per_line_qualification_claimed"] is False
    assert scored["unconditional_win_claimed"] is False
    assert scored["can_execute"] is False
    assert 0.0 < scored["calibrated_probability"] < 1.0
    # Integer yard support: push mass uses equality after rounding.
    assert scored["p_more_raw"] + scored["p_less_raw"] + scored["p_push_raw"] == pytest.approx(1.0, abs=1e-9)

    # Adjacent line must not fall back to nearest exact calibrator.
    adjacent = line + 1.0
    with pytest.raises(ChronologicalValidationError) as adj:
        score_college_prop_specialist(
            art, ev, "PASSING_YARDS", adjacent, side,
            as_of=as_of, freshness=freshness, expected_material_digest=ev.material_state_digest(), n_sims=200,
        )
    assert adj.value.code == "EXACT_STRATUM_CALIBRATOR_MISSING"

    # Caller cannot authorize 1H via evidence+expected_period; artifact period is authoritative.
    with pytest.raises(ChronologicalValidationError) as period:
        score_college_prop_specialist(
            art,
            replace(ev, period_scope="1H"),
            "PASSING_YARDS",
            line,
            side,
            as_of=as_of,
            freshness=freshness,
            expected_material_digest=replace(ev, period_scope="1H").material_state_digest(),
            n_sims=200,
        )
    assert period.value.code in {"PERIOD_SCOPE_MISMATCH", "PERIOD_SCOPE_UNSUPPORTED"}

    with pytest.raises(ChronologicalValidationError) as bad_dir:
        score_college_prop_specialist(
            art, ev, "PASSING_YARDS", line, "SIDEWAYS",
            as_of=as_of, freshness=freshness, expected_material_digest=ev.material_state_digest(), n_sims=200,
        )
    assert bad_dir.value.code == "INVALID_DIRECTION"

    stale_as_of = as_of + timedelta(minutes=30)
    with pytest.raises(ChronologicalValidationError) as stale:
        score_college_prop_specialist(
            art, ev, "PASSING_YARDS", line, side,
            as_of=stale_as_of, freshness=CollegePropFreshnessPolicy(max_age_seconds=1),
            expected_material_digest=ev.material_state_digest(), n_sims=200,
        )
    assert stale.value.code == "EVIDENCE_STALE"
    start = datetime.fromisoformat(obs.event_start_time_utc)
    with pytest.raises(ChronologicalValidationError) as started:
        score_college_prop_specialist(
            art, ev, "PASSING_YARDS", line, side,
            as_of=start, freshness=freshness, expected_material_digest=ev.material_state_digest(), n_sims=200,
        )
    assert started.value.code == "AS_OF_NOT_BEFORE_EVENT_START"

    with pytest.raises(ChronologicalValidationError) as digest:
        score_college_prop_specialist(
            art, ev, "PASSING_YARDS", line, side,
            as_of=as_of, freshness=freshness, expected_material_digest="deadbeef", n_sims=200,
        )
    assert digest.value.code == "MATERIAL_STATE_MISMATCH"

    with pytest.raises(ChronologicalValidationError) as src:
        score_college_prop_specialist(
            art, replace(ev, source_snapshot_id=""), "PASSING_YARDS", line, side,
            as_of=as_of, freshness=freshness,
            expected_material_digest=replace(ev, source_snapshot_id="").material_state_digest(), n_sims=200,
        )
    assert src.value.code == "MODEL_INPUTS_INSUFFICIENT"

    with pytest.raises(ChronologicalValidationError) as opp:
        bad_ev = replace(ev, expected_opportunity=float("nan"))
        score_college_prop_specialist(
            art, bad_ev, "PASSING_YARDS", line, side,
            as_of=as_of, freshness=freshness, expected_material_digest=bad_ev.material_state_digest(), n_sims=200,
        )
    assert opp.value.code == "MODEL_INPUTS_INSUFFICIENT"

    # NCAAB PRA path also fits exact-line buckets.
    cbb_art, _ = fit_college_prop_specialist("NCAAB", _college_prop_rows("NCAAB", 48), n_sims=500)
    assert any("PRA" in k for k in cbb_art.exact_line_calibrators)
    assert metrics  # holdout metrics computed (may include abstentions)
