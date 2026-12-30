# -*- coding: utf-8 -*-
""""Pause this person" (`store_paused`; docs/design/STORE.md 3.2, "Per person, as built"): two people, one of them shut out and let in again."""
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

import person_case
from ccbridge import (boardforward, boardpeople, boardsock, brake_people, cli, config, graphserver, jobs, orch_base, orch_ident, store, store_door_client,
                      store_door_list, store_door_panes, store_door_switch, store_door_worker, store_paused, store_people, store_tasks, tasks, termsess)


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(store_paused, "KEEP", 0.1)
    store_paused._known.clear()
    with person_case.two(tmp_path / "ccb", tmp_path, monkeypatch) as t:
        orch_ident.forget()
        yield t
    orch_ident.forget()
    store_paused._known.clear()


put = store_door_switch.as_core(store_paused.put)


def mark(two):
    """Who is paused; on a store below version 6 the mark is in `doc`."""
    return {i: m or None for i, m in two.db.admin("SELECT id, state = 'paused' OR doc -> 'paused' IS NOT NULL FROM people")}


def shut(call):
    with pytest.raises(store.Paused, match="bo is paused by the administrator: nothing was changed"):
        call()


# --- who may --------------------------------------------------------------------------------------------------------------
def test_store_person_paused_the_command_sets_it_and_takes_it_back(two, capsys):
    assert cli.main(["person", "bo", "--pause"]) == 0
    assert "bo is paused" in capsys.readouterr().out and mark(two)["bo"] and mark(two)["ve"] is None
    assert put("bo", True) == "bo is paused already"
    assert two.db.admin("SELECT count(*) FROM events WHERE text LIKE '%was paused%'")[0][0] == 1
    assert cli.main(["person", "bo", "--continue"]) == 0
    assert mark(two)["bo"] is None and two.db.admin("SELECT doc::text FROM people WHERE id = 'bo'")[0][0] == "{}"


def test_store_person_paused_not_the_administrator_and_nobody_unknown(two):
    for pid, why in (("ve", "the only administrator"), ("eve", "nobody here is eve")):
        with pytest.raises(store.StoreError, match=why):
            put(pid, True)
    assert set(mark(two).values()) == {None}


def test_store_person_paused_never_through_the_door_or_by_that_person_or_a_worker(two, monkeypatch, capsys):
    with pytest.raises(store.StoreError, match="no SQL goes through the store's door"):
        store_paused.put("bo", True)
    assert not any("store_paused" in m for m in (*store_door_list.CALLS, *store_door_list.RUNNER))
    r = subprocess.run([sys.executable, "-c", "from ccbridge import cli, orch_base; orch_base.refuse_inside_worker = lambda: None; raise SystemExit(cli.main(['person', 'bo', '--continue']))"],
                       env=two.env("bo"), capture_output=True, text=True, timeout=60)          # their home has no password
    assert r.returncode != 0 and "Traceback" not in r.stderr, r.stderr
    monkeypatch.setattr(store_people, "me", lambda tx: "bo")
    with pytest.raises(store.StoreError, match="only the administrator"):
        put("bo", True)
    monkeypatch.undo()

    def worker():
        raise orch_base.OrchestratorError("refused: inside a worker")
    monkeypatch.setenv("CCBRIDGE_HOME", str(two.home))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", worker)
    with pytest.raises(orch_base.OrchestratorError, match="inside a worker"):
        put("bo", True)
    assert mark(two)["bo"] is None


def test_store_person_paused_the_doors_role_cannot_write_it(two):
    import psycopg2
    from ccbridge import store_door_rights
    for sql in ("UPDATE people SET doc = doc - 'paused' WHERE id = 'bo'", "UPDATE people SET state = 'left', slots = 0 WHERE id = 'bo'"):
        with store_door_switch.core_thread(), pytest.raises((store.StoreError, psycopg2.Error), match="permission|refused|denied"):
            with store_tasks.transaction() as tx:
                store_door_rights.enter(tx, "bo")
                tx.run(sql)


# --- what it does -----------------------------------------------------------------------------------------------------------
def test_store_person_paused_the_door_refuses_them_and_nobody_else(two):
    with two.as_bo():
        assert store_people.whose() == "bo"                 # an open line: it hears it too
        put("bo", True)
        shut(store_people.whose)
        store_door_client.drop()
        shut(store_people.whose)                            # and a new one
        shut(lambda: tasks.new_task("his", repo=str(two.tmp)))
    assert store_people.whose() == "ve" and tasks.new_task("mine", repo=str(two.tmp)).id
    put("bo", False)
    with two.as_bo():
        assert store_people.whose() == "bo" and tasks.new_task("his", repo=str(two.tmp)).id


