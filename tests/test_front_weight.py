# -*- coding: utf-8 -*-
"""The board and the panes go first on the CPU (`pane_scope`, config `front_weight`), with a stand-in for busctl: no systemd is asked. The
start of a real pane host, what it does without an answer, the config, the unit files, doctor's line."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from term_helpers import TermBase, sh, wait_until
from test_linux_autostart import LinuxBase

from ccbridge import autostart_linux, config, jobunit, pane_scope, termsess

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
# writes down what it was asked and what the held process was at that moment, then answers as the file `mode` says
BUSCTL = r'''#!%s -IS
import json, os, sys, time
top = os.path.dirname(os.path.abspath(sys.argv[0]))
mode, args = open(top + "/mode").read().strip(), sys.argv[1:]
pid = args[-2]
with open(top + "/calls", "a") as fh:
    fh.write(json.dumps({"args": args, "pid": int(pid), "began": os.path.exists(top + "/began"),
                         "cmd": open(f"/proc/{pid}/cmdline").read()}) + "\n")
if mode == "refuse":
    sys.exit("Call failed: Unit is masked.\nsecond line")
if mode == "hang":
    time.sleep(600)
if mode == "ok":
    with open(top + "/group", "w") as fh:
        fh.write("/ccb.slice/ccb-panes.slice/" + next(a for a in args if a.endswith(".scope")))
''' % sys.executable


def stand_in(top, mode):
    prog = Path(top) / "busctl"
    prog.write_text(BUSCTL)
    prog.chmod(0o755)
    (Path(top) / "mode").write_text(mode)
    return str(prog)


def calls(top):
    f = Path(top) / "calls"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def slice_file(home, text=pane_scope.slice_text(1000)):
    """The panes' slice as `autostart install` leaves it, in a HOME of the test's own."""
    f = Path(home) / ".config" / "systemd" / "user" / "ccb-panes.slice"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


@pytest.fixture
def asked(tmp_path, monkeypatch):
    """`put` in this process: the group of any process is what the stand-in wrote down. The slice is installed."""
    f = slice_file(tmp_path)
    monkeypatch.setattr(autostart_linux, "unit_path", lambda: f.with_name(autostart_linux.UNIT))     # conftest hides the user's
    def group(_pid="self"):
        f = tmp_path / "group"
        return f.read_text() if f.exists() else "/app.slice/ccbridge-board.service"
    monkeypatch.setattr(jobunit, "cgroup", group)
    monkeypatch.setattr(pane_scope, "WAIT_S", 3.0)
    monkeypatch.setattr(pane_scope, "MOVE_S", 0.3)

    def go(mode, weight=1000, **kw):
        monkeypatch.setenv("CCBRIDGE_BUSCTL", stand_in(tmp_path, mode))
        monkeypatch.setattr(config, "load", lambda: {"front_weight": weight})
        return pane_scope.put(os.getpid(), **kw)
    go.calls = lambda: calls(tmp_path)
    return go


def test_the_process_is_put_into_a_scope_in_the_panes_slice(asked, capfd):
    assert asked("ok") == "" and capfd.readouterr().err == ""
    call, = asked.calls()
    a = call["args"]
    assert a[0] == "--user" and "StartTransientUnit" in a and call["pid"] == os.getpid()
    unit = a[a.index("ssa(sv)a(sa(sv))") + 1]
    assert unit.startswith(f"ccb-pane-{os.getpid()}-") and unit.endswith(".scope")
    props = " ".join(a[a.index("fail") + 1:])
    for p in ("Slice s ccb-panes.slice", "KillMode s process", "OOMPolicy s continue", "ManagedOOMPreference s avoid",
              "CollectMode s inactive-or-failed", f"PIDs au 1 {os.getpid()} 0"):
        assert p in props
    assert int(props.split()[0]) == 7


def test_weight_0_asks_nobody(asked, capfd):
    assert asked("ok", weight=0) == "" and asked.calls() == [] and capfd.readouterr().err == ""


@pytest.mark.parametrize("text", [None, "[Slice]\n", "[Slice]\nCPUWeight=0\n"])
def test_a_slice_without_a_weight_gets_no_pane(asked, tmp_path, capfd, text):
    # at systemd's 100 beside a merge test run's `suite_weight` a pane would get less than in the board's group
    f = slice_file(tmp_path, text or "")
    if text is None:
        f.unlink()
    assert asked("ok") == "" and asked.calls() == [] and capfd.readouterr().err == ""
    slice_file(tmp_path)
    assert asked("ok") == "" and len(asked.calls()) == 1


@pytest.mark.parametrize("mode, why, most", [
    ("refuse", "systemd: Call failed: Unit is masked. second line", 2.5), ("silent", "systemd: made no ccb-pane-", 2.5), ("hang", "systemd: no answer in 3 s", 6)])
def test_without_a_scope_it_says_why_once_and_soon(asked, capfd, mode, why, most):
    began = time.monotonic()
    assert asked(mode).startswith(why)
    assert time.monotonic() - began < most + 5          # a loaded machine
    err = capfd.readouterr().err
    assert err.startswith(f"ccbridge: this pane runs without a control group of its own: {why}") and err.count("\n") == 1
    assert len(asked.calls()) == 1


def test_a_stop_is_not_kept_waiting(asked):
    assert asked("hang", cut=lambda: bool(asked.calls())) == "stopped meanwhile"


def test_no_busctl_and_a_broken_config_do_not_raise(monkeypatch, tmp_path):
    f = slice_file(tmp_path)
    monkeypatch.setattr(autostart_linux, "unit_path", lambda: f.with_name(autostart_linux.UNIT))     # conftest hides the user's
    monkeypatch.setenv("CCBRIDGE_BUSCTL", "/nonexistent/busctl")
    assert "FileNotFoundError" in pane_scope.put(os.getpid())

    def broken():
        raise SystemExit("ccbridge: cannot read config.json")
    monkeypatch.setattr(config, "load", broken)
    assert "cannot read config.json" in pane_scope.put(os.getpid())


@pytest.mark.parametrize("bad", [-1, 10001, 1.5, "300", True, None, [300]])
def test_config_refuses_what_is_no_weight(bad):
    with pytest.raises(SystemExit, match="front_weight must be 0"):
        pane_scope.check_config({"front_weight": bad})


def test_config_is_checked_at_load_and_on_by_default(monkeypatch, tmp_path):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    assert config.load()["front_weight"] == 1000
    (tmp_path / "config.json").write_text('{"front_weight": 10001}')
    with pytest.raises(SystemExit, match="front_weight must be 0"):
        config.load()


class TestPane(TermBase):
    """A real pane host, whose program writes a line at each start of it."""

    def pane(self, mode):
        top = Path(self.tmp.name if hasattr(self.tmp, "name") and not isinstance(self.tmp, Path) else self.tmp) / "bus"
        top.mkdir()
        slice_file(top)
        env = mock.patch.dict(os.environ, {"CCBRIDGE_BUSCTL": stand_in(top, mode), "HOME": str(top)})
        env.start()
        self.addCleanup(env.stop)
        cmd = sh(f"echo $$ >> '{top}/began'; exec /bin/cat")
        self.assertEqual(termsess.start("repo", str(self.repo), 0, command=cmd), "running")
        began = top / "began"
        self.assertTrue(wait_until(lambda: began.exists() and began.read_text(), 30))
        d = termsess.pane_path("repo", 0)
        st = termsess.read_state(d)
        time.sleep(0.3)
        self.assertEqual(began.read_text().split(), [str(st["child_pid"])])     # once, and the process that the host forked
        call, = calls(top)
        self.assertEqual((call["pid"], call["began"]), (st["child_pid"], False))    # asked while the program was held back
        self.assertNotIn("/bin/sh", call["cmd"].split("\0")[0])
        said = (d / "host.log").read_text()
        self.assertEqual(termsess.stop("repo", 0), "stopped")
        return said

    def test_refused_the_same_process_goes_on_once(self):
        self.assertIn("runs without a control group of its own: systemd: Call failed: Unit is masked.", self.pane("refuse"))

    def test_no_answer_the_same_process_goes_on_once(self):
        self.assertIn(f"systemd: no answer in {pane_scope.WAIT_S:g} s", self.pane("hang"))


class TestUnits(LinuxBase):
    NAME = "board and panes first on the CPU"

    def row(self):
        out = self.cc("doctor", check=False, extra_env=self.aenv).stdout
        return next(ln for ln in out.splitlines() if ln[5:].startswith(self.NAME))

    def weigh(self, n):
        f = self.home / "config.json"
        f.write_text(json.dumps(dict(json.loads(f.read_text()), front_weight=n)))

    def test_install_weighs_both_and_uninstall_takes_both_away(self):
        panes = self.unit.with_name("ccb-panes.slice")
        self.assertTrue(self.row().startswith("INFO"))
        self.assertIn("new panes stay in its group", self.row())
        self.auto("install", FAKE_RESTART_NOOP="1")
        self.assertIn("CPUWeight=1000", self.unit.read_text().split("[Service]")[1].split("[Install]")[0].splitlines())
        self.assertIn("CPUWeight=1000", panes.read_text().split("[Slice]")[1].splitlines())
        self.assertTrue(self.row().startswith("OK"), self.row())
        self.auto("uninstall")
        self.assertFalse(self.unit.exists() or panes.exists())

    def test_an_older_unit_is_named_by_doctor_and_brought_up_to_date(self):
        self.auto("install", FAKE_RESTART_NOOP="1")
        self.unit.write_text(self.unit.read_text().replace("CPUWeight=1000\n", ""))
        self.unit.with_name("ccb-panes.slice").unlink()
        self.assertTrue(self.row().startswith("WARN"), self.row())
        self.assertIn("run `ccbridge autostart install`", self.row())
        self.auto("install", FAKE_RESTART_NOOP="1")
        self.assertTrue(self.row().startswith("OK"), self.row())

    def test_weight_0_is_the_unit_of_before(self):
        self.auto("install", FAKE_RESTART_NOOP="1")
        self.weigh(0)
        self.assertTrue(self.row().startswith("WARN"), self.row())
        self.auto("install", FAKE_RESTART_NOOP="1")
        self.assertNotIn("CPUWeight", self.unit.read_text())
        self.assertFalse(self.unit.with_name("ccb-panes.slice").exists())
        self.assertTrue(self.row().startswith("INFO"), self.row())


def test_the_shim_refuses():
    assert subprocess.run(["busctl", "--user"], capture_output=True).returncode == 1
    assert autostart_linux.UNIT == "ccbridge-board.service"
