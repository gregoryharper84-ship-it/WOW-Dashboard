"""Keep hosted verification CI service pulls off the anonymous Docker Hub path.

Source-only: test coverage and service versions remain unchanged.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PG = "public.ecr.aws/docker/library/postgres:16"
REDIS = "public.ecr.aws/docker/library/redis:7-alpine"
POSTGREST = ("ghcr.io/supabase/postgrest:v12.2.3@"
             "sha256:729bf65c733b73f5b52777f0e4b853f22ed73aa67a22d38269d289779b0a8401")


def _workflow(name):
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def test_verification_workflows_use_official_postgres_registry_mirror():
    for path, n in (("wow-verify.yml", 3), ("wow-engine-verify.yml", 5)):
        source = _workflow(path)
        assert source.count("image: " + PG) == n, path
        assert "image: postgres:16" not in source, path
        assert "5432:5432" in source, path


def test_engine_workflow_uses_official_redis_registry_mirror():
    source = _workflow("wow-engine-verify.yml")
    assert source.count("image: " + REDIS) == 2
    assert "image: redis:7-alpine" not in source
    assert "redis-cli ping" in source
    assert "6379:6379" in source


def test_postgrest_pinned_same_release_from_ghcr():
    source = _workflow("wow-engine-verify.yml")
    assert source.count("image: " + POSTGREST) == 2
    assert "image: postgrest/postgrest:v12.2.3" not in source
    assert "PGRST_DB_URI:" in source
    assert "PGRST_DB_SCHEMAS:" in source
