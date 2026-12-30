"""Which stored prop predictions may count as forward evidence.

Forward collectors mark their rows. A prediction made for a direct request has
no marker: people choose which bets to ask about, so those rows are not a sample
of the slate. They may be settled as receipts but never teach or certify a model.

MLB strikeouts keep the exemption they already had, by owner decision
(2026-12-30). Their unmarked rows look like direct predictions too, so do not
extend it to another route.
"""
from __future__ import annotations

from typing import Any, Mapping

FORWARD_EVIDENCE_KIND = "IMMUTABLE_PREGAME_SETTLED"
LEGACY_UNMARKED_ROUTE = ("MLB", "PITCHER_STRIKEOUTS")
DIRECT_PREDICTION = "DIRECT_PREDICTION_NOT_FORWARD_EVIDENCE"


def is_forward_evidence(row: Mapping[str, Any]) -> bool:
    route = (str(row.get("sport") or "").strip().upper(), str(row.get("stat_type") or "").strip().upper())
    return route == LEGACY_UNMARKED_ROUTE or row.get("evidence_source_kind") == FORWARD_EVIDENCE_KIND


__all__ = ["DIRECT_PREDICTION", "FORWARD_EVIDENCE_KIND", "LEGACY_UNMARKED_ROUTE", "is_forward_evidence"]
