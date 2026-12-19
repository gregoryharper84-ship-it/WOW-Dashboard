"""Verify and optionally copy the two reviewed upstream multiarch images.

Default is read-only. Publication is permitted only in the isolated owner
bootstrap workflow, never from PR, scheduled, main, or local execution.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

OWNER = "gregoryharper84-ship-it"
REPOSITORY = OWNER + "/WOW-Dashboard"
BRANCH = "refs/heads/bootstrap/dec16-ci-ghcr-only"
MARKER = "WOW-OWNER-APPROVED-GHCR-BOOTSTRAP-DEC16"
ACCEPT = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
MAX_BODY = 1024 * 1024


@dataclass(frozen=True)
class Image:
    repo: str
    tag: str
    index: str
    amd64: str

    @property
    def source(self):
        return f"public.ecr.aws/docker/library/{self.repo}@{self.index}"

    @property
    def target(self):
        return f"ghcr.io/{OWNER}/wow-ci-{self.repo}:{self.tag}"

    @property
    def pinned_target(self):
        return f"ghcr.io/{OWNER}/wow-ci-{self.repo}@{self.index}"


IMAGES = (
    Image("postgres", "16",
          "sha256:a58e0deb74f7f4e9241cabc21dc18b9ba9d1e6d311fe099edbfd52fc8692c811",
          "sha256:93ae0bbaa24901043cb60b584589bc6b899e162bce714b9a78b2d4db5bbce11a"),
    Image("redis", "7-alpine",
          "sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe",
          "sha256:e4ee3e03ce8f75471f40937a7c6b2b0e500390b6812fcdf5cb32c01295ded446"),
)


class Hold(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Hold("UNEXPECTED_REDIRECT")


def fetch(url, headers=None):
    try:
        opener = urllib.request.build_opener(NoRedirect())
        with opener.open(urllib.request.Request(url, headers=headers or {}), timeout=15) as response:
            raw = response.read(MAX_BODY + 1)
    except (OSError, urllib.error.URLError) as exc:
        # No credential-bearing URL or response content in logs.
        raise Hold("REGISTRY_HTTP_UNAVAILABLE") from None
    if len(raw) > MAX_BODY:
        raise Hold("REGISTRY_RESPONSE_LIMIT")
    return raw


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def validate_index(image, raw):
    if digest(raw) != image.index:
        raise Hold("INDEX_DIGEST_MISMATCH")
    index = json.loads(raw)
    matches = [row.get("digest") for row in index.get("manifests", [])
               if row.get("platform", {}).get("os") == "linux"
               and row.get("platform", {}).get("architecture") == "amd64"]
    if matches != [image.amd64]:
        raise Hold("AMD64_MANIFEST_MISMATCH")
    return index


def preflight(image, get=fetch):
    # Current authoritative tag metadata must still match the reviewed digest.
    # Never substitute a moved tag or silently choose another platform.
    metadata = json.loads(get(f"https://hub.docker.com/v2/repositories/library/{image.repo}/tags/{image.tag}"))
    if metadata.get("name") != image.tag or metadata.get("digest") != image.index:
        raise Hold("UPSTREAM_TAG_MOVED_OR_INVALID")
    matches = [row.get("digest") for row in metadata.get("images", [])
               if row.get("os") == "linux" and row.get("architecture") == "amd64"]
    if matches != [image.amd64]:
        raise Hold("UPSTREAM_AMD64_MISMATCH")
    query = urllib.parse.urlencode({"service": "public.ecr.aws",
                                    "scope": f"repository:docker/library/{image.repo}:pull"})
    token = json.loads(get("https://public.ecr.aws/token/?" + query)).get("token")
    if not isinstance(token, str) or not token or "\n" in token or "\r" in token:
        raise Hold("ECR_TOKEN_INVALID")
    raw = get(f"https://public.ecr.aws/v2/docker/library/{image.repo}/manifests/{image.index}",
              {"Authorization": "Bearer " + token, "Accept": ACCEPT})
    validate_index(image, raw)
    return {"image": image.repo, "index": image.index, "linux_amd64": image.amd64,
            "official_hub_ecr_identical": True, "target": image.pinned_target}


def authorize(env):
    if (env.get("GITHUB_REPOSITORY") != REPOSITORY
            or env.get("GITHUB_REF") != BRANCH
            or env.get("GITHUB_EVENT_NAME") != "push"
            or env.get("GITHUB_ACTOR") != OWNER
            or env.get("WOW_BOOTSTRAP_MARKER") != MARKER
            or not env.get("GITHUB_TOKEN")):
        raise Hold("BOOTSTRAP_NOT_AUTHORIZED")


def run_checked(args, *, input=None, capture=False):
    try:
        p = subprocess.run(args, input=input, capture_output=True, check=False, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        raise Hold("REGISTRY_COMMAND_UNAVAILABLE") from None
    if p.returncode:
        # Do not leak registry authentication diagnostics; a failed copy holds.
        raise Hold("REGISTRY_COMMAND_FAILED")
    return p.stdout if capture else None


def mirror_all(env, *, get=fetch, run=run_checked):
    authorize(env)
    receipts = [preflight(image, get) for image in IMAGES]  # both sources pass before first write
    with tempfile.TemporaryDirectory(prefix="wow-ghcr-auth-") as tmp:
        auth = str(Path(tmp) / "auth.json")
        run(["skopeo", "login", "--authfile", auth, "--username", OWNER,
             "--password-stdin", "ghcr.io"], input=(env["GITHUB_TOKEN"] + "\n").encode())
        for image, receipt in zip(IMAGES, receipts):
            # Preserve the complete index and all platform child manifests.
            run(["skopeo", "copy", "--all", "--preserve-digests", "--dest-authfile", auth,
                 "docker://" + image.source, "docker://" + image.target])
            raw = run(["skopeo", "inspect", "--raw", "--authfile", auth,
                       "docker://" + image.target], capture=True)
            validate_index(image, raw)
            raw = run(["skopeo", "inspect", "--raw", "--authfile", auth,
                       "docker://" + image.pinned_target], capture=True)
            validate_index(image, raw)
            receipt["target_digest_verified"] = True
            print(json.dumps(receipt, sort_keys=True), flush=True)
    return receipts


def main(argv):
    if argv == ["--verify-only"]:
        for image in IMAGES:
            print(json.dumps(preflight(image), sort_keys=True))
    elif argv == ["--publish"]:
        mirror_all(os.environ)
    else:
        raise Hold("EXPLICIT_MODE_REQUIRED")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Hold as exc:
        print("BOOTSTRAP_HELD:", str(exc), file=sys.stderr)
        raise SystemExit(1)
    except (ValueError, TypeError, KeyError):
        print("BOOTSTRAP_HELD: INVALID_RESPONSE", file=sys.stderr)
        raise SystemExit(1)
