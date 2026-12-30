# -*- coding: utf-8 -*-
"""The core is replaced again and again while people work (docs/design/STORE.md 5.1, "When the core is replaced"): a real process with board and door,
told to end by SIGTERM as at `factory update`. No change is cut, lost or made twice, and no click is left without an answer."""
import json
import os
import pwd
import signal
import subprocess
import sys
import threading
import time

import pytest

from ccbridge import box, boardsock, config, orch_base, orch_ident, store_door_client, store_door_switch, store_door_worker, store_kv, store_tasks

SERVER = """import sys, time
from ccbridge import graphserver, orch_base, orch_ident, store_door, store_door_client, store_door_worker, store_kv
orch_base.refuse_inside_worker = lambda: None               # the suite may run below a job's runner
store_door_worker.check = lambda pid, person: None
orch_ident.whoami = lambda: (orch_ident.acts_for()[2], None, "door") if orch_ident.acts_for() else ("repo/p1", None, "pane")

class S(graphserver.BoardServer):
    def caller(self, uid):
        return "ve"

class H(graphserver.Handler):
    code, server_class = "c", S
    def do_POST(self):
        # as a click that a person's program answers: that one's own way to the store is the door
        print("in", flush=True)
        time.sleep(float(self.path[1:]))
        try:
            store_kv.change("ve/click", lambda d: {"n": (d or {}).get("n", 0) + 1})
            body, code = b"{}", 200
        except Exception as e:
            body, code = repr(e).encode(), 500
        store_door_client.drop()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

graphserver.LAST = float(sys.argv[1])
graphserver.run(H, lambda: store_door.start() or sys.exit("no door"))
"""


def who():
    at = orch_ident.acts_for()
    return (at[2], None, "door") if at else ("repo/p1", None, "pane")


@pytest.fixture
def core(store_db, tmp_path, monkeypatch):
    """`core(last)` starts a core of this account; each one is ended with the test."""
    home = config.home()
    (tmp_path / "run").mkdir(mode=0o750)
    (home / "config.json").write_text(json.dumps({"store": "on", "door": "on", "core": pwd.getpwuid(os.getuid()).pw_name, "core_run": str(tmp_path / "run")}))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    monkeypatch.setattr(orch_ident, "whoami", who)
    monkeypatch.setattr(store_door_worker, "check", lambda pid, person: None)
    monkeypatch.setattr(store_door_client, "WAIT", 30.0)            # as `boardsock.CORE_WAIT` for a person; the suite's machine may be slow
    store_tasks._passed.clear()
    all_ = []

    def start(last=30.0):
        p = subprocess.Popen([sys.executable, "-c", SERVER, str(last)], stdout=subprocess.PIPE, text=True, cwd=str(config.repo_root()),
                             env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(config.repo_root()), *filter(None, sys.path)])))
        all_.append(p)
        end = time.monotonic() + 30
        while boardsock.state() is None:
            assert p.poll() is None and time.monotonic() < end, "the core did not start"
            time.sleep(0.02)
        return p
    yield start
    store_door_client.drop()
    for p in all_:
        p.kill()
        p.wait()
        p.stdout.close()
    store_tasks._passed.clear()


def bump(d):
    return {"n": (d or {}).get("n", 0) + 1}


def at_work(fn, faults):
    def run():
        try:
            fn()
        except BaseException as e:  # noqa: BLE001 - judged by the test
            faults.append(f"{type(e).__name__}: {e}")
        finally:
            store_door_client.drop()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def count(key):
    with store_door_switch.core_thread():
        return (store_kv.read(key) or {}).get("n", 0)


def test_factory_replaced_20_times_no_change_is_cut_and_none_made_twice(core):
    done, faults, made = threading.Event(), [], {}

    def commands(n):
        """One change after the other, as many commands make them: half of them with a moment between two steps of one change."""
        while not done.is_set():
            if n % 2:
                store_kv.change(f"ve/{n}", bump)
            else:
                with store_tasks.transaction():
                    store_kv.change(f"ve/{n}", bump)
                    time.sleep(0.03)
                    store_kv.change(f"ve/{n}b", bump)
            made[n] = made.get(n, 0) + 1

    def reads():
        while not done.is_set():
            store_kv.read("ve/1")

    def clicks():
        while not done.is_set():
            try:
                st, body = boardsock.request("POST", "/0.02", timeout=30)[::2]
            except boardsock.NotOwn:                                # nothing was sent: a person's program waits for the next core (`_reach`)
                time.sleep(0.01)
                continue
            assert st == 200, body
            made["click"] = made.get("click", 0) + 1
    p = core()
    crew = [at_work(lambda n=n: commands(n), faults) for n in range(1, 5)] + [at_work(reads, faults), at_work(clicks, faults)]
    for n in range(20):
        time.sleep(0.03 + n % 5 * 0.02)
        p.send_signal(signal.SIGTERM)
        assert p.wait(30) == -signal.SIGTERM
        assert not faults, (n, faults)
        p = core()
    time.sleep(0.2)
    done.set()
    for t in crew:
        t.join(40)
    assert not faults and not any(t.is_alive() for t in crew)
    assert made.keys() == {1, 2, 3, 4, "click"} and min(made.values()) >= 20
    assert {k: count(f"ve/{k}") for k in made} == made and [count("ve/2b"), count("ve/4b")] == [made[2], made[4]]


def test_factory_replaced_a_click_that_needs_the_door_gets_its_answer(core):
    """A person's program that answers a click uses the door for it: the door goes on until the board's clicks are over."""
    p, got = core(), []
    t = at_work(lambda: got.append(boardsock.request("POST", "/1", timeout=30)[0]), got)
    assert p.stdout.readline() == "in\n"
    p.send_signal(signal.SIGTERM)
    t.join(40)
    assert got == [200] and p.wait(30) == -signal.SIGTERM and count("ve/click") == 1


def test_factory_replaced_a_change_that_hangs_holds_the_core_up_only_so_long(core):
    """After the time there is it is cut as before: nothing of it is saved, and the caller is told so."""
    p, faults, inside = core(1.0), [], threading.Event()

    def hangs():
        with store_tasks.transaction():
            store_kv.change("ve/x", bump)
            inside.set()
            time.sleep(4)
            store_kv.change("ve/y", bump)
    t = at_work(hangs, faults)
    assert inside.wait(30)
    began = time.monotonic()
    p.send_signal(signal.SIGTERM)
    assert p.wait(30) == -signal.SIGTERM and 0.9 <= time.monotonic() - began < 3.5
    t.join(40)
    assert len(faults) == 1 and "nothing was changed" in faults[0] and count("ve/x") == count("ve/y") == 0
