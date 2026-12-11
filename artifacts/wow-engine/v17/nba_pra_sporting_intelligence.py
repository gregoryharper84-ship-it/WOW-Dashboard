"""Research-only NBA PRA sporting / player / opponent / personnel intelligence.

Completes the player, matchup, and personnel layers that market-discrepancy
Top-N selection previously skipped. Outputs are evidence packages and
utilization statuses only. Nothing here is governed probability, calibration,
publication authority, ranking authority, or execution authority.

can_execute=false unconditionally.
"""
from __future__ import annotations

from statistics import mean, pstdev
from typing import Any, Mapping, Sequence

from v17.basketball_pra_context_research import build_basketball_pra_context_pack

CAN_EXECUTE = False
VERSION = "WOW_NBA_PRA_SPORTING_INTELLIGENCE_V1"
PROBABILITY_AUTHORITY = "CONTROLLING_SPECIALIST_ONLY"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

STATUS_COMPLETE = "COMPLETE"
STATUS_PARTIAL = "PARTIAL"
STATUS_NOT_VERIFIED = "NOT_VERIFIED"
STATUS_NOT_COMPLETED = "NOT_COMPLETED"

REQUIRED_GAME_FIELDS = ("points", "rebounds", "assists", "minutes")


class NBAPraSportingIntelligenceError(ValueError):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _f(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _require_mapping(value: Any, code: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise NBAPraSportingIntelligenceError(code)
    return value


def _pra(game: Mapping[str, Any]) -> float | None:
    pts = _f(game.get("points"))
    reb = _f(game.get("rebounds"))
    ast = _f(game.get("assists"))
    if pts is None or reb is None or ast is None:
        return None
    return pts + reb + ast


def _normalize_games(games: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if not isinstance(games, Sequence) or isinstance(games, (str, bytes)):
        return []
    out: list[dict[str, Any]] = []
    for row in games:
        if not isinstance(row, Mapping):
            continue
        minutes = _f(row.get("minutes"))
        pra = _pra(row)
        if minutes is None or minutes <= 0 or pra is None:
            continue
        pts = float(row["points"])
        reb = float(row["rebounds"])
        ast = float(row["assists"])
        out.append(
            {
                "points": pts,
                "rebounds": reb,
                "assists": ast,
                "minutes": float(minutes),
                "pra": pra,
                "home": bool(row.get("home")) if row.get("home") is not None else None,
                "rest_days": _f(row.get("rest_days")),
                "back_to_back": bool(row.get("back_to_back")) if row.get("back_to_back") is not None else None,
                "opponent_id": str(row.get("opponent_id") or "").strip() or None,
                "team_pace": _f(row.get("team_pace")),
                "opponent_defensive_rating": _f(row.get("opponent_defensive_rating")),
                "usage_rate": _f(row.get("usage_rate")),
                "blowout_margin": _f(row.get("blowout_margin")),
            }
        )
    return out


def _window(games: Sequence[Mapping[str, Any]], n: int) -> list[Mapping[str, Any]]:
    return list(games[:n])


def _hit_rate(games: Sequence[Mapping[str, Any]], *, line: float, direction: str) -> float | None:
    if not games:
        return None
    side = str(direction or "").strip().upper()
    if side not in {"MORE", "LESS"}:
        return None
    hits = 0
    for game in games:
        pra = _f(game.get("pra"))
        if pra is None:
            return None
        if side == "MORE" and pra > line:
            hits += 1
        elif side == "LESS" and pra < line:
            hits += 1
    return hits / len(games)


def _layer(
    name: str,
    status: str,
    *,
    evidence: Mapping[str, Any] | None = None,
    blocker: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    return {
        "intelligence": name,
        "status": status,
        "evidence": dict(evidence or {}),
        "blocker": blocker,
        "notes": notes,
        "governed_probability": None,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": False,
    }


def build_recent_form_layers(
    games: Sequence[Mapping[str, Any]] | None,
    *,
    exact_line: float,
    direction: str,
) -> dict[str, dict[str, Any]]:
    """L3/L5/L10 means and hit rates as research evidence only."""
    normalized = _normalize_games(games)
    line = _f(exact_line)
    if line is None:
        return {
            "recent_player_performance": _layer(
                "Recent player performance",
                STATUS_NOT_VERIFIED,
                blocker="PRA_RECENT_FORM_LINE_INVALID",
            ),
            "last_3_5_10_game_hit_rates": _layer(
                "Last 3/5/10-game hit rates",
                STATUS_NOT_VERIFIED,
                blocker="PRA_RECENT_FORM_LINE_INVALID",
            ),
        }
    if len(normalized) < 3:
        return {
            "recent_player_performance": _layer(
                "Recent player performance",
                STATUS_NOT_VERIFIED,
                blocker="PRA_RECENT_FORM_INSUFFICIENT_GAMES",
                evidence={"prior_games": len(normalized)},
            ),
            "last_3_5_10_game_hit_rates": _layer(
                "Last 3/5/10-game hit rates",
                STATUS_NOT_VERIFIED,
                blocker="PRA_HIT_RATE_INSUFFICIENT_GAMES",
                evidence={"prior_games": len(normalized)},
            ),
        }

    windows = {
        "L3": _window(normalized, 3),
        "L5": _window(normalized, 5) if len(normalized) >= 5 else [],
        "L10": _window(normalized, 10) if len(normalized) >= 10 else [],
    }
    means = {
        key: mean(float(g["pra"]) for g in rows) if rows else None
        for key, rows in windows.items()
    }
    hit_rates = {
        key: _hit_rate(rows, line=line, direction=direction) if rows else None
        for key, rows in windows.items()
    }
    form_status = STATUS_COMPLETE if windows["L10"] else STATUS_PARTIAL
    hit_status = STATUS_COMPLETE if all(hit_rates[k] is not None for k in ("L3", "L5", "L10")) else STATUS_PARTIAL
    return {
        "recent_player_performance": _layer(
            "Recent player performance",
            form_status,
            evidence={
                "prior_games": len(normalized),
                "pra_means": means,
                "minutes_means": {
                    key: mean(float(g["minutes"]) for g in rows) if rows else None
                    for key, rows in windows.items()
                },
                "research_only_not_probability": True,
            },
            notes="Hit rates and means are research evidence only; never governing probability.",
        ),
        "last_3_5_10_game_hit_rates": _layer(
            "Last 3/5/10-game hit rates",
            hit_status,
            evidence={
                "exact_line": line,
                "direction": str(direction or "").strip().upper(),
                "hit_rates": hit_rates,
                "sample_sizes": {key: len(rows) for key, rows in windows.items()},
                "research_only_not_probability": True,
            },
        ),
    }


def build_usage_and_minutes_layers(
    games: Sequence[Mapping[str, Any]] | None,
    *,
    teammate_out_usage_delta: float | None = None,
) -> dict[str, dict[str, Any]]:
    normalized = _normalize_games(games)
    if len(normalized) < 5:
        return {
            "usage_rate_and_usage_redistribution": _layer(
                "Usage rate and usage redistribution",
                STATUS_NOT_VERIFIED,
                blocker="PRA_USAGE_INSUFFICIENT_GAMES",
                evidence={"prior_games": len(normalized)},
            ),
            "projected_minutes_and_workload": _layer(
                "Projected minutes and workload",
                STATUS_NOT_VERIFIED,
                blocker="PRA_MINUTES_INSUFFICIENT_GAMES",
                evidence={"prior_games": len(normalized)},
            ),
        }

    l5 = _window(normalized, 5)
    l10 = _window(normalized, 10) if len(normalized) >= 10 else l5
    # Window first, then collect usage from that exact window only.
    l5_usage = [float(g["usage_rate"]) for g in l5 if g.get("usage_rate") is not None]
    l10_usage = [float(g["usage_rate"]) for g in l10 if g.get("usage_rate") is not None]
    projected_minutes = mean(float(g["minutes"]) for g in l5)
    workload = {
        "l5_minutes_mean": projected_minutes,
        "l10_minutes_mean": mean(float(g["minutes"]) for g in l10),
        "l5_minutes_std": pstdev(float(g["minutes"]) for g in l5) if len(l5) > 1 else 0.0,
        "projected_minutes": projected_minutes,
    }

    if len(l5_usage) == 5:
        usage_evidence = {
            "usage_rate_mean": mean(l10_usage) if l10_usage else mean(l5_usage),
            "usage_rate_l5": mean(l5_usage),
            "usage_redistribution_delta": _f(teammate_out_usage_delta),
            "usage_samples_l5": len(l5_usage),
            "usage_samples_l10": len(l10_usage),
        }
        usage_status = STATUS_COMPLETE if teammate_out_usage_delta is not None else STATUS_PARTIAL
        usage_notes = None if teammate_out_usage_delta is not None else "Usage present; redistribution delta not supplied."
    elif l5_usage:
        usage_evidence = {
            "usage_rate_mean": mean(l10_usage) if l10_usage else mean(l5_usage),
            "usage_rate_l5": mean(l5_usage),
            "usage_redistribution_delta": _f(teammate_out_usage_delta),
            "usage_samples_l5": len(l5_usage),
            "usage_samples_l10": len(l10_usage),
            "l5_window_games": 5,
        }
        usage_status = STATUS_PARTIAL
        usage_notes = "L5 window incomplete for usage_rate; older games outside L5 are excluded."
    else:
        # Derive a minutes-share proxy only as research evidence, never as probability.
        total_min = sum(float(g["minutes"]) for g in l10)
        usage_evidence = {
            "usage_rate_mean": None,
            "usage_rate_l5": None,
            "minutes_share_proxy_research_only": True,
            "l10_minutes_total": total_min,
            "usage_redistribution_delta": _f(teammate_out_usage_delta),
            "usage_samples_l5": 0,
            "usage_samples_l10": len(l10_usage),
        }
        usage_status = STATUS_NOT_VERIFIED if not l10_usage else STATUS_PARTIAL
        usage_notes = "Explicit usage_rate absent in L5 window; minutes workload recorded without fabricating usage."

    return {
        "usage_rate_and_usage_redistribution": _layer(
            "Usage rate and usage redistribution",
            usage_status,
            evidence=usage_evidence,
            notes=usage_notes,
        ),
        "projected_minutes_and_workload": _layer(
            "Projected minutes and workload",
            STATUS_COMPLETE,
            evidence=workload,
        ),
    }


def build_pace_and_efficiency_layers(
    games: Sequence[Mapping[str, Any]] | None,
    *,
    team_offensive_rating: float | None = None,
    team_defensive_rating: float | None = None,
    opponent_offensive_rating: float | None = None,
    opponent_defensive_rating: float | None = None,
    team_pace: float | None = None,
    opponent_pace: float | None = None,
    league_pace: float | None = None,
    positional_vulnerability_score: float | None = None,
) -> dict[str, dict[str, Any]]:
    normalized = _normalize_games(games)
    off = _f(team_offensive_rating)
    deff = _f(team_defensive_rating)
    o_off = _f(opponent_offensive_rating)
    o_def = _f(opponent_defensive_rating)
    pace_team = _f(team_pace)
    pace_opp = _f(opponent_pace)
    pace_league = _f(league_pace) or 100.0
    pos = _f(positional_vulnerability_score)

    offense_status = STATUS_COMPLETE if off is not None else STATUS_NOT_VERIFIED
    defense_status = STATUS_COMPLETE if (deff is not None and o_def is not None) else (
        STATUS_PARTIAL if deff is not None or o_def is not None else STATUS_NOT_VERIFIED
    )
    positional_status = STATUS_COMPLETE if pos is not None else STATUS_NOT_VERIFIED

    pace_adj = None
    historical_baseline_pace = None
    pace_normalized_baseline = None
    pace_status = STATUS_NOT_VERIFIED
    pace_blocker = "PRA_PACE_EVIDENCE_MISSING"
    if normalized and pace_team is not None and pace_league > 0:
        window = _window(normalized, min(10, len(normalized)))
        paced_games = [
            g for g in window
            if _f(g.get("team_pace")) is not None and float(g["team_pace"]) > 0
        ]
        if paced_games:
            # Normalize each historical PRA observation to league pace before
            # applying upcoming expected pace (avoid double-counting game pace).
            normalized_pras = [
                float(g["pra"]) * (pace_league / float(g["team_pace"]))
                for g in paced_games
            ]
            historical_baseline_pace = mean(float(g["team_pace"]) for g in paced_games)
            pace_normalized_baseline = mean(normalized_pras)
            expected_pace = pace_team if pace_opp is None else (pace_team + pace_opp) / 2.0
            pace_adj = pace_normalized_baseline * (expected_pace / pace_league)
            if pace_opp is not None and len(paced_games) == len(window):
                pace_status = STATUS_COMPLETE
                pace_blocker = None
            else:
                pace_status = STATUS_PARTIAL
                pace_blocker = (
                    "PRA_PACE_OPPONENT_MISSING"
                    if pace_opp is None
                    else "PRA_PACE_HISTORICAL_BASELINE_PARTIAL"
                )
        else:
            pace_status = STATUS_NOT_COMPLETED
            pace_blocker = "PRA_PACE_HISTORICAL_BASELINE_MISSING"

    return {
        "offensive_efficiency": _layer(
            "Offensive efficiency",
            offense_status,
            evidence={"team_offensive_rating": off, "opponent_offensive_rating": o_off},
            blocker=None if offense_status == STATUS_COMPLETE else "PRA_OFFENSIVE_EFFICIENCY_MISSING",
        ),
        "defensive_efficiency": _layer(
            "Defensive efficiency",
            defense_status,
            evidence={"team_defensive_rating": deff, "opponent_defensive_rating": o_def},
            blocker=None if defense_status != STATUS_NOT_VERIFIED else "PRA_DEFENSIVE_EFFICIENCY_MISSING",
        ),
        "opponent_positional_vulnerabilities": _layer(
            "Opponent positional vulnerabilities",
            positional_status,
            evidence={"positional_vulnerability_score": pos},
            blocker=None if positional_status == STATUS_COMPLETE else "PRA_POSITIONAL_VULNERABILITY_MISSING",
        ),
        "pace_adjusted_projections": _layer(
            "Pace-adjusted projections",
            pace_status,
            evidence={
                "team_pace": pace_team,
                "opponent_pace": pace_opp,
                "league_pace": pace_league,
                "historical_baseline_pace": historical_baseline_pace,
                "pace_normalized_pra_baseline": pace_normalized_baseline,
                "pace_adjusted_pra_projection": pace_adj,
                "research_only_not_probability": True,
            },
            blocker=pace_blocker,
        ),
    }


def build_splits_rest_opponent_script_layers(
    games: Sequence[Mapping[str, Any]] | None,
    *,
    upcoming_home: bool | None = None,
    upcoming_rest_days: float | None = None,
    upcoming_back_to_back: bool | None = None,
    opponent_id: str | None = None,
    opponent_allowed_pra: float | None = None,
    blowout_risk_score: float | None = None,
    game_script_dependency_score: float | None = None,
) -> dict[str, dict[str, Any]]:
    normalized = _normalize_games(games)
    home_games = [g for g in normalized if g.get("home") is True]
    away_games = [g for g in normalized if g.get("home") is False]
    if home_games and away_games:
        splits = {
            "home_pra_mean": mean(float(g["pra"]) for g in home_games),
            "away_pra_mean": mean(float(g["pra"]) for g in away_games),
            "home_games": len(home_games),
            "away_games": len(away_games),
            "upcoming_home": upcoming_home,
        }
        split_status = STATUS_COMPLETE
        split_blocker = None
    elif home_games or away_games:
        splits = {
            "home_pra_mean": mean(float(g["pra"]) for g in home_games) if home_games else None,
            "away_pra_mean": mean(float(g["pra"]) for g in away_games) if away_games else None,
            "home_games": len(home_games),
            "away_games": len(away_games),
            "upcoming_home": upcoming_home,
        }
        split_status = STATUS_PARTIAL
        split_blocker = "PRA_HOME_AWAY_SPLIT_PARTIAL"
    else:
        splits = {"upcoming_home": upcoming_home}
        split_status = STATUS_NOT_VERIFIED
        split_blocker = "PRA_HOME_AWAY_SPLIT_MISSING"

    rest_days = _f(upcoming_rest_days)
    b2b = upcoming_back_to_back
    if b2b is None and rest_days is not None:
        b2b = rest_days <= 0
    if rest_days is not None or b2b is not None:
        rest_status = STATUS_COMPLETE
        rest_blocker = None
        rest_evidence = {
            "upcoming_rest_days": rest_days,
            "upcoming_back_to_back": b2b,
            "historical_b2b_games": sum(1 for g in normalized if g.get("back_to_back") is True),
        }
    else:
        rest_status = STATUS_NOT_VERIFIED
        rest_blocker = "PRA_REST_FATIGUE_MISSING"
        rest_evidence = {}

    opp = str(opponent_id or "").strip() or None
    hist = [g for g in normalized if opp and g.get("opponent_id") == opp]
    allowed = _f(opponent_allowed_pra)
    if hist or allowed is not None:
        hist_status = STATUS_COMPLETE if (hist and allowed is not None) else STATUS_PARTIAL
        hist_blocker = None if hist_status == STATUS_COMPLETE else "PRA_HISTORICAL_OPPONENT_PARTIAL"
        hist_evidence = {
            "opponent_id": opp,
            "games_vs_opponent": len(hist),
            "pra_mean_vs_opponent": mean(float(g["pra"]) for g in hist) if hist else None,
            "opponent_allowed_pra": allowed,
        }
    else:
        hist_status = STATUS_NOT_VERIFIED
        hist_blocker = "PRA_HISTORICAL_OPPONENT_MISSING"
        hist_evidence = {"opponent_id": opp}

    blow = _f(blowout_risk_score)
    script = _f(game_script_dependency_score)
    if blow is not None or script is not None:
        script_status = STATUS_COMPLETE if blow is not None and script is not None else STATUS_PARTIAL
        script_blocker = None if script_status == STATUS_COMPLETE else "PRA_GAME_SCRIPT_PARTIAL"
        margins = [g["blowout_margin"] for g in normalized if g.get("blowout_margin") is not None]
        script_evidence = {
            "blowout_risk_score": blow,
            "game_script_dependency_score": script,
            "historical_blowout_margin_mean": mean(float(m) for m in margins) if margins else None,
        }
    else:
        script_status = STATUS_NOT_VERIFIED
        script_blocker = "PRA_GAME_SCRIPT_MISSING"
        script_evidence = {}

    return {
        "home_away_performance_splits": _layer(
            "Home/away performance splits",
            split_status,
            evidence=splits,
            blocker=split_blocker,
        ),
        "rest_fatigue_and_back_to_back_games": _layer(
            "Rest, fatigue and back-to-back games",
            rest_status,
            evidence=rest_evidence,
            blocker=rest_blocker,
        ),
        "historical_opponent_performance": _layer(
            "Historical opponent performance",
            hist_status,
            evidence=hist_evidence,
            blocker=hist_blocker,
        ),
        "blowout_and_game_script_intelligence": _layer(
            "Blowout and game-script intelligence",
            script_status,
            evidence=script_evidence,
            blocker=script_blocker,
        ),
    }


def build_personnel_layers(
    *,
    injury_report: Mapping[str, Any] | None = None,
    starting_lineup: Mapping[str, Any] | None = None,
    rotation_notes: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    injury = injury_report if isinstance(injury_report, Mapping) else None
    lineup = starting_lineup if isinstance(starting_lineup, Mapping) else None
    rotation = rotation_notes if isinstance(rotation_notes, Mapping) else None

    if injury and injury.get("confirmed") is True:
        injury_status = STATUS_COMPLETE
        injury_blocker = None
    elif injury:
        injury_status = STATUS_PARTIAL
        injury_blocker = "PRA_INJURY_UNCONFIRMED"
    else:
        injury_status = STATUS_NOT_VERIFIED
        injury_blocker = "PRA_INJURY_EVIDENCE_MISSING"

    if lineup and lineup.get("confirmed") is True and lineup.get("starters"):
        lineup_status = STATUS_COMPLETE
        lineup_blocker = None
    elif lineup:
        lineup_status = STATUS_PARTIAL
        lineup_blocker = "PRA_LINEUP_UNCONFIRMED"
    else:
        lineup_status = STATUS_NOT_VERIFIED
        lineup_blocker = "PRA_LINEUP_EVIDENCE_MISSING"

    return {
        "injury_and_personnel_intelligence": _layer(
            "Injury and personnel intelligence",
            injury_status,
            evidence=dict(injury or {}),
            blocker=injury_blocker,
        ),
        "starting_lineup_and_rotation_intelligence": _layer(
            "Starting lineup and rotation intelligence",
            lineup_status,
            evidence={
                "starting_lineup": dict(lineup or {}),
                "rotation_notes": dict(rotation or {}),
            },
            blocker=lineup_blocker,
        ),
    }


def build_pra_covariance_layer(games: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    """Joint PTS/REB/AST covariance from prior games; never independent multiplication."""
    normalized = _normalize_games(games)
    if len(normalized) < 5:
        return _layer(
            "Points, rebounds and assists covariance",
            STATUS_NOT_VERIFIED,
            blocker="PRA_COVARIANCE_INSUFFICIENT_GAMES",
            evidence={"prior_games": len(normalized)},
        )

    pts = [float(g["points"]) for g in normalized]
    reb = [float(g["rebounds"]) for g in normalized]
    ast = [float(g["assists"]) for g in normalized]
    n = len(normalized)
    mean_pts, mean_reb, mean_ast = mean(pts), mean(reb), mean(ast)

    def _cov(a: Sequence[float], b: Sequence[float], mean_a: float, mean_b: float) -> float:
        return sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b)) / n

    cov = {
        "points_rebounds": _cov(pts, reb, mean_pts, mean_reb),
        "points_assists": _cov(pts, ast, mean_pts, mean_ast),
        "rebounds_assists": _cov(reb, ast, mean_reb, mean_ast),
        "points_var": _cov(pts, pts, mean_pts, mean_pts),
        "rebounds_var": _cov(reb, reb, mean_reb, mean_reb),
        "assists_var": _cov(ast, ast, mean_ast, mean_ast),
    }
    return _layer(
        "Points, rebounds and assists covariance",
        STATUS_COMPLETE,
        evidence={
            "sample_games": n,
            "component_means": {"points": mean_pts, "rebounds": mean_reb, "assists": mean_ast},
            "covariance": cov,
            "independent_component_multiplication_permitted": False,
            "research_only_not_probability": True,
        },
        notes="Covariance is research evidence for joint PRA dependence; not a publishable probability.",
    )


def build_sporting_intelligence_pack(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Assemble all sporting/player/opponent/personnel PRA research layers."""
    payload = _require_mapping(bundle, "PRA_SPORTING_BUNDLE_INVALID")
    games = payload.get("prior_games")
    exact_line = payload.get("exact_line")
    direction = str(payload.get("direction") or "").strip().upper()

    layers: dict[str, dict[str, Any]] = {}
    layers.update(
        build_recent_form_layers(games, exact_line=float(_f(exact_line) or 0.0), direction=direction)
        if _f(exact_line) is not None
        else {
            "recent_player_performance": _layer(
                "Recent player performance",
                STATUS_NOT_VERIFIED,
                blocker="PRA_EXACT_LINE_REQUIRED",
            ),
            "last_3_5_10_game_hit_rates": _layer(
                "Last 3/5/10-game hit rates",
                STATUS_NOT_VERIFIED,
                blocker="PRA_EXACT_LINE_REQUIRED",
            ),
        }
    )
    layers.update(
        build_usage_and_minutes_layers(
            games,
            teammate_out_usage_delta=_f(payload.get("teammate_out_usage_delta")),
        )
    )
    layers.update(
        build_pace_and_efficiency_layers(
            games,
            team_offensive_rating=_f(payload.get("team_offensive_rating")),
            team_defensive_rating=_f(payload.get("team_defensive_rating")),
            opponent_offensive_rating=_f(payload.get("opponent_offensive_rating")),
            opponent_defensive_rating=_f(payload.get("opponent_defensive_rating")),
            team_pace=_f(payload.get("team_pace")),
            opponent_pace=_f(payload.get("opponent_pace")),
            league_pace=_f(payload.get("league_pace")),
            positional_vulnerability_score=_f(payload.get("positional_vulnerability_score")),
        )
    )
    layers.update(
        build_splits_rest_opponent_script_layers(
            games,
            upcoming_home=payload.get("upcoming_home") if isinstance(payload.get("upcoming_home"), bool) else None,
            upcoming_rest_days=_f(payload.get("upcoming_rest_days")),
            upcoming_back_to_back=payload.get("upcoming_back_to_back")
            if isinstance(payload.get("upcoming_back_to_back"), bool)
            else None,
            opponent_id=str(payload.get("opponent_id") or "").strip() or None,
            opponent_allowed_pra=_f(payload.get("opponent_allowed_pra")),
            blowout_risk_score=_f(payload.get("blowout_risk_score")),
            game_script_dependency_score=_f(payload.get("game_script_dependency_score")),
        )
    )
    layers.update(
        build_personnel_layers(
            injury_report=payload.get("injury_report") if isinstance(payload.get("injury_report"), Mapping) else None,
            starting_lineup=payload.get("starting_lineup") if isinstance(payload.get("starting_lineup"), Mapping) else None,
            rotation_notes=payload.get("rotation_notes") if isinstance(payload.get("rotation_notes"), Mapping) else None,
        )
    )
    layers["points_rebounds_assists_covariance"] = build_pra_covariance_layer(games)

    # Optional cross-league context contract; absent inputs preserve legacy callers.
    basketball_context = payload.get("basketball_context")
    if isinstance(basketball_context, Mapping):
        context_pack = build_basketball_pra_context_pack(basketball_context, expected_league="NBA")
        layers.update(context_pack["layers"])

    # Identity / schedule layers are caller-affirmed when bundle marks them complete.
    if payload.get("player_identity_verified") is True and payload.get("exact_pra_line_verified") is True:
        layers["player_identity_and_exact_pra_lines"] = _layer(
            "Player identity and exact PRA lines",
            STATUS_COMPLETE,
            evidence={
                "player": payload.get("player"),
                "exact_line": payload.get("exact_line"),
                "direction": direction,
            },
        )
    else:
        layers["player_identity_and_exact_pra_lines"] = _layer(
            "Player identity and exact PRA lines",
            STATUS_NOT_VERIFIED,
            blocker="PRA_PLAYER_OR_LINE_UNVERIFIED",
        )

    if payload.get("schedule_matchup_verified") is True:
        layers["nba_schedule_and_matchup_verification"] = _layer(
            "NBA schedule and matchup verification",
            STATUS_COMPLETE,
            evidence={
                "event_id": payload.get("event_id"),
                "opponent_id": payload.get("opponent_id"),
            },
        )
    else:
        layers["nba_schedule_and_matchup_verification"] = _layer(
            "NBA schedule and matchup verification",
            STATUS_NOT_VERIFIED,
            blocker="PRA_SCHEDULE_MATCHUP_UNVERIFIED",
        )

    complete_n = sum(1 for row in layers.values() if row["status"] == STATUS_COMPLETE)
    return {
        "version": VERSION,
        "domain": "SPORTING_PLAYER_OPPONENT_PERSONNEL",
        "layers": layers,
        "layer_count": len(layers),
        "complete_count": complete_n,
        "all_complete": complete_n == len(layers),
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "NBAPraSportingIntelligenceError",
    "STATUS_COMPLETE",
    "STATUS_NOT_COMPLETED",
    "STATUS_NOT_VERIFIED",
    "STATUS_PARTIAL",
    "VERSION",
    "build_sporting_intelligence_pack",
]
