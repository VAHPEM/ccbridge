# -*- coding: utf-8 -*-
"""The snapshot a test container gets (`ccbridge/testenv_files.py`): nothing from outside the tree goes in, whatever a worker
does to its folders before or during the copy; one filter for `ccbridge test` and `tests/run_linux.sh`."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from testenv_world import ENV, ROOT, World, git, write  # noqa: E402

from ccbridge import harness, testenv, testenv_files as files  # noqa: E402

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="`ccbridge test` runs on Linux only")


@pytest.fixture
def tree(tmp_path):
    t = tmp_path / "tree"
    t.mkdir()
    git(t, "init", "-q")
    write(tmp_path / "outside" / "a.py", "sk-secret\n")
    write(tmp_path / "outside" / "sub" / "a.py", "sk-secret\n")
    return t


def snap(tree, endings=(), names=(), **limits):
    dst = tree.parent / f"out{len(list(tree.parent.glob('out*')))}"
    dst.mkdir()
    c = files.Copy(str(tree), str(dst), endings, names, **limits)
    c.add(files.listed(str(tree)))
    c.add(files.listed(str(tree), new=True), new=True)
    return dst, dict(c.left)


def names(d):
    return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_symlink() or p.is_file())


def test_env_files_a_linked_parent_folder_leads_nowhere(tree):
    """The hole of the old filter: a tracked `pkg/a.py` whose folder is now a link out of the tree."""
    for rel in ("pkg/a.py", "deep/sub/a.py"):
        write(tree / rel, "x = 1\n")
    git(tree, "add", "-A")
    for rel, to in (("pkg", "outside"), ("deep", "outside")):
        os.rename(str(tree / rel), str(tree.parent / ("was-" + rel)))
        os.symlink(str(tree.parent / to), str(tree / rel))
    dst, left = snap(tree)
    assert names(dst) == []
    assert left["pkg/a.py"] == left["deep/sub/a.py"] == "its folder is a link, or cannot be opened"


def test_env_files_a_parent_swapped_during_the_copy(tree, monkeypatch):
    """Swapped right after its folder was opened (the old filter had looked at the path), and before the next file."""
    for n in ("a.py", "b.py"):
        write(tree / "pkg" / n, "x = 1\n")
    write(tree.parent / "outside" / "b.py", "sk-secret\n")
    git(tree, "add", "-A")
    real, swapped = files._folder, []

    def folder(root, parts, make=False):
        fd = real(root, parts, make)
        if parts == ["pkg"] and not make and not swapped:
            swapped.append(1)
            os.rename(str(tree / "pkg"), str(tree.parent / "was"))
            os.symlink(str(tree.parent / "outside"), str(tree / "pkg"))
        return fd
    monkeypatch.setattr(files, "_folder", folder)
    dst, left = snap(tree)
    assert swapped and names(dst) == ["pkg/a.py"] and (dst / "pkg/a.py").read_text() == "x = 1\n"
    assert "pkg/b.py" in left


def test_env_files_a_file_swapped_for_a_link_after_the_look(tree, monkeypatch):
    write(tree / "a.py", "x = 1\n")
    git(tree, "add", "-A")
    real = files._open_file

    def swap(folder, name):
        (tree / "a.py").unlink()
        os.symlink(str(tree.parent / "outside" / "a.py"), str(tree / "a.py"))
        return real(folder, name)
    monkeypatch.setattr(files, "_open_file", swap)
    dst, left = snap(tree)
    assert names(dst) == [] and "a.py" in left


def test_env_files_never_writes_through_a_copied_link(tree):
    """A link that was copied, then a folder of the same name in the tree: the copy must not follow its own link."""
    os.symlink(str(tree.parent / "outside"), str(tree / "pkg"))
    dst = tree.parent / "out"
    dst.mkdir()
    c = files.Copy(str(tree), str(dst))
    c.add(["pkg"])
    (tree / "pkg").unlink()
    write(tree / "pkg/evil.py", "x\n")
    c.add(["pkg/evil.py"])
    assert os.path.islink(str(dst / "pkg")) and not (tree.parent / "outside/evil.py").exists()
    assert c.left == [("pkg/evil.py", "changed while it was copied")]


def test_env_files_final_links_are_links_and_only_regular_files_go_in(tree):
    os.symlink(str(tree.parent / "outside" / "a.py"), str(tree / "link.py"))
    os.mkfifo(str(tree / "pipe.py"))
    write(tree / "run.sh", "x\n", 0o755)
    git(tree, "add", "link.py", "run.sh")
    dst, left = snap(tree)
    assert os.readlink(str(dst / "link.py")) == str(tree.parent / "outside" / "a.py")
    assert os.access(str(dst / "run.sh"), os.X_OK) and names(dst) == ["link.py", "run.sh"]
    c = files.Copy(str(tree), str(dst))
    c.add(["pipe.py"], new=True)
    assert c.left == [("pipe.py", "not a regular file")]


def test_env_files_secrets_ignored_files_and_wiring_stay_out(tree):
    write(tree / ".gitignore", "ignored/\n*.log\n")
    secret = [".env", "deploy/lab.pem", "id_rsa", ".ssh/config", "credentials.json", "sub/x.key", ".aws/a.py"]
    wired = [f for f in harness.WIRED_FILES if f != harness.RULES_FILE] + [harness.SETUP_RECORD, "CLAUDE.md.beacon-bak"]
    for rel in secret + wired + ["ignored/a.py", "x.log", "credentials.py"]:
        write(tree / rel, "sk\n")
    dst, left = snap(tree)
    assert names(dst) == [".gitignore", "credentials.py"]
    assert {p for p, why in left.items() if "secret" in why} == set(secret)
    git(tree, "add", "-f", *secret)                                  # tracked or not
    assert names(snap(tree)[0]) == [".gitignore", "credentials.py"]


def test_env_files_tracked_examples_go_in(tree):
    for rel in (".env.example", "deploy/x.env.example", ".ssh/a.example"):
        write(tree / rel, "KEY=\n")
    assert names(snap(tree)[0]) == []                                 # new: still a secret's name
    git(tree, "add", "-f", ".")
    assert names(snap(tree)[0]) == [".env.example", "deploy/x.env.example"]


def test_env_files_new_files_by_ending(tree):
    for rel in ("a.py", "b.json", "notes.txt", "tests/container/Dockerfile", "Dockerfile"):
        write(tree / rel, "x\n")
    dst, left = snap(tree, [".JSON"], ["tests/container/Dockerfile"])
    assert names(dst) == ["a.py", "b.json", "tests/container/Dockerfile"]
    assert set(left) == {"notes.txt", "Dockerfile"}


def test_env_files_deleted_ones_are_not_a_problem(tree):
    for rel in ("gone.py", "dir/gone.py"):
        write(tree / rel, "x\n")
    git(tree, "add", "-A")
    (tree / "gone.py").unlink()
    (tree / "dir/gone.py").unlink()
    (tree / "dir").rmdir()
    assert (names(snap(tree)[0]), snap(tree)[1]) == ([], {})


def test_env_files_a_fifo_as_gitignore_does_not_hold_the_command(tree, monkeypatch):
    """git opens it and waits for a writer."""
    write(tree / "a.py", "A = 1\n")
    os.mkfifo(str(tree / ".gitignore"))
    assert files.LIST_S <= 15
    monkeypatch.setattr(files, "LIST_S", 1)
    with pytest.raises(testenv.SetupError, match="did not end within 1 s") as e:
        testenv.snapshot(str(tree), str(tree.parent / "stage"), [])
    assert e.value.code == 125


def test_env_files_limits(tree):
    for n in range(3):
        write(tree / f"{n}.py", "x" * 100)
    assert len(names(snap(tree, max_files=3, max_bytes=300)[0])) == 3
    for limit in ({"max_files": 2}, {"max_bytes": 299}):
        with pytest.raises(files.TooBig):
            snap(tree, **limit)


def test_env_files_paths_that_leave_the_tree(tree):
    c = files.Copy(str(tree), str(tree.parent / "outside"))
    c.add(["../outside/a.py", "/etc/passwd", "a//b.py", ".git/config", "x/.GIT/config"])
    assert len(c.left) == 5
    assert files.read(str(tree), "../outside/a.py", 100) is None


def test_env_files_read_follows_no_link(tree):
    write(tree / "a.py", "x\n")
    os.symlink("a.py", str(tree / "l.py"))
    os.symlink(str(tree.parent / "outside"), str(tree / "d"))
    assert files.read(str(tree), "a.py", 2) == b"x\n"
    assert [files.read(str(tree), p, n) for p, n in (("a.py", 1), ("l.py", 9), ("d/a.py", 99), ("no", 9))] == [None] * 4


def test_env_files_no_program_of_the_trees_git_config_runs(tree):
    write(tree / "a.py", "x\n")
    git(tree, "add", "-A")
    write(tree.parent / "hook", f"#!/bin/sh\ntouch {tree.parent}/ran\n", 0o755)
    git(tree, "config", "core.fsmonitor", str(tree.parent / "hook"))
    snap(tree)
    assert not (tree.parent / "ran").exists()
    source = "".join((ROOT / "ccbridge" / f"testenv{n}.py").read_text() for n in ("", "_files", "_setup"))
    assert '["git"' not in source and '"git", "-C"' not in source, "every git call goes through GIT"


def test_env_files_names_cannot_fake_a_line(tree):
    assert files.shown("a\nccbridge test: ok") == "'a\\nccbridge test: ok'"
    assert files.shown("tệp.py") == "tệp.py"


@LINUX
def test_env_files_the_snapshot_is_a_repository_of_one_commit(tree):
    write(tree / ".gitignore", "*.log\n")
    write(tree / "kept.log", "tracked although ignored\n")
    write(tree / "sub/a.py", "x = 1\n")
    git(tree, "add", "-f", ".")
    write(tree / "sub/a.py", "x = 2\n")
    write(tree / "notes.txt", "x\n")
    old = os.umask(0o077)
    try:
        left = testenv.snapshot(str(tree), str(tree.parent / "stage"), [])
    finally:
        os.umask(old)
    stage = tree.parent / "stage"
    assert git(stage, "log", "--format=%s") == "snapshot" and git(stage, "status", "--porcelain") == ""
    assert git(stage, "ls-files").split() == [".gitignore", "kept.log", "sub/a.py"]
    assert (stage / "sub/a.py").read_text() == "x = 2\n" and [p for p, _ in left] == ["notes.txt"]
    modes = {p.stat().st_mode & 0o055 for p in stage.rglob("*") if p.is_dir()} | {stage.stat().st_mode & 0o055}
    assert modes == {0o055}, "another user in the container can read it"


@LINUX
def test_env_files_left_out_new_files_are_named_last(tmp_path):
    w = World(tmp_path)
    write(w.repo / "notes.txt", "x\n")
    write(w.repo / "data.json", "{}\n")                                # ENV's `new`
    lines = w.run().out.splitlines()
    assert ENV["new"] == [".json"] and lines[-2:] == [
        "ccbridge test: 1 file(s) of the tree were left out:", "  notes.txt (new and not a source file; git add takes it in)"]
    assert (w.stage() / "data.json").exists() and not (w.stage() / "notes.txt").exists()


def test_env_files_one_filter_for_run_linux_too():
    text = (ROOT / "tests" / "run_linux.sh").read_text()
    assert "ccbridge/testenv_files.py" in text and "SECRET" not in text and "ls-files" not in text


def test_env_files_the_worker_rules_block_stays_out(tree):
    """CLAUDE.md is the repository's own, beacon's block in it is a run's wiring, also through a link."""
    block = harness.BEGIN.decode() + "\nworker rules\n" + harness.END.decode() + "\n"
    write(tree / "CLAUDE.md", "# product\n")
    git(tree, "add", "-A")
    write(tree / "CLAUDE.md", "# product\n\n" + block)
    write(tree / "docs" / "CLAUDE.md", "# about\n\n" + block)               # not the file that beacon writes
    dst, left = snap(tree)
    assert (dst / "CLAUDE.md").read_text() == "# product\n" and left == {}
    assert block in (dst / "docs" / "CLAUDE.md").read_text()
    long = "x" * (1 << 20) + "\nthe end\n"                       # more than one read: nothing is lost
    write(tree / "CLAUDE.md", block + long)
    assert (snap(tree)[0] / "CLAUDE.md").read_text() == long
    os.rename(str(tree / "CLAUDE.md"), str(tree / "AGENTS.md"))
    write(tree / "AGENTS.md", "# product\n\n" + block)
    os.symlink("AGENTS.md", str(tree / "CLAUDE.md"))
    dst, _ = snap(tree)
    assert (dst / "AGENTS.md").read_text() == "# product\n" and os.readlink(str(dst / "CLAUDE.md")) == "AGENTS.md"


def test_env_files_a_claude_md_that_beacon_alone_made_stays_out(tree):
    write(tree / "a.py", "x = 1\n")
    write(tree / "CLAUDE.md", harness.BEGIN.decode() + "\nworker rules\n" + harness.END.decode() + "\n")
    dst, left = snap(tree)
    assert names(dst) == ["a.py"] and left == {}
