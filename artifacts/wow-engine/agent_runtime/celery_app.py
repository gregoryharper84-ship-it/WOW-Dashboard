"""Celery entrypoint that imports registered WOW Agent Runtime tasks.
Ported from PR #33 (feature/wow-agent-runtime-v1) during the convergence
pass. Run as: python -m celery -A agent_runtime.celery_app:celery_app worker.
"""
import os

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

install_celery_worker_hooks()
install_engineering_langgraph_hooks()
install_resident_engineering_hooks()

# Publish the worker's sanitized database binding so it can be compared with the
# web service. A worker that is silently bound to the validation project must be
# visible in its own startup log, not inferred from request traces. Connect to the
# worker-ready signal so ordinary Celery CLI imports do not emit a false startup.
@worker_ready.connect(weak=False)
def _log_worker_runtime_binding_identity(**_kwargs: object) -> None:
    log_runtime_binding_identity(
        service=os.getenv("WOW_RUNTIME_SERVICE_NAME", "wow-agent-worker"),
    )

__all__ = ["celery_app"]
