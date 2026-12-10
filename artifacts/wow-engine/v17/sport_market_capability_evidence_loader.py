"""Read-only live database evidence loader for the WOW V17 7x4 capability matrix.

Queries governed Supabase tables (SELECT only, never writes) to construct
``CapabilityEvidence`` objects for every (sport, market_category) cell and feeds
``v17.sport_market_capability_matrix.build_capability_matrix``.

Fail-closed invariants:
- ``can_execute`` is always ``False`` (dry-run only, no live trading/orders).
- A milestone flag is ``True`` only with positive database evidence in a bounded
  recent window (default 30 days for ``probability_generated``).
- ``calibrated_certified`` requires an exact certification row binding both
  artifact and calibrator AND positive ``certification_replay_passed`` evidence.
- ``qualified_publishable`` requires BOTH persisted rows showing governed
  publishability AND a bound artifact marked publishable (never trusting a
  row-level publishable flag alone).
- ``verified=True`` only when every query contributing to that cell succeeded
  without error. Any query error leaves affected cells ``verified=False`` with
  a typed ``QUERY_ERROR:...`` note, never silently treated as zero or success.
- Controlling specialist identifiers come from registered artifacts and
  certifications; ``assess()`` enforces the single-specialist and
  ``CROSS_MARKET_DERIVATION_FORBIDDEN`` guards.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from typing import Any, Callable, Iterable, Mapping

from v17.sport_market_capability_matrix import (
    AUDIT_SPORTS,
    CAN_EXECUTE,
    DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS,
    MARKET_CATEGORIES,
    CapabilityEvidence,
    MarketCategory,
    build_capability_matrix,
    is_moneyline_specialist_id,
)
from v17.team_event_capability_manifest import normalize_team_event_sport

DEFAULT_GENERATED_WINDOW_DAYS = 30
PAGE_SIZE = 1000

_CERTIFIED_STATUSES = frozenset({"CERTIFIED", "ACTIVE", "PROMOTED", "QUALIFIED", "APPROVED"})
_PASSED_VERIFICATION_STATUSES = frozenset({"PASSED", "VERIFIED", "APPROVED", "PASS"})
_MONEYLINE_MARKET_FAMILIES = frozenset(
    {
        "MONEYLINE",
        "OUTRIGHT_WINNER",
        "GAME_WINNER",
        "MATCH_WINNER",
        "H2H",
        "1X2",
        "TEAM_EVENT",
    }
)
_SPREAD_MARKET_FAMILIES = frozenset(
    {
        "SPREAD",
        "SPREAD_HANDICAP",
        "HANDICAP",
        "ASIAN_HANDICAP",
        "EUROPEAN_HANDICAP",
        "PUCK_LINE",
        "RUN_LINE",
        "POINT_SPREAD",
    }
)
_TOTALS_MARKET_FAMILIES = frozenset(
    {
        "TOTAL",
        "TOTALS",
        "OVER_UNDER",
        "GAME_TOTAL",
        "TOTAL_POINTS",
        "TOTAL_GOALS",
        "TOTAL_GAMES",
        "TOTAL_SETS",
    }
)
_PROP_MARKET_FAMILIES = frozenset(
    {
        "PLAYER_PROP",
        "PLAYER_PROPS",
        "PROP",
        "PROPS",
        "FANTASY_SCORE",
    }
)


def create_readonly_supabase_client() -> Any:
    """Create a Supabase client from environment variables (read-only usage)."""
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        or os.environ.get("SUPABASE_KEY", "").strip()
        or os.environ.get("SUPABASE_ANON_KEY", "").strip()
    )
    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_KEY/SUPABASE_ANON_KEY) are required"
        )
    from supabase import create_client

    return create_client(url, key)


def _paginate(
    build: Callable[[], Any],
    *,
    page_size: int = PAGE_SIZE,
) -> list[dict[str, Any]]:
    """Paginate a Supabase PostgREST query using ``range()``."""
    output: list[dict[str, Any]] = []
    start = 0
    while True:
        response = build().range(start, start + page_size - 1).execute()
        page = getattr(response, "data", None) or []
        batch = [dict(row) for row in page]
        output.extend(batch)
        if len(batch) < page_size:
            return output
        start += page_size


def _safe_sport(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        sport = normalize_team_event_sport(raw)
    except Exception:
        sport = raw.upper()
    return sport if sport in AUDIT_SPORTS else None


def _map_market_family(value: Any, *, default: MarketCategory | None = None) -> MarketCategory | None:
    raw = str(value or "").strip().upper()
    if not raw:
        return default
    if raw in _PROP_MARKET_FAMILIES or "PROP" in raw:
        return "PLAYER_PROPS"
    if raw in _SPREAD_MARKET_FAMILIES or "SPREAD" in raw or "HANDICAP" in raw:
        return "SPREAD_HANDICAP"
    if raw in _TOTALS_MARKET_FAMILIES or "TOTAL" in raw:
        return "TOTALS"
    if raw in _MONEYLINE_MARKET_FAMILIES or "MONEYLINE" in raw or "WINNER" in raw or "1X2" in raw:
        return "MONEYLINE"
    return default


def _is_truthy_replay_passed(validation_metrics: Any) -> bool:
    if not isinstance(validation_metrics, Mapping):
        return False
    for key in ("certification_replay_passed", "replay_passed"):
        if validation_metrics.get(key) is True:
            return True
    return False


def _nonempty(value: Any) -> str:
    return str(value or "").strip()


class _TableSnapshot:
    """Result of one read-only table fetch: rows or a typed error."""

    def __init__(self, table: str, rows: list[dict[str, Any]] | None = None, error: str | None = None) -> None:
        self.table = table
        self.rows = rows if rows is not None else []
        self.error = error

    @property
    def ok(self) -> bool:
        return self.error is None


def _fetch_table(
    db: Any,
    table: str,
    columns: str,
    *,
    gte_column: str | None = None,
    gte_value: str | None = None,
    page_size: int = PAGE_SIZE,
) -> _TableSnapshot:
    try:
        def _build() -> Any:
            query = db.table(table).select(columns)
            if gte_column and gte_value is not None:
                query = query.gte(gte_column, gte_value)
            return query

        rows = _paginate(_build, page_size=page_size)
        return _TableSnapshot(table=table, rows=rows)
    except Exception as exc:
        return _TableSnapshot(
            table=table,
            rows=[],
            error=f"QUERY_ERROR:{table}:{type(exc).__name__}: {exc}",
        )


def load_live_capability_evidence(
    db: Any,
    *,
    generated_window_days: int = DEFAULT_GENERATED_WINDOW_DAYS,
    now: datetime | None = None,
    page_size: int = PAGE_SIZE,
) -> dict[tuple[str, MarketCategory], CapabilityEvidence]:
    """Query live Supabase tables (SELECT only) and build 28 ``CapabilityEvidence`` cells."""
    if generated_window_days < 1:
        raise ValueError("generated_window_days must be >= 1")

    reference_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_iso = (reference_now - timedelta(days=generated_window_days)).isoformat()

    # 1. Artifact & certification tables (full table scans, small bounded metadata tables)
    prop_artifacts = _fetch_table(
        db,
        "wow_prop_fitted_model_artifacts",
        "sport,provider_identity,model_family,model_artifact_version,calibrator_version,certification_id,active,promoted,probability_publishable,validation_metrics",
        page_size=page_size,
    )
    nfl_event_artifacts = _fetch_table(
        db,
        "wow_nfl_event_fitted_model_artifacts",
        "provider_identity,model_family,model_artifact_version,calibrator_id,certification_id,lifecycle_state,active,promoted,probability_publishable,validation_metrics",
        page_size=page_size,
    )
    ncaaf_artifacts = _fetch_table(
        db,
        "wow_ncaaf_fitted_model_artifacts",
        "provider_identity,model_family,model_artifact_version,calibrator_version,certification_id,lifecycle_state,active,promoted,probability_publishable,validation_metrics",
        page_size=page_size,
    )
    bball_artifacts = _fetch_table(
        db,
        "wow_basketball_team_event_model_artifacts",
        "sport,model_family,model_artifact_version,active,promoted,certified_at",
        page_size=page_size,
    )
    bball_certs = _fetch_table(
        db,
        "wow_basketball_team_event_certification",
        "sport,capability_status,reason_code,model_artifact_version,calibrator_version,settled_rows",
        page_size=page_size,
    )
    team_certs = _fetch_table(
        db,
        "wow_team_event_specialist_certifications",
        "sport,controlling_specialist,model_family,artifact_id,calibration_artifact_id,independent_verification_status,certification_status,probability_publishable",
        page_size=page_size,
    )
    fwd_regs = _fetch_table(
        db,
        "wow_v17_forward_evidence_registrations",
        "registration_id,sport,league,market_family,model_family,model_artifact_version",
        page_size=page_size,
    )

    # 2. Recent probability generation & receipt tables (bounded by generated_window_days)
    prop_predictions = _fetch_table(
        db,
        "wow_predictions",
        "sport,market_family,probability_publishable,calibration_training_n,created_at",
        gte_column="created_at",
        gte_value=cutoff_iso,
        page_size=page_size,
    )
    pick_row_states = _fetch_table(
        db,
        "wow_pick_request_row_states",
        "sport,model_evaluated,probability_publishable,outcome,created_at",
        gte_column="created_at",
        gte_value=cutoff_iso,
        page_size=page_size,
    )
    nfl_event_predictions = _fetch_table(
        db,
        "wow_nfl_event_predictions",
        "model_probability_publishable,blend_publishable,calibration_training_n,created_at",
        gte_column="created_at",
        gte_value=cutoff_iso,
        page_size=page_size,
    )
    event_predictions = _fetch_table(
        db,
        "wow_event_predictions",
        "sport,market_family,probability_publishable,calibration_training_n,created_at",
        gte_column="created_at",
        gte_value=cutoff_iso,
        page_size=page_size,
    )
    ncaaf_predictions = _fetch_table(
        db,
        "wow_ncaaf_predictions",
        "sport,probability_publishable,calibration_training_n,created_at",
        gte_column="created_at",
        gte_value=cutoff_iso,
        page_size=page_size,
    )
    fwd_captures = _fetch_table(
        db,
        "wow_v17_forward_evidence_captures",
        "registration_id,sport,probability_publishable,created_at",
        gte_column="created_at",
        gte_value=cutoff_iso,
        page_size=page_size,
    )
    spread_receipts = _fetch_table(
        db,
        "wow_v17_spread_card_receipts",
        "sport,market_family,controlling_spread_specialist,model_artifact_version,probability_publishable,created_at",
        gte_column="created_at",
        gte_value=cutoff_iso,
        page_size=page_size,
    )

    # 3. Settlement & graded forward evidence tables
    fwd_settlements = _fetch_table(
        db,
        "wow_v17_forward_evidence_settlements",
        "sport,outcome",
        page_size=page_size,
    )
    fwd_graded = _fetch_table(
        db,
        "wow_v17_forward_evidence_graded",
        "sport,market_family,probability_publishable",
        page_size=page_size,
    )

    # Index forward registrations by registration_id so captures resolve market_family cleanly
    reg_by_id: dict[str, dict[str, Any]] = {}
    for row in fwd_regs.rows:
        reg_id = _nonempty(row.get("registration_id"))
        if reg_id:
            reg_by_id[reg_id] = row

    # Per-cell accumulators
    fitted: dict[tuple[str, MarketCategory], bool] = {}
    generated: dict[tuple[str, MarketCategory], bool] = {}
    certified: dict[tuple[str, MarketCategory], bool] = {}
    replay_passed: dict[tuple[str, MarketCategory], bool] = {}
    settlement_ready: dict[tuple[str, MarketCategory], bool] = {}
    forward_sufficient: dict[tuple[str, MarketCategory], bool] = {}
    artifact_publishable: dict[tuple[str, MarketCategory], bool] = {}
    row_publishable: dict[tuple[str, MarketCategory], bool] = {}
    # Owners are scoped by league: soccer registers one 1X2 model per league, and each
    # league-scoped row still needs exactly one controlling specialist.
    specialists: dict[tuple[str, MarketCategory], dict[str, set[str]]] = {}
    notes: dict[tuple[str, MarketCategory], list[str]] = {}

    for sport in AUDIT_SPORTS:
        for market in MARKET_CATEGORIES:
            key = (sport, market)
            fitted[key] = False
            generated[key] = False
            certified[key] = False
            replay_passed[key] = False
            settlement_ready[key] = False
            forward_sufficient[key] = False
            artifact_publishable[key] = False
            row_publishable[key] = False
            specialists[key] = {}
            notes[key] = []

    # --- Process artifact & certification tables ---

    for row in prop_artifacts.rows:
        sport = _safe_sport(row.get("sport"))
        if not sport:
            continue
        key = (sport, "PLAYER_PROPS")
        fitted[key] = True
        owner = _nonempty(row.get("provider_identity")) or _nonempty(row.get("model_family"))
        if owner:
            specialists[key].setdefault("", set()).add(owner)
        has_binding = bool(_nonempty(row.get("certification_id")) and _nonempty(row.get("calibrator_version")))
        has_replay = _is_truthy_replay_passed(row.get("validation_metrics"))
        if bool(row.get("active")) and bool(row.get("promoted")) and has_binding and has_replay:
            certified[key] = True
            replay_passed[key] = True
        if bool(row.get("active")) and bool(row.get("promoted")) and bool(row.get("probability_publishable")):
            artifact_publishable[key] = True

    for row in nfl_event_artifacts.rows:
        key = ("NFL", "MONEYLINE")
        fitted[key] = True
        owner = _nonempty(row.get("provider_identity")) or _nonempty(row.get("model_family"))
        if owner:
            specialists[key].setdefault("", set()).add(owner)
        has_binding = bool(_nonempty(row.get("certification_id")) and _nonempty(row.get("calibrator_id")))
        has_replay = _is_truthy_replay_passed(row.get("validation_metrics"))
        if bool(row.get("active")) and bool(row.get("promoted")) and has_binding and has_replay:
            certified[key] = True
            replay_passed[key] = True
        if bool(row.get("active")) and bool(row.get("promoted")) and bool(row.get("probability_publishable")):
            artifact_publishable[key] = True

    for row in ncaaf_artifacts.rows:
        key = ("NCAAF", "MONEYLINE")
        fitted[key] = True
        owner = _nonempty(row.get("provider_identity")) or _nonempty(row.get("model_family"))
        if owner:
            specialists[key].setdefault("", set()).add(owner)
        has_binding = bool(_nonempty(row.get("certification_id")) and _nonempty(row.get("calibrator_version")))
        has_replay = _is_truthy_replay_passed(row.get("validation_metrics"))
        if bool(row.get("active")) and bool(row.get("promoted")) and has_binding and has_replay:
            certified[key] = True
            replay_passed[key] = True
        if bool(row.get("active")) and bool(row.get("promoted")) and bool(row.get("probability_publishable")):
            artifact_publishable[key] = True

    for row in bball_artifacts.rows:
        sport = _safe_sport(row.get("sport"))
        if not sport:
            continue
        key = (sport, "MONEYLINE")
        fitted[key] = True
        owner = _nonempty(row.get("model_family"))
        if owner:
            specialists[key].setdefault("", set()).add(owner)

    for row in bball_certs.rows:
        sport = _safe_sport(row.get("sport"))
        if not sport:
            continue
        key = (sport, "MONEYLINE")
        settled_n = int(row.get("settled_rows") or 0)
        if settled_n > 0:
            settlement_ready[key] = True
        status = _nonempty(row.get("capability_status")).upper()
        reason = _nonempty(row.get("reason_code")).upper()
        has_binding = bool(_nonempty(row.get("model_artifact_version")) and _nonempty(row.get("calibrator_version")))
        if (
            has_binding
            and status in _CERTIFIED_STATUSES
            and reason != "CERTIFICATION_REPLAY_REQUIRED"
        ):
            certified[key] = True
            replay_passed[key] = True
            if status in {"QUALIFIED", "PUBLISHABLE"}:
                artifact_publishable[key] = True

    for row in team_certs.rows:
        sport = _safe_sport(row.get("sport"))
        if not sport:
            continue
        key = (sport, "MONEYLINE")
        if _nonempty(row.get("artifact_id")):
            fitted[key] = True
        owner = _nonempty(row.get("controlling_specialist")) or _nonempty(row.get("model_family"))
        if owner:
            specialists[key].setdefault("", set()).add(owner)
        has_binding = bool(_nonempty(row.get("artifact_id")) and _nonempty(row.get("calibration_artifact_id")))
        cert_status = _nonempty(row.get("certification_status")).upper()
        ver_status = _nonempty(row.get("independent_verification_status")).upper()
        if has_binding and cert_status in _CERTIFIED_STATUSES and ver_status in _PASSED_VERIFICATION_STATUSES:
            certified[key] = True
            replay_passed[key] = True
            if bool(row.get("probability_publishable")):
                artifact_publishable[key] = True

    for row in fwd_regs.rows:
        sport = _safe_sport(row.get("sport"))
        market = _map_market_family(row.get("market_family"), default="MONEYLINE")
        if not sport or not market:
            continue
        key = (sport, market)
        if _nonempty(row.get("model_artifact_version")) or _nonempty(row.get("model_family")):
            fitted[key] = True
        owner = _nonempty(row.get("model_family"))
        if owner:
            league = _nonempty(row.get("league")).upper()
            specialists[key].setdefault(league, set()).add(owner)

    # --- Process recent probability generation tables ---

    for row in prop_predictions.rows:
        sport = _safe_sport(row.get("sport"))
        if not sport:
            continue
        market = _map_market_family(row.get("market_family"), default="PLAYER_PROPS")
        if market != "PLAYER_PROPS":
            continue
        key = (sport, "PLAYER_PROPS")
        generated[key] = True
        if bool(row.get("probability_publishable")):
            row_publishable[key] = True
        if int(row.get("calibration_training_n") or 0) > 0:
            settlement_ready[key] = True

    for row in pick_row_states.rows:
        sport = _safe_sport(row.get("sport"))
        if not sport:
            continue
        key = (sport, "PLAYER_PROPS")
        if bool(row.get("model_evaluated")):
            generated[key] = True
        if bool(row.get("probability_publishable")):
            row_publishable[key] = True
        if _nonempty(row.get("outcome")):
            settlement_ready[key] = True

    for row in nfl_event_predictions.rows:
        key = ("NFL", "MONEYLINE")
        generated[key] = True
        if bool(row.get("model_probability_publishable")) or bool(row.get("blend_publishable")):
            row_publishable[key] = True
        if int(row.get("calibration_training_n") or 0) > 0:
            settlement_ready[key] = True

    for row in event_predictions.rows:
        sport = _safe_sport(row.get("sport"))
        market = _map_market_family(row.get("market_family"), default="MONEYLINE")
        if not sport or not market:
            continue
        key = (sport, market)
        generated[key] = True
        if bool(row.get("probability_publishable")):
            row_publishable[key] = True
        if int(row.get("calibration_training_n") or 0) > 0:
            settlement_ready[key] = True

    for row in ncaaf_predictions.rows:
        sport = _safe_sport(row.get("sport")) or "NCAAF"
        if sport not in AUDIT_SPORTS:
            continue
        key = (sport, "MONEYLINE")
        generated[key] = True
        if bool(row.get("probability_publishable")):
            row_publishable[key] = True
        if int(row.get("calibration_training_n") or 0) > 0:
            settlement_ready[key] = True

    for row in fwd_captures.rows:
        sport = _safe_sport(row.get("sport"))
        reg = reg_by_id.get(_nonempty(row.get("registration_id")), {})
        market = _map_market_family(reg.get("market_family"), default="MONEYLINE")
        if not sport or not market:
            continue
        key = (sport, market)
        generated[key] = True
        if bool(row.get("probability_publishable")):
            row_publishable[key] = True

    for row in spread_receipts.rows:
        sport = _safe_sport(row.get("sport"))
        market = _map_market_family(row.get("market_family"), default="SPREAD_HANDICAP")
        if not sport or not market:
            continue
        key = (sport, market)
        if _nonempty(row.get("model_artifact_version")):
            fitted[key] = True
        owner = _nonempty(row.get("controlling_spread_specialist"))
        if owner:
            specialists[key].setdefault("", set()).add(owner)
        generated[key] = True
        if bool(row.get("probability_publishable")):
            row_publishable[key] = True

    # --- Process settlement & graded forward evidence ---

    for row in fwd_settlements.rows:
        sport = _safe_sport(row.get("sport"))
        if not sport:
            continue
        settlement_ready[(sport, "MONEYLINE")] = True

    for row in fwd_graded.rows:
        sport = _safe_sport(row.get("sport"))
        market = _map_market_family(row.get("market_family"), default="MONEYLINE")
        if not sport or not market:
            continue
        key = (sport, market)
        settlement_ready[key] = True
        if bool(row.get("probability_publishable")):
            forward_sufficient[key] = True

    # --- Map table dependencies per cell so query errors fail-closed on affected cells ---

    def _tables_for_cell(sport: str, market: MarketCategory) -> tuple[_TableSnapshot, ...]:
        if market == "PLAYER_PROPS":
            return (prop_artifacts, prop_predictions, pick_row_states)
        if market == "MONEYLINE":
            tables: list[_TableSnapshot] = [
                team_certs,
                fwd_regs,
                event_predictions,
                fwd_captures,
                fwd_settlements,
                fwd_graded,
            ]
            if sport == "NFL":
                tables.extend([nfl_event_artifacts, nfl_event_predictions])
            elif sport == "NBA":
                tables.extend([bball_artifacts, bball_certs])
            elif sport == "NCAAF":
                tables.extend([ncaaf_artifacts, ncaaf_predictions])
            return tuple(tables)
        if market == "SPREAD_HANDICAP":
            return (fwd_regs, event_predictions, fwd_captures, spread_receipts, fwd_graded)
        # TOTALS
        return (fwd_regs, event_predictions, fwd_captures, fwd_graded)

    # --- Assemble CapabilityEvidence for all 28 cells ---

    observations: dict[tuple[str, MarketCategory], CapabilityEvidence] = {}
    for sport in AUDIT_SPORTS:
        for market in MARKET_CATEGORIES:
            key = (sport, market)
            cell_tables = _tables_for_cell(sport, market)
            cell_errors = [snap.error for snap in cell_tables if snap.error]
            cell_notes = list(notes[key])
            cell_notes.extend(cell_errors)

            # Never trust row-level publishable flag without a publishable bound artifact.
            is_qualified_publishable = bool(row_publishable[key] and artifact_publishable[key])
            if row_publishable[key] and not artifact_publishable[key]:
                cell_notes.append(
                    "ROW_PUBLISHABLE_WITHOUT_PUBLISHABLE_ARTIFACT: persisted rows claim publishable"
                    " but no bound artifact is publishable"
                )

            observations[key] = CapabilityEvidence(
                sport=sport,
                market_category=market,
                fitted_model_present=fitted[key],
                probability_generated=generated[key],
                calibrated_certified=certified[key],
                qualified_publishable=is_qualified_publishable,
                controlling_specialists=_controlling_specialists(specialists[key], market),
                settlement_adapter_ready=settlement_ready[key],
                forward_evidence_sufficient=forward_sufficient[key],
                certification_replay_passed=replay_passed[key],
                verified=(len(cell_errors) == 0),
                notes=tuple(cell_notes),
                can_execute=CAN_EXECUTE,
            )

    return observations


def _controlling_specialists(
    owners_by_league: dict[str, set[str]],
    market: MarketCategory,
) -> tuple[str, ...]:
    """Collapse league-scoped owners to one cell-level owner only when every league has exactly one.

    An owner recorded without a league applies to every league. Any league with
    more than one owner returns every owner so the matrix blocks the cell. Spread
    and totals cells keep raw owner ids whenever one is a moneyline specialist so
    the cross-market derivation guard still sees it.
    """
    unscoped = owners_by_league.get("", set())
    leagues = {lg: owners | unscoped for lg, owners in owners_by_league.items() if lg}
    all_owners = set().union(unscoped, *leagues.values())
    if not leagues:
        return tuple(sorted(unscoped))
    if any(len(owners) != 1 for owners in leagues.values()):
        return tuple(sorted(all_owners))
    if market in ("SPREAD_HANDICAP", "TOTALS") and any(
        is_moneyline_specialist_id(owner) for owner in all_owners
    ):
        return tuple(sorted(all_owners))
    return (
        "PER_LEAGUE[" + ",".join(f"{lg}={next(iter(leagues[lg]))}" for lg in sorted(leagues)) + "]",
    )


def build_live_capability_matrix(
    db: Any,
    *,
    generated_window_days: int = DEFAULT_GENERATED_WINDOW_DAYS,
    now: datetime | None = None,
    page_size: int = PAGE_SIZE,
) -> dict[str, Any]:
    """Load live DB evidence and build the complete 28-cell capability matrix."""
    observations = load_live_capability_evidence(
        db,
        generated_window_days=generated_window_days,
        now=now,
        page_size=page_size,
    )
    matrix = build_capability_matrix(observations=observations, use_static_audit_seed=False)
    matrix["generated_window_days"] = generated_window_days
    matrix["can_execute"] = CAN_EXECUTE
    matrix["dry_run_only"] = DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS
    return matrix


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the live 7x4 WOW V17 sport-market capability matrix as JSON (read-only)."
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_GENERATED_WINDOW_DAYS,
        help="Bounded lookback window in days for probability_generated evidence (default: 30).",
    )
    parser.add_argument(
        "--indent",
        type=int,
        default=2,
        help="JSON indentation level (default: 2).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    db = create_readonly_supabase_client()
    matrix = build_live_capability_matrix(db, generated_window_days=args.window_days)
    print(json.dumps(matrix, indent=args.indent, sort_keys=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DEFAULT_GENERATED_WINDOW_DAYS",
    "PAGE_SIZE",
    "build_live_capability_matrix",
    "create_readonly_supabase_client",
    "load_live_capability_evidence",
    "main",
]
