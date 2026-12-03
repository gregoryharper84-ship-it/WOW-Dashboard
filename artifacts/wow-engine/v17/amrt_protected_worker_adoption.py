"""Protected existing-worker invocation for AMRT's five specialist adapters.

No new supervisor, lease, approval, model or wager execution. This helper must
be called only from a protected-main checkout after the existing mutation lease
fence. It reads current GitHub issue and heartbeat evidence via GitHub Actions
token and persists attributed held/routed decisions using the canonical ledger.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from v17.agent_identity_policy import QA_CHECK, RELEASE_CHECK
from v17.amrt_authenticated_worker_handoff import persist_authenticated_specialist_handoff
from v17.amrt_evidence_producer import PublishResult, publish_missing
from v17.amrt_operating_loop import (
    CycleDecision, bounded_cycle, cycle_evidence_from_ledger,
)
from v17.amrt_repair_binding import REPO_ROOT, bindable_numbers, load_candidates
from v17.amrt_repair_target_evidence import bind_repair_target, read_required_check_runs
from v17.amrt_specialist_agents import AGENT_TO_EXISTING_ROLE
from v17.engineering_receipts import record_receipt
from v17.persistent_worker_safety import Lease
from v17.required_checks_deploy import required_checks_state

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
MAX_COMMENT_PAGES = 10
ALLOWED_GITHUB_PATH = re.compile(
    r"^/repos/gregoryharper84-ship-it/WOW-Dashboard/"
    r"(?:issues/[0-9]+"
    r"|issues/1138/comments\?per_page=100&page=[0-9]+"
    r"|pulls\?state=open&per_page=100&page=[0-9]+"
    r"|pulls/[0-9]+/files\?per_page=100&page=1"
    # Bound repair-target stage evidence: the exact pull, its submitted
    # reviews, the ruleset-required checks at that head, and main's head for
    # base currency. Read-only and bounded; nothing else is reachable.
    r"|pulls/[0-9]+"
    r"|pulls/[0-9]+/reviews\?per_page=100&page=[0-9]+"
    r"|commits/[0-9a-f]{40}/check-runs\?check_name=[A-Za-z0-9%._~-]+"
    r"&filter=latest&per_page=100&page=1"
    r"|branches/main)$"
)
LEDGER_TABLE = "wow_engineering_attempt_receipts"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
HEARTBEAT_FIELD = re.compile(r"^- ([a-z_]+): ([^\r\n]+)$", re.MULTILINE)
CYCLE_PATH = Path("artifacts/wow-engine/v17/.agent-handoff/amrt-cycle.json")


def _must(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(code)


def github_read(path: str, token: str) -> Any:
    """Read only explicitly allowlisted authenticated repository records."""
    _must(bool(ALLOWED_GITHUB_PATH.fullmatch(path)) and bool(token), "AMRT_GITHUB_READ_NOT_AUTHORIZED")
    request = Request(
        "https://api.github.com" + path,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "WOW-V17-AMRT-protected-worker-readonly",
        },
    )
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def _canonical_heartbeat(
    read: Callable[[str], Any], *, lease_group: str,
) -> dict[str, str]:
    marker = "<!-- WOW_DUAL_STREAM_HEARTBEAT:" + lease_group + " -->"
    matches: list[str] = []
    for page in range(1, MAX_COMMENT_PAGES + 1):
        rows = read(f"/repos/{REPO}/issues/1138/comments?per_page=100&page={page}")
        _must(isinstance(rows, list), "AMRT_HEARTBEAT_SOURCE_INVALID")
        for item in rows:
            if not isinstance(item, dict):
                raise ValueError("AMRT_HEARTBEAT_SOURCE_INVALID")
            body = item.get("body")
            if isinstance(body, str) and marker in body:
                matches.append(body)
        if len(rows) < 100:
            break
    else:
        raise ValueError("AMRT_HEARTBEAT_INVENTORY_NOT_EXHAUSTIVE")
    _must(len(matches) == 1, "AMRT_HEARTBEAT_NOT_UNIQUE_OR_MISSING")
    fields = dict(HEARTBEAT_FIELD.findall(matches[0]))
    _must(all(key in fields for key in (
        "lease_epoch", "worker_id", "lease_expires_at", "lease_group",
        "worker_mode", "current_restoration_target", "can_execute",
        "terminal_authority",
    )), "AMRT_HEARTBEAT_INCOMPLETE")
    return fields


def admitted_context(
    *,
    manifest: dict[str, Any],
    issue_number: str,
    issue: dict[str, Any],
    heartbeat: dict[str, str],
    lease_data: dict[str, Any],
    worker_id: str,
    lease_group: str,
) -> tuple[dict[str, Any], Lease]:
    """Bind issue accountability and canonical single-writer evidence."""
    _must(issue_number.isdigit() and int(issue_number) > 0,
          "AMRT_CANONICAL_INCIDENT_INVALID")
    entries = [r for r in manifest.get("restoration", [])
               if str(r.get("issue_number")) == issue_number]
    _must(len(entries) == 1, "AMRT_MANIFEST_ENTRY_MISSING_OR_DUPLICATE")
    config = entries[0]
    _must(config.get("amrt_owned") is True
          and config.get("can_execute") is False
          and config.get("change_class") == "B"
          and config.get("severity") == "P0"
          and config.get("execution_lane") == "RAPID"
          and config.get("lease_group") == lease_group,
          "AMRT_INCIDENT_NOT_ADMITTED")
    canonical_url = f"https://github.com/{REPO}/issues/{issue_number}"
    _must(issue.get("html_url") == canonical_url
          and issue.get("number") == int(issue_number)
          and issue.get("state") == "open"
          and not issue.get("pull_request"),
          "AMRT_CURRENT_ISSUE_INVALID")
    owner_id = config.get("amrt_accountable_owner")
    assignees = issue.get("assignees")
    _must(isinstance(owner_id, str) and bool(owner_id.strip())
          and isinstance(assignees, list)
          and any(isinstance(a, dict) and a.get("login") == owner_id for a in assignees),
          "AMRT_ACCOUNTABLE_ISSUE_OWNER_UNVERIFIED")
    _must(lease_data.get("can_execute") is False
          and lease_data.get("terminal_authority") == TERMINAL_AUTHORITY
          and lease_data.get("worker_mode") == "RUNNING",
          "AMRT_LEASE_SAFETY_INVARIANT_INVALID")
    _must(lease_data.get("work_item_id") == issue_number
          and lease_data.get("worker_id") == worker_id
          and lease_data.get("lease_group") == lease_group
          and heartbeat["worker_id"] == worker_id
          and heartbeat["current_restoration_target"] == issue_number
          and heartbeat["lease_group"] == lease_group
          and heartbeat["worker_mode"] == "RUNNING"
          and heartbeat["can_execute"].lower() == "false"
          and heartbeat["terminal_authority"] == TERMINAL_AUTHORITY
          and heartbeat["lease_expires_at"] == lease_data.get("expires_at")
          and str(heartbeat["lease_epoch"]) == str(lease_data.get("lease_epoch")),
          "AMRT_ACTIVE_LEASE_HEARTBEAT_MISMATCH")
    try:
        epoch = int(heartbeat["lease_epoch"])
    except (TypeError, ValueError) as exc:
        raise ValueError("AMRT_LEASE_EPOCH_INVALID") from exc
    _must(epoch >= 0 and type(lease_data.get("lease_epoch")) is int,
          "AMRT_LEASE_EPOCH_INVALID")
    lease = Lease(issue_number, worker_id, epoch, heartbeat["lease_expires_at"])
    incident = {
        "incident_id": issue_number,
        "issue_ref": canonical_url,
        "canonical_owner_source_ref": canonical_url,
        "owner_id": owner_id,
        "lease_owner": worker_id,
        "lease_authority": "EXISTING_AUTHENTICATED_ENGINEERING_WORKER",
        "amrt_owned": True,
        "can_execute": False,
        "severity": "P0",
        "change_class": "B",
        "stage": "INVESTIGATION",
        # No invented reproduction, model, participant or proof packet.
        # Missing fields correctly produce role-specific HELD receipts.
    }
    return incident, lease


def source_pr_inventory(
    read: Callable[[str], Any], issue_number: str, *, root: Path = REPO_ROOT,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    numbers, bindable, _candidates = source_pr_inventory_with_candidates(
        read, issue_number, root=root,
    )
    return numbers, bindable


def source_pr_inventory_with_candidates(
    read: Callable[[str], Any], issue_number: str, *, root: Path = REPO_ROOT,
) -> tuple[tuple[int, ...], tuple[int, ...], list[dict[str, Any]]]:
    """(open PRs naming this incident, those this worker may repair).

    One inventory and one predicate, shared with the resident supervisor and the
    worker's own `Resolve AMRT repair target` step, so the operating loop can
    never name an adoption the worker would refuse. A long-lived incident
    accumulates stale source PRs; treating them as "no work" is what made a
    repeated dispatch look like a fresh repair.

    ``root`` defaults to the repository root derived from this file's location,
    never the working directory: a run started inside ``artifacts/wow-engine``
    must still resolve the governance trust roots.
    """
    incident = int(issue_number)
    candidates = load_candidates(REPO, incident, fetch=read)
    numbers = tuple(sorted({int(c["pr"]["number"]) for c in candidates}))
    return numbers, bindable_numbers(incident, candidates, root=root), candidates


def read_incident_receipts(
    url: str, credential: str, incident_id: str, *, limit: int = 50,
    timeout_seconds: int = 10,
) -> list[dict[str, Any]]:
    """Read the existing append-only ledger for one incident. Read-only."""
    parsed = urlparse(url or "")
    secure = parsed.scheme == "https" and bool(parsed.hostname)
    local = parsed.scheme == "http" and parsed.hostname in LOCAL_HOSTS
    if not (secure or local):
        raise ValueError("AMRT_LEDGER_READ_CONFIGURATION_MISSING")
    if not isinstance(credential, str) or not credential:
        raise ValueError("AMRT_LEDGER_READ_CREDENTIAL_MISSING")
    if not isinstance(incident_id, str) or not incident_id.isdigit():
        raise ValueError("AMRT_LEDGER_READ_INCIDENT_INVALID")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("AMRT_LEDGER_READ_LIMIT_INVALID")
    # Newest-first so a long-lived incident keeps its latest QA/Release/
    # production evidence instead of the oldest 50 attempts.
    endpoint = (
        url.rstrip("/") + "/rest/v1/" + LEDGER_TABLE
        + "?incident_id=eq." + quote(incident_id, safe="")
        + "&select=*&order=recorded_at.desc&limit=" + str(limit + 1)
    )
    request = Request(endpoint, headers={
        "apikey": credential,
        "Authorization": "Bearer " + credential,
        "Accept": "application/json",
        "User-Agent": "wow-amrt-operating-loop-readonly",
    })
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            rows = json.load(response)
    except (HTTPError, URLError, TimeoutError, OSError):
        raise ValueError("AMRT_LEDGER_READ_UNAVAILABLE") from None
    except ValueError:
        raise ValueError("AMRT_LEDGER_READ_MALFORMED") from None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("AMRT_LEDGER_READ_MALFORMED")
    if len(rows) > limit:
        # The ledger has more relevant history than this read can prove; refuse
        # rather than silently reconstruct from a truncated window.
        raise ValueError("AMRT_LEDGER_READ_NOT_EXHAUSTIVE")
    return list(reversed(rows))


@dataclass(frozen=True)
class DeliveryTarget:
    """The PR delivering this incident, open or merged, and its head evidence."""

    pr_number: int
    head_sha: str
    pull: dict[str, Any]
    ci_state: str

    @property
    def merged(self) -> bool:
        return self.pull.get("merged") is True


def _published_head(receipts: Sequence[dict[str, Any]]) -> tuple[int, str] | None:
    """Resume a delivered head from evidence this loop itself published.

    After the merge the PR leaves the open inventory, so the exact head is read
    back from the ledger row the producer wrote at that head -- never guessed
    from a branch name or from a later commit on ``main``.
    """
    from v17.amrt_operating_loop import latest_ledger_receipts

    for row in reversed(latest_ledger_receipts(receipts)):
        tests = row.get("tests")
        meta = (
            tests[0] if isinstance(tests, list) and len(tests) == 1
            and isinstance(tests[0], dict) else {}
        )
        block = meta.get("amrt_evidence")
        qa = block.get("qa") if isinstance(block, dict) else None
        number, head = row.get("pr_number"), row.get("head_sha")
        if (isinstance(qa, dict) and qa.get("decision") == "PASS"
                and qa.get("head_sha") == head
                and isinstance(number, int) and not isinstance(number, bool)
                and number > 0
                and isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}", head)):
            return number, head
    return None


def delivery_target(
    read: Callable[[str], Any], *, issue_number: str,
    receipts: Sequence[dict[str, Any]], root: Path = REPO_ROOT,
) -> DeliveryTarget | None:
    """The one PR delivering this incident, still open or already merged."""
    _numbers, bindable, _candidates = source_pr_inventory_with_candidates(
        read, issue_number, root=root,
    )
    number: int | None = None
    expected_head: str | None = None
    if len(bindable) == 1:
        number = bindable[0]
    elif not bindable:
        # Only when nothing is repairable. With several bindable candidates the
        # accountable owner chooses, and this step must not outrank that.
        resumed = _published_head(receipts)
        if resumed is None:
            return None
        number, expected_head = resumed
    else:
        return None
    pull = read(f"/repos/{REPO}/pulls/{number}")
    _must(isinstance(pull, dict), "AMRT_DELIVERY_PULL_INVALID")
    _must(pull.get("number") == number, "AMRT_DELIVERY_PULL_IDENTITY_MISMATCH")
    head_row = pull.get("head")
    head = head_row.get("sha") if isinstance(head_row, dict) else None
    _must(isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}", head) is not None,
          "AMRT_DELIVERY_HEAD_INVALID")
    if expected_head is not None:
        # A delivered head never moves; a different one is a different PR.
        _must(head == expected_head, "AMRT_DELIVERY_HEAD_MOVED")
    runs = read_required_check_runs(read, repo=REPO, sha=head)
    return DeliveryTarget(
        pr_number=number, head_sha=head, pull=dict(pull),
        ci_state="" if runs is None else required_checks_state(runs, head),
    )


def _check_runs_at(read: Callable[[str], Any], *, head_sha: str, name: str) -> Any:
    """The latest runs for one required context at this exact head, or ``None``."""
    path = (
        f"/repos/{REPO}/commits/{head_sha}/check-runs?check_name="
        + quote(name, safe="") + "&filter=latest&per_page=100&page=1"
    )
    try:
        payload = read(path)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    runs = payload.get("check_runs")
    return runs if isinstance(runs, list) else None


def publish_stage_evidence(
    *, read: Callable[[str], Any], target: DeliveryTarget, issue_number: str,
    receipts: Sequence[dict[str, Any]], worker_run_id: str,
    qa_app_id: str, release_app_id: str,
    write: Callable[[dict[str, Any]], Any] | None = None,
    supabase_url: str = "", service_credential: str = "",
) -> PublishResult:
    """Publish the QA/Release blocks this exact head does not have yet.

    Only what the QA and Release check path already decided is republished;
    this step never decides anything and never authorizes a merge.
    """
    if write is None:
        _must(bool(supabase_url) and bool(service_credential),
              "AMRT_EVIDENCE_CREDENTIAL_UNAVAILABLE")

        def _persist(row: dict[str, Any]) -> Any:
            return record_receipt(supabase_url, service_credential, row)

        write = _persist

    regression = read_required_check_runs(read, repo=REPO, sha=target.head_sha)
    return publish_missing(
        receipts=receipts, incident_id=issue_number,
        pr_number=target.pr_number, head_sha=target.head_sha, pull=target.pull,
        qa_app_id=qa_app_id, release_app_id=release_app_id,
        qa_check_runs=_check_runs_at(read, head_sha=target.head_sha, name=QA_CHECK),
        # An unread inventory cannot be "green"; the QA block refuses either way.
        regression_check_runs=regression if regression is not None else [],
        release_check_runs=_check_runs_at(
            read, head_sha=target.head_sha, name=RELEASE_CHECK,
        ),
        worker_run_id=worker_run_id, priority="P0", change_class="B",
        write=write,
    )


def operating_cycle(
    *,
    manifest: dict[str, Any],
    issue: dict[str, Any],
    lease_data: dict[str, Any],
    issue_number: str,
    worker_id: str,
    now: datetime,
    source_pr_numbers: Sequence[int] = (),
    bindable_source_prs: Sequence[int] | None = None,
    receipts: Sequence[dict[str, Any]] = (),
    branch: dict[str, Any] | None = None,
    pr: dict[str, Any] | None = None,
    stage_evidence_hold: str = "",
) -> CycleDecision:
    """Ask the operating loop which governed action this dispatch may take.

    Admission, writer authority and, when a repair target is bound, its exact
    head, required-check state and standing review decision are the evidence
    this dispatch can observe. Without a bound target no repair branch exists
    yet and CI has not run against a candidate SHA, so the loop admits the
    dispatch or names the exact evidence that blocks it. Later stages consume
    durable QA, Release and production-verification evidence.
    """
    entries = [
        item for item in manifest.get("restoration", [])
        if str(item.get("issue_number")) == issue_number
    ]
    evidence = cycle_evidence_from_ledger(
        incident_id=issue_number,
        now=now,
        issue=issue,
        manifest_entry=entries[0] if len(entries) == 1 else None,
        lease={
            "work_item_id": lease_data.get("work_item_id"),
            "worker_id": lease_data.get("worker_id"),
            "lease_epoch": lease_data.get("lease_epoch"),
            "expires_at": lease_data.get("expires_at"),
            "authority": "EXISTING_AUTHENTICATED_ENGINEERING_WORKER",
        },
        receipts=receipts,
        branch=branch,
        pr=pr,
        implementation_actor=worker_id,
        stage_evidence_hold=stage_evidence_hold,
    )
    evidence["source_pr_numbers"] = list(source_pr_numbers)
    if bindable_source_prs is not None:
        evidence["bindable_source_prs"] = list(bindable_source_prs)
    return bounded_cycle(evidence)


def run_operating_cycle(
    *, read: Callable[[str], Any], manifest: dict[str, Any],
    lease_data: dict[str, Any], issue_number: str, lease_group: str,
    worker_id: str, now: datetime,
    receipts: Sequence[dict[str, Any]] = (),
    root: Path = REPO_ROOT,
    merged_target: dict[str, Any] | None = None,
) -> CycleDecision:
    """Re-verify live ownership, compute the cycle and publish it to handoff."""
    issue = read(f"/repos/{REPO}/issues/{issue_number}")
    heartbeat = _canonical_heartbeat(read, lease_group=lease_group)
    incident, _lease = admitted_context(
        manifest=manifest, issue_number=issue_number, issue=issue,
        heartbeat=heartbeat, lease_data=lease_data,
        worker_id=worker_id, lease_group=lease_group,
    )
    source_pr_numbers, bindable_source_prs, _candidates = (
        source_pr_inventory_with_candidates(read, issue_number, root=root)
    )
    branch: dict[str, Any] | None = None
    pr: dict[str, Any] | None = None
    hold = ""
    if len(bindable_source_prs) == 1:
        # Exactly one PR may be repaired, so its head is the delivery vehicle.
        # Bind that head's stage evidence here; without it the loop can only
        # announce adoption and every later stage stays unreachable across runs.
        try:
            target = bind_repair_target(
                read, repo=REPO, pr_number=bindable_source_prs[0],
            )
        except Exception as exc:
            # Unread stage evidence is never a pass and never a dispatch. The
            # published cycle is a typed hold, so no prompt can read the
            # adoption as authorization to repair on an unread head.
            reason = str(exc)
            hold = (reason if isinstance(exc, ValueError)
                    and re.fullmatch(r"AMRT_[A-Z0-9_]{1,80}", reason)
                    else "AMRT_REPAIR_TARGET_EVIDENCE_UNAVAILABLE")
            print("AMRT_REPAIR_TARGET_EVIDENCE_HELD:" + hold, file=sys.stderr)
        else:
            print(target.describe())
            branch, pr = target.branch(), target.pull()
    elif isinstance(merged_target, dict):
        # A merged delivery PR has left the open inventory, but its signed head
        # is still this incident's exact delivery vehicle. Without it a merged
        # repair re-dispatches instead of proving release and production.
        head = str(merged_target.get("head_sha") or "")
        branch = {"head_sha": head, "base_is_current": None}
        pr = {
            "number": merged_target.get("number"),
            "state": "merged",
            "head_sha": head,
            # Unread is empty, which the loop already routes to
            # COLLECT_STAGE_EVIDENCE rather than guessing a pass.
            "ci_state": str(merged_target.get("ci_state") or ""),
            "review_decision": "",
        }
    decision = operating_cycle(
        manifest=manifest, issue=issue, lease_data=lease_data,
        issue_number=issue_number, worker_id=worker_id, now=now,
        source_pr_numbers=source_pr_numbers,
        bindable_source_prs=bindable_source_prs,
        receipts=receipts, branch=branch, pr=pr,
        stage_evidence_hold=hold,
    )
    payload = {
        **decision.as_dict(),
        "lease_group": lease_group,
        "worker_id": worker_id,
        "accountable_owner": incident["owner_id"],
    }
    CYCLE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CYCLE_PATH.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    return decision


def run_worker_handoffs(
    *, read: Callable[[str], Any], manifest: dict[str, Any],
    lease_data: dict[str, Any], issue_number: str, lease_group: str,
    worker_id: str, head_sha: str, supabase_url: str,
    service_credential: str, now: datetime,
) -> list[dict[str, Any]]:
    """Invoke only admitted source specialists, never simulate model evidence."""
    issue = read(f"/repos/{REPO}/issues/{issue_number}")
    heartbeat = _canonical_heartbeat(read, lease_group=lease_group)
    incident, lease = admitted_context(
        manifest=manifest, issue_number=issue_number, issue=issue,
        heartbeat=heartbeat, lease_data=lease_data,
        worker_id=worker_id, lease_group=lease_group,
    )
    _must(bool(supabase_url) and bool(service_credential),
          "AMRT_CANONICAL_LEDGER_CREDENTIAL_UNAVAILABLE")
    results: list[dict[str, Any]] = []
    for specialist in AGENT_TO_EXISTING_ROLE:
        # Each write must validate the live heartbeat, so a stolen/released
        # writer cannot continue through the remaining roles.
        live = _canonical_heartbeat(read, lease_group=lease_group)
        _must(live == heartbeat, "AMRT_LEASE_CHANGED_DURING_HANDOFF")
        receipt = persist_authenticated_specialist_handoff(
            incident=incident, specialist=specialist,
            lease=lease, verified_latest_epoch=int(heartbeat["lease_epoch"]),
            verified_worker_id=worker_id,
            verified_accountable_owner_id=incident["owner_id"],
            verified_owner_evidence_ref=incident["issue_ref"],
            # Fresh, not the timestamp captured at initial workflow admission.
            observed_at=datetime.now(timezone.utc), head_sha=head_sha,
            supabase_url=supabase_url, service_credential=service_credential,
            # Empty map is truthful: this specialist reports the missing
            # discovery stage rather than a fabricated producer PASS.
            producer_stages={},
        )
        results.append({
            "specialist": specialist,
            "receipt_id": receipt["receipt_id"],
            "disposition": receipt["disposition"],
        })
    return results


def main() -> int:
    try:
        _must(os.getenv("GITHUB_REPOSITORY") == REPO, "AMRT_REPOSITORY_IDENTITY_INVALID")
        _must(os.getenv("WOW_CAN_EXECUTE", "false").lower() == "false"
              and os.getenv("WOW_DRY_RUN_ONLY", "true").lower() == "true",
              "AMRT_EXECUTION_GOVERNANCE_INVALID")
        issue_number = os.getenv("AMRT_SELECTED_INCIDENT", "").strip()
        # A non-AMRT incident follows the existing engineering workflow,
        # not a second specialist dispatch path.
        if not issue_number or issue_number == "NONE":
            print("AMRT_NOT_ADMITTED_NO_OP")
            return 0
        lease_group = os.environ["AMRT_LEASE_GROUP"]
        worker_id = os.environ["AMRT_WORKER_ID"]
        sha = os.environ["GITHUB_SHA"]
        base = Path(__file__).resolve().parent
        manifest = json.loads((base / "engineering_dispatch_manifest.json").read_text())
        entries = [item for item in manifest.get("restoration", [])
                   if str(item.get("issue_number")) == issue_number]
        if len(entries) == 1 and entries[0].get("amrt_owned") is not True:
            print("AMRT_NOT_ADMITTED_NO_OP")
            return 0
        lease_data = json.loads(
            Path("artifacts/wow-engine/v17/.agent-handoff/lease.json").read_text()
        )
        token = os.environ["GH_TOKEN"]
        results = run_worker_handoffs(
            read=lambda path: github_read(path, token),
            manifest=manifest, lease_data=lease_data,
            issue_number=issue_number, lease_group=lease_group,
            worker_id=worker_id, head_sha=sha,
            supabase_url=os.getenv("SUPABASE_URL", ""),
            service_credential=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
            now=datetime.now(timezone.utc),
        )
        for result in results:
            print("AMRT_SPECIALIST_PERSISTED:" + result["specialist"]
                  + ":" + result["disposition"])
        try:
            receipts: list[dict[str, Any]] = []
            try:
                receipts = read_incident_receipts(
                    os.getenv("SUPABASE_URL", ""),
                    os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
                    issue_number,
                )
            except ValueError as exc:
                print("AMRT_LEDGER_READ_HELD:" + str(exc), file=sys.stderr)
            # Republish what the independent QA and Release checks already
            # decided at this exact head. Nothing here decides anything: an
            # unpublished or non-passing verdict stays absent, which the loop
            # already reads as "not yet signed".
            merged_target: dict[str, Any] | None = None
            published: list[dict[str, Any]] = []
            try:
                target = delivery_target(
                    read=lambda path: github_read(path, token),
                    issue_number=issue_number, receipts=receipts,
                )
                if target is not None:
                    if target.merged:
                        merged_target = {
                            "number": target.pr_number,
                            "head_sha": target.head_sha,
                            "ci_state": target.ci_state,
                        }
                    result = publish_stage_evidence(
                        read=lambda path: github_read(path, token),
                        target=target, issue_number=issue_number,
                        receipts=receipts, worker_run_id=worker_id,
                        qa_app_id=os.getenv("WOW_QA_APP_ID", ""),
                        release_app_id=os.getenv("WOW_RELEASE_APP_ID", ""),
                        supabase_url=os.getenv("SUPABASE_URL", ""),
                        service_credential=os.getenv(
                            "SUPABASE_SERVICE_ROLE_KEY", "",
                        ),
                    )
                    published = list(result.rows)
                    for row in published:
                        print("AMRT_EVIDENCE_PUBLISHED:"
                              + str(row.get("receipt_id")))
                    for code in result.holds:
                        print("AMRT_EVIDENCE_HELD:" + code, file=sys.stderr)
            except Exception as exc:
                # Evidence supply is advisory: an unread source or an
                # unavailable writer must not fail a lease-fenced handoff.
                reason = str(exc)
                code = (reason if isinstance(exc, ValueError)
                        and re.fullmatch(r"AMRT_[A-Z0-9_]{1,80}", reason)
                        else "AMRT_EVIDENCE_PUBLISH_FAILED")
                print("AMRT_EVIDENCE_HELD:" + code, file=sys.stderr)
            if published:
                receipts = list(receipts) + published
            decision = run_operating_cycle(
                read=lambda path: github_read(path, token),
                manifest=manifest, lease_data=lease_data,
                issue_number=issue_number, lease_group=lease_group,
                worker_id=worker_id, now=datetime.now(timezone.utc),
                receipts=receipts, merged_target=merged_target,
            )
            print("AMRT_CYCLE:" + decision.stage + ":" + decision.action
                  + ":" + decision.next_owner)
            summary = os.getenv("GITHUB_STEP_SUMMARY")
            if summary:
                with open(summary, "a", encoding="utf-8") as handle:
                    handle.write("### WOW AMRT operating cycle\n")
                    handle.write("- " + decision.summary_line() + "\n")
                    for code in decision.reasons:
                        handle.write("- reason: `" + code + "`\n")
                    for item in decision.required_evidence:
                        handle.write("- required evidence: " + item + "\n")
        except Exception as exc:
            # Sequencing evidence is advisory: an unread source must not turn a
            # successful, lease-fenced handoff into a failed run (and thereby
            # release the lease). Existing governance gates are unchanged.
            reason = str(exc)
            code = (reason if isinstance(exc, ValueError)
                    and re.fullmatch(r"AMRT_[A-Z0-9_]{1,80}", reason)
                    else type(exc).__name__.upper())
            print("AMRT_CYCLE_HELD:" + code, file=sys.stderr)
        return 0
    except Exception as exc:
        # Only literal AMRT codes are safe to emit. Arbitrary upstream
        # exception bodies might embed credentials, URLs or PII.
        reason = str(exc)
        code = (reason if isinstance(exc, ValueError)
                and re.fullmatch(r"AMRT_[A-Z0-9_]{1,80}", reason)
                else type(exc).__name__.upper())
        print("AMRT_HANDOFF_HELD:" + code, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
