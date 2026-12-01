"""wow-engine test configuration.

Celery's task_always_eager makes apply_async() execute the task body
synchronously in-process instead of publishing to a broker — set globally
here for the default unit suite so tests cannot hang trying to reach a
real Redis broker that doesn't exist in this sandbox/CI environment. Tests
that specifically want to exercise durable queue/broker mechanics (late ACK,
worker restart, real retry timing) belong in
test_agent_runtime_postgres_integration.py, gated on
WOW_AGENT_RUNTIME_INTEGRATION=1 against a real ephemeral Postgres+Redis+
Celery worker (see that file and .github/workflows/wow-engine-verify.yml),
not this default in-process test run.
"""
import os

import pytest


@pytest.fixture(autouse=True, scope="session")
def _agent_runtime_celery_eager():
    from agent_runtime.queue import celery_app

    before = (celery_app.conf.task_always_eager, celery_app.conf.task_eager_propagates)
    eager = os.getenv("WOW_AGENT_RUNTIME_INTEGRATION") != "1"
    celery_app.conf.task_always_eager = eager
    celery_app.conf.task_eager_propagates = eager
    try:
        yield
    finally:
        celery_app.conf.task_always_eager, celery_app.conf.task_eager_propagates = before


@pytest.fixture(autouse=True)
def _rundown_snapshot_cache_isolation():
    """Keep the process-global TheRundown snapshot cache out of test coupling.

    The cache and its counters are deliberately process-scoped in production so
    one research run issues one provider request per sport/date. In a test run
    that same scope would let one test's stubbed payload satisfy the next test's
    fetch, so both are reset around every test.
    """
    from v17 import market_evidence_observability, rundown_snapshot_cache

    rundown_snapshot_cache.reset()
    market_evidence_observability.reset()
    yield
    rundown_snapshot_cache.reset()
    market_evidence_observability.reset()


@pytest.fixture(autouse=True)
def _discovery_source_env_isolation():
    """Stop one test's minted proxy token from becoming another test's live feed.

    The nightly Multi-Scout deliberately writes a freshly minted OIDC token into
    the process environment so its proxy calls can use it. Under pytest that
    write outlives the test, and the cross-sport discovery lane would then treat
    a stubbed token as a real credential and attempt outbound calls from
    unrelated tests. Snapshot and restore the credentials discovery reads.
    """
    import os

    names = ("WOW_GITHUB_OIDC_TOKEN", "WOW_ODDS_PROXY_ACTION_KEY")
    before = {name: os.environ.get(name) for name in names}
    yield
    for name, value in before.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def isolated_team_event_registry():
    """Keep the process-global team-event bridge registry out of test coupling.

    install_team_event_bridge_runtime() mutates TEAM_EVENT_BRIDGES, _INSTALLED and
    the base runtime's score entrypoint for the whole process. Snapshot and
    restore those three around every test so one installer-driven test cannot
    change what a later test sees. This restores the pre-test baseline; tests
    that need an empty registry should request clean_team_event_registry. The
    /health route overlay is not touched: this fixture never installs it.
    """
    from v17 import team_event_bridge_runtime as bridges

    bridges_before = dict(bridges.TEAM_EVENT_BRIDGES)
    installed_before = bridges._INSTALLED
    score_before = bridges._base_runtime.score_team_event_request
    try:
        yield bridges
    finally:
        bridges.TEAM_EVENT_BRIDGES.clear()
        bridges.TEAM_EVENT_BRIDGES.update(bridges_before)
        bridges._INSTALLED = installed_before
        bridges._base_runtime.score_team_event_request = score_before


@pytest.fixture
def clean_team_event_registry(isolated_team_event_registry):
    """Start a test from an empty bridge registry.

    The autouse fixture still restores the pre-test baseline afterward, so a
    test can inspect empty-state behavior without leaking that emptiness.
    """
    isolated_team_event_registry.TEAM_EVENT_BRIDGES.clear()
    yield isolated_team_event_registry
