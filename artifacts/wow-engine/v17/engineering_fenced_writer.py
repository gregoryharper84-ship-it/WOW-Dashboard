"""Fail-closed, token-isolated GitHub mutation gateway contract (#1739).

This module does NOT grant credentials to providers. The trusted runner must own
both the database RPC adapter and GitHub App writer; all provider output is data.
No workflow is wired to this candidate until independent exact-SHA review.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol
from uuid import UUID

try:
    from .engineering_incident_identity import exact_incident_id
except ImportError:  # trusted direct-script Actions invocation
    from engineering_incident_identity import exact_incident_id

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
SHA = re.compile(r"[0-9a-f]{40}\Z")
OWNER = re.compile(r"[A-Za-z0-9:._/-]{8,256}\Z")
GROUP = re.compile(r"(?:GLOBAL|P0_[A-Z0-9_]+)\Z")
OPERATIONS = frozenset({"CREATE_BRANCH", "PUSH_REF", "CREATE_PR", "REPAIR_REF"})
REPAIR_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}\Z")


class FencingHold(RuntimeError):
    """Typed denial; do not retry an ambiguous GitHub mutation blindly."""


@dataclass(frozen=True)
class Intent:
    mutation_id: str
    incident_id: int
    owner_id: str
    epoch: int
    lease_group: str
    operation: str
    branch: str
    sha: str
    payload: str
    source_pr: int | None = None
    source_sha: str = ""
    draft: bool = True
    repair_pr: int | None = None
    repair_sha: str = ""

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.payload.encode("utf-8")).hexdigest()

    def validate(self) -> None:
        try:
            UUID(self.mutation_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise FencingHold("MUTATION_ID_INVALID") from exc
        if (type(self.incident_id) is not int or self.incident_id <= 0
                or type(self.epoch) is not int or self.epoch < 1
                or not isinstance(self.owner_id, str) or not OWNER.fullmatch(self.owner_id)
                or not isinstance(self.lease_group, str) or not GROUP.fullmatch(self.lease_group)
                or self.operation not in OPERATIONS
                or not isinstance(self.sha, str) or not SHA.fullmatch(self.sha)
                or not isinstance(self.payload, str)
                or type(self.draft) is not bool
                or not isinstance(self.repair_sha, str)
                or (self.repair_pr is not None) != bool(self.repair_sha)):
            raise FencingHold("MUTATION_PROVENANCE_INVALID")
        if self.source_pr is not None and self.repair_pr is not None:
            raise FencingHold("MUTATION_PROVENANCE_INVALID")
        prefix = f"wow-engineering/fenced-{self.incident_id}-{self.epoch}-"
        if self.repair_pr is not None:
            if (type(self.repair_pr) is not int or self.repair_pr <= 0
                    or not SHA.fullmatch(self.repair_sha)
                    or self.operation != "REPAIR_REF"
                    or self.source_sha or self.draft is not True
                    or not isinstance(self.branch, str)
                    or not REPAIR_BRANCH.fullmatch(self.branch)
                    or self.branch == "main" or self.branch.startswith("refs/")
                    or ".." in self.branch or "//" in self.branch
                    or self.branch.endswith((".", "/"))):
                raise FencingHold("MUTATION_REPAIR_PROVENANCE_INVALID")
        elif self.operation == "REPAIR_REF":
            raise FencingHold("MUTATION_REPAIR_PROVENANCE_INVALID")
        elif self.source_pr is not None:
            if (type(self.source_pr) is not int or self.source_pr <= 0
                    or not isinstance(self.source_sha, str) or not SHA.fullmatch(self.source_sha)
                    or self.branch !=
                       f"wow-engineering/exact-replay-{self.source_pr}-{self.source_sha[:12]}"
                    or self.operation not in {"PUSH_REF", "CREATE_PR"}
                    or self.draft is not False):
                raise FencingHold("MUTATION_REPLAY_PROVENANCE_INVALID")
        elif (self.source_sha or self.repair_sha
              or not isinstance(self.branch, str)
              or not self.branch.startswith(prefix)
              or not re.fullmatch(r"[a-z0-9-]{8,64}", self.branch[len(prefix):])
              or len(self.branch) > 150
              or (self.operation != "CREATE_PR" and self.draft is not True)):
            raise FencingHold("MUTATION_BRANCH_UNBOUND")
        if self.operation in {"CREATE_BRANCH", "PUSH_REF", "REPAIR_REF"} and self.payload:
            raise FencingHold("CREATE_BRANCH_PAYLOAD_FORBIDDEN")
        if self.operation == "CREATE_PR" and not self.payload.strip():
            raise FencingHold("CREATE_PR_BODY_REQUIRED")


class LeaseStore(Protocol):
    def begin(self, intent: Intent) -> str:
        """Atomic DB RPC. STARTED, PENDING, CONFIRMED or DENIED.

        Must lock the canonical lease row; check exact owner/epoch/group and
        expiry; reserve a durable PENDING intent. Claims/releases/reclaims MUST
        be denied while any PENDING external mutation is unresolved.
        """

    def confirm(self, intent: Intent) -> bool:
        """DB CAS PENDING -> CONFIRMED, exact original digest/identity only."""


class GitHubWriter(Protocol):
    def preflight(self, intent: Intent) -> None:
        """Read-only target checks before durable PENDING reservation."""

    def create_branch(self, intent: Intent) -> None: ...
    def push_ref(self, intent: Intent) -> None: ...
    def repair_ref(self, intent: Intent) -> None: ...
    def create_pr(self, intent: Intent) -> None: ...
    def exact_readback(self, intent: Intent) -> bool:
        """Trust GitHub API exact immutable SHA, branch, PR body and identity."""


class Gateway:
    def __init__(self, store: LeaseStore, github: GitHubWriter):
        self.store, self.github = store, github

    def deliver(self, intent: Intent) -> str:
        intent.validate()
        # Read-only owner checks run before durable reservation so a stale
        # target never turns into PENDING without a GitHub write attempt.
        preflight = getattr(self.github, "preflight", None)
        if callable(preflight):
            preflight(intent)
        # Durable begin is atomic; never a read-then-write observation.
        # This must run inside the trusted runner which alone holds the token.
        status = self.store.begin(intent)
        if status == "DENIED":
            raise FencingHold("LEASE_STALE_OR_CONFLICTING")
        if status not in {"STARTED", "PENDING", "CONFIRMED"}:
            raise FencingHold("LEASE_STORE_UNAVAILABLE")
        if status == "CONFIRMED":
            if not self.github.exact_readback(intent):
                raise FencingHold("CONFIRMED_GITHUB_DRIFT")
            return "ALREADY_CONFIRMED"
        if status == "STARTED":
            try:
                if intent.operation == "CREATE_BRANCH":
                    self.github.create_branch(intent)
                elif intent.operation == "PUSH_REF":
                    self.github.push_ref(intent)
                elif intent.operation == "REPAIR_REF":
                    self.github.repair_ref(intent)
                else:
                    self.github.create_pr(intent)
            except Exception as exc:
                # GitHub may have accepted the write before transport failed.
                # Never clear the PENDING reservation or repeat POST blindly.
                raise FencingHold("GITHUB_MUTATION_OUTCOME_UNKNOWN") from exc
        # PENDING means recovery of an earlier ambiguous write, NEVER retry.
        if not self.github.exact_readback(intent):
            raise FencingHold("GITHUB_MUTATION_RECONCILIATION_REQUIRED")
        if self.store.confirm(intent) is not True:
            raise FencingHold("MUTATION_CONFIRMATION_UNVERIFIED")
        return "EXACT_GITHUB_WRITE_CONFIRMED"


def store_from_env(env: dict) -> "SupabaseRpcStore":
    """Build the trusted service-role store from canonical environment names."""
    return SupabaseRpcStore(
        env.get("SUPABASE_URL", ""),
        env.get("SUPABASE_SERVICE_ROLE_KEY", "")
        or env.get("SUPABASE_SERVICE_KEY", ""),
        env.get("WOW_ENGINEERING_SUPABASE_PROJECT_ID", ""),
    )


class SupabaseRpcStore:
    """Trusted-worker-only RPC adapter. The provider never receives this key."""

    def __init__(self, base_url: str, service_role_key: str, expected_project_id: str):
        from urllib.parse import urlsplit
        parsed = urlsplit(base_url)
        if (not re.fullmatch(r"[a-z0-9]{20}", expected_project_id or "")
                or parsed.scheme != "https" or
                parsed.hostname != expected_project_id + ".supabase.co"
                or parsed.username or parsed.password or parsed.port or parsed.query
                or parsed.fragment or parsed.path not in ("", "/")
                or not service_role_key):
            raise FencingHold("LEASE_STORE_CONFIGURATION_INVALID")
        self.base_url = base_url.rstrip("/")
        self.key = service_role_key

    def _rpc(self, name: str, payload: dict):
        import json
        from urllib.request import Request, build_opener, HTTPRedirectHandler
        from urllib.error import URLError
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        path = f"{self.base_url}/rest/v1/rpc/{name}"
        req = Request(path, data=json.dumps(payload).encode("utf-8"),
                      headers={"apikey": self.key, "Authorization": "Bearer " + self.key,
                               "Content-Type": "application/json", "Accept": "application/json"},
                      method="POST")
        try:
            with build_opener(NoRedirect).open(req, timeout=15) as response:
                return json.load(response)
        except (OSError, ValueError, URLError) as exc:
            raise FencingHold("LEASE_STORE_UNAVAILABLE") from exc

    def begin(self, intent: Intent) -> str:
        value = self._rpc("wow_engineering_begin_writer_mutation", {
            "p_mutation_id": intent.mutation_id, "p_incident_id": intent.incident_id,
            "p_owner_id": intent.owner_id, "p_epoch": intent.epoch,
            "p_lease_group": intent.lease_group, "p_operation": intent.operation,
            "p_branch": intent.branch, "p_sha": intent.sha,
            "p_digest": intent.digest, "p_source_pr": intent.source_pr,
            "p_source_sha": intent.source_sha, "p_draft": intent.draft,
            "p_repair_pr": intent.repair_pr, "p_repair_sha": intent.repair_sha,
        })
        if not isinstance(value, dict) or value.get("status") not in {
                "STARTED", "PENDING", "CONFIRMED", "DENIED"}:
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return value["status"]

    def confirm(self, intent: Intent) -> bool:
        value = self._rpc("wow_engineering_confirm_writer_mutation", {
            "p_mutation_id": intent.mutation_id, "p_incident_id": intent.incident_id,
            "p_owner_id": intent.owner_id, "p_epoch": intent.epoch,
            "p_digest": intent.digest,
        })
        return value is True

    def claim_writer_lease(self, incident_id: int, owner_id: str,
                           lease_group: str, *, branch: str = "",
                           pr_number: int | None = None,
                           ttl_seconds: int = 900) -> dict:
        """Atomic canonical claim. Denial is typed and never retried blindly."""
        if (type(incident_id) is not int or incident_id <= 0
                or not isinstance(owner_id, str) or not OWNER.fullmatch(owner_id)
                or not isinstance(lease_group, str) or not GROUP.fullmatch(lease_group)
                or not isinstance(branch, str) or len(branch) > 255
                or (pr_number is not None and
                    (type(pr_number) is not int or pr_number <= 0))
                or type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 1800):
            raise FencingHold("LEASE_CLAIM_IDENTITY_INVALID")
        value = self._rpc("wow_engineering_claim_writer_lease", {
            "p_incident_id": incident_id, "p_owner_id": owner_id,
            "p_lease_group": lease_group, "p_branch": branch,
            "p_pr_number": pr_number, "p_ttl_seconds": ttl_seconds,
        })
        if not isinstance(value, dict) or not isinstance(value.get("ok"), bool):
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        if value["ok"] is not True:
            reason = value.get("reason")
            if reason in {"LEASE_BUSY", "WRITER_LEASE_GROUP_CONFLICT",
                          "WRITER_LEASE_TRANSITION_RETRY", "WRITER_MUTATION_IN_FLIGHT",
                          "WRITER_EPOCH_NOT_CLOSED", "WRITER_EPOCH_CLOSED",
                          "WRITER_EPOCH_NOT_MONOTONIC"}:
                raise FencingHold("LEASE_BUSY")
            if reason == "BAD_PROVENANCE":
                raise FencingHold("LEASE_CLAIM_IDENTITY_INVALID")
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        epoch = value.get("epoch")
        if (type(epoch) is not int or epoch <= 0
                or value.get("incident_id") != incident_id
                or value.get("owner_id") != owner_id):
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return {"incident_id": incident_id, "owner_id": owner_id, "epoch": epoch}

    def check_writer_lease(self, incident_id: int, owner_id: str, epoch: int) -> bool:
        if (type(incident_id) is not int or incident_id <= 0
                or not isinstance(owner_id, str) or not OWNER.fullmatch(owner_id)
                or type(epoch) is not int or epoch <= 0):
            return False
        value = self._rpc("wow_engineering_check_writer_lease", {
            "p_incident_id": incident_id, "p_owner_id": owner_id,
            "p_epoch": epoch,
        })
        if not isinstance(value, bool):
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return value

    def _select(self, table: str, query: dict):
        import json
        from urllib.parse import urlencode
        from urllib.request import Request, build_opener, HTTPRedirectHandler
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        req = Request(f"{self.base_url}/rest/v1/{table}?{urlencode(query)}",
                      headers={"apikey": self.key, "Authorization": "Bearer " + self.key,
                               "Accept": "application/json"})
        try:
            with build_opener(NoRedirect).open(req, timeout=15) as response:
                return json.load(response)
        except (OSError, ValueError) as exc:
            raise FencingHold("LEASE_STORE_UNAVAILABLE") from exc

    def lease_held_and_open(self, incident_id: int, owner_id: str, epoch: int) -> bool:
        """Read-only: this exact lease is HELD and its epoch was never closed.

        Expiry is ignored on purpose. After a refused renewal this separates "my
        lease only ran out" from "it was ended or taken over".
        """
        if (type(incident_id) is not int or incident_id <= 0
                or not isinstance(owner_id, str) or not OWNER.fullmatch(owner_id)
                or type(epoch) is not int or epoch <= 0):
            return False
        lease = self._select("wow_engineering_incident_writer_leases", {
            "incident_id": f"eq.{incident_id}", "owner_id": f"eq.{owner_id}",
            "epoch": f"eq.{epoch}", "state": "eq.HELD", "select": "incident_id"})
        closed = self._select("wow_engineering_closed_writer_epochs", {
            "incident_id": f"eq.{incident_id}", "epoch": f"gte.{epoch}", "select": "epoch"})
        if not isinstance(lease, list) or not isinstance(closed, list):
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return len(lease) == 1 and not closed

    def renew_writer_lease(self, incident_id: int, owner_id: str, epoch: int,
                           ttl_seconds: int = 900) -> bool:
        if (type(incident_id) is not int or incident_id <= 0
                or not isinstance(owner_id, str) or not OWNER.fullmatch(owner_id)
                or type(epoch) is not int or epoch <= 0
                or type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 1800):
            return False
        value = self._rpc("wow_engineering_renew_writer_lease", {
            "p_incident_id": incident_id, "p_owner_id": owner_id,
            "p_epoch": epoch, "p_ttl_seconds": ttl_seconds,
        })
        if not isinstance(value, bool):
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return value

    def release_writer_lease(self, incident_id: int, owner_id: str, epoch: int) -> bool:
        if (type(incident_id) is not int or incident_id <= 0
                or not isinstance(owner_id, str) or not OWNER.fullmatch(owner_id)
                or type(epoch) is not int or epoch <= 0):
            return False
        value = self._rpc("wow_engineering_release_writer_lease", {
            "p_incident_id": incident_id, "p_owner_id": owner_id,
            "p_epoch": epoch,
        })
        if not isinstance(value, bool):
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return value

    def close_epoch(self, incident_id: int, owner_id: str, epoch: int,
                    lease_group: str) -> str:
        """Stop admission durably; DRAINED is not a lease release receipt.

        Existing pending intents remain readback-only. A missing/malformed RPC
        response never authorizes release, and this method never advances epoch.
        """
        if (type(incident_id) is not int or incident_id <= 0
                or type(epoch) is not int or epoch <= 0
                or not isinstance(owner_id, str) or not OWNER.fullmatch(owner_id)
                or not isinstance(lease_group, str) or not GROUP.fullmatch(lease_group)):
            raise FencingHold("EPOCH_CLOSE_IDENTITY_INVALID")
        value = self._rpc("wow_engineering_close_writer_epoch", {
            "p_incident_id": incident_id, "p_owner_id": owner_id,
            "p_epoch": epoch, "p_lease_group": lease_group,
        })
        if not isinstance(value, dict) or value.get("status") not in {
                "DRAINING", "DRAINED", "DENIED"}:
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return value["status"]


class GitHubAppWriter:
    """Single-purpose GitHub API writer in the protected runner, never an LLM tool."""

    def __init__(self, app_token: str):
        if not app_token:
            raise FencingHold("GITHUB_WRITER_TOKEN_MISSING")
        self.token = app_token

    def _call(self, method: str, path: str, payload: dict | None = None):
        import json
        from urllib.request import Request, build_opener, HTTPRedirectHandler
        from urllib.error import HTTPError, URLError
        if not path.startswith(f"/repos/{REPO}/") or ".." in path or "//" in path:
            raise FencingHold("GITHUB_MUTATION_PATH_INVALID")
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = Request("https://api.github.com" + path, data=data, method=method,
                      headers={"Authorization": "Bearer " + self.token,
                               "Accept": "application/vnd.github+json",
                               "Content-Type": "application/json",
                               "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with build_opener(NoRedirect).open(req, timeout=15) as response:
                return json.load(response)
        except (HTTPError, URLError, OSError, ValueError) as exc:
            raise FencingHold("GITHUB_API_OUTCOME_UNKNOWN") from exc

    def create_branch(self, intent: Intent) -> None:
        result = self._call("POST", f"/repos/{REPO}/git/refs",
                            {"ref": "refs/heads/" + intent.branch, "sha": intent.sha})
        if (not isinstance(result, dict)
                or result.get("ref") != "refs/heads/" + intent.branch
                or result.get("object", {}).get("sha") != intent.sha):
            raise FencingHold("GITHUB_CREATE_BRANCH_ACK_INVALID")

    def _assert_local_push_target(self, intent: Intent) -> None:
        try:
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            raise FencingHold("PUSH_REF_LOCAL_PREFLIGHT_FAILED") from None
        if sha != intent.sha:
            raise FencingHold("PUSH_REF_LOCAL_SHA_MISMATCH")
        try:
            origin = subprocess.check_output(["git", "remote", "get-url", "origin"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            raise FencingHold("PUSH_REF_LOCAL_PREFLIGHT_FAILED") from None
        if origin not in {f"https://github.com/{REPO}", f"https://github.com/{REPO}.git"}:
            raise FencingHold("PUSH_REF_REMOTE_UNTRUSTED")

    def _push_exact(self, intent: Intent) -> None:
        # A newly created App-adoption or worker commit does not yet exist on
        # GitHub. Only an exact, non-force push to the bound branch is permitted.
        self._assert_local_push_target(intent)
        with tempfile.TemporaryDirectory(prefix="wow-fenced-push-") as temp:
            askpass = Path(temp) / "askpass"
            askpass.write_text('#!/bin/sh\ncase "$1" in *Username*) printf "x-access-token\\n";; *) printf "%s\\n" "$GIT_FENCED_TOKEN";; esac\n')
            askpass.chmod(0o700)
            env = {k:v for k,v in os.environ.items()
                   if not k.startswith(("GIT_CONFIG_", "GIT_ASKPASS", "GIT_SSH", "SSH_ASKPASS"))}
            env.update(GIT_ASKPASS=str(askpass), GIT_FENCED_TOKEN=self.token,
                       GIT_TERMINAL_PROMPT="0")
            subprocess.run(["git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null", "push",
                            "--porcelain", "origin", f"HEAD:refs/heads/{intent.branch}"],
                           check=True, capture_output=True, text=True, env=env, timeout=45)

    def push_ref(self, intent: Intent) -> None:
        self._push_exact(intent)

    @staticmethod
    def _open_engineering_app_pr(pr, *, number: int, head_sha: str, branch: str,
                                 incident_id: int) -> bool:
        if not isinstance(pr, dict):
            return False
        try:
            incident_match = (isinstance(pr.get("body"), str)
                              and exact_incident_id(pr["body"]) == str(incident_id))
        except ValueError:
            incident_match = False
        return (incident_match
                and pr.get("number") == number
                and pr.get("state") == "open"
                and pr.get("draft") is False
                and pr.get("head", {}).get("sha") == head_sha
                and pr.get("head", {}).get("ref") == branch
                and pr.get("head", {}).get("repo", {}).get("full_name") == REPO
                and pr.get("base", {}).get("ref") == "main"
                and pr.get("base", {}).get("repo", {}).get("full_name") == REPO
                and pr.get("user", {}).get("login") == "wow-engineering[bot]")

    def _verify_repair_target(self, intent: Intent) -> None:
        if intent.operation != "REPAIR_REF" or intent.repair_pr is None:
            raise FencingHold("MUTATION_REPAIR_PROVENANCE_INVALID")
        ref = self._call("GET", f"/repos/{REPO}/git/ref/heads/{intent.branch}")
        # An earlier attempt may have pushed the exact new head before its
        # acknowledgement or confirmation was lost; allow that exact state so
        # PENDING reconciliation can reach readback without reserving stale targets.
        if (not isinstance(ref, dict)
                or ref.get("ref") != "refs/heads/" + intent.branch
                or ref.get("object", {}).get("sha") not in {intent.repair_sha, intent.sha}):
            raise FencingHold("REPAIR_REF_REMOTE_HEAD_MISMATCH")
        remote_sha = ref["object"]["sha"]
        pr = self._call("GET", f"/repos/{REPO}/pulls/{intent.repair_pr}")
        if not self._open_engineering_app_pr(pr, number=intent.repair_pr,
                                              head_sha=remote_sha,
                                              branch=intent.branch,
                                              incident_id=intent.incident_id):
            raise FencingHold("REPAIR_REF_PR_PROVENANCE_INVALID")
        try:
            if subprocess.run(
                    ["git", "merge-base", "--is-ancestor", intent.repair_sha, intent.sha],
                    capture_output=True, timeout=15).returncode != 0:
                raise FencingHold("REPAIR_REF_LOCAL_HISTORY_INVALID")
        except FencingHold:
            raise
        except (OSError, subprocess.SubprocessError):
            raise FencingHold("REPAIR_REF_LOCAL_HISTORY_INVALID") from None

    def preflight(self, intent: Intent) -> None:
        if intent.operation in {"PUSH_REF", "REPAIR_REF"}:
            self._assert_local_push_target(intent)
        if intent.operation == "REPAIR_REF":
            self._verify_repair_target(intent)

    def repair_ref(self, intent: Intent) -> None:
        self._push_exact(intent)

    def create_pr(self, intent: Intent) -> None:
        result = self._call("POST", f"/repos/{REPO}/pulls", {
            "title": (f"Engineering App: exact source #{intent.source_pr} integration"
                      if intent.source_pr is not None else
                      f"Fenced engineering source for incident #{intent.incident_id}"),
            "head": intent.branch, "base": "main",
            "draft": intent.draft, "body": intent.payload,
        })
        if (not isinstance(result, dict) or not isinstance(result.get("number"), int)
                or result["number"] < 1 or result.get("head", {}).get("sha") != intent.sha):
            raise FencingHold("GITHUB_CREATE_PR_ACK_INVALID")

    def exact_readback(self, intent: Intent) -> bool:
        try:
            ref = self._call("GET", f"/repos/{REPO}/git/ref/heads/{intent.branch}")
            if (not isinstance(ref, dict)
                    or ref.get("ref") != "refs/heads/" + intent.branch
                    or ref.get("object", {}).get("sha") != intent.sha):
                return False
            if intent.operation in {"CREATE_BRANCH", "PUSH_REF"}:
                return True
            if intent.operation == "REPAIR_REF":
                pr = self._call("GET", f"/repos/{REPO}/pulls/{intent.repair_pr}")
                return self._open_engineering_app_pr(
                    pr, number=intent.repair_pr, head_sha=intent.sha,
                    branch=intent.branch, incident_id=intent.incident_id)
            from urllib.parse import quote
            head = quote(f"{REPO.split('/')[0]}:{intent.branch}", safe=":")
            pulls = self._call("GET", f"/repos/{REPO}/pulls?head={head}&state=all&per_page=100")
            if not isinstance(pulls, list) or len(pulls) != 1:
                return False
            pr = pulls[0]
            return (isinstance(pr, dict) and
                    pr.get("state") == "open" and
                    pr.get("body") == intent.payload and
                    pr.get("head", {}).get("sha") == intent.sha and
                    pr.get("head", {}).get("ref") == intent.branch and
                    pr.get("head", {}).get("repo", {}).get("full_name") == REPO and
                    pr.get("base", {}).get("ref") == "main" and
                    pr.get("draft") is intent.draft and
                    pr.get("user", {}).get("login") == "wow-engineering[bot]")
        except FencingHold:
            return False
