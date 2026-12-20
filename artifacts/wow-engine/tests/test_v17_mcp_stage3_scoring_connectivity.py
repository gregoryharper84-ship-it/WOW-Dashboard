"""Stage 3 governed scoring connectivity validation.

Covers:
- the real registered plugin/allowlist boundary in the review-only Stage 3 SQL;
- reuse of the existing 31-operation WOW contract and 17-operation LLP separation;
- authentic fitted NFL and MLB prop execution from real artifact files;
- immutable pregame prediction-receipt reconciliation for those fitted outputs.

No production database, network, OAuth client or Render setting is touched.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from prop_calibration_adapters import register as register_calibration_adapter
from prop_discrete_engine import (
    clear_prop_calibration_adapters,
    score_discrete_prop_end_to_end,
)
from prop_distribution_contract import PropInferenceRequest
from prop_fitted_provider import clear_model_family_adapters
from prop_model_adapters import register as register_model_adapter
from v17.prediction_receipt_lookup_runtime import (
    PredictionReceiptLookupBatch,
    lookup_prediction_receipts,
)

ENGINE = Path(__file__).resolve().parents[1]
ROOT = ENGINE.parents[1]
WOW_SCHEMA = ENGINE / "v17" / "openapi.wow-betting-engine.v17.yaml"
LLP_SCHEMA = ENGINE / "v17" / "openapi.llp-team-engine.v17.yaml"
LLP_GATEWAY = ENGINE / "v17" / "supabase" / "functions" / "wow-llp-action-gateway" / "index.ts"
SQL_PATH = ENGINE / "v17" / "sql" / "20261218_v17_owner_scoring.sql"
MCP_SRC = ROOT / "artifacts" / "mcp-server" / "src"
NFL_ARTIFACT_PATH = ENGINE / "data" / "wow_nfl_prop_artifacts_v1.json"
MLB_ARTIFACT_PATH = ENGINE / "data" / "wow_mlb_pitcher_strikeouts_artifact_v1.json"


def test_stage3_sql_preserves_owner_scoped_grant_and_restricted_health_only():
    sql = SQL_PATH.read_text(encoding="utf-8").lower()
    assert "wow_private.wow_mcp_owner_scoring_hook" in sql
    assert "security invoker" in sql
    assert "security definer" not in sql
    assert "health_only constant text[] := array['wow.runtime.read']::text[]" in sql
    assert "'wow.predictions.score'" in sql and "'wow.predictions.read'" in sql
    assert "p.permissions = health_only" in sql
    assert "cardinality(p.permissions) = cardinality(owner_scoring)" in sql
    assert "p.permissions @> owner_scoring" in sql
    assert "p.permissions <@ owner_scoring" in sql
    assert "p.owner_subject::text = c->>'sub'" in sql
    assert "p.resource_audience = audience" in sql
    assert "p.enabled" in sql
    assert "event->>'user_id' = c->>'sub'" in sql
    assert "coalesce(event->>'client_id',c->>'client_id') = c->>'client_id'" in sql
    assert "nullif(c->>'session_id','') is not null" in sql
    assert "owner grant unavailable" in sql
    assert "revoke all on function wow_private.wow_mcp_owner_scoring_hook(jsonb) from public, anon, authenticated" in sql
    assert "grant execute on function wow_private.wow_mcp_owner_scoring_hook(jsonb) to supabase_auth_admin" in sql
    for forbidden in (
        "wow.daily.run",
        "wow.recommendations.write",
        "wow.settlements.write",
        "wow.wagers.execute",
        "wow.orders.submit",
    ):
        assert forbidden not in sql


def test_stage3_reuses_existing_31_operation_contract_and_llp_separation():
    wow = yaml.safe_load(WOW_SCHEMA.read_text(encoding="utf-8"))
    llp = yaml.safe_load(LLP_SCHEMA.read_text(encoding="utf-8"))
    render_origin = "https://wow-governed-probability-engine.onrender.com"
    supabase_origin = "https://iczfhsmjrrafhvcpmqhr.supabase.co"
    gateway_prefix = "/functions/v1/wow-llp-action-gateway"

    wow_operations = {
        operation["operationId"]
        for path_item in wow["paths"].values()
        for method, operation in path_item.items()
        if method.lower() in {"get", "post", "put", "patch", "delete"}
        and "operationId" in operation
    }
    assert wow["servers"] == [{"url": render_origin}]
    assert len(wow_operations) == 31
    assert wow["paths"]["/score-pick-request"]["post"]["operationId"] == "scoreWowPickRequest"
    assert wow["paths"]["/v17/prediction-receipts/lookup"]["post"]["operationId"] == "lookupWowV17PredictionReceipts"

    llp_operations = {
        operation["operationId"]
        for path_item in llp["paths"].values()
        for method, operation in path_item.items()
        if method.lower() in {"get", "post", "put", "patch", "delete"}
        and "operationId" in operation
    }
    assert llp["servers"] == [{"url": supabase_origin}]
    assert len(llp_operations) == 17
    assert all(path.startswith(gateway_prefix + "/") for path in llp["paths"])
    assert not any(path.endswith("/score-pick-request") or path.endswith("/score-prop") for path in llp["paths"])

    gateway_source = LLP_GATEWAY.read_text(encoding="utf-8")
    route_block = gateway_source.split("const ROUTES: Route[] = [", 1)[1].split("];", 1)[0]
    assert route_block.count("{ method:") == 17
    assert "score-pick-request" not in route_block
    assert "score-prop" not in route_block
    assert "LLP_GATEWAY_PATH_NOT_ALLOWED" in gateway_source

    contract = (MCP_SRC / "v17_contract.js").read_text(encoding="utf-8")
    assert 'scoreWowPickRequest: { method: "POST", path: "/score-pick-request", scope: "wow.predictions.score"' in contract
    assert 'lookupWowV17PredictionReceipts: { method: "POST", path: "/v17/prediction-receipts/lookup", scope: "wow.predictions.read"' in contract
    assert 'export const CAN_EXECUTE = false;' in contract
    assert 'export const TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER";' in contract
    assert "V17_OWNER_SCORING_TOOLS" in contract
    assert 'export const V17_HEALTH_TOOL_NAME = "getWowV17BackendHealth";' in contract
    scoring_tools = contract.split("export const V17_OWNER_SCORING_TOOLS = Object.freeze([", 1)[1].split("]);", 1)[0]
    assert "V17_HEALTH_TOOL_NAME" in scoring_tools
    assert set(re.findall(r'"([A-Za-z0-9]+)"', scoring_tools)) == {
        "scoreWowPickRequest",
        "lookupWowV17PredictionReceipts",
    }
    assert "V17_HEALTH_ONLY_SCOPES" in contract
    assert "V17_OWNER_SCORING_SCOPES" in contract


def setup_function():
    clear_model_family_adapters()
    clear_prop_calibration_adapters()
    register_model_adapter()
    register_calibration_adapter()


def teardown_function():
    clear_model_family_adapters()
    clear_prop_calibration_adapters()


def _rpc_payload(entry: dict[str, Any], *, provider_identity: str = "WOW_PROP_FITTED_MODEL_V1") -> dict[str, Any]:
    return {
        "ok": True,
        "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY",
        "artifact_id": f"stage3-{entry['stat_type'].lower()}",
        "provider_identity": provider_identity,
        "model_family": entry["model_family"],
        "model_artifact_version": entry["model_artifact_version"],
        "calibrator_version": entry["calibrator_version"],
        "sport": entry["sport"],
        "stat_type": entry["stat_type"],
        "feature_schema_version": entry["feature_schema_version"],
        "feature_transform_version": entry["feature_transform_version"],
        "specialist_version": entry["specialist_version"],
        "certification_id": entry.get("certification_id", "STAGE3-CERTIFIED"),
        "lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "training_dataset_hash": entry["training_dataset_hash"],
        "training_code_sha": entry["training_code_sha"],
        "artifact_checksum": "d" * 64,
        "artifact_format": "JSON_V1",
        "artifact_payload": entry["artifact_payload"] if "artifact_payload" in entry else entry,
        "supported_line_min": entry["supported_line_min"],
        "supported_line_max": entry["supported_line_max"],
        "training_rows": entry["training_rows"],
        "validation_metrics": entry["validation_metrics"],
        "probability_publishable": False,
        "can_execute": False,
    }


class _ArtifactClient:
    def __init__(self, payload: dict[str, Any]):
        self._payload = payload

    def rpc(self, name: str, params: dict[str, Any]):
        assert name == "wow_prop_certified_model_artifact"
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self._payload))


def _inference_request(
    *,
    event_id: str,
    sport: str,
    stat_type: str,
    source_snapshot_id: str,
) -> PropInferenceRequest:
    now = datetime.now(timezone.utc).isoformat()
    return PropInferenceRequest(
        event_id=event_id,
        player_id=f"stage3:{sport.lower()}:{stat_type.lower()}",
        sport=sport,
        league_season="2026",
        stat_type=stat_type,
        evidence_snapshot_id=source_snapshot_id,
        market_identity_id=f"{event_id}:{stat_type}:stage3",
        as_of_timestamp=now,
        request_id=f"stage3-{sport.lower()}-{stat_type.lower()}",
        feature_schema_version="PROP_FEATURES_V1",
    )


def _score_nfl_passing(entry: dict[str, Any], future_start: str) -> Any:
    source_snapshot_id = "55555555-5555-4555-8555-555555555555"
    return score_discrete_prop_end_to_end(
        client=_ArtifactClient(_rpc_payload(entry)),
        request=_inference_request(
            event_id="NFL:2026-12-20:BUF-KC",
            sport="NFL",
            stat_type="PASSING_YARDS",
            source_snapshot_id=source_snapshot_id,
        ),
        event_start_time=future_start,
        player="Josh Allen",
        line=100.5,
        direction="MORE",
        source_snapshot_id=source_snapshot_id,
        features={
            "game_log": [295, 310, 280, 325, 305, 290, 315, 285, 300, 320],
            "box_score_log": [{"opportunity": v} for v in (35, 38, 34, 40, 36, 35, 37, 34, 36, 39)],
        },
        seed=11,
        money_lane_status="PAYOUT_UNRESOLVED",
    )


def _score_mlb_strikeouts(trained: dict[str, Any], future_start: str) -> Any:
    source_snapshot_id = "66666666-6666-4666-8666-666666666666"
    return score_discrete_prop_end_to_end(
        client=_ArtifactClient(_rpc_payload(trained)),
        request=_inference_request(
            event_id="MLB:2026-12-20:NYY-BOS",
            sport="MLB",
            stat_type="PITCHER_STRIKEOUTS",
            source_snapshot_id=source_snapshot_id,
        ),
        event_start_time=future_start,
        player="Illustrative Starter",
        line=5.5,
        direction="MORE",
        source_snapshot_id=source_snapshot_id,
        features={
            "game_log": [6, 5, 7, 4, 6, 8, 5, 3, 6, 7],
            "box_score_log": [{"outs": o} for o in [18, 17, 19, 12, 18, 20, 17, 11, 18, 19]],
            "opponent_context": None,
        },
        seed=11,
        money_lane_status="PAYOUT_UNRESOLVED",
    )


class _Query:
    def __init__(self, rows: list[dict[str, Any]]):
        self.rows = list(rows)

    def select(self, _fields: str):
        return self

    def eq(self, field: str, value: Any):
        self.rows = [row for row in self.rows if row.get(field) == value]
        return self

    def gte(self, field: str, value: Any):
        self.rows = [row for row in self.rows if str(row.get(field)) >= str(value)]
        return self

    def lt(self, field: str, value: Any):
        self.rows = [row for row in self.rows if str(row.get(field)) < str(value)]
        return self

    def order(self, field: str, desc: bool = False):
        self.rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        return self

    def limit(self, count: int):
        self.rows = self.rows[:count]
        return self

    def execute(self):
        return SimpleNamespace(data=list(self.rows))


class _PredictionDb:
    def __init__(self, rows: list[dict[str, Any]]):
        self.rows = rows

    def table(self, name: str):
        assert name == "wow_predictions"
        return _Query(self.rows)


def _prediction_row(
    *,
    result: Any,
    prediction_id: str,
    event_id: str,
    player: str,
    source_snapshot_id: str,
    event_start: datetime,
    line: float,
) -> dict[str, Any]:
    row = result.row
    now = datetime.now(timezone.utc)
    return {
        "prediction_id": prediction_id,
        "created_at": (now - timedelta(minutes=2)).isoformat(),
        "event_id": event_id,
        "event_start_time": event_start.isoformat(),
        "model_timestamp": (now - timedelta(minutes=3)).isoformat(),
        "locked_at": (now - timedelta(minutes=2)).isoformat(),
        "player": player,
        "team": "TST",
        "opponent": "OPP",
        "sport": row.sport,
        "market_type": row.market_type,
        "stat_type": row.stat_type,
        "line": line,
        "direction": row.direction,
        "source_snapshot_id": source_snapshot_id,
        "raw_model_probability": row.raw_model_probability,
        "independent_model_probability": row.independent_model_probability,
        "calibrated_probability": row.calibrated_probability,
        "calibrated_probability_lower_bound": row.calibrated_probability_lower_bound,
        "calibrated_probability_upper_bound": row.calibrated_probability_upper_bound,
        "calibration_status": row.calibration_status,
        "calibration_method": row.calibration_method,
        "calibration_version": row.calibration_version,
        "probability_publishable": bool(row.probability_publishable),
        "probability_ceiling": row.probability_ceiling,
        "money_lane_status": "PAYOUT_UNRESOLVED",
        "data_gaps": list(row.data_gaps or []),
        "blockers": list(row.blockers or []),
    }


def test_authentic_fitted_nfl_and_mlb_execution_reconcile_immutable_receipts():
    nfl_entries = {
        str(item["stat_type"]): dict(item)
        for item in json.loads(NFL_ARTIFACT_PATH.read_text(encoding="utf-8"))
    }
    mlb_trained = json.loads(MLB_ARTIFACT_PATH.read_text(encoding="utf-8"))
    future_start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)
    future_start_text = future_start.isoformat()

    nfl = _score_nfl_passing(nfl_entries["PASSING_YARDS"], future_start_text)
    mlb = _score_mlb_strikeouts(mlb_trained, future_start_text)

    assert nfl.row.model_provider_identity == "WOW_PROP_FITTED_MODEL_V1"
    assert nfl.row.model_family == "NFL_PROP_ROLLING_FITTED_V1"
    assert 0.0 < nfl.row.raw_model_probability < 1.0
    assert 0.0 < nfl.row.calibrated_probability_lower_bound <= nfl.row.calibrated_probability < 1.0
    assert nfl.row.probability_publishable is True
    assert nfl.inference.distribution.can_execute is False

    assert mlb.row.model_provider_identity == "WOW_PROP_FITTED_MODEL_V1"
    assert mlb.row.model_family == "MLB_PITCHER_SO_FAILURE_PATH_NB_V1"
    assert 0.0 < mlb.row.raw_model_probability < 1.0
    assert 0.0 < mlb.row.calibrated_probability_lower_bound <= mlb.row.calibrated_probability < 1.0
    assert mlb.row.probability_publishable is True
    assert mlb.inference.distribution.can_execute is False

    nfl_prediction_id = "77777777-7777-4777-8777-777777777777"
    mlb_prediction_id = "88888888-8888-4888-8888-888888888888"
    nfl_row = _prediction_row(
        result=nfl,
        prediction_id=nfl_prediction_id,
        event_id="NFL:2026-12-20:BUF-KC",
        player="Josh Allen",
        source_snapshot_id=nfl.row.source_snapshot_id,
        event_start=future_start,
        line=100.5,
    )
    mlb_row = _prediction_row(
        result=mlb,
        prediction_id=mlb_prediction_id,
        event_id="MLB:2026-12-20:NYY-BOS",
        player="Illustrative Starter",
        source_snapshot_id=mlb.row.source_snapshot_id,
        event_start=future_start,
        line=5.5,
    )

    batch = PredictionReceiptLookupBatch.model_validate(
        {
            "request_id": "stage3-authentic-fitted-receipts",
            "rows": [
                {
                    "row_key": "nfl-passing-yards",
                    "prediction_id": nfl_prediction_id,
                    "event_id": "NFL:2026-12-20:BUF-KC",
                    "player": "Josh Allen",
                    "stat_type": "PASSING_YARDS",
                    "line": 100.5,
                    "direction": "MORE",
                },
                {
                    "row_key": "mlb-pitcher-strikeouts",
                    "event_id": "MLB:2026-12-20:NYY-BOS",
                    "sport": "MLB",
                    "player": "Illustrative Starter",
                    "stat_type": "PITCHER_STRIKEOUTS",
                    "line": 5.5,
                    "direction": "MORE",
                },
            ],
        }
    )
    result = lookup_prediction_receipts(_PredictionDb([nfl_row, mlb_row]), batch)

    assert result["rows_in"] == 2
    assert result["rows_matched"] == 2
    assert result["rows_blocked"] == 0
    assert result["reconciliation_pass"] is True
    assert result["can_execute"] is False
    by_key = {row["row_key"]: row for row in result["rows"]}
    for row_key, prediction_id, fitted_row in (
        ("nfl-passing-yards", nfl_prediction_id, nfl.row),
        ("mlb-pitcher-strikeouts", mlb_prediction_id, mlb.row),
    ):
        outcome = by_key[row_key]
        assert outcome["status"] == "MATCHED"
        assert outcome["code"] == "IMMUTABLE_PREGAME_PREDICTION_MATCHED"
        assert outcome["can_execute"] is False
        receipt = outcome["matches"][0]
        assert receipt["governed_prediction_id"] == prediction_id
        assert receipt["is_immutable_pregame"] is True
        assert receipt["can_execute"] is False
        assert receipt["calibrated_probability"] == pytest.approx(fitted_row.calibrated_probability)
        assert receipt["calibrated_lower_bound"] == pytest.approx(
            fitted_row.calibrated_probability_lower_bound
        )
        assert receipt["probability_publishable"] is True
