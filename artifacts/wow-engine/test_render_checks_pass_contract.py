from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_render_web_native_auto_deploy_is_off_and_worker_remains_checks_pass():
    workflow_text = (ROOT / ".github/workflows/wow-engine-verify.yml").read_text()
    assert "pull_request:\n    branches: [main]" in workflow_text
    assert "push:\n    branches: [main]" in workflow_text

    render = yaml.safe_load((ROOT / "render.yaml").read_text())
    services = {item["name"]: item for item in render["services"]}
    production = services["wow-governed-probability-engine"]
    worker = services["wow-agent-worker"]

    assert production["plan"] == "1c-2g"
    assert production["autoDeployTrigger"] == "off"
    assert worker["autoDeployTrigger"] == "checksPass"

    controller = yaml.safe_load(
        (ROOT / ".github/workflows/wow-v17-render-production-deploy.yml").read_text()
    )
    assert controller["jobs"]["deploy-production"]["environment"] == "wow-release"

    env = {item["key"]: item for item in production["envVars"]}
    assert env["WOW_CAN_EXECUTE"]["value"] == "false"
    assert env["WOW_DRY_RUN_ONLY"]["value"] == "true"
