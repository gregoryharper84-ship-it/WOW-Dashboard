# Release status — 3.3.3

Status: ENGINEERING CANDIDATE — NOT RELEASED.

The UI and backend handoff are integrated in the protected candidate, but the current native scope aggregator still returns optimizer_allowed=false until current external acquisition and full-board confidence are proven. The extension must show the typed hold and must not publish a slip in that state.

Required before release:
- Exact-head hosted CI and independent QA/Release acceptance.
- #3283/#3280/#3281 dependency reconciliation on the consolidated head.
- Authenticated owner-session integration.
- Current acquisition/full-board admission proof.
- Live PropsMadness DOM validation for NFL, NBA, WNBA and MLB.
- End-to-end fully verified and correctly held slip fixtures.

No production deployment, model promotion, or betting execution is authorized.

Governance: can_execute=false; V17_TERMINAL_REDUCER.
