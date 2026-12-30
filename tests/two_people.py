# -*- coding: utf-8 -*-
"""Two people in one account, for the tests of the board (docs/design/APP-ONLY.md, "People"): Ve's home with the board and everybody's plans,
Ana's home with a terminal server of her own. Who calls is the peer's user id, of which a table makes a person; the stand-in for a
second user id is the name that Ana's client binds its end to, which only `boardsock.peer`, replaced here, looks at.

Run as a program (`two_people.py ROOT`) it is Ana's terminal server. All of it is real, but its Stop all and Pause look at no process of this
machine and tell no model server anything (`person_child.NoProcesses`): they find the jobs of her home and nothing else.

`two_people.py ROOT core` (`TwoPeople.beside_core`): her server knows that the core has another account, as `corehome.is_person` says it there. What
is above the process that asks is then the test's to say (`above`), never the place where the suite runs: a session, a job or the merge queue."""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from term_helpers import ServerBase, key_of, stop_all_hosts, wait_until

from ccbridge import boardpeople, boardsock, jobs, termauth

ROOT = Path(__file__).resolve().parent.parent
ANA = b"\0ccbtest-ana-"
ABOVE = "above.txt"                       # in her home: `TwoPeople.above`
RUNS = """import os, sys, time
print(1, flush=True)
end = time.monotonic() + 300
while time.monotonic() < end and not os.path.exists(os.path.join(sys.argv[2], "stop.requested")):
    time.sleep(0.05)"""               # stands for a job's runner: it ends when it is asked to


def pid_of(home, name="term"):
    try:
        return int(json.loads((Path(home) / "run" / f"{name}.json").read_text())["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


class TwoPeople(ServerBase):
    """Ve's home has the board and everybody's plans, Ana's home her own terminal server, panes, repository and logins."""
    beside_core = False                                                  # is hers a person's server beside a core with an account of its own?

    def setUp(self):
        super().setUp()
        self.hers, self.her_repo, her_runs = self.tmp / "a", self.tmp / "anas", self.tmp / "aruns"
        for d in (self.hers / "tasks" / "a-a", self.hers / "jobs", self.her_repo, her_runs / "a-a"):
            d.mkdir(parents=True)
        (self.hers / "config.json").write_text(json.dumps({"person": "ana", "term_notify": False}))
        (self.hers / "tasks" / "a-a" / "task.json").write_text(json.dumps({
            "id": "a-a", "title": "a-a", "status": "new", "jobs": [], "created_ts": 1_700_000_010, "repo": str(self.her_repo),
            "beacon_run": str(her_runs / "a-a")}))
        self.her_key, uid, real = key_of(self.her_repo), os.getuid(), boardsock.peer

        def peer(sock):
            pid, got = real(sock)
            name = sock.getpeername()                                    # bytes only for a name like hers
            return pid, uid + 1 if isinstance(name, bytes) and name.startswith(ANA) else got
        socks = {"ve": self.home / "run" / "term.sock", "ana": self.hers / "run" / "term.sock"}
        for target, name, new in ((boardsock, "peer", peer), (boardsock, "person", {uid: "ve", uid + 1: "ana"}.get),
                                  (boardpeople, "terminals", lambda: dict(socks))):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        env = dict(os.environ, CCBRIDGE_HOME=str(self.hers), PYTHONPATH=str(ROOT))
        p = subprocess.Popen([sys.executable, __file__, str(her_runs), *(["core"] if self.beside_core else [])], env=env, cwd=str(ROOT),
                             stdin=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.addCleanup(stop_all_hosts, self.hers)
        self.assertTrue(wait_until(lambda: pid_of(self.hers) == p.pid, 30))
        with mock.patch.dict(os.environ, CCBRIDGE_HOME=str(self.hers)):
            self.her_login = termauth.new_login()
        boardpeople._asked.clear()
        self.srv.RequestHandlerClass.web_dir = None                      # the real pages: the Map reads one of their files

    def job_of(self, who):
        """A running bare job in the home of `who`, its runner a process of this test. -> (its folder, the process)"""
        d = {"ve": self.home, "ana": self.hers}[who] / "jobs" / f"job-{who}"
        d.mkdir(parents=True)
        p = subprocess.Popen([sys.executable, "-c", RUNS, "_runner", str(d)], stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        p.stdout.readline()
        (d / "runner.pid").write_text(f"{p.pid}\n")
        (d / "runner.lock").write_text(f"{p.pid}\t{jobs.proc_start(p.pid)}\n")
        (d / "meta.json").write_text(json.dumps({"id": d.name, "kind": "shell", "title": who, "status": "running", "created": jobs.now_iso(),
                                                 "created_ts": time.time(), "started_ts": time.time(), "runner_pid": p.pid, "cwd": str(self.tmp)}))
        return d, p

    def above(self, why):
        """From now on her server (`beside_core`) finds `why` against the process that asks; None: nothing is above it."""
        (self.hers / ABOVE).write_text(why or "")

    def her_connect(self):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(30)
        s.bind(ANA + os.urandom(6).hex().encode())
        s.connect(str(self.home / "run" / "board.sock"))
        return s

    def ask(self, who, path, method="GET", body=b"", login=True):
        mine = {"ve": self.login, "ana": self.her_login}[who] if login is True else login
        st, _, got = boardsock.request(method, path, body=body, login=mine, timeout=30, headers={"Content-Type": "application/json"},
                                       connect=self.her_connect if who == "ana" else boardsock.connect)
        try:
            return st, json.loads(got) if got else None
        except ValueError:
            return st, got.decode("latin-1")

    def plan(self, tid, owner, question):
        """A plan of `owner` in Ve's home that waits for its person's answer to `question`: no step of it is left."""
        self.task(tid, self.repo)
        p = self.home / "tasks" / tid / "task.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), mode="plan", status="running", owner=owner,
                                     needs_ve={"question": question, "since": "2026-12-26T10:00:00+0700"})))
        (self.runs / tid / "graph.json").write_text(json.dumps({"run": {"id": tid, "title": tid, "status": "running"}, "nodes": [
            {"id": "P1", "kind": "problem", "title": question, "status": "done", "source": "human"}]}))


def _above(pid):
    """In place of `webask.refusal` in her server beside a core."""
    try:
        return (Path(os.environ["CCBRIDGE_HOME"]) / ABOVE).read_text() or None
    except FileNotFoundError:
        return None


def _her_server(root, beside=""):
    import person_child

    from ccbridge import corehome, graphserver, pause_ollama, stopall_bg, stopall_safe, term_server, webask
    person_child._a_persons()                                            # the suite itself may run below a job
    stopall_bg.osl = person_child.NoProcesses()
    pause_ollama.nudge = lambda *a, **k: None
    stopall_safe.spawn_driver = lambda: None
    if beside:
        corehome.is_person, webask.refusal = lambda: True, _above
    graphserver.run(term_server.make_handler(root), term_server._loops)


if __name__ == "__main__":
    _her_server(*sys.argv[1:])
