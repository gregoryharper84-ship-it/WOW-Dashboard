from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from recommendation_ledger_api import install_recommendation_ledger_routes


class Mutation:
    def __init__(self, table, rows):
        self.table = table
        self.rows = rows

    def execute(self):
        self.table.rows.extend(self.rows)
        return SimpleNamespace(data=self.rows)


class Query:
    def __init__(self, table, columns):
        self.table = table
        self.columns = columns
        self.ids = []

    def in_(self, _column, ids):
        self.ids = ids
        return self

    def execute(self):
        return SimpleNamespace(
            data=[row for row in self.table.rows if row.get("recommendation_record_id") in self.ids]
        )


class Table:
    def __init__(self):
        self.rows = []

    def insert(self, rows):
        return Mutation(self, rows)

    def select(self, columns):
        return Query(self, columns)


class RpcMutation:
    def __init__(self, client, params):
        self.client = client
        self.params = params

    def execute(self):
        position = self.params["p_position"]
        outcomes = self.params["p_outcomes"]
        self.client.positions.append(position)
        self.client.tables["wow_recommendation_outcomes"].rows.extend(outcomes)
        return SimpleNamespace(
            data={
                "position_reference": position["position_reference"],
                "rows_in": len(outcomes),
                "rows_persisted": len(outcomes),
                "reconciliation_pass": True,
                "can_execute": False,
            }
        )


class Client:
    def __init__(self):
        self.tables = {
            "wow_recommendation_records": Table(),
            "wow_recommendation_outcomes": Table(),
        }
        self.positions = []

    def table(self, name):
        return self.tables[name]

    def rpc(self, name, params):
        assert name == "wow_settle_recommendation_batch"
        return RpcMutation(self, params)


def app_client():
    db = Client()
    app = FastAPI()
    install_recommendation_ledger_routes(
        app, auth_dependency=Depends(lambda: None), get_client_fn=lambda: db
    )
    return TestClient(app), db


def recommendation_payload():
    return {
        "research_run_id": "run-20260830",
        "request_id": "request-1",
        "host_identity": "WOW_CUSTOM_GPT",
        "model_identity": "WOW_BETTING_ENGINE",
        "source_type": "AUTONOMOUS_DISCOVERY",
        "rows": [
            {
                "row_key": "fsu",
                "sport": "NCAAF",
                "league": "NCAAF",
                "event_id": "NCAAF:NMSU:FSU",
                "event_start_time": (
                    datetime.now(timezone.utc) + timedelta(days=1)
                ).isoformat(),
                "participant": "Florida State",
                "opponent": "New Mexico State",
                "selection": "Florida State to win",
                "terminal_label": "MODEL_QUALIFIED_HOLD",
                "blockers": ["MONEY_LANE_UNRESOLVED"],
            }
        ],
    }


def test_write_before_display_returns_durable_id():
    client, db = app_client()
    response = client.post("/record-recommendations", json=recommendation_payload())
    assert response.status_code == 200
    body = response.json()
    assert body["display_authorized"] is True
    assert body["rows_in"] == body["rows_persisted"] == 1
    assert body["can_execute"] is False
    assert len(db.tables["wow_recommendation_records"].rows) == 1
    row = db.tables["wow_recommendation_records"].rows[0]
    assert row["capture_timing"] == "PREGAME"
    assert row["calibration_eligible"] is False


