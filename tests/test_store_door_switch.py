# -*- coding: utf-8 -*-
"""Config `door` (docs/design/STORE.md 3.2). On: a command, a pane and a round open no connection to the database, load no client of it and read no
password file; a real process of each says so. Off: no socket, no thread, the direct way. Without `store=on` it is refused."""
import json
import os
import pathlib
import subprocess
import sys
import threading

import pytest

import door_case
from ccbridge import boardsock, config, orch_base, store, store_door, store_door_client, store_door_switch, store_kv, tasks
from test_store_door import door                                                # noqa: F401 - a fixture

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Runs each command of the list in this one process and notes what it opens.
CHILD = r"""
import json, os, sys, socket
seen = []
def look(event, args):
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        p = os.fsdecode(args[0])
        if p.endswith(".pass") or p.endswith("/server.json"):
            seen.append("file " + os.path.basename(p))
    elif event == "socket.connect" and "PGSQL" in str(args[1]):
        seen.append("connect")
    elif event == "import" and args[0] == "psycopg2":
        seen.append("client")
sys.addaudithook(look)
import signal
from ccbridge import box, cli, logs, orch_base, orch_ident
def enough(*a): raise SystemExit(0)
signal.signal(signal.SIGALRM, enough)
orch_ident.worker_above = lambda *a, **k: False             # a worker may run this suite: not the subject here
logs.identity = lambda snapshot=None: ("app:chat", None)
orch_base.OUTSIDE = frozenset(json.loads(sys.argv[2])) | {os.getppid(), os.getpid()}      # as `conftest`: what runs this suite is not looked past
box.on = lambda cfg=None: False
out = []
for argv in json.loads(sys.argv[1]):
    if "watch" in argv: signal.alarm(6)                     # some of its rounds
    try:
        code = cli.main(argv) or 0
    except SystemExit as e:
        if isinstance(e.code, str): print(e.code, file=sys.stderr)
        code = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
    out.append([argv, code])
print("\nEND " + json.dumps({"codes": out, "seen": sorted(set(seen))}))
"""


