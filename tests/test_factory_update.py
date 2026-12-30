# -*- coding: utf-8 -*-
"""`ccbridge factory update` and `--back` in the core (docs/design/STORE.md 5.1, "Updates"), broken off at each step. The new versions are small
stand-ins: what they answer to the core's questions; the store's version is a number here."""
import json
import os
import signal

import pytest

from ccbridge import boardpeople, corehome, factory_core, factory_update as fu, mergeq_bare, store, store_door, store_factory
from test_factory_switch import git


class Ended(BaseException):
    """The core ended itself."""


class World:
    def __init__(self, top):
        self.schema, self.fail, self.dump_ok = 5, None, True    # the store's version; the program's word that fails
        self.knows, self.ran, self.commits, self.ended = {}, [], [], []
        self.top, self.home, self.src, self.n = top, top / "srv", top / "src", 0
        self.copy = self.home / "repos" / "ccbridge.git"

    def merge(self, newest):
        """A new commit of main, whose code knows the store up to version `newest`."""
        (self.src / "v").write_text(f"{len(self.commits)}")
        git("add", "v", cwd=self.src)
        git("commit", "-q", "-m", "v", cwd=self.src)
        c = git("rev-parse", "HEAD", cwd=self.src)
        self.commits.append(c)
        self.knows[c] = (5, newest)
        git("push", "-q", str(self.copy), "main", cwd=self.src)
        return c

    def python(self, commit, *argv, timeout=0):
        word = argv[-1] if len(argv[-1]) < 20 else "schema"
        self.ran.append((commit, word))
        if self.fail == word:
            raise fu.Failed(f"{word} broke")
        if word == "migrate":
            self.schema = self.knows[commit][1]
        return "{} {}".format(*self.knows[commit]) if word == "schema" else ""

    def pg_dump(self, path):
        if not self.dump_ok:
            raise store.StoreError("the dump: no space")
        open(path, "w").close()

    def end(self, code):
        self.ended.append(code)
        raise Ended()

    def order(self, op, who="anna"):
        """The order, the core's look, and its start again when it ended itself. -> the answer"""
        self.n += 1
        d = self.top / "in" / who
        d.mkdir(exist_ok=True, parents=True)
        (d / "update.json").write_text(json.dumps({"op": op, "n": str(self.n)}))
        try:
            fu.look()
        except Ended:
            store_door.shut(None)                           # a new process: nothing is shut until `settle` says so
            fu.settle()
        return fu.state().get("answer")


@pytest.fixture
def w(tmp_path, monkeypatch):
    w = World(tmp_path)
    for d in (w.home / "repos", w.home / "app", w.src, tmp_path / "in" / "anna"):
        d.mkdir(parents=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(w.home))
    git("init", "-q", "-b", "main", cwd=w.src)
    git("init", "-q", "--bare", "-b", "main", str(w.copy), cwd=w.src)
    first = w.merge(5)
    (w.home / "copies.json").write_text(json.dumps({"k": {"dir": "ccbridge.git", "branch": "main", "origin": "", "path": ""}}))
    fu._make(first, w.copy)
    fu._link(first)
    monkeypatch.setattr(fu, "_python", w.python)
    monkeypatch.setattr(fu.os, "kill", lambda pid, sig: w.end(sig if pid == os.getpid() else None))
    monkeypatch.setattr(store_factory, "version", lambda: w.schema)
    monkeypatch.setattr(store_factory, "wal_position", lambda: "0/16B3748")
    monkeypatch.setattr(factory_core, "dump_folder", lambda: w.home)
    monkeypatch.setattr(factory_core, "pg_dump", w.pg_dump)
    monkeypatch.setattr(mergeq_bare, "IN", str(tmp_path / "in"))
    monkeypatch.setattr(boardpeople, "accounts", lambda: {"ve": "anna", "bo": "bert"})
    monkeypatch.setattr(corehome, "uid_of", lambda n: os.getuid() if n == "anna" else -1)
    yield w
    store_door.shut(None)


def shut():
    return store_door._shut["why"]


def test_factory_update_without_a_migration(w):
    new = w.merge(5)
    a = w.order("update")
    assert a["ok"] and fu.running() == new and w.ended == [signal.SIGTERM] and fu.state()["step"] == "done"
    assert (new, "migrate") not in w.ran and not list(w.home.glob("*.dump")) and shut() is None
    a = w.order("update")
    assert a["ok"] and "nothing to do" in a["text"] and len(w.ended) == 1


def test_factory_update_the_new_version_can_be_run_by_everybody(w):
    new, old = w.merge(5), os.umask(0o077)                  # as `factory_core.serve`
    try:
        assert w.order("update")["ok"]
    finally:
        os.umask(old)
    d = fu._folder(new)
    assert (d / "v").exists() and [p for p in (d, *d.rglob("*")) if (p.stat().st_mode & 0o005) != (0o005 if p.is_dir() or os.access(p, os.X_OK) else 0o004)] == []
    assert fu.state()["to"] == new and (w.home / fu.FILE).stat().st_mode & 0o777 == 0o644


def test_factory_update_with_a_migration_dumps_first(w):
    new = w.merge(6)
    a = w.order("update")
    assert a["ok"] and w.schema == 6 and fu.running() == new and "dump before it" in a["text"]
    assert len(list(w.home.glob("before-update-v5-*.dump"))) == 1 and fu.state()["lsn"] == "0/16B3748"


@pytest.mark.parametrize("fail", ["ready", "dump", "migrate"])
def test_factory_update_a_failure_before_the_migration_changes_nothing(w, fail):
    old, new = w.commits[0], w.merge(6)
    w.fail, w.dump_ok = fail, fail != "dump"
    a = w.order("update")
    assert not a["ok"] and "nothing was changed" in a["text"]
    assert fu.running() == old and w.schema == 5 and shut() is None and w.ended == []
    w.fail, w.dump_ok = None, True
    assert w.order("update")["ok"] and fu.running() == new


