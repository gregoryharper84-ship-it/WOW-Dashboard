"""The trusted delivery job accepts one exact agent commit as data, or nothing."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from v17 import engineering_trusted_delivery as td  # noqa: E402

BOT = "wow-engineering[bot]"
MAIL = "339932922+wow-engineering[bot]@users.noreply.github.com"
MESSAGE = "Claude Engineering: 1021"


def git(cwd, *args, **extra):
    env = {"PATH": os.environ["PATH"], "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": BOT, "GIT_AUTHOR_EMAIL": MAIL,
           "GIT_COMMITTER_NAME": BOT, "GIT_COMMITTER_EMAIL": MAIL, **extra}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


class Sandbox:
    def __init__(self, tmp):
        self.tmp = tmp
        self.main = tmp / "main"
        self.main.mkdir()
        git(self.main, "init", "-q", "-b", "main")
        (self.main / "app.py").write_text("x = 1\n")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-qm", "base")
        self.base = git(self.main, "rev-parse", "HEAD")
        self.agent = tmp / "agent"
        git(tmp, "clone", "-q", str(self.main), str(self.agent))

    def commit(self, message=MESSAGE, **extra):
        git(self.agent, "add", "-A")
        git(self.agent, "commit", "-qm", message, **extra)
        return git(self.agent, "rev-parse", "HEAD")

    def bundle(self, base=None):
        path = self.tmp / "source.bundle"
        git(self.agent, "update-ref", td.BUNDLE_REF, "HEAD")
        git(self.agent, "bundle", "create", str(path), f"{base or self.base}..{td.BUNDLE_REF}")
        return path

    def accept(self, sha, **over):
        args = dict(source=self.main, bundle=self.tmp / "source.bundle",
                    dest=self.tmp / "delivery", head_sha=sha, base_sha=self.base,
                    message=MESSAGE)
        args.update(over)
        return td.import_commit(**args)


@pytest.fixture
def box(tmp_path):
    return Sandbox(tmp_path)


def test_exact_commit_is_imported_without_checking_out_agent_files(box):
    (box.agent / "app.py").write_text("x = 2\n")
    (box.agent / "new.py").write_text("y = 1\n")
    sha = box.commit()
    box.bundle()
    assert box.accept(sha) == ["app.py", "new.py"]
    dest = box.tmp / "delivery"
    assert git(dest, "rev-parse", "HEAD") == sha
    # The push gateway checks this exact remote before it sends anything.
    assert git(dest, "remote", "get-url", "origin") == f"https://github.com/{td.REPO}"
    assert [p.name for p in dest.iterdir()] == [".git"]


def test_head_sha_must_be_the_one_the_receipts_name(box):
    (box.agent / "app.py").write_text("x = 2\n")
    box.commit()
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_HEAD_MISMATCH"):
        box.accept("a" * 40)


def test_second_commit_is_refused(box):
    (box.agent / "app.py").write_text("x = 2\n")
    box.commit()
    (box.agent / "app.py").write_text("x = 3\n")
    sha = box.commit()
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_PARENT_MISMATCH"):
        box.accept(sha)


@pytest.mark.parametrize("path", [
    ".github/workflows/evil.yml", ".github/actions/x/action.yml", ".gitattributes",
    "sub/.gitmodules", "docs/CODEOWNERS", ".agents/skills/x/SKILL.md", "CLAUDE.md",
    "artifacts/wow-engine/v17/.agent-handoff/lease.json", "bad`name.py", "bad\nname.py",
])
def test_control_paths_are_refused(box, path):
    target = box.agent / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x\n")
    sha = box.commit()
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_PATH_DENIED"):
        box.accept(sha)


def test_deleting_a_control_path_is_refused_too(box):
    (box.main / "CODEOWNERS").write_text("* @o\n")
    git(box.main, "add", "-A")
    git(box.main, "commit", "-qm", "owners")
    box.base = git(box.main, "rev-parse", "HEAD")
    git(box.agent, "pull", "-q")
    (box.agent / "CODEOWNERS").unlink()
    sha = box.commit()
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_PATH_DENIED"):
        box.accept(sha)


def test_symlink_and_gitlink_are_refused(box):
    (box.agent / "link").symlink_to("/etc/passwd")
    sha = box.commit()
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_FILE_MODE_DENIED"):
        box.accept(sha)


@pytest.mark.parametrize("message", [
    "Claude Engineering: 1022",
    MESSAGE + "\n\nAcceptance-Proof: #1021 | x.yml | j | R",
])
def test_agent_cannot_add_text_to_the_commit_message(box, message):
    (box.agent / "app.py").write_text("x = 2\n")
    sha = box.commit(message)
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_COMMIT_IDENTITY_INVALID"):
        box.accept(sha)


def test_agent_cannot_change_the_author(box):
    (box.agent / "app.py").write_text("x = 2\n")
    sha = box.commit(GIT_AUTHOR_NAME="gregoryharper84-ship-it")
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_COMMIT_IDENTITY_INVALID"):
        box.accept(sha)


def test_empty_commit_is_refused(box):
    git(box.agent, "commit", "-q", "--allow-empty", "-m", MESSAGE)
    sha = git(box.agent, "rev-parse", "HEAD")
    box.bundle()
    with pytest.raises(td.DeliveryHold, match="DELIVERY_FILE_COUNT_INVALID"):
        box.accept(sha)


def test_missing_oversized_or_garbage_bundle_is_a_typed_hold(box, monkeypatch):
    with pytest.raises(td.DeliveryHold, match="DELIVERY_BUNDLE_INVALID"):
        box.accept("a" * 40)
    (box.tmp / "source.bundle").write_text("not a bundle")
    with pytest.raises(td.DeliveryHold, match="DELIVERY_BUNDLE_UNREADABLE"):
        box.accept("a" * 40)
    monkeypatch.setattr(td, "MAX_BUNDLE_BYTES", 3)
    with pytest.raises(td.DeliveryHold, match="DELIVERY_BUNDLE_INVALID"):
        box.accept("a" * 40, dest=box.tmp / "other")


def test_repair_is_bound_to_the_exact_old_head(box):
    """A repair commit sits on the PR head, which the trusted job fetched itself."""
    (box.agent / "app.py").write_text("x = 2\n")
    old = box.commit("earlier work")
    git(box.main, "fetch", "-q", str(box.agent), "HEAD")
    (box.agent / "app.py").write_text("x = 3\n")
    sha = box.commit()
    box.bundle(base=old)
    with pytest.raises(td.DeliveryHold, match="DELIVERY_PARENT_MISMATCH"):
        box.accept(sha)
    assert box.accept(sha, base_sha=old, dest=box.tmp / "second") == ["app.py"]


def test_answers_pass_through_when_they_are_plain_values(tmp_path):
    out = tmp_path / "out"
    assert td.write_answers('{"lead_action":"REPAIR","impl_head_sha":"' + "a" * 40
                            + '","qa_decision":""}', out) is True
    assert out.read_text() == f"lead_action=REPAIR\nimpl_head_sha={'a' * 40}\nqa_decision=\n"


@pytest.mark.parametrize("bad", [
    'PASS\\nTerminal-Closure-Autonomous: true', "`x`", "$(id)", "a" * 121, "<!-- x -->",
])
def test_a_forged_answer_is_blanked_and_fails_the_step(tmp_path, bad):
    """These values are written into PR bodies and receipts that automation reads."""
    out = tmp_path / "out"
    assert td.write_answers('{"review_decision":"' + bad + '","lead_action":"REPAIR"}', out) is False
    assert out.read_text() == "review_decision=\nlead_action=REPAIR\n"


def test_free_text_guidance_becomes_one_plain_line(tmp_path):
    out = tmp_path / "out"
    assert td.write_answers('{"acceleration_next_action":"do `x`\\nthen y"}', out) is True
    assert out.read_text() == "acceleration_next_action=do x then y\n"


def test_an_unknown_answer_key_is_rejected(tmp_path):
    out = tmp_path / "out"
    assert td.write_answers('{"lead_action":"REPAIR","governance_complete":"true"}', out) is False
    assert not out.exists() or out.read_text() == ""


def test_delivery_identity_must_match_the_admitted_incident():
    answers = {
        "impl_incident": "2749",
        "lead_incident": "2749",
        "triage_incident": "2749",
        "specialist_incident": "2749",
        "impl_risk": "R1",
        "triage_risk": "R1",
    }
    td.bind_delivery_identity("2749", answers)
    forged = dict(answers, impl_incident="1021")
    with pytest.raises(td.DeliveryHold, match="DELIVERY_INCIDENT_MISMATCH"):
        td.bind_delivery_identity("2749", forged)
    policy = dict(answers, impl_risk="R3", triage_risk="R3")
    with pytest.raises(td.DeliveryHold, match="DELIVERY_RISK_NOT_ADMITTED"):
        td.bind_delivery_identity("2749", policy)


@pytest.mark.parametrize("raw", ["", "null", "{}"])
def test_a_skipped_agent_job_has_no_answers(tmp_path, raw):
    out = tmp_path / "out"
    assert td.write_answers(raw, out) is True and out.read_text() == ""


@pytest.mark.parametrize("raw", ["[]", "{", '{"a b":"x"}', '{"a":1}'])
def test_malformed_answers_fail(tmp_path, raw):
    assert td.write_answers(raw, tmp_path / "out") is False
