"""Celery entrypoint that imports registered WOW Agent Runtime tasks.
Ported from PR #33 (feature/wow-agent-runtime-v1) during the convergence
pass. Run as: python -m celery -A agent_runtime.celery_app:celery_app worker.
"""
from celery.signals import worker_ready

from agent_runtime.queue import celery_app
from agent_runtime import runner as _runner  # noqa: F401
from agent_runtime import durable_runner as _durable_runner  # noqa: F401
from v17.engineering_auditor_worker import install_celery_worker_hooks
from v17.engineering_langgraph_runtime import (
    install_celery_worker_hooks as install_engineering_langgraph_hooks,
)

from v17.engineering_resident_supervisor import (install_celery_worker_hooks as install_resident_engineering_hooks)
from v17.runtime_binding_identity import log_runtime_binding_identity

import os

install_celery_worker_hooks()
install_engineering_langgraph_hooks()
install_resident_engineering_hooks()


def _worker_db_client():
    """Create the existing worker's Supabase client for one bounded identity read."""
    from supabase import create_client

    url = os.getenv("SUPABASE_URL", "")
    key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise RuntimeError("WORKER_DATABASE_CREDENTIAL_UNAVAILABLE")
    return create_client(url, key)


@worker_ready.connect(weak=False)
def _log_worker_runtime_binding_identity(**_kwargs: object) -> None:
    log_runtime_binding_identity(
        service=os.getenv("WOW_RUNTIME_SERVICE_NAME", "wow-agent-worker"),
        db_client_fn=_worker_db_client,
    )


__all__ = ["celery_app"]