def test_factory_update_a_failure_after_the_migration_keeps_the_door_shut(w):
    old, new = w.commits[0], w.merge(6)
    w.fail = "look"
    a = w.order("update")
    assert not a["ok"] and "door stays shut" in a["text"] and ".dump" in a["text"] and fu.running() == old and w.schema == 6
    assert "factory update" in shut()
    w.merge(7)                                              # something newer meanwhile: it goes on with the version it began with
    w.fail = None
    store_door.shut(None)
    fu.settle()                                             # the core was started again in between
    assert "factory update" in shut()
    assert w.order("update")["ok"] and fu.running() == new and w.schema == 6


@pytest.mark.parametrize("step, saved", [("try", False), ("dump", False), ("migrate", False), ("migrate", True), ("read", True)])
def test_factory_update_the_core_dies_in_the_middle(w, step, saved):
    new = w.merge(6)
    fu._put(step=step, to=new, was=w.commits[0], dump="d", lsn="l")
    fu._make(new, w.copy)
    w.schema = 6 if saved else 5
    fu.settle()
    assert (shut() is not None) is saved
    assert w.order("update")["ok"] and fu.running() == new and w.schema == 6


def test_factory_update_back(w):
    old = w.commits[0]
    w.merge(5)
    assert not w.order("back")["ok"]                        # nothing before this one
    w.order("update")
    assert w.order("back")["ok"] and fu.running() == old
    newer = w.merge(6)
    w.order("update")
    assert fu.running() == newer
    a = w.order("back")
    assert not a["ok"] and "nothing was moved" in a["text"] and "version 6" in a["text"] and "knows 5" in a["text"] and ".dump" in a["text"]
    assert fu.running() == newer and shut() is None


@pytest.mark.parametrize("fail", ["ready", "migrate"])
def test_factory_update_a_failed_one_leaves_the_way_back(w, fail):
    first, second = w.commits[0], w.merge(6)
    assert w.order("update")["ok"] and w.schema == 6
    dump = fu.state()["dump"]
    w.merge(7)
    w.fail = fail
    assert "nothing was changed" in w.order("update")["text"]
    assert (fu.state()["was"], fu.state()["dump"], fu.running()) == (first, dump, second)
    assert dump in w.order("back")["text"]                  # refused, and it names the dump that fits the version before
    w.knows[first] = (5, 6)
    assert w.order("back")["ok"] and fu.running() == first


def test_factory_update_the_core_dies_after_the_link_moved(w, monkeypatch):
    first, second = w.commits[0], w.merge(5)
    assert w.order("update")["ok"]
    third = w.merge(5)

    def dies():
        raise Ended()
    with monkeypatch.context() as c:
        c.setattr(fu, "_moved", dies)
        w.n += 1
        (w.top / "in" / "anna" / "update.json").write_text(json.dumps({"op": "update", "n": str(w.n)}))
        with pytest.raises(Ended):
            fu.look()
    assert fu.running() == third and fu.state()["was"] == first
    fu.settle()
    assert fu.state()["step"] == "done" and fu.state()["was"] == second and shut() is None
    assert w.order("back")["ok"] and fu.running() == second


def test_factory_update_back_names_the_dump_of_the_update_that_is_open(w):
    w.merge(6)
    assert w.order("update")["ok"]
    older = fu.state()["dump"]
    third = w.merge(7)
    w.fail = "look"
    said = w.order("update")["text"]
    newest = str(next(w.home.glob("before-update-v6-*.dump")))
    a = w.order("back")
    assert not a["ok"] and newest in said and newest in a["text"] and older not in a["text"] and "factory update" in shut()
    w.fail = None
    assert w.order("update")["ok"] and fu.running() == third


@pytest.mark.parametrize("moved", [True, False])
def test_factory_update_the_core_dies_in_the_way_back(w, monkeypatch, moved):
    first, second = w.commits[0], w.merge(5)
    assert w.order("update")["ok"]
    real = fu._link

    def dies(commit):
        if moved:
            real(commit)
        raise Ended()
    with monkeypatch.context() as c:
        c.setattr(fu, "_link", dies)
        w.order("back")                                     # with the core's start after it
    st = fu.state()
    if moved:
        assert (st["step"], st["to"], st["was"], fu.running()) == ("done", first, second, first)
        assert w.order("back")["ok"] and fu.running() == second
    else:
        assert (st["step"], st["was"], fu.running()) == ("failed", first, second) and "way back stopped, nothing was changed" in st["error"]
        assert w.order("back")["ok"] and fu.running() == first
    assert shut() is None


def test_factory_update_a_link_that_cannot_move_on_the_way_back(w, monkeypatch):
    first, second = w.commits[0], w.merge(5)
    assert w.order("update")["ok"]

    def full(commit):
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as c:
        c.setattr(fu, "_link", full)
        a = w.order("back")
    assert not a["ok"] and "nothing was changed" in a["text"] and fu.running() == second and fu.state()["step"] == "failed"
    assert w.order("back")["ok"] and fu.running() == first


def test_factory_update_only_the_first_person_and_each_order_once(w):
    w.merge(5)
    w.order("update", who="bert")
    assert fu.running() == w.commits[0] and w.ran == []
    mine = w.top / "in" / "anna" / "update.json"
    mine.symlink_to(w.top / "in" / "bert" / "update.json")
    fu.look()
    assert w.ran == []
    mine.unlink()
    w.order("update")
    n = len(w.ran)
    fu.look()
    assert n and len(w.ran) == n