def test_started_event_is_rejected_before_write():
    client, db = app_client()
    payload = recommendation_payload()
    payload["rows"][0]["event_start_time"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()
    response = client.post("/record-recommendations", json=payload)
    assert response.status_code == 422
    assert db.tables["wow_recommendation_records"].rows == []


def test_publishable_row_requires_governed_prediction_link():
    client, _ = app_client()
    payload = recommendation_payload()
    payload["rows"][0]["probability_publishable"] = True
    response = client.post("/record-recommendations", json=payload)
    assert response.status_code == 422


def test_settlement_requires_existing_recommendation_and_links_result():
    client, db = app_client()
    recorded = client.post(
        "/record-recommendations", json=recommendation_payload()
    ).json()
    recommendation_id = recorded["recommendation_record_ids"][0]
    settled = client.post(
        "/settle-recommendations",
        json={
            "rows": [
                {
                    "recommendation_record_id": recommendation_id,
                    "settled_at": datetime.now(timezone.utc).isoformat(),
                    "settled_result": "WIN",
                    "official_result": "Florida State won",
                    "settlement_source": "KALSHI_SCREENSHOT",
                    "position_reference": "KALSHI-20260829-3-MARKET",
                    "position_structure": "COMBO_ALL_OR_NOTHING",
                    "underlying_market_count": 1,
                    "entry_cost": 12.98,
                    "payout": 21.31,
                    "profit_loss": 8.33,
                    "displayed_roi": 0.6422,
                }
            ]
        },
    )
    assert settled.status_code == 200
    assert settled.json()["reconciliation_pass"] is True
    outcome = db.tables["wow_recommendation_outcomes"].rows[0]
    assert outcome["attribution_status"] == "MATCHED_PREGAME_RECORD"
    assert outcome["excluded_from_calibration"] is False
    assert outcome["can_execute"] is False
    assert "profit_loss" not in outcome
    assert db.positions[0]["profit_loss"] == 8.33
    assert db.positions[0]["recommendation_record_ids"] == [recommendation_id]


def test_unknown_recommendation_cannot_be_settled():
    client, _ = app_client()
    response = client.post(
        "/settle-recommendations",
        json={
            "rows": [
                {
                    "recommendation_record_id": "00000000-0000-0000-0000-000000000001",
                    "settled_at": datetime.now(timezone.utc).isoformat(),
                    "settled_result": "WIN",
                    "settlement_source": "OPERATOR_SCREENSHOT",
                    "position_reference": "UNKNOWN-POSITION",
                    "position_structure": "SINGLE",
                    "underlying_market_count": 1,
                }
            ]
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "RECOMMENDATION_RECORD_NOT_FOUND"


def test_empty_recommendation_envelope_is_rejected_before_write():
    client, db = app_client()
    response = client.post("/record-recommendations", json={})
    assert response.status_code == 422
    assert db.tables["wow_recommendation_records"].rows == []


def test_blank_envelope_identity_is_rejected_by_name():
    client, db = app_client()
    payload = recommendation_payload()
    payload["research_run_id"] = "   "
    payload["host_identity"] = ""
    response = client.post("/record-recommendations", json=payload)
    assert response.status_code == 422
    detail = response.json()["detail"]
    message = " ".join(
        str(item.get("msg") or "") for item in detail if isinstance(item, dict)
    )
    assert "research_run_id" in message
    assert "host_identity" in message
    assert db.tables["wow_recommendation_records"].rows == []


def test_publishable_row_under_blocked_terminal_is_rejected():
    client, db = app_client()
    payload = recommendation_payload()
    row = payload["rows"][0]
    row["terminal_label"] = "NO_PLAY"
    row["probability_publishable"] = True
    row["governed_prediction_id"] = "00000000-0000-0000-0000-000000000002"
    response = client.post("/record-recommendations", json=payload)
    assert response.status_code == 422
    assert db.tables["wow_recommendation_records"].rows == []


def test_extra_top_level_and_row_fields_are_rejected():
    client, db = app_client()
    payload = recommendation_payload()
    payload["can_execute"] = True
    response = client.post("/record-recommendations", json=payload)
    assert response.status_code == 422
    payload = recommendation_payload()
    payload["rows"][0]["can_execute"] = True
    response = client.post("/record-recommendations", json=payload)
    assert response.status_code == 422
    payload = recommendation_payload()
    payload["records"] = payload.pop("rows")
    response = client.post("/record-recommendations", json=payload)
    assert response.status_code == 422
    assert db.tables["wow_recommendation_records"].rows == []


def test_settlement_rejects_recommendation_envelope_as_wrong_contract():
    client, _ = app_client()
    recorded = client.post(
        "/record-recommendations", json=recommendation_payload()
    ).json()
    recommendation_id = recorded["recommendation_record_ids"][0]
    response = client.post(
        "/settle-recommendations",
        json={
            **recommendation_payload(),
            "rows": [
                {
                    "row_key": "fsu",
                    "sport": "NCAAF",
                    "event_id": "NCAAF:NMSU:FSU",
                    "event_start_time": recommendation_payload()["rows"][0]["event_start_time"],
                    "participant": "Florida State",
                    "selection": "Florida State to win",
                    "terminal_label": "MODEL_QUALIFIED_HOLD",
                }
            ],
        },
    )
    assert response.status_code == 422


def test_settlement_rejects_extra_field_and_unknown_outcome():
    client, _ = app_client()
    recorded = client.post(
        "/record-recommendations", json=recommendation_payload()
    ).json()
    recommendation_id = recorded["recommendation_record_ids"][0]
    base_row = {
        "recommendation_record_id": recommendation_id,
        "settled_at": datetime.now(timezone.utc).isoformat(),
        "settled_result": "WIN",
        "settlement_source": "KALSHI_SCREENSHOT",
        "position_reference": "POSITION-1",
        "position_structure": "SINGLE",
        "underlying_market_count": 1,
    }
    response = client.post(
        "/settle-recommendations",
        json={"rows": [{**base_row, "can_execute": True}]},
    )
    assert response.status_code == 422
    response = client.post(
        "/settle-recommendations",
        json={"rows": [{**base_row, "settled_result": "CANCELLED"}]},
    )
    assert response.status_code == 422


def test_duplicate_recommendation_write_is_idempotent_by_record_id():
    client, db = app_client()
    first = client.post("/record-recommendations", json=recommendation_payload())
    assert first.status_code == 200
    # The in-memory fake must reject a duplicate insert like the immutable ledger.
    original_insert = db.tables["wow_recommendation_records"].insert

    def reject_duplicate(rows):
        existing = {row["recommendation_record_id"] for row in db.tables["wow_recommendation_records"].rows}
        if any(row["recommendation_record_id"] in existing for row in rows):
            raise RuntimeError("duplicate key")
        return original_insert(rows)

    db.tables["wow_recommendation_records"].insert = reject_duplicate
    second = client.post("/record-recommendations", json=recommendation_payload())
    assert second.status_code == 200
    assert second.json()["recommendation_record_ids"] == first.json()["recommendation_record_ids"]
    assert len(db.tables["wow_recommendation_records"].rows) == 1


def test_settlement_rejects_mixed_or_mismatched_position_economics():
    client, _ = app_client()
    recorded = client.post(
        "/record-recommendations", json=recommendation_payload()
    ).json()
    recommendation_id = recorded["recommendation_record_ids"][0]
    payload = {
        "rows": [
            {
                "recommendation_record_id": recommendation_id,
                "settled_at": datetime.now(timezone.utc).isoformat(),
                "settled_result": "WIN",
                "settlement_source": "KALSHI_SCREENSHOT",
                "position_reference": "POSITION-1",
                "position_structure": "COMBO_ALL_OR_NOTHING",
                "underlying_market_count": 2,
                "profit_loss": 8.33,
            }
        ]
    }
    response = client.post("/settle-recommendations", json=payload)
    assert response.status_code == 422
