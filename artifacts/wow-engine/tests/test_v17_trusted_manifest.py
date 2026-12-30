"""Trusted writer file digests fail closed on any change."""
import json

import pytest

from v17 import engineering_trusted_manifest as tm


def _files(tmp_path):
    for name in tm.TRUSTED_FILES:
        (tmp_path / name).write_text(f"# {name}\n", encoding="utf-8")
    return tmp_path


def test_unchanged_files_verify(tmp_path):
    _files(tmp_path)
    out = tmp_path / "m.json"
    assert tm.main(["write", str(tmp_path), str(out)]) == 0
    assert tm.main(["verify", str(tmp_path), str(out)]) == 0


@pytest.mark.parametrize("tamper", ["edit", "delete", "symlink"])
def test_changed_missing_or_linked_file_fails(tmp_path, tamper):
    _files(tmp_path)
    out = tmp_path / "m.json"
    tm.main(["write", str(tmp_path), str(out)])
    target = tmp_path / tm.TRUSTED_FILES[0]
    if tamper == "edit":
        target.write_text("# replaced\n", encoding="utf-8")
    else:
        target.unlink()
        if tamper == "symlink":
            (tmp_path / "other.py").write_text(f"# {tm.TRUSTED_FILES[0]}\n", encoding="utf-8")
            target.symlink_to(tmp_path / "other.py")
    assert tm.main(["verify", str(tmp_path), str(out)]) == 1


def test_manifest_with_extra_or_missing_entries_fails(tmp_path):
    _files(tmp_path)
    out = tmp_path / "m.json"
    tm.main(["write", str(tmp_path), str(out)])
    data = json.loads(out.read_text())
    data["extra.py"] = "0" * 64
    out.write_text(json.dumps(data))
    assert tm.main(["verify", str(tmp_path), str(out)]) == 1
    out.write_text("not json")
    assert tm.main(["verify", str(tmp_path), str(out)]) == 1
