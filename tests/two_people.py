# -*- coding: utf-8 -*-
"""Two people in one account, for the tests of the board (docs/design/APP-ONLY.md, "People"): Ve's home with the board and everybody's plans,
Ana's home with a terminal server of her own. Who calls is the peer's user id, of which a table makes a person; the stand-in for a
second user id is the name that Ana's client binds its end to, which only `boardsock.peer`, replaced here, looks at."""
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from unittest import mock

from term_helpers import ServerBase, key_of, stop_all_hosts, wait_until

from ccbridge import boardpeople, boardsock, termauth

ROOT = Path(__file__).resolve().parent.parent
ANA = b"\0ccbtest-ana-"


def pid_of(home, name="term"):
    try:
        return int(json.loads((Path(home) / "run" / f"{name}.json").read_text())["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


class TwoPeople(ServerBase):
    """Ve's home has the board and everybody's plans, Ana's home her own terminal server, panes, repository and logins."""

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
        p = subprocess.Popen([sys.executable, "-m", "ccbridge.term_server", str(her_runs)], env=env, cwd=str(ROOT),
                             stdin=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.addCleanup(stop_all_hosts, self.hers)
        self.assertTrue(wait_until(lambda: pid_of(self.hers) == p.pid, 30))
        with mock.patch.dict(os.environ, CCBRIDGE_HOME=str(self.hers)):
            self.her_login = termauth.new_login()
        boardpeople._asked.clear()
        self.srv.RequestHandlerClass.web_dir = None                      # the real pages: the Map reads one of their files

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
