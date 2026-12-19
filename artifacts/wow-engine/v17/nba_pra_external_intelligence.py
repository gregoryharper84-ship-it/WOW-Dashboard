"""Research-only NBA PRA external / market / capper intelligence retrieval.

Retrieves or records typed status for every authorized external intelligence
source named in the PRA utilization audit. Capper tips and market quotes are
evidence only. Historical weighting requires independently verified performance;
unverified sources stay NOT_VERIFIED / NOT_RETRIEVED and never become probability.

can_execute=false unconditionally.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

CAN_EXECUTE = False
VERSION = "WOW_NBA_PRA_EXTERNAL_INTELLIGENCE_V1"
PROBABILITY_AUTHORITY = "CONTROLLING_SPECIALIST_ONLY"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

STATUS_COMPLETE = "COMPLETE"
STATUS_PARTIAL = "PARTIAL"
STATUS_NOT_VERIFIED = "NOT_VERIFIED"
STATUS_NOT_RETRIEVED = "NOT_RETRIEVED"
STATUS_NOT_COMPLETED = "NOT_COMPLETED"

# Diagnostic filter only: extreme prices remain visible in raw quote comparisons,
# but are excluded from the no-vig consensus cohort.
MAX_ABS_AMERICAN_ODDS_FOR_NO_VIG = 400.0

# Named external intelligences from the utilization audit. These are research
# retrieval lanes only — never four+ competing controlling specialists.
AUTHORIZED_EXTERNAL_SOURCES: tuple[dict[str, str], ...] = (
    {"key": "prizepicks_board_intelligence", "label": "PrizePicks board intelligence", "family": "BOARD"},
    {"key": "sportsbook_line_comparison", "label": "Sportsbook line comparison", "family": "MARKET"},
    {"key": "market_movement", "label": "Market movement", "family": "MARKET"},
    {"key": "sportsbook_consensus_and_no_vig_probabilities", "label": "Sportsbook consensus and no-vig probabilities", "family": "MARKET"},
    {"key": "wow_scout", "label": "WOW Scout", "family": "SCOUT"},
    {"key": "propsmadness", "label": "PropsMadness", "family": "RESEARCH_VENDOR"},
    {"key": "elite", "label": "Elite", "family": "CAPPER"},
    {"key": "suave", "label": "Suave", "family": "CAPPER"},
    {"key": "ziaxhardlocks", "label": "Ziaxhardlocks", "family": "CAPPER"},
    {"key": "jaysmoke", "label": "JaySmoke", "family": "CAPPER"},
    {"key": "jaylockz", "label": "Jaylockz", "family": "CAPPER"},
    {"key": "vip_picks_daft", "label": "VIP Picks / DAFT", "family": "CAPPER"},
    {"key": "wow_capper_adaptive_learning", "label": "WOW Capper Adaptive Learning", "family": "ADAPTIVE"},
    {"key": "historical_postmortem_and_retrospective_learning", "label": "Historical postmortem and retrospective learning", "family": "POSTMORTEM"},
)

Retriever = Callable[[Mapping[str, Any]], Mapping[str, Any] | None]


class NBAPraExternalIntelligenceError(ValueError):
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


def _layer(
    name: str,
    status: str,
    *,
    evidence: Mapping[str, Any] | None = None,
    blocker: str | None = None,
    notes: str | None = None,
    historical_weight: float | None = None,
) -> dict[str, Any]:
    return {
        "intelligence": name,
        "status": status,
        "evidence": dict(evidence or {}),
        "blocker": blocker,
        "notes": notes,
        "historical_weight": historical_weight,
        "governed_probability": None,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": False,
    }


def _american_to_implied(american: float) -> float | None:
    if american == 0:
        return None
    if american > 0:
        return 100.0 / (american + 100.0)
    return (-american) / ((-american) + 100.0)


def build_market_intelligence_layers(market: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Exact-line comparison, movement, and independent sportsbook consensus/no-vig."""
    payload = market if isinstance(market, Mapping) else {}
    pp_line = _f(payload.get("prizepicks_line"))
    book_lines = payload.get("sportsbook_lines")
    lines: list[dict[str, Any]] = []
    if isinstance(book_lines, Sequence) and not isinstance(book_lines, (str, bytes)):
        for row in book_lines:
            if not isinstance(row, Mapping):
                continue
            line = _f(row.get("line"))
            book = str(row.get("book") or "").strip()
            if line is None or not book:
                continue
            lines.append(
                {
                    "book": book,
                    "line": line,
                    "more_american": _f(row.get("more_american")),
                    "less_american": _f(row.get("less_american")),
                    "retrieved_at": row.get("retrieved_at"),
                }
            )

    if pp_line is not None:
        extracted_rows = payload.get("extracted_board_rows")
        expected_rows = payload.get("expected_board_rows")
        try:
            extracted_n = int(extracted_rows) if extracted_rows is not None else None
            expected_n = int(expected_rows) if expected_rows is not None else None
        except (TypeError, ValueError):
            extracted_n = None
            expected_n = None
        board = _layer(
            "PrizePicks board intelligence",
            STATUS_COMPLETE,
            evidence={
                "prizepicks_line": pp_line,
                "player": payload.get("player"),
                "stat_type": "PRA",
                "extracted_board_rows": extracted_n,
                "expected_board_rows": expected_n,
            },
        )
    else:
        board = _layer(
            "PrizePicks board intelligence",
            STATUS_NOT_RETRIEVED,
            blocker="PRA_PRIZEPICKS_BOARD_MISSING",
        )

    if lines and pp_line is not None:
        deltas = [{"book": row["book"], "line": row["line"], "delta_vs_prizepicks": row["line"] - pp_line} for row in lines]
        comparison = _layer(
            "Sportsbook line comparison",
            STATUS_COMPLETE if len(lines) >= 2 else STATUS_PARTIAL,
            evidence={"comparisons": deltas, "books": len(lines)},
        )
    elif lines:
        comparison = _layer(
            "Sportsbook line comparison",
            STATUS_PARTIAL,
            evidence={"comparisons": lines, "books": len(lines)},
            notes="Sportsbook lines present without PrizePicks anchor.",
            blocker="PRA_LINE_COMPARISON_PARTIAL",
        )
    else:
        comparison = _layer(
            "Sportsbook line comparison",
            STATUS_NOT_VERIFIED,
            blocker="PRA_SPORTSBOOK_LINES_MISSING",
        )

    open_line = _f(payload.get("opening_line"))
    current_line = _f(payload.get("current_line")) or (lines[0]["line"] if lines else None)
    if open_line is not None and current_line is not None:
        movement = _layer(
            "Market movement",
            STATUS_COMPLETE,
            evidence={
                "opening_line": open_line,
                "current_line": current_line,
                "line_move": current_line - open_line,
                "research_only_not_probability": True,
            },
        )
    elif current_line is not None or open_line is not None:
        movement = _layer(
            "Market movement",
            STATUS_PARTIAL,
            evidence={"opening_line": open_line, "current_line": current_line},
            blocker="PRA_MARKET_MOVEMENT_PARTIAL",
        )
    else:
        movement = _layer(
            "Market movement",
            STATUS_NOT_VERIFIED,
            blocker="PRA_MARKET_MOVEMENT_MISSING",
        )

    extreme_price_quotes = [
        {
            "book": row["book"], "line": row["line"],
            "more_american": row.get("more_american"),
            "less_american": row.get("less_american"),
            "reason": "EXTREME_AMERICAN_ODDS",
        }
        for row in lines
        if (
            row.get("more_american") is not None
            and row.get("less_american") is not None
            and (
                abs(float(row["more_american"])) > MAX_ABS_AMERICAN_ODDS_FOR_NO_VIG
                or abs(float(row["less_american"])) > MAX_ABS_AMERICAN_ODDS_FOR_NO_VIG
            )
        )
    ]
    two_way = [
        row for row in lines
        if row.get("more_american") is not None
        and row.get("less_american") is not None
        and abs(float(row["more_american"])) <= MAX_ABS_AMERICAN_ODDS_FOR_NO_VIG
        and abs(float(row["less_american"])) <= MAX_ABS_AMERICAN_ODDS_FOR_NO_VIG
    ]
    by_line: dict[float, dict[str, dict[str, Any]]] = {}
    for row in two_way:
        p_more = _american_to_implied(float(row["more_american"]))
        p_less = _american_to_implied(float(row["less_american"]))
        if p_more is None or p_less is None or p_more <= 0 or p_less <= 0:
            continue
        total = p_more + p_less
        if total <= 0:
            continue
        line_key = float(row["line"])
        book_key = str(row["book"]).strip().casefold()
        if not book_key:
            continue
        # One current quote per normalized sportsbook identity within an exact line.
        by_line.setdefault(line_key, {})[book_key] = {
            "book": row["book"],
            "line": line_key,
            "no_vig_more": p_more / total,
            "no_vig_less": p_less / total,
            "retrieved_at": row.get("retrieved_at"),
        }

    # Consensus is only valid across distinct books quoting the same exact line.
    target_line = pp_line if pp_line is not None else current_line
    consensus_rows: list[dict[str, Any]] = []
    consensus_line = None
    if target_line is not None and target_line in by_line:
        consensus_rows = list(by_line[target_line].values())
        consensus_line = target_line
    else:
        # Prefer the most-populated exact-line cohort; never blend mismatched lines.
        ranked = sorted(by_line.items(), key=lambda item: (-len(item[1]), item[0]))
        if ranked:
            consensus_line, cohort = ranked[0]
            consensus_rows = list(cohort.values())

    mismatched_books = sum(
        len(rows) for line, rows in by_line.items() if line != consensus_line
    )
    if consensus_line is not None and len(consensus_rows) >= 2:
        avg_more = sum(float(r["no_vig_more"]) for r in consensus_rows) / len(consensus_rows)
        consensus = _layer(
            "Sportsbook consensus and no-vig probabilities",
            STATUS_COMPLETE,
            evidence={
                "exact_line": consensus_line,
                "books": len(consensus_rows),
                "distinct_sportsbooks": len(consensus_rows),
                "consensus_no_vig_more": avg_more,
                "consensus_no_vig_less": 1.0 - avg_more,
                "per_book": consensus_rows,
                "excluded_mismatched_line_quotes": mismatched_books,
                "excluded_extreme_price_quote_count": len(extreme_price_quotes),
                "excluded_extreme_price_quotes": extreme_price_quotes,
                "market_evidence_not_governed_probability": True,
            },
            notes="No-vig consensus is market evidence only; never controlling specialist probability.",
        )
    elif consensus_rows:
        consensus = _layer(
            "Sportsbook consensus and no-vig probabilities",
            STATUS_PARTIAL,
            evidence={
                "exact_line": consensus_line,
                "books": len(consensus_rows),
                "distinct_sportsbooks": len(consensus_rows),
                "per_book": consensus_rows,
                "excluded_mismatched_line_quotes": mismatched_books,
                "excluded_extreme_price_quote_count": len(extreme_price_quotes),
                "excluded_extreme_price_quotes": extreme_price_quotes,
                "market_evidence_not_governed_probability": True,
            },
            blocker="PRA_NO_VIG_CONSENSUS_SINGLE_BOOK",
        )
    elif by_line:
        consensus = _layer(
            "Sportsbook consensus and no-vig probabilities",
            STATUS_PARTIAL,
            evidence={
                "line_cohorts": {str(line): len(rows) for line, rows in by_line.items()},
                "market_evidence_not_governed_probability": True,
            },
            blocker="PRA_NO_VIG_CONSENSUS_LINE_MISMATCH",
            notes="Two-way quotes exist but no exact-line cohort has enough matching books.",
        )
    else:
        consensus = _layer(
            "Sportsbook consensus and no-vig probabilities",
            STATUS_NOT_VERIFIED,
            blocker="PRA_NO_VIG_CONSENSUS_MISSING",
        )

    return {
        "prizepicks_board_intelligence": board,
        "sportsbook_line_comparison": comparison,
        "market_movement": movement,
        "sportsbook_consensus_and_no_vig_probabilities": consensus,
    }


