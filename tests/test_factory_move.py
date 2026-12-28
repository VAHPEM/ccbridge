# -*- coding: utf-8 -*-
"""`ccbridge factory move`, its way back and `join`, and the core's `fill`/`accept` (docs/design/STORE.md 5.1): broken off at each step, the same command
again goes through, and `move --back` leaves the home as it was. The board's service of this machine is never asked: its functions are replaced."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from ccbridge import (autostart_linux, boardserver, boardsock, cli_store, corehome, factory_core, factory_move, repoid, store, store_door_switch,
                      store_factory, store_freeze, store_people, store_quiet)
from test_factory_switch import git

ME = os.getuid()


@pytest.fixture
def first(store_db, tmp_path, monkeypatch):
    """The first person's home before the switch: a store of its own, ccbridge's checkout and one repository with a queue."""
    main, other = tmp_path / "ccbridge", tmp_path / "proj"
    for d in (main, other):
        d.mkdir()
        git("init", "-q", "-b", "main", cwd=d)
        (d / "a.txt").write_text("a\n")
        git("add", "-A", cwd=d)
        git("commit", "-q", "-m", "one", cwd=d)
        (d / ".env").write_text("SECRET=1\n")                                # never in a pack
    git("remote", "add", "origin", "git@example.invalid:x/proj.git", cwd=other)
    frozen, pg, stack = tmp_path / "frozen", tmp_path / "pg-18.7", tmp_path / "stack"
    (frozen / "beacon").mkdir(parents=True)
    (frozen / "beacon" / "x.py").write_text("x = 1\n")
    (pg / "bin").mkdir(parents=True)
    (pg / "bin" / "psql").write_text("p")
    (stack / "data").mkdir(parents=True)
    home = tmp_path / "store-home"
    (home / "config.json").write_text(json.dumps({"store": "on", "door": "on", "merge_queue": {"proj": True}, "merge_suite": {"proj": "true"},
                                                  "beacon_home": str(frozen), "box_tools": [os.path.expanduser("~/tools"), "/opt/tools"], "plugins": {}}))
    monkeypatch.setattr(factory_move, "siblings_main", lambda: Path(main))
    monkeypatch.setattr(factory_move, "_servers_folder", lambda: stack)
    monkeypatch.setattr(factory_move, "_plugins", lambda: [])
    monkeypatch.setattr(cli_store, "programs_dir", lambda: str(pg))
    monkeypatch.setattr(autostart_linux, "under_service", lambda: False)
    monkeypatch.setattr(autostart_linux, "unit_path", lambda: tmp_path / "no.service")
    monkeypatch.setattr(autostart_linux, "uninstall", lambda: pytest.fail("the service of this machine"))
    monkeypatch.setattr(store_quiet, "running", lambda: [])                  # it looks at every process of this machine
    with store_door_switch.core_thread():
        repoid.meet(str(other))
        repoid.meet(str(main))
        yield type("First", (), {"home": home, "stack": stack, "other": other, "main": main, "tmp": tmp_path})


def quiet(*_a):
    pass


def test_factory_move_names_a_queue_whose_clone_it_does_not_know(first):
    repos = factory_move.repositories({"merge_queue": {"proj": True}})
    assert factory_move.left_out({"merge_queue": {"proj": True, "never-used": True, "off": False}}, repos) == ["never-used"]
    assert factory_move.left_out({}, repos) == []


def left(first):
    return {n: (first.home / n).exists() for n in ("factory-move", ".factory-move.new")}


def test_factory_move_packs_what_the_core_needs_and_nothing_else(first):
    assert factory_move.move(say=quiet) == 0
    p = first.home / "factory-move"
    assert p.stat().st_mode & 0o777 == 0o700
    subprocess.run(["sha256sum", "--check", "--quiet", "--strict", "MANIFEST.sha256"], cwd=p, check=True)
    names = {str(x.relative_to(p)) for x in p.rglob("*") if x.is_file()}
    assert not [n for n in names if ".env" in n]
    assert {"commit", "ccbridge.bundle", "repos/ccbridge.git.bundle", "repos/proj.git.bundle", "store/factory.pass", "app/beacon/beacon/x.py"} <= names
    cfg = json.loads((p / "config.json").read_text())
    assert cfg["core"] == "factory" and cfg["box_tools"] == ["/opt/tools"] and cfg["store"] == "on"
    table = json.loads((p / "repos.json").read_text())
    assert table[repoid.key(str(first.other))]["origin"] == "git@example.invalid:x/proj.git"
    assert store_freeze.marker()["stage"] == "packed"
    said = boardserver.ensure_server({})
    assert "factory move" in said and "not started" in said


@pytest.mark.parametrize("step", ["board", "pack", "repos", "files", "manifest", "packed"])
@pytest.mark.parametrize("way", ["again", "back"])
def test_factory_move_broken_off_at_each_step(first, monkeypatch, step, way):
    before = (first.home / "config.json").read_bytes()

    def off(at):
        if at == step:
            raise OSError("the disk is full")
    with monkeypatch.context() as m:
        m.setattr(factory_move, "_at", off)
        with pytest.raises(store.StoreError) as e:
            factory_move.move(say=quiet)
    assert "broken off at the step" in str(e.value) and "--back" in str(e.value) and "repeat" in str(e.value)
    assert store_freeze.marker()["why"] == factory_move.WHY and (first.home / "config.json").read_bytes() == before
    if way == "again":
        assert factory_move.move(say=quiet) == 0 and left(first) == {"factory-move": True, ".factory-move.new": False}
    else:
        assert factory_move.back(say=quiet) == 0
        assert store_freeze.marker() is None and (first.home / "config.json").read_bytes() == before
        assert left(first) == {"factory-move": False, ".factory-move.new": False}
        assert factory_move.no_board() is None


def test_factory_move_with_work_under_way_changes_nothing(first, monkeypatch):
    monkeypatch.setattr(store_quiet, "running", lambda: ["job j1"])
    with pytest.raises(store.StoreError, match="nothing was changed; still at work: job j1"):
        factory_move.move(say=quiet)
    assert store_freeze.marker() is None and not left(first)["factory-move"]


def test_factory_move_and_back_refuse_when_the_core_has_the_server(first, monkeypatch):
    assert factory_move.move(say=quiet) == 0
    monkeypatch.setattr(factory_move, "_ours", lambda p: False)
    with pytest.raises(store.StoreError, match="switch.sh --back"):
        factory_move.back(say=quiet)
    assert store_freeze.marker() is not None
    with pytest.raises(store.StoreError, match="nothing was changed"):
        factory_move.move(say=quiet)


@pytest.mark.parametrize("off", [False, True])
def test_factory_move_join_ends_the_freeze(first, monkeypatch, off):
    factory_move.move(say=quiet)
    monkeypatch.setattr(corehome, "RUN", str(first.tmp / "no-core"))
    with pytest.raises(store.StoreError, match="not up yet"):
        factory_move.join(say=quiet)                                        # no core: frozen as before
    assert store_freeze.marker() is not None and not corehome.account()
    monkeypatch.setattr(factory_move, "_core_there", lambda: None)
    if off:                                                                 # killed between the settings and the end of the freeze
        with monkeypatch.context() as m, pytest.raises(OSError):
            m.setattr(factory_move, "_at", lambda s: (_ for _ in ()).throw(OSError("killed")))
            factory_move.join(say=quiet)
    assert factory_move.join(say=quiet) == 0
    assert store_freeze.marker() is None and corehome.account() == "factory" and not left(first)["factory-move"]
    assert factory_move.join(say=quiet) == 0
    assert "the board runs in the account factory" in boardserver.ensure_server({})


def test_factory_move_join_of_a_further_person(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(factory_move, "_core_there", lambda: None)
    monkeypatch.setattr(factory_move, "HOME", str(tmp_path / "srv"))
    (tmp_path / "srv" / "repos").mkdir(parents=True)
    (tmp_path / "srv" / "repos" / "settings.json").write_text(json.dumps({"merge_queue": {"proj": True}, "person": "ve"}))
    assert factory_move.join(say=quiet) == 0
    d = json.loads((tmp_path / "ccb" / "config.json").read_text())
    assert d["core"] == "factory" and d["merge_queue"] == {"proj": True} and "person" not in d and (tmp_path / "ccb").stat().st_mode & 0o777 == 0o700
    (tmp_path / "ccb" / "config.json").write_text("{}")                     # one that somebody made by hand is not taken over
    with pytest.raises(store.StoreError, match="nothing was changed"):
        factory_move.join(say=quiet)


def test_factory_move_the_core_fills_itself_from_the_pack(first, monkeypatch):
    """`fill` twice, a broken one in between, then `accept`: the pack with the passwords is gone at the end."""
    c = json.loads((first.home / "config.json").read_text())
    (first.home / "config.json").write_text(json.dumps(dict(c, merge_queue=dict(c["merge_queue"], diary=True), merge_suite=dict(c["merge_suite"], diary="true"))))
    factory_move.move(say=quiet)
    core = first.tmp / "core"
    core.mkdir()
    (first.home / "factory-move").rename(core / "incoming")
    monkeypatch.setenv("CCBRIDGE_HOME", str(core))
    monkeypatch.setattr(factory_core, "_venv", lambda d: d.mkdir())
    monkeypatch.setattr(cli_store, "install_client", lambda d: False)
    monkeypatch.setattr(cli_store, "programs_dir", lambda: str(core / "cache" / "pg-18.7"))
    with monkeypatch.context() as m, pytest.raises(store.StoreError):
        m.setattr(factory_core, "deploy_key", lambda n: (_ for _ in ()).throw(store.StoreError("no ssh-keygen")))
        factory_core.fill(str(core / "incoming"), quiet)
    said = []
    assert factory_core.fill(str(core / "incoming"), said.append) == 0
    assert (core / "keys" / "proj").stat().st_mode & 0o777 == 0o600 and any("ssh-ed25519" in s for s in said)
    assert git("rev-parse", "refs/heads/main", cwd=core / "repos" / "proj.git") == git("rev-parse", "main", cwd=first.other)
    index = (core / "repos" / "index.json").read_text()
    assert json.loads((core / "repos" / "settings.json").read_text()) == {"merge_queue": {"proj": True}, "merge_suite": {"proj": "true"}}
    assert "example.invalid" not in index and str(first.tmp) not in index
    keys = {p.name: p.read_bytes() for p in (core / "keys").iterdir()}
    assert factory_core.fill(str(core / "incoming"), quiet) == 0 and keys == {p.name: p.read_bytes() for p in (core / "keys").iterdir()}
    assert factory_core.accept(str(core / "incoming"), quiet) == 0 and not (core / "incoming").exists()
    assert (core / "store" / "factory.pass").stat().st_mode & 0o777 == 0o600
    assert json.loads((core / "store" / "server.json").read_text())["home"] == str(core)
    assert factory_core.accept(str(core / "incoming"), quiet) == 0          # again: nothing to do


def test_factory_move_a_board_of_another_account_is_not_stopped(first, monkeypatch):
    class S:
        def close(self):
            pass
    monkeypatch.setattr(boardsock, "_open", lambda *a: S())
    monkeypatch.setattr(boardsock, "peer", lambda s: (1, ME + 1, 0))
    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("a process was stopped"))
    with pytest.raises(store.StoreError, match="not this account's"):
        factory_move.move(say=quiet)


def test_factory_move_a_private_repository_stays_with_its_owner(first):
    """Every account can read the core's copies, their list and the settings for a further person: a private one is in none of them."""
    rid = repoid.key(str(first.other))
    with store.writer("ve").transaction() as tx:
        store_people.private_repo(tx, str(first.other), "ve")
    with store.reader() as r:
        assert not store_factory.may_hand(r, rid) and store_factory.may_hand(r, repoid.key(str(first.main)))
    with pytest.raises(store.StoreError, match="private to one person"):
        factory_move.repositories({}, [str(first.other)])
    said = []
    assert factory_move.move(say=said.append) == 0 and "left out: proj" in said[0] and "private" in said[0]
    p = first.home / "factory-move"
    assert "proj" not in (p / "repos.json").read_text() and not list((p / "repos").glob("proj*"))
