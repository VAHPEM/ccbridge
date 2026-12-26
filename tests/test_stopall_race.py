# -*- coding: utf-8 -*-
"""What Stop all, Restart all and the other readers of `ps` see of a process that is only just being started (between its fork, its exec and the
moment the kernel has recorded its command line and environment), or only just ending. Each state is held still here (a forked child that does
not exec, a /proc of files, a faked table and clock), never met by load. Real processes: this test's own only."""
import os
import subprocess
import sys
import time

import pytest

from ccbridge import config, jobs, jobstray, orch_ident, orch_reqbg, pause, procenv, proctree, ptyhost, reqbg_proc, reqbg_stopall, stopall_bg
from test_stopall import env  # noqa: F401  (a fixture)

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the look at /proc is Linux's")
T0 = "Sat Dec 26 11:00:00 2026"
ME = os.getpid()


class Clock:
    """`time` for `procenv` and `reqbg_stopall`: it moves only when somebody sleeps; `at`: {n: what happens in the n-th sleep}."""
    def __init__(self):
        self.now, self.sleeps, self.at = 100.0, 0, {}

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.now, self.sleeps = self.now + s, self.sleeps + 1
        self.at.get(self.sleeps, lambda: None)()


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(procenv, "time", c)
    monkeypatch.setattr(reqbg_stopall, "time", c, raising=False)
    return c


@pytest.fixture
def proc(tmp_path, monkeypatch):
    """`proc(pid, cmdline, ...)` writes the files of one process of a /proc of the test's own."""
    root = tmp_path / "proc"
    monkeypatch.setattr(proctree, "PROC", str(root))

    def put(pid, cmdline=b"", flags=0, arg_start=1, state="S", environ=b""):
        d = root / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        f = [state, "1"] + ["0"] * 50
        f[6], f[45], f[47], f[48] = str(flags), str(arg_start), "5", "5"
        (d / "stat").write_text(f"{pid} (python3) " + " ".join(f))
        (d / "cmdline").write_bytes(cmdline)
        (d / "environ").write_bytes(environ)
    return put


# --- the command line that `ps` could not see yet -------------------------------------------------------------------------
def test_a_command_line_not_recorded_yet_is_read_again(proc, clock):
    proc(11, arg_start=0)
    proc(12, b"/usr/bin/python3\0-m\0x y\0")                             # recorded between the `ps` and this look
    clock.at[3] = lambda: proc(11, b"/bin/sh\0-c\0sleep 9\0")
    rows = {11: (1, 11, T0, "[python3]"), 12: (1, 12, T0, "[python3]"), 13: (1, 13, T0, "/bin/cat")}
    assert procenv.named(rows, 3) == {11: (1, 11, T0, "/bin/sh -c sleep 9"), 12: (1, 12, T0, "/usr/bin/python3 -m x y"), 13: (1, 13, T0, "/bin/cat")}
    assert clock.sleeps == 3


def test_nothing_is_waited_for_when_nothing_starts(proc, clock):
    proc(21, flags=procenv.KTHREAD, arg_start=0)
    proc(22, flags=procenv.EXITING, arg_start=0)
    proc(23, state="Z", arg_start=0)
    rows = {21: (1, 0, T0, "[kworker/0:1]"), 22: (1, 22, T0, "[sh]"), 23: (1, 23, T0, "[sh] <defunct>"), 24: (1, 24, T0, "[gone]"), 2: (0, 0, T0, "[kthreadd]")}
    assert procenv.named(dict(rows), 3) == rows and clock.sleeps == 0 and procenv.named(None, 3) is None


def test_the_wait_is_one_for_all_and_ends(proc, clock):
    for pid in range(30, 60):
        proc(pid, arg_start=0)
    rows = procenv.named({p: (1, p, T0, "[python3]") for p in range(30, 60)}, 3)
    assert {r[3] for r in rows.values()} == {"(python3)"}                  # "cannot be read", never a kernel thread's name
    assert clock.now - 100 < procenv.AGAIN + 2 * procenv.STEP


def test_every_reader_of_command_lines_gets_the_recorded_one(proc, clock, monkeypatch):
    proc(ME, b"python3\0-m\0ccbridge.x\0")
    lines = {"pid=,ppid=,pgid=,lstart=,command=": f"{ME} 1 {ME} {T0} [python3]\n", "pid=,stat=,lstart=,command=": f"{ME} S {T0} [python3]\n",
             "lstart=,command=": f"{T0} [python3]\n"}
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, lines[argv[argv.index("-o") + 1]], ""))
    monkeypatch.setattr(proctree, "steady", lambda look: (look(), lambda f: " ".join(f)))
    assert proctree._ps(proctree.PS_NOENV)[ME][3] == jobs._ps_rows(["-p", str(ME)])[ME][2] == ptyhost.proc_info(ME)[1] == "python3 -m ccbridge.x"
    proc(ME, arg_start=0)
    assert ptyhost.proc_info(ME) is None                                    # cannot tell: not "another program"


