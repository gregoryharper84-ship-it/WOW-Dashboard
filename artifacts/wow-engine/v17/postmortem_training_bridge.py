"""Advisory bridge from verified postmortem proposals to existing V17 research lanes."""
from __future__ import annotations
from collections.abc import Mapping, Sequence
from hashlib import sha256
import json
from typing import Any
from uuid import UUID
from v17.universal_inhouse_trainer import ADAPTER_STATUS, SUPPORTED_ROUTES, TRAINER_VERSION

CAN_EXECUTE = False
HANDOFF_SCHEMA_VERSION = "WOW17_POSTMORTEM_TRAINER_HANDOFF_V1"
MIN_TRAINER_EVIDENCE_N = 30
MIN_EXPERIMENT_EVIDENCE_N = 15
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
_PROP_FAMILIES = {"PROP", "PLAYER_PROP", "PLAYER_PROPS"}
_EVENT_FAMILIES = {"OUTRIGHT_WINNER", "TEAM_EVENT_WINNER", "MONEYLINE", "WINNER"}
_PROP_DIRECTIONS = {"MORE", "LESS", "OVER", "UNDER", "YES_MORE", "YES_LESS"}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _hash(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _identity(target_key: Any) -> dict[str, str] | None:
    p = [_text(x).upper() for x in _text(target_key).split("|")]
    if len(p) == 5:
        kind, sport, family, stat, specialist = p
        league, model, artifact, calibrator, direction = "", specialist, "", "", ""
    elif len(p) == 9:
        kind, sport, league, family, stat, model, artifact, calibrator, direction = p
    else:
        return None
    if kind not in {"PROP", "EVENT"} or not sport or sport == "UNKNOWN_SPORT":
        return None
    if family in {"", "UNKNOWN_MARKET"} or model in {"", "UNKNOWN_MODEL", "UNKNOWN_SPECIALIST"}:
        return None
    return dict(source_prediction_kind=kind, sport=sport, league=league, market_family=family,
                stat_type=stat, model_family=model, artifact_version=artifact,
                calibration_version=calibrator, direction=direction)


def _safety_code(p: Mapping[str, Any]) -> str | None:
    if p.get("authority") != "ADVISORY_ONLY":
        return "TRAINER_PROPOSAL_AUTHORITY_INVALID"
    for field in ("can_execute", "automatic_certification", "automatic_promotion", "probability_publishable"):
        if p.get(field) is not False:
            return "TRAINER_PROPOSAL_SAFETY_INVALID"
    if "automatic_promotion_allowed" in p and p.get("automatic_promotion_allowed") is not False:
        return "TRAINER_PROPOSAL_SAFETY_INVALID"
    return None


def _receipt(p: Mapping[str, Any], *, status: str, kind: str, action: str,
             code: str | None = None, identity: Mapping[str, str] | None = None,
             route: str | None = None, adapter: str | None = None,
             required: Sequence[str] = ()) -> dict[str, Any]:
    recipe = p.get("recipe") if isinstance(p.get("recipe"), Mapping) else {}
    proposal_snapshot_sha256 = _hash(dict(p))
    handoff_id = _hash([
        HANDOFF_SCHEMA_VERSION, _text(p.get("proposal_id")), _text(p.get("target_key")),
        status, kind, route, adapter, code, proposal_snapshot_sha256,
    ])
    out = {
        "schema_version": HANDOFF_SCHEMA_VERSION,
        "handoff_id": handoff_id,
        "handoff_status": status, "code": code,
        "proposal_id": _text(p.get("proposal_id")), "trigger_source": _text(p.get("trigger_source")),
        "trigger_id": _text(p.get("trigger_id")), "proposal_type": _text(p.get("proposal_type")),
        "target_key": _text(p.get("target_key")), "evidence_n": p.get("evidence_n"),
        "identity": dict(identity or {}), "handoff_kind": kind,
        "trainer_version": TRAINER_VERSION if kind == "UNIVERSAL_INHOUSE_TRAINER" else None,
        "trainer_route": route, "trainer_adapter_status": adapter, "next_action": action,
        "proposal_recipe": dict(recipe), "required_inputs": list(required),
        "training_invoked": False, "candidate_created": False, "model_parameters_changed": False,
        "automatic_certification": False, "automatic_promotion": False,
        "probability_publishable": False, "can_execute": False,
        "authority": "ADVISORY_ONLY", "terminal_authority": TERMINAL_AUTHORITY,
        "proposal_snapshot_sha256": proposal_snapshot_sha256,
    }
    out["receipt_sha256"] = _hash(out)
    return out


def build_postmortem_trainer_handoff(
    proposal: Mapping[str, Any], *, min_trainer_evidence_n: int = MIN_TRAINER_EVIDENCE_N,
    min_experiment_evidence_n: int = MIN_EXPERIMENT_EVIDENCE_N,
) -> dict[str, Any]:
    """Route exact, sufficiently supported proposals or return a typed HOLD."""
    if not isinstance(proposal, Mapping):
        proposal = {}
    ptype, target, n = _text(proposal.get("proposal_type")), _text(proposal.get("target_key")), proposal.get("evidence_n")
    if not all(_text(proposal.get(k)) for k in ("proposal_id", "trigger_id", "trigger_source", "proposal_type", "target_key")):
        return _receipt(proposal, status="HOLD", kind="NONE", action="REPAIR_PROPOSAL_IDENTITY",
                        code="TRAINER_PROPOSAL_IDENTITY_REQUIRED")
    try:
        UUID(_text(proposal.get("proposal_id")))
    except (ValueError, TypeError, AttributeError):
        return _receipt(proposal, status="HOLD", kind="NONE", action="REPAIR_PROPOSAL_UUID",
                        code="TRAINER_PROPOSAL_ID_INVALID")
    safety = _safety_code(proposal)
    if safety:
        return _receipt(proposal, status="HOLD", kind="NONE", action="PRESERVE_GOVERNANCE", code=safety)
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        return _receipt(proposal, status="HOLD", kind="NONE", action="REBUILD_EVIDENCE_DENOMINATOR",
                        code="TRAINER_EVIDENCE_COUNT_INVALID")

    if ptype in {"SIGNAL_REWEIGHT_OR_ABLATION_CHALLENGER", "MARKET_PRIOR_OR_TIMING_CHALLENGER"}:
        if n < min_experiment_evidence_n:
            return _receipt(proposal, status="HOLD", kind="MODEL_IMPROVEMENT_EXPERIMENT",
                            action="COLLECT_MORE_INDEPENDENT_OBSERVATIONS", code="TRAINER_EVIDENCE_FLOOR_NOT_MET")
        return _receipt(proposal, status="ROUTED", kind="MODEL_IMPROVEMENT_EXPERIMENT",
                        action="BUILD_EXPERIMENT_ONLY_ABLATION_OR_MARKET_TIMING_CHALLENGER",
                        required=("EXACT_HYPOTHESIS_AND_SOURCE_PROPOSAL", "FROZEN_PREGAME_FEATURE_PROVENANCE",
                                  "EVENT_GROUPED_CHRONOLOGICAL_HOLDOUT", "PAIRED_CHAMPION_CHALLENGER_METRICS",
                                  "COUNTEREXAMPLES_AND_REGRESSION_REPORT"))

    ident = _identity(target)
    if ident is None:
        return _receipt(proposal, status="HOLD", kind="NONE", action="REBUILD_EXACT_COHORT_IDENTITY",
                        code="TRAINER_TARGET_COHORT_INVALID")
    for field in ("sport", "market_family", "stat_type"):
        given, derived = _text(proposal.get(field)).upper(), ident.get(field, "")
        if given and given not in {derived, "UNKNOWN_STAT"}:
            return _receipt(proposal, status="HOLD", kind="NONE", action="RECONCILE_COHORT_IDENTITY",
                            code="TRAINER_PROPOSAL_COHORT_MISMATCH", identity=ident)

    if ptype == "RECALIBRATION_CHALLENGER":
        if n < min_trainer_evidence_n:
            return _receipt(proposal, status="HOLD", kind="REFIT_SCHEDULER",
                            action="COLLECT_MORE_INDEPENDENT_OBSERVATIONS",
                            code="TRAINER_EVIDENCE_FLOOR_NOT_MET", identity=ident)
        if ident["source_prediction_kind"] != "PROP":
            return _receipt(proposal, status="HOLD", kind="REFIT_SCHEDULER",
                            action="WAIT_FOR_ROLE_AWARE_EVENT_COHORT",
                            code="TRAINER_EVENT_ROLE_EVIDENCE_REQUIRED", identity=ident)
        if (ident["market_family"] not in _PROP_FAMILIES
                or ident["stat_type"] in {"", "UNKNOWN_STAT"}
                or ident["direction"] not in _PROP_DIRECTIONS):
            return _receipt(proposal, status="HOLD", kind="REFIT_SCHEDULER",
                            action="REBUILD_EXACT_DIRECTION_SPECIFIC_REFIT_COHORT",
                            code="TRAINER_DIRECTION_COHORT_REQUIRED", identity=ident)
        return _receipt(proposal, status="ROUTED", kind="REFIT_SCHEDULER",
                        action="RUN_EXISTING_REFIT_SCHEDULER_WITH_FROZEN_CHRONOLOGICAL_ROWS",
                        identity=ident, route=f'{ident["sport"]}.PROP.{ident["stat_type"]}',
                        required=("IMMUTABLE_PREGAME_FORECAST_RECEIPTS", "INDEPENDENT_OFFICIAL_SETTLEMENT_RECEIPTS",
                                  "EXACT_DIRECTION_AND_COHORT_MATCH", "AT_LEAST_50_MATURED_UNIQUE_FIT_EVENTS",
                                  "EVENT_GROUPED_CHRONOLOGICAL_DIAGNOSTIC_HOLDOUT", "EXACT_DATASET_AND_CODE_DIGESTS"))

    if ptype not in {"SPECIALIST_CHALLENGER", "MODEL_FEATURE_CHALLENGER"}:
        return _receipt(proposal, status="HOLD", kind="NONE", action="ROUTE_TO_TYPED_RESEARCH_OWNER",
                        code="TRAINER_PROPOSAL_TYPE_UNSUPPORTED", identity=ident)
    if n < min_trainer_evidence_n:
        return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                        action="COLLECT_MORE_INDEPENDENT_OBSERVATIONS",
                        code="TRAINER_EVIDENCE_FLOOR_NOT_MET", identity=ident)
    if ident["source_prediction_kind"] == "EVENT" and ptype != "SPECIALIST_CHALLENGER":
        return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                        action="WAIT_FOR_ROLE_AWARE_EVENT_COHORT",
                        code="TRAINER_EVENT_ROLE_EVIDENCE_REQUIRED", identity=ident)
    if ident["source_prediction_kind"] == "PROP" and not ident.get("direction"):
        return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                        action="SPLIT_MORE_AND_LESS_INTO_SEPARATE_COHORTS",
                        code="TRAINER_DIRECTION_COHORT_REQUIRED", identity=ident)

    if ident["source_prediction_kind"] == "EVENT":
        if ident["market_family"] not in _EVENT_FAMILIES:
            return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                            action="REPAIR_EVENT_MARKET_FAMILY",
                            code="TRAINER_EVENT_MARKET_FAMILY_UNSUPPORTED", identity=ident)
        route = f'{ident["sport"]}.TEAM_EVENT.WINNER'
    else:
        if ident["market_family"] not in _PROP_FAMILIES:
            return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                            action="REPAIR_PROP_MARKET_FAMILY",
                            code="TRAINER_PROP_MARKET_FAMILY_UNSUPPORTED", identity=ident)
        if ident["stat_type"] in {"", "UNKNOWN_STAT"} or ident["direction"] not in _PROP_DIRECTIONS:
            return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                            action="REPAIR_PROP_STAT_OR_DIRECTION",
                            code="TRAINER_DIRECTION_COHORT_REQUIRED", identity=ident)
        route = f'{ident["sport"]}.PROP.{ident["stat_type"]}'

    if tuple(route.split(".")) not in SUPPORTED_ROUTES:
        return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                        action="WAIT_FOR_SUPPORTED_TRAINER_ADAPTER", code="TRAINER_ROUTE_UNSUPPORTED",
                        identity=ident, route=route, adapter="UNSUPPORTED")
    adapter = ADAPTER_STATUS.get(route, "UNSUPPORTED")
    if "NO_FITTED_LANE" in adapter:
        return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                        action="WAIT_FOR_FITTED_SPORT_LANE", code="TRAINER_SPORT_LANE_NOT_BUILT",
                        identity=ident, route=route, adapter=adapter)
    if "MAINTENANCE_LANE" in adapter:
        return _receipt(proposal, status="ROUTED", kind="EXISTING_MAINTENANCE_LANE",
                        action="DELEGATE_TO_EXISTING_MAINTENANCE_LANE", identity=ident, route=route,
                        adapter=adapter, required=("EXISTING_MAINTENANCE_LANE_RECEIPT",
                        "EXACT_FROZEN_PREGAME_DATASET_MANIFEST", "INDEPENDENT_SOURCE_RIGHTS_RECEIPT",
                        "OFFICIAL_SETTLEMENT_RECEIPTS"))
    if adapter == "NATIVE_FACTORY_RECIPE" or "EMPIRICAL_FIXED_WINDOW" in adapter:
        return _receipt(proposal, status="ROUTED", kind="UNIVERSAL_INHOUSE_TRAINER",
                        action="RUN_EXISTING_TRAINER_WITH_PINNED_REAL_CORPUS_AND_AUTHORIZED_DB",
                        identity=ident, route=route, adapter=adapter,
                        required=("EXACT_FROZEN_PREGAME_DATASET_MANIFEST", "INDEPENDENT_SOURCE_RIGHTS_RECEIPT",
                                  "OFFICIAL_EVENT_AND_SETTLEMENT_RECEIPTS", "EXACT_TRAINING_CODE_SHA",
                                  "EVENT_GROUPED_CHRONOLOGICAL_TRAIN_CAL_HOLDOUT",
                                  "PAIRED_CHAMPION_CHALLENGER_BRIER_AND_LOG_LOSS",
                                  "CALIBRATION_AND_LOWER_BOUND_RELIABILITY", "COUNTEREXAMPLES_AND_NONREGRESSION_REPORT"))
    if "FIXTURE" in adapter:
        return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                        action="REPLACE_FIXTURE_WITH_AUTHORIZED_REAL_TRAINING_CORPUS",
                        code="TRAINER_FIXTURE_ONLY_ADAPTER", identity=ident, route=route, adapter=adapter)
    return _receipt(proposal, status="HOLD", kind="UNIVERSAL_INHOUSE_TRAINER",
                    action="COMPLETE_ADAPTER_EVIDENCE_BEFORE_TRAINING",
                    code="TRAINER_ADAPTER_EVIDENCE_GATED", identity=ident, route=route, adapter=adapter)


