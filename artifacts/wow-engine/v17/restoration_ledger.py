"""Fail-closed reconciled ledger for the WOW V17 full-restoration program.

The owner-facing status report used a provisional 69% restoration estimate. That
number had no reconciled milestone denominator. This module freezes one:

* eight owner-visible milestones cover the full restoration target;
* each milestone owns explicit acceptance gates;
* gate status is derived from observations or an explicit evidence rule, never
  hand-declared;
* only a ``VERIFIED`` gate earns completion credit;
* a verified gate needs independent evidence and can cite only merged pull
  requests or deployed revisions;
* owner-reported facts alone cannot earn verified credit;
* every non-verified gate must name a blocker;
* the overall percentage is the equal-weight mean of the eight milestone
  percentages, never an unreconciled owner estimate;
* 100% is refused unless every gate is verified, the frozen production
  scorecard proves 100% independently verified production coverage, and the
  governance readback reports publication enabled.

The ledger is measurement and reconciliation only. It never scores a sporting
event, changes a probability, certifies a model, promotes an artifact, deploys a
service or authorizes execution. ``can_execute`` is always false.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

LEDGER_VERSION = "WOW_V17_RECONCILED_RESTORATION_LEDGER_V1"
EXPECTED_LEDGER_DIGEST = "49f05b5d22a4baff3aee9e56d6cac3811850fce9f261ba1b0515b91612613c1e"
DEFAULT_LEDGER = (
    Path(__file__).resolve().parent / "data" / "restoration_ledger_2026-12-19.json"
)
DEFAULT_MARKDOWN = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "wow"
    / "evidence"
    / "RESTORATION_LEDGER_2026-12-19.md"
)
CAN_EXECUTE = False
DRY_RUN_ONLY = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

MILESTONE_IDS = (
    "BACKEND",
    "DATA",
    "SPECIALISTS",
    "SCORING",
    "CERTIFICATION",
    "PUBLICATION",
    "GPT_INTEGRATION",
    "RELIABILITY",
)
VERIFIABLE_WORK_ITEM_STATES = frozenset({"merged", "deployed"})
WORK_ITEM_KINDS = frozenset({"pull_request", "deployment"})
DERIVATION_TYPES = frozenset({
    "OBSERVATION_TRUE",
    "MERGED_WORK",
    "DEPLOYED_REVISION",
    "SHA_MATCH",
})
REQUIRED_ACCEPTANCE_FACTS = (
    "runtime_v17_live",
    "worker_live_at_deployed_sha",
    "authenticated_connectivity_end_to_end",
    "baseline_mlb_nfl_inputs_verified",
    "nba_w3std_historical_provenance_verified",
    "cross_sport_and_prop_provenance_accepted",
    "mlb_specialist_ready",
    "nfl_artifact_and_calibrator_proven",
    "nba_certified_artifact_and_calibrator",
    "remaining_sports_certified",
    "team_event_scoring_receipt_verified",
    "player_prop_immutable_receipt_verified",
    "exact_line_and_official_settlement_accepted",
    "mlb_baseline_certification_accepted",
    "nba_independent_certification_accepted",
    "six_sport_independent_certification_accepted",
    "lower_bounds_and_terminal_eligibility_verified",
    "player_prop_publication_restored",
    "mcp_candidate_service_live",
    "authenticated_gpt_scoring_and_receipt_retrieval",
    "unattended_execution_and_recovery_verified",
)
EVIDENCE_KINDS = frozenset({
    "RUNTIME_HEALTH",
    "GOVERNANCE_READBACK",
    "FROZEN_SCORECARD",
    "GITHUB_SNAPSHOT",
    "OWNER_STATUS_REPORT",
    "REPOSITORY_DOCUMENT",
})
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _timestamp(value: Any, field: str) -> datetime:
    text = _text(value)
    _require(bool(text), f"{field} is required")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} is not an ISO-8601 timestamp: {text}") from exc
    _require(parsed.tzinfo is not None, f"{field} must include a timezone: {text}")
    return parsed


def _sha40(value: Any, field: str) -> str:
    text = _text(value)
    _require(bool(_SHA40.fullmatch(text)), f"{field} must be a 40-character lowercase hex SHA")
    return text


def _sha256(value: Any, field: str) -> str:
    text = _text(value)
    _require(bool(_SHA256.fullmatch(text)), f"{field} must be a 64-character lowercase hex digest")
    return text


def _number(value: Any, field: str, *, minimum: float = 0.0, maximum: float = 1.0) -> float:
    _require(
        isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value),
        f"{field} must be a finite number",
    )
    _require(minimum <= float(value) <= maximum, f"{field} must be between {minimum} and {maximum}")
    return float(value)


def ledger_digest(document: Mapping[str, Any]) -> str:
    blob = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def load_ledger(path: str | Path = DEFAULT_LEDGER) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    _require(isinstance(document, dict), "ledger root must be an object")
    return document


def verify_ledger_freeze(
    document: Mapping[str, Any] | None = None,
    *,
    expected_digest: str | None = EXPECTED_LEDGER_DIGEST,
) -> str:
    document = load_ledger() if document is None else document
    actual = ledger_digest(document)
    if expected_digest is not None and actual != expected_digest:
        raise ValueError(
            "restoration ledger digest mismatch; record the dated change and update "
            "EXPECTED_LEDGER_DIGEST"
        )
    return actual


def _forbid_execution(value: Any, field: str) -> None:
    if isinstance(value, Mapping):
        if value.get("can_execute") is True:
            raise ValueError(f"execution authority forbidden at {field}")
        for key, child in value.items():
            _forbid_execution(child, f"{field}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _forbid_execution(child, f"{field}[{index}]")


def _validate_evidence_sources(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    sources = document.get("evidence_sources")
    _require(isinstance(sources, list) and bool(sources), "evidence_sources must be a non-empty list")
    by_id: dict[str, dict[str, Any]] = {}
    for index, source in enumerate(sources):
        _require(isinstance(source, Mapping), f"evidence_sources[{index}] must be an object")
        source_id = _text(source.get("id"))
        _require(bool(source_id), f"evidence_sources[{index}].id is required")
        _require(source_id not in by_id, f"duplicate evidence source id: {source_id}")
        _require(
            source.get("kind") in EVIDENCE_KINDS,
            f"evidence source {source_id} has unknown kind: {source.get('kind')!r}",
        )
        _require(bool(_text(source.get("reference"))), f"evidence source {source_id} needs a reference")
        _timestamp(source.get("observed_at"), f"evidence source {source_id} observed_at")
        _require(
            isinstance(source.get("independently_verified"), bool),
            f"evidence source {source_id} independently_verified must be a bool",
        )
        _require(bool(_text(source.get("summary"))), f"evidence source {source_id} needs a summary")
        by_id[source_id] = dict(source)
    return by_id


def _validate_work_items(
    document: Mapping[str, Any],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    items = document.get("work_items")
    _require(isinstance(items, list) and bool(items), "work_items must be a non-empty list")
    by_id: dict[str, dict[str, Any]] = {}
    by_pr: dict[int, dict[str, Any]] = {}
    deployments: list[dict[str, Any]] = []

    for index, raw in enumerate(items):
        _require(isinstance(raw, Mapping), f"work_items[{index}] must be an object")
        item = dict(raw)
        item_id = _text(item.get("id"))
        _require(bool(item_id), f"work_items[{index}].id is required")
        _require(item_id not in by_id, f"duplicate work item id: {item_id}")
        _require(bool(_text(item.get("owner"))), f"work item {item_id} needs an owner")
        _require(bool(_text(item.get("title"))), f"work item {item_id} needs a title")
        kind = item.get("kind")
        _require(kind in WORK_ITEM_KINDS, f"work item {item_id} has unknown kind: {kind!r}")

        if kind == "pull_request":
            number = item.get("number")
            _require(
                isinstance(number, int) and not isinstance(number, bool) and number > 0,
                f"work item {item_id} number must be a positive integer",
            )
            _require(item_id == f"pr:{number}", f"work item {item_id} must use id pr:{number}")
            _require(number not in by_pr, f"duplicate pull request number: {number}")
            state = item.get("state")
            _require(
                state in {"open", "merged", "closed_unmerged"},
                f"work item {item_id} has unknown state: {state!r}",
            )
            _require(isinstance(item.get("draft"), bool), f"work item {item_id} draft must be a bool")
            _sha40(item.get("head_sha"), f"work item {item_id} head_sha")
            url = _text(item.get("url"))
            _require(bool(url), f"work item {item_id} needs a url")
            _require(
                f"/pull/{number}" in url,
                f"work item {item_id} url does not address pull request #{number}",
            )
            merge_sha = item.get("merge_sha")
            merged_at = item.get("merged_at")
            if state == "merged":
                _require(item.get("draft") is False, f"merged work item {item_id} cannot be draft")
                _require(merge_sha is not None, f"merged work item {item_id} needs merge_sha")
                _sha40(merge_sha, f"work item {item_id} merge_sha")
                _timestamp(merged_at, f"work item {item_id} merged_at")
            else:
                _require(merge_sha is None, f"unmerged work item {item_id} cannot carry merge_sha")
                _require(merged_at is None, f"unmerged work item {item_id} cannot carry merged_at")
                _require(item.get("deployed_sha") is None, f"unmerged work item {item_id} cannot be deployed")
            deployed_sha = item.get("deployed_sha")
            if deployed_sha is not None:
                _sha40(deployed_sha, f"work item {item_id} deployed_sha")
                _require(
                    deployed_sha == merge_sha,
                    f"work item {item_id} deployed_sha must equal its merge_sha",
                )
            by_pr[number] = item
        else:
            _require(item.get("state") == "deployed", f"deployment {item_id} state must be deployed")
            _sha40(item.get("deployed_sha"), f"deployment {item_id} deployed_sha")
            source_pr = item.get("source_pr")
            _require(
                isinstance(source_pr, int) and not isinstance(source_pr, bool) and source_pr > 0,
                f"deployment {item_id} source_pr must be a positive integer",
            )
            _require(bool(_text(item.get("reference"))), f"deployment {item_id} needs a reference")
            evidence_ref = _text(item.get("evidence_ref"))
            _require(
                evidence_ref in evidence_by_id,
                f"deployment {item_id} evidence_ref is unknown: {evidence_ref!r}",
            )
            deployments.append(item)
        by_id[item_id] = item

    _require(bool(deployments), "work_items must include at least one deployment")
    for item in deployments:
        item_id = item["id"]
        source_pr = item["source_pr"]
        pr = by_pr.get(source_pr)
        _require(pr is not None, f"deployment {item_id} source PR #{source_pr} is missing")
        _require(pr.get("state") == "merged", f"deployment {item_id} source PR #{source_pr} is not merged")
        _require(
            item["deployed_sha"] == pr.get("merge_sha"),
            f"deployment {item_id} deployed_sha does not equal source PR #{source_pr} merge_sha",
        )
    return by_id, by_pr


def _deployment_for_sha(deployments: list[dict[str, Any]], sha: str) -> bool:
    return any(item.get("deployed_sha") == sha for item in deployments)


def _validate_observations(
    document: Mapping[str, Any],
    *,
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    work_items: list[dict[str, Any]],
    work_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    observations = document.get("observations")
    _require(isinstance(observations, Mapping), "observations must be an object")
    deployments = [item for item in work_items if item.get("kind") == "deployment"]

    health = observations.get("render_health")
    _require(isinstance(health, Mapping), "observations.render_health is required")
    _require(_text(health.get("evidence_source")) in evidence_by_id, "render_health evidence_source is unknown")
    _require(bool(_text(health.get("url"))), "render_health url is required")
    _require(health.get("http_status") == 200, "render_health http_status must be 200")
    _require(health.get("runtime_generation") == "V17_ACTIVE", "render_health runtime_generation must be V17_ACTIVE")
    health_sha = _sha40(health.get("deployed_sha"), "render_health deployed_sha")
    _require(health.get("can_execute") is False, "render_health can_execute must be false")
    _require(
        health.get("global_terminal_authority") == TERMINAL_AUTHORITY,
        "render_health global_terminal_authority must be V17_TERMINAL_REDUCER",
    )
    registered = health.get("team_event_registered")
    cataloged = health.get("team_event_cataloged")
    _require(
        isinstance(registered, int) and not isinstance(registered, bool) and registered >= 0,
        "render_health team_event_registered must be a non-negative integer",
    )
    _require(
        isinstance(cataloged, int) and not isinstance(cataloged, bool) and cataloged >= registered,
        "render_health team_event_cataloged must be an integer at least team_event_registered",
    )
    ready_sports = health.get("model_capability_ready_sports")
    _require(isinstance(ready_sports, list), "render_health model_capability_ready_sports must be a list")
    normalized_ready = [_text(sport).upper() for sport in ready_sports]
    _require(
        all(normalized_ready) and len(set(normalized_ready)) == len(normalized_ready),
        "render_health model_capability_ready_sports must contain unique non-empty sports",
    )
    ready_set = set(normalized_ready)
    champion = health.get("nfl_fitted_champion")
    _require(isinstance(champion, Mapping), "render_health nfl_fitted_champion is required")
    model_version = _text(champion.get("model_artifact_version"))
    calibration_version = _text(champion.get("calibration_version"))
    training_n = champion.get("calibration_training_n")
    _require(bool(model_version), "render_health nfl_fitted_champion model_artifact_version is required")
    _require(bool(calibration_version), "render_health nfl_fitted_champion calibration_version is required")
    _require(
        isinstance(training_n, int) and not isinstance(training_n, bool) and training_n > 0,
        "render_health nfl_fitted_champion calibration_training_n must be positive",
    )
    _require(
        _deployment_for_sha(deployments, health_sha),
        "render_health deployed_sha does not match any deployment work item",
    )

    governance = observations.get("render_governance")
    _require(isinstance(governance, Mapping), "observations.render_governance is required")
    _require(
        _text(governance.get("evidence_source")) in evidence_by_id,
        "render_governance evidence_source is unknown",
    )
    _require(governance.get("http_status") == 200, "render_governance http_status must be 200")
    _require(
        _sha40(governance.get("deployed_sha"), "render_governance deployed_sha") == health_sha,
        "render_governance deployed_sha must match render_health",
    )
    _require(governance.get("deployment_gates_status") == "PASS", "render_governance deployment gates must PASS")
    gate_count = governance.get("deployment_gates_count")
    _require(
        isinstance(gate_count, int) and not isinstance(gate_count, bool) and gate_count > 0,
        "render_governance deployment_gates_count must be positive",
    )
    _require(bool(_text(governance.get("calibration_health_status"))), "render_governance calibration health is required")
    _require(isinstance(governance.get("probability_publishable"), bool), "render_governance probability_publishable must be bool")
    _require(governance.get("can_execute") is False, "render_governance can_execute must be false")
    for key in ("declared_prop_lane_count_reported", "declared_prop_routes_expected"):
        value = governance.get(key)
        _require(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0,
            f"render_governance {key} must be a non-negative integer",
        )

    scorecard = observations.get("frozen_scorecard")
    _require(isinstance(scorecard, Mapping), "observations.frozen_scorecard is required")
    _require(
        _text(scorecard.get("evidence_source")) in evidence_by_id,
        "frozen_scorecard evidence_source is unknown",
    )
    _require(bool(_text(scorecard.get("inventory_version"))), "frozen_scorecard inventory_version is required")
    _sha256(scorecard.get("inventory_digest"), "frozen_scorecard inventory_digest")
    inventory_count = scorecard.get("inventory_route_count")
    verified_count = scorecard.get("verified_route_count")
    _require(
        isinstance(inventory_count, int) and not isinstance(inventory_count, bool) and inventory_count > 0,
        "frozen_scorecard inventory_route_count must be positive",
    )
    _require(
        isinstance(verified_count, int)
        and not isinstance(verified_count, bool)
        and 0 <= verified_count <= inventory_count,
        "frozen_scorecard verified_route_count must be between 0 and inventory_route_count",
    )
    certified_count = scorecard.get("independently_certified_route_count")
    _require(
        isinstance(certified_count, int)
        and not isinstance(certified_count, bool)
        and 0 <= certified_count <= inventory_count,
        "frozen_scorecard independently_certified_route_count must be between 0 and inventory_route_count",
    )
    _number(scorecard.get("engineering_restoration_progress"), "frozen_scorecard engineering_restoration_progress")
    coverage = _number(
        scorecard.get("independently_verified_production_coverage"),
        "frozen_scorecard independently_verified_production_coverage",
    )
    _require(
        abs(coverage - (verified_count / inventory_count)) <= 0.0005,
        "frozen_scorecard independently_verified_production_coverage does not match verified_route_count/inventory_route_count",
    )
    _require(bool(_text(scorecard.get("overall_status"))), "frozen_scorecard overall_status is required")
    verdict_blockers = scorecard.get("verdict_blockers")
    _require(isinstance(verdict_blockers, list), "frozen_scorecard verdict_blockers must be a list")
    _require(
        all(isinstance(blocker, str) and blocker.strip() for blocker in verdict_blockers),
        "frozen_scorecard verdict_blockers must contain non-empty strings",
    )
    _require(scorecard.get("can_execute") is False, "frozen_scorecard can_execute must be false")
    _require(
        scorecard.get("terminal_authority") == TERMINAL_AUTHORITY,
        "frozen_scorecard terminal_authority must be V17_TERMINAL_REDUCER",
    )

    mcp = observations.get("mcp_candidate")
    _require(isinstance(mcp, Mapping), "observations.mcp_candidate is required")
    _require(_text(mcp.get("evidence_source")) in evidence_by_id, "mcp_candidate evidence_source is unknown")
    mcp_pr_number = mcp.get("source_pr")
    _require(
        isinstance(mcp_pr_number, int) and not isinstance(mcp_pr_number, bool) and mcp_pr_number > 0,
        "mcp_candidate source_pr must be a positive integer",
    )
    mcp_sha = _sha40(mcp.get("deployed_sha"), "mcp_candidate deployed_sha")
    _require(
        _sha40(mcp.get("production_backend_sha"), "mcp_candidate production_backend_sha") == health_sha,
        "mcp_candidate production_backend_sha must match render_health",
    )
    _require(isinstance(mcp.get("live"), bool), "mcp_candidate live must be a bool")
    _require(isinstance(mcp.get("revision_parity"), bool), "mcp_candidate revision_parity must be a bool")
    _require(
        mcp["revision_parity"] == (mcp_sha == health_sha),
        "mcp_candidate revision_parity does not match the recorded SHAs",
    )
    mcp_pr = work_by_id.get(f"pr:{mcp_pr_number}")
    _require(mcp_pr is not None, f"mcp_candidate source PR #{mcp_pr_number} is missing")
    _require(mcp_pr.get("state") == "merged", f"mcp_candidate source PR #{mcp_pr_number} is not merged")
    _require(mcp_pr.get("merge_sha") == mcp_sha, "mcp_candidate deployed_sha must equal source PR merge_sha")
    _require(
        any(
            item.get("kind") == "deployment"
            and item.get("source_pr") == mcp_pr_number
            and item.get("deployed_sha") == mcp_sha
            for item in deployments
        ),
        "mcp_candidate deployment is missing from work_items",
    )

    github = observations.get("github_snapshot")
    _require(isinstance(github, Mapping), "observations.github_snapshot is required")
    _require(_text(github.get("evidence_source")) in evidence_by_id, "github_snapshot evidence_source is unknown")
    _sha40(github.get("main_sha"), "github_snapshot main_sha")

    worker = observations.get("worker_liveness")
    _require(isinstance(worker, Mapping), "observations.worker_liveness is required")
    worker_source = _text(worker.get("evidence_source"))
    _require(worker_source in evidence_by_id, "worker_liveness evidence_source is unknown")
    _require(isinstance(worker.get("live"), bool), "worker_liveness live must be a bool")
    worker_sha = _sha40(worker.get("sha"), "worker_liveness sha")

    facts = observations.get("acceptance_facts")
    _require(isinstance(facts, Mapping), "observations.acceptance_facts is required")
    _require(
        set(facts) == set(REQUIRED_ACCEPTANCE_FACTS),
        "acceptance_facts must contain exactly these keys: " + ", ".join(REQUIRED_ACCEPTANCE_FACTS),
    )
    for key in REQUIRED_ACCEPTANCE_FACTS:
        _require(isinstance(facts[key], bool), f"acceptance_facts.{key} must be a bool")
    expected_bindings = {
        "runtime_v17_live": (
            health.get("http_status") == 200
            and health.get("runtime_generation") == "V17_ACTIVE"
            and health.get("can_execute") is False
            and health.get("global_terminal_authority") == TERMINAL_AUTHORITY
        ),
        "worker_live_at_deployed_sha": worker["live"] and worker_sha == health_sha,
        "baseline_mlb_nfl_inputs_verified": {"MLB", "NFL"}.issubset(ready_set),
        "mlb_specialist_ready": "MLB" in ready_set,
        "nfl_artifact_and_calibrator_proven": bool(model_version and calibration_version and training_n > 0),
        "mlb_baseline_certification_accepted": ("MLB" in ready_set and certified_count >= 1),
        "mcp_candidate_service_live": mcp["live"] is True,
    }
    for key, expected in expected_bindings.items():
        _require(
            facts[key] is expected,
            f"acceptance_facts.{key} contradicts the recorded observations",
        )
    implications = {
        "nba_independent_certification_accepted": (
            "nba_certified_artifact_and_calibrator",
            "nba_w3std_historical_provenance_verified",
        ),
        "six_sport_independent_certification_accepted": ("remaining_sports_certified",),
        "player_prop_publication_restored": (
            "player_prop_immutable_receipt_verified",
            "exact_line_and_official_settlement_accepted",
        ),
        "authenticated_gpt_scoring_and_receipt_retrieval": ("authenticated_connectivity_end_to_end",),
    }
    for dependent, requirements in implications.items():
        if facts[dependent]:
            for required in requirements:
                _require(
                    facts[required],
                    f"acceptance_facts.{dependent} requires acceptance_facts.{required}",
                )
    _require(
        not facts["lower_bounds_and_terminal_eligibility_verified"] or verified_count > 0,
        "acceptance_facts.lower_bounds_and_terminal_eligibility_verified contradicts zero verified routes",
    )
    return dict(observations)


def _validate_reported_estimate(document: Mapping[str, Any]) -> dict[str, Any]:
    estimate = document.get("reported_owner_estimate")
    _require(isinstance(estimate, Mapping), "reported_owner_estimate must be an object")
    _number(estimate.get("percentage"), "reported_owner_estimate percentage", maximum=100.0)
    _require(
        estimate.get("reconciled") is False,
        "reported owner estimate must stay unreconciled; it cannot be a completion input",
    )
    _require(bool(_text(estimate.get("note"))), "reported_owner_estimate note is required")
    return dict(estimate)


def _resolve_observation_path(observations: Mapping[str, Any], path: Any) -> Any:
    text = _text(path)
    _require(bool(text), "observation path is required")
    current: Any = observations
    for part in text.split("."):
        _require(
            isinstance(current, Mapping) and part in current,
            f"unknown observation path: {text}",
        )
        current = current[part]
    return current


def _derive_gate(
    gate: Mapping[str, Any],
    *,
    observations: Mapping[str, Any],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    work_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Compute a gate status from observations or explicit evidence rules."""
    derivation = gate["derivation"]
    dtype = derivation["type"]
    if dtype == "OBSERVATION_TRUE":
        key = _text(derivation.get("key"))
        _require(
            key in observations["acceptance_facts"],
            f"gate {gate['gate_id']} derivation key is unknown: {key!r}",
        )
        condition = observations["acceptance_facts"][key] is True
        source = f"acceptance_facts.{key}"
    elif dtype == "MERGED_WORK":
        ref = _text(derivation.get("ref"))
        item = work_by_id.get(ref)
        _require(item is not None, f"gate {gate['gate_id']} derivation references unknown work item: {ref!r}")
        _require(item["kind"] == "pull_request", f"gate {gate['gate_id']} MERGED_WORK must reference a pull request: {ref}")
        condition = item["state"] == "merged"
        source = f"work[{ref}].state"
    elif dtype == "DEPLOYED_REVISION":
        ref = _text(derivation.get("deployment_ref"))
        item = work_by_id.get(ref)
        _require(
            item is not None and item["kind"] == "deployment",
            f"gate {gate['gate_id']} DEPLOYED_REVISION must reference a deployment: {ref!r}",
        )
        runtime_sha = _resolve_observation_path(observations, derivation.get("runtime_sha_path"))
        condition = item["state"] == "deployed" and item["deployed_sha"] == runtime_sha
        source = f"work[{ref}].deployed_sha"
    elif dtype == "SHA_MATCH":
        left = _resolve_observation_path(observations, derivation.get("left"))
        right = _resolve_observation_path(observations, derivation.get("right"))
        condition = isinstance(left, str) and isinstance(right, str) and bool(left) and left == right
        source = f"{derivation.get('left')} == {derivation.get('right')}"
    else:
        raise ValueError(f"gate {gate['gate_id']} has unknown derivation type: {dtype!r}")

    independent_refs = sorted(
        ref
        for ref in gate["evidence_refs"]
        if evidence_by_id[ref].get("independently_verified") is True
    )
    non_verifiable_work = sorted(
        ref
        for ref in gate["work_item_refs"]
        if work_by_id[ref].get("state") not in VERIFIABLE_WORK_ITEM_STATES
    )
    if condition and independent_refs and not non_verifiable_work:
        status = "VERIFIED"
    elif condition or any(work_by_id[ref].get("state") == "open" for ref in gate["work_item_refs"]):
        status = "IN_PROGRESS"
    else:
        status = "BLOCKED"
    detail = {
        "type": dtype,
        "source": source,
        "condition_met": bool(condition),
        "independent_evidence_refs": independent_refs,
        "non_verifiable_work_refs": non_verifiable_work,
    }
    return status, detail