def commands(*argvs, extra=None):
    """-> (what the process says of itself, its output)"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "BEACON"))}
    client = str(pathlib.Path(store.client().__file__).parent.parent)       # as this process: one that goes the direct way finds it too
    env.update(PYTHONPATH=os.pathsep.join([str(ROOT), client]), **(extra or {}))
    p = subprocess.run([sys.executable, "-c", CHILD, json.dumps([list(a) for a in argvs]), json.dumps(sorted(orch_base.OUTSIDE))], env=env, start_new_session=True, cwd=str(config.home()), stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=120)
    assert "\nEND " in p.stdout, p.stdout + p.stderr
    said = json.loads(p.stdout.rpartition("\nEND ")[2])
    return said, p.stdout + p.stderr


def of(task, repo):
    me = ("--as", "app:chat")
    return [("task", "list"), ("task", "show", task), (*me, "task", "note", task, "a note"), (*me, "log", "--kind", "milestone", "a stage is done", "--repo", repo),
            (*me, "task", "ask-ve", task, "which one?"), ("plan", "orphans"),
            (*me, "orch", "msg", "all", "hello"), (*me, "orch", "inbox"), (*me, "orch", "status", "at work", "--repo", repo), ("orch", "list"), ("names", "show", task),
            ("list",), ("usage",), ("repo", "list"), ("merge", "status"), ("req", "list"), ("resources",), ("questions",), ("problems",),
            (*me, "board"), (*me, "tick", "--no-window"), (*me, "watch", "--once", "--no-window", "--interval", "1"), ("overview", "--json")]


def test_store_door_switch_no_command_goes_to_the_database(door, tmp_path):      # noqa: F811
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    t = tasks.new_task("One", repo=str(tmp_path))
    said, text = commands(*of(t.id, str(tmp_path)))
    assert said["seen"] == [], text[-3000:]
    assert "goes round" not in text and "no function of the door" not in text, text[-3000:]
    bad = [a for a, code in said["codes"] if code]
    assert not bad, f"{bad}\n{text[:6000]}"
    assert "a note" in t.read("progress.md")


def test_store_door_switch_off_is_the_direct_way(store_db, tmp_path, monkeypatch):
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    (config.home() / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    before = {th.name for th in threading.enumerate()}
    assert store_door.start() is None
    assert not boardsock.path(store_door.NAME).exists() and not boardsock.path(store_door.NAME).with_suffix(".lock").exists()
    assert not {th.name for th in threading.enumerate()} - before
    monkeypatch.setattr(store_door_client, "_connect", lambda wait: pytest.fail("a line to the door"))
    store_kv.change("ve/x", lambda d: {"n": 1})
    assert store_kv.read("ve/x") == {"n": 1}
    said, text = commands(("task", "list"))
    assert {"client", "connect"} <= set(said["seen"]) and any(s.endswith(".pass") for s in said["seen"]), text      # the hook sees it


def test_store_door_switch_off_loads_no_part_of_the_core(tmp_path):
    code = "import sys; from ccbridge import cli, tasks; print([m for m in sys.modules if m in ('ccbridge.store_door', 'psycopg2')])"
    env = dict(os.environ, CCBRIDGE_HOME=str(tmp_path), PYTHONPATH=str(ROOT))
    assert subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60).stdout.strip() == "[]"


@pytest.mark.parametrize("cfg, why", [({"door": "on"}, "door=on needs store=on"), ({"door": "on", "store": "off"}, "door=on needs store=on"),
                                      ({"door": "yes", "store": "on"}, "door must be on or off")])
def test_store_door_switch_is_refused_without_the_store(tmp_path, monkeypatch, cfg, why):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(SystemExit, match=why):
        config.load()


def test_store_door_switch_is_off_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    assert config.load()["door"] == "off" and not store_door_switch.away()


def test_store_door_switch_no_way_round_and_the_cores_own_keep_theirs(door):     # noqa: F811
    for call in (lambda: store.password("factory"), lambda: store.open_connection("factory_read")):
        with pytest.raises(store.StoreError, match="only through the core"):
            call()
    with store_door_switch.core_thread():
        assert store.password("factory")
    assert store_door_switch.as_core(lambda: bool(store.password("factory")))()
    assert store_door_switch.away()                                             # and only as long as it runs


def test_store_door_switch_without_a_board_a_command_ends_with_one(store_db):
    (config.home() / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    door_case.set_door(config.home(), "on")
    said, text = commands(("task", "list"), ("task", "note", "t1", "x"))
    assert [c for _a, c in said["codes"]] == [1, 1] and "the core is down" in text and "ccbridge serve" in text, text
    assert "Traceback" not in text and said["seen"] == []


@pytest.mark.parametrize("on", [True, False])
def test_store_door_switch_the_board_server_holds_the_socket(store_db, monkeypatch, on):
    """`serve`: with the switch on the door is open before panes and rounds start, and the board itself goes the direct way."""
    from ccbridge import graphserver, pause_step, recover, store_live, term_start
    (config.home() / "config.json").write_text(json.dumps({"store": "on", "door": "on" if on else "off"}), encoding="utf-8")
    seen, doors, real = [], [], store_door.start
    monkeypatch.setattr(store_door, "start", lambda: doors.append(real()))
    monkeypatch.setattr(store_live, "start", lambda: None)
    monkeypatch.setattr(term_start, "watch", lambda *a, **k: seen.append((boardsock.path(store_door.NAME).exists(), store_door_switch.away())))
    monkeypatch.setattr(pause_step, "start_loop", lambda: None)
    monkeypatch.setattr(recover, "spawn_boot", lambda: None)
    monkeypatch.setattr(graphserver, "run", lambda handler, loops: loops())
    try:
        graphserver.serve(str(config.home()))
        assert seen == [(on, False)] and [d is not None for d in doors] == [on]
        assert store_door_switch.away() is on
    finally:
        for d in filter(None, doors):
            d.close()