def _capper_weight(performance: Mapping[str, Any] | None) -> tuple[float | None, str | None]:
    """Independent historical weight; missing verification => no weight."""
    if not isinstance(performance, Mapping):
        return None, "PRA_CAPPER_HISTORY_NOT_INDEPENDENTLY_VERIFIED"
    if performance.get("independently_verified") is not True:
        return None, "PRA_CAPPER_HISTORY_NOT_INDEPENDENTLY_VERIFIED"
    samples = performance.get("decided_samples")
    hit_rate = _f(performance.get("historical_hit_rate"))
    try:
        n = int(samples)
    except (TypeError, ValueError):
        return None, "PRA_CAPPER_HISTORY_SAMPLES_INVALID"
    if n < 30 or hit_rate is None or not 0.0 <= hit_rate <= 1.0:
        return None, "PRA_CAPPER_HISTORY_INSUFFICIENT"
    # Conservative research weight in (0, 1]; never a probability claim.
    return max(0.05, min(1.0, hit_rate)), None


def retrieve_named_source(
    source_key: str,
    *,
    feeds: Mapping[str, Any] | None,
    performance_ledger: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Retrieve one authorized external source or return typed NOT_RETRIEVED."""
    meta = next((row for row in AUTHORIZED_EXTERNAL_SOURCES if row["key"] == source_key), None)
    if meta is None:
        raise NBAPraExternalIntelligenceError("PRA_EXTERNAL_SOURCE_UNKNOWN", source_key)

    payload = feeds if isinstance(feeds, Mapping) else {}
    raw = payload.get(source_key)
    ledger = performance_ledger if isinstance(performance_ledger, Mapping) else {}
    performance = ledger.get(source_key) if isinstance(ledger.get(source_key), Mapping) else None
    weight, weight_blocker = _capper_weight(performance)

    if raw is None:
        return _layer(
            meta["label"],
            STATUS_NOT_RETRIEVED,
            blocker=f"PRA_{source_key.upper()}_NOT_RETRIEVED",
            historical_weight=weight,
            notes="Authorized retrieval lane exists; feed was not supplied this run.",
        )

    if not isinstance(raw, Mapping):
        return _layer(
            meta["label"],
            STATUS_NOT_VERIFIED,
            blocker=f"PRA_{source_key.upper()}_FEED_INVALID",
            historical_weight=weight,
        )

    if raw.get("retrieved") is not True:
        return _layer(
            meta["label"],
            STATUS_NOT_RETRIEVED,
            evidence=dict(raw),
            blocker=str(raw.get("blocker") or f"PRA_{source_key.upper()}_NOT_RETRIEVED"),
            historical_weight=weight,
        )

    if meta["family"] == "CAPPER" and weight is None:
        return _layer(
            meta["label"],
            STATUS_NOT_VERIFIED,
            evidence={
                "retrieved": True,
                "thesis": raw.get("thesis"),
                "side": raw.get("side"),
                "line": raw.get("line"),
                "family": meta["family"],
            },
            blocker=weight_blocker,
            historical_weight=None,
            notes="Capper tip retrieved but historical performance is not independently verified; weight withheld.",
        )

    if meta["family"] == "RESEARCH_VENDOR" and raw.get("rights_authorized") is not True:
        return _layer(
            meta["label"],
            STATUS_NOT_VERIFIED,
            evidence=dict(raw),
            blocker="PRA_PROPSMADNESS_RIGHTS_NOT_AUTHORIZED",
            notes="PropsMadness remains research/discovery only without documented reuse rights.",
        )

    status = STATUS_COMPLETE
    if raw.get("partial") is True:
        status = STATUS_PARTIAL
    return _layer(
        meta["label"],
        status,
        evidence={
            "retrieved": True,
            "family": meta["family"],
            "payload": {k: v for k, v in raw.items() if k not in {"partial"}},
            "research_only_not_probability": True,
        },
        historical_weight=weight,
        blocker=None if status == STATUS_COMPLETE else str(raw.get("blocker") or f"PRA_{source_key.upper()}_PARTIAL"),
    )


def build_external_intelligence_pack(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Attempt every authorized external intelligence lane and record utilization."""
    if not isinstance(bundle, Mapping):
        raise NBAPraExternalIntelligenceError("PRA_EXTERNAL_BUNDLE_INVALID")

    market_layers = build_market_intelligence_layers(
        bundle.get("market") if isinstance(bundle.get("market"), Mapping) else None
    )
    feeds = bundle.get("feeds") if isinstance(bundle.get("feeds"), Mapping) else {}
    ledger = bundle.get("performance_ledger") if isinstance(bundle.get("performance_ledger"), Mapping) else {}

    # Market keys are derived above; remaining named sources go through retrieval.
    layers: dict[str, dict[str, Any]] = dict(market_layers)
    for source in AUTHORIZED_EXTERNAL_SOURCES:
        key = source["key"]
        if key in layers:
            continue
        layers[key] = retrieve_named_source(key, feeds=feeds, performance_ledger=ledger)

    # Adaptive learning / postmortem special notes when feeds affirm validated findings.
    adaptive = layers.get("wow_capper_adaptive_learning")
    if adaptive and adaptive["status"] == STATUS_COMPLETE:
        adaptive["notes"] = (
            (adaptive.get("notes") or "")
            + " Adaptive findings remain advisory; no automatic promotion into governing probability."
        ).strip()

    complete_n = sum(1 for row in layers.values() if row["status"] == STATUS_COMPLETE)
    retrieved_n = sum(
        1
        for row in layers.values()
        if (
            row.get("evidence", {}).get("retrieved") is True
            or (
                row["status"] in {STATUS_COMPLETE, STATUS_PARTIAL}
                and str(row.get("intelligence") or "").startswith(("PrizePicks", "Sportsbook", "Market"))
            )
        )
    )
    weighted = [
        {"intelligence": row["intelligence"], "historical_weight": row["historical_weight"]}
        for row in layers.values()
        if row.get("historical_weight") is not None
    ]

    return {
        "version": VERSION,
        "domain": "EXTERNAL_MARKET_CAPPER",
        "authorized_sources": [dict(row) for row in AUTHORIZED_EXTERNAL_SOURCES],
        "layers": layers,
        "layer_count": len(layers),
        "complete_count": complete_n,
        "retrieved_or_market_complete_partial_n": retrieved_n,
        "independently_weighted_cappers": weighted,
        "all_complete": complete_n == len(layers),
        "probability_authority": PROBABILITY_AUTHORITY,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": False,
    }


__all__ = [
    "AUTHORIZED_EXTERNAL_SOURCES",
    "CAN_EXECUTE",
    "NBAPraExternalIntelligenceError",
    "STATUS_COMPLETE",
    "STATUS_NOT_COMPLETED",
    "STATUS_NOT_RETRIEVED",
    "STATUS_NOT_VERIFIED",
    "STATUS_PARTIAL",
    "VERSION",
    "build_external_intelligence_pack",
    "retrieve_named_source",
]
