from pathlib import Path

import yaml
from openapi_spec_validator import validate_spec

from recommendation_ledger_api import (
    RecommendationBatch,
    RecommendationRow,
    SettlementBatch,
    SettlementRow,
)

SCHEMA_PATH = Path(__file__).with_name("openapi.wow-betting-engine.v17.yaml")


def _schema():
    return yaml.safe_load(SCHEMA_PATH.read_text())


def _required(model):
    return {name for name, field in model.model_fields.items() if field.is_required()}


def test_recommendation_and_settlement_routes_use_distinct_closed_schemas():
    schema = _schema()
    validate_spec(schema)
    paths = schema["paths"]

    record_ref = paths["/record-recommendations"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["$ref"]
    settle_ref = paths["/settle-recommendations"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["$ref"]

    assert record_ref == "#/components/schemas/RecommendationBatch"
    assert settle_ref == "#/components/schemas/RecommendationSettlementBatch"
    assert record_ref != settle_ref


def test_openapi_recommendation_schemas_match_server_models():
    schemas = _schema()["components"]["schemas"]
    batch = schemas["RecommendationBatch"]
    row = schemas["RecommendationRow"]

    assert batch["additionalProperties"] is False
    assert set(batch["required"]) == _required(RecommendationBatch)
    assert set(batch["properties"]) == set(RecommendationBatch.model_fields)
    assert batch["properties"]["rows"]["minItems"] == 1
    assert batch["properties"]["rows"]["maxItems"] == 50
    assert batch["properties"]["rows"]["items"]["$ref"] == (
        "#/components/schemas/RecommendationRow"
    )

    assert row["additionalProperties"] is False
    assert set(row["required"]) == _required(RecommendationRow)
    assert set(row["properties"]) == set(RecommendationRow.model_fields)
    assert row["properties"]["probability_publishable"]["default"] is False
    assert "can_execute" not in row["properties"]
    assert "can_execute" not in batch["properties"]


def test_openapi_settlement_schemas_match_server_models():
    schemas = _schema()["components"]["schemas"]
    batch = schemas["RecommendationSettlementBatch"]
    row = schemas["RecommendationSettlementRow"]

    assert batch["additionalProperties"] is False
    assert set(batch["required"]) == _required(SettlementBatch)
    assert set(batch["properties"]) == set(SettlementBatch.model_fields)
    assert batch["properties"]["rows"]["minItems"] == 1
    assert batch["properties"]["rows"]["maxItems"] == 50
    assert batch["properties"]["rows"]["items"]["$ref"] == (
        "#/components/schemas/RecommendationSettlementRow"
    )

    assert row["additionalProperties"] is False
    assert set(row["required"]) == _required(SettlementRow)
    assert set(row["properties"]) == set(SettlementRow.model_fields)
    assert row["properties"]["settled_result"]["enum"] == ["WIN", "LOSS", "PUSH", "VOID"]
    assert row["properties"]["underlying_market_count"]["minimum"] == 1
    assert "records" not in schemas["RecommendationBatch"]["properties"]
    assert "can_execute" not in row["properties"]