def test_store_person_paused_no_job_of_theirs_is_claimed(two):
    with two.as_bo():
        j = jobs.new_job("his", "shell", cwd=str(two.tmp))
    k = jobs.new_job("mine", "shell", cwd=str(two.home))
    two.db.admin("UPDATE people SET seen = now()")
    two.db.admin("UPDATE jobs SET state = 'queued', claimed = NULL")

    def claim(job, who):
        with store_door_switch.core_thread(), store_tasks.transaction() as tx:
            return store_people.claim(tx, job.id, who)
    put("bo", True)
    assert claim(j, "bo") is False and claim(k, "ve") is True
    put("bo", False)
    assert claim(j, "bo") is True


def test_store_person_paused_a_running_job_ends_and_its_end_is_taken_in(two):
    """The real runner of a job of Bo's, at the door: paused while it runs."""
    go, cwd = two.tmp / "work" / "go", two.tmp / "work"
    cwd.mkdir()
    p = two.child("bo", "job", wait=False, command=f"while [ ! -e {go} ]; do sleep 0.05; done; echo done", cwd=str(cwd))        # its runner is detached: `go` ends it
    try:
        person_case.until(lambda: two.db.admin("SELECT 1 FROM jobs WHERE state = 'running' AND person = 'bo'"))
        put("bo", True)
        time.sleep(0.5)
        assert two.db.admin("SELECT state FROM jobs") == [("running",)]
        go.write_text("")
        person_case.until(lambda: two.db.admin("SELECT 1 FROM jobs WHERE state = 'done' AND ended IS NOT NULL"))
    finally:
        go.write_text("")
        p.kill()
        print(p.communicate(), two.db.admin("SELECT state, result::text FROM jobs"))
        for f in (two.bo_home / "jobs").rglob("*.log"):
            print(f.name, f.read_text()[-1500:])


def test_store_person_paused_their_merges_wait(two):
    assert not brake_people.held("bo")
    put("bo", True)
    assert brake_people.held("bo") and not brake_people.held("ve") and not brake_people.cut("bo")
    put("bo", False)
    assert not brake_people.held("bo")


def test_store_person_paused_one_who_is_paused_still_counts(two):
    """Else each would look at the other's work as with one person."""
    put("bo", True)
    orch_ident.forget()
    assert orch_ident.several() is True


