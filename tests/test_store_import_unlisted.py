# -*- coding: utf-8 -*-
"""`ccbridge store import`: files the design does not name. A worker's own files and the lab quarantine stay files; an unlisted folder at the top stops the
import, named once, until `--leave NAME` says that it holds no state."""
import argparse
import builtins
import os

import pytest

from ccbridge import cli_store_move, store, store_files, store_freeze, store_import
from store_home import T, put
from store_import_case import db, go, home, one, stops, tree    # noqa: F401 (fixtures)


def scratch(home):
    for i in range(30):
        put(home, f"trials/a/{i}.txt", "x")
    put(home, "old-notes/n.md", "x")


def untouched(home, was):
    now = tree(home)
    assert {k: v for k, v in now.items() if k in was and not k.startswith("config") and v[2] is not None} == \
        {k: v for k, v in was.items() if not k.startswith("config") and v[2] is not None}


def test_a_workers_own_file_in_a_task_stays_a_file(home, db):
    own = (f"tasks/{T}/notes.txt", f"tasks/{T}/out/deep/task.json")
    for p in own:
        put(home, p, "a worker's")
    was, dry = tree(home), go(dry=True)
    assert any(" of any other name" in x for x in dry)
    go()
    untouched(home, was)
    assert one(db, f"SELECT count(*) FROM imports WHERE path LIKE 'tasks/{T}/notes%' OR path LIKE '%/deep/%'") == (0,)
    copy = next(home.glob("before-store-*"))
    assert (copy / "tasks" / T / "task.json").exists() and not any((copy / p).exists() for p in own)


def test_the_lab_quarantine_is_never_opened(home, db, monkeypatch):
    put(home, "lab-quarantine/run/sample.bin", "untrusted")
    was, seen = tree(home), []

    def watch(module, name):
        real = getattr(module, name)

        def f(path, *a, **k):
            if "lab-quarantine" in str(path):
                seen.append((name, str(path)))
            return real(path, *a, **k)
        monkeypatch.setattr(module, name, f)
    watch(builtins, "open")
    watch(os, "open")
    watch(os, "scandir")
    watch(os, "listdir")
    go(dry=True)
    go()
    monkeypatch.undo()
    assert seen == []
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    untouched(home, was)
    copy = next(home.glob("before-store-*"))
    assert not (copy / "lab-quarantine").exists() and "quarantine" not in (copy / store_files.MANIFEST).read_text()


def test_an_unlisted_folder_is_named_once_with_its_count(home, db):
    scratch(home)
    put(home, "stray.txt", "x")
    put(home, "orch/stray.json", "x")
    for kw in ({}, {"dry": True}):
        text = stops("has no row|have no row", **kw)
        assert "33 files" in text and text.count("trials") == 1 and "trials/ (30 files)" in text and "old-notes/ (1 file)" in text
        assert "orch/stray.json" in text and "stray.txt" in text and text.index("trials/") < text.index("stray.txt") and "--leave NAME" in text
    assert store_freeze.marker() is None and not list(home.glob("before-store-*"))


def test_leave_keeps_a_folder_out_of_the_import(home, db):
    scratch(home)
    was = tree(home)
    text = stops("has no row", leave=["trials"])                # each folder is said by itself
    assert "old-notes/ (1 file)" in text and "trials" not in text
    leave = ["trials", "old-notes", "trials"]
    dry, real = go(dry=True, leave=leave), go(leave=leave)
    line = "left out by --leave, not looked into: old-notes, trials"
    assert line in dry and line in real
    untouched(home, was)
    assert one(db, "SELECT count(*) FROM imports WHERE path LIKE 'trials%' OR path LIKE 'old-notes%'") == (0,)
    assert not (next(home.glob("before-store-*")) / "trials").exists()
    assert "imported already" in go()[0]


def test_leave_does_not_look_into_the_folder(home, db, monkeypatch):
    scratch(home)
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: pytest.fail("looked into it") if "trials" in str(p) or "old-notes" in str(p) else real(p))
    go(dry=True, leave=["trials", "old-notes"])
    go(leave=["trials", "old-notes"])


@pytest.mark.parametrize("name, says", (("tasks", "section 1 names it"), ("store", "section 1 names it"), ("lab-quarantine", "section 1 names it"),
                                        ("before-store-2026-12-24", "section 1 names it"), ("trials/a", "without a `/`"), ("trials/", "without a `/`"),
                                        ("nothing-here", "no such folder"), ("..", "no such folder"), ("", "no such folder"), ("stray.txt", "no such folder"),
                                        ("link", "no such folder")))
def test_leave_refuses_a_folder_that_holds_state(home, db, name, says):
    scratch(home)
    put(home, "stray.txt", "x")
    (home / "link").symlink_to(home / "tasks")
    was = tree(home)
    for kw in ({}, {"dry": True}):
        assert "nothing was changed" in stops(says, leave=["trials", name], **kw)
    assert store_freeze.marker() is None and {k: v[2] for k, v in tree(home).items()} == {k: v[2] for k, v in was.items()}


class Killed(BaseException):
    pass


@pytest.mark.parametrize("step", ("copy", "commit", "saved"))
def test_leave_is_kept_for_the_second_run(home, db, monkeypatch, step):
    scratch(home)

    def die(at):
        if at == step:
            raise Killed
    with monkeypatch.context() as m:
        m.setattr(store_import, "_at", die)
        m.setattr(store_import, "_refused", lambda *a: None)    # a killed process clears nothing up
        with pytest.raises(Killed):
            go(leave=["trials", "old-notes"])
    assert store_freeze.marker()["leave"] == ["old-notes", "trials"]
    (home / "old-notes" / "n.md").unlink()                      # gone meanwhile: no reason to refuse
    (home / "old-notes").rmdir()
    go()
    assert store_freeze.marker() is None and store.enabled() and one(db, "SELECT count(*) FROM imports WHERE path LIKE 'trials%'") == (0,)


def test_leave_on_the_command_line(home, monkeypatch):
    p = argparse.ArgumentParser()
    cli_store_move.add_parsers(p.add_subparsers(dest="cmd"))
    got = []
    monkeypatch.setattr(store_import, "run", lambda *a, **k: got.append((a, k)) or 0)
    cli_store_move.cmd_import(p.parse_args(["import", "--dry-run", "--leave", "a", "--leave", "b"]))
    assert got == [((None, True, None), {"leave": ["a", "b"], "take": [], "keep": []})]
    with pytest.raises(store.StoreError, match="goes alone"):
        cli_store_move.cmd_import(p.parse_args(["import", "--abort", "--leave", "a"]))