def test_the_plain_listing_is_the_one_the_environments_belong_to():
    """A process that execs between two listings has another command line in the second: its environment could not be told from it."""
    t = procenv.EnvRows({5: (1, 5, T0, "old A=1")})
    t.plain = {5: (1, 5, T0, "old")}
    assert procenv.plain(t, lambda e: pytest.fail("a second look")) is t.plain
    assert procenv.plain({}, lambda e: ("asked", e)) == ("asked", False)


def test_a_process_that_execs_between_two_listings_keeps_its_environment(monkeypatch):
    """`jobstray.environments` and `orch_ident.worker_above`: a later listing shows the new command line beside the old environment."""
    up, arg = os.getppid(), f"old {proctree.TAG_VAR}={'ab' * 16}"             # a tag in an argument is no tag of the process
    t = procenv.EnvRows({up: (1, up, T0, arg + " LANG=C")})
    t.plain = {up: (1, up, T0, arg)}
    later = {up: (1, up, T0, "new")}
    monkeypatch.setattr(proctree, "_ps", lambda cmd, until=None: t if cmd == proctree.PS_CMD else later)
    monkeypatch.setattr(orch_ident.orch_base, "_linked", lambda plain, *a: False)
    assert jobstray.environments() == {up: (T0, "LANG=C")}
    assert orch_ident.worker_above() is False
    later[up] = (1, up, "Sat Dec 26 11:00:09 2026", "new")                    # another process has the number now: refused, as before
    assert orch_ident.worker_above() is True


# --- the runs of a home, found without the store ----------------------------------------------------------------------------
RUN = "python3 -m ccbridge.reqbg_proc REQ-1 pipe tok /w -- sleep 9"


@pytest.fixture
def look(env, monkeypatch, clock):  # noqa: F811
    """`look(table, *answers)`: `reqbg_stopall._by_ps` with this process list; `procargs` gives the answers one after the other, then the last."""
    here = {"CCBRIDGE_HOME": str(config.home())}
    monkeypatch.setattr(procenv, "_uid", lambda pid: os.getuid())
    monkeypatch.setattr(procenv, "over", lambda pid: False, raising=False)

    def go(table, *answers):
        seen, box = {}, type("OSL", (), {})()

        def procargs(pid):
            seen[pid] = seen.get(pid, 0) + 1
            got = answers[min(seen[pid], len(answers)) - 1]
            return got if got is None else (table[pid][3].split(), got)
        box.ps, box.procargs = (lambda e: table), procargs
        monkeypatch.setattr(stopall_bg, "osl", box)
        return reqbg_stopall._by_ps([])
    go.here = here
    return go


def test_an_environment_not_recorded_yet_is_looked_at_again(look, clock):
    [x] = look({70: (1, 70, T0, RUN)}, {}, {}, look.here)
    assert (x["pid"], x["run"], "unread" in x) == (70, "pipe", False) and clock.sleeps == 2


def test_one_that_stays_unreadable_is_listed_and_never_signalled(look, clock, monkeypatch):
    monkeypatch.setattr(stopall_bg, "stop", lambda *a, **k: pytest.fail("signalled"))
    [x] = look({70: (1, 70, T0, RUN)}, {})
    assert x["unread"] and clock.now - 100 <= reqbg_stopall.SETTLE_S + 2 * reqbg_stopall.STEP_S
    with pytest.raises(RuntimeError, match="was left running: its environment does not say"):
        reqbg_stopall._known(x)


def test_another_homes_run_is_not_listed_whenever_it_can_be_read(look):
    other = {"CCBRIDGE_HOME": "/elsewhere"}
    assert look({70: (1, 70, T0, RUN)}, other) == [] == look({70: (1, 70, T0, RUN)}, {}, other)


def test_one_that_ended_during_the_look_is_not_unreadable(look, monkeypatch, clock):
    monkeypatch.setattr(procenv, "over", lambda pid: True, raising=False)
    assert look({70: (1, 70, T0, RUN)}, {}) == [] and clock.sleeps == 0


