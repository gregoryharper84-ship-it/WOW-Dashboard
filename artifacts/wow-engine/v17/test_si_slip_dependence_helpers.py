"""WOW-SI-20261130 SI-D: thin dependence / weakest-leg helpers over incumbent APIs.

Reuses slip_portfolio_optimizer and niche_prop_joint_shadow. Does not invent
joint sporting probability, independence products, or execution authority.
"""
from copy import deepcopy
import hashlib

import pytest

from v17.niche_prop_joint_shadow import evaluate_joint_shadow
from v17.niche_prop_quote_integrity import seal_capture_for_trusted_collector
from v17.slip_portfolio_optimizer import optimize_portfolio


KEY = b"synthetic-signed-capture-key-length-32" * 2
RIGHTS = {"synthetic-licensed-provider": "synthetic-permission"}
AS_OF = "2026-11-23T20:00:00Z"
START = "2026-11-23T22:00:00Z"


def _leg(row_id: str, *, player: str, prob: float, game: str, stat: str = "POINTS"):
    return {
        "row_id": row_id,
        "event_id": game,
        "player": player,
        "prop_type": stat,
        "period": "FULL_GAME",
        "direction": "MORE",
        "line": 10.5,
        "platform": "PrizePicks",
        "model_probability": prob + 0.01,
        "calibrated_probability": prob,
        "calibrated_lower_bound": prob - 0.02,
    }


def test_si_d_same_event_dependence_holds_without_joint_model():
    a = _leg("a", player="A", prob=0.70, game="same-game", stat="REBOUNDS")
    b = _leg("b", player="B", prob=0.69, game="same-game", stat="ASSISTS")
    result = optimize_portfolio([{"card_id": "flex", "structure": "FLEX", "legs": [a, b]}])
    governance = result.cards[0]["portfolio_governance"]
    assert governance["portfolio_qualified"] is False
    assert "PP_CORRELATION_UNRESOLVED" in governance["blockers"]
    assert result.probability_fields_mutated is False


def test_si_d_weakest_leg_is_replaced_without_filler_or_forced_count():
    hinge = _leg("hinge", player="Shared", prob=0.58, game="g1")
    hinge_dup = _leg("hinge-dup", player="Shared", prob=0.58, game="g1")
    superior = _leg("superior", player="Independent", prob=0.64, game="other")
    filler = _leg("filler", player="Filler", prob=0.54, game="other-2")
    result = optimize_portfolio(
        [
            {"card_id": "one", "legs": [hinge, _leg("a", player="A", prob=0.70, game="a")]},
            {"card_id": "two", "legs": [hinge_dup, _leg("b", player="B", prob=0.69, game="b")]},
        ],
        alternatives=[filler, superior],
    )
    assert result.replacements[0]["replacement_row_id"] == "superior"
    kept_ids = {leg["row_id"] for card in result.cards for leg in card["legs"]}
    assert "filler" not in kept_ids
    assert result.probability_fields_mutated is False


def test_si_d_joint_shadow_rejects_independence_product_substitution():
    signed_offers = []
    for i in range(5):
        offer = {
            "kind": "PROP_OFFER",
            "platform": "PRIZEPICKS",
            "sport": "NBA",
            "settlement_basis": "FULL_GAME_INCL_OT",
            "source_id": "synthetic-licensed-provider",
            "rights_receipt_id": "synthetic-permission",
            "source_snapshot_sha256": hashlib.sha256(f"synthetic-offer-{i}".encode()).hexdigest(),
            "offer_id": f"offer-{i}",
            "official_event_id": f"event-{i}",
            "official_player_ids": [f"nba-player-{i}"],
            "category": "NBA_LOW_VOLUME_UNDER",
            "stat_type": "TURNOVERS",
            "market_period": "FULL_GAME",
            "side": "LESS",
            "exact_line": 2.5,
            "projection_type": "STANDARD",
            "status": "ACTIVE",
            "captured_at_utc": "2026-11-23T19:55:00Z",
            "event_start_utc": START,
        }
        signed_offers.append(seal_capture_for_trusted_collector(offer, KEY))
    payout = {
        "kind": "LINEUP_PAYOUT",
        "platform": "PRIZEPICKS",
        "source_id": "synthetic-licensed-provider",
        "rights_receipt_id": "synthetic-permission",
        "source_snapshot_sha256": hashlib.sha256(b"synthetic-payout").hexdigest(),
        "structure": "FLEX",
        "leg_count": 5,
        "ordered_offer_binding_digests": [x["payload_digest"] for x in signed_offers],
        "payout_by_hits": {"0": 0.0, "1": 0.0, "2": 0.0, "3": 0.4, "4": 2.0, "5": 10.0},
        "captured_at_utc": "2026-11-23T19:58:00Z",
        "earliest_event_start_utc": START,
    }
    signed_payout = seal_capture_for_trusted_collector(payout, KEY)
    scenarios = {
        "joint_source_receipt_id": "synthetic-joint-scenarios",
        "frozen_at_utc": "2026-11-23T19:59:00Z",
        "source_snapshot_sha256": hashlib.sha256(b"synthetic-model-snapshot").hexdigest(),
        "model_artifact_digests": [
            hashlib.sha256(f"synthetic-fitted-artifact-{i}".encode()).hexdigest() for i in range(5)
        ],
        "ordered_offer_binding_digests": payout["ordered_offer_binding_digests"],
        "draws": [],
    }
    for i in range(1000):
        # Perfectly correlated: half all-win, half all-loss — not an independence product.
        outcomes = ["WIN"] * 5 if i < 500 else ["LOSS"] * 5
        scenarios["draws"].append({"scenario_id": f"draw-{i}", "outcomes": outcomes})

    frozen = deepcopy((signed_offers, signed_payout, scenarios))
    result = evaluate_joint_shadow(
        signed_offers,
        signed_payout,
        scenarios,
        secret=KEY,
        approved_sources=RIGHTS,
        as_of_utc=AS_OF,
    )
    assert (signed_offers, signed_payout, scenarios) == frozen
    assert result["research_all_clear_fraction"] == pytest.approx(0.5)
    assert result["research_all_clear_fraction"] != pytest.approx(0.5**5)
    assert result["calibrated_joint_probability"] is None
    assert result["can_execute"] is False
