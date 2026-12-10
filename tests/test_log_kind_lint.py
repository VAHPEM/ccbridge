# -*- coding: utf-8 -*-
"""`ccbridge log --kind K` stores `kind` (default progress, others refused) and the plain-language lint
(`logs.lint`, config `log_lint`) refuses internal ids: P<n>/F<n>, task ids, git hashes; REQ-<n> stays allowed."""
import json

import pytest

from ccbridge import logs
from test_log_write_cli import home, lines, repo, run_cli  # noqa: F401  (fixtures)


@pytest.mark.parametrize("kind", ["merge", "decision", "problem", "milestone", "needs-ve", "progress"])
def test_log_kind_stored(home, repo, kind):
    r = run_cli(["log", "--kind", kind, "The merge queue now survives a restart"], home, repo)
    assert r.returncode == 0, r.stderr
    [ln] = lines(home, repo)
    assert ln["kind"] == kind


def test_log_kind_default_progress(home, repo):
    assert run_cli(["log", "Tests pass on python 3.9"], home, repo).returncode == 0
    assert lines(home, repo)[0]["kind"] == "progress"


def test_log_kind_invalid_refused(home, repo):
    r = run_cli(["log", "--kind", "chatter", "hello there"], home, repo)
    assert r.returncode == 2 and "kind" in r.stderr
    assert not (home / "logs").exists() or lines(home, repo) == []
    with pytest.raises(logs.LogError, match="--kind"):
        logs.write("hello", repo=str(repo), kind="nope", by="shell")


@pytest.mark.parametrize("msg,bad", [
    ("P13: branch moved onto main", "P13"),
    ("closed F1 after the review", "F1"),
    ("task t1210-170641-w2-t3-merge-queue finished", "t1210-170641"),
    ("merged as 3db4104 into main", "3db4104"),
    ("head is 6b46369e0f2a1c3d4b5a69788796a5b4c3d2e1f0 now", "6b46369e0f2a1c3d4b5a69788796a5b4c3d2e1f0"),
])
def test_log_lint_refuses_internal_ids(home, repo, msg, bad):
    r = run_cli(["log", msg], home, repo)
    assert r.returncode == 2
    assert repr(bad) in r.stderr and "write for a reader who knows no internal ids" in r.stderr
    assert not (home / "logs").exists() or lines(home, repo) == []


@pytest.mark.parametrize("msg", [
    "REQ-35 taken: the orphan rule is now locked",
    "Merged the restart fix into main; panes come back after a Mac restart",
    "the deadbeef buffer and 1234567 bytes are not hashes",
    "Python 3.9 and PF2 or P1x are fine",
])
def test_log_lint_clean_sentence_passes(home, repo, msg):
    r = run_cli(["log", "--kind", "milestone", msg], home, repo)
    assert r.returncode == 0, r.stderr
    assert lines(home, repo)[0]["msg"] == msg


def test_log_lint_off_by_config(home, repo):
    (home / "config.json").write_text(json.dumps({"log_lint": False}))
    r = run_cli(["log", "P13 merged as 3db4104"], home, repo)
    assert r.returncode == 0, r.stderr
    assert lines(home, repo)[0]["msg"] == "P13 merged as 3db4104"


def test_log_lint_function():
    assert logs.lint("fine sentence") is None
    assert logs.lint("see F2 then P3") == "F2"
