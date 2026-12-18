"""Optional V17 production observability with strict safety defaults.

Telemetry is disabled when SENTRY_DSN is absent. Enabling it never changes
scoring, model selection, terminal labels, or execution authority.

The accepted production entrypoint calls this initializer once before routes are
served. V17 bridge registration/health is bootstrapped before the optional
telemetry branch, while the public observability return contract stays unchanged.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import Depends

from v17.action_invocation_telemetry import install_action_invocation_middleware
from v17.interactive_latency_telemetry import (
    install_interactive_latency_diagnostics_route,
    install_interactive_latency_middleware,
)
from v17.interactive_pick_hydration import schedule_interactive_pick_hydration_install
from v17.interactive_pick_parallel import schedule_interactive_pick_parallel_install
from v17.interactive_team_event_io import install_interactive_team_event_io
from v17.interactive_team_event_latency import install_interactive_team_event_latency
from v17.nfl_prop_memory_safety import install_nfl_prop_memory_safety
from v17.pick_request_durable_job_queue_installer import schedule_durable_pick_job_queue
from v17.pick_request_run_control import schedule_pick_request_run_control_install
from v17.pick_request_run_control_hardening import install_pick_request_run_control_hardening
from v17.pick_request_state_hooks import install_pick_request_state_hooks
from v17.pick_request_state_reliability_patch import (
    install_pick_request_state_reliability_patch,
)
from v17.pick_request_state_runtime import schedule_pick_request_state_install
from v17.scout_handoff_queue_installer import schedule_scout_handoff_queue
from v17.posthog_observability import initialize_posthog_observability

_LOGGER = logging.getLogger("wow.v17.observability")


def initialize_observability() -> dict[str, Any]:
    from v17.team_event_bridge_runtime import install_team_event_bridge_runtime
    from v17.multisport_team_event_bridges import install_multisport_team_event_bridges
    from v17.all_sport_capability_readiness import (
        install_all_sport_capability_readiness,
    )
    from v17.team_event_recoverable_hold_overlay import (
        install_team_event_recoverable_hold_overlay,
    )
    from v17.universal_team_event_governance import install_universal_team_event_governance
    from v17.team_event_sport_parity import (
        install_cross_sport_discovery_evidence_handoff,
        install_team_event_sport_parity,
    )
    from v17.sep21_orchestration_integrity_repair import (
        install_sep21_orchestration_integrity_repairs,
    )
    from v17.cross_sport_acquisition_fairness import (
        install_cross_sport_acquisition_fairness,
    )
    from v17.cross_sport_resilience_overlay import install_cross_sport_resilience
    from v17.full_slate_exact_once import install_full_slate_exact_once
    from v17.quota_aware_degraded_discovery import (
        install_quota_aware_degraded_discovery,
    )
    from v17.scout_internal_service_auth import install_scout_internal_service_auth

    install_scout_internal_service_auth()
    install_team_event_bridge_runtime()
    install_multisport_team_event_bridges()
    # Registration/certification identity is not enough to advertise a fully
    # autonomous production lane. Bind the same operational readiness contract
    # across all twelve sports before parity captures bridge health.
    install_all_sport_capability_readiness()
    # Recoverable pregame input gaps remain durable candidate states rather than
    # being described as dead/removed rows. This adds metadata only; it never
    # manufactures a probability package or rank eligibility.
    install_team_event_recoverable_hold_overlay()
    install_universal_team_event_governance()
    # Parity must be the outer orchestration wrapper: every cataloged sport gets
    # the same discovery/evidence/model/governance accounting shape, while the
    # exact sport bridge keeps ownership of its fitted probability and inputs.
    install_team_event_sport_parity()
    install_cross_sport_discovery_evidence_handoff()
    install_sep21_orchestration_integrity_repairs()
    # Acquisition opportunity is also a parity requirement: one slow family may
    # not spend another configured sport's discovery budget. This installer is
    # orchestration-only and leaves model/calibration/reducer ownership intact.
    install_cross_sport_acquisition_fairness()
    # Resilience stays outside probability ownership: schedule discovery can use
    # research-only ESPN identity, scorer work is bounded/fair across sports, and
    # all unscored discovered rows remain explicit typed terminal holds.
    install_cross_sport_resilience()
    # For FULL moneyline runs the model-invocation ceiling is a per-batch safety
    # limit, never a terminal slate cap. Exhaust the immutable discovered board
    # through sequential bounded batches before publication/reconciliation.
    install_full_slate_exact_once()
    # Quota-aware acquisition must be outermost: it meters the final paid-source
    # surfaces, reuses the existing free schedule-first path, and preserves public
    # scoreboard IDs as aliases until canonical identity is independently proven.
    install_quota_aware_degraded_discovery()

    try:
        # Install before any interactive prop request can retain the heavyweight
        # full-season list[dict] nflverse cache in the 512 MiB web process.
        install_nfl_prop_memory_safety()
    except Exception:
        pass

    try:
        install_interactive_team_event_latency()
    except Exception:
        pass

    try:
        import api_prod_market_acceptance as _accepted_base
        from v17.diagnostic_probe_load_shedding import (
            install_diagnostic_probe_load_shedding,
        )
        from v17.llp_v17_1_shadow_status_route import install_llp_shadow_status_route
        from v17.nfl_prop_identity_boundary import (
            schedule_nfl_prop_identity_boundary,
        )
        from v17.team_event_governance_parity_route import (
            install_team_event_governance_parity_route,
        )

        install_team_event_governance_parity_route(
            market_api=_accepted_base.market_api,
        )
        # This status route is independent of optional Core Intelligence route
        # mounting so scheduled shadow automation can distinguish configured-off
        # from a configured-active route regression.
        install_llp_shadow_status_route(
            _accepted_base.app,
            existing_auth_dependency=_accepted_base.market_api.prod._require_action_api_key,
        )
        # Install after the authoritative governance route so the wrapper captures
        # the final diagnostic business logic rather than a lower-layer route.
        install_diagnostic_probe_load_shedding(_accepted_base.app)
        install_interactive_team_event_io(
            event_api=_accepted_base.market_api.prod.event_api,
        )
        install_interactive_latency_middleware(_accepted_base.app)
        install_interactive_latency_diagnostics_route(
            _accepted_base.app,
            existing_auth_dependency=_accepted_base.market_api.prod._require_action_api_key,
        )
        install_action_invocation_middleware(
            _accepted_base.app,
            db_client_fn=_accepted_base.market_api.prod.get_client,
        )
        # Install orchestration-only state guards before lifecycle hooks and the
        # durable route wrapper can observe any request.
        install_pick_request_state_reliability_patch()
        install_pick_request_state_hooks()
        install_pick_request_run_control_hardening()
        # Startup order is correctness-sensitive:
        # 1 hydration/research, 2 bounded parallel rows,
        # 3 NFL display/provider identity -> canonical identity,
        # 4 durable state, 5 run-control, 6 route-scoped DB-leased worker.
        # The identity layer must be INSIDE state/run-control so an unresolved
        # display ID is durably recorded as a pre-scorer terminal at INGESTED,
        # while still being OUTSIDE scoring so no specialist can run first.
        schedule_interactive_pick_hydration_install(
            _accepted_base.app,
            market_api=_accepted_base.market_api,
        )
        schedule_interactive_pick_parallel_install(
            _accepted_base.app,
            market_api=_accepted_base.market_api,
        )
        schedule_nfl_prop_identity_boundary(
            _accepted_base.app,
            market_api=_accepted_base.market_api,
        )
        schedule_pick_request_state_install(
            _accepted_base.app,
            db_client_fn=_accepted_base.market_api.prod.get_client,
        )
        schedule_pick_request_run_control_install(
            _accepted_base.app,
            db_client_fn=_accepted_base.market_api.prod.get_client,
        )
        schedule_durable_pick_job_queue(
            _accepted_base.app,
            db_client_fn=_accepted_base.market_api.prod.get_client,
        )
        # Feature-gated while #1237 Supabase data-plane acceptance remains open.
        # When enabled, Scout enqueue closes quickly and background workers call
        # the existing canonical specialist endpoints row-by-row.
        schedule_scout_handoff_queue(
            _accepted_base.app,
            db_client_fn=_accepted_base.market_api.prod.get_client,
        )
    except Exception:
        # Preserve historical fail-open startup, but never hide a failed route
        # hook install that backend jobs and durable state depend on.
        _LOGGER.exception("WOW_V17_OBSERVABILITY_HOOK_INSTALL_FAILED can_execute=false")

    # Keep the canonical sport-aware hydration router untouched: true canonical
    # or opponent conflicts retain PROP_EVENT_IDENTITY_CONFLICT. Only the new
    # pre-scorer display/provider resolution boundary emits
    # PROP_EVENT_IDENTITY_UNRESOLVED. Exact lane capability is exposed through the
    # already-existing /v17/capabilities Action; no new Action operation is added.
    try:
        import api_prod_market_acceptance as _accepted_base
        from v17.nfl_prop_boundary_integrity import install_boundary_read_routes
        from v17.nfl_prop_runtime_semantics import (
            install_nfl_prop_runtime_semantics,
        )
        from v17.nfl_prop_capability_overlay import (
            install_nfl_prop_capability_overlay,
        )

        install_nfl_prop_runtime_semantics()
        install_boundary_read_routes(
            _accepted_base.app,
            market_api=_accepted_base.market_api,
            auth_dependency=Depends(
                _accepted_base.market_api.prod._require_action_api_key
            ),
        )
        install_nfl_prop_capability_overlay(_accepted_base.market_api)
    except Exception:
        pass

    try:
        import api_prod_market_acceptance as _accepted_base
        from v17.claude_runtime import install_claude_runtime_routes

        install_claude_runtime_routes(
            _accepted_base.app,
            auth_dependency=Depends(
                _accepted_base.market_api.prod._require_action_api_key
            ),
        )
    except Exception:
        pass

    try:
        from v17.mlb_game_winner_shadow_one_shot import schedule_if_enabled

        schedule_if_enabled()
    except Exception:
        pass

    # PostHog is additive error telemetry only. Its initializer is independently
    # fail-open and its result is intentionally not folded into the longstanding
    # Sentry return contract consumed by production health/tests.
    try:
        initialize_posthog_observability()
    except Exception:
        pass

    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return {
            "status": "DISABLED_NOT_CONFIGURED",
            "provider": "SENTRY",
            "can_execute": False,
        }

    import sentry_sdk

    traces_sample_rate = float(
        os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.05")
    )
    traces_sample_rate = min(max(traces_sample_rate, 0.0), 1.0)
    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("WOW_ENVIRONMENT", "production"),
        release=os.getenv("RENDER_GIT_COMMIT") or os.getenv("WOW_RELEASE_SHA"),
        traces_sample_rate=traces_sample_rate,
        send_default_pii=False,
        max_request_body_size="never",
    )
    sentry_sdk.set_tag("wow.generation", "V17")
    sentry_sdk.set_tag("wow.can_execute", "false")
    return {
        "status": "ENABLED",
        "provider": "SENTRY",
        "traces_sample_rate": traces_sample_rate,
        "can_execute": False,
    }
