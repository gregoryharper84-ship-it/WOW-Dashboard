"""Research-only shared CBB/NBA PRA context guards.

This module consumes caller-supplied, source-verified evidence. It does not
collect data, fit sporting coefficients, publish probabilities, or promote a
prop specialist. PRA is never reconciled directly against a team points total.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from math import isfinite
from statistics import mean, pstdev
from typing import Any

CAN_EXECUTE = False
VERSION = "WOW_BASKETBALL_PRA_CONTEXT_RESEARCH_V1"
PROBABILITY_AUTHORITY = "CONTROLLING_SPECIALIST_ONLY"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
COMPONENTS = ("PTS", "REB", "AST")
ROLE_NAMES = frozenset({"STARTER", "BENCH"})
LEAGUE_ALIASES = {"NBA": "NBA", "NCAAB": "NCAAB", "CBB": "NCAAB", "COLLEGE BASKETBALL": "NCAAB"}


class BasketballPraContextError(ValueError):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def canonical_league(value: Any) -> str:
    league = " ".join(str(value or "").strip().upper().replace("_", " ").split())
    result = LEAGUE_ALIASES.get(league)
    if result is None:
        raise BasketballPraContextError("BASKETBALL_LEAGUE_UNSUPPORTED")
    return result


def _utc(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("TIMESTAMP_INVALID")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("TIMESTAMP_INVALID")
    return parsed.astimezone(timezone.utc)


def _number(value: Any, *, signed: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError("NUMERIC_INVALID")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("NUMERIC_INVALID") from exc
    if not isfinite(number) or (not signed and number < 0):
        raise ValueError("NUMERIC_INVALID")
    return number


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        char in "0123456789abcdef" for char in value
    )


def _layer(name: str, status: str, *, evidence: Mapping[str, Any] | None = None,
           blocker: str | None = None, notes: str | None = None) -> dict[str, Any]:
    return {
        "intelligence": name, "status": status, "evidence": dict(evidence or {}),
        "blocker": blocker, "notes": notes, "governed_probability": None,
        "calibrated_probability": None, "calibrated_lower_bound": None,
        "probability_publishable": False, "rank_eligible": False,
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY, "can_execute": False,
    }


def _source_record(record: Any, *, event_id: str, as_of: datetime) -> tuple[bool, str | None]:
    if not isinstance(record, Mapping):
        return False, "SOURCE_RECORD_MISSING"
    if (str(record.get("event_id") or "") != event_id
            or not str(record.get("source_id") or "").strip()
            or record.get("verification_status") != "PASS"
            or record.get("source_use_authorized") is not True):
        return False, "SOURCE_IDENTITY_OR_AUTHORIZATION_UNVERIFIED"
    try:
        captured = _utc(record.get("captured_at_utc"))
    except (TypeError, ValueError):
        return False, "SOURCE_TIMESTAMP_INVALID"
    if captured > as_of:
        return False, "SOURCE_CAPTURE_AFTER_DECISION"
    return True, None


def implied_team_points(game_total: Any, team_spread_from_team_perspective: Any) -> dict[str, Any]:
    """Derive market-implied team points; negative spread means this team is favored."""
    total = _number(game_total)
    spread = _number(team_spread_from_team_perspective, signed=True)
    if total <= 0:
        raise BasketballPraContextError("GAME_TOTAL_INVALID")
    team_points = (total - spread) / 2.0
    opponent_points = (total + spread) / 2.0
    if min(team_points, opponent_points) < 0:
        raise BasketballPraContextError("IMPLIED_TEAM_POINTS_INVALID")
    return {"team_implied_points": team_points, "opponent_implied_points": opponent_points,
            "market_context_only": True, "governed_probability": None, "can_execute": False}


def build_opponent_environment_layer(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate opponent-adjusted efficiency and tempo without inventing coefficients."""
    try:
        if not isinstance(payload, Mapping):
            raise ValueError("OPPONENT_ENVIRONMENT_MISSING")
        league = canonical_league(payload.get("league"))
        event_id = str(payload.get("event_id") or "").strip()
        team_id = str(payload.get("team_id") or "").strip()
        opponent_id = str(payload.get("opponent_id") or "").strip()
        as_of = _utc(payload.get("decision_as_of_utc"))
        if not event_id or not team_id or not opponent_id or team_id == opponent_id:
            raise ValueError("OPPONENT_EVENT_IDENTITY_INVALID")
        ok, reason = _source_record(payload.get("source_record"), event_id=event_id, as_of=as_of)
        if not ok:
            raise ValueError(reason)
        metrics = payload.get("metrics")
        if not isinstance(metrics, Mapping):
            raise ValueError("OPPONENT_METRICS_MISSING")
        if league == "NBA":
            required = ("team_pace", "opponent_pace", "league_pace", "team_offensive_rating",
                        "opponent_defensive_rating", "league_average_defensive_rating")
            values = {key: _number(metrics.get(key)) for key in required}
            if min(values["team_pace"], values["opponent_pace"], values["league_pace"],
                   values["league_average_defensive_rating"]) <= 0:
                raise ValueError("OPPONENT_METRICS_INVALID")
            expected_pace = (values["team_pace"] + values["opponent_pace"]) / 2.0
            pace_ratio = expected_pace / values["league_pace"]
            defense_delta = values["opponent_defensive_rating"] - values["league_average_defensive_rating"]
            defense_basis = "NBA_DEFENSIVE_RATING_POINTS_ALLOWED_PER_100"
        else:
            required = ("team_adj_o", "team_adj_d", "team_adj_t", "opponent_adj_o",
                        "opponent_adj_d", "opponent_adj_t", "league_average_adj_d", "league_average_adj_t")
            values = {key: _number(metrics.get(key)) for key in required}
            if min(values["team_adj_t"], values["opponent_adj_t"],
                   values["league_average_adj_t"], values["league_average_adj_d"]) <= 0:
                raise ValueError("OPPONENT_METRICS_INVALID")
            expected_pace = (values["team_adj_t"] + values["opponent_adj_t"]) / 2.0
            pace_ratio = expected_pace / values["league_average_adj_t"]
            defense_delta = values["opponent_adj_d"] - values["league_average_adj_d"]
            defense_basis = "NCAAB_ADJD_POINTS_ALLOWED_PER_100"
        return _layer(
            "Opponent-adjusted efficiency and tempo", "COMPLETE",
            evidence={
                "league": league, "event_id": event_id, "team_id": team_id, "opponent_id": opponent_id,
                "source_id": payload["source_record"]["source_id"], "metrics": values,
                "expected_game_pace": expected_pace, "pace_ratio_to_league": pace_ratio,
                "opponent_defense_delta_to_league": defense_delta,
                "defense_metric_semantics": defense_basis,
                "higher_defensive_value_means_more_points_allowed": True,
                "projection_adjustment_factor": None, "projection_adjustment_applied": False,
                "research_only_not_probability": True,
            },
            notes="Context features are recorded; no fitted opponent coefficient or projection multiplier is invented.",
        )
    except (ValueError, TypeError, KeyError, BasketballPraContextError) as exc:
        code = exc.code if isinstance(exc, BasketballPraContextError) else str(exc)
        return _layer("Opponent-adjusted efficiency and tempo", "NOT_VERIFIED",
                      blocker=code or "OPPONENT_CONTEXT_INVALID")