def _validate_milestones(
    document: Mapping[str, Any],
    *,
    observations: Mapping[str, Any],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    work_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    milestones = document.get("milestones")
    _require(isinstance(milestones, list) and bool(milestones), "milestones must be a non-empty list")
    by_id: dict[str, dict[str, Any]] = {}
    gate_ids: set[str] = set()
    for index, raw in enumerate(milestones):
        _require(isinstance(raw, Mapping), f"milestones[{index}] must be an object")
        milestone = dict(raw)
        milestone_id = _text(milestone.get("milestone_id"))
        _require(bool(milestone_id), f"milestones[{index}].milestone_id is required")
        _require(milestone_id in MILESTONE_IDS, f"unknown milestone id: {milestone_id}")
        _require(milestone_id not in by_id, f"duplicate milestone id: {milestone_id}")
        _require(bool(_text(milestone.get("title"))), f"milestone {milestone_id} needs a title")
        _require(bool(_text(milestone.get("owner"))), f"milestone {milestone_id} needs an owner")
        gates = milestone.get("gates")
        _require(isinstance(gates, list) and bool(gates), f"milestone {milestone_id} needs at least one gate")
        for gate_index, raw_gate in enumerate(gates):
            _require(isinstance(raw_gate, Mapping), f"milestone {milestone_id} gate[{gate_index}] must be an object")
            gate = dict(raw_gate)
            gate_id = _text(gate.get("gate_id"))
            _require(bool(gate_id), f"milestone {milestone_id} gate[{gate_index}].gate_id is required")
            _require(gate_id not in gate_ids, f"duplicate gate id: {gate_id}")
            gate_ids.add(gate_id)
            _require(bool(_text(gate.get("requirement"))), f"gate {gate_id} needs a requirement")
            _require(
                "status" not in gate,
                f"gate {gate_id} must not declare status; derive it from observations or an evidence rule",
            )
            derivation = gate.get("derivation")
            _require(isinstance(derivation, Mapping), f"gate {gate_id} derivation must be an object")
            dtype = derivation.get("type")
            _require(dtype in DERIVATION_TYPES, f"gate {gate_id} has unknown derivation type: {dtype!r}")
            if dtype == "OBSERVATION_TRUE":
                key = _text(derivation.get("key"))
                _require(
                    key in observations["acceptance_facts"],
                    f"gate {gate_id} derivation key is unknown: {key!r}",
                )
            elif dtype == "MERGED_WORK":
                ref = _text(derivation.get("ref"))
                _require(ref in work_by_id, f"gate {gate_id} derivation references unknown work item: {ref!r}")
            elif dtype == "DEPLOYED_REVISION":
                ref = _text(derivation.get("deployment_ref"))
                _require(ref in work_by_id, f"gate {gate_id} derivation references unknown deployment: {ref!r}")
                _resolve_observation_path(observations, derivation.get("runtime_sha_path"))
            elif dtype == "SHA_MATCH":
                for field in ("left", "right"):
                    path = derivation.get(field)
                    _require(bool(_text(path)), f"gate {gate_id} derivation {field} is required")
                    _resolve_observation_path(observations, path)
            evidence_refs = gate.get("evidence_refs")
            _require(isinstance(evidence_refs, list), f"gate {gate_id} evidence_refs must be a list")
            _require(
                len(set(evidence_refs)) == len(evidence_refs),
                f"gate {gate_id} evidence_refs must be unique",
            )
            for ref in evidence_refs:
                _require(isinstance(ref, str) and ref in evidence_by_id, f"gate {gate_id} has unknown evidence ref: {ref!r}")
            work_item_refs = gate.get("work_item_refs")
            _require(isinstance(work_item_refs, list), f"gate {gate_id} work_item_refs must be a list")
            _require(
                len(set(work_item_refs)) == len(work_item_refs),
                f"gate {gate_id} work_item_refs must be unique",
            )
            for ref in work_item_refs:
                _require(isinstance(ref, str) and ref in work_by_id, f"gate {gate_id} has unknown work item ref: {ref!r}")
            blockers = gate.get("blockers")
            _require(isinstance(blockers, list), f"gate {gate_id} blockers must be a list")
            _require(
                all(isinstance(blocker, str) and blocker.strip() for blocker in blockers),
                f"gate {gate_id} blockers must be non-empty strings",
            )
            _require(len(set(blockers)) == len(blockers), f"gate {gate_id} blockers must be unique")
            status, _ = _derive_gate(
                gate,
                observations=observations,
                evidence_by_id=evidence_by_id,
                work_by_id=work_by_id,
            )
            if status == "VERIFIED":
                _require(not blockers, f"verified gate {gate_id} cannot carry blockers")
                _require(bool(evidence_refs), f"verified gate {gate_id} needs evidence references")
            else:
                _require(bool(blockers), f"non-verified gate {gate_id} must name at least one blocker")
        by_id[milestone_id] = milestone
    _require(
        set(by_id) == set(MILESTONE_IDS),
        "milestones must cover exactly these eight ids: " + ", ".join(MILESTONE_IDS),
    )
    return by_id


def validate_ledger(document: Mapping[str, Any]) -> None:
    """Fail closed on any ledger that could overstate restoration."""
    _require(isinstance(document, Mapping), "ledger root must be an object")
    _require(document.get("ledger_version") == LEDGER_VERSION, "unsupported ledger_version")
    _timestamp(document.get("as_of"), "as_of")
    _require(document.get("can_execute") is False, "ledger can_execute must be false")
    _require(document.get("terminal_authority") == TERMINAL_AUTHORITY, "ledger terminal_authority must be V17_TERMINAL_REDUCER")
    _require(bool(_text(document.get("scope"))), "ledger scope is required")
    _forbid_execution(document, "ledger")
    _validate_reported_estimate(document)
    _require(isinstance(document.get("measurement_policy"), Mapping) and bool(document["measurement_policy"]), "measurement_policy is required")
    evidence_by_id = _validate_evidence_sources(document)
    work_by_id, _ = _validate_work_items(document, evidence_by_id)
    observations = _validate_observations(
        document,
        evidence_by_id=evidence_by_id,
        work_items=list(work_by_id.values()),
        work_by_id=work_by_id,
    )
    _validate_milestones(
        document,
        observations=observations,
        evidence_by_id=evidence_by_id,
        work_by_id=work_by_id,
    )


def _resolved_work_item(item: Mapping[str, Any]) -> dict[str, Any]:
    if item["kind"] == "deployment":
        return {
            "ref": item["id"],
            "kind": "deployment",
            "title": item["title"],
            "owner": item["owner"],
            "state": "deployed",
            "sha": item["deployed_sha"],
            "deployed_sha": item["deployed_sha"],
            "source_pr": item["source_pr"],
            "reference": item["reference"],
            "evidence_ref": item["evidence_ref"],
        }
    merged = item["state"] == "merged"
    return {
        "ref": item["id"],
        "kind": "pull_request",
        "title": item["title"],
        "owner": item["owner"],
        "state": item["state"],
        "draft": item["draft"],
        "pr": item["number"],
        "sha": item["merge_sha"] if merged else item["head_sha"],
        "head_sha": item["head_sha"],
        "merge_sha": item.get("merge_sha"),
        "merged_at": item.get("merged_at"),
        "deployed_sha": item.get("deployed_sha"),
        "url": item["url"],
        "change_summary": item.get("change_summary"),
    }


def _pr_references(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    refs = []
    for item in items:
        if item["kind"] != "pull_request":
            continue
        merged = item["state"] == "merged"
        refs.append({
            "ref": item["ref"],
            "pr": item["pr"],
            "sha": item["merge_sha"] if merged else item["head_sha"],
            "state": item["state"],
            "draft": item["draft"],
        })
    return sorted(refs, key=lambda row: row["pr"])


def reconcile_ledger(document: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and compute the reconciled two-track reading from one ledger."""
    validate_ledger(document)
    evidence_sources = [dict(source) for source in document["evidence_sources"]]
    evidence_by_id = {source["id"]: source for source in evidence_sources}
    raw_work_items = {item["id"]: item for item in document["work_items"]}
    observations = dict(document["observations"])
    scorecard = observations["frozen_scorecard"]

    milestone_reports: list[dict[str, Any]] = []
    for milestone_id in MILESTONE_IDS:
        milestone = next(
            row for row in document["milestones"] if row["milestone_id"] == milestone_id
        )
        gate_reports: list[dict[str, Any]] = []
        verified_count = 0
        in_progress_count = 0
        blocked_count = 0
        milestone_work: dict[str, dict[str, Any]] = {}
        acceptance_work: dict[str, dict[str, Any]] = {}
        acceptance_evidence: set[str] = set()
        blocker_set: set[str] = set()
        for gate in milestone["gates"]:
            status, derivation_detail = _derive_gate(
                gate,
                observations=observations,
                evidence_by_id=evidence_by_id,
                work_by_id=raw_work_items,
            )
            if status == "VERIFIED":
                verified_count += 1
                acceptance_evidence.update(gate["evidence_refs"])
            elif status == "IN_PROGRESS":
                in_progress_count += 1
            else:
                blocked_count += 1
            blocker_set.update(gate["blockers"])
            resolved = [_resolved_work_item(raw_work_items[ref]) for ref in gate["work_item_refs"]]
            for item in resolved:
                milestone_work[item["ref"]] = item
                if status == "VERIFIED":
                    acceptance_work[item["ref"]] = item
            gate_reports.append({
                "gate_id": gate["gate_id"],
                "requirement": gate["requirement"],
                "status": status,
                "credited": status == "VERIFIED",
                "derivation": dict(gate["derivation"]),
                "derivation_detail": derivation_detail,
                "evidence_refs": list(gate["evidence_refs"]),
                "work_item_refs": list(gate["work_item_refs"]),
                "work_items": resolved,
                "blockers": list(gate["blockers"]),
            })
        total_gates = len(gate_reports)
        completion = round(100.0 * verified_count / total_gates, 1)
        if verified_count == total_gates:
            milestone_status = "COMPLETE"
        elif verified_count or in_progress_count:
            milestone_status = "IN_PROGRESS"
        else:
            milestone_status = "BLOCKED"
        all_work = sorted(milestone_work.values(), key=lambda row: row["ref"])
        milestone_reports.append({
            "milestone_id": milestone_id,
            "title": milestone["title"],
            "owner": milestone["owner"],
            "completion_percentage": completion,
            "status": milestone_status,
            "verified_gates": verified_count,
            "in_progress_gates": in_progress_count,
            "blocked_gates": blocked_count,
            "total_gates": total_gates,
            "acceptance_evidence": sorted(acceptance_evidence),
            "acceptance_work_items": sorted(acceptance_work.values(), key=lambda row: row["ref"]),
            "blockers": sorted(blocker_set),
            "gates": gate_reports,
            "work_items": all_work,
            "pr_references": _pr_references(all_work),
        })

    gate_total = sum(row["total_gates"] for row in milestone_reports)
    gate_verified = sum(row["verified_gates"] for row in milestone_reports)
    gate_in_progress = sum(row["in_progress_gates"] for row in milestone_reports)
    gate_blocked = sum(row["blocked_gates"] for row in milestone_reports)
    overall_completion = round(
        sum(row["completion_percentage"] for row in milestone_reports) / len(MILESTONE_IDS),
        1,
    )
    coverage = float(scorecard["independently_verified_production_coverage"])
    verified_routes = int(scorecard["verified_route_count"])
    inventory_routes = int(scorecard["inventory_route_count"])
    scorecard_coverage_complete = (
        coverage == 1.0
        and verified_routes == inventory_routes
        and scorecard["overall_status"] == "COMPLETE"
    )
    publication_readback_complete = observations["render_governance"]["probability_publishable"] is True
    production_coverage_complete = scorecard_coverage_complete and publication_readback_complete
    all_gates_verified = gate_verified == gate_total
    if all_gates_verified and not production_coverage_complete:
        raise ValueError(
            "all gates are VERIFIED but frozen scorecard production coverage or publication readback is incomplete; "
            "cannot claim 100% restoration"
        )

    overall_blockers: set[str] = set()
    for row in milestone_reports:
        overall_blockers.update(row["blockers"])
    overall_blockers.update(str(blocker) for blocker in scorecard["verdict_blockers"])
    if not scorecard_coverage_complete:
        overall_blockers.add("FROZEN_SCORECARD_PRODUCTION_COVERAGE_INCOMPLETE")
    if not publication_readback_complete:
        overall_blockers.add("PRODUCTION_PUBLICATION_READBACK_INCOMPLETE")
    if gate_in_progress or gate_blocked:
        overall_blockers.add("UNVERIFIED_RESTORATION_GATES")
    overall_status = (
        "COMPLETE" if all_gates_verified and production_coverage_complete else "WORKING_NOT_COMPLETE"
    )
    reported = dict(document["reported_owner_estimate"])
    reported["used_in_completion"] = False
    reported["difference_from_completion_percentage_points"] = round(
        float(reported["percentage"]) - overall_completion, 1
    )
    scorecard_cross_check = {
        "inventory_version": scorecard["inventory_version"],
        "inventory_digest": scorecard["inventory_digest"],
        "engineering_restoration_progress_percentage": round(
            float(scorecard["engineering_restoration_progress"]) * 100.0, 2
        ),
        "independently_verified_production_coverage_percentage": round(coverage * 100.0, 1),
        "verified_route_count": verified_routes,
        "inventory_route_count": inventory_routes,
        "overall_status": scorecard["overall_status"],
        "relationship": document["measurement_policy"].get("scorecard_relationship", ""),
    }

    return {
        "ledger_version": document["ledger_version"],
        "ledger_digest": ledger_digest(document),
        "as_of": document["as_of"],
        "scope": document["scope"],
        "overall_status": overall_status,
        "restored": overall_status == "COMPLETE",
        "completion_metric": "EQUAL_WEIGHT_MILESTONE_GATE_COMPLETION",
        "completion_percentage": overall_completion,
        "independently_verified_production_coverage_percentage": round(coverage * 100.0, 1),
        "verified_route_count": verified_routes,
        "inventory_route_count": inventory_routes,
        "scorecard_cross_check": scorecard_cross_check,
        "publication_readback": {
            "probability_publishable": observations["render_governance"]["probability_publishable"],
            "required_for_restored": True,
        },
        "gate_summary": {
            "verified": gate_verified,
            "in_progress": gate_in_progress,
            "blocked": gate_blocked,
            "total": gate_total,
        },
        "overall_blockers": sorted(overall_blockers),
        "reported_owner_estimate": reported,
        "milestones": milestone_reports,
        "work_items": [
            _resolved_work_item(raw_work_items[item_id])
            for item_id in sorted(raw_work_items)
        ],
        "evidence_sources": evidence_sources,
        "observations": observations,
        "measurement_policy": dict(document["measurement_policy"]),
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": CAN_EXECUTE,
        "dry_run_only": DRY_RUN_ONLY,
    }


def _format_sha(value: Any) -> str:
    return f"`{value}`" if isinstance(value, str) and value else "none"


def _format_work_item(item: Mapping[str, Any]) -> str:
    if item["kind"] == "deployment":
        return (
            f"`{item['ref']}` deployed `{item['deployed_sha']}` "
            f"(source #{item['source_pr']})"
        )
    if item["state"] == "merged":
        return (
            f"#{item['pr']} merged, head `{item['head_sha']}`, "
            f"merge `{item['merge_sha']}`"
        )
    return (
        f"#{item['pr']} {item['state']}, draft={str(item['draft']).lower()}, "
        f"head `{item['sha']}`"
    )


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render a deterministic human-readable view of one reconciled report."""
    lines: list[str] = []
    lines.append("# WOW V17 - Reconciled Restoration Ledger")
    lines.append("")
    gate_summary = report["gate_summary"]
    scorecard = report["scorecard_cross_check"]
    lines.append(f"**As of:** `{report['as_of']}`")
    lines.append(f"**Ledger status:** `{report['overall_status']}`")
    lines.append(f"**Completion metric:** `{report['completion_metric']}`")
    lines.append(
        f"**Milestone gate completion:** `{report['completion_percentage']:.1f}%` "
        f"({gate_summary['verified']}/{gate_summary['total']} gates verified; "
        f"{gate_summary['in_progress']} in progress; {gate_summary['blocked']} blocked)"
    )
    lines.append(
        "**Frozen scorecard engineering progress:** "
        f"`{scorecard['engineering_restoration_progress_percentage']:.2f}%`"
    )
    lines.append(
        "**Independently verified production coverage:** "
        f"`{report['independently_verified_production_coverage_percentage']:.1f}%` "
        f"({report['verified_route_count']}/{report['inventory_route_count']} routes)"
    )
    lines.append(
        "**Publication readback:** "
        f"`probability_publishable={str(report['publication_readback']['probability_publishable']).lower()}`"
    )
    lines.append(f"**Terminal authority:** `{report['terminal_authority']}`")
    lines.append(f"**can_execute:** `{str(report['can_execute']).lower()}`")
    lines.append(f"**Ledger digest:** `{report['ledger_digest']}`")
    lines.append("")
    estimate = report["reported_owner_estimate"]
    lines.append(
        f"The reported `{estimate['percentage']}%` owner estimate is **unreconciled** and is "
        "not used in the milestone gate completion percentage; it is "
        f"`{estimate['difference_from_completion_percentage_points']:.1f}` percentage points "
        "above it. Gate statuses are derived from observations or explicit evidence rules. "
        "Only `VERIFIED` gates earn credit, and a `VERIFIED` gate needs independent evidence. "
        "Owner-reported facts alone, and open, draft or merged engineering work, never earn "
        "model-restoration credit."
    )
    lines.append("")
    lines.append(
        "The frozen scorecard is a separate route-weighted measurement frame: "
        f"`{scorecard['engineering_restoration_progress_percentage']:.2f}%` engineering "
        f"progress and `{scorecard['independently_verified_production_coverage_percentage']:.1f}%` "
        f"verified production coverage across {scorecard['inventory_route_count']} routes. "
        "It is not replaced by the equal-weight milestone gate metric."
    )
    lines.append("")
    lines.append("## Milestones")
    lines.append("")
    lines.append("| Milestone | Owner | Completion | Verified gates | Status |")
    lines.append("| --- | --- | ---: | ---: | --- |")
    for milestone in report["milestones"]:
        lines.append(
            f"| `{milestone['milestone_id']}` - {milestone['title']} | "
            f"`{milestone['owner']}` | {milestone['completion_percentage']:.1f}% | "
            f"{milestone['verified_gates']}/{milestone['total_gates']} | "
            f"`{milestone['status']}` |"
        )
    lines.append("")
    lines.append("## Milestone detail")
    lines.append("")
    for milestone in report["milestones"]:
        lines.append(
            f"### `{milestone['milestone_id']}` - {milestone['title']}"
        )
        lines.append("")
        lines.append(f"- **Owner:** `{milestone['owner']}`")
        lines.append(
            f"- **Completion:** `{milestone['completion_percentage']:.1f}%` "
            f"({milestone['verified_gates']}/{milestone['total_gates']} gates verified)"
        )
        lines.append(f"- **Status:** `{milestone['status']}`")
        if milestone["acceptance_evidence"]:
            lines.append(
                "- **Acceptance evidence:** "
                + ", ".join(f"`{ref}`" for ref in milestone["acceptance_evidence"])
            )
        if milestone["blockers"]:
            lines.append(
                "- **Blockers:** " + ", ".join(f"`{code}`" for code in milestone["blockers"])
            )
        else:
            lines.append("- **Blockers:** none")
        if milestone["pr_references"]:
            lines.append(
                "- **PR/SHA references:** "
                + "; ".join(
                    f"#{row['pr']} {row['state']} `{row['sha']}`"
                    for row in milestone["pr_references"]
                )
            )
        lines.append("")
        for gate in milestone["gates"]:
            lines.append(f"- **`{gate['gate_id']}`** - `{gate['status']}`")
            lines.append(f"  - Requirement: {gate['requirement']}")
            lines.append(
                f"  - Derived status: `{gate['derivation_detail']['type']}` from "
                f"`{gate['derivation_detail']['source']}` "
                f"(condition_met={str(gate['derivation_detail']['condition_met']).lower()})"
            )
            if gate["work_items"]:
                lines.append(
                    "  - PR/SHA: "
                    + "; ".join(_format_work_item(item) for item in gate["work_items"])
                )
            else:
                lines.append("  - PR/SHA: none")
            if gate["evidence_refs"]:
                lines.append(
                    "  - Evidence: "
                    + ", ".join(f"`{ref}`" for ref in gate["evidence_refs"])
                )
            else:
                lines.append("  - Evidence: none")
            if gate["blockers"]:
                lines.append(
                    "  - Blocker: " + ", ".join(f"`{code}`" for code in gate["blockers"])
                )
            else:
                lines.append("  - Blocker: none")
        lines.append("")

    lines.append("## Overall blockers")
    lines.append("")
    for blocker in report["overall_blockers"]:
        lines.append(f"- `{blocker}`")
    lines.append("")
    lines.append("## Work item register")
    lines.append("")
    lines.append("| Ref | Kind | Owner | State | SHA | Notes |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for item in report["work_items"]:
        if item["kind"] == "deployment":
            notes = f"source #{item['source_pr']}; evidence `{item['evidence_ref']}`"
            state = "deployed"
            sha = _format_sha(item["sha"])
        else:
            state = f"{item['state']}, draft={str(item['draft']).lower()}"
            if item["state"] == "merged":
                sha = f"head {_format_sha(item['head_sha'])}, merge {_format_sha(item['merge_sha'])}"
            else:
                sha = f"head {_format_sha(item['head_sha'])}"
            notes = item.get("change_summary") or ""
        lines.append(
            f"| `{item['ref']}` | {item['kind']} | `{item['owner']}` | {state} | {sha} | {notes} |"
        )
    lines.append("")
    lines.append("## Evidence sources")
    lines.append("")
    lines.append("| Evidence | Kind | Independently verified | Reference |")
    lines.append("| --- | --- | --- | --- |")
    for source in report["evidence_sources"]:
        lines.append(
            f"| `{source['id']}` | {source['kind']} | "
            f"{str(source['independently_verified']).lower()} | {source['reference']} |"
        )
    lines.append("")
    lines.append("## Measurement rules")
    lines.append("")
    for key, value in report["measurement_policy"].items():
        lines.append(f"- **`{key}`:** {value}")
    lines.append("")
    return "\n".join(lines)


def build_ledger(
    path: str | Path = DEFAULT_LEDGER,
    *,
    expected_digest: str | None = EXPECTED_LEDGER_DIGEST,
) -> dict[str, Any]:
    document = load_ledger(path)
    verify_ledger_freeze(document, expected_digest=expected_digest)
    report = reconcile_ledger(document)
    _require(report["can_execute"] is False, "reconciled report granted execution authority")
    return report


def _summary(report: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ledger_version": report["ledger_version"],
        "ledger_digest": report["ledger_digest"],
        "as_of": report["as_of"],
        "overall_status": report["overall_status"],
        "restored": report["restored"],
        "completion_metric": report["completion_metric"],
        "completion_percentage": report["completion_percentage"],
        "independently_verified_production_coverage_percentage": report[
            "independently_verified_production_coverage_percentage"
        ],
        "verified_route_count": report["verified_route_count"],
        "inventory_route_count": report["inventory_route_count"],
        "scorecard_cross_check": report["scorecard_cross_check"],
        "publication_readback": report["publication_readback"],
        "gate_summary": report["gate_summary"],
        "reported_owner_estimate": report["reported_owner_estimate"],
        "milestones": [
            {
                "milestone_id": row["milestone_id"],
                "owner": row["owner"],
                "completion_percentage": row["completion_percentage"],
                "verified_gates": row["verified_gates"],
                "total_gates": row["total_gates"],
                "status": row["status"],
                "blockers": row["blockers"],
            }
            for row in report["milestones"]
        ],
        "terminal_authority": report["terminal_authority"],
        "can_execute": report["can_execute"],
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Read-only WOW V17 reconciled restoration ledger"
    )
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--verify-freeze", action="store_true")
    parser.add_argument("--full", action="store_true", help="print the complete reconciled report")
    parser.add_argument("--markdown", action="store_true", help="print the human-readable ledger")
    args = parser.parse_args(argv)
    report = build_ledger(args.ledger)
    if args.verify_freeze:
        print(report["ledger_digest"])
        return
    if args.markdown:
        print(render_markdown(report), end="")
        return
    print(json.dumps(report if args.full else _summary(report), indent=2, sort_keys=True))


__all__ = [
    "CAN_EXECUTE",
    "DEFAULT_LEDGER",
    "DEFAULT_MARKDOWN",
    "DRY_RUN_ONLY",
    "EXPECTED_LEDGER_DIGEST",
    "LEDGER_VERSION",
    "MILESTONE_IDS",
    "TERMINAL_AUTHORITY",
    "build_ledger",
    "ledger_digest",
    "load_ledger",
    "reconcile_ledger",
    "render_markdown",
    "validate_ledger",
    "verify_ledger_freeze",
]


if __name__ == "__main__":
    main()
