"""Compact V17 Daily response projection and paged full-evidence retrieval.

A Daily run scores many rows, and each scored row carries the full governed
package: prediction, evidence ledger, acquisition packet, model artifact
metadata, numerical-engine output, objective lanes, and backend traversal.
Embedding every one of those in a single Daily response makes a normal client
flow fail with ``ResponseTooLargeError`` well before the requested row count is
reached, so the bounded run cannot complete at all.

The repair separates transport from evidence. Daily returns only compact
run/row terminal fields. The complete per-row evidence is persisted once during
the run and then read back through a paged retrieval route, so no evidence is
discarded — only relocated off the single monolithic response.

Compact mode also projects run-level reconciliation structures. Acquisition
receipts, cross-sport routed rows, and identity/audit lists can scale with the
discovered slate even when only a small number of rows is scored; those
collections are summarized/bounded in the Action response while their scalar
counts and reconciliation results remain visible. FULL mode is unchanged.

For team/event rows, compact transport also preserves the small numeric sporting-
probability package needed to distinguish a valid modeled hold from an unscored
blocker. Official publication and leaderboard eligibility remain separate fields.

This module never scores, never mutates a terminal, and never authorizes
execution.
"""
from __future__ import annotations

import json
from math import isfinite
from datetime import datetime, timezone
from typing import Any, Mapping

CAN_EXECUTE = False

DAILY_ROW_DETAIL_TABLE = "wow_v17_daily_run_row_detail"
DAILY_ACQUISITION_DETAIL_TABLE = "wow_v17_daily_run_acquisition_detail"
# Only a configured query that the provider answered counts toward a complete board.
ACQUISITION_COMPLETE_FINAL_STATES = frozenset({"EVENTS_RETURNED", "NO_EVENTS_RETURNED"})
MAX_ACQUISITION_FAMILY_SUMMARY = 32

DETAIL_PERSISTENCE_UNAVAILABLE = "DAILY_ROW_DETAIL_PERSISTENCE_UNAVAILABLE"
DETAIL_RETRIEVAL_UNAVAILABLE = "DAILY_ROW_DETAIL_RETRIEVAL_UNAVAILABLE"
ACQUISITION_DETAIL_PERSISTENCE_UNAVAILABLE = "CROSS_SPORT_ACQUISITION_DETAIL_PERSISTENCE_UNAVAILABLE"
ACQUISITION_DETAIL_RETRIEVAL_UNAVAILABLE = "CROSS_SPORT_ACQUISITION_DETAIL_RETRIEVAL_UNAVAILABLE"

# Compact-mode budgets. Complete row evidence remains in persisted detail and
# FULL mode remains available for internal audit; trimming applies to the normal
# Action transport only. Preserve ordinary/small reconciliation diagnostics in
# full and only truncate lists that have grown to slate scale.
MAX_COMPACT_BLOCKERS = 4
MAX_COMPACT_BLOCKER_CHARS = 100
MAX_COMPACT_IDENTITY_ITEMS = 50
MAX_COMPACT_AUDIT_ITEMS = 4
MAX_COMPACT_NBA_ROUTES = 7
MAX_COMPACT_NBA_SLATES = 2
_COMPACT_NBA_ROUTE_COUNT_FIELDS = ("attempted", "persisted", "readback_verified")
_COMPACT_NBA_READBACK_FIELDS = (
    "status",
    "scope",
    "expected_rows",
    "verified_rows",
    "duplicate_receipt_count",
    "missing_count",
    "routes_expected",
    "routes_persisted",
    "routes_readback_verified",
    "all_seven_routes_persisted",
    "balanced",
)

DETAIL_PAGE_DEFAULT_LIMIT = 5
DETAIL_PAGE_MAX_LIMIT = 25
ACQUISITION_DETAIL_PAGE_DEFAULT_LIMIT = 25
ACQUISITION_DETAIL_PAGE_MAX_LIMIT = 100

_ACQUISITION_PATH_IDS = frozenset({
    "ESPN_SCOREBOARD",
    "ODDS_PROXY",
    "RUNDOWN",
    "GOVERNED_FALLBACK_UNION",
})
_ACQUISITION_PATH_STATES = frozenset({
    "SUCCEEDED_EMPTY",
    "SUCCEEDED_WITH_ROWS",
    "FAILED_TYPED",
    "NOT_ATTEMPTED",
    "NOT_APPLICABLE",
    "CIRCUIT_OPEN_FROM_PRIOR_TYPED_FAILURE",
})
_ODDS_CONTENT_TYPE_CLASSES = frozenset({
    "JSON",
    "TEXT_HTML",
    "TEXT_PLAIN",
    "OTHER",
    "EMPTY",
})
_ODDS_PROVIDER_ALIASES = frozenset({
    "ODDS_API_PAID_KEY",
    "ODDS_API_KEY_100K",
    "ODDS_API_FREE_KEY",
    "ODDS_API_KEY",
})
_ORDERED_ACQUISITION_PATH_IDS = (
    "ESPN_SCOREBOARD",
    "ODDS_PROXY",
    "RUNDOWN",
)
_ACQUISITION_ATTEMPT_FIELDS = frozenset({
    "ordinal",
    "path_id",
    "path_state",
    "blocker_code",
    "originating_blocker_code",
    "upstream_status",
    "content_type_class",
    "credential_alias",
})

_COMPACT_DIRECTION_FIELDS = (
    "terminal_label",
    "verdict_class",
    "pick_rejected",
    "model_evaluated",
    "model_qualified",
    "confidence_tier",
    "value_qualification_status",
)

_COMPACT_PREDICTION_FIELDS = (
    "prediction_id",
    "calibrated_probability",
    "calibrated_probability_lower_bound",
    "calibrated_probability_upper_bound",
    "calibration_status",
)

_COMPACT_MONEYLINE_FIELDS = (
    "terminal_label",
    "code",
    "sporting_probability_completed",
    "sporting_probability_status",
    "probability_fields_withheld",
    "model_probability_available",
    "probability_visibility_status",
    "official_leaderboard_eligible",
    "raw_model_probability",
    "raw_home_probability",
    "raw_away_probability",
    "independent_probability",
    "independent_home_probability",
    "independent_away_probability",
    "unconditional_probability",
    "calibrated_probability",
    "calibrated_lower_bound",
    "calibrated_upper_bound",
    "selected_calibrated_probability",
    "selected_calibrated_lower_bound",
    "selected_calibrated_upper_bound",
    "calibrated_selection_probability",
    "calibrated_selection_lower_bound",
    "calibrated_selection_upper_bound",
    "calibrated_home_probability",
    "calibrated_home_lower_bound",
    "calibrated_home_upper_bound",
    "calibrated_away_probability",
    "calibrated_away_lower_bound",
    "calibrated_away_upper_bound",
    "model_timestamp",
    "model_version",
    "llp_probability_audit_result",
    "event_mutex_status",
)

_MONEYLINE_PROBABILITY_FIELDS = (
    "raw_model_probability",
    "raw_home_probability",
    "raw_away_probability",
    "independent_probability",
    "independent_home_probability",
    "independent_away_probability",
    "unconditional_probability",
    "calibrated_probability",
    "calibrated_lower_bound",
    "selected_calibrated_probability",
    "selected_calibrated_lower_bound",
    "calibrated_home_probability",
    "calibrated_home_lower_bound",
    "calibrated_away_probability",
    "calibrated_away_lower_bound",
)