def test_a_forked_child_is_part_of_its_wrapper(look):
    t = {70: (1, 70, T0, RUN), 71: (70, 70, T0, RUN), 72: (71, 70, T0, "sleep 9"), 80: (1, 80, T0, RUN.replace("REQ-1", "REQ-2"))}
    got = {x["pid"]: x for x in look(t, look.here)}
    assert set(got) == {70, 80} and sorted(p for p, _ in got[70]["tree"]) == [70, 71, 72]


def test_one_without_a_command_line_is_waited_for_and_left_alone(look, monkeypatch, clock):
    monkeypatch.setattr(procenv, "between", lambda pid: True, raising=False)
    [x] = look({70: (1, 70, T0, "(python3)")}, {})
    with pytest.raises(RuntimeError, match="only just being started.*try again"):
        reqbg_stopall._known(x)
    assert clock.now - 100 >= reqbg_stopall.SETTLE_S


def test_a_pause_does_not_keep_a_process_it_never_stopped(look, monkeypatch, clock):
    """The store away, a process that stays in the middle of its exec: left running, said as an error, not on the list of what Continue starts."""
    monkeypatch.setattr(procenv, "between", lambda pid: True, raising=False)
    look({70: (1, 70, T0, "(python3)")}, {})                                # from here on every look sees it
    monkeypatch.setattr(stopall_bg, "stop", lambda *a, **k: pytest.fail("signalled"))
    monkeypatch.setattr(reqbg_stopall, "find", lambda cfg=None: reqbg_stopall._by_ps([]))
    got = pause.pause("cli")
    assert [e for e in got["errors"] if "pid 70 was left running" in e] and got["counts"]["bg"] == 0
    assert pause.read()["stopped"]["bg"] == []
    assert not [e for e in pause.resume("cli")["errors"] if "70" in e]


def test_a_real_child_between_fork_and_exec_is_no_second_run(env, tmp_path, monkeypatch):  # noqa: F811
    """The two rows of one run: the wrapper has forked, the child has not called exec yet and shows the wrapper's command line and environment."""
    pkg, tag = tmp_path / "stub" / "ccbridge", f"REQ-8{ME}"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "reqbg_proc.py").write_text("import os, time\nif os.fork():\n    print(1, flush=True)\ntime.sleep(60)\n")
    monkeypatch.setattr(stopall_bg, "osl", stopall_bg.OS())
    q = subprocess.Popen([sys.executable, "-m", "ccbridge.reqbg_proc", tag, "pipe", "tok"], stdout=subprocess.PIPE, start_new_session=True, cwd=tmp_path,
                         env={"CCBRIDGE_HOME": str(config.home()), "PYTHONPATH": str(pkg.parent)})
    try:
        assert q.stdout.readline() == b"1\n"
        [x] = [x for x in reqbg_stopall._by_ps([]) if x.get("req") == tag]
        assert x["pid"] == q.pid and len(x["tree"]) == 2
    finally:
        os.killpg(q.pid, 9)                                                 # its own session: this test's two processes
        q.wait()
        q.stdout.close()


# --- a run whose start is on its way ----------------------------------------------------------------------------------------
@pytest.fixture
def coming(env, monkeypatch):  # noqa: F811
    rec = {"state": "running", "token": "t", "pid": None, "start": None, "started_ts": time.time()}
    monkeypatch.setattr(orch_reqbg.store, "on", lambda: True)
    monkeypatch.setattr(orch_reqbg.store, "read_bg", lambda rid: {"pipe": dict(rec)})
    monkeypatch.setattr(reqbg_proc, "table", lambda: {1: (0, 1, T0, "init")})
    monkeypatch.setattr(reqbg_stopall, "runs", lambda: [("REQ-1", "pipe", dict(rec))])
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [])
    return rec


def test_stop_all_and_pause_list_a_run_that_has_no_pid_yet(coming):
    assert [(x["kind"], x["run"]) for x in reqbg_stopall.find({}) if x.get("req") == "REQ-1"] == [("reqbg", "pipe")]
    coming["started_ts"] -= orch_reqbg.STARTING_S + 1                       # nobody starts it any more: gone
    assert [x for x in reqbg_stopall.find({}) if x.get("req") == "REQ-1"] == []


def test_restart_all_does_not_stop_and_start_a_run_that_has_no_pid_yet(coming, monkeypatch):
    monkeypatch.setattr(orch_reqbg, "control", lambda *a, **k: pytest.fail("stopped or started again"))
    monkeypatch.setattr(reqbg_stopall, "_stop_run", lambda x: pytest.fail("stopped"))
    assert reqbg_stopall.start({"kind": "reqbg", "req": "REQ-1", "run": "pipe"}, config.load(), "cli", "now")[0] == "skipped"
