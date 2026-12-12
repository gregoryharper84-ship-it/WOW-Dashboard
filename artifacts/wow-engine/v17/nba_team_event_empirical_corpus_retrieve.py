"""Retrieve the pinned NBA TEAM_EVENT fixed-window empirical corpus.

The raw settled JSON is intentionally kept out of PR tips so Independent QA can
capture a complete source diff. The lossless pin lives on the authorized data
branch / corpus tag. Retrieval fails closed unless the SHA-256 matches the
manifest. can_execute=false.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from hashlib import sha256
from pathlib import Path
from typing import Any

CAN_EXECUTE = False
MANIFEST_NAME = "nba_team_event_fixed_window_2024_2026_MANIFEST.json"
CORPUS_NAME = "nba_team_event_fixed_window_2024_2026_settled.json"
V17_DATASETS = Path(__file__).resolve().parent / "datasets"
REPO_ROOT = Path(__file__).resolve().parents[3]


def load_manifest(path: Path | None = None) -> dict[str, Any]:
    manifest_path = path or (V17_DATASETS / MANIFEST_NAME)
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if str(payload.get("kind") or "") != "NBA_TEAM_EVENT_EMPIRICAL_FIXED_WINDOW_CORPUS_MANIFEST":
        raise ValueError("CORPUS_MANIFEST_KIND_INVALID")
    digest = str(payload.get("dataset_sha256") or "").strip().lower()
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise ValueError("CORPUS_MANIFEST_SHA256_INVALID")
    return payload


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def candidate_local_paths(manifest: dict[str, Any]) -> list[Path]:
    env = (os.environ.get("WOW_NBA_TEAM_EVENT_CORPUS_PATH") or "").strip()
    out: list[Path] = []
    if env:
        out.append(Path(env).expanduser())
    durable = manifest.get("durable_storage") or {}
    for rel in durable.get("local_cache_paths") or []:
        text = str(rel).strip()
        if not text:
            continue
        path = Path(text)
        out.append(path if path.is_absolute() else (REPO_ROOT / path))
    out.append(V17_DATASETS / CORPUS_NAME)
    # De-dupe while preserving order.
    seen: set[str] = set()
    unique: list[Path] = []
    for path in out:
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def find_local_corpus(manifest: dict[str, Any] | None = None) -> Path | None:
    body = manifest or load_manifest()
    expected = str(body["dataset_sha256"]).strip().lower()
    for path in candidate_local_paths(body):
        if path.is_file() and file_sha256(path) == expected:
            return path
    return None


def _download(url: str, timeout: float = 60.0) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "wow-nba-team-event-corpus-retrieve/1.0", "Accept": "application/json"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def retrieval_urls(manifest: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    durable = manifest.get("durable_storage") or {}
    for location in durable.get("authorized_locations") or []:
        if not isinstance(location, dict):
            continue
        if str(location.get("kind") or "") not in {"GIT_DATA_BRANCH", "GIT_TAG"}:
            continue
        raw = str(location.get("raw_url") or "").strip()
        if raw:
            urls.append(raw)
    return urls


def ensure_corpus(
    *,
    destination: Path | None = None,
    manifest_path: Path | None = None,
    allow_network: bool = True,
) -> Path:
    """Return a local path to the exact pinned corpus, retrieving if needed."""
    manifest = load_manifest(manifest_path)
    expected = str(manifest["dataset_sha256"]).strip().lower()
    existing = find_local_corpus(manifest)
    if existing is not None:
        return existing

    dest = destination or (V17_DATASETS / CORPUS_NAME)
    dest.parent.mkdir(parents=True, exist_ok=True)

    if not allow_network:
        raise FileNotFoundError(
            f"NBA empirical corpus missing locally and network retrieval disabled: {dest}"
        )

    errors: list[str] = []
    for url in retrieval_urls(manifest):
        try:
            payload = _download(url)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            errors.append(f"{url}: {exc}")
            continue
        digest = sha256(payload).hexdigest()
        if digest != expected:
            errors.append(f"{url}: sha256 mismatch observed={digest}")
            continue
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_bytes(payload)
        tmp.replace(dest)
        if file_sha256(dest) != expected:
            dest.unlink(missing_ok=True)
            raise RuntimeError("CORPUS_RETRIEVAL_WRITE_VERIFY_FAILED")
        return dest

    detail = "; ".join(errors) if errors else "no authorized raw_url entries"
    raise FileNotFoundError(f"NBA empirical corpus retrieval failed: {detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)
    try:
        path = ensure_corpus(
            destination=args.destination,
            manifest_path=args.manifest,
            allow_network=not args.offline,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "status": "OK",
        "path": str(path),
        "dataset_sha256": file_sha256(path),
        "can_execute": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