_COMPACT_ACQUISITION_FIELDS = (
    "status",
    "attempted",
    "hydrated",
    "persisted",
    "held",
    "snapshot_write_succeeded",
    "snapshot_write_failed",
    "explicit_prewrite_exclusions",
    "candidate_source",
    "line_source",
    "stopped_early",
    "stop_reason",
)

_FATAL_MONEYLINE_MODEL_STATUSES = {
    "MODEL_UNAVAILABLE",
    "MODEL_SCORER_FAILED",
    "MODEL_OUTPUT_INVALID",
    "MODEL_INPUTS_INSUFFICIENT",
    "MODEL_ROUTE_UNSUPPORTED",
    "RUN_INVALID_ACQUISITION_INCOMPLETE",
}

_COMPACT_PROP_SPORT_PARITY_FIELDS = (
    "declared_lane_count",
    "certified_production_lane_count",
    "supported_hold_lane_count",
    "candidate_lane_count",
    "build_required_lane_count",
    "automatic_row_hydration_supported",
    "automatic_row_hydration_provider",
    "daily_autonomous_discovery_supported",
    "daily_autonomous_discovery_provider",
    "can_execute",
)

_PRESERVED_COMPACT_BLOCKER_PREFIXES = (
    DETAIL_PERSISTENCE_UNAVAILABLE,
    "DAILY_ROW_DETAIL_PERSISTED_SET_MISMATCH",
    ACQUISITION_DETAIL_PERSISTENCE_UNAVAILABLE,
    ACQUISITION_DETAIL_RETRIEVAL_UNAVAILABLE,
)


def _compact_blocker(value: Any) -> str:
    text = str(value)
    if len(text) <= MAX_COMPACT_BLOCKER_CHARS:
        return text
    return text[:MAX_COMPACT_BLOCKER_CHARS]


def _compact_blockers(
    values: Any, *, preserve_prefixes: tuple[str, ...] = (),
) -> tuple[list[str], int]:
    if not isinstance(values, (list, tuple)):
        return [], 0
    kept = [_compact_blocker(value) for value in values[:MAX_COMPACT_BLOCKERS]]
    if preserve_prefixes and len(values) > MAX_COMPACT_BLOCKERS:
        replace_index = len(kept) - 1
        for value in values[MAX_COMPACT_BLOCKERS:]:
            text = _compact_blocker(value)
            if replace_index < 0:
                break
            if not text.startswith(preserve_prefixes) or text in kept:
                continue
            kept[replace_index] = text
            replace_index -= 1
    return kept, max(len(values) - len(kept), 0)


def _compact_list(values: Any, *, limit: int = MAX_COMPACT_AUDIT_ITEMS) -> tuple[list[Any], int, int]:
    if not isinstance(values, (list, tuple)):
        return [], 0, 0
    kept = list(values[:limit])
    total = len(values)
    return kept, total, max(total - len(kept), 0)


def _qualification(payload: dict[str, Any]) -> dict[str, Any]:
    qualification = payload.get("probability_qualification")
    return qualification if isinstance(qualification, dict) else {}


def _pick(source: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: source[field] for field in fields if field in source}


