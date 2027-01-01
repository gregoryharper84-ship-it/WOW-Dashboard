"""Governed screenshot/self-discovery -> evidence snapshot -> prop scoring bridge.

This boundary is acquisition/orchestration only. A caller may supply raw,
auditable pregame evidence, or omit evidence when the exact sport/stat route has
a certified backend automatic hydrator. The caller may never supply a model
probability, model artifact, calibration output, edge, or approval label.

Every row is preflighted for specialist, aggregate capability, and exact fitted
artifact before any expensive automatic acquisition. Evidence then follows one
canonical path: validate -> deterministic fingerprint -> immutable/idempotent
snapshot -> existing governed /score-prop model path.

A recognized publication-only aggregate hold may continue through that existing
scorer's raw research branch after canonical preflight. Its receipt stays held,
nonpublishable, and non-rankable; other capability failures remain closed.

Every row terminates exactly once. A bad/unsupported row cannot erase a sibling
row. can_execute is false unconditionally.
"""
from __future__ import annotations

import json
import math
import re
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Iterable, Literal, Optional

from fastapi import Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agent_runtime.idempotency import input_hash as _compute_input_hash
from agent_runtime.registry import worker_spec
from agent_runtime.runner_scout_research import execute_envelope
from agent_runtime.schemas import WorkerJobEnvelope
from agent_runtime.scout_research import RESEARCH_RECONCILER, RESEARCH_WORKERS, scout_lane
from calibration_publication_api import _collect_blockers, _governed_preflight, _publication_only
from v17.official_publication_reporting import official_prop_publication_allowed
from mlb_1ip_specialist import CANONICAL_STAT_TYPE as MLB_1IP_STAT_TYPE
from mlb_1ip_specialist import score_mlb_1ip, starter_changed
from mlb_1ip_ingress_runtime import score_mlb_1ip_ingress
from prop_auto_hydration import PITCHER_STRIKEOUT_MIN_REQUIRED_STARTS, PropAutoHydrationError
from prop_auto_hydration_router import auto_hydrate_prop_evidence, provider_for_sport, recheck_provisional_participation
from v17.nba_prop_auto_hydration import (
    NBAPropHydrationError,
    NBAPregameSourceTrace,
    validate_nba_pregame_snapshot_trace,
)
from qualification_policy_v2 import classify_prop_probability
from prop_terminal_reducer_v2 import EVENT_BLOCKERS, TRUE_MODEL_REJECTION_LABELS, reduce_prop_terminal
from v17.prop_capability_manifest import runtime_prop_stat_aliases
from v17.player_availability_gate import (
    AVAILABILITY_AVAILABLE,
    AVAILABILITY_UNAVAILABLE,
    AVAILABILITY_UNVERIFIED,
    PLAYER_AVAILABILITY_UNVERIFIED,
    PLAYER_AVAILABILITY_RECHECK_REQUIRED,
    PLAYER_RULED_OUT,
    evaluate_player_availability,
)
from v17.provisional_availability_recheck import (
    RECHECK_NOT_DUE,
    RECHECK_SOURCE_UNAVAILABLE,
    recheck_is_due,
    resolve_provisional_recheck,
)
from v17.portfolio_exposure_gate import evaluate_portfolio_qualification
from v17.reused_snapshot_binding import original_fingerprint_for_reuse, stored_snapshot_for_reuse
from v17.slip_portfolio_optimizer import optimize_portfolio, thesis_identity

# Exact-route registry codes that mean the lookup itself failed (infrastructure),
# as opposed to the certified fitted artifact being genuinely absent. Must match
# api_prod_market.PROP_ROUTE_REGISTRY_INFRA_CODES.
PROP_ROUTE_REGISTRY_INFRA_CODES = frozenset(
    {"PROP_MODEL_REGISTRY_UNAVAILABLE", "PROP_MODEL_REGISTRY_INVALID_RESPONSE"}
)


def _publication_scopes_only(value: Any) -> bool:
    """Reject an explicit unknown/malformed failed scope anywhere in evidence."""
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).strip().upper() == "FAILED_CONTRACT_SCOPE":
                if not isinstance(child, (list, tuple)) or any(
                    not isinstance(scope, str)
                    or scope.strip().upper() not in {"CALIBRATION", "PUBLICATION"}
                    for scope in child
                ):
                    return False
            elif not _publication_scopes_only(child):
                return False
    elif isinstance(value, (list, tuple)):
        return all(_publication_scopes_only(child) for child in value)
    return True


def _publication_research_preflight_valid(lane: dict[str, Any], preflight: dict[str, Any]) -> bool:
    """Require independent canonical proof; aggregate reasons cannot supply it.

    The canonical RPC returns ok=true even when publication is held. Its
    unavailable/invalid transport responses are not successful preflights.
    NOT_EVALUATED is its legacy aggregate-only specialist status; exact fitted
    capability is still proved by the subsequent specialist/artifact gates.
    """
    return bool(
        preflight.get("ok") is True
        and not preflight.get("code")
        and preflight.get("governed_probability_capability") in ("AVAILABLE", "UNAVAILABLE")
        and preflight.get("governed_publication_capability") == "UNAVAILABLE"
        and preflight.get("specialist_model_capability") in ("AVAILABLE", "NOT_EVALUATED")
        and preflight.get("probability_publishable") is False
        and preflight.get("governed_publishable") is False
        and isinstance(preflight.get("failed_contract_scope"), (list, tuple))
        and preflight["failed_contract_scope"]
        and _publication_only(_collect_blockers(preflight))
        and _publication_scopes_only(preflight)
        and _publication_scopes_only(lane)
    )


PROP_STAT_ALIASES: dict[tuple[str, str], str] = {
    ("MLB", "K"): "PITCHER_STRIKEOUTS",
    ("MLB", "KS"): "PITCHER_STRIKEOUTS",
    ("MLB", "SO"): "PITCHER_STRIKEOUTS",
    ("MLB", "STRIKEOUT"): "PITCHER_STRIKEOUTS",
    ("MLB", "STRIKEOUTS"): "PITCHER_STRIKEOUTS",
    ("MLB", "PITCHER_K"): "PITCHER_STRIKEOUTS",
    ("MLB", "PITCHER_KS"): "PITCHER_STRIKEOUTS",
    ("MLB", "1IP"): MLB_1IP_STAT_TYPE,
    ("MLB", "1ST_INNING_PITCHES"): MLB_1IP_STAT_TYPE,
    ("MLB", "1ST_INNING_PITCH_COUNT"): MLB_1IP_STAT_TYPE,
    ("MLB", "FIRST_INNING_PITCHES"): MLB_1IP_STAT_TYPE,
    ("MLB", "FIRST_INNING_PITCH_COUNT"): MLB_1IP_STAT_TYPE,
    ("MLB", "FIRST_INNING_PITCHES_THROWN"): MLB_1IP_STAT_TYPE,
    ("NFL", "PASS_YARDS"): "PASSING_YARDS",
    ("NFL", "PASSING_YARDS"): "PASSING_YARDS",
    ("NFL", "RUSH_YARDS"): "RUSHING_YARDS",
    ("NFL", "RUSHING_YARDS"): "RUSHING_YARDS",
    ("NFL", "REC_YARDS"): "RECEIVING_YARDS",
    ("NFL", "RECEIVING_YARDS"): "RECEIVING_YARDS",
    # Autonomous discovery can emit PLAYER_ prefixed labels for the exact
    # same NFL yardage stats. Normalize identity before the existing fitted
    # specialist/artifact gates; aliases never grant model capability.
    ("NFL", "PLAYER_PASSING_YARDS"): "PASSING_YARDS",
    ("NFL", "PLAYER_RUSHING_YARDS"): "RUSHING_YARDS",
    ("NFL", "PLAYER_RECEIVING_YARDS"): "RECEIVING_YARDS",
    ("NFL", "ANYTIME_TD"): "ANYTIME_TD",
    ("NFL", "ANYTIME_TDS"): "ANYTIME_TD",
    ("NFL", "ANYTIME_TOUCHDOWN"): "ANYTIME_TD",
    ("NFL", "ANYTIME_TOUCHDOWNS"): "ANYTIME_TD",
}
PROP_STAT_ALIASES.update(runtime_prop_stat_aliases())

PickSourceType = Literal[
    "SCREENSHOT",
    "PDF",
    "AUTONOMOUS_DISCOVERY",
    "PASTED_BOARD",
    "NORMALIZED",
]


class RawPropEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    captured_at: str
    game_log: list[float]
    box_score_log: list[dict[str, Any]]
    role_status: dict[str, Any]
    role_timestamp: str
    opportunity_ledger: dict[str, Any]
    source_timestamps: dict[str, str]
    evidence_version: str = "PROP_EVIDENCE_V1"
    rate_provenance: str
    # MLB 1IP-only (WOW-PATCH-2026-09-01-MLB-1IP-FULL-MODEL-GOVERNED). Carries
    # starter/lineup state and event-tree inputs; see
    # mlb_1ip_specialist.score_mlb_1ip for the required shape. Left None for
    # every other stat type.
    lineup_evidence: Optional[dict[str, Any]] = None
    # Optional, additive opponent-lineup evidence (postmortem patch
    # WOW-PATCH-2026-09-02, issues #116/#119). Passed through unchanged to
    # the model adapter's feature contract (see prop_model_adapters.py's
    # mlb_pitcher_so_failure_path_nb_v1_adapter docstring). Caller-supplied
    # here, but never a probability, bound, or terminal label -- ordinary
    # evidence input like game_log/box_score_log, not a governed output.
    opponent_context: Optional[dict[str, Any]] = None