# --- the board -------------------------------------------------------------------------------------------------------------
@pytest.fixture
def board(two, monkeypatch):
    """A board of the real handler on a socket pair; `ask(person, request)` -> (status, body)."""
    monkeypatch.setattr(graphserver.Handler, "log_message", lambda self, *a: None)
    handler = graphserver.make_handler(two.tmp)

    def ask(person, line, body=None):
        a, b = socket.socketpair()

        def serve():
            with store_door_switch.core_thread():
                handler(b, ("local", 0), None, person=person)
            b.close()
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        data = json.dumps(body).encode() if body is not None else b""
        a.sendall(f"{line} HTTP/1.0\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data)
        a.settimeout(20)
        got = b""
        while chunk := a.recv(65536):
            got += chunk
        a.close()
        t.join(20)
        head, _, rest = got.partition(b"\r\n\r\n")
        return int(head.split()[1]), rest
    return ask


def test_store_person_paused_the_board_refuses_them_with_a_sentence(two, board):
    assert board("bo", "GET /nothing")[0] == 404
    put("bo", True)
    time.sleep(0.15)
    for line in ("GET /", "GET /api/runs.json", "GET /api/term/panes?repo=x", "POST /api/term/start"):
        st, body = board("bo", line, {} if line.startswith("POST") else None)
        assert st == 403 and "bo is paused by the administrator" in json.loads(body)["error"], line
    assert board("ve", "GET /nothing")[0] == 404
    put("bo", False)
    time.sleep(0.15)
    assert board("bo", "GET /nothing")[0] == 404


def test_store_person_paused_a_board_that_begins_meanwhile_holds_to_it(two, monkeypatch):
    put("bo", True)
    store_paused._known.clear()                             # a new process
    assert boardpeople.paused("bo") and not boardpeople.paused("ve")
    store_paused._known.clear()

    def away(*a, **k):
        raise store.Down("away")
    with monkeypatch.context() as m:
        m.setattr(store, "reader", away)
        assert boardpeople.paused("bo")                     # also one whose store does not answer yet
        assert (boardsock.run_dir() / "paused.json").exists() and boardsock.run_dir().stat().st_mode & 0o77 == 0
    put("bo", False)
    store_paused._known.clear()
    with monkeypatch.context() as m:
        m.setattr(store, "reader", away)
        assert not boardpeople.paused("bo")


def test_store_person_paused_the_administrator_is_never_asked_about(two, monkeypatch):
    monkeypatch.setattr(store_paused, "now", lambda *a: pytest.fail("asked"))
    assert not boardpeople.paused("ve")


def test_store_person_paused_an_open_websocket_is_cut(two, monkeypatch):
    ours, theirs = socket.socketpair()
    up, far = socket.socketpair()
    h = type("H", (), {"command": "GET", "path": "/api/term/ws", "headers": {}, "connection": ours, "rfile": ours.makefile("rb"), "wfile": ours.makefile("wb", 0)})()
    t = threading.Thread(target=boardforward._splice, args=(h, up, "bo", True, False), daemon=True)
    t.start()
    far.settimeout(10), theirs.settimeout(10)
    assert far.recv(65536).startswith(b"GET /api/term/ws")
    far.sendall(b"one")
    assert theirs.recv(10) == b"one"
    put("bo", True)
    time.sleep(0.15)
    theirs.sendall(b"rm -rf")                               # what is typed now reaches no terminal
    assert far.recv(100) == b""
    t.join(10)
    assert not t.is_alive()
    for s in (ours, theirs, up, far):
        s.close()


def test_store_person_paused_the_administrators_control(two, monkeypatch):
    from ccbridge import webterm, webterm_control
    said = []
    monkeypatch.setattr(webterm, "send_json", lambda h, st, doc, *a, **k: said.append((st, doc)))

    def post(who, **doc):
        monkeypatch.setattr(webterm, "read_body", lambda h: dict(doc))
        with store_door_switch.core_thread():
            assert webterm_control.route(None, "POST", who)
        return said.pop()
    assert post("bo", action="person-continue", person="bo")[0] == 403
    st, doc = post("ve", action="person-pause", person="bo")
    assert (st, doc["people"]) == (200, [{"id": "bo", "name": "Bo", "paused": True}])
    assert post("ve", action="person-pause", person="ve")[0] == 400 and post("ve", action="person-pause")[0] == 400
    assert post("ve", action="pause", person="bo")[0] == 400 and post("ve", action="person-pause", person=["bo"])[0] == 400
    assert post("ve", action="person-continue", person="bo")[1]["people"][0]["paused"] is False
    assert mark(two)["bo"] is None


# --- their terminals ----------------------------------------------------------------------------------------------------------
def test_store_person_paused_their_terminals_end_and_may_start_again(two, monkeypatch):
    """The terminal server's own loop against the real door; a terminal here is a folder and what `termsess.stop` was told."""
    live, stopped = {}, []
    root = two.tmp / "term"
    for pane in (1, 0):                                     # Claude Code and a shell
        d = root / f"p{pane}"
        d.mkdir(parents=True)
        (d / "started.json").write_text(json.dumps({"key": "k", "pane": pane}))
        live[pane] = d
    monkeypatch.setattr(termsess, "term_dir", lambda: root)
    monkeypatch.setattr(termsess, "pane_path", lambda key, pane: root / f"p{pane}")
    monkeypatch.setattr(termsess, "read_state", lambda d: {"state": "running"})
    monkeypatch.setattr(termsess, "_lives", lambda host, d, **k: d in live.values())
    monkeypatch.setattr(termsess, "stop", lambda key, pane: (stopped.append(pane), live.pop(pane)))
    monkeypatch.setattr(store_door_panes, "EVERY", 0.05)
    monkeypatch.setattr(store_door_panes, "_here", lambda: [])
    monkeypatch.setattr(boardpeople, "terminal", lambda person: boardsock.path("term"))
    monkeypatch.setattr(store_door_worker, "apart", lambda pid: None)       # the suite may run below a session
    listening = boardsock.listen("term")
    done = None
    try:
        with two.as_bo():
            done = store_door_panes.start_loop()
            person_case.until(lambda: "bo" in store_door_panes._lines)
            assert stopped == [] and store_door_panes.shut_out() is None
            put("bo", True)
            person_case.until(lambda: sorted(stopped) == [0, 1])
            with pytest.raises(termsess.TermError, match="bo is paused"):
                termsess.start("k", str(two.tmp), 0)
            put("bo", False)
            person_case.until(lambda: store_door_panes.shut_out() is None)
            person_case.until(lambda: "bo" in store_door_panes._lines)
            assert sorted(stopped) == [0, 1]
    finally:
        if done:
            done.set()
        time.sleep(0.2)
        listening.close()
        store_door_panes._out["why"] = None
