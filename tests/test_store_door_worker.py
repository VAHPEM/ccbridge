# -*- coding: utf-8 -*-
"""The core's own look at who calls the store's door (`store_door_worker`; docs/design/STORE.md 3.2, "Is it a worker?"): by the pid the kernel names, whatever
the caller's environment says. Most tests put a table in the place of the processes: the suite itself may run below a job's runner."""
import os
import subprocess
import sys

import pytest

import door_case
from ccbridge import orch_base, proctree, store_door_client, store_door_worker, store_kv
from test_store_door import door                                                # noqa: F401 - a fixture

RUNNER = "/usr/bin/python3 -m ccbridge.cli _runner j1"
AGENT = "claude --permission-mode auto"
SHELL = "-bash"


@pytest.fixture
def tree(monkeypatch):
    """`tree(p<pid>=(ppid, pgid, session, start, command), ...)`: the processes there are."""
    there = {}

    def look(pid):
        if pid not in there:
            raise store_door_worker.Refused(f"process {pid} on the caller's line of parents cannot be looked up")
        return there[pid]
    monkeypatch.setattr(store_door_worker, "_process", look)
    monkeypatch.setattr(store_door_worker, "pane_hosts", lambda person, ask=False: {})

    def put(**rows):
        there.clear()
        there.update({int(k[1:]): v for k, v in rows.items()})
    return put


def refused(pid, match, person="ve"):
    with pytest.raises(store_door_worker.Refused, match=match):
        store_door_worker.check(pid, person)


def test_store_door_worker_ves_shell_passes(tree):
    tree(p50=(40, 50, 40, 9, "python3 ccbridge task list"), p40=(30, 40, 40, 8, SHELL), p30=(1, 30, 30, 7, "gnome-terminal"))
    store_door_worker.check(50, "ve")


@pytest.mark.parametrize("rows", [
    pytest.param(dict(p50=(40, 50, 40, 9, "ccbridge"), p40=(30, 40, 40, 8, "sh"), p30=(1, 30, 30, 7, RUNNER)), id="a parent"),
    pytest.param(dict(p50=(1, 50, 40, 9, "ccbridge"), p40=(30, 40, 40, 8, "sh"), p30=(1, 30, 30, 7, RUNNER)), id="the session of its child"),
    pytest.param(dict(p50=(1, 30, 50, 9, "ccbridge"), p30=(1, 30, 30, 7, RUNNER)), id="its group")])
def test_store_door_worker_below_a_runner_is_refused(tree, rows, monkeypatch):
    monkeypatch.setattr(orch_base, "_is_runner", lambda text: text == RUNNER)
    tree(**rows)
    refused(50, "runner")


def test_store_door_worker_below_a_req_background_run_is_refused(tree, monkeypatch):
    monkeypatch.setattr(orch_base, "_is_reqbg", lambda text: text == "wrapper")
    tree(p50=(40, 50, 40, 9, "ccbridge"), p40=(1, 40, 40, 8, "wrapper"))
    refused(50, "REQ background run")


def test_store_door_worker_below_an_agent_only_with_a_known_pane_host(tree, monkeypatch):
    tree(p50=(40, 50, 20, 9, "ccbridge"), p40=(20, 40, 20, 8, AGENT), p20=(1, 20, 20, 7, "python3 -m ccbridge.ptyhost /x"))
    refused(50, "none of your panes")
    monkeypatch.setattr(store_door_worker, "pane_hosts", lambda person, ask=False: {20: 7} if person == "ve" else {})
    store_door_worker.check(50, "ve")
    refused(50, "none of your panes", "bo")                     # Ve's pane is no pane of Bo's
    monkeypatch.setattr(store_door_worker, "pane_hosts", lambda person, ask=False: {20: 6})
    refused(50, "none of your panes")                           # the number is there, with another start: another process
    monkeypatch.setattr(store_door_worker, "pane_hosts", lambda person, ask=False: {20: 7} if ask else {})
    store_door_worker.check(50, "ve")                           # a pane that began just now: the core asks for the list before it refuses


@pytest.mark.parametrize("command, is_it", [("claude", True), ("/usr/bin/claude --resume x", True), ("vim claude.md", False), ("python3 ccbridge", False),
                                            ("node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js", True)])
def test_store_door_worker_what_an_agent_is(command, is_it):
    assert store_door_worker.is_claude(command) is is_it


def test_store_door_worker_what_cannot_be_looked_up_is_refused(tree, monkeypatch):
    tree(p50=(40, 50, 40, 9, "ccbridge"))                       # its parent is gone
    refused(50, "cannot be looked up")
    refused(51, "cannot be looked up")
    for nobody in (0, -1, None, 1):
        refused(nobody, "names no process")
    tree(p50=(50, 50, 50, 9, "ccbridge"))
    refused(50, "no end")
    tree(p50=(1, 50, 50, 9, "ccbridge"))
    real, n = store_door_worker._process, []

    def other(pid):                                             # the number went to another process while it was looked at
        n.append(pid)
        r = real(pid)
        return r if len(n) == 1 else (*r[:3], r[3] + 1, r[4])
    monkeypatch.setattr(store_door_worker, "_process", other)
    refused(50, "changed while")


def test_store_door_worker_the_numbers_are_the_kernels():
    p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, start_new_session=True)
    try:
        ppid, pgid, session, start, _line = store_door_worker._process(p.pid)
        assert (ppid, pgid, session) == (os.getpid(), p.pid, p.pid) and start > 0
        with open(f"{proctree.PROC}/{p.pid}/stat", encoding="utf-8") as fh:
            assert str(start) in fh.read().split()
    finally:
        p.communicate(b"\n")
    with pytest.raises(store_door_worker.Refused):
        store_door_worker._process(p.pid)


def test_store_door_worker_is_told_no_and_changes_nothing(store_db, tmp_path, monkeypatch):
    home = tmp_path / "store-home"
    (home / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)        # the caller's own look says nothing: the core's stands alone
    asked = []

    def no(pid, person):
        asked.append((pid, person))
        raise store_door_worker.Refused("it descends from a ccbridge job's runner, so it is a worker's")
    with door_case.opened(home, worker=True):
        monkeypatch.setattr(store_door_worker, "check", no)
        for call in (lambda: store_kv.change("ve/x", lambda d: {"n": 1}), lambda: store_kv.read("ve/x")):
            with pytest.raises(orch_base.OrchestratorError, match="not for the worker"):
                call()
            store_door_client.drop()
    assert asked[0] == (os.getpid(), "ve") and store_db.admin("SELECT count(*) FROM kv") == [(0,)]


def test_store_door_worker_the_callers_own_look_stays(door, monkeypatch):       # noqa: F811
    def no():
        raise orch_base.OrchestratorError("refused: CLAUDECODE is set")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", no)
    with pytest.raises(orch_base.OrchestratorError, match="CLAUDECODE"):
        store_kv.change("ve/x", lambda d: {"n": 1})
    assert door.admin("SELECT count(*) FROM kv") == [(0,)]