class KalshiContractIdentity(BaseModel):
    """Immutable source observation for one exact Kalshi player-stat contract."""

    model_config = ConfigDict(extra="forbid")

    ticker: str
    series_ticker: str
    event_ticker: str
    source_captured_at: str
    rules_primary: Optional[str] = None
    rules_secondary: Optional[str] = None
    market_type: Optional[str] = None
    yes_sub_title: Optional[str] = None
    no_sub_title: Optional[str] = None
    combo_market: bool = False
    underlying_count: Optional[int] = None
    can_execute: bool = False


class PickRequestRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_key: Optional[str] = None
    event_id: str
    event_start_time: str
    sport: str
    player: str
    stat_type: str
    line: float
    direction: str
    evidence: Optional[RawPropEvidence] = None
    source_type: PickSourceType = "NORMALIZED"
    platform: Optional[str] = None
    league: Optional[str] = None
    opponent: Optional[str] = None
    source_capture_timestamp: Optional[str] = None
    seed: int = 0
    money_lane_status: str = "PAYOUT_UNRESOLVED"
    market_side_a: Optional[dict[str, Any]] = None
    market_side_b: Optional[dict[str, Any]] = None
    kalshi_contract_identity: Optional[KalshiContractIdentity] = None


class PickRequestBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: Optional[str] = None
    response_mode: Literal["FULL", "COMPACT"] = "FULL"
    rows: list[PickRequestRow] = Field(min_length=1, max_length=50)


