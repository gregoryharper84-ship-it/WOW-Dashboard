"""Digest manifest for the trusted writer files a credentialed job runs.

The implementation job runs candidate code, so nothing it uploads is trusted.
Each credentialed job checks out the dispatch SHA itself and compares its own
files with the manifest written by the trusted admission job.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

TRUSTED_FILES = (
    "engineering_writer_admission.py",
    "engineering_fenced_writer.py",
    "engineering_fenced_mutation_cli.py",
    "engineering_incident_identity.py",
    "agent_identity_policy.py",
)


class ManifestError(RuntimeError):
    pass


def manifest(directory: Path) -> dict[str, str]:
    digests = {}
    for name in TRUSTED_FILES:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ManifestError(f"TRUSTED_FILE_MISSING:{name}")
        digests[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


def verify(directory: Path, manifest_path: Path) -> None:
    try:
        expected = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ManifestError("TRUSTED_MANIFEST_UNREADABLE") from None
    if not isinstance(expected, dict) or set(expected) != set(TRUSTED_FILES):
        raise ManifestError("TRUSTED_MANIFEST_INVALID")
    actual = manifest(directory)
    changed = sorted(name for name in TRUSTED_FILES if actual[name] != expected[name])
    if changed:
        raise ManifestError("TRUSTED_FILE_DIGEST_MISMATCH:" + ",".join(changed))


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 3 and argv[0] == "write":
            Path(argv[2]).write_text(
                json.dumps(manifest(Path(argv[1])), sort_keys=True) + "\n", encoding="utf-8")
        elif len(argv) == 3 and argv[0] == "verify":
            verify(Path(argv[1]), Path(argv[2]))
        else:
            raise ManifestError("TRUSTED_MANIFEST_ARGUMENT_INVALID")
    except ManifestError as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
