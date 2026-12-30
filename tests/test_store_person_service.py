# -*- coding: utf-8 -*-
"""What runs for a person as one program that a user service can hold (`person_runner`; docs/design/STORE.md 5.1): start, stop, restart, a core that is
away, a second start; and the unit's template. The program is started as the unit starts it, below nothing of this suite. No unit is installed or started."""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import door_case
import person_case
from ccbridge import boardpeople, boardsock, orch_base, orch_ident, person_runner, recover, store_door, store_door_client, store_door_panes, termsess
from store_cluster import ROOT
from term_helpers import wait_until
from test_store_door_panes import AWAY, Pane, home as pane_home, panes          # noqa: F401
from test_store_person_recover import cut
from two_people import pid_of

UNIT = Path(ROOT) / "deploy" / "person" / "factory-runner.service"
# as the unit does it, and the exit status for the test (nobody here is its parent)
PROGRAM = "import subprocess, sys; r = subprocess.run([sys.executable, '-m', 'ccbridge.person_runner'], stdin=subprocess.DEVNULL).returncode; open(sys.argv[1], 'w').write(str(r))"


class Service:
    def __init__(self, env, tmp, name="a"):
        self.home, self.said, self.log = env["CCBRIDGE_HOME"], tmp / f"exit-{name}", tmp / f"log-{name}"
        self.said.unlink(missing_ok=True)
        code = AWAY.replace("err.txt", str(self.log))
        subprocess.run([sys.executable, "-c", code, sys.executable, "-c", PROGRAM, str(self.said)], cwd=str(tmp), env=env, check=True, timeout=30)

    def up(self):
        assert wait_until(lambda: pid_of(self.home) and self.answers("bo") is not None, 30), self.log.read_text()
        return pid_of(self.home)

    def answers(self, person):
        at = os.path.join(self.home, "run", "term.sock")
        try:
            return boardsock.request("GET", "/api/term/waiting", headers={boardsock.PERSON: person}, timeout=5,
                                     connect=lambda: _connect(at))[0]
        except (OSError, boardsock.NotOwn):                                    # not up yet
            return None

    def ended(self, seconds=20):
        assert wait_until(lambda: self.said.exists() and self.said.read_text(), seconds), self.log.read_text()
        return int(self.said.read_text())


def _connect(at):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    try:
        s.connect(at)
    except OSError:
        s.close()
        raise
    return s


def end(home):
    try:
        os.kill(pid_of(home), signal.SIGKILL)
    except (OSError, TypeError):
        pass


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    with person_case.two(tmp_path / "ccb", tmp_path, monkeypatch) as t:
        orch_ident.forget()
        yield t
    orch_ident.forget()


@pytest.fixture
def his(two, monkeypatch):
    """Bo's environment; what runs in Bo's home is ended after the test."""
    p = two.bo_home / "config.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), recover_after_boot=False, term_notify=False)))
    there = boardpeople.terminal
    monkeypatch.setattr(boardpeople, "terminal", lambda person: two.bo_home / "run" / "term.sock" if person == "bo" else there(person))
    yield two.env("bo")
    end(two.bo_home)


def test_store_person_service_start_stop_restart_and_a_second_one(two, his):
    s = Service(his, two.tmp)
    first = s.up()
    assert (s.answers("bo"), s.answers("ve")) == (200, 403)                     # Bo's own, nobody else's
    person_case.until(lambda: "bo" in store_door_panes._lines)                  # the core has its line, as Bo's
    again = Service(his, two.tmp, "b")
    assert again.ended() == person_runner.REFUSED and "not started" in again.log.read_text()
    assert pid_of(two.bo_home) == first and s.answers("bo") == 200
    os.kill(first, signal.SIGTERM)
    assert s.ended() == -signal.SIGTERM                                         # what systemd takes for a clean end
    assert wait_until(lambda: "bo" not in store_door_panes._lines, 10)
    t = Service(his, two.tmp, "c")
    assert t.up() != first
    person_case.until(lambda: "bo" in store_door_panes._lines)