def build_symmetric_team_availability_layer(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Require fresh, verified reports for both teams before rotation-linked research."""
    blockers: list[str] = []
    if not isinstance(payload, Mapping):
        return _layer("Symmetric team availability gate", "NOT_VERIFIED",
                      blocker="SYMMETRIC_TEAM_AVAILABILITY_MISSING")
    try:
        event_id = str(payload.get("event_id") or "").strip()
        home = str(payload.get("home_team_id") or "").strip()
        away = str(payload.get("away_team_id") or "").strip()
        candidate_team = str(payload.get("candidate_team_id") or "").strip()
        candidate_player = str(payload.get("candidate_player_id") or "").strip()
        as_of = _utc(payload.get("decision_as_of_utc"))
        max_age = _number(payload.get("max_age_seconds"))
        if not event_id or not home or not away or home == away or candidate_team not in {home, away} or not candidate_player:
            raise ValueError("AVAILABILITY_EVENT_IDENTITY_INVALID")
        if max_age <= 0:
            raise ValueError("AVAILABILITY_MAX_AGE_INVALID")
        reports = payload.get("team_reports")
        if not isinstance(reports, Sequence) or isinstance(reports, (str, bytes)):
            reports = []
        by_team: dict[str, Mapping[str, Any]] = {}
        for report in reports:
            if not isinstance(report, Mapping):
                blockers.append("TEAM_REPORT_SHAPE_INVALID")
                continue
            team = str(report.get("team_id") or "").strip()
            if team in by_team:
                blockers.append(f"TEAM_REPORT_DUPLICATE:{team}")
                continue
            by_team[team] = report
        for team in (home, away):
            report = by_team.get(team)
            if report is None:
                blockers.append(f"TEAM_REPORT_MISSING:{team}")
                continue
            if (str(report.get("event_id") or "") != event_id
                    or not str(report.get("source_id") or "").strip()
                    or not str(report.get("source_kind") or "").strip()
                    or report.get("verification_status") != "PASS"
                    or report.get("source_use_authorized") is not True):
                blockers.append(f"TEAM_REPORT_UNVERIFIED:{team}")
                continue
            try:
                captured = _utc(report.get("captured_at_utc"))
            except (TypeError, ValueError):
                blockers.append(f"TEAM_REPORT_TIMESTAMP_INVALID:{team}")
                continue
            age = (as_of - captured).total_seconds()
            if age < 0 or age > max_age:
                blockers.append(f"TEAM_REPORT_STALE:{team}")
            if report.get("report_status") != "COMPLETE":
                blockers.append(f"TEAM_INJURY_REPORT_PENDING:{team}")
            if report.get("lineup_status") != "CONFIRMED":
                blockers.append(f"TEAM_LINEUP_UNCONFIRMED:{team}")
            unresolved = report.get("unresolved_major_usage") or []
            if not isinstance(unresolved, Sequence) or isinstance(unresolved, (str, bytes)):
                blockers.append(f"TEAM_UNRESOLVED_STATUS_SHAPE_INVALID:{team}")
                unresolved = []
            for item in unresolved:
                if not isinstance(item, Mapping):
                    blockers.append(f"TEAM_UNRESOLVED_STATUS_SHAPE_INVALID:{team}")
                    continue
                status = str(item.get("status") or "").upper()
                materiality = str(item.get("materiality") or "").upper()
                if status in {"QUESTIONABLE", "DOUBTFUL", "GTD", "GAME_TIME_DECISION"} and (
                    materiality == "MAJOR_USAGE" or item.get("role_critical") is True
                ):
                    blockers.append(f"UNRESOLVED_MAJOR_USAGE:{team}:{str(item.get('player_id') or 'UNKNOWN')}")
            players_list = report.get("players") or []
            if isinstance(players_list, Sequence) and not isinstance(players_list, (str, bytes)):
                seen_players: dict[str, str] = {}
                for prow in players_list:
                    if not isinstance(prow, Mapping):
                        blockers.append(f"TEAM_PLAYER_ROW_SHAPE_INVALID:{team}")
                        continue
                    pid = str(prow.get("player_id") or "").strip()
                    pstatus = str(prow.get("status") or "").strip().upper()
                    if not pid:
                        blockers.append(f"TEAM_PLAYER_ID_MISSING:{team}")
                        continue
                    if pid in seen_players:
                        blockers.append(f"TEAM_PLAYER_AVAILABILITY_CONFLICT:{team}:{pid}")
                    else:
                        seen_players[pid] = pstatus
        candidate_report = by_team.get(candidate_team)
        candidate_row = None
        if candidate_report is not None:
            players = candidate_report.get("players") or []
            if isinstance(players, Sequence) and not isinstance(players, (str, bytes)):
                matching_rows = [
                    row for row in players
                    if isinstance(row, Mapping) and str(row.get("player_id") or "").strip() == candidate_player
                ]
                if len(matching_rows) > 1:
                    blockers.append("CANDIDATE_PLAYER_AVAILABILITY_CONFLICT")
                elif len(matching_rows) == 1:
                    candidate_row = matching_rows[0]
        if candidate_row is None:
            blockers.append("CANDIDATE_PLAYER_AVAILABILITY_MISSING")
        else:
            if str(candidate_row.get("status") or "").upper() not in {"AVAILABLE", "ACTIVE", "CONFIRMED"}:
                blockers.append("CANDIDATE_PLAYER_NOT_CONFIRMED_AVAILABLE")
            if str(candidate_row.get("role") or "").upper() not in ROLE_NAMES or candidate_row.get("role_confirmed") is not True:
                blockers.append("CANDIDATE_PLAYER_ROLE_UNCONFIRMED")
        blockers = sorted(set(blockers))
        passed = not blockers
        return _layer(
            "Symmetric team availability gate", "COMPLETE" if passed else "NOT_VERIFIED",
            evidence={
                "gate_status": "PASS" if passed else "HOLD", "event_id": event_id,
                "expected_teams": [home, away],
                "reported_teams": sorted(team for team in (home, away) if team in by_team),
                "candidate_team_id": candidate_team, "candidate_player_id": candidate_player,
                "candidate_role": str((candidate_row or {}).get("role") or "").upper() or None,
                "blockers": blockers, "both_team_reports_required": True,
                "all_rotation_linked_props_hold_on_material_unresolved_status": True,
            },
            blocker=None if passed else blockers[0],
            notes="Shape and timestamp checks do not independently authenticate the source; the adapter must verify source identity and rights.",
        )
    except (ValueError, TypeError, KeyError) as exc:
        return _layer("Symmetric team availability gate", "NOT_VERIFIED",
                      blocker=str(exc) or "SYMMETRIC_TEAM_AVAILABILITY_INVALID")


def _summary(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    if not rows:
        return None
    minutes = [float(row["minutes"]) for row in rows]
    values = {key: [float(row[key]) for row in rows] for key in COMPONENTS}
    pra = [sum(values[key][index] for key in COMPONENTS) for index in range(len(rows))]
    total_minutes = sum(minutes)
    return {
        "n": len(rows), "mean_minutes": mean(minutes), "mean_pts": mean(values["PTS"]),
        "mean_reb": mean(values["REB"]), "mean_ast": mean(values["AST"]),
        "mean_pra": mean(pra), "std_pra": pstdev(pra) if len(pra) > 1 else 0.0,
        "pra_per_minute": sum(pra) / total_minutes if total_minutes else None,
    }


def build_role_regime_layer(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep starter, bench and teammate on/off cohorts separate; never pool role shifts."""
    if not isinstance(payload, Mapping):
        return _layer("Role-regime and teammate cohorts", "NOT_VERIFIED", blocker="ROLE_HISTORY_MISSING")
    try:
        as_of = _utc(payload.get("decision_as_of_utc"))
        target_event_id = str(payload.get("target_event_id") or "").strip()
        if not target_event_id:
            raise ValueError("ROLE_HISTORY_TARGET_EVENT_ID_MISSING")
        expected_player_id = str(payload.get("player_id") or "").strip()
        expected_team_id = str(payload.get("current_team_id") or payload.get("team_id") or "").strip()
        expected_sport = str(payload.get("sport") or "").strip().upper()
        current_role = str(payload.get("current_role") or "").upper()
        if current_role not in ROLE_NAMES:
            raise ValueError("CURRENT_ROLE_UNCONFIRMED")
        minimum = payload.get("minimum_role_games", 5)
        if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
            raise ValueError("ROLE_MINIMUM_INVALID")
        history = payload.get("history")
        if not isinstance(history, Sequence) or isinstance(history, (str, bytes)):
            raise ValueError("ROLE_HISTORY_INVALID")
        seen: set[str] = set()
        seen_player_ids: set[str] = set()
        seen_sports: set[str] = set()
        normalized: list[dict[str, Any]] = []
        for row in history:
            if not isinstance(row, Mapping):
                raise ValueError("ROLE_HISTORY_ROW_INVALID")
            event = str(row.get("event_id") or "").strip()
            if event == target_event_id:
                raise ValueError("ROLE_HISTORY_TARGET_EVENT_LEAKAGE")
            row_player_id = str(row.get("player_id") or "").strip()
            if expected_player_id:
                if row_player_id != expected_player_id:
                    raise ValueError("ROLE_HISTORY_PLAYER_IDENTITY_MISMATCH")
            elif row_player_id:
                seen_player_ids.add(row_player_id)
                if len(seen_player_ids) > 1:
                    raise ValueError("ROLE_HISTORY_PLAYER_IDENTITY_MISMATCH")
            row_sport = str(row.get("sport") or "").strip().upper()
            if expected_sport:
                if not row_sport or row_sport != expected_sport:
                    raise ValueError("ROLE_HISTORY_SPORT_MISMATCH")
            elif row_sport:
                seen_sports.add(row_sport)
                if len(seen_sports) > 1:
                    raise ValueError("ROLE_HISTORY_SPORT_MISMATCH")
            row_team_id = str(row.get("team_id") or "").strip()
            role = str(row.get("role") or "").upper()
            if (not str(row.get("source_id") or "").strip()
                    or row.get("verification_status") != "PASS"
                    or row.get("source_use_authorized") is not True):
                raise ValueError("ROLE_HISTORY_SOURCE_UNVERIFIED")
            start = _utc(row.get("event_start_utc"))
            available = _utc(row.get("available_at_utc"))
            if not event or event in seen or role not in ROLE_NAMES or not start < available <= as_of or start >= as_of:
                raise ValueError("ROLE_HISTORY_IDENTITY_OR_CHRONOLOGY_INVALID")
            minutes = _number(row.get("minutes"))
            if not 0 < minutes <= 70:
                raise ValueError("ROLE_HISTORY_MINUTES_INVALID")
            components = row.get("components")
            if not isinstance(components, Mapping):
                raise ValueError("ROLE_HISTORY_COMPONENTS_MISSING")
            item = {
                "event_id": event,
                "event_start_utc": start,
                "team_id": row_team_id or None,
                "player_id": row_player_id or None,
                "role": role,
                "minutes": minutes,
            }
            for key in COMPONENTS:
                item[key] = _number(components.get(key))
            item["teammate_states"] = row.get("teammate_states") if isinstance(row.get("teammate_states"), Mapping) else {}
            seen.add(event)
            normalized.append(item)

        # Validate team-regime history: allow valid chronological trade transitions,
        # reject alternating/interleaved invalid team histories, and never pool prior-team rows.
        chronological = sorted(normalized, key=lambda r: r["event_start_utc"])
        team_sequence = [r["team_id"] for r in chronological if r["team_id"]]
        team_transition_detected = False
        prior_team_cohorts: dict[str, dict[str, Any] | None] = {}
        if team_sequence:
            if expected_team_id and any(r["team_id"] is None for r in chronological):
                raise ValueError("ROLE_HISTORY_TEAM_REGIME_INVALID")
            # A valid team history is a contiguous sequence of team tenures: once a player
            # leaves a team, returning to that same team repeatedly within the window indicates
            # invalid/mixed team-regime history unless explicitly marked as a multi-stint trade.
            closed_teams: set[str] = set()
            prev_team: str | None = None
            for tid in team_sequence:
                if prev_team is not None and tid != prev_team:
                    closed_teams.add(prev_team)
                    if tid in closed_teams:
                        raise ValueError("ROLE_HISTORY_TEAM_REGIME_INVALID")
                    team_transition_detected = True
                prev_team = tid
            if expected_team_id and team_sequence[-1] != expected_team_id and expected_team_id in closed_teams:
                raise ValueError("ROLE_HISTORY_TEAM_REGIME_INVALID")

        if expected_team_id and any(r["team_id"] is not None for r in normalized):
            current_team_rows = [r for r in normalized if r["team_id"] == expected_team_id]
            prior_teams = sorted({r["team_id"] for r in normalized if r["team_id"] and r["team_id"] != expected_team_id})
            if prior_teams:
                team_transition_detected = True
                for pt in prior_teams:
                    prior_team_cohorts[pt] = _summary([r for r in normalized if r["team_id"] == pt])
        else:
            current_team_rows = normalized

        cohorts = {role: _summary([row for row in current_team_rows if row["role"] == role])
                   for role in ("STARTER", "BENCH")}
        current_rows = [row for row in current_team_rows if row["role"] == current_role]
        current = _summary(current_rows)
        status = "COMPLETE" if len(current_rows) >= minimum else "PARTIAL"
        blocker = None if status == "COMPLETE" else "CURRENT_ROLE_COHORT_THIN"
        teammate_id = str(payload.get("teammate_id") or "").strip()
        teammate_splits = None
        if teammate_id:
            on_rows, off_rows = [], []
            for row in current_rows:
                state = row["teammate_states"].get(teammate_id)
                if state is True or str(state).upper() == "ON":
                    on_rows.append(row)
                elif state is False or str(state).upper() == "OFF":
                    off_rows.append(row)
            teammate_splits = {"ON": _summary(on_rows), "OFF": _summary(off_rows)}
        prior = payload.get("empirical_bayes_prior")
        shrinkage = None
        if prior is not None:
            if not isinstance(prior, Mapping):
                raise ValueError("ROLE_PRIOR_INVALID")
            fit_cutoff = _utc(prior.get("fit_cutoff_utc"))
            strength = _number(prior.get("prior_strength_games"))
            prior_mean = _number(prior.get("prior_mean_pra"))
            digest = str(prior.get("source_artifact_sha256") or "")
            if (prior.get("verification_status") != "PASS"
                    or prior.get("source_use_authorized") is not True
                    or not _is_sha256(digest) or fit_cutoff > as_of or strength <= 0):
                raise ValueError("ROLE_PRIOR_NOT_VERIFIED")
            raw_bytes = prior.get("source_artifact_bytes")
            raw_payload = prior.get("source_artifact_payload")
            if raw_bytes is not None and raw_payload is not None:
                raise ValueError("ROLE_PRIOR_AMBIGUOUS_REPRESENTATION")
            if raw_bytes is not None:
                if not isinstance(raw_bytes, (bytes, bytearray)) or sha256(bytes(raw_bytes)).hexdigest() != digest:
                    raise ValueError("ROLE_PRIOR_DIGEST_MISMATCH")
                def _no_dup(pairs):
                    d = {}
                    for k, v in pairs:
                        if k in d:
                            raise ValueError("ROLE_PRIOR_DUPLICATE_KEYS")
                        d[k] = v
                    return d
                try:
                    json.loads(bytes(raw_bytes).decode("utf-8"), object_pairs_hook=_no_dup)
                except ValueError as exc:
                    if str(exc) == "ROLE_PRIOR_DUPLICATE_KEYS":
                        raise
                    raise ValueError("ROLE_PRIOR_DIGEST_MISMATCH") from exc
            if raw_payload is not None:
                if not isinstance(raw_payload, Mapping):
                    raise ValueError("ROLE_PRIOR_DIGEST_MISMATCH")
                encoded = json.dumps(dict(raw_payload), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
                if sha256(encoded).hexdigest() != digest:
                    raise ValueError("ROLE_PRIOR_DIGEST_MISMATCH")
            if current is not None:
                weight = len(current_rows) / (len(current_rows) + strength)
                shrinkage = {
                    "prior_mean_pra": prior_mean, "prior_strength_games": strength,
                    "sample_weight": weight,
                    "shrunk_mean_pra": weight * current["mean_pra"] + (1.0 - weight) * prior_mean,
                    "source_artifact_sha256": digest, "research_only": True,
                }
        return _layer(
            "Role-regime and teammate cohorts", status,
            evidence={
                "target_event_id": target_event_id, "current_role": current_role, "current_role_cohort": current,
                "role_cohorts": cohorts, "current_role_sample_size": len(current_rows),
                "minimum_role_games": minimum, "teammate_id": teammate_id or None,
                "current_role_teammate_on_off": teammate_splits,
                "team_transition_detected": team_transition_detected,
                "prior_team_cohorts": prior_team_cohorts,
                "empirical_bayes_shrinkage": shrinkage, "pooled_role_fallback_used": False,
                "role_cohorts_are_descriptive_not_probabilities": True,
            },
            blocker=blocker,
            notes="Starter and bench records remain separate. Prior-team cohorts are isolated across trades. Shrinkage requires an explicitly verified prior artifact.",
        )
    except (ValueError, TypeError, KeyError) as exc:
        return _layer("Role-regime and teammate cohorts", "NOT_VERIFIED",
                      blocker=str(exc) or "ROLE_COHORT_INVALID")


def build_component_budget_layer(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Reconcile PTS, REB and AST separately, only with complete team-player coverage."""
    if not isinstance(payload, Mapping):
        return _layer("Team component-budget reconciliation", "NOT_VERIFIED",
                      blocker="TEAM_COMPONENT_BUDGET_MISSING")
    try:
        event_id = str(payload.get("event_id") or "").strip()
        team_id = str(payload.get("team_id") or "").strip()
        as_of = _utc(payload.get("decision_as_of_utc"))
        ok, reason = _source_record(payload.get("source_record"), event_id=event_id, as_of=as_of)
        if not event_id or not team_id or not ok:
            raise ValueError(reason or "TEAM_COMPONENT_BUDGET_IDENTITY_INVALID")
        expected = payload.get("expected_component_totals")
        projections = payload.get("player_projections")
        roster = payload.get("roster_player_ids")
        if not isinstance(expected, Mapping) or not isinstance(projections, Sequence) or isinstance(projections, (str, bytes)):
            raise ValueError("TEAM_COMPONENT_BUDGET_INPUTS_INVALID")
        if "PRA" in expected:
            raise ValueError("PRA_IS_NOT_A_TEAM_COMPONENT_BUDGET")
        if not isinstance(roster, Sequence) or isinstance(roster, (str, bytes)):
            raise ValueError("TEAM_ROSTER_COVERAGE_MISSING")
        roster_ids = [str(value) for value in roster]
        projection_ids = [str(row.get("player_id") or "") for row in projections if isinstance(row, Mapping)]
        if payload.get("roster_complete") is not True or not roster_ids or len(set(roster_ids)) != len(roster_ids):
            raise ValueError("TEAM_ROSTER_COVERAGE_INCOMPLETE")
        if len(projection_ids) != len(projections) or len(set(projection_ids)) != len(projection_ids) or set(projection_ids) != set(roster_ids):
            raise ValueError("TEAM_PLAYER_PROJECTION_COVERAGE_MISMATCH")
        component_results = {}
        missing_components = []
        for component in COMPONENTS:
            budget = expected.get(component)
            if budget is None:
                missing_components.append(component)
                continue
            expected_total = _number(budget)
            projected_values = []
            for row in projections:
                components = row.get("components") if isinstance(row, Mapping) else None
                if not isinstance(components, Mapping) or components.get(component) is None:
                    missing_components.append(component)
                    projected_values = []
                    break
                projected_values.append(_number(components[component]))
            if projected_values:
                projected_total = sum(projected_values)
                component_results[component] = {
                    "expected_team_total": expected_total,
                    "projected_player_sum": projected_total,
                    "projection_minus_budget": projected_total - expected_total,
                    "projection_to_budget_ratio": projected_total / expected_total if expected_total else None,
                }
        status = "COMPLETE" if not missing_components and len(component_results) == 3 else "PARTIAL"
        return _layer(
            "Team component-budget reconciliation", status,
            evidence={
                "event_id": event_id, "team_id": team_id,
                "budget_source_id": payload["source_record"]["source_id"],
                "budget_source_kind": payload.get("budget_source_kind"),
                "roster_player_count": len(roster_ids), "projected_player_count": len(projection_ids),
                "components": component_results, "missing_components": sorted(set(missing_components)),
                "complete_roster_coverage": True,
                "PRA_vs_team_points_comparison_permitted": False,
                "market_budget_is_context_not_probability": payload.get("budget_source_kind") == "MARKET_IMPLIED",
            },
            blocker=None if status == "COMPLETE" else "TEAM_COMPONENT_BUDGET_PARTIAL",
            notes="PTS, REB and AST budgets are reconciled independently; composite PRA is never compared with team points.",
        )
    except (ValueError, TypeError, KeyError) as exc:
        return _layer("Team component-budget reconciliation", "NOT_VERIFIED",
                      blocker=str(exc) or "TEAM_COMPONENT_BUDGET_INVALID")


def audit_exact_line_freshness(uploaded_line: Any, current_line: Any) -> dict[str, Any]:
    """Prevent reusing a pregame review after the exact PrizePicks line changes."""
    try:
        uploaded = Decimal(str(uploaded_line))
        current = Decimal(str(current_line))
        if not uploaded.is_finite() or not current.is_finite() or uploaded < 0 or current < 0:
            raise ValueError("EXACT_LINE_INVALID")
        moved = uploaded != current
        return _layer(
            "Exact-line freshness", "PARTIAL" if moved else "COMPLETE",
            evidence={"uploaded_line": float(uploaded), "current_line": float(current),
                      "line_changed": moved, "requires_exact_rescore": moved,
                      "research_only_not_probability": True},
            blocker="STALE_UPLOADED_LINE" if moved else None,
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        return _layer("Exact-line freshness", "NOT_VERIFIED",
                      blocker=str(exc) or "EXACT_LINE_INVALID")


def build_basketball_pra_context_pack(bundle: Mapping[str, Any], *, expected_league: str | None = None) -> dict[str, Any]:
    if not isinstance(bundle, Mapping):
        raise BasketballPraContextError("BASKETBALL_PRA_CONTEXT_BUNDLE_INVALID")
    league = canonical_league(bundle.get("league"))
    if expected_league and league != canonical_league(expected_league):
        raise BasketballPraContextError("BASKETBALL_PRA_CONTEXT_LEAGUE_MISMATCH")
    event_id = str(bundle.get("event_id") or "").strip()
    if not event_id:
        raise BasketballPraContextError("BASKETBALL_PRA_EVENT_ID_MISSING")
    layers = {
        "opponent_adjusted_environment": build_opponent_environment_layer(bundle.get("opponent_environment")),
        "symmetric_team_availability": build_symmetric_team_availability_layer(bundle.get("team_availability")),
        "role_regime_cohorts": build_role_regime_layer(bundle.get("role_history")),
        "team_component_budget_reconciliation": build_component_budget_layer(bundle.get("team_component_budget")),
    }

    def invalidate(layer_key: str, code: str, **extra: Any) -> None:
        current = layers[layer_key]
        evidence = dict(current.get("evidence") or {})
        evidence.update(extra)
        layers[layer_key] = _layer(
            str(current.get("intelligence") or layer_key),
            "NOT_VERIFIED",
            evidence=evidence,
            blocker=code,
        )

    event_bindings = {
        "opponent_adjusted_environment": "event_id",
        "symmetric_team_availability": "event_id",
        "role_regime_cohorts": "target_event_id",
        "team_component_budget_reconciliation": "event_id",
    }
    for layer_key, evidence_key in event_bindings.items():
        observed = layers[layer_key]["evidence"].get(evidence_key)
        if not observed:
            invalidate(layer_key, "SUBPACK_EVENT_ID_MISSING", expected_event_id=event_id)
        elif str(observed) != event_id:
            invalidate(layer_key, "CROSS_LAYER_EVENT_ID_MISMATCH",
                       expected_event_id=event_id, observed_event_id=str(observed))

    availability = layers["symmetric_team_availability"]["evidence"]
    candidate_team = availability.get("candidate_team_id")
    candidate_role = availability.get("candidate_role")
    expected_teams = availability.get("expected_teams") or []
    opponent_team = next((team for team in expected_teams if team != candidate_team), None)
    opponent = layers["opponent_adjusted_environment"]["evidence"]
    budget = layers["team_component_budget_reconciliation"]["evidence"]
    role = layers["role_regime_cohorts"]["evidence"]
    if candidate_team and opponent.get("team_id") and opponent.get("team_id") != candidate_team:
        invalidate("opponent_adjusted_environment", "OPPONENT_TEAM_ID_MISMATCH",
                   expected_team_id=candidate_team, observed_team_id=opponent.get("team_id"))
    if opponent_team and opponent.get("opponent_id") and opponent.get("opponent_id") != opponent_team:
        invalidate("opponent_adjusted_environment", "OPPONENT_IDENTITY_MISMATCH",
                   expected_opponent_id=opponent_team, observed_opponent_id=opponent.get("opponent_id"))
    if candidate_team and budget.get("team_id") and budget.get("team_id") != candidate_team:
        invalidate("team_component_budget_reconciliation", "COMPONENT_BUDGET_TEAM_ID_MISMATCH",
                   expected_team_id=candidate_team, observed_team_id=budget.get("team_id"))
    if candidate_role and role.get("current_role") and candidate_role != role.get("current_role"):
        invalidate("role_regime_cohorts", "ROLE_AVAILABILITY_ROLE_MISMATCH",
                   availability_role=candidate_role, history_role=role.get("current_role"))

    line_context = bundle.get("line_context")
    if isinstance(line_context, Mapping):
        if str(line_context.get("event_id") or "") != event_id:
            layers["exact_line_freshness"] = _layer(
                "Exact-line freshness", "NOT_VERIFIED",
                evidence={"expected_event_id": event_id,
                          "observed_event_id": line_context.get("event_id")},
                blocker="EXACT_LINE_EVENT_ID_MISMATCH",
            )
        else:
            layers["exact_line_freshness"] = audit_exact_line_freshness(
                line_context.get("uploaded_line"), line_context.get("current_line")
            )
    complete = sum(1 for layer in layers.values() if layer["status"] == "COMPLETE")
    return {
        "version": VERSION, "league": league, "event_id": event_id,
        "domain": "BASKETBALL_PRA_CONTEXT_RESEARCH",
        "status": "CONTEXT_READY_RESEARCH_ONLY" if complete == len(layers) else "HOLD",
        "layers": layers, "layer_count": len(layers), "complete_count": complete,
        "all_complete": complete == len(layers), "governed_probability": None,
        "calibrated_probability": None, "calibrated_lower_bound": None,
        "probability_publishable": False, "rank_eligible": False,
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY, "can_execute": False,
    }

def build_ncaab_pra_sporting_intelligence_pack(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """NCAAB/CBB research wrapper; it does not create a fitted college prop specialist."""
    return build_basketball_pra_context_pack(bundle, expected_league="NCAAB")


__all__ = [
    "CAN_EXECUTE", "VERSION", "BasketballPraContextError", "canonical_league",
    "implied_team_points", "build_opponent_environment_layer",
    "build_symmetric_team_availability_layer", "build_role_regime_layer",
    "build_component_budget_layer", "audit_exact_line_freshness",
    "build_basketball_pra_context_pack", "build_ncaab_pra_sporting_intelligence_pack",
]
