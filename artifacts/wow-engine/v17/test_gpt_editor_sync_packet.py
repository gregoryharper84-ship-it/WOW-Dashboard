from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "build_gpt_editor_sync_packet.py"
SCHEMA = Path(__file__).resolve().parent / "openapi.wow-betting-engine.v17.yaml"
spec = importlib.util.spec_from_file_location("gpt_editor_sync_packet", SCRIPT)
module = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def test_packet_matches_canonical_repository_bytes_and_stays_fail_closed():
    packet, manifest = module.build_packet()
    instructions = module.INSTRUCTIONS.read_bytes()
    addendum = module.PRIZEPICKS_ADDENDUM.read_bytes()
    schema = module.ACTION_SCHEMA.read_bytes()

    assert packet == instructions.rstrip() + b"\n"
    assert manifest["canonical_instructions_sha256"] == hashlib.sha256(instructions).hexdigest()
    assert manifest["prizepicks_addendum_sha256"] == hashlib.sha256(addendum).hexdigest()
    assert manifest["action_schema_sha256"] == hashlib.sha256(schema).hexdigest()
    assert manifest["editor_instruction_packet_sha256"] == hashlib.sha256(packet).hexdigest()
    assert manifest["combined_editor_packet_sha256"] == hashlib.sha256(packet).hexdigest()
    assert manifest["editor_update_required"] is True
    assert manifest["live_editor_verified"] is False
    assert manifest["can_execute"] is False
    assert manifest["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert manifest["contract"] == "WOW_V17_GPT_EDITOR_SYNC_PACKET_V3"


def test_editor_packet_has_safe_utf8_margin_and_addendum_moves_to_knowledge():
    packet, manifest = module.build_packet()
    text = packet.decode("utf-8")
    addendum_text = module.PRIZEPICKS_ADDENDUM.read_text(encoding="utf-8")

    assert len(text) <= module.EDITOR_INSTRUCTION_CHAR_LIMIT == 8000
    assert len(packet) <= module.EDITOR_INSTRUCTION_BYTE_SAFETY_LIMIT == 7500
    assert manifest["editor_instruction_char_count"] <= manifest["editor_instruction_char_limit"] == 8000
    assert manifest["editor_instruction_byte_count"] <= manifest["editor_instruction_byte_safety_limit"] == 7500
    assert manifest["prizepicks_addendum_installation_surface"] == "KNOWLEDGE_FILE"
    assert manifest["prizepicks_knowledge_output_file"] == module.PRIZEPICKS_KNOWLEDGE_FILENAME
    assert "ATTACH_PRIZEPICKS_ADDENDUM_AS_KNOWLEDGE_FILE" in manifest["acceptance_required"]

    for token in module.REQUIRED_EDITOR_TOKENS:
        assert token in text
    for token in module.REQUIRED_PRIZEPICKS_TOKENS:
        assert token in addendum_text
        assert token in manifest["required_prizepicks_tokens"]

    assert "PRIZEPICKS BOARD-TO-SLIPS — V17 LIVE HOST ADDENDUM" not in text


def test_packet_contains_single_domain_action_contract_without_secrets():
    packet, manifest = module.build_packet()
    text = packet.decode("utf-8")
    schema_text = module.ACTION_SCHEMA.read_text(encoding="utf-8")

    for operation in module.REQUIRED_OPERATIONS:
        assert operation in schema_text
        assert operation in manifest["required_operations"]

    # Keep this dedicated sync workflow dependency-free. Full YAML/OpenAPI
    # validation runs in the protected backend regression suite.
    assert schema_text.count("operationId:") == module.REQUIRED_OPERATION_COUNT == 31
    assert manifest["action_operation_count"] == 31
    assert manifest["action_schema_installation_surface"] == "SINGLE_CUSTOM_ACTION_DOMAIN"
    assert manifest["action_schema_domain"] == "wow-governed-probability-engine.onrender.com"
    assert manifest["run_control_installation_surface"] == "MERGED_INTO_CANONICAL_ACTION_SCHEMA"
    assert "IMPORT_SINGLE_CANONICAL_ACTION_SCHEMA_WITH_31_OPERATIONS" in manifest["acceptance_required"]
    assert "FRESH_CHAT_SUBMIT_AND_POLL_DURABLE_WOW_V17_DAILY_SNAPSHOT" in manifest["acceptance_required"]
    assert "scoreWowTeamEventRequest" in manifest["required_operations"]
    assert "FRESH_CHAT_SCORE_WOW_TEAM_EVENT_BATCH" in manifest["acceptance_required"]
    assert "FRESH_CHAT_SCORE_WOW_V17_SPREAD_FORWARD_SHADOW" in manifest["acceptance_required"]
    assert "FRESH_CHAT_SUBMIT_AND_POLL_DURABLE_WOW_V17_NFL_PICKEM_BOARD" in manifest["acceptance_required"]

    assert "WOW_ACTION_API_KEY=" not in text
    assert "Bearer sk-" not in text
    assert "API_KEY_TO_BEARER_EXISTING_WOW_ACTION_API_KEY__SECRET_NOT_INCLUDED" == manifest["authentication_contract"]


def test_editor_sync_docs_match_the_current_29_operation_schema_and_gateway_boundary():
    """Keep editor-sync documentation aligned with the canonical 29-operation schema."""
    sync_doc = (module.ENGINE / "V17_CUSTOM_GPT_EDITOR_SYNC.md").read_text(encoding="utf-8")
    attestation = (module.ACTION_SCHEMA.parent / "WOW_BETTING_ENGINE_EDITOR_ATTESTATION.md").read_text(encoding="utf-8")
    subset_schema = (module.ENGINE / "openapi.pick-request-action.yaml").read_text(encoding="utf-8")

    assert "canonical Action operation count is not exactly **29**" in sync_doc
    assert "exposes all **29** WOW operations" in sync_doc
    assert "single canonical 29-operation Action schema" in sync_doc
    assert "SINGLE_DOMAIN_SINGLE_ACTION_SET_29_OPERATIONS" in attestation
    assert "exact 29-operation Action surface" in attestation
    assert "single canonical 29-operation WOW Action schema" in attestation
    assert "LLP_GATEWAY_PATH_NOT_ALLOWED" in sync_doc
    assert "x-wow-gateway: supabase-edge" in sync_doc
    assert "Vercel platform 404" in sync_doc
    assert "do not attribute the handler" in sync_doc
    assert "four-operation subset" in sync_doc
    assert subset_schema.count("operationId:") == 4
    assert module.ACTION_SCHEMA.read_text(encoding="utf-8").count("operationId:") == 29


def test_spread_forward_shadow_action_is_closed_ncaaf_only_and_research_only():
    schema_text = SCHEMA.read_text(encoding="utf-8")

    route_start = schema_text.index("  /internal/v17/spread-forward-shadow:\n")
    route_end = schema_text.index("  /v17/prediction-receipts/lookup:\n", route_start)
    route = schema_text[route_start:route_end]

    assert "operationId: scoreWowV17SpreadForwardShadow" in route
    assert "x-openai-isConsequential: false" in route
    assert "Research-only NCAAF exact-line spread forward shadow" in route
    assert "security: [{actionBearer: []}]" in route
    assert "schema: {$ref: '#/components/schemas/SpreadForwardShadowRequest'}" in route

    request_start = schema_text.index("    SpreadForwardShadowRequest:\n")
    request_end = schema_text.index("    RecommendationBatch:\n", request_start)
    request = schema_text[request_start:request_end]

    assert "additionalProperties: false" in request
    assert (
        "required: [sport, event_id, event_start_time, home_team, away_team, home_spread, season]"
        in request
    )
    assert "sport: {type: string, enum: [NCAAF]}" in request
    assert "event_start_time: {type: string, format: date-time}" in request
    assert "home_spread: {type: number, exclusiveMinimum: -100, exclusiveMaximum: 100}" in request
    assert "season: {type: integer, minimum: 2000, maximum: 2100}" in request


def test_nfl_spread_and_mlb_run_line_actions_are_exposed_research_only():
    schema_text = SCHEMA.read_text(encoding="utf-8")

    nfl_start = schema_text.index("  /internal/v17/nfl-spread-forward-shadow:\n")
    mlb_start = schema_text.index("  /internal/v17/mlb-run-line-forward-shadow:\n", nfl_start)
    lookup_start = schema_text.index("  /v17/prediction-receipts/lookup:\n", mlb_start)
    nfl_route = schema_text[nfl_start:mlb_start]
    mlb_route = schema_text[mlb_start:lookup_start]

    assert "operationId: scoreWowV17NFLSpreadForwardShadow" in nfl_route
    assert "x-openai-isConsequential: false" in nfl_route
    assert "schema: {$ref: '#/components/schemas/NFLSpreadForwardShadowRequest'}" in nfl_route
    assert "Does not certify, promote, publish, rank" in nfl_route

    assert "operationId: scoreWowV17MLBRunLineForwardShadow" in mlb_route
    assert "x-openai-isConsequential: false" in mlb_route
    assert "schema: {$ref: '#/components/schemas/MLBRunLineForwardShadowRequest'}" in mlb_route
    assert "no market-probability" in mlb_route

    nfl_request_start = schema_text.index("    NFLSpreadForwardShadowRequest:\n")
    mlb_request_start = schema_text.index("    MLBRunLineForwardShadowRequest:\n", nfl_request_start)
    rec_start = schema_text.index("    RecommendationBatch:\n", mlb_request_start)
    nfl_request = schema_text[nfl_request_start:mlb_request_start]
    mlb_request = schema_text[mlb_request_start:rec_start]

    assert "additionalProperties: false" in nfl_request
    assert "required: [sport, event_id, event_start_time, home_team, away_team, home_spread]" in nfl_request
    assert "sport: {type: string, enum: [NFL]}" in nfl_request
    assert "home_spread: {type: number, exclusiveMinimum: -30, exclusiveMaximum: 30}" in nfl_request

    assert "additionalProperties: false" in mlb_request
    assert "required: [sport, score_snapshot_id, home_run_line]" in mlb_request
    assert "sport: {type: string, enum: [MLB]}" in mlb_request
    assert "home_run_line: {type: number, exclusiveMinimum: -10, exclusiveMaximum: 10}" in mlb_request

    assert "FRESH_CHAT_SCORE_WOW_V17_NFL_SPREAD_FORWARD_SHADOW" in module.build_packet()[1]["acceptance_required"]
    assert "FRESH_CHAT_SCORE_WOW_V17_MLB_RUN_LINE_FORWARD_SHADOW" in module.build_packet()[1]["acceptance_required"]


def test_nfl_pickem_action_uses_durable_submit_poll_in_single_canonical_domain():
    schema_text = SCHEMA.read_text(encoding="utf-8")

    assert "  /v17/nfl-pickem-board:\n" not in schema_text

    submit_start = schema_text.index("  /v17/nfl-pickem-submit:\n")
    poll_start = schema_text.index("  /v17/nfl-pickem-run/{run_id}:\n", submit_start)
    score_start = schema_text.index("  /score-pick-request:\n", poll_start)
    submit = schema_text[submit_start:poll_start]
    poll = schema_text[poll_start:score_start]

    assert "operationId: submitWowV17NFLPickemBoard" in submit
    assert "x-openai-isConsequential: false" in submit
    assert "security: [{actionBearer: []}]" in submit
    assert "schema: {$ref: '#/components/schemas/AsyncNFLPickemSubmitRequest'}" in submit
    assert "can_execute remains false" in submit

    assert "operationId: getWowV17NFLPickemRun" in poll
    assert "x-openai-isConsequential: false" in poll
    assert "security: [{actionBearer: []}]" in poll
    assert "name: run_id" in poll

    request_start = schema_text.index("    AsyncNFLPickemSubmitRequest:\n")
    request_end = schema_text.index("    NFLPickemBoardRequest:\n", request_start)
    request = schema_text[request_start:request_end]
    assert "additionalProperties: false" in request
    assert "required: [requested_slate_dates]" not in request
    assert "requested_season: {type: [integer, 'null'], minimum: 2000, maximum: 2100}" in request
    assert "requested_week: {type: [integer, 'null'], minimum: 1, maximum: 18}" in request
    assert "maxItems: 7" in request
    assert "enum: [MAX_EXPECTED_CORRECT]" in request
    assert "idempotency_key: {type: [string, 'null'], minLength: 8, maxLength: 128}" in request


def test_packet_is_deterministic_for_same_repository_content():
    packet_a, manifest_a = module.build_packet()
    packet_b, manifest_b = module.build_packet()
    assert packet_a == packet_b
    assert manifest_a == manifest_b

def test_research_fallback_actions_are_authenticated_non_predictive_and_contained_in_single_schema():
    text = SCHEMA.read_text(encoding="utf-8")
    first = text.index("  /v17/research/web-intelligence-fallback:\n")
    second = text.index("  /v17/research/web-intelligence-fallback/from-scout:\n", first)
    end = text.index("  /internal/v17/spread-forward-shadow:\n", second)
    routes = text[first:end]
    assert "operationId: scoreV17WebIntelligenceResearchFallback" in routes
    assert "operationId: scoreV17MultiSportResearchFromScoutEvidence" in routes
    assert routes.count("security: [{actionBearer: []}]") == 2
    assert routes.count("x-openai-isConsequential: false") == 2
    assert "research_score is NOT a sporting probability" in routes
    assert "No web fetching" in routes
    assert "WebIntelligenceResearchRequest:" in text
    assert "WebIntelligenceScoutRequest:" in text
    assert "additionalProperties: false" in text
    assert "FRESH_CHAT_SCOUT_RESEARCH_FALLBACK_FAIL_CLOSED" in module.build_packet()[1]["acceptance_required"]



def test_cli_packages_governance_knowledge_with_three_tier_acceptance(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--output-dir", str(tmp_path)])
    module.main()

    manifest = json.loads((tmp_path / "WOW_V17_GPT_EDITOR_SYNC_MANIFEST.json").read_text())
    packaged = (tmp_path / manifest["governance_knowledge_output_file"]).read_bytes()
    assert packaged == module.GOVERNANCE_KNOWLEDGE.read_bytes()
    assert manifest["governance_knowledge_sha256"] == hashlib.sha256(packaged).hexdigest()
    assert "ATTACH_CANONICAL_GOVERNANCE_KNOWLEDGE_FILE" in manifest["acceptance_required"]
    assert "FRESH_CHAT_VERIFY_THREE_SELECTION_EVIDENCE_TIERS_AND_NO_RESEARCH_SLIPS" in manifest["acceptance_required"]
