"""Pin required PostgreSQL CI services to a working official image source.

Incidents: #1388 and #1688. Public ECR returned toomanyrequests/Data limit exceeded.
#1693: Docker Hub token 429; use an authenticated private GHCR mirror of the
verified official PostgreSQL 16 OCI index (bootstrap run 49901486035).
Only the distribution registry changes, not PostgreSQL major version,
job matrices, test selection, authorization checks, or protected summaries.
"""
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
OFFICIAL_IMAGE = (
    "ghcr.io/gregoryharper84-ship-it/wow-ci-postgres@"
    "sha256:a58e0deb74f7f4e9241cabc21dc18b9ba9d1e6d311fe099edbfd52fc8692c811"
)
MIRROR_CREDENTIALS = {
    "username": "${{ github.actor }}",
    "password": "${{ secrets.GITHUB_TOKEN }}",
}


def test_all_required_postgres_services_use_verified_official_image():
    expected = {
        ".github/workflows/wow-verify.yml": 3,
        ".github/workflows/wow-engine-verify.yml": 5,
    }
    for relative, required in expected.items():
        workflow = yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))
        jobs = workflow["jobs"]
        service_jobs = [job for job in jobs.values()
                        if isinstance(job, dict)
                        and isinstance(job.get("services"), dict)
                        and "postgres" in job["services"]]
        assert len(service_jobs) == required, (relative, len(service_jobs))
        if relative == ".github/workflows/wow-engine-verify.yml":
            # The NBA calibrator job is an *additional mandatory* isolated DB
            # proof, never a replacement for Agent Runtime or backend shards.
            assert {"regression-shards", "agent-runtime-integration",
                    "nba-calibrator-db-contract",
                    "nba-shadow-receipt-db-contract",
                    "scoped-probability-lane-db-contract"}.issubset(jobs)
            nba = jobs["nba-calibrator-db-contract"]
            assert nba["services"]["postgres"]["image"] == OFFICIAL_IMAGE
            assert "nba-calibrator-db-contract" in jobs["governed-probability-backend"]["needs"]
            run_steps = [str(step.get("run") or "") for step in nba["steps"]
                         if isinstance(step, dict)]
            assert any("NBA_CALIBRATOR_DB_CONTRACT_VERIFIED" in step for step in run_steps)
            assert any("if total < 19 or skipped or failures or errors" in step
                       for step in run_steps)
            # The NBA shadow-receipt contract is also mandatory. Keep the
            # zero-skip real PostgreSQL proof and aggregate dependency.
            shadow = jobs["nba-shadow-receipt-db-contract"]
            assert shadow["services"]["postgres"]["image"] == OFFICIAL_IMAGE
            assert "nba-shadow-receipt-db-contract" in jobs["governed-probability-backend"]["needs"]
            shadow_steps = [str(step.get("run") or "") for step in shadow["steps"]
                            if isinstance(step, dict)]
            assert any("NBA_SHADOW_DB_CONTRACT_VERIFIED" in step for step in shadow_steps)
            assert any("if total < 9 or skipped or failures or errors" in step
                       for step in shadow_steps)
            # The scoped probability lane contract is the fifth mandatory
            # real PostgreSQL proof. Keep its zero-skip proof and aggregate
            # dependency alongside the existing contracts.
            scoped = jobs["scoped-probability-lane-db-contract"]
            assert scoped["services"]["postgres"]["image"] == OFFICIAL_IMAGE
            assert "scoped-probability-lane-db-contract" in jobs["governed-probability-backend"]["needs"]
            scoped_steps = [str(step.get("run") or "") for step in scoped["steps"]
                            if isinstance(step, dict)]
            assert any("PROBABILITY_LANE_RECEIPT" in step for step in scoped_steps)
            assert any("if total < 3 or skipped or failures or errors" in step
                       for step in scoped_steps)
        for job in service_jobs:
            service = job["services"]["postgres"]
            assert service["image"] == OFFICIAL_IMAGE
            assert service["credentials"] == MIRROR_CREDENTIALS
            assert workflow["permissions"]["packages"] == "read"
            assert service["env"]["POSTGRES_USER"]
            assert service["env"]["POSTGRES_DB"]
            assert service["env"]["POSTGRES_PASSWORD"]
            assert "pg_isready" in service["options"]
            assert job.get("steps"), "No test steps remain"
        text = (ROOT / relative).read_text()
        assert "image: public.ecr.aws/docker/library/postgres:16" not in text


def test_ci_image_source_does_not_remove_protected_aggregate_gates():
    verify = yaml.safe_load((ROOT / ".github/workflows/wow-verify.yml").read_text())
    engine = yaml.safe_load((ROOT / ".github/workflows/wow-engine-verify.yml").read_text())
    assert "required-three" in " ".join(verify["jobs"])
    assert "governed" in " ".join(engine["jobs"])
    assert any("needs:" in line for line in (ROOT / ".github/workflows/wow-verify.yml").read_text().splitlines())
    assert any("needs:" in line for line in (ROOT / ".github/workflows/wow-engine-verify.yml").read_text().splitlines())
