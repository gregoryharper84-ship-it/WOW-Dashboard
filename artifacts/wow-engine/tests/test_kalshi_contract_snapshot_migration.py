from pathlib import Path


ENGINE = Path(__file__).resolve().parents[1]
MIGRATION = ENGINE / "migrations" / "20261223_kalshi_contract_snapshot_identity.sql"
RUNTIME = ENGINE / "pick_request_runtime_core.py"
ACTION_SCHEMA = ENGINE / "openapi.pick-request-action.yaml"
V17_SCHEMA = ENGINE / "v17" / "openapi.wow-betting-engine.v17.yaml"
MCP_SCHEMA = ENGINE.parent / "mcp-server" / "src" / "v17_contract.js"


def test_migration_adds_and_reads_exact_kalshi_contract_identity():
    sql = MIGRATION.read_text()
    assert "add column if not exists kalshi_contract_identity jsonb" in sql.lower()
    assert "'kalshi_contract_identity', v_row.kalshi_contract_identity" in sql.lower()
    assert "probability_publishable', false" in sql.lower()
    assert "can_execute', false" in sql.lower()
    assert "revoke all on function public.wow_prop_evidence_snapshot" in sql.lower()
    assert "grant execute on function public.wow_prop_evidence_snapshot" in sql.lower()


def test_runtime_fingerprints_and_persists_contract_identity():
    source = RUNTIME.read_text()
    assert 'fingerprint_input["kalshi_contract_identity"] = kalshi_contract_snapshot' in source
    assert 'persisted["kalshi_contract_identity"] = kalshi_contract_snapshot' in source
    assert 'raise ValueError("KALSHI_CONTRACT_IDENTITY_REQUIRED")' in source
    assert 'raise ValueError("KALSHI_CONTRACT_IDENTITY_MISMATCH")' in source


def test_all_canonical_action_schemas_expose_typed_contract_identity():
    for path in (ACTION_SCHEMA, V17_SCHEMA, MCP_SCHEMA):
        source = path.read_text()
        assert "kalshi_contract_identity" in source
        assert "source_captured_at" in source
        assert "KALSHI" not in source or "kalshi_contract_identity" in source
