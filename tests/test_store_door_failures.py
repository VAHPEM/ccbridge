# -*- coding: utf-8 -*-
"""When the door fails (docs/design/STORE.md 3.1 and 3.2): no board, one of another version, a line cut in the middle, a call that hangs, garbage.
Each gives a plain sentence, and no change is saved twice or by half."""
import json
import socket
import struct
import threading
import time

import pytest

import door_case
from ccbridge import boardsock, store, store_door, store_door_client, store_door_switch, store_freeze, store_kv, store_tasks, tasks
from test_store_door import door                                                # noqa: F401 - a fixture

HELLO = {"door": store_door_client.PROTOCOL, "schema": store.LATEST}


def raw():
    return boardsock._open(2.0, store_door.NAME)


def framed(message):
    b = json.dumps(message).encode()
    return struct.pack(">I", len(b)) + b


def answer(s):
    """The next message on a raw line; None: it was closed."""
    s.settimeout(20)
    with s.makefile("rb") as fh:
        head = fh.read(4)
        return json.loads(fh.read(struct.unpack(">I", head)[0])) if len(head) == 4 else None


def in_core(key):
    with store_door_switch.core_thread():
        return store_kv.read(key)


def bump(d):
    return {"n": (d or {}).get("n", 0) + 1}


# --- nobody there, another version ------------------------------------------------------------------------------------------
def test_store_door_failures_no_board(store_db, monkeypatch):
    home = store_db.home if hasattr(store_db, "home") else None
    from ccbridge import config, orch_base
    home = home or config.home()
    (config.home() / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    door_case.set_door(home, "on")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(store_door_client, "WAIT", 0.3)
    store_door_client.drop()
    for call in (lambda: store_kv.read("ve/x"), lambda: store_kv.change("ve/x", bump)):
        with pytest.raises(store.Down, match="the core is down.*Start it: `ccbridge serve`"):
            call()


@pytest.mark.parametrize("wrong", [{"door": 99}, {"schema": 1}, {"door": None}])
def test_store_door_failures_another_version(door, wrong):          # noqa: F811
    with raw() as s:
        s.sendall(framed(dict(HELLO, **wrong)))
        assert answer(s)["error"]["text"] == store_door_client.OTHER
        assert answer(s) is None


def test_store_door_failures_the_client_says_the_version_sentence(door, monkeypatch):       # noqa: F811
    real = store_door_client.send
    monkeypatch.setattr(store_door_client, "send", lambda sock, m, *a: real(sock, dict(m, door=99) if "door" in m else m, *a))
    store_door_client.drop()
    with pytest.raises(store.StoreError, match="another version.*nothing was changed.*ccbridge serve"):
        store_kv.change("ve/x", bump)


# --- a cut line --------------------------------------------------------------------------------------------------------------
def cut_at(monkeypatch, which, cut):
    """The core's line breaks at its message `which(m)`, once: `cut(sock)`."""
    real, done = store_door.send, []

    def send(sock, message, *a, **kw):
        if not done and which(message):
            done.append(1)
            cut(sock)
        return real(sock, message, *a)
    monkeypatch.setattr(store_door, "send", send)
    return done


def shut(sock):
    sock.shutdown(socket.SHUT_RDWR)


def test_store_door_failures_a_lost_answer_after_the_commit_is_not_sent_again(door, monkeypatch):        # noqa: F811
    store_kv.change("ve/n", bump)
    done, ran = cut_at(monkeypatch, lambda m: m == {"done": 1}, shut), []

    def once(d):
        ran.append(1)
        return bump(d)
    assert store_kv.change("ve/n", once) == {"n": 2}        # settled by the transaction's id: it is saved
    assert done and ran == [1] and in_core("ve/n") == {"n": 2}


def test_store_door_failures_a_line_cut_before_the_commit_changes_nothing(door, monkeypatch):            # noqa: F811
    store_kv.change("ve/n", bump)
    real = store_door_client.send

    def send(sock, message, *a, **kw):
        if message == {"commit": 1}:
            shut(sock)
        return real(sock, message, *a)
    monkeypatch.setattr(store_door_client, "send", send)
    with pytest.raises(store.Down, match="before it saved: nothing was changed") as e:
        store_kv.change("ve/n", bump)
    assert not getattr(e.value, "unsure", False) and in_core("ve/n") == {"n": 1}
    monkeypatch.setattr(store_door_client, "send", real)
    assert store_kv.change("ve/n", bump) == {"n": 2}


def test_store_door_failures_no_core_left_to_ask_says_that_it_is_not_known(door, monkeypatch):           # noqa: F811
    monkeypatch.setattr(store_door_client, "WAIT", 0.3)
    monkeypatch.setattr(store_door_client, "ANSWER", 5.0)
    cut_at(monkeypatch, lambda m: m == {"done": 1}, shut)
    monkeypatch.setattr(store_door_client, "saved", lambda xid: (_ for _ in ()).throw(store.Down("the core is down")))
    with pytest.raises(store.Down, match="look whether the change is there before you repeat it") as e:
        store_kv.change("ve/n", bump)
    assert e.value.unsure and in_core("ve/n") == {"n": 1}


def test_store_door_failures_a_block_whose_line_is_cut_is_undone_whole(door, tmp_path):                  # noqa: F811
    t = tasks.new_task("One", repo=str(tmp_path))
    with pytest.raises(store.Down, match="nothing was changed"), tasks.together([t]):
        t.update(a=1)
        shut(store_door_client._here.sock)
        store_kv.change("ve/x", bump)
    assert "a" not in t.data and in_core("ve/x") is None
    with pytest.raises(store.Down, match="nothing was changed"), tasks.together([t]):       # and no call after the cut
        t.update(a=1)
        shut(store_door_client._here.sock)
        try:
            store_kv.change("ve/x", bump)
        except store.Down:
            pass
    assert "a" not in t.data and in_core("ve/x") is None
    t.update(a=2)
    assert t.data["a"] == 2


def test_store_door_failures_a_read_is_asked_again_when_the_core_was_restarted(door):       # noqa: F811
    store_kv.change("ve/n", bump)
    shut(store_door_client._here.sock)
    assert store_kv.read("ve/n") == {"n": 1}


# --- a call that hangs ---------------------------------------------------------------------------------------------------------
def test_store_door_failures_a_core_that_does_not_answer(door, monkeypatch):                # noqa: F811
    monkeypatch.setattr(store_door_client, "ANSWER", 0.5)
    real = store_door._Line.one
    store_kv.read("ve/n")
    monkeypatch.setattr(store_door._Line, "one", lambda self, m: (time.sleep(1.5), real(self, m))[1])
    t0 = time.monotonic()
    with pytest.raises(store.Down, match="no answer in time, nothing was changed"):
        store_kv.change("ve/n", bump)
    assert time.monotonic() - t0 < 1.4
    time.sleep(1.5)
    assert in_core("ve/n") is None                          # what the core did afterwards was never told to be saved


def test_store_door_failures_a_caller_that_hangs_in_a_block_loses_it(door, monkeypatch, tmp_path):       # noqa: F811
    monkeypatch.setattr(store_door, "IDLE", 0.4)
    t = tasks.new_task("One", repo=str(tmp_path))
    with pytest.raises(store.Down, match="nothing was changed"), tasks.together([t]):
        t.update(a=1)
        time.sleep(1.0)
    with store_door_switch.core_thread():                   # its row is free again, and has not changed
        t.update(b=1)
    assert "a" not in t.data and t.data["b"] == 1


# --- garbage ---------------------------------------------------------------------------------------------------------------------
def test_store_door_failures_garbage_costs_the_others_nothing(door, monkeypatch):           # noqa: F811
    monkeypatch.setattr(store_door, "HELLO", 1.0)
    monkeypatch.setattr(store_door.store_door_wire, "PART", 1.0)
    lines, others = [], set(threading.enumerate())
    try:
        for said in (b"", b"\0", b"GET / HTTP/1.1\r\n\r\n", b"\xff" * 4096, struct.pack(">I", 1 << 31), struct.pack(">I", 100) + b"half",
                     struct.pack(">I", 3) + b"{{{", framed([1, 2]), framed({}), framed("x" * 3000), struct.pack(">I", 4000) + b"[" * 4000):
            s = raw()
            lines.append(s)
            s.sendall(said)
        for said in ({"call": "store_kv.read"}, {"call": "store_kv.read", "args": 3}, {"call": "store_kv.read", "args": [{"~task": "../x"}]}, {},
                     {"call": ["a"]}, {"begin": "store_kv.read"}, {"call": "store_tasks.transaction"}, {"saved": "1; DROP TABLE kv"},
                     {"call": "store_kv.change", "args": ["ve/g", {"~f": 0}], "told": [{"fn": 0}]},
                     {"call": "store_kv.change", "args": ["ve/g", {"~f": 0}], "told": 3}):
            s = raw()
            lines.append(s)
            s.sendall(framed(HELLO))
            assert answer(s)["ok"] == 1
            s.sendall(framed(said))
        t0 = time.monotonic()
        assert store_kv.change("ve/n", bump) == {"n": 1} and time.monotonic() - t0 < 5
        for s in lines[11:]:
            got = answer(s)
            assert got is None or "error" in got or "ask" in got, got
    finally:
        for s in lines:
            s.close()
    assert in_core("ve/g") is None
    end = time.monotonic() + 15                             # none of their threads stays
    def left():
        return [th for th in threading.enumerate() if th.name == "door line" and th not in others]
    while left() and time.monotonic() < end:
        store_door_client.drop()
        time.sleep(0.05)
    assert not left()


def test_store_door_failures_a_huge_message_is_refused_before_it_is_read(door, monkeypatch):     # noqa: F811
    monkeypatch.setattr(store_door.store_door_wire, "ASK", 10_000)
    with raw() as s:
        s.sendall(framed(HELLO))
        assert answer(s)["ok"] == 1
        s.sendall(struct.pack(">I", store_door.store_door_wire.ASK * 10_000))
        assert "at most" in answer(s)["error"]["text"]
    with pytest.raises(store.StoreError, match="too long for the door"):
        store_kv.change("ve/x", lambda d: {"t": "x" * 20_000})
    assert in_core("ve/x") is None and store_kv.change("ve/x", bump) == {"n": 1}


# --- a freeze, an update ---------------------------------------------------------------------------------------------------------
def test_store_door_failures_the_freeze_refuses_through_the_door(door, tmp_path):           # noqa: F811
    t = tasks.new_task("One", repo=str(tmp_path))
    said = []
    for direct in (True, False):
        out = []

        def attempt():
            try:
                if direct:
                    with store_door_switch.core_thread():
                        t.update(a=1)
                else:
                    t.update(a=1)
            except BaseException as e:                          # noqa: BLE001
                out.append((type(e).__name__, str(e)))
            finally:
                store_door_client.drop()
        with store_freeze.hold("ccbridge store import") as h:
            th = threading.Thread(target=attempt)
            th.start()
            th.join(30)
            h.lift()
        said += out
    assert len(said) == 2 and said[0] == said[1], said
    assert "a" not in t.data


def test_store_door_failures_the_core_looks_at_the_freeze_itself(door, monkeypatch):        # noqa: F811
    """A client whose own look is broken is refused by the core."""
    import contextlib
    with store_freeze.hold("ccbridge store import") as h:
        out = []

        def attempt():
            with pytest.MonkeyPatch.context() as mp:
                real = store_freeze.write
                mp.setattr(store_freeze, "write", lambda *a: contextlib.nullcontext() if store_door_switch.away() else real(*a))
                try:
                    store_kv.change("ve/x", bump)
                except store.StoreError as e:
                    out.append(str(e))
                except BaseException as e:                      # noqa: BLE001
                    out.append(f"{type(e).__name__}: {e}")
                store_door_client.drop()
        th = threading.Thread(target=attempt)
        th.start()
        th.join(30)
        h.lift()
    assert out and "import" in out[0], out
    assert in_core("ve/x") is None


def test_store_door_failures_an_update_shuts_the_door(door):        # noqa: F811
    store_kv.change("ve/x", bump)
    store_door.shut("an update is under way")
    try:
        for fresh in (False, True):
            if fresh:
                store_door_client.drop()
            with pytest.raises(store.StoreError, match="an update is under way"):
                store_kv.change("ve/x", bump)
    finally:
        store_door.shut(None)
    assert store_kv.change("ve/x", bump) == {"n": 2}
    assert store_tasks.ids() == []