def _finite_probability(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return False
    return isfinite(parsed) and 0.0 <= parsed <= 1.0


def _moneyline_model_probability_available(result: dict[str, Any]) -> bool:
    if result.get("model_probability_available") is True:
        return True
    status = str(result.get("code") or result.get("terminal_status") or "").upper()
    if status in _FATAL_MONEYLINE_MODEL_STATUSES:
        return False
    if result.get("probability_fields_withheld") is True:
        return False
    return any(_finite_probability(result.get(field)) for field in _MONEYLINE_PROBABILITY_FIELDS)


def _compact_nba_readback(readback: dict[str, Any]) -> dict[str, Any]:
    """Keep bounded canonical readback proof while capping any ID array."""
    compact = _pick(readback, _COMPACT_NBA_READBACK_FIELDS)
    missing = readback.get("missing_snapshot_ids")
    if isinstance(missing, (list, tuple)):
        kept = [str(item) for item in missing[:MAX_COMPACT_IDENTITY_ITEMS]]
        compact["missing_snapshot_ids"] = kept
        compact["missing_snapshot_ids_count"] = len(missing)
        truncated = max(len(missing) - len(kept), 0)
        if truncated:
            compact["missing_snapshot_ids_truncated"] = truncated
    else:
        compact["missing_snapshot_ids"] = []
        compact["missing_snapshot_ids_count"] = 0
    compact["can_execute"] = False
    return compact


def _compact_nba_count_map(
    count_map: dict[str, Any], limit: int,
) -> dict[str, dict[str, int]]:
    compact: dict[str, dict[str, int]] = {}
    for key, counts in list(count_map.items())[:limit]:
        if not isinstance(counts, dict):
            continue
        entry: dict[str, int] = {}
        for field in _COMPACT_NBA_ROUTE_COUNT_FIELDS:
            value = counts.get(field)
            if type(value) is int and value >= 0:
                entry[field] = value
        if entry:
            compact[str(key)] = entry
    return compact


def _compact_nba_route_counts(
    route_counts: dict[str, Any],
) -> dict[str, dict[str, int]]:
    """Keep at most seven bounded per-route NBA counts."""
    return _compact_nba_count_map(route_counts, MAX_COMPACT_NBA_ROUTES)


def compact_acquisition(acquisition: dict[str, Any]) -> dict[str, Any]:
    """Summarize an acquisition packet without inlining per-candidate receipts."""
    compact = _pick(acquisition, _COMPACT_ACQUISITION_FIELDS)
    readback = acquisition.get("canonical_readback")
    if isinstance(readback, dict):
        compact["canonical_readback"] = _compact_nba_readback(readback)
    route_counts = acquisition.get("route_counts")
    if isinstance(route_counts, dict):
        compact["route_counts"] = _compact_nba_route_counts(route_counts)
    slate_dates = acquisition.get("slate_dates")
    if isinstance(slate_dates, (list, tuple)):
        compact["slate_dates"] = [
            str(slate_date) for slate_date in slate_dates[:MAX_COMPACT_NBA_SLATES]
        ]
    slate_counts = acquisition.get("slate_counts")
    if isinstance(slate_counts, dict):
        compact["slate_counts"] = _compact_nba_count_map(
            slate_counts, MAX_COMPACT_NBA_SLATES
        )
    receipts = acquisition.get("receipts")
    compact["receipts_count"] = len(receipts) if isinstance(receipts, list) else 0
    compact["receipts_inlined"] = False
    blockers, truncated = _compact_blockers(acquisition.get("blockers"))
    compact["blockers"] = blockers
    if truncated:
        compact["blockers_truncated"] = truncated
    compact["can_execute"] = False
    return compact


def compact_handoff_reconciliation(handoff: dict[str, Any]) -> dict[str, Any]:
    """Preserve reconciliation math while bounding only slate-sized ID arrays."""
    compact = dict(handoff)
    values = handoff.get("missing_persisted_snapshot_ids")
    if isinstance(values, list):
        compact["missing_persisted_snapshot_ids"] = values[:MAX_COMPACT_IDENTITY_ITEMS]
        compact["missing_persisted_snapshot_ids_count"] = len(values)
        truncated = max(len(values) - MAX_COMPACT_IDENTITY_ITEMS, 0)
        if truncated:
            compact["missing_persisted_snapshot_ids_truncated"] = truncated
    compact["can_execute"] = False
    return compact


def _compact_lane_acquisition(acquisition: dict[str, Any]) -> dict[str, Any]:
    """Lane rollup keeps bounded counts; full NBA proof stays at run level."""
    compact = _pick(acquisition, _COMPACT_ACQUISITION_FIELDS)
    receipts = acquisition.get("receipts")
    compact["receipts_count"] = len(receipts) if isinstance(receipts, list) else 0
    compact["receipts_inlined"] = False
    blockers, truncated = _compact_blockers(acquisition.get("blockers"))
    compact["blockers"] = blockers
    if truncated:
        compact["blockers_truncated"] = truncated
    compact["can_execute"] = False
    return compact


def compact_prop_sport_parity(parity: dict[str, Any]) -> dict[str, Any]:
    """Drop repeated static capability boilerplate from compact transport."""
    compact = dict(parity)
    sports = parity.get("sports")
    if isinstance(sports, dict):
        compact["sports"] = {
            str(sport): _pick(row, _COMPACT_PROP_SPORT_PARITY_FIELDS)
            for sport, row in sports.items()
            if isinstance(row, dict)
        }
    compact["can_execute"] = False
    return compact


def compact_lane_reconciliation(lanes: dict[str, Any]) -> dict[str, Any]:
    """Project lane reconciliation without changing counts or terminal meaning."""
    compacted: dict[str, Any] = {}
    for lane_name, payload in lanes.items():
        if not isinstance(payload, dict):
            compacted[lane_name] = payload
            continue
        lane = dict(payload)
        if lane_name == "PROPS":
            acquisition = payload.get("acquisition")
            if isinstance(acquisition, dict):
                lane["acquisition"] = _compact_lane_acquisition(acquisition)
            handoff = payload.get("handoff_reconciliation")
            if isinstance(handoff, dict):
                lane["handoff_reconciliation"] = compact_handoff_reconciliation(handoff)
        compacted[lane_name] = lane
    return compacted


def _compact_discovery_inventory(discovery: dict[str, Any]) -> dict[str, Any]:
    """Bound discovery diagnostics while preserving slate/accounting metadata."""
    compact = dict(discovery)
    for field in ("sports_queried", "sports_with_events", "source_blockers", "acquisition_audit"):
        values = discovery.get(field)
        if not isinstance(values, (list, tuple)):
            continue
        kept, total, truncated = _compact_list(values)
        compact[field] = kept
        compact[f"{field}_count"] = total
        if truncated:
            compact[f"{field}_truncated"] = truncated
    compact["can_execute"] = False
    return compact


def _compact_cross_sport_reconciliation(reconciliation: dict[str, Any]) -> dict[str, Any]:
    compact = dict(reconciliation)
    for field in ("acquisition_audit", "families_without_configured_feed"):
        values = reconciliation.get(field)
        if not isinstance(values, (list, tuple)):
            continue
        kept, total, truncated = _compact_list(values)
        compact[field] = kept
        compact[f"{field}_count"] = total
        if truncated:
            compact[f"{field}_truncated"] = truncated
    source_blockers = reconciliation.get("source_blockers")
    if isinstance(source_blockers, (list, tuple)):
        kept, total, truncated = _compact_list(source_blockers)
        compact["source_blockers"] = kept
        compact["source_blockers_count"] = total
        if truncated:
            compact["source_blockers_truncated"] = truncated
    compact["can_execute"] = False
    return compact


def compact_cross_sport_discovery_audit(audit: dict[str, Any]) -> dict[str, Any]:
    """Remove slate-sized routed rows from the normal Daily Action response."""
    compact: dict[str, Any] = {"can_execute": False}
    discovery = audit.get("discovery")
    if isinstance(discovery, dict):
        compact["discovery"] = _compact_discovery_inventory(discovery)

    rows = audit.get("rows")
    compact["rows_count"] = len(rows) if isinstance(rows, list) else 0
    compact["rows_inlined"] = False

    reconciliation = audit.get("reconciliation")
    if isinstance(reconciliation, dict):
        compact["reconciliation"] = _compact_cross_sport_reconciliation(reconciliation)

    model_coverage = audit.get("model_coverage")
    if isinstance(model_coverage, dict):
        compact["model_coverage"] = dict(model_coverage)
    resilience = audit.get("cross_sport_resilience")
    if isinstance(resilience, dict):
        compact["cross_sport_resilience"] = dict(resilience)
    if audit.get("BOARD_COVERAGE_STATUS") is not None:
        compact["BOARD_COVERAGE_STATUS"] = audit.get("BOARD_COVERAGE_STATUS")

    counters = audit.get("market_evidence_counters")
    if isinstance(counters, dict):
        compact["market_evidence_counters"] = dict(counters)
    persistence = audit.get("acquisition_detail_persistence")
    if isinstance(persistence, dict):
        compact["acquisition_detail_persistence"] = dict(persistence)
    reference = audit.get("acquisition_detail_ref")
    if isinstance(reference, dict):
        compact["acquisition_detail_ref"] = dict(reference)
    family_summary = audit.get("acquisition_family_summary")
    if isinstance(family_summary, list):
        compact["acquisition_family_summary"] = [
            dict(row) for row in family_summary[:MAX_ACQUISITION_FAMILY_SUMMARY] if isinstance(row, dict)
        ]
    return compact


def compact_direction(outcome: dict[str, Any]) -> dict[str, Any]:
    """Project one scored direction down to its terminal/probability summary."""
    payload = outcome.get("payload") if isinstance(outcome.get("payload"), dict) else {}
    qualification = _qualification(payload)
    prediction = payload.get("prediction") if isinstance(payload.get("prediction"), dict) else {}

    compact: dict[str, Any] = {
        "direction": outcome.get("direction"),
        "stage_status": outcome.get("status"),
    }
    compact.update(_pick(payload, _COMPACT_DIRECTION_FIELDS))
    for field in _COMPACT_DIRECTION_FIELDS:
        if field not in compact and field in qualification:
            compact[field] = qualification[field]
    compact.update(_pick(prediction, _COMPACT_PREDICTION_FIELDS))

    if "code" in payload:
        compact["code"] = payload["code"]
    if "error_type" in payload:
        compact["error_type"] = payload["error_type"]

    rank_eligible = (
        payload.get("rank_eligible") is True
        or payload.get("probability_rank_eligible") is True
        or qualification.get("rank_eligible") is True
        or qualification.get("probability_rank_eligible") is True
    )
    compact["probability_publishable"] = payload.get("probability_publishable") is True
    compact["probability_rank_eligible"] = bool(rank_eligible)

    blockers = payload.get("blockers")
    if blockers is None:
        blockers = qualification.get("blockers")
    kept, truncated = _compact_blockers(blockers)
    if kept:
        compact["blockers"] = kept
    if truncated:
        compact["blockers_truncated"] = truncated

    compact["can_execute"] = False
    return compact


def compact_moneyline_result(result: dict[str, Any]) -> dict[str, Any]:
    """Project a team/event result without hiding valid held probabilities."""
    compact = _pick(result, _COMPACT_MONEYLINE_FIELDS)
    guard = result.get("official_publication_guard")
    if isinstance(guard, dict):
        kept, truncated = _compact_blockers(guard.get("blockers"))
        compact["official_publication_guard"] = {
            "status": guard.get("status"),
            "official_publication_allowed": guard.get("official_publication_allowed"),
            **({"blockers": kept} if kept else {}),
            **({"blockers_truncated": truncated} if truncated else {}),
        }
    prepublication = result.get("prepublication_claim")
    if isinstance(prepublication, dict):
        compact["prepublication_claim"] = prepublication

    publishable = result.get("probability_publishable") is True
    rank_eligible = result.get("rank_eligible") is True
    model_available = _moneyline_model_probability_available(result)
    official = bool(publishable and rank_eligible)

    compact["probability_publishable"] = publishable
    compact["rank_eligible"] = rank_eligible
    compact["model_probability_available"] = model_available
    compact["official_leaderboard_eligible"] = official
    # Always derive visibility from final eligibility. A stale
    # OFFICIAL_QUALIFIED label surviving rank-ceiling demotion must not win.
    compact["probability_visibility_status"] = (
        "OFFICIAL_QUALIFIED" if official else "MODELED_HELD" if model_available else "BLOCKED_UNSCORED"
    )
    compact["can_execute"] = False
    return compact


def compact_row(row: dict[str, Any], *, run_id: str, row_index: int, detail_available: bool) -> dict[str, Any]:
    """Project one terminal Daily row into the compact transport contract."""
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    compact: dict[str, Any] = {
        "lane": row.get("lane"),
        "identity": row.get("identity"),
        "terminal": True,
        "row_status": row.get("row_status"),
        "probability_publishable": row.get("probability_publishable") is True,
        "any_direction_publishable": row.get("any_direction_publishable") is True,
        "row_publication_scope": row.get("row_publication_scope") or (
            "ROW" if row.get("probability_publishable") is True else "NONE"
        ),
        "can_execute": False,
    }
    if row.get("lane") == "PROPS":
        sporting = (
            row.get("sporting_probability_publishable") is True
            or result.get("sporting_probability_publishable") is True
            or row.get("probability_publishable") is True
        )
        official = (
            row.get("official_publication_allowed") is True
            and result.get("official_publication_allowed") is True
        )
        compact["sporting_probability_publishable"] = sporting
        compact["official_publication_allowed"] = official
        compact["probability_visibility_status"] = (
            "OFFICIAL_QUALIFIED" if official else "MODELED_HELD" if sporting else "BLOCKED_UNSCORED"
        )
    directional_publication = row.get("directional_publication")
    if isinstance(directional_publication, dict):
        compact["directional_publication"] = directional_publication

    reduction = row.get("terminal_reduction")
    if isinstance(reduction, dict):
        compact["terminal_reduction"] = reduction

    if row.get("lane") == "PROPS":
        outcomes = result.get("outcomes")
        compact["directions"] = [
            compact_direction(outcome) for outcome in outcomes if isinstance(outcome, dict)
        ] if isinstance(outcomes, list) else []
        directional = compact.get("directional_publication")
        if isinstance(directional, dict):
            for direction in compact["directions"]:
                entry = directional.get(str(direction.get("direction") or "").upper())
                if not isinstance(entry, dict):
                    continue
                direction["probability_publishable"] = (
                    entry.get("probability_publishable") is True
                )
                direction["probability_rank_eligible"] = (
                    entry.get("rank_eligible") is True
                )
                direction["rank_eligible"] = entry.get("rank_eligible") is True
                direction["model_qualified"] = entry.get("model_qualified") is True
        # Compact is the default transport. Preserve the independent quote
        # qualification ceiling even when the full scorer detail is paged.
        # Sporting probability publication is a separate model decision.
        receipt = row.get("market_offer_verification")
        if isinstance(receipt, dict):
            compact["market_offer_verification"] = {
                "status": str(receipt.get("status") or "MARKET_OFFER_NOT_ATTESTED"),
                "line_provenance": str(receipt.get("line_provenance") or "UNVERIFIED_SOURCE_LINE"),
                "exact_offer_verified": receipt.get("exact_offer_verified") is True,
                "can_execute": False,
            }
            compact["market_card_eligible"] = bool(
                row.get("market_card_eligible") is True
                and receipt.get("exact_offer_verified") is True
            )
            compact["market_value_edge_eligible"] = bool(
                receipt.get("market_value_edge_eligible") is True
                and receipt.get("exact_offer_verified") is True
            )
    else:
        summary = compact_moneyline_result(result)
        compact["result_summary"] = summary
        compact["model_probability_available"] = summary["model_probability_available"]
        compact["probability_visibility_status"] = summary["probability_visibility_status"]
        compact["official_leaderboard_eligible"] = summary["official_leaderboard_eligible"]
        promotion = row.get("full_model_card_promotion")
        if isinstance(promotion, dict):
            compact["full_model_card_promotion"] = promotion
        compact["market_card_eligible"] = bool(
            row.get("market_card_eligible") is True
            and isinstance(promotion, dict)
            and promotion.get("promoted") is True
        )

    compact["detail_ref"] = {
        "run_id": run_id,
        "row_index": row_index,
        "detail_available": bool(detail_available),
        "retrieval_operation_id": "readWowV17DailySnapshotRowDetail",
    }
    return compact


def compact_response(response: dict[str, Any], *, detail_available: bool) -> dict[str, Any]:
    """Return the Daily response with compact row and run-level packages."""
    run_id = str(response.get("run_id") or "")
    rows = response.get("rows") if isinstance(response.get("rows"), list) else []
    compacted = dict(response)
    compacted["rows"] = [
        compact_row(row, run_id=run_id, row_index=index, detail_available=detail_available)
        for index, row in enumerate(rows)
    ]

    lanes = response.get("lane_reconciliation")
    if isinstance(lanes, dict):
        compacted["lane_reconciliation"] = compact_lane_reconciliation(lanes)

    acquisition = response.get("prop_acquisition")
    if isinstance(acquisition, dict):
        compacted["prop_acquisition"] = compact_acquisition(acquisition)

    nba_acquisition = response.get("nba_forward_acquisition")
    if isinstance(nba_acquisition, dict):
        compacted["nba_forward_acquisition"] = compact_acquisition(nba_acquisition)

    cross_sport = response.get("cross_sport_discovery_audit")
    if isinstance(cross_sport, dict):
        compacted["cross_sport_discovery_audit"] = compact_cross_sport_discovery_audit(cross_sport)

    parity = response.get("prop_sport_parity")
    if isinstance(parity, dict):
        compacted["prop_sport_parity"] = compact_prop_sport_parity(parity)

    if "blockers" in compacted:
        blockers, truncated = _compact_blockers(
            compacted.get("blockers"),
            preserve_prefixes=_PRESERVED_COMPACT_BLOCKER_PREFIXES,
        )
        compacted["blockers"] = blockers
        if truncated:
            compacted["blockers_truncated"] = truncated

    compacted["response_mode"] = "COMPACT"
    compacted["row_detail_retrieval"] = {
        "mode": "PAGED",
        "detail_available": bool(detail_available),
        "operation_id": "readWowV17DailySnapshotRowDetail",
        "path": "/v17/daily-snapshot-run/{run_id}/rows",
        "default_limit": DETAIL_PAGE_DEFAULT_LIMIT,
        "max_limit": DETAIL_PAGE_MAX_LIMIT,
        "rows_available": len(rows),
        "can_execute": False,
    }
    compacted["can_execute"] = False
    return compacted


def persist_row_detail(
    db: Any, *, run_id: str, rows: list[dict[str, Any]],
    request_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist full per-row evidence once so compact transport loses nothing.

    Fails closed and explicitly: a persistence failure is reported as a typed
    blocker with ``detail_available=false`` rather than being swallowed.
    """
    if not rows:
        return {"status": "NO_ROWS", "detail_available": False, "rows_persisted": 0, "blockers": [], "can_execute": False}

    captured_at = datetime.now(timezone.utc).isoformat()
    payload = [
        {
            "run_id": run_id,
            "row_index": index,
            "lane": row.get("lane"),
            "row_status": row.get("row_status"),
            "identity": row.get("identity") or {},
            "detail": ({**row, "daily_request_context": dict(request_context)}
                       if request_context is not None else row),
            "captured_at": captured_at,
            "can_execute": False,
        }
        for index, row in enumerate(rows)
    ]
    try:
        db.table(DAILY_ROW_DETAIL_TABLE).upsert(
            payload, on_conflict="run_id,row_index"
        ).execute()
        # A successful HTTP upsert is not proof that every terminal row was
        # durably written. Read back the exact run's indices, in bounded pages.
        stored_indices: list[int] = []
        page_size = 250
        for offset in range(0, len(payload), page_size):
            end = min(offset + page_size, len(payload)) - 1
            query = (
                db.table(DAILY_ROW_DETAIL_TABLE)
                .select("row_index")
                .eq("run_id", run_id)
                .order("row_index")
            )
            ranged = getattr(query, "range", None)
            stored = (
                ranged(offset, end).execute().data
                if callable(ranged)
                else (query.limit(end + 1).execute().data or [])[offset:end + 1]
            ) or []
            stored_indices.extend(
                row["row_index"]
                for row in stored
                if isinstance(row, dict) and type(row.get("row_index")) is int
            )
    except Exception as exc:
        return {
            "status": "PERSISTENCE_UNAVAILABLE",
            "detail_available": False,
            "rows_persisted": 0,
            "blockers": [f"{DETAIL_PERSISTENCE_UNAVAILABLE}:{type(exc).__name__}"],
            "can_execute": False,
        }
    expected_indices = set(range(len(payload)))
    actual_indices = set(stored_indices)
    if len(stored_indices) != len(payload) or actual_indices != expected_indices:
        return {
            "status": "PERSISTENCE_RECONCILIATION_FAILED",
            "detail_available": False,
            "rows_persisted": len(actual_indices & expected_indices),
            "rows_expected": len(payload),
            "blockers": ["DAILY_ROW_DETAIL_PERSISTED_SET_MISMATCH"],
            "can_execute": False,
        }
    return {
        "status": "PERSISTED",
        "detail_available": True,
        "rows_persisted": len(payload),
        "blockers": [],
        "can_execute": False,
    }


def read_row_detail_page(db: Any, *, run_id: str, offset: int = 0, limit: int = DETAIL_PAGE_DEFAULT_LIMIT) -> dict[str, Any]:
    """Read one bounded page of persisted full row evidence for a Daily run."""
    bounded_limit = max(1, min(int(limit), DETAIL_PAGE_MAX_LIMIT))
    bounded_offset = max(0, int(offset))
    try:
        query = (
            db.table(DAILY_ROW_DETAIL_TABLE)
            .select("run_id,row_index,lane,row_status,identity,detail,captured_at")
            .eq("run_id", run_id)
            .order("row_index")
        )
        ranged = getattr(query, "range", None)
        if callable(ranged):
            rows = ranged(bounded_offset, bounded_offset + bounded_limit - 1).execute().data or []
        else:
            rows = (query.limit(bounded_offset + bounded_limit).execute().data or [])[bounded_offset:bounded_offset + bounded_limit]
    except Exception as exc:
        return {
            "run_id": run_id,
            "terminal": True,
            "status": "DETAIL_UNAVAILABLE",
            "rows": [],
            "offset": bounded_offset,
            "limit": bounded_limit,
            "returned": 0,
            "blockers": [f"{DETAIL_RETRIEVAL_UNAVAILABLE}:{type(exc).__name__}"],
            "can_execute": False,
        }

    page = [dict(row) for row in rows]
    return {
        "run_id": run_id,
        "terminal": True,
        "status": "OK" if page else "NO_ROWS_FOR_PAGE",
        "rows": page,
        "offset": bounded_offset,
        "limit": bounded_limit,
        "returned": len(page),
        "next_offset": bounded_offset + len(page) if len(page) == bounded_limit else None,
        "blockers": [],
        "can_execute": False,
    }


def _bounded_text(value: Any, *, maximum: int = 128) -> str | None:
    """Bound persisted acquisition metadata without accepting arbitrary payloads."""
    if value is None:
        return None
    text = str(value).strip()
    return text[:maximum] if text else None


def _bounded_code(value: Any) -> str | None:
    """Persist a typed code, never an exception/provider message."""
    text = _bounded_text(value, maximum=128)
    if not text:
        return None
    token = text.split(":", 1)[0].strip().upper()
    sanitized = "".join(char if char.isalnum() or char in {"_", "-", "."} else "_" for char in token)
    return sanitized[:96] or None


def summarize_acquisition_by_family(details: Any) -> list[dict[str, Any]]:
    """Bounded per-sport acquisition receipt for the normal Daily response.

    Incident #823: per-target detail was persisted but the response only carried
    a reference, so the Oct 14 user-path scan could not say which sport failed
    or why. One small row per family: targets, events, final-state counts and
    the first typed failure (code, path, upstream status). Codes are sanitized
    with the same rules as persistence; no prices, probabilities or payloads.
    """
    if not isinstance(details, (list, tuple)):
        return []
    families: dict[str, dict[str, Any]] = {}
    for detail in details:
        if not isinstance(detail, Mapping):
            continue
        family = (_bounded_text(detail.get("family"), maximum=32) or "UNKNOWN").upper()
        if family not in families and len(families) >= MAX_ACQUISITION_FAMILY_SUMMARY:
            continue
        summary = families.setdefault(family, {
            "family": family,
            "targets": 0,
            "targets_complete": 0,
            "targets_incomplete": 0,
            "events_returned": 0,
            "final_states": {},
            "first_failure": None,
            "can_execute": False,
        })
        state = _bounded_code(detail.get("final_state")) or "UNKNOWN"
        summary["targets"] += 1
        try:
            summary["events_returned"] += max(0, int(detail.get("events_returned") or 0))
        except (TypeError, ValueError):
            pass
        states = summary["final_states"]
        if state in states or len(states) < 8:
            states[state] = states.get(state, 0) + 1
        if state in ACQUISITION_COMPLETE_FINAL_STATES:
            summary["targets_complete"] += 1
            continue
        summary["targets_incomplete"] += 1
        if summary["first_failure"] is None:
            status, _ = _optional_upstream_status(detail.get("primary_upstream_status"))
            summary["first_failure"] = {
                "final_state": state,
                "blocker_code": _bounded_code(detail.get("blocker_code")),
                "primary_path_id": _bounded_code(detail.get("primary_path_id")),
                "primary_upstream_status": status,
                "fallback_path_id": _bounded_code(detail.get("fallback_path_id")),
                "fallback_blocker_code": _bounded_code(detail.get("fallback_blocker_code")),
            }
    for summary in families.values():
        summary["status"] = (
            "COMPLETE" if summary["targets_incomplete"] == 0 else
            "PARTIAL" if summary["targets_complete"] else "FAILED"
        )
    return [families[name] for name in sorted(families)]


def _allowlisted_optional(value: Any, allowed: frozenset[str]) -> tuple[str | None, bool]:
    if value is None or value == "":
        return None, True
    token = str(value).strip().upper()
    return (token, True) if token in allowed else (None, False)


def _optional_upstream_status(value: Any) -> tuple[int | None, bool]:
    if value is None:
        return None, True
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return int(value), True
    return None, False


def _validated_acquisition_attempts(value: Any) -> tuple[list[dict[str, Any]] | None, bool]:
    """Validate the closed max-three ordered attempt contract for persistence."""
    if value is None:
        return None, True
    if not isinstance(value, (list, tuple)) or len(value) > 3:
        return None, False
    normalized: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    path_rank = {path: index for index, path in enumerate(_ORDERED_ACQUISITION_PATH_IDS)}
    prior_rank = -1
    for expected_ordinal, raw in enumerate(value, start=1):
        if not isinstance(raw, dict) or set(raw) != _ACQUISITION_ATTEMPT_FIELDS:
            return None, False
        ordinal = raw.get("ordinal")
        path_id = str(raw.get("path_id") or "").strip().upper()
        path_state = str(raw.get("path_state") or "").strip().upper()
        blocker_code = raw.get("blocker_code")
        origin_code = raw.get("originating_blocker_code")
        if ordinal != expected_ordinal or path_id not in path_rank:
            return None, False
        if path_id in seen_paths or path_rank[path_id] <= prior_rank:
            return None, False
        if path_state not in _ACQUISITION_PATH_STATES:
            return None, False
        for code in (blocker_code, origin_code):
            if code is not None and _bounded_code(code) != code:
                return None, False
        if path_state == "CIRCUIT_OPEN_FROM_PRIOR_TYPED_FAILURE":
            if not origin_code:
                return None, False
        elif origin_code is not None:
            return None, False
        upstream_status, upstream_ok = _optional_upstream_status(raw.get("upstream_status"))
        content_type, content_ok = _allowlisted_optional(
            raw.get("content_type_class"), _ODDS_CONTENT_TYPE_CLASSES
        )
        credential_alias, alias_ok = _allowlisted_optional(
            raw.get("credential_alias"), _ODDS_PROVIDER_ALIASES
        )
        if not all((upstream_ok, content_ok, alias_ok)):
            return None, False
        normalized.append({
            "ordinal": expected_ordinal,
            "path_id": path_id,
            "path_state": path_state,
            "blocker_code": blocker_code,
            "originating_blocker_code": origin_code,
            "upstream_status": upstream_status,
            "content_type_class": content_type,
            "credential_alias": credential_alias,
        })
        seen_paths.add(path_id)
        prior_rank = path_rank[path_id]
    return normalized, True


def acquisition_detail_reference(
    *, run_id: str, detail_available: bool, details_count: int
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "detail_available": bool(detail_available),
        "details_count": max(0, int(details_count)),
        "details_inlined": False,
        "retrieval_operation_id": "readWowV17DailySnapshotAcquisitionDetail",
        "path": "/v17/daily-snapshot-run/{run_id}/acquisition-details",
        "default_limit": ACQUISITION_DETAIL_PAGE_DEFAULT_LIMIT,
        "max_limit": ACQUISITION_DETAIL_PAGE_MAX_LIMIT,
        "can_execute": False,
    }


def persist_acquisition_detail(
    db: Any,
    *,
    run_id: str,
    details: list[dict[str, Any]],
    expected_targets: list[dict[str, Any]],
) -> dict[str, Any]:
    """Persist sanitized target outcomes independently of event-row detail.

    Only this explicit allowlist crosses the persistence boundary. Provider raw
    payloads, prices, probabilities, participant identity, and error messages
    are never copied into the acquisition-detail store.
    """
    expected_keys = {
        (str(row.get("family") or "").strip().upper(), str(row.get("target_key") or "").strip())
        for row in expected_targets
        if isinstance(row, dict)
    }
    if not expected_targets or any(not all(identity) for identity in expected_keys):
        return {
            "status": "EXPECTED_TARGETS_INVALID",
            "detail_available": False,
            "details_expected": len(expected_targets),
            "details_persisted": 0,
            "board_completeness": False,
            "blockers": ["CROSS_SPORT_ACQUISITION_EXPECTED_TARGETS_INVALID"],
            "can_execute": False,
        }
    if len(expected_keys) != len(expected_targets):
        return {
            "status": "EXPECTED_TARGETS_INVALID",
            "detail_available": False,
            "details_expected": len(expected_targets),
            "details_persisted": 0,
            "board_completeness": False,
            "blockers": ["CROSS_SPORT_ACQUISITION_EXPECTED_TARGETS_DUPLICATE"],
            "can_execute": False,
        }
    if not details:
        return {
            "status": "NO_DETAILS",
            "detail_available": False,
            "details_expected": 0,
            "details_persisted": 0,
            "board_completeness": False,
            "blockers": ["CROSS_SPORT_ACQUISITION_DETAIL_MISSING"],
            "can_execute": False,
        }

    captured_at = datetime.now(timezone.utc).isoformat()
    payload: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for detail in details:
        family = _bounded_text(detail.get("family"), maximum=32)
        target_key = _bounded_text(detail.get("target_key"), maximum=256)
        if not family or not target_key:
            return {
                "status": "INVALID_DETAIL",
                "detail_available": False,
                "details_expected": len(details),
                "details_persisted": 0,
                "board_completeness": False,
                "blockers": ["CROSS_SPORT_ACQUISITION_DETAIL_IDENTITY_INVALID"],
                "can_execute": False,
            }
        identity = (family.upper(), target_key)
        if identity in seen_keys:
            return {
                "status": "INVALID_DETAIL",
                "detail_available": False,
                "details_expected": len(details),
                "details_persisted": 0,
                "board_completeness": False,
                "blockers": ["CROSS_SPORT_ACQUISITION_DETAIL_DUPLICATE_IDENTITY"],
                "can_execute": False,
            }
        seen_keys.add(identity)
        provider_sport_id = detail.get("provider_sport_id")
        final_state = _bounded_text(detail.get("final_state"), maximum=96)
        provider_status = _bounded_text(detail.get("provider_status"), maximum=96)
        fallback_status = _bounded_text(detail.get("fallback_status"), maximum=96)
        exhaustion_status = _bounded_text(detail.get("exhaustion_status"), maximum=96)
        if not all((final_state, provider_status, fallback_status, exhaustion_status)):
            return {
                "status": "INVALID_DETAIL",
                "detail_available": False,
                "details_expected": len(details),
                "details_persisted": 0,
                "board_completeness": False,
                "blockers": ["CROSS_SPORT_ACQUISITION_DETAIL_STATE_INVALID"],
                "can_execute": False,
            }
        primary_path_id, primary_path_id_ok = _allowlisted_optional(
            detail.get("primary_path_id"), _ACQUISITION_PATH_IDS
        )
        fallback_path_id, fallback_path_id_ok = _allowlisted_optional(
            detail.get("fallback_path_id"), _ACQUISITION_PATH_IDS
        )
        primary_path_state, primary_path_state_ok = _allowlisted_optional(
            detail.get("primary_path_state"), _ACQUISITION_PATH_STATES
        )
        fallback_path_state, fallback_path_state_ok = _allowlisted_optional(
            detail.get("fallback_path_state"), _ACQUISITION_PATH_STATES
        )
        primary_content_type, primary_content_type_ok = _allowlisted_optional(
            detail.get("primary_content_type_class"), _ODDS_CONTENT_TYPE_CLASSES
        )
        fallback_content_type, fallback_content_type_ok = _allowlisted_optional(
            detail.get("fallback_content_type_class"), _ODDS_CONTENT_TYPE_CLASSES
        )
        primary_alias, primary_alias_ok = _allowlisted_optional(
            detail.get("primary_provider_alias"), _ODDS_PROVIDER_ALIASES
        )
        fallback_alias, fallback_alias_ok = _allowlisted_optional(
            detail.get("fallback_provider_alias"), _ODDS_PROVIDER_ALIASES
        )
        primary_upstream_status, primary_upstream_status_ok = _optional_upstream_status(
            detail.get("primary_upstream_status")
        )
        fallback_upstream_status, fallback_upstream_status_ok = _optional_upstream_status(
            detail.get("fallback_upstream_status")
        )
        primary_blocker_code = _bounded_code(detail.get("primary_blocker_code"))
        fallback_blocker_code = _bounded_code(detail.get("fallback_blocker_code"))
        acquisition_attempts, acquisition_attempts_ok = _validated_acquisition_attempts(
            detail.get("attempts")
        )
        if not all((
            primary_path_id_ok,
            fallback_path_id_ok,
            primary_path_state_ok,
            fallback_path_state_ok,
            primary_content_type_ok,
            fallback_content_type_ok,
            primary_alias_ok,
            fallback_alias_ok,
            primary_upstream_status_ok,
            fallback_upstream_status_ok,
            acquisition_attempts_ok,
        )):
            return {
                "status": "INVALID_DETAIL",
                "detail_available": False,
                "details_expected": len(details),
                "details_persisted": 0,
                "board_completeness": False,
                "blockers": ["CROSS_SPORT_ACQUISITION_DETAIL_OBSERVABILITY_INVALID"],
                "can_execute": False,
            }
        if acquisition_attempts:
            first_attempt = acquisition_attempts[0]
            last_attempt = acquisition_attempts[-1] if len(acquisition_attempts) > 1 else None
            projected = {
                "primary_path_id": first_attempt["path_id"],
                "primary_path_state": first_attempt["path_state"],
                "primary_blocker_code": (
                    first_attempt["originating_blocker_code"]
                    or first_attempt["blocker_code"]
                ),
                "primary_upstream_status": first_attempt["upstream_status"],
                "primary_content_type_class": first_attempt["content_type_class"],
                "primary_provider_alias": first_attempt["credential_alias"],
                "fallback_path_id": last_attempt["path_id"] if last_attempt else None,
                "fallback_path_state": (
                    last_attempt["path_state"] if last_attempt else "NOT_APPLICABLE"
                ),
                "fallback_blocker_code": (
                    (
                        last_attempt["originating_blocker_code"]
                        or last_attempt["blocker_code"]
                    )
                    if last_attempt
                    else None
                ),
                "fallback_upstream_status": last_attempt["upstream_status"] if last_attempt else None,
                "fallback_content_type_class": (
                    last_attempt["content_type_class"] if last_attempt else None
                ),
                "fallback_provider_alias": (
                    last_attempt["credential_alias"] if last_attempt else None
                ),
            }
            for field_name, projected_value in projected.items():
                supplied = detail.get(field_name)
                if supplied not in (None, "") and supplied != projected_value:
                    return {
                        "status": "INVALID_DETAIL",
                        "detail_available": False,
                        "details_expected": len(details),
                        "details_persisted": 0,
                        "board_completeness": False,
                        "blockers": ["CROSS_SPORT_ACQUISITION_DETAIL_PROJECTION_CONTRADICTION"],
                        "can_execute": False,
                    }
            primary_path_id = projected["primary_path_id"]
            primary_path_state = projected["primary_path_state"]
            primary_content_type = projected["primary_content_type_class"]
            primary_alias = projected["primary_provider_alias"]
            primary_upstream_status = projected["primary_upstream_status"]
            primary_blocker_code = projected["primary_blocker_code"]
            fallback_path_id = projected["fallback_path_id"]
            fallback_path_state = projected["fallback_path_state"]
            fallback_content_type = projected["fallback_content_type_class"]
            fallback_alias = projected["fallback_provider_alias"]
            fallback_upstream_status = projected["fallback_upstream_status"]
            fallback_blocker_code = projected["fallback_blocker_code"]
        payload.append(
            {
                "run_id": run_id,
                "family": family.upper(),
                "target_key": target_key,
                "provider": _bounded_text(detail.get("provider"), maximum=64),
                "league": _bounded_text(detail.get("league"), maximum=64),
                "regime": _bounded_text(detail.get("regime"), maximum=64),
                "provider_sport_id": int(provider_sport_id) if isinstance(provider_sport_id, int) else None,
                "sport_key": _bounded_text(detail.get("sport_key"), maximum=128),
                "final_state": final_state,
                "provider_status": provider_status,
                "fallback_status": fallback_status,
                "exhaustion_status": exhaustion_status,
                "events_returned": max(0, int(detail.get("events_returned") or 0)),
                "duplicate_rows_suppressed": max(
                    0, int(detail.get("duplicate_rows_suppressed") or 0)
                ),
                "blocker_code": _bounded_code(detail.get("blocker_code")),
                "primary_path_id": primary_path_id,
                "primary_path_state": primary_path_state,
                "primary_blocker_code": primary_blocker_code,
                "fallback_path_id": fallback_path_id,
                "fallback_path_state": fallback_path_state,
                "fallback_blocker_code": fallback_blocker_code,
                "primary_upstream_status": primary_upstream_status,
                "primary_content_type_class": primary_content_type,
                "primary_provider_alias": primary_alias,
                "fallback_upstream_status": fallback_upstream_status,
                "fallback_content_type_class": fallback_content_type,
                "fallback_provider_alias": fallback_alias,
                "acquisition_attempts": acquisition_attempts,
                "captured_at": captured_at,
                "can_execute": False,
            }
        )
    if seen_keys != expected_keys:
        return {
            "status": "TARGET_SET_MISMATCH",
            "detail_available": False,
            "details_expected": len(expected_keys),
            "details_persisted": 0,
            "board_completeness": False,
            "blockers": ["CROSS_SPORT_ACQUISITION_TARGET_SET_MISMATCH"],
            "missing_target_count": len(expected_keys - seen_keys),
            "extra_target_count": len(seen_keys - expected_keys),
            "can_execute": False,
        }
    try:
        db.table(DAILY_ACQUISITION_DETAIL_TABLE).upsert(
            payload, on_conflict="run_id,family,target_key"
        ).execute()
        query = (
            db.table(DAILY_ACQUISITION_DETAIL_TABLE)
            .select("family,target_key")
            .eq("run_id", run_id)
            .order("family")
            .order("target_key")
        )
        ranged = getattr(query, "range", None)
        stored_rows = (
            ranged(0, len(expected_keys)).execute().data
            if callable(ranged)
            else query.limit(len(expected_keys) + 1).execute().data
        ) or []
    except Exception as exc:
        return {
            "status": "PERSISTENCE_UNAVAILABLE",
            "detail_available": False,
            "details_expected": len(payload),
            "details_persisted": 0,
            "board_completeness": False,
            "blockers": [f"{ACQUISITION_DETAIL_PERSISTENCE_UNAVAILABLE}:{type(exc).__name__}"],
            "can_execute": False,
        }
    stored_keys = {
        (str(row.get("family") or "").strip().upper(), str(row.get("target_key") or "").strip())
        for row in stored_rows
        if isinstance(row, dict)
    }
    if stored_keys != expected_keys:
        return {
            "status": "PERSISTENCE_RECONCILIATION_FAILED",
            "detail_available": False,
            "details_expected": len(expected_keys),
            "details_persisted": len(stored_keys & expected_keys),
            "board_completeness": False,
            "blockers": ["CROSS_SPORT_ACQUISITION_PERSISTED_TARGET_SET_MISMATCH"],
            "missing_target_count": len(expected_keys - stored_keys),
            "extra_target_count": len(stored_keys - expected_keys),
            "can_execute": False,
        }
    # Incident #823: every target having a stored record proves the detail
    # accounting, not the board. A target that failed, was rate limited, ran out
    # of budget or has no configured feed leaves the board incomplete.
    incomplete = [
        row for row in payload
        if str(row.get("final_state") or "") not in ACQUISITION_COMPLETE_FINAL_STATES
    ]
    return {
        "status": "PERSISTED",
        "detail_available": True,
        "details_expected": len(payload),
        "details_persisted": len(payload),
        "detail_reconciliation": True,
        "board_completeness": not incomplete,
        "incomplete_target_count": len(incomplete),
        "incomplete_families": sorted({str(row.get("family") or "") for row in incomplete})[
            :MAX_COMPACT_AUDIT_ITEMS
        ],
        "blockers": [],
        "can_execute": False,
    }


def read_acquisition_detail_page(
    db: Any,
    *,
    run_id: str,
    offset: int = 0,
    limit: int = ACQUISITION_DETAIL_PAGE_DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Read a bounded page of sanitized per-target acquisition outcomes."""
    bounded_limit = max(1, min(int(limit), ACQUISITION_DETAIL_PAGE_MAX_LIMIT))
    bounded_offset = max(0, int(offset))
    fields = (
        "run_id,family,target_key,provider,league,regime,provider_sport_id,"
        "sport_key,final_state,provider_status,fallback_status,exhaustion_status,"
        "events_returned,duplicate_rows_suppressed,blocker_code,"
        "primary_path_id,primary_path_state,primary_blocker_code,"
        "fallback_path_id,fallback_path_state,fallback_blocker_code,"
        "primary_upstream_status,primary_content_type_class,primary_provider_alias,"
        "fallback_upstream_status,fallback_content_type_class,fallback_provider_alias,"
        "acquisition_attempts,"
        "captured_at"
    )
    try:
        query = (
            db.table(DAILY_ACQUISITION_DETAIL_TABLE)
            .select(fields)
            .eq("run_id", run_id)
            .order("family")
            .order("target_key")
        )
        ranged = getattr(query, "range", None)
        if callable(ranged):
            rows = ranged(bounded_offset, bounded_offset + bounded_limit - 1).execute().data or []
        else:
            rows = (query.limit(bounded_offset + bounded_limit).execute().data or [
            ])[bounded_offset:bounded_offset + bounded_limit]
    except Exception as exc:
        return {
            "run_id": run_id,
            "terminal": True,
            "status": "ACQUISITION_DETAIL_UNAVAILABLE",
            "rows": [],
            "offset": bounded_offset,
            "limit": bounded_limit,
            "returned": 0,
            "blockers": [f"{ACQUISITION_DETAIL_RETRIEVAL_UNAVAILABLE}:{type(exc).__name__}"],
            "can_execute": False,
        }
    page = [dict(row) for row in rows]
    return {
        "run_id": run_id,
        "terminal": True,
        "status": "OK" if page else "NO_ROWS_FOR_PAGE",
        "rows": page,
        "offset": bounded_offset,
        "limit": bounded_limit,
        "returned": len(page),
        "next_offset": bounded_offset + len(page) if len(page) == bounded_limit else None,
        "blockers": [],
        "can_execute": False,
    }


def serialized_byte_size(payload: Any) -> int:
    """Transport size of a response, used by the response-size regression test."""
    return len(json.dumps(payload, default=str).encode("utf-8"))


__all__ = [
    "ACQUISITION_DETAIL_PAGE_DEFAULT_LIMIT",
    "ACQUISITION_DETAIL_PAGE_MAX_LIMIT",
    "ACQUISITION_DETAIL_PERSISTENCE_UNAVAILABLE",
    "ACQUISITION_DETAIL_RETRIEVAL_UNAVAILABLE",
    "CAN_EXECUTE",
    "DAILY_ACQUISITION_DETAIL_TABLE",
    "DAILY_ROW_DETAIL_TABLE",
    "DETAIL_PAGE_DEFAULT_LIMIT",
    "DETAIL_PAGE_MAX_LIMIT",
    "DETAIL_PERSISTENCE_UNAVAILABLE",
    "DETAIL_RETRIEVAL_UNAVAILABLE",
    "MAX_COMPACT_AUDIT_ITEMS",
    "MAX_COMPACT_BLOCKERS",
    "MAX_COMPACT_IDENTITY_ITEMS",
    "acquisition_detail_reference",
    "compact_acquisition",
    "compact_cross_sport_discovery_audit",
    "compact_direction",
    "compact_handoff_reconciliation",
    "compact_lane_reconciliation",
    "compact_moneyline_result",
    "compact_prop_sport_parity",
    "compact_response",
    "compact_row",
    "persist_acquisition_detail",
    "persist_row_detail",
    "read_acquisition_detail_page",
    "read_row_detail_page",
    "serialized_byte_size",
]
