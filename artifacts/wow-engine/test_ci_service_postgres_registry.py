"""Protected service registry contract: preserve historic ECR throttle guard."""
from pathlib import Path
from collections import Counter
import yaml

ROOT=Path(__file__).resolve().parents[2]
IMAGES={
    "postgres":"ghcr.io/gregoryharper84-ship-it/wow-ci-postgres@sha256:a58e0deb74f7f4e9241cabc21dc18b9ba9d1e6d311fe099edbfd52fc8692c811",
    "redis":"ghcr.io/gregoryharper84-ship-it/wow-ci-redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe",
    "postgrest":"ghcr.io/supabase/postgrest:v12.2.3@sha256:729bf65c733b73f5b52777f0e4b853f22ed73aa67a22d38269d289779b0a8401",
}
COUNTS={"wow-verify.yml":{"postgres":3},"wow-engine-verify.yml":{"postgres":5,"redis":2,"postgrest":2}}

def workflows():
    for name,counts in COUNTS.items():
        source=(ROOT/".github"/"workflows"/name).read_text()
        yield name, yaml.safe_load(source),counts

def test_all_verification_service_images_pinned_and_complete():
    for name,doc,counts in workflows():
        actual=Counter()
        for job in doc["jobs"].values():
            for service,config in job.get("services",{}).items():
                if service not in IMAGES: continue
                actual[service]+=1
                assert config["image"]==IMAGES[service], name
        assert actual==counts

def test_private_mirrors_use_read_only_ephemeral_token():
    for _,doc,_ in workflows():
        assert doc["permissions"]=={"contents":"read","packages":"read"}
        for job in doc["jobs"].values():
            for service,config in job.get("services",{}).items():
                if service in ("postgres","redis"):
                    assert config["credentials"]=={
                        "username":"${{ github.actor }}","password":"${{ secrets.GITHUB_TOKEN }}"}
                elif service=="postgrest":
                    assert "credentials" not in config

def test_existing_quota_guard_excludes_both_anonymous_registries():
    for _,doc,_ in workflows():
        for job in doc["jobs"].values():
            for service,config in job.get("services",{}).items():
                if service in IMAGES:
                    assert not config["image"].startswith(("public.ecr.aws/","docker.io/"))
                    assert config["image"] not in ("postgres:16","redis:7-alpine","postgrest/postgrest:v12.2.3")