def test_store_person_service_starts_before_the_core_and_outlives_it(two, his, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(store_door, "_greet", cut)
        s = Service(his, two.tmp)
        assert wait_until(lambda: pid_of(two.bo_home), 30), s.log.read_text()
        pid = pid_of(two.bo_home)
        time.sleep(1.0)
        assert "bo" not in store_door_panes._lines and not s.said.exists()
    person_case.until(lambda: "bo" in store_door_panes._lines, 40)
    assert s.up() == pid and s.answers("bo") == 200


def test_store_person_service_a_stop_and_a_restart_leave_the_terminals(pane_home, tmp_path):                # noqa: F811
    env = {**os.environ, "PYTHONPATH": str(ROOT), "CCBRIDGE_HOME": str(pane_home)}
    with panes(pane_home), door_case.opened(pane_home, worker=True):
        try:
            s = Service(env, tmp_path)
            assert wait_until(lambda: "ve" in store_door_panes._lines, 30), s.log.read_text()
            p = Pane(tmp_path)
            host = p.start()
            assert wait_until(lambda: host in store_door_panes.known("ve"), 10)
            os.kill(pid_of(pane_home), signal.SIGTERM)
            assert s.ended() == -signal.SIGTERM and termsess.read_state(termsess.pane_dir(p.key, p.n))["host_pid"] == host
            os.kill(host, 0)
            store_door_panes.forget()
            t = Service(env, tmp_path, "b")
            assert wait_until(lambda: host in store_door_panes.known("ve"), 30), t.log.read_text()
            p.stop()
        finally:
            end(pane_home)
            store_door_client.drop()


def test_store_person_service_recovers_until_the_restart_is_settled_one_pass_at_a_time(monkeypatch):
    left, running, most, done = [3], [], [], threading.Event()

    def spawn():
        assert not [p for p in running if p.poll() is None]
        if not left[0]:
            most.append("settled")
            if len(most) == 2:
                done.set()
            return None
        left[0] -= 1
        running.append(subprocess.Popen(["sleep", "0.1"]))
        return running[-1].pid
    monkeypatch.setattr(recover, "spawn_boot", spawn)
    monkeypatch.setattr(person_runner, "AGAIN", 0.02)
    t = threading.Thread(target=person_runner._recover, args=(done,), daemon=True)
    t.start()
    t.join(20)
    assert not t.is_alive() and len(running) == 3 and left == [0]
    for p in running:
        p.wait(5)


def test_store_person_service_no_worker_starts_it(monkeypatch, capsys):
    from ccbridge import graphserver

    def refused():
        raise orch_base.OrchestratorError("not from a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", refused)
    monkeypatch.setattr(graphserver, "run", lambda *a: pytest.fail("started"))
    assert person_runner.main([]) == person_runner.REFUSED and "not from a worker" in capsys.readouterr().err
    assert person_runner.main(["x"]) == 2


def test_store_person_service_the_units_template(tmp_path):
    text = UNIT.read_text(encoding="utf-8")
    lines = [x for x in text.splitlines() if x and not x.startswith("#")]
    for want in ("KillMode=process", "Restart=on-failure", f"RestartPreventExitStatus=2 {person_runner.REFUSED}", "ExecStart=/usr/bin/python3 -m ccbridge.person_runner"):
        assert want in lines
    assert not re.search(r"/home/|/Users/|@", "\n".join(lines).replace("@CCBRIDGE@", ""))
    if not shutil.which("systemd-analyze"):
        pytest.skip("no systemd-analyze here")
    unit = tmp_path / UNIT.name
    unit.write_text(text.replace("@CCBRIDGE@", str(ROOT)), encoding="utf-8")
    r = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], capture_output=True, text=True, timeout=60, env={**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)})
    assert UNIT.name not in r.stderr, r.stderr                                  # it reads files alone and starts nothing