def _kalshi_contract_snapshot(row: PickRequestRow) -> Optional[dict[str, Any]]:
    """Validate and fingerprint the exact contract observation before scoring."""
    provider = " ".join(
        str(row.platform or "").strip().upper().replace("-", " ").split()
    )
    identity = row.kalshi_contract_identity
    if provider != "KALSHI":
        if identity is not None:
            raise ValueError("KALSHI_CONTRACT_PROVIDER_MISMATCH")
        return None
    if identity is None:
        raise ValueError("KALSHI_CONTRACT_IDENTITY_REQUIRED")

    ticker = str(identity.ticker or "").strip().upper()
    series = str(identity.series_ticker or "").strip().upper()
    event = str(identity.event_ticker or "").strip().upper()
    ticker_pattern = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)*$")
    if not all(ticker_pattern.fullmatch(value) for value in (ticker, series, event)):
        raise ValueError("KALSHI_CONTRACT_TICKER_INVALID")
    if not event.startswith(series + "-") or not ticker.startswith(event + "-"):
        raise ValueError("KALSHI_CONTRACT_IDENTITY_MISMATCH")
    if identity.combo_market or (
        identity.underlying_count is not None and identity.underlying_count > 1
    ):
        raise ValueError("KALSHI_COMBO_CONTRACT_NOT_SUPPORTED")
    if identity.underlying_count is not None and identity.underlying_count < 1:
        raise ValueError("KALSHI_UNDERLYING_COUNT_INVALID")

    rules_primary = str(identity.rules_primary or "").strip()
    rules_secondary = str(identity.rules_secondary or "").strip()
    if not rules_primary and not rules_secondary:
        raise ValueError("KALSHI_CONTRACT_RULES_MISSING")

    captured = _parse_aware(identity.source_captured_at, "kalshi_source_captured_at")
    if captured > datetime.now(timezone.utc):
        raise ValueError("KALSHI_CONTRACT_CAPTURE_IN_FUTURE")
    event_start = _parse_aware(row.event_start_time, "event_start_time")
    if captured >= event_start:
        raise ValueError("KALSHI_CONTRACT_CAPTURE_NOT_PREGAME")

    observed = {
        "ticker": ticker,
        "series_ticker": series,
        "event_ticker": event,
        "source_captured_at": captured.isoformat(),
        "rules_primary": rules_primary or None,
        "rules_secondary": rules_secondary or None,
        "market_type": str(identity.market_type or "").strip() or None,
        "yes_sub_title": str(identity.yes_sub_title or "").strip() or None,
        "no_sub_title": str(identity.no_sub_title or "").strip() or None,
        "combo_market": False,
        "underlying_count": identity.underlying_count,
        "can_execute": False,
    }
    canonical = json.dumps(
        observed, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    observed["source_hash"] = sha256(canonical.encode("utf-8")).hexdigest()
    return observed


def _market_quotes_for_scoring(row: PickRequestRow) -> dict[str, Any]:
    """Keep Kalshi contract prices out of the independent fitted probability path.

    Kalshi YES/NO bids and asks are binary-contract economics, not matching
    sportsbook MORE/LESS market priors. They must be joined only after a
    governed WOW V17 probability receipt exists.
    """
    provider_candidates = [row.platform]
    for quote in (row.market_side_a, row.market_side_b):
        if isinstance(quote, dict):
            provider_candidates.append(quote.get("provider"))
    normalized_providers = {
        " ".join(str(value or "").strip().upper().replace("-", " ").split())
        for value in provider_candidates
    }
    if "KALSHI" in normalized_providers:
        return {}

    quotes: dict[str, Any] = {}
    if row.market_side_a is not None:
        quotes["market_side_a"] = row.market_side_a
    if row.market_side_b is not None:
        quotes["market_side_b"] = row.market_side_b
    return quotes


def _parse_aware(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{field}:INVALID_TIMESTAMP") from exc
    if parsed.utcoffset() is None:
        raise ValueError(f"{field}:TIMEZONE_REQUIRED")
    return parsed.astimezone(timezone.utc)


def _canonical_stat(sport: str, stat_type: str) -> str:
    s = str(sport or "").strip().upper()
    raw = "_".join(str(stat_type or "").strip().upper().replace("-", " ").split())
    return PROP_STAT_ALIASES.get((s, raw), raw)


def _validate_evidence(row: PickRequestRow, canonical_stat: str) -> dict[str, Any]:
    if row.evidence is None:
        raise ValueError("EVIDENCE_MISSING_AFTER_ACQUISITION")

    now = datetime.now(timezone.utc)
    event_start = _parse_aware(row.event_start_time, "event_start_time")
    captured = _parse_aware(row.evidence.captured_at, "captured_at")
    role_ts = _parse_aware(row.evidence.role_timestamp, "role_timestamp")

    if event_start <= now:
        raise ValueError("EVENT_NOT_PREGAME")
    if captured >= event_start:
        raise ValueError("CAPTURE_NOT_PREGAME")
    if role_ts >= event_start:
        raise ValueError("ROLE_TIMESTAMP_NOT_PREGAME")
    if captured > now:
        raise ValueError("CAPTURE_TIMESTAMP_IN_FUTURE")

    # Reviewed min3 eligibility belongs only to the MLB strikeout route. Keep
    # the L10 contract for workload and every other sport/stat unchanged.
    if str(row.sport).strip().upper() == "MLB" and canonical_stat == "PITCHER_STRIKEOUTS":
        if min(len(row.evidence.game_log), len(row.evidence.box_score_log)) < PITCHER_STRIKEOUT_MIN_REQUIRED_STARTS:
            raise ValueError("MLB_RECENT_STARTS_INSUFFICIENT")
    else:
        if len(row.evidence.game_log) < 10:
            raise ValueError("L10_GAME_LOG_INCOMPLETE")
        if len(row.evidence.box_score_log) < 10:
            raise ValueError("L10_BOX_SCORE_LOG_INCOMPLETE")
    if any(
        not isinstance(v, (int, float))
        or isinstance(v, bool)
        or not math.isfinite(float(v))
        for v in row.evidence.game_log
    ):
        raise ValueError("GAME_LOG_NON_NUMERIC")
    if any(not isinstance(v, dict) or not v for v in row.evidence.box_score_log):
        raise ValueError("BOX_SCORE_LOG_INVALID")

    role_status = row.evidence.role_status
    role_label = str(role_status.get("status") or role_status.get("role") or "").strip()
    if not role_label:
        raise ValueError("ROLE_STATUS_MISSING")

    # Roster identity above is not game availability. Official participation
    # evidence is evaluated separately and, when it rules the player out, stops
    # the row before the scorer runs. Missing availability evidence is reported
    # as UNVERIFIED and applied as a pre-model ranking blocker by the caller, so
    # it is never read as clearance.
    availability = evaluate_player_availability(role_status)
    if availability.status == AVAILABILITY_UNAVAILABLE:
        raise ValueError(f"{PLAYER_RULED_OUT}:{availability.designation or 'UNSPECIFIED'}")

    # A provisional official basis (MLB probable starter) carries an explicit
    # recheck obligation. Inside the final-refresh window, re-read the same
    # official source: a typed confirmation discharges the obligation, a
    # rule-out becomes a normal rejection, and every other outcome (stale,
    # unretrievable, identity mismatch, still probable) leaves the obligation
    # in place. A recheck that fails never converts into clearance.
    availability_recheck: dict[str, Any] | None = None
    if availability.requires_revalidation:
        availability_recheck = {
            "status": RECHECK_NOT_DUE,
            "checked_at": now.isoformat(),
            "event_start_time": event_start.isoformat(),
            "window_hours": 6,
            "can_execute": False,
        }
        if recheck_is_due(event_start, now):
            try:
                observed = recheck_provisional_participation(
                    sport=str(row.sport).strip().upper(),
                    player=row.player,
                    event_start_time=event_start.isoformat(),
                    availability=availability.receipt(),
                    now=now,
                )
            except Exception as exc:
                availability_recheck = {
                    "status": RECHECK_SOURCE_UNAVAILABLE,
                    "error_type": type(exc).__name__,
                    "checked_at": now.isoformat(),
                    "can_execute": False,
                }
            else:
                decision, availability_recheck = resolve_provisional_recheck(
                    provisional=availability.receipt(),
                    observed=observed,
                    now=now,
                )
                if decision.status == AVAILABILITY_UNAVAILABLE:
                    raise ValueError(
                        f"{PLAYER_RULED_OUT}:{decision.designation or 'UNSPECIFIED'}"
                    )
                availability = decision
                if decision.status == AVAILABILITY_AVAILABLE:
                    # Freeze the confirming observation on the row so the
                    # snapshot and every re-reader see the discharged
                    # obligation, not the original probable listing.
                    row.evidence.role_status = {
                        **row.evidence.role_status,
                        "availability": dict(observed),
                    }

    opportunity = row.evidence.opportunity_ledger
    opportunity_status = str(
        opportunity.get("status") or opportunity.get("gate_label") or ""
    ).strip().upper()
    if opportunity_status not in {"PASS", "COMPLETE", "READY"}:
        raise ValueError("OPPORTUNITY_LEDGER_NOT_READY")

    if not row.evidence.source_timestamps:
        raise ValueError("SOURCE_TIMESTAMPS_MISSING")
    if not str(row.evidence.rate_provenance).strip():
        raise ValueError("RATE_PROVENANCE_MISSING")
    if not str(row.evidence.evidence_version).strip():
        raise ValueError("EVIDENCE_VERSION_MISSING")

    normalized_source_timestamps: dict[str, str] = {}
    for source, timestamp in row.evidence.source_timestamps.items():
        if not str(source).strip():
            raise ValueError("SOURCE_IDENTITY_MISSING")
        source_ts = _parse_aware(timestamp, f"source_timestamps.{source}")
        if source_ts >= event_start:
            raise ValueError("SOURCE_TIMESTAMP_NOT_PREGAME")
        if source_ts > now:
            raise ValueError("SOURCE_TIMESTAMP_IN_FUTURE")
        normalized_source_timestamps[str(source).strip()] = source_ts.isoformat()

    return {
        "event_start_time": event_start.isoformat(),
        "captured_at": captured.isoformat(),
        "role_timestamp": role_ts.isoformat(),
        "source_timestamps": normalized_source_timestamps,
        "sport": str(row.sport).strip().upper(),
        "stat_type": canonical_stat,
        "player": " ".join(str(row.player).strip().split()),
        "event_id": str(row.event_id).strip(),
        # Official participation evidence is reported through validation so the
        # run loop can apply it as a pre-model ranking blocker. UNVERIFIED is
        # never converted into clearance here.
        "availability_status": availability.status,
        "availability_requires_revalidation": availability.requires_revalidation,
        "availability": availability.receipt(),
        "availability_recheck": availability_recheck,
    }


def _premodel_availability_blockers(normalized: dict[str, Any]) -> list[str]:
    """Recompute availability holds at the source snapshot writer.

    The writer must not trust caller-supplied blocker lists: every direct
    Daily or scoring call preserves unverified/recheck status in storage.
    """
    if normalized.get("availability_requires_revalidation") is True:
        return [PLAYER_AVAILABILITY_RECHECK_REQUIRED]
    if normalized.get("availability_status") == AVAILABILITY_UNVERIFIED:
        return [PLAYER_AVAILABILITY_UNVERIFIED]
    if normalized.get("availability_status") == AVAILABILITY_UNAVAILABLE:
        return [PLAYER_RULED_OUT]
    return []


def _snapshot_payload(
    row: PickRequestRow,
    normalized: dict[str, Any],
    blockers: list[str] | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Freeze one row's evidence and its pre-model availability verdict.

    ``blockers`` is the gate verdict (availability hold or provisional recheck
    obligation), not evidence content, so it is persisted on the row but kept
    out of the fingerprint: the same evidence row must resolve to the same
    ``source_snapshot_id`` when it is re-scored after a later recheck clears it.

    Persisting it matters because every re-reader of
    ``wow_prop_evidence_snapshots`` -- including
    ``wow_prop_evidence_snapshot()`` and the live self-acceptance check -- treats
    ``blockers=[]`` with ``hydration_status=PASS`` as ready evidence. A hold
    that lived only in the HTTP response would be invisible after the run.
    """
    if row.evidence is None:
        raise ValueError("EVIDENCE_MISSING_AFTER_ACQUISITION")

    snapshot_blockers = list(dict.fromkeys([*(blockers or []), *_premodel_availability_blockers(normalized)]))
    kalshi_contract_snapshot = _kalshi_contract_snapshot(row)

    fingerprint_input = {
        "event_id": normalized["event_id"],
        "event_start_time": normalized["event_start_time"],
        "sport": normalized["sport"],
        "player": normalized["player"],
        "stat_type": normalized["stat_type"],
        "line": float(row.line),
        "captured_at": normalized["captured_at"],
        "game_log": [float(v) for v in row.evidence.game_log],
        "box_score_log": row.evidence.box_score_log,
        "role_status": row.evidence.role_status,
        "role_timestamp": normalized["role_timestamp"],
        "opportunity_ledger": row.evidence.opportunity_ledger,
        "source_timestamps": normalized["source_timestamps"],
        "evidence_version": str(row.evidence.evidence_version).strip(),
        "rate_provenance": str(row.evidence.rate_provenance).strip(),
        "hydration_status": "PASS",
        "blockers": [],
        "can_execute": False,
    }
    # Only present when a caller actually supplies it: the persisted table
    # column (migrations/20260902_prop_evidence_opponent_context.sql) may not
    # yet be live everywhere this runs, and omitting an unused key keeps
    # every existing caller's fingerprint/upsert payload byte-identical to
    # before this field existed.
    if row.evidence.opponent_context is not None:
        fingerprint_input["opponent_context"] = row.evidence.opponent_context
    if kalshi_contract_snapshot is not None:
        fingerprint_input["kalshi_contract_identity"] = kalshi_contract_snapshot
    canonical = json.dumps(
        fingerprint_input,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    fingerprint = sha256(canonical.encode("utf-8")).hexdigest()
    snapshot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"wow-prop-evidence:{fingerprint}"))

    persisted = {
        "source_snapshot_id": snapshot_id,
        "captured_at": normalized["captured_at"],
        "event_id": normalized["event_id"],
        "event_start_time": normalized["event_start_time"],
        "sport": normalized["sport"],
        "player": normalized["player"],
        "stat_type": normalized["stat_type"],
        "line": float(row.line),
        "game_log": [float(v) for v in row.evidence.game_log],
        "box_score_log": row.evidence.box_score_log,
        "role_status": row.evidence.role_status,
        "role_timestamp": normalized["role_timestamp"],
        "opportunity_ledger": row.evidence.opportunity_ledger,
        "source_timestamps": normalized["source_timestamps"],
        "hydration_status": "PASS",
        "blockers": snapshot_blockers,
        "evidence_version": str(row.evidence.evidence_version).strip(),
        "can_execute": False,
    }
    # Same opt-in guard as fingerprint_input above -- see comment there.
    if row.evidence.opponent_context is not None:
        persisted["opponent_context"] = row.evidence.opponent_context
    if kalshi_contract_snapshot is not None:
        persisted["kalshi_contract_identity"] = kalshi_contract_snapshot
    return snapshot_id, fingerprint, persisted


def _terminal(
    row_key: str,
    status: str,
    code: str,
    *,
    detail: Optional[dict[str, Any]] = None,
    snapshot_id: Optional[str] = None,
    acquisition: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    payload = detail or {}
    blocker_codes = [code]
    for key in ("blocker_code", "failure_class"):
        if payload.get(key):
            blocker_codes.append(str(payload[key]))
    if payload.get("blocker"):
        blocker_codes.append(str(payload["blocker"]))
    model_evaluated = bool(payload.get("model_evaluated") is True or payload.get("model_evidence"))
    if code in EVENT_BLOCKERS or str(payload.get("blocker") or "") in EVENT_BLOCKERS:
        proposed_label = "NO_PLAY"
        blocker_codes.append(str(payload.get("blocker") or code))
    elif code in TRUE_MODEL_REJECTION_LABELS:
        proposed_label = code
    else:
        proposed_label = str(payload.get("terminal_label") or "MODEL_UNAVAILABLE")
    decision = reduce_prop_terminal(
        proposed_label=proposed_label,
        blockers=blocker_codes,
        model_evaluated=model_evaluated,
    )
    effective_status = "REJECTED" if (decision.pick_rejected or decision.verdict_class == "EVENT_INVALIDATED") else "HELD"
    return {
        "row_key": row_key,
        "terminal_status": effective_status,
        "code": code,
        "terminal_label": decision.terminal_label,
        "verdict_class": decision.verdict_class,
        "model_evaluated": decision.model_evaluated,
        "pick_rejected": decision.pick_rejected,
        "infrastructure_blocked": decision.infrastructure_blocked,
        "terminal_cause": decision.terminal_cause,
        "concurrent_infrastructure_blockers": list(decision.concurrent_infrastructure_blockers),
        "blockers": list(decision.blockers),
        "source_snapshot_id": snapshot_id,
        "detail": payload,
        "acquisition": acquisition or {"mode": "NOT_COMPLETED", "can_execute": False},
        "probability_publishable": False,
        "can_execute": False,
    }


def _auto_hydration_hold(code: str) -> bool:
    # Sport-scoped NBA source/identity/phase failures are data holds, not model
    # rejections. This includes provider 403/transport failures after the
    # non-required permit-registry gate has been removed.
    return (
        code in {
            "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE",
            "PROP_AUTO_HYDRATION_PROVIDER_UNAVAILABLE",
            "MLB_STARTER_STATUS_UNRESOLVED",
        }
        or code.startswith("NBA_")
    )


def _hydration_failure_detail(exc: PropAutoHydrationError) -> dict[str, Any]:
    """Tell the reducer this is missing input, never missing model capability.

    The row keeps its own code. Without a recognised blocker the reducer had only the
    ``MODEL_UNAVAILABLE`` default label to return.
    """
    blocker = PLAYER_RULED_OUT if exc.code == "NBA_PLAYER_RULED_OUT_OR_INACTIVE" else "HYDRATION_INCOMPLETE"
    return {"blocker": blocker, **exc.detail, "message": str(exc), "specialist_invoked": False}


def _completed_scored_outcome(
    *,
    row_key: str,
    scored: dict[str, Any],
    snapshot_id: str,
    fingerprint: Optional[str],
    acquisition: dict[str, Any],
    premodel_blockers: Iterable[str] = (),
) -> dict[str, Any]:
    premodel = list(dict.fromkeys(str(b).strip().upper() for b in premodel_blockers if str(b).strip()))
    if scored.get("research_only") is True:
        # The publication wrapper returns raw fitted output without a governed
        # prediction. Preserve that receipt as a typed hold; no bounds, rank,
        # portfolio admission, or completed governed row can be inferred.
        out = _terminal(
            row_key,
            "HELD",
            "CALIBRATION_BLOCKED_NO_PUBLISH",
            detail={
                "terminal_label": "CALIBRATION_BLOCKED_NO_PUBLISH",
                "model_evaluated": True,
                "specialist_invoked": True,
                "scoring_attempted": True,
                "blockers": list(dict.fromkeys([*(scored.get("blockers") or []), *premodel])),
            },
            snapshot_id=snapshot_id,
            acquisition=acquisition,
        )
        out.update({
            "evidence_fingerprint": fingerprint,
            "confidence_tier": "RESEARCH_ONLY",
            "rank_eligible": False,
            "model_supported": True,
            "downstream_money_evaluation_allowed": False,
            "downstream_portfolio_evaluation_allowed": False,
            "result": scored,
        })
        return out
    prediction = scored.get("prediction") or {}
    payload = scored.get("probability_qualification")
    if isinstance(payload, dict) and payload.get("terminal_label"):
        terminal_label = str(payload["terminal_label"])
        confidence_tier = str(payload.get("confidence_tier") or "UNKNOWN")
        rank_eligible = bool(payload.get("rank_eligible"))
        model_supported = bool(payload.get("model_supported"))
        money_allowed = bool(payload.get("downstream_money_evaluation_allowed"))
        blockers = list(payload.get("blockers") or [])
    else:
        qualification = classify_prop_probability(
            calibrated_probability=prediction.get("calibrated_probability"),
            calibrated_lower_bound=prediction.get("calibrated_probability_lower_bound"),
            calibration_status=prediction.get("calibration_status"),
            blockers=prediction.get("data_gaps") or [],
            probability_publishable=bool(scored.get("probability_publishable")),
        )
        terminal_label = qualification.terminal_label
        confidence_tier = qualification.confidence_tier
        rank_eligible = qualification.rank_eligible
        model_supported = qualification.model_supported
        money_allowed = qualification.downstream_money_evaluation_allowed
        blockers = list(qualification.blockers)
        lanes = scored.get("objective_lanes") or {}
        if (lanes.get("MARKET") or {}).get("status") != "PASS":
            blockers.append("MARKET_DATA_UNAVAILABLE")
        if (lanes.get("MONEY") or {}).get("status") != "PASS":
            blockers.append("PAYOUT_UNRESOLVED")
    # Pre-model ranking blockers are added after the scorer's own blockers so no
    # scoring or lane stage can drop them. Participation evidence that was never
    # retrieved is a ranking blocker, not a model rejection: the probability may
    # still be reported for research, but the row cannot be rank eligible.
    if premodel:
        blockers = list(dict.fromkeys([*blockers, *premodel]))
        rank_eligible = False
        money_allowed = False
    decision = reduce_prop_terminal(
        proposed_label=terminal_label,
        blockers=blockers,
        model_evaluated=True,
    )
    if decision.pick_rejected:
        terminal_status = "REJECTED"
    elif premodel:
        # Evidence is missing, not the model: the row is unresolved, never a
        # completed governed row.
        terminal_status = "HELD"
    else:
        terminal_status = "COMPLETED"
    return {
        "row_key": row_key,
        "terminal_status": terminal_status,
        "code": decision.terminal_label,
        "terminal_label": decision.terminal_label,
        "confidence_tier": confidence_tier,
        "rank_eligible": rank_eligible,
        "model_supported": model_supported,
        "model_evaluated": True,
        "pick_rejected": decision.pick_rejected,
        "verdict_class": decision.verdict_class,
        "infrastructure_blocked": decision.infrastructure_blocked,
        "terminal_cause": decision.terminal_cause,
        "concurrent_infrastructure_blockers": list(decision.concurrent_infrastructure_blockers),
        "downstream_money_evaluation_allowed": money_allowed,
        "source_snapshot_id": snapshot_id,
        "evidence_fingerprint": fingerprint,
        "acquisition": acquisition,
        "result": scored,
        "probability_publishable": bool(scored.get("probability_publishable")),
        "can_execute": False,
    }


def _portfolio_leg(
    row_key: str,
    row: "PickRequestRow",
    canonical_stat: str,
    scored: dict[str, Any],
) -> dict[str, Any]:
    """Build one leg record for the portfolio governance stages (dependency/
    correlation structure, session/directional exposure, duplicate thesis).

    Only identity fields and existing (already-computed) quality signals are
    read here -- this never computes or mutates a sporting probability, it
    only lets v17.slip_portfolio_optimizer and v17.portfolio_exposure_gate
    recognize when two completed rows in the same request share the same
    underlying thesis, the same event, or the same directional lean.
    """
    prediction = scored.get("prediction") if isinstance(scored.get("prediction"), dict) else scored
    return {
        "row_id": row_key,
        "event_id": getattr(row, "event_id", None),
        "player": getattr(row, "player", None),
        "prop_type": canonical_stat,
        "direction": getattr(row, "direction", None),
        "line": getattr(row, "line", None),
        "model_probability": prediction.get("raw_model_probability") if isinstance(prediction, dict) else None,
        "calibrated_probability": prediction.get("calibrated_probability") if isinstance(prediction, dict) else None,
        "calibrated_lower_bound": (
            prediction.get("calibrated_probability_lower_bound") if isinstance(prediction, dict) else None
        ),
    }


def _apply_portfolio_governance(
    request_id: Optional[str],
    scored_legs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> None:
    """Run the DEPENDENCY_CORRELATION_STRUCTURE and
    SESSION_DIRECTIONAL_DUPLICATE_THESIS_EXPOSURE gates (per the V17 shared
    gate order) across this batch and attach one unified, machine-enforced
    portfolio_governance decision to each completed row's outcome.

    All of this is genuinely computed -- v17.slip_portfolio_optimizer for
    duplicate-thesis, v17.portfolio_exposure_gate for same-event dependency
    and session/directional exposure -- never a caller-attested boolean, and
    never a fabricated joint probability. A row's own terminal_status,
    terminal_label, probability_publishable, calibrated_probability, and
    rank_eligible are read nowhere in this function and are never touched:
    portfolio/slip qualification is a separate objective lane from model
    probability (see qualification_policy_v2.downstream_money_evaluation_allowed
    for the same existing objective-separation pattern). What IS enforced is
    downstream_portfolio_evaluation_allowed -- a caller must not combine two
    rows into the same slip/card when either carries
    downstream_portfolio_evaluation_allowed=False.
    """
    if not scored_legs:
        return
    legs = [leg for leg, _ in scored_legs]
    card = {"card_id": request_id or "score-pick-request-batch", "legs": list(legs)}
    optimizer_result = optimize_portfolio([card])
    # A thesis appearing more than once in this batch is flagged regardless of
    # whether the optimizer could also remove/replace it -- removal requires
    # room to shrink below optimize_portfolio's minimum card size and/or a
    # stronger independent alternative, neither of which this row-scoring
    # endpoint supplies. Detection must not depend on those preconditions.
    duplicate_thesis_flagged = {
        str(leg["row_id"]): optimizer_result.duplicate_counts.get(thesis_identity(leg), 1) > 1 for leg in legs
    }

    qualification = evaluate_portfolio_qualification(legs, duplicate_thesis_flagged=duplicate_thesis_flagged)

    for leg, outcome in scored_legs:
        row_id = str(leg["row_id"])
        identity = thesis_identity(leg)
        decision = qualification[row_id]
        outcome["portfolio_governance"] = {
            "thesis_identity": identity,
            "duplicate_thesis_count": optimizer_result.duplicate_counts.get(identity, 1),
            "duplicate_thesis_flagged": decision["duplicate_thesis_flagged"],
            "same_event_dependent": decision["same_event_dependent"],
            "co_dependent_row_ids": decision["co_dependent_row_ids"],
            "session_event_leg_count": decision["session_event_leg_count"],
            "directional_exposure": decision["directional_exposure"],
            "portfolio_qualification": decision["portfolio_qualification"],
            "blockers": decision["blockers"],
            "sporting_probability_mutated": False,
            "can_execute": False,
        }
        outcome["downstream_portfolio_evaluation_allowed"] = decision["downstream_portfolio_evaluation_allowed"]


PROP_RESEARCH_AGENT_ROSTER = (
    "wow.global-scout-coordinator",
    "wow.prop-scout-router",
    *RESEARCH_WORKERS,
    RESEARCH_RECONCILER,
)


def _new_specialist_utilization_audit() -> dict[str, Any]:
    """Compact per-row proof of which V17 specialist/orchestration stages ran.

    This is observability only. It never creates model support, changes a
    probability, promotes a candidate artifact, or grants execution authority.
    """
    return {
        "assigned_specialist": None,
        "specialist_registered": False,
        "specialist_invoked": False,
        "research_agents_invoked": 0,
        "research_agent_failures": [],
        "research_barrier_status": "NOT_REACHED",
        "fitted_artifact_found": False,
        "artifact_specialist_version": None,
        "specialist_artifact_identity_match": None,
        "model_execution_path": "NOT_REACHED",
        "model_family": None,
        "executed_specialist_version": None,
        "specialist_execution_identity_match": None,
        "model_family_adapter_invoked": None,
        "calibrator_invoked": None,
        "raw_probability_produced": False,
        "publication_allowed": False,
        "rank_eligible": False,
        "exact_blocker": None,
        "can_execute": False,
    }


def _specialist_identity_matches(assigned: Any, versioned: Any) -> bool | None:
    if not assigned or not versioned:
        return None
    assigned_base = str(assigned).strip().split("@", 1)[0]
    versioned_base = str(versioned).strip().split("@", 1)[0]
    return assigned_base == versioned_base


def _mark_research_utilization(audit: dict[str, Any], detail: dict[str, Any], *, passed: bool) -> None:
    stages = list(detail.get("stages") or [])
    invoked = [
        str(stage.get("worker_id"))
        for stage in stages
        if isinstance(stage, dict) and stage.get("worker_id")
    ]
    audit["research_agents_invoked"] = len(invoked)
    audit["research_agent_failures"] = [
        str(stage.get("worker_id"))
        for stage in stages
        if isinstance(stage, dict)
        and stage.get("worker_id")
        and stage.get("status") != "SUCCEEDED"
    ]
    audit["research_barrier_status"] = "PASS" if passed else "BLOCKED"
    if not passed and audit.get("exact_blocker") is None:
        blockers = list(detail.get("blockers") or [])
        audit["exact_blocker"] = str(blockers[0] if blockers else "SCOUT_RESEARCH_BARRIER_BLOCKED")


def _mark_scored_utilization(audit: dict[str, Any], scored: dict[str, Any]) -> None:
    model_evidence = scored.get("model_evidence") if isinstance(scored.get("model_evidence"), dict) else {}
    prediction = scored.get("prediction") if isinstance(scored.get("prediction"), dict) else {}
    qualification = (
        scored.get("probability_qualification")
        if isinstance(scored.get("probability_qualification"), dict)
        else {}
    )
    research = scored.get("research_model_output") if isinstance(scored.get("research_model_output"), dict) else {}
    model_family = model_evidence.get("model_family") or prediction.get("model_family") or research.get("model_family")
    audit["model_family"] = model_family
    executed_specialist = model_evidence.get("specialist_version") or prediction.get("specialist_version") or research.get("specialist_version")
    audit["executed_specialist_version"] = executed_specialist
    audit["specialist_execution_identity_match"] = _specialist_identity_matches(
        audit.get("assigned_specialist"),
        executed_specialist,
    )
    audit["model_family_adapter_invoked"] = bool(model_family)
    audit["raw_probability_produced"] = any(
        value is not None
        for value in (
            model_evidence.get("raw_model_probability"),
            model_evidence.get("raw_probability"),
            model_evidence.get("probability_more"),
            model_evidence.get("probability_less"),
            prediction.get("raw_model_probability"),
            prediction.get("raw_probability"),
            research.get("raw_specialist_probability"),
        )
    )
    audit["calibrator_invoked"] = any(
        value is not None
        for value in (
            model_evidence.get("calibration_status"),
            model_evidence.get("calibration_method"),
            model_evidence.get("calibrated_probability"),
            model_evidence.get("calibrated_probability_lower_bound"),
            prediction.get("calibration_status"),
            prediction.get("calibrated_probability"),
            prediction.get("calibrated_probability_lower_bound"),
        )
    )
    # Sporting-package completeness is not official publication. A Phase-A
    # MODEL_QUALIFIED_HOLD score may still be probability_publishable for
    # qualification while governed publication remains held.
    audit["publication_allowed"] = official_prop_publication_allowed(scored)
    audit["rank_eligible"] = bool(qualification.get("rank_eligible"))


def _mark_1ip_utilization(audit: dict[str, Any], outcome: dict[str, Any]) -> None:
    result = outcome.get("result") if isinstance(outcome.get("result"), dict) else {}
    detail = outcome.get("detail") if isinstance(outcome.get("detail"), dict) else {}
    barrier = result.get("scout_research_barrier") or detail.get("scout_research_barrier")
    if isinstance(barrier, dict):
        _mark_research_utilization(
            audit,
            barrier,
            passed=outcome.get("code") != "SCOUT_RESEARCH_BARRIER_BLOCKED",
        )
    audit["model_execution_path"] = "DIRECT_SPECIALIST"
    audit["model_family"] = result.get("model_family")
    audit["model_family_adapter_invoked"] = False
    executed_specialist = result.get("controlling_specialist")
    audit["executed_specialist_version"] = executed_specialist
    audit["specialist_execution_identity_match"] = _specialist_identity_matches(
        audit.get("assigned_specialist"),
        executed_specialist,
    )
    audit["specialist_invoked"] = bool(
        outcome.get("model_evaluated") is True
        or detail.get("specialist_invoked") is True
    )
    audit["raw_probability_produced"] = any(
        result.get(key) is not None
        for key in ("raw_probability", "selected_probability")
    )
    audit["calibrator_invoked"] = any(
        result.get(key) is not None
        for key in (
            "calibration_method",
            "calibrated_probability",
            "calibrated_probability_lower_bound",
        )
    )
    result = outcome.get("result") if isinstance(outcome.get("result"), dict) else outcome
    audit["publication_allowed"] = official_prop_publication_allowed(result)
    audit["rank_eligible"] = bool(outcome.get("rank_eligible"))
    if outcome.get("terminal_status") == "HELD" and audit.get("exact_blocker") is None:
        audit["exact_blocker"] = str(outcome.get("code") or "UNKNOWN_BLOCKER")


def _specialist_utilization_summary(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    audits = [
        outcome.get("specialist_utilization_audit")
        for outcome in outcomes
        if isinstance(outcome.get("specialist_utilization_audit"), dict)
    ]
    return {
        "rows_audited": len(audits),
        "research_agent_roster": list(PROP_RESEARCH_AGENT_ROSTER),
        "rows_with_specialist_assigned": sum(bool(a.get("specialist_registered")) for a in audits),
        "rows_research_barrier_invoked": sum(a.get("research_barrier_status") != "NOT_REACHED" for a in audits),
        "rows_research_barrier_passed": sum(a.get("research_barrier_status") == "PASS" for a in audits),
        "rows_specialist_invoked": sum(bool(a.get("specialist_invoked")) for a in audits),
        "rows_fitted_artifact_found": sum(bool(a.get("fitted_artifact_found")) for a in audits),
        "rows_specialist_artifact_identity_proven": sum(
            a.get("specialist_artifact_identity_match") is True for a in audits
        ),
        "rows_specialist_execution_identity_proven": sum(
            a.get("specialist_execution_identity_match") is True for a in audits
        ),
        "rows_model_family_adapter_confirmed": sum(a.get("model_family_adapter_invoked") is True for a in audits),
        "rows_calibrator_confirmed": sum(a.get("calibrator_invoked") is True for a in audits),
        "rows_raw_probability_produced": sum(bool(a.get("raw_probability_produced")) for a in audits),
        "rows_publication_allowed": sum(bool(a.get("publication_allowed")) for a in audits),
        "rows_rank_eligible": sum(bool(a.get("rank_eligible")) for a in audits),
        "can_execute": False,
    }


def _telemetry(outcomes: list[dict[str, Any]]) -> dict[str, int]:
    auto_attempted = 0
    auto_succeeded = 0
    route_blocked = 0
    registry_infrastructure_failures = 0
    acquisition_failures = 0
    model_completed = 0
    for outcome in outcomes:
        acquisition = outcome.get("acquisition") or {}
        if acquisition.get("mode") == "AUTO_HYDRATION":
            auto_attempted += 1
            if acquisition.get("status") == "PASS":
                auto_succeeded += 1
        if outcome.get("code") in {
            "SPECIALIST_ROUTING_UNAVAILABLE",
            "MODEL_UNAVAILABLE",
            "PROP_PROBABILITY_UNAVAILABLE",
            *PROP_ROUTE_REGISTRY_INFRA_CODES,
        } and acquisition.get("mode") == "NOT_ATTEMPTED_ROUTE_BLOCKED":
            route_blocked += 1
        if outcome.get("code") in PROP_ROUTE_REGISTRY_INFRA_CODES:
            registry_infrastructure_failures += 1
        if outcome.get("code") in {
            "RUN_INVALID_ACQUISITION_INCOMPLETE",
            "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE",
            "PROP_AUTO_HYDRATION_PROVIDER_UNAVAILABLE",
            "PROP_PLAYER_IDENTITY_UNRESOLVED",
            "PROP_EVENT_IDENTITY_CONFLICT",
            "MLB_RECENT_STARTS_INSUFFICIENT",
            "MLB_STARTER_STATUS_UNRESOLVED",
            "EVENT_ALREADY_STARTED",
            "PROP_EVIDENCE_PERSISTENCE_UNAVAILABLE",
        }:
            acquisition_failures += 1
        if outcome.get("model_evaluated") is True or outcome.get("terminal_status") == "COMPLETED":
            model_completed += 1
    return {
        "auto_hydration_attempted": auto_attempted,
        "auto_hydration_succeeded": auto_succeeded,
        "route_preflight_blocked": route_blocked,
        "registry_infrastructure_failures": registry_infrastructure_failures,
        "acquisition_failures": acquisition_failures,
        "model_completed": model_completed,
        "false_global_failure_count": 0,
    }


def _scout_research_envelope(run_id: str, candidate_id: str, worker_id: str, payload: dict[str, Any]) -> WorkerJobEnvelope:
    spec = worker_spec(worker_id)
    return WorkerJobEnvelope(
        run_id=run_id,
        job_id=f"{run_id}:{worker_id}",
        candidate_id=candidate_id,
        worker_id=worker_id,
        worker_version=spec.worker_version,
        as_of=datetime.now(timezone.utc).isoformat(),
        input_hash=_compute_input_hash(payload),
        payload=payload,
    )


def _run_mandatory_scout_research(
    *, row_key: str, run_id: str, candidate: dict[str, Any]
) -> tuple[bool, dict[str, Any]]:
    """Mandatory Scout -> Research evidence barrier ahead of the controlling
    prop specialist, driven synchronously in-process against the exact worker
    handlers the durable Agent Runtime coordinator dispatches through Celery
    for full-slate/prop runs (agent_runtime.runner_scout_research). Reused
    from the same primitive as the v17 team-event convergence work -- this
    is not a second Scout/Research implementation.

    Returns (ok, detail). detail["stages"] always lists what ran; when
    ok is False, detail also carries "stage" and "blockers" for the caller
    to report as a fail-closed outcome.
    """
    stages: list[dict[str, Any]] = []

    def _run(worker_id: str, payload: dict[str, Any]):
        env = _scout_research_envelope(run_id, row_key, worker_id, payload)
        out = execute_envelope(env)
        stages.append({"worker_id": worker_id, "status": out.status, "blockers": list(out.blockers)})
        return out

    scout_out = _run("wow.global-scout-coordinator", {"candidate": candidate, "scout_mode": "FOCUSED"})
    if scout_out.status != "SUCCEEDED":
        return False, {"stage": "wow.global-scout-coordinator", "blockers": scout_out.blockers, "stages": stages}

    lane = scout_lane(candidate)
    lane_worker = "wow.prop-scout-router" if lane == "PROP" else "wow.ml-event-scout-router"
    lane_out = _run(lane_worker, {"candidate": candidate})
    if lane_out.status != "SUCCEEDED":
        return False, {"stage": lane_worker, "blockers": lane_out.blockers, "stages": stages}

    reports: list[dict[str, Any]] = []
    team_jobs_ok = True
    for worker_id in RESEARCH_WORKERS:
        out = _run(worker_id, {"candidate": candidate, "evidence": candidate.get("evidence")})
        team_jobs_ok = team_jobs_ok and out.status == "SUCCEEDED"
        reports.append(
            out.output if out.status == "SUCCEEDED" else {"research_status": "DATA_UNOBTAINABLE", "worker_id": worker_id}
        )

    reconciler_out = _run(
        RESEARCH_RECONCILER,
        {
            "research_reports": reports,
            "team_jobs_ok": team_jobs_ok,
            "evidence_present": isinstance(candidate.get("evidence"), dict),
            "event_start_present": bool(candidate.get("event_start_utc")),
        },
    )
    if reconciler_out.status != "SUCCEEDED":
        return False, {"stage": RESEARCH_RECONCILER, "blockers": reconciler_out.blockers, "stages": stages}

    return True, {"stages": stages}


def _score_mlb_1ip_row(
    row: "PickRequestRow",
    row_key: str,
    *,
    market_api: Any,
    request_id: Optional[str],
) -> dict[str, Any]:
    """Canonical MLB 1IP path after specialist/capability/artifact preflight.

    Acquisition, mandatory Scout -> Research, controlling-specialist scoring,
    and provisional final-refresh queuing are delegated to the dedicated 1IP
    ingress helper. The preflight remains in score_pick_request so a genuinely
    missing certified artifact still terminates as MODEL_UNAVAILABLE before
    expensive acquisition begins.
    """
    return score_mlb_1ip_ingress(
        row=row,
        row_key=row_key,
        market_api=market_api,
        request_id=request_id,
        run_research=_run_mandatory_scout_research,
        terminal=_terminal,
        reduce_terminal=reduce_prop_terminal,
    )



_PICK_REQUEST_COMPACT_DETAIL_KEYS = frozenset({
    "result", "detail", "acquisition", "specialist_utilization_audit",
    "evidence", "acquisition_evidence", "box_score_log", "game_log",
    "model_evidence", "failure_path_evidence", "directional_probability_assessments",
    "v17_numerical_engine", "objective_lanes", "backend_traversal",
    "detailed_evidence", "artifact_metadata", "training_metadata", "source_timestamps",
})

def _compact_pick_outcome(outcome: dict[str, Any]) -> dict[str, Any]:
    """Bound synchronous Action payload size without changing row governance."""
    compact = {k: deepcopy(v) for k, v in outcome.items() if k not in _PICK_REQUEST_COMPACT_DETAIL_KEYS}
    detail = outcome.get("detail")
    if isinstance(detail, dict):
        for key in (
            "blocker_code", "failure_class", "blocker", "primary_blocker", "blockers",
            "event_id", "event_start_time", "sport", "league", "player", "stat_type",
            "line", "direction", "controlling_specialist",
        ):
            if detail.get(key) is not None:
                compact[key] = deepcopy(detail[key])
    result = outcome.get("result")
    if isinstance(result, dict):
        prediction = result.get("prediction") if isinstance(result.get("prediction"), dict) else {}
        qualification = result.get("probability_qualification") if isinstance(result.get("probability_qualification"), dict) else {}
        for source, mapping in ((prediction, {"prediction_id":"prediction_id","raw_model_probability":"model_probability","calibrated_probability":"calibrated_probability","calibrated_probability_lower_bound":"calibrated_probability_lower_bound","calibrated_probability_upper_bound":"calibrated_probability_upper_bound","calibrated_upper_bound":"calibrated_probability_upper_bound","calibration_status":"calibration_status","model_version":"model_version"}),(qualification, {"confidence_tier":"confidence_tier","rank_eligible":"rank_eligible","model_supported":"model_supported","terminal_label":"terminal_label"})):
            for src, dst in mapping.items():
                if source.get(src) is not None:
                    compact[dst] = deepcopy(source[src])
    detail_available = any(k in outcome for k in _PICK_REQUEST_COMPACT_DETAIL_KEYS)
    compact["detail_available"] = detail_available
    compact["detail_ref"] = {
        "prediction_id": compact.get("prediction_id"),
        "row_key": compact.get("row_key"),
        "detail_available": detail_available,
    }
    compact["can_execute"] = False
    return compact

def install_pick_request_routes(
    app: Any,
    *,
    market_api: Any,
    auth_dependency: Any,
) -> None:
    """Install one authenticated row-isolated screenshot/discovery scoring route."""
    if any(getattr(route, "path", None) == "/score-pick-request" for route in app.router.routes):
        return

    @app.post(
        "/score-pick-request",
        dependencies=[auth_dependency],
        operation_id="scoreWowPickRequest",
    )
    def score_pick_request(
        batch: PickRequestBatch,
        x_wow_model_identity: Optional[str] = Header(
            default=None,
            alias="X-WOW-Model-Identity",
        ),
    ):
        outcomes: list[dict[str, Any]] = []
        scored_legs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        utilization_by_row: dict[str, dict[str, Any]] = {}

        for index, original_row in enumerate(batch.rows):
            row = original_row
            row_key = row.row_key or f"row-{index + 1}"
            utilization = _new_specialist_utilization_audit()
            utilization_by_row[row_key] = utilization
            canonical_stat = _canonical_stat(row.sport, row.stat_type)
            sport = str(row.sport).strip().upper()
            route_blocked_acquisition = {
                "mode": "NOT_ATTEMPTED_ROUTE_BLOCKED",
                "status": "NOT_ATTEMPTED",
                "can_execute": False,
            }

            specialist = market_api.prod.base_api._controlling_specialist_provider(
                sport,
                canonical_stat,
            )
            if isinstance(specialist, dict):
                utilization["assigned_specialist"] = specialist.get("controlling_specialist")
                utilization["specialist_registered"] = bool(
                    specialist.get("controlling_specialist")
                    and specialist.get("controlling_specialist") != "MODEL_UNAVAILABLE"
                )
            if specialist is None:
                utilization["exact_blocker"] = "SPECIALIST_ROUTING_UNAVAILABLE"
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD",
                        "SPECIALIST_ROUTING_UNAVAILABLE",
                        detail={"specialist_invoked": False},
                        acquisition=route_blocked_acquisition,
                    )
                )
                continue
            if specialist.get("controlling_specialist") == "MODEL_UNAVAILABLE":
                utilization["exact_blocker"] = "MODEL_UNAVAILABLE"
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD",
                        "MODEL_UNAVAILABLE",
                        detail={
                            "sport": sport,
                            "stat_type": canonical_stat,
                            "specialist_invoked": False,
                        },
                        acquisition=route_blocked_acquisition,
                    )
                )
                continue

            lane = market_api.prod._runtime_capability(market_api.prod.PROP_CAPABILITY_KEY)
            publication_research_only = False
            if lane.get("capability_status") != "AVAILABLE":
                preflight = _governed_preflight(market_api)
                blockers = list(dict.fromkeys([
                    *_collect_blockers(lane.get("evidence") or {}),
                    *_collect_blockers(preflight),
                ]))
                # Only the existing /score-prop wrapper owns raw research
                # continuation. Dedicated 1IP ingress has separate authority.
                publication_research_only = (
                    lane.get("capability_status") == "UNAVAILABLE"
                    and canonical_stat != MLB_1IP_STAT_TYPE
                    and _publication_only(blockers)
                    and _publication_research_preflight_valid(lane, preflight)
                )
                if not publication_research_only:
                    utilization["exact_blocker"] = "PROP_PROBABILITY_UNAVAILABLE"
                    outcomes.append(
                        _terminal(
                            row_key,
                            "HELD",
                            "PROP_PROBABILITY_UNAVAILABLE",
                            detail={
                                "governed_probability_capability": "UNAVAILABLE",
                                "capability_evidence": lane.get("evidence") or {},
                                "preflight": preflight,
                                "blockers": blockers or ["UNCLASSIFIED_CAPABILITY_FAILURE"],
                                "controlling_specialist": specialist.get("controlling_specialist"),
                                "specialist_invoked": False,
                            },
                            acquisition=route_blocked_acquisition,
                        )
                    )
                    continue

            route = market_api._prop_route_artifact(sport, canonical_stat)
            route_code = str(route.get("code") or "")
            if route_code in PROP_ROUTE_REGISTRY_INFRA_CODES:
                # Registry transport/shape failure is infrastructure, not proof
                # that the fitted capability is absent. Never rewrite it into
                # MODEL_UNAVAILABLE (failure_codes.md registry rule).
                utilization["exact_blocker"] = route_code
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD",
                        route_code,
                        detail={
                            "terminal_label": "REGISTRY_INFRASTRUCTURE_BLOCKED",
                            "sport": sport,
                            "stat_type": canonical_stat,
                            "specialist_invoked": False,
                            "stage": "EXACT_ROUTE_ARTIFACT_LOOKUP",
                        },
                        acquisition=route_blocked_acquisition,
                    )
                )
                continue
            if route.get("ok") is not True or route.get("code") != "PROP_CERTIFIED_MODEL_ARTIFACT_READY":
                utilization["exact_blocker"] = str(
                    route.get("code") or "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND"
                )
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD",
                        "MODEL_UNAVAILABLE",
                        detail={
                            "blocker_code": route.get("code")
                            or "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
                            "sport": sport,
                            "stat_type": canonical_stat,
                            "specialist_invoked": False,
                        },
                        acquisition=route_blocked_acquisition,
                    )
                )
                continue

            utilization["fitted_artifact_found"] = True
            utilization["artifact_specialist_version"] = route.get("specialist_version")
            utilization["specialist_artifact_identity_match"] = _specialist_identity_matches(
                utilization.get("assigned_specialist"),
                route.get("specialist_version"),
            )

            if canonical_stat == MLB_1IP_STAT_TYPE:
                mlb_1ip_outcome = _score_mlb_1ip_row(row, row_key, market_api=market_api, request_id=batch.request_id)
                _mark_1ip_utilization(utilization, mlb_1ip_outcome)
                outcomes.append(mlb_1ip_outcome)
                if mlb_1ip_outcome["terminal_status"] == "COMPLETED":
                    scored_legs.append(
                        (_portfolio_leg(row_key, row, canonical_stat, mlb_1ip_outcome.get("result") or {}), mlb_1ip_outcome)
                    )
                continue

            acquisition: dict[str, Any]
            nba_sources: Optional[list[NBAPregameSourceTrace]] = (
                [] if sport == "NBA" and row.evidence is None else None
            )
            if row.evidence is None:
                try:
                    raw = auto_hydrate_prop_evidence(
                        sport=sport,
                        player=row.player,
                        stat_type=canonical_stat,
                        event_start_time=row.event_start_time,
                        source_capture_timestamp=row.source_capture_timestamp,
                        source_label=f"{row.source_type}:{row.platform or 'UNKNOWN'}",
                        **({"record_nba_pregame_sources": nba_sources.append} if nba_sources is not None else {}),
                    )
                    row = row.model_copy(
                        update={"evidence": RawPropEvidence.model_validate(raw)}
                    )
                    acquisition = {
                        "mode": "AUTO_HYDRATION",
                        "status": "PASS",
                        "provider": provider_for_sport(sport, canonical_stat),
                        "source_type": row.source_type,
                        "platform": row.platform,
                        "can_execute": False,
                    }
                except PropAutoHydrationError as exc:
                    acquisition = {
                        "mode": "AUTO_HYDRATION",
                        "status": "FAILED",
                        "provider": provider_for_sport(sport, canonical_stat),
                        "source_type": row.source_type,
                        "platform": row.platform,
                        "can_execute": False,
                    }
                    outcomes.append(
                        _terminal(
                            row_key,
                            "HELD" if _auto_hydration_hold(exc.code) else "REJECTED",
                            exc.code,
                            detail=_hydration_failure_detail(exc),
                            acquisition=acquisition,
                        )
                    )
                    continue
                except Exception as exc:
                    acquisition = {
                        "mode": "AUTO_HYDRATION",
                        "status": "FAILED",
                        "provider": provider_for_sport(sport, canonical_stat),
                        "source_type": row.source_type,
                        "platform": row.platform,
                        "can_execute": False,
                    }
                    outcomes.append(
                        _terminal(
                            row_key,
                            "HELD",
                            "PROP_AUTO_HYDRATION_INTERNAL_ERROR",
                            detail={"error_type": type(exc).__name__, "specialist_invoked": False},
                            acquisition=acquisition,
                        )
                    )
                    continue
            else:
                acquisition = {
                    "mode": "CALLER_SUPPLIED_RAW_EVIDENCE",
                    "status": "PASS_PENDING_VALIDATION",
                    "source_type": row.source_type,
                    "platform": row.platform,
                    "can_execute": False,
                }

            try:
                normalized = _validate_evidence(row, canonical_stat)
                acquisition["status"] = "PASS"
            except ValueError as exc:
                acquisition["status"] = "FAILED_VALIDATION"
                reason = str(exc)
                if reason.split(":", 1)[0] == PLAYER_RULED_OUT:
                    # Participation invalidation keeps its own terminal. It is
                    # not an incomplete acquisition, a model rejection, or an
                    # absent fitted capability.
                    outcomes.append(
                        _terminal(
                            row_key,
                            "REJECTED",
                            PLAYER_RULED_OUT,
                            detail={
                                "blocker": PLAYER_RULED_OUT,
                                "terminal_label": PLAYER_RULED_OUT,
                                "designation": reason.split(":", 1)[1] if ":" in reason else None,
                                "model_evaluated": False,
                                "specialist_invoked": False,
                            },
                            acquisition=acquisition,
                        )
                    )
                    continue
                outcomes.append(
                    _terminal(
                        row_key,
                        "REJECTED",
                        "RUN_INVALID_ACQUISITION_INCOMPLETE",
                        detail={"blocker": str(exc), "specialist_invoked": False},
                        acquisition=acquisition,
                    )
                )
                continue

            premodel_blockers: list[str] = []
            if normalized.get("availability_requires_revalidation") is True:
                # A provisional official basis (MLB probable starter), or a
                # recheck that failed to discharge it, names the player for the
                # game but is not confirmed participation. The obligation is
                # more specific than plain UNVERIFIED, so it is reported first:
                # the row may be scored for research, but it cannot enter the
                # Verified Pool until the final refresh rechecks the same
                # official source.
                premodel_blockers.append(PLAYER_AVAILABILITY_RECHECK_REQUIRED)
                acquisition["availability_status"] = "PROVISIONAL_RECHECK_REQUIRED"
            elif normalized.get("availability_status") == AVAILABILITY_UNVERIFIED:
                # No official participation evidence was retrieved. Compute the
                # probability for research, but keep the row out of the Verified
                # Pool until availability is verified.
                premodel_blockers.append(PLAYER_AVAILABILITY_UNVERIFIED)
                acquisition["availability_status"] = AVAILABILITY_UNVERIFIED

            if normalized.get("availability_recheck") is not None:
                acquisition["availability_recheck"] = normalized["availability_recheck"]
                if normalized.get("availability_requires_revalidation") is False:
                    # Only a discharged obligation changes the reported status;
                    # a provisional row reports its recheck obligation instead.
                    acquisition["availability_status"] = normalized.get("availability_status")

            snapshot_id, fingerprint, snapshot = _snapshot_payload(
                row, normalized, premodel_blockers
            )
            if nba_sources is not None:
                try:
                    validate_nba_pregame_snapshot_trace(nba_sources)
                except NBAPropHydrationError as exc:
                    acquisition["status"] = "FAILED_SOURCE_RIGHTS"
                    outcomes.append(
                        _terminal(
                            row_key, "HELD", exc.code,
                            detail=_hydration_failure_detail(exc),
                            acquisition=acquisition,
                        )
                    )
                    continue
            try:
                snapshot_db = market_api.prod.get_client()
                stored = stored_snapshot_for_reuse(
                    snapshot_db,
                    rate_provenance=row.evidence.rate_provenance,
                    snapshot=snapshot,
                )
                if stored is not None:
                    # Already frozen: a second ID at the same capture instant
                    # would make the latest snapshot ambiguous.
                    snapshot_id = str(stored["source_snapshot_id"])
                    snapshot["source_snapshot_id"] = snapshot_id
                    acquisition["snapshot_reuse"] = "STORED_SNAPSHOT"
                    # The newly computed marker hash names a different ID.
                    # Only a durable, UUID-bound original can describe reuse.
                    fingerprint = original_fingerprint_for_reuse(snapshot_db, snapshot_id=snapshot_id)
                    acquisition["snapshot_fingerprint_status"] = (
                        "ORIGINAL_FINGERPRINT_VERIFIED" if fingerprint is not None
                        else "ORIGINAL_FINGERPRINT_UNVERIFIED"
                    )
                else:
                    snapshot_db.table("wow_prop_evidence_snapshots").upsert(
                        snapshot,
                        on_conflict="source_snapshot_id",
                    ).execute()
            except Exception as exc:
                acquisition["status"] = "FAILED_PERSISTENCE"
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD",
                        "PROP_EVIDENCE_PERSISTENCE_UNAVAILABLE",
                        detail={
                            "error_type": type(exc).__name__,
                            "specialist_invoked": False,
                        },
                        snapshot_id=snapshot_id,
                        acquisition=acquisition,
                    )
                )
                continue

            acquisition["snapshot_status"] = "FROZEN"
            acquisition["source_snapshot_id"] = snapshot_id

            research_candidate = {
                "sport": sport,
                "league": row.league,
                "official_event_id": row.event_id,
                "participant": row.player,
                "opponent": row.opponent,
                "market_family": "PLAYER_PROP",
                "stat_family": canonical_stat,
                "period": market_api._prop_period(canonical_stat) if hasattr(market_api, "_prop_period") else "FULL_GAME",
                "exact_line": float(row.line),
                "side": str(row.direction).strip().upper(),
                "event_start_utc": row.event_start_time,
                # Research consumes the same frozen evidence packet that was
                # persisted for scoring, not the smaller identity/timestamp
                # normalization shell. This preserves one evidence authority
                # across Scout/Research and the fitted-model path.
                "evidence": snapshot,
            }
            research_ok, research_detail = _run_mandatory_scout_research(
                row_key=row_key,
                run_id=f"pick-request-prop-{batch.request_id or 'adhoc'}-{row_key}",
                candidate=research_candidate,
            )
            _mark_research_utilization(utilization, research_detail, passed=research_ok)
            if not research_ok:
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD",
                        "SCOUT_RESEARCH_BARRIER_BLOCKED",
                        detail={
                            "terminal_label": "RESEARCH_INTEREST",
                            "stage": research_detail.get("stage"),
                            "blocker": (
                                (research_detail.get("blockers") or ["SCOUT_RESEARCH_BARRIER_BLOCKED"])[0]
                            ),
                            "scout_research_barrier": research_detail,
                            "specialist_invoked": False,
                        },
                        snapshot_id=snapshot_id,
                        acquisition=acquisition,
                    )
                )
                continue

            request_payload: dict[str, Any] = {
                "event_id": normalized["event_id"],
                "event_start_time": normalized["event_start_time"],
                "sport": sport,
                "player": normalized["player"],
                "stat_type": canonical_stat,
                "line": row.line,
                "direction": str(row.direction).strip().upper(),
                "source_snapshot_id": snapshot_id,
                "seed": row.seed,
                "money_lane_status": row.money_lane_status,
            }
            if row.platform is not None:
                # Platform identifies which reviewed server rule to hydrate;
                # it never supplies settlement semantics itself.
                request_payload["settlement_provider"] = row.platform
            request_payload.update(_market_quotes_for_scoring(row))

            try:
                score_req = market_api.ScorePropRequest(**request_payload)
                utilization["specialist_invoked"] = True
                utilization["model_execution_path"] = "CERTIFIED_MODEL_FAMILY_ADAPTER"
                if publication_research_only:
                    # Bind this request to the existing raw specialist scorer
                    # before invocation. A later publication-health recovery
                    # cannot upgrade it to governed prediction persistence.
                    scored = market_api.score_prop_research(
                        score_req,
                        x_wow_model_identity=x_wow_model_identity,
                        lane=lane,
                        preflight=preflight,
                        blockers=blockers,
                    )
                else:
                    scored = market_api.score_prop(
                        score_req,
                        x_wow_model_identity=x_wow_model_identity,
                    )
                if publication_research_only and not (
                    isinstance(scored, dict)
                    and scored.get("ok") is True
                    and scored.get("research_only") is True
                    and scored.get("probability_publishable") is False
                    and scored.get("governed_publishable") is False
                ):
                    raise HTTPException(status_code=409, detail={
                        "code": "MODEL_OUTPUT_INVALID",
                        "blocker_code": "PUBLICATION_LOCK_RESEARCH_CONTRACT_INVALID",
                        "specialist_invoked": True,
                        "scoring_attempted": True,
                        "probability_publishable": False,
                        "can_execute": False,
                    })
            except HTTPException as exc:
                raw_detail = (
                    exc.detail
                    if isinstance(exc.detail, dict)
                    else {"message": str(exc.detail)}
                )
                code = str(raw_detail.get("code") or "ROW_SCORING_FAILED")
                utilization["exact_blocker"] = str(
                    raw_detail.get("blocker_code") or raw_detail.get("blocker") or code
                )
                held_status = (
                    exc.status_code >= 500
                    or exc.status_code == 409
                    or code == "MODEL_UNAVAILABLE"
                )
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD" if held_status else "REJECTED",
                        code,
                        detail=raw_detail,
                        snapshot_id=snapshot_id,
                        acquisition=acquisition,
                    )
                )
                continue
            except Exception as exc:
                utilization["exact_blocker"] = "ROW_SCORING_UNAVAILABLE"
                outcomes.append(
                    _terminal(
                        row_key,
                        "HELD",
                        "ROW_SCORING_UNAVAILABLE",
                        detail={"error_type": type(exc).__name__},
                        snapshot_id=snapshot_id,
                        acquisition=acquisition,
                    )
                )
                continue

            _mark_scored_utilization(utilization, scored)
            completed_outcome = _completed_scored_outcome(
                row_key=row_key,
                scored=scored,
                snapshot_id=snapshot_id,
                fingerprint=fingerprint,
                acquisition=acquisition,
                premodel_blockers=premodel_blockers,
            )
            outcomes.append(completed_outcome)
            if completed_outcome["terminal_status"] == "COMPLETED":
                scored_legs.append((_portfolio_leg(row_key, row, canonical_stat, scored), completed_outcome))

        _apply_portfolio_governance(batch.request_id, scored_legs)

        for outcome in outcomes:
            audit = utilization_by_row.get(str(outcome.get("row_key")))
            if audit is not None:
                outcome["specialist_utilization_audit"] = audit

        completed = sum(
            1 for outcome in outcomes if outcome["terminal_status"] == "COMPLETED"
        )
        held = sum(
            1 for outcome in outcomes if outcome["terminal_status"] == "HELD"
        )
        rejected = sum(
            1 for outcome in outcomes if outcome["terminal_status"] == "REJECTED"
        )
        pick_rejected_count = sum(1 for outcome in outcomes if outcome.get("pick_rejected") is True)
        infrastructure_blocked_count = sum(1 for outcome in outcomes if outcome.get("infrastructure_blocked") is True)
        rows_in = len(batch.rows)
        reconciliation_pass = rows_in == completed + held + rejected
        if not reconciliation_pass:
            raise HTTPException(
                status_code=500,
                detail={
                    "code": "PICK_REQUEST_RECONCILIATION_FAILED",
                    "rows_in": rows_in,
                    "rows_completed": completed,
                    "rows_held": held,
                    "rows_rejected": rejected,
                    "probability_publishable": False,
                    "can_execute": False,
                },
            )

        if completed == rows_in:
            run_controller_status = "COMPLETE"
        elif completed > 0:
            run_controller_status = "DEGRADED"
        else:
            run_controller_status = "BLOCKED"

        return {
            "ok": completed > 0,
            "request_id": batch.request_id,
            "run_controller_status": run_controller_status,
            "rows_in": rows_in,
            "rows_completed": completed,
            "rows_held": held,
            "rows_rejected": rejected,
            "pick_rejected_count": pick_rejected_count,
            "infrastructure_blocked_count": infrastructure_blocked_count,
            "reconciliation_pass": reconciliation_pass,
            "telemetry": _telemetry(outcomes),
            "specialist_utilization_summary": _specialist_utilization_summary(outcomes),
            "response_mode": batch.response_mode,
            "rows": ([_compact_pick_outcome(outcome) for outcome in outcomes] if batch.response_mode == "COMPACT" else outcomes),
            "detail_retrieval": ({"mode": "IMMUTABLE_RECEIPT_LOOKUP", "operation_id": "lookupWowV17PredictionReceipts"} if batch.response_mode == "COMPACT" else None),
            "probability_objective": "GOVERNED_MODEL_ONLY",
            "can_execute": False,
        }
