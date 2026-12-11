"""Lease lifecycle controller for the protected Engineering mutation gateway.

This module is never loaded by provider agents. It uses the service-role key
only in the trusted mutation-gateway runner and never performs GitHub writes.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

from .engineering_fenced_writer import FencingHold, GROUP, OWNER, SupabaseRpcStore

BRANCH = re.compile(r"^wow-engineering/fenced-([1-9][0-9]*)-([1-9][0-9]*)-([a-z0-9-]{8,64})$")


class SupabaseLeaseController:
    """Narrow claim/bind/close/release adapter around the existing lease RPCs."""

    def __init__(self, base_url: str, service_role_key: str, expected_project_id: str):
        self.store = SupabaseRpcStore(base_url, service_role_key, expected_project_id)
        self.base_url = self.store.base_url
        self.key = self.store.key

    def _get(self, table: str, query: dict[str, str]) -> list[dict]:
        params = urlencode(query)
        url = f"{self.base_url}/rest/v1/{table}?{params}"
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        req = Request(url, headers={
            "apikey": self.key,
            "Authorization": "Bearer " + self.key,
            "Accept": "application/json",
        }, method="GET")
        try:
            with build_opener(NoRedirect).open(req, timeout=15) as response:
                import json
                value = json.load(response)
        except (HTTPError, URLError, OSError, ValueError) as exc:
            raise FencingHold("LEASE_STORE_UNAVAILABLE") from exc
        if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
            raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        return value

    @staticmethod
    def _closed_key(row: dict) -> tuple[int, int, str, str]:
        try:
            return (int(row["incident_id"]), int(row["epoch"]),
                    str(row["owner_id"]), str(row["lease_group"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise FencingHold("WRITER_EPOCH_INVENTORY_INVALID") from exc

    def _lease_row(self, incident_id: int) -> dict | None:
        rows = self._get("wow_engineering_incident_writer_leases", {
            "incident_id": f"eq.{incident_id}",
            "select": "incident_id,owner_id,epoch,lease_group,branch,pr_number,state,expires_at",
            "limit": "2",
        })
        if len(rows) > 1:
            raise FencingHold("WRITER_LEASE_IDENTITY_AMBIGUOUS")
        return rows[0] if rows else None

    def _closed_rows(self, incident_id: int | None = None) -> list[dict]:
        query = {
            "select": "incident_id,epoch,owner_id,lease_group",
            "limit": "5000",
        }
        if incident_id is not None:
            query["incident_id"] = f"eq.{incident_id}"
        return self._get("wow_engineering_closed_writer_epochs", query)

    @staticmethod
    def _is_expired(row: dict) -> bool:
        try:
            expires = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
        except (KeyError, TypeError, ValueError) as exc:
            raise FencingHold("WRITER_LEASE_EXPIRY_UNVERIFIED") from exc
        if expires.tzinfo is None:
            raise FencingHold("WRITER_LEASE_EXPIRY_UNVERIFIED")
        return expires <= datetime.now(timezone.utc)

    def preflight(self) -> dict:
        """Prove the mutation schema exists using invalid, non-mutating RPC calls."""
        try:
            begin = self.store._rpc("wow_engineering_begin_writer_mutation", {
                "p_mutation_id": "00000000-0000-0000-0000-000000000001",
                "p_incident_id": 0, "p_owner_id": "", "p_epoch": 0,
                "p_lease_group": "GLOBAL", "p_operation": "PUSH_REF",
                "p_branch": "invalid", "p_sha": "0" * 40, "p_digest": "0" * 64,
                "p_source_pr": None, "p_source_sha": "", "p_draft": True,
            })
            bind = self.store._rpc("wow_engineering_bind_writer_branch", {
                "p_incident_id": 0, "p_owner_id": "", "p_epoch": 0,
                "p_lease_group": "GLOBAL", "p_branch": "invalid",
            })
            close = self.store._rpc("wow_engineering_close_writer_epoch", {
                "p_incident_id": 0, "p_owner_id": "", "p_epoch": 0,
                "p_lease_group": "GLOBAL",
            })
            confirm = self.store._rpc("wow_engineering_confirm_writer_mutation", {
                "p_mutation_id": "00000000-0000-0000-0000-000000000001",
                "p_incident_id": 0, "p_owner_id": "", "p_epoch": 0,
                "p_digest": "0" * 64,
            })
            if (not isinstance(begin, dict) or begin.get("status") != "DENIED"
                    or not isinstance(bind, dict) or bind.get("status") != "DENIED"
                    or not isinstance(close, dict) or close.get("status") != "DENIED"
                    or confirm is not False):
                raise FencingHold("FENCED_MUTATION_SCHEMA_PREFLIGHT_INVALID")
            released = self._get("wow_engineering_incident_writer_leases", {
                "state": "eq.RELEASED",
                "select": "incident_id,owner_id,epoch,lease_group",
                "limit": "1000",
            })
            closed = self._closed_rows()
        except FencingHold as exc:
            if str(exc) in {"LEASE_STORE_UNAVAILABLE", "LEASE_STORE_INVALID_RESPONSE"}:
                raise FencingHold("FENCED_MUTATION_SCHEMA_NOT_READY") from None
            raise
        if len(released) >= 1000 or len(closed) >= 5000:
            raise FencingHold("WRITER_EPOCH_INVENTORY_OVERFLOW")
        closed_keys = {self._closed_key(row) for row in closed}
        unreconciled = [row for row in released if self._closed_key(row) not in closed_keys]
        if unreconciled:
            raise FencingHold("WRITER_LEGACY_EPOCHS_NOT_RECONCILED")
        return {"status": "READY", "released_rows": len(released), "closed_epochs": len(closed)}

    def _release_rpc(self, incident_id: int, owner_id: str, epoch: int) -> None:
        value = self.store._rpc("wow_engineering_release_writer_lease", {
            "p_incident_id": incident_id, "p_owner_id": owner_id, "p_epoch": epoch,
        })
        if value is not True:
            raise FencingHold("WRITER_LEASE_RELEASE_UNVERIFIED")

    def claim(self, incident_id: int, owner_id: str, lease_group: str,
              ttl_seconds: int = 1800) -> dict:
        if (type(incident_id) is not int or incident_id <= 0
                or not OWNER.fullmatch(owner_id or "")
                or not GROUP.fullmatch(lease_group or "")
                or type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 1800):
            raise FencingHold("WRITER_LEASE_CLAIM_IDENTITY_INVALID")
        row = self._lease_row(incident_id)
        if row:
            old_owner, old_epoch, old_group = row.get("owner_id"), row.get("epoch"), row.get("lease_group")
            state = row.get("state")
            if state == "HELD" and not self._is_expired(row):
                if old_owner == owner_id and old_group == lease_group:
                    return {
                        "incident_id": incident_id, "owner_id": owner_id,
                        "epoch": int(old_epoch), "lease_group": lease_group,
                        "branch": str(row.get("branch") or "pending"),
                        "expires_at": row.get("expires_at"), "reused": True,
                    }
                raise FencingHold("WRITER_LEASE_BUSY")
            if state == "HELD" and self._is_expired(row):
                status = self.store.close_epoch(incident_id, str(old_owner), int(old_epoch), str(old_group))
                if status != "DRAINED":
                    raise FencingHold("WRITER_EXPIRED_EPOCH_DRAINING")
                self._release_rpc(incident_id, str(old_owner), int(old_epoch))
            elif state == "RELEASED":
                closed = {self._closed_key(v) for v in self._closed_rows(incident_id)}
                if self._closed_key(row) not in closed:
                    raise FencingHold("WRITER_PREVIOUS_EPOCH_NOT_CLOSED")
            else:
                raise FencingHold("WRITER_LEASE_STATE_UNSUPPORTED")
        value = self.store._rpc("wow_engineering_claim_writer_lease", {
            "p_incident_id": incident_id, "p_owner_id": owner_id,
            "p_lease_group": lease_group, "p_branch": "pending",
            "p_pr_number": None, "p_ttl_seconds": ttl_seconds,
        })
        if not isinstance(value, dict) or value.get("ok") is not True:
            reason = value.get("reason") if isinstance(value, dict) else None
            raise FencingHold("WRITER_LEASE_BUSY" if reason == "LEASE_BUSY" else "WRITER_LEASE_CLAIM_UNVERIFIED")
        if (value.get("incident_id") != incident_id or value.get("owner_id") != owner_id
                or type(value.get("epoch")) is not int or value["epoch"] < 1):
            raise FencingHold("WRITER_LEASE_CLAIM_IDENTITY_MISMATCH")
        return {
            "incident_id": incident_id, "owner_id": owner_id,
            "epoch": value["epoch"], "lease_group": lease_group,
            "branch": "pending", "expires_at": value.get("expires_at"), "reused": False,
        }

    def bind_branch(self, receipt: dict, branch: str) -> dict:
        incident_id, owner_id, epoch, lease_group = (
            receipt.get("incident_id"), receipt.get("owner_id"),
            receipt.get("epoch"), receipt.get("lease_group"))
        match = BRANCH.fullmatch(branch or "")
        if (type(incident_id) is not int or incident_id <= 0
                or type(epoch) is not int or epoch <= 0
                or not OWNER.fullmatch(owner_id or "")
                or not GROUP.fullmatch(lease_group or "")
                or not match or int(match.group(1)) != incident_id
                or int(match.group(2)) != epoch or len(branch) > 150):
            raise FencingHold("WRITER_BRANCH_BIND_IDENTITY_INVALID")
        value = self.store._rpc("wow_engineering_bind_writer_branch", {
            "p_incident_id": incident_id, "p_owner_id": owner_id,
            "p_epoch": epoch, "p_lease_group": lease_group, "p_branch": branch,
        })
        if not isinstance(value, dict) or value.get("status") != "BOUND" or value.get("branch") != branch:
            raise FencingHold("WRITER_BRANCH_BIND_DENIED")
        return {**receipt, "branch": branch}

    def release(self, receipt: dict) -> str:
        incident_id, owner_id, epoch, lease_group = (
            receipt.get("incident_id"), receipt.get("owner_id"),
            receipt.get("epoch"), receipt.get("lease_group"))
        if (type(incident_id) is not int or incident_id <= 0
                or type(epoch) is not int or epoch <= 0
                or not OWNER.fullmatch(owner_id or "")
                or not GROUP.fullmatch(lease_group or "")):
            raise FencingHold("WRITER_LEASE_RECEIPT_INVALID")
        row = self._lease_row(incident_id)
        if not row or row.get("owner_id") != owner_id or row.get("epoch") != epoch or row.get("lease_group") != lease_group:
            raise FencingHold("WRITER_LEASE_RELEASE_IDENTITY_MISMATCH")
        if row.get("state") == "RELEASED":
            closed = {self._closed_key(v) for v in self._closed_rows(incident_id)}
            if self._closed_key(row) in closed:
                return "ALREADY_RELEASED"
            raise FencingHold("WRITER_PREVIOUS_EPOCH_NOT_CLOSED")
        status = self.store.close_epoch(incident_id, owner_id, epoch, lease_group)
        if status == "DRAINING":
            return "DRAINING"
        if status != "DRAINED":
            raise FencingHold("WRITER_EPOCH_CLOSE_DENIED")
        self._release_rpc(incident_id, owner_id, epoch)
        verified = self._lease_row(incident_id)
        if (not verified or verified.get("state") != "RELEASED"
                or verified.get("owner_id") != owner_id or verified.get("epoch") != epoch
                or verified.get("lease_group") != lease_group):
            raise FencingHold("WRITER_LEASE_RELEASE_READBACK_FAILED")
        return "RELEASED"
