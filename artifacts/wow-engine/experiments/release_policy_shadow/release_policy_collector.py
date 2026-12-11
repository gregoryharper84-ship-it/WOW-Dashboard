"""Read-only adapter for the existing WOW governance collector, shadow only.

This module accepts an authenticated GET transport supplied by the caller. It
does not mint credentials, write checks, call providers, approve, merge, deploy
or promote. Until protected-main integration, do not execute PR-controlled
code with privileged credentials. An unverified security disposition stays held.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from release_policy_shadow import evaluate, policy_digest

REPOSITORY = "gregoryharper84-ship-it/WOW-Dashboard"
SHA = re.compile(r"^[0-9a-f]{40}$")
MAX_PAGES = 10
MAX_FILES = 100


class EvidenceError(ValueError):
    pass


def _read(fetch, path, kind):
    status, obj = fetch(path)
    if status != 200 or not isinstance(obj, kind):
        raise EvidenceError("READ_UNAVAILABLE:" + path.split("?")[0])
    return obj


def _list(fetch, path, key=None):
    rows = []
    expected = None
    for page in range(1, MAX_PAGES + 1):
        sep = "&" if "?" in path else "?"
        data = _read(fetch, path + sep + f"per_page=100&page={page}",
                     dict if key else list)
        if key:
            count = data.get("total_count")
            if type(count) is not int or count < 0 or (expected is not None and expected != count):
                raise EvidenceError("INVENTORY_COUNT_INVALID")
            expected = count
            data = data.get(key)
        if not isinstance(data, list) or any(not isinstance(r, dict) for r in data):
            raise EvidenceError("INVENTORY_ROW_INVALID")
        rows.extend(data)
        if len(data) < 100:
            if expected is not None and len(rows) != expected:
                raise EvidenceError("INVENTORY_TRUNCATED")
            return rows
    raise EvidenceError("INVENTORY_PAGE_LIMIT")


def _pr_identity(pr):
    return (pr.get("number"), pr.get("state"), pr.get("draft"), pr.get("merged"),
            (pr.get("head") or {}).get("sha"),
            ((pr.get("head") or {}).get("repo") or {}).get("full_name"),
            (pr.get("base") or {}).get("sha"),
            (pr.get("base") or {}).get("ref"),
            ((pr.get("base") or {}).get("repo") or {}).get("full_name"),
            (pr.get("user") or {}).get("id"), pr.get("changed_files"))


def _tree_entry(fetch, prefix, commit_sha, path, cache):
    """Use Git tree modes rather than Contents API symlink dereferencing."""
    if commit_sha not in cache:
        obj = _read(fetch, f"{prefix}/git/commits/{commit_sha}", dict)
        cache[commit_sha] = (obj.get("tree") or {}).get("sha")
    tree = cache[commit_sha]
    parts = path.split("/")
    for i, part in enumerate(parts):
        if not isinstance(tree, str) or not SHA.fullmatch(tree):
            raise EvidenceError("TREE_ID_INVALID")
        if tree not in cache:
            obj = _read(fetch, f"{prefix}/git/trees/{tree}", dict)
            if obj.get("truncated") is not False or not isinstance(obj.get("tree"), list):
                raise EvidenceError("TREE_TRUNCATED")
            cache[tree] = obj["tree"]
        matches = [x for x in cache[tree] if isinstance(x, dict) and x.get("path") == part]
        if len(matches) != 1:
            raise EvidenceError("TREE_PATH_UNRESOLVED")
        row = matches[0]
        if i == len(parts)-1:
            return row
        if row.get("type") != "tree" or row.get("mode") != "040000":
            raise EvidenceError("TREE_DIRECTORY_INVALID")
        tree = row.get("sha")
    raise EvidenceError("TREE_PATH_UNRESOLVED")


def collect(*, fetch, pr_number, expected_head, policy_main_sha,
            tier0_paths, tier1_paths, required_checks, trust_root,
            trusted_reviewer_ids, expected_policy_sha256,
            reviewed_isolation=False, reviewed_contract=False,
            security_veto=None):
    """Collect exact PR facts and call pure evaluator. Policy inputs must come
    from protected main; this adapter alone cannot authenticate policy or
    security-veto inputs. Default security disposition is unknown, not clear.
    """
    out = dict(mode="SHADOW_ONLY", tier=2, ready=False, can_execute=False,
               merge_authorized=False, publication_authorized=False,
               head_sha=expected_head, reasons=[])
    try:
        if (type(pr_number) is not int or pr_number <= 0 or
                not all(isinstance(x, str) and SHA.fullmatch(x)
                        for x in (expected_head, policy_main_sha))):
            raise EvidenceError("REQUEST_INVALID")
        prefix = "repos/" + REPOSITORY
        pr_path = f"{prefix}/pulls/{pr_number}"
        main_path = f"{prefix}/git/ref/heads/main"
        main = _read(fetch, main_path, dict)
        if (main.get("object") or {}).get("sha") != policy_main_sha:
            raise EvidenceError("POLICY_MAIN_STALE")
        pr = _read(fetch, pr_path, dict)
        ident = _pr_identity(pr)
        (number, state, draft, merged, head, head_repo, base, base_ref,
         base_repo, author_id, declared) = ident
        if (number != pr_number or state != "open" or draft is not False or
                merged is not False or head != expected_head or head_repo != REPOSITORY or
                base_ref != "main" or base_repo != REPOSITORY or base != policy_main_sha or
                type(author_id) is not int or author_id <= 0 or
                type(declared) is not int or not 0 < declared <= MAX_FILES):
            raise EvidenceError("PR_IDENTITY_OR_SYNC_INVALID")
        files = _list(fetch, pr_path + "/files")
        if len(files) != declared:
            raise EvidenceError("FILES_TRUNCATED")
        paths = [x.get("filename") for x in files]
        if any(not isinstance(x, str) or not x or any(p in ("", ".", "..") for p in x.split("/")) for x in paths) or len(set(paths)) != len(paths):
            raise EvidenceError("FILES_PATH_INVALID")
        content_types = {}
        cache = {}
        for row in files:
            name = row["filename"]
            if name not in tier0_paths | tier1_paths:
                continue
            entry = _tree_entry(fetch, prefix, head, name, cache)
            if entry.get("sha") != row.get("sha"):
                raise EvidenceError("FILE_BLOB_MISMATCH")
            content_types[name] = "file" if entry.get("type") == "blob" and entry.get("mode") == "100644" else "nonregular"
        raw_checks = _list(fetch, f"{prefix}/commits/{head}/check-runs?filter=all", "check_runs")
        checks = [dict(id=x.get("id"), name=x.get("name"), app_id=(x.get("app") or {}).get("id"),
                       head_sha=x.get("head_sha"), status=x.get("status"), conclusion=x.get("conclusion"))
                  for x in raw_checks]
        raw_reviews = _list(fetch, pr_path + "/reviews")
        reviews = [dict(id=x.get("id"), user_id=(x.get("user") or {}).get("id"),
                        state=x.get("state"), commit_id=x.get("commit_id"),
                        trusted_reviewer=(x.get("user") or {}).get("id") in trusted_reviewer_ids)
                   for x in raw_reviews]
        latest = _read(fetch, pr_path, dict)
        latest_main = _read(fetch, main_path, dict)
        if _pr_identity(latest) != ident or (latest_main.get("object") or {}).get("sha") != policy_main_sha:
            raise EvidenceError("PR_OR_MAIN_MOVED_DURING_COLLECTION")
        out = evaluate(head=head, expected_head=expected_head, base=base, files=files,
                       declared_count=declared, content_types=content_types,
                       tier0_paths=tier0_paths, tier1_paths=tier1_paths, trust_root=trust_root,
                       reviewed_isolation=reviewed_isolation, reviewed_contract=reviewed_contract,
                       checks=checks, required_checks=required_checks, reviews=reviews,
                       author_id=author_id, inventory_complete=True, evidence_verified=True,
                       final_head=(latest.get("head") or {}).get("sha"),
                       security_veto=security_veto, expected_policy_sha256=expected_policy_sha256)
        out["policy_main_sha"] = policy_main_sha
        out["check_count"] = len(checks)
        out["review_count"] = len(reviews)
        return out
    except (EvidenceError, TypeError, ValueError, KeyError, AttributeError, OSError) as exc:
        out["reasons"].append(str(exc) if isinstance(exc, EvidenceError) else "EVIDENCE_MALFORMED_OR_UNAVAILABLE")
        return out