def build_handoff_ledger_rows(handoffs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Flatten receipts for the dedicated immutable handoff ledger."""
    rows: list[dict[str, Any]] = []
    for receipt in handoffs:
        proposal_id = _text(receipt.get("proposal_id"))
        try:
            UUID(proposal_id)
        except (ValueError, TypeError, AttributeError):
            continue
        identity = receipt.get("identity") if isinstance(receipt.get("identity"), Mapping) else {}
        rows.append({
            "handoff_id": receipt["handoff_id"],
            "proposal_id": proposal_id,
            "schema_version": receipt["schema_version"],
            "handoff_status": receipt["handoff_status"],
            "handoff_kind": receipt["handoff_kind"],
            "code": receipt.get("code"),
            "trigger_source": receipt["trigger_source"],
            "trigger_id": receipt["trigger_id"],
            "proposal_type": receipt["proposal_type"],
            "target_key": receipt["target_key"],
            "source_prediction_kind": identity.get("source_prediction_kind"),
            "sport": identity.get("sport"),
            "league": identity.get("league"),
            "market_family": identity.get("market_family"),
            "stat_type": identity.get("stat_type"),
            "direction": identity.get("direction"),
            "model_family": identity.get("model_family"),
            "artifact_version": identity.get("artifact_version"),
            "calibration_version": identity.get("calibration_version"),
            "evidence_n": int(receipt["evidence_n"]),
            "trainer_route": receipt.get("trainer_route"),
            "trainer_adapter_status": receipt.get("trainer_adapter_status"),
            "trainer_version": receipt.get("trainer_version"),
            "next_action": receipt["next_action"],
            "proposal_snapshot_sha256": receipt["proposal_snapshot_sha256"],
            "receipt_sha256": receipt["receipt_sha256"],
            "receipt": dict(receipt),
            "authority": "ADVISORY_ONLY",
            "can_execute": False,
            "training_invoked": False,
            "candidate_created": False,
            "model_parameters_changed": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        })
    return rows


def attach_trainer_handoffs(proposals: Sequence[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Attach deterministic handoff receipts to existing append-only proposal recipes."""
    rows, handoffs = [], []
    for item in proposals:
        row = item.as_dict() if hasattr(item, "as_dict") and callable(item.as_dict) else dict(item) if isinstance(item, Mapping) else {}
        handoff = build_postmortem_trainer_handoff(row)
        recipe = dict(row.get("recipe") or {}) if isinstance(row.get("recipe"), Mapping) else {}
        recipe["trainer_handoff"] = handoff
        row["recipe"] = recipe
        rows.append(row)
        handoffs.append(handoff)
    return rows, handoffs


def dispatch_trainer_handoff(
    handoff: Mapping[str, Any],
    *,
    executed_handoff_ids: Sequence[str] = (),
    fitting_authorized: bool = False,
    authorized_sports: Sequence[str] | None = None,
    training_rows: Sequence[Mapping[str, Any]] | None = None,
    corpus_manifest: Mapping[str, Any] | None = None,
    source_head_sha: str = "",
    seed: int = 17,
) -> dict[str, Any]:
    """Governed, idempotent consumer for routed postmortem trainer handoffs.

    Fail-closed invariants:
    - Preserves HOLD handoffs without invoking any trainer.
    - Blocks NORMAL_STATISTICAL_VARIANCE / INSUFFICIENT_EVIDENCE root causes from retraining.
    - Enforces idempotency via ``handoff_id`` (duplicate handoffs cannot create duplicate candidates).
    - Keeps MODEL_IMPROVEMENT_EXPERIMENT handoffs advisory-only.
    - Routes ``REFIT_SCHEDULER`` handoffs (including ``NFL.PROP.RUSHING_YARDS``) through the
      existing ``v17.refit_scheduler.build_recalibration_candidate`` owner rather than
      whitelisting unsupported routes in ``universal_inhouse_trainer``.
    - Routes ``EXISTING_MAINTENANCE_LANE`` handoffs (e.g., Soccer/Tennis) through their
      existing single-sourced maintenance owner without duplicating trainers.
    - Enforces sport-scoped fitting authorization (NFL-only authorization never leaks to other sports).
    - Returns ``CANARY_READY`` when preconditions pass but ``fitting_authorized`` is False
      or the target sport is outside ``authorized_sports``.
    - Never promotes, certifies, publishes probability, or sets ``can_execute=True``.
    """
    from v17.refit_scheduler import RefitEvidenceError, build_recalibration_candidate
    from v17.universal_inhouse_trainer import MAINTENANCE_LANES, RouteIdentity, TrainRequest, run_training

    handoff_id = _text(handoff.get("handoff_id"))
    status = _text(handoff.get("handoff_status")).upper()
    kind = _text(handoff.get("handoff_kind")).upper()
    route = _text(handoff.get("trainer_route"))
    sport = _text((handoff.get("identity") or {}).get("sport") or (route.split(".")[0] if "." in route else "")).upper()
    root_cause = _text(
        handoff.get("root_cause_category")
        or (handoff.get("proposal_recipe") or {}).get("root_cause_category")
    ).upper()

    def _dispatch_receipt(
        dispatch_status: str,
        *,
        reason: str,
        trainer_owner: str | None = None,
        training_invoked: bool = False,
        candidate_created: bool = False,
        trainer_receipt: Mapping[str, Any] | None = None,
        required_authorization: str | None = None,
    ) -> dict[str, Any]:
        receipt_dict = dict(trainer_receipt) if trainer_receipt else {}
        artifact = dict(receipt_dict.get("artifact") or {})
        cand_id = (
            receipt_dict.get("candidate_id")
            or artifact.get("candidate_id")
            or artifact.get("artifact_id")
        )
        cand_digest = (
            receipt_dict.get("source_snapshot_sha256")
            or artifact.get("artifact_sha256")
            or receipt_dict.get("receipt_sha256")
        )
        out = {
            "schema_version": HANDOFF_SCHEMA_VERSION,
            "handoff_id": handoff_id,
            "dispatch_status": dispatch_status,
            "reason": reason,
            "handoff_status": status,
            "handoff_kind": kind,
            "trainer_route": route or None,
            "trainer_owner": trainer_owner,
            "training_invoked": training_invoked,
            "candidate_created": candidate_created,
            "candidate_id": cand_id,
            "candidate_digest": cand_digest,
            "corpus_digest": (corpus_manifest or {}).get("corpus_sha256"),
            "partition_digests": (corpus_manifest or {}).get("partition_digests"),
            "required_authorization": required_authorization,
            "trainer_receipt": receipt_dict if receipt_dict else None,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "can_execute": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        out["dispatch_receipt_sha256"] = _hash(out)
        return out

    if not handoff_id:
        return _dispatch_receipt("HOLD", reason="HANDOFF_ID_MISSING")
    if handoff_id in set(executed_handoff_ids):
        return _dispatch_receipt("DUPLICATE_HANDOFF_SKIPPED", reason="IDEMPOTENCY_GUARD_ALREADY_EXECUTED")
    if status != "ROUTED":
        return _dispatch_receipt("HOLD", reason=f"HANDOFF_NOT_ROUTED:{handoff.get('code') or status}")
    if root_cause in {"NORMAL_STATISTICAL_VARIANCE", "INSUFFICIENT_EVIDENCE"}:
        return _dispatch_receipt("HOLD", reason=f"NO_RETRAIN_ON_{root_cause}")
    if kind == "MODEL_IMPROVEMENT_EXPERIMENT":
        return _dispatch_receipt("ADVISORY_EXPERIMENT_ONLY", reason="EXPERIMENT_REQUIRES_MANUAL_ABLATION")
    if kind not in {"UNIVERSAL_INHOUSE_TRAINER", "REFIT_SCHEDULER", "EXISTING_MAINTENANCE_LANE"}:
        return _dispatch_receipt("HOLD", reason=f"DISPATCH_KIND_UNSUPPORTED:{kind}")

    if corpus_manifest is not None:
        if (
            corpus_manifest.get("disposition") != "READY_FOR_OFFLINE_RESEARCH"
            or corpus_manifest.get("reconciliation_exact") is not True
            or not corpus_manifest.get("corpus_sha256")
        ):
            return _dispatch_receipt("HOLD", reason="CORPUS_MANIFEST_PREFLIGHT_FAILED")

    if not training_rows:
        return _dispatch_receipt("HOLD", reason="FROZEN_CHRONOLOGICAL_TRAINING_ROWS_REQUIRED")

    allowed_sports = {str(s).strip().upper() for s in authorized_sports} if authorized_sports is not None else None
    sport_fitting_authorized = bool(fitting_authorized) and (allowed_sports is None or sport in allowed_sports)

    if kind == "EXISTING_MAINTENANCE_LANE":
        lane_meta = MAINTENANCE_LANES.get(route)
        if not lane_meta:
            return _dispatch_receipt("HOLD", reason=f"MAINTENANCE_LANE_MISSING:{route or 'MISSING'}")
        owner = str(lane_meta["candidate_module"])
        if not sport_fitting_authorized:
            return _dispatch_receipt(
                "CANARY_READY",
                reason="MAINTENANCE_LANE_PRECONDITIONS_SATISFIED_AWAITING_CONSOLIDATED_FITTING_AUTHORIZATION",
                trainer_owner=owner,
                required_authorization="CONSOLIDATED_MULTISPORT_FITTING_AUTHORIZATION_REQUIRED",
            )
        return _dispatch_receipt(
            "CANARY_READY",
            reason="DELEGATE_TO_EXISTING_MAINTENANCE_LANE_ENDPOINT",
            trainer_owner=owner,
            required_authorization=str(lane_meta["lane_route"]),
        )

    if kind == "REFIT_SCHEDULER":
        owner = "v17.refit_scheduler.build_recalibration_candidate"
        if not route:
            return _dispatch_receipt("HOLD", reason="REFIT_ROUTE_MISSING", trainer_owner=owner)
        if not sport_fitting_authorized:
            auth_code = (
                "CONSOLIDATED_MULTISPORT_FITTING_AUTHORIZATION_REQUIRED"
                if (fitting_authorized and allowed_sports is not None and sport not in allowed_sports)
                else "OWNER_OFFLINE_FITTING_AUTHORIZATION_REQUIRED"
            )
            return _dispatch_receipt(
                "CANARY_READY",
                reason="PRECONDITIONS_SATISFIED_AWAITING_FITTING_AUTHORIZATION",
                trainer_owner=owner,
                required_authorization=auth_code,
            )
        if len(source_head_sha) != 40 or any(c not in "0123456789abcdef" for c in source_head_sha):
            return _dispatch_receipt("HOLD", reason="SOURCE_HEAD_SHA40_REQUIRED", trainer_owner=owner)
        refit_proposal = {
            "proposal_id": _text(handoff.get("proposal_id")),
            "proposal_type": "RECALIBRATION_CHALLENGER",
            "target_key": _text(handoff.get("target_key")),
            "automatic_promotion": False,
            "can_execute": False,
        }
        try:
            candidate = build_recalibration_candidate(refit_proposal, training_rows)
        except RefitEvidenceError as exc:
            return _dispatch_receipt(
                "TRAINER_HOLD",
                reason=exc.code,
                trainer_owner=owner,
                training_invoked=True,
                candidate_created=False,
            )
        return _dispatch_receipt(
            "CANDIDATE_CREATED",
            reason=str(candidate.get("status") or "RETROSPECTIVE_DIAGNOSTIC_ONLY"),
            trainer_owner=owner,
            training_invoked=True,
            candidate_created=True,
            trainer_receipt=candidate,
        )

    # UNIVERSAL_INHOUSE_TRAINER path: strictly enforce SUPPORTED_ROUTES
    owner = "v17.universal_inhouse_trainer.run_training"
    parts = tuple(route.split("."))
    if len(parts) != 3 or parts not in SUPPORTED_ROUTES:
        return _dispatch_receipt("HOLD", reason=f"TRAINER_ROUTE_UNSUPPORTED:{route or 'MISSING'}", trainer_owner=owner)
    if not sport_fitting_authorized:
        auth_code = (
            "CONSOLIDATED_MULTISPORT_FITTING_AUTHORIZATION_REQUIRED"
            if (fitting_authorized and allowed_sports is not None and sport not in allowed_sports)
            else "OWNER_OFFLINE_FITTING_AUTHORIZATION_REQUIRED"
        )
        return _dispatch_receipt(
            "CANARY_READY",
            reason="PRECONDITIONS_SATISFIED_AWAITING_FITTING_AUTHORIZATION",
            trainer_owner=owner,
            required_authorization=auth_code,
        )
    if len(source_head_sha) != 40 or any(c not in "0123456789abcdef" for c in source_head_sha):
        return _dispatch_receipt("HOLD", reason="SOURCE_HEAD_SHA40_REQUIRED", trainer_owner=owner)

    req = TrainRequest(
        route=RouteIdentity(sport=parts[0], surface=parts[1], market=parts[2]),
        source_head_sha=source_head_sha,
        seed=seed,
        rows=training_rows,
        mode="OFFLINE_RESEARCH",
    )
    trainer_receipt = run_training(req)
    created = trainer_receipt.get("status") == "CANDIDATE_CREATED"
    return _dispatch_receipt(
        "CANDIDATE_CREATED" if created else "TRAINER_HOLD",
        reason=str(trainer_receipt.get("code") or trainer_receipt.get("status") or "COMPLETED"),
        trainer_owner=owner,
        training_invoked=True,
        candidate_created=created,
        trainer_receipt=trainer_receipt,
    )


def build_multisport_trainer_readiness_matrix() -> dict[str, Any]:
    """Inventory existing trainer routes across all 12 WOW sports without duplicating trainers."""
    from v17.universal_inhouse_trainer import MAINTENANCE_LANES

    sport_tiers = {
        "NBA": "P0", "NFL": "P0", "NHL": "P0",
        "NCAAB": "P1", "NCAAF": "P1", "SOCCER": "P1",
        "MLB": "P2", "WNBA": "P2", "TENNIS": "P2",
        "GOLF": "P2", "MMA": "P2", "BOXING": "P2",
    }
    aliases = {"GOLF": "PGA"}
    matrix: dict[str, dict[str, Any]] = {}
    for sport, tier in sport_tiers.items():
        trainer_sport = aliases.get(sport, sport)
        team_route = f"{trainer_sport}.TEAM_EVENT.WINNER"
        team_supported = (trainer_sport, "TEAM_EVENT", "WINNER") in SUPPORTED_ROUTES
        adapter = ADAPTER_STATUS.get(team_route, "UNSUPPORTED")
        prop_routes = sorted(
            ".".join(r) for r in SUPPORTED_ROUTES if r[0] == trainer_sport and r[1] == "PROP"
        )
        if "MAINTENANCE_LANE" in adapter:
            owner = MAINTENANCE_LANES.get(team_route, {}).get("candidate_module", "EXISTING_MAINTENANCE_LANE")
            readiness = "CANARY_READY_VIA_MAINTENANCE_LANE"
        elif adapter == "NATIVE_FACTORY_RECIPE" or "EMPIRICAL_FIXED_WINDOW" in adapter:
            owner = "v17.universal_inhouse_trainer.run_training"
            readiness = "CANARY_READY_AWAITING_FITTING_AUTHORIZATION"
        elif "NO_FITTED_LANE" in adapter:
            owner = "NONE"
            readiness = "HOLD_NO_FITTED_LANE"
        else:
            owner = "v17.universal_inhouse_trainer.run_training"
            readiness = f"HOLD_{adapter}"
        matrix[sport] = {
            "priority_tier": tier,
            "team_event_route": team_route,
            "team_event_route_supported": team_supported,
            "team_event_adapter_status": adapter,
            "team_event_owner": owner,
            "team_event_readiness": readiness,
            "supported_prop_routes": prop_routes,
            "prop_recalibration_owner": "v17.refit_scheduler.build_recalibration_candidate",
            "consolidated_fitting_authorization_required": sport != "NFL",
        }
    return {
        "schema_version": HANDOFF_SCHEMA_VERSION,
        "trainer_version": TRAINER_VERSION,
        "sports": matrix,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


__all__ = ["CAN_EXECUTE", "HANDOFF_SCHEMA_VERSION", "MIN_TRAINER_EVIDENCE_N",
           "attach_trainer_handoffs", "build_handoff_ledger_rows",
           "build_multisport_trainer_readiness_matrix",
           "build_postmortem_trainer_handoff", "dispatch_trainer_handoff"]
