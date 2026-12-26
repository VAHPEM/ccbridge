# -*- coding: utf-8 -*-
"""ccbridge on Linux: process checks, `term open`, boot facts.

Off Linux these run against a fake /proc folder and a patched `sys.platform`; `TestRealLinux` needs a Linux kernel and
skips elsewhere. Names carry the area: linux_tid, linux_tags, linux_environment_readers,
linux_steady_start, linux_open_url, linux_boot."""
import contextlib
import html
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import (bootinfo, cli_term, config, eureka_guard, eureka_ids, eureka_store, jobkill, jobs,  # noqa: E402
                      jobstray, logs, orch_base, orch_comm, orch_ident, orch_owner, orch_plans, orch_reqclose,
                      orch_reqs, orch_tasks, orch_trigger, procenv, proctree, ptyhost, recover, recover_jobs,
                      stopall_bg, tasks, termauth, termclose, termguard, termrepos, termrestore, termsess, termwait,
                      watch_cursor, watch_round, webruns, worktree)

ROOT = Path(__file__).resolve().parent.parent
TID, OTHER = 4242, 4200          # a thread's number and the process it belongs to
TAIL = "-m ccbridge.ptyhost /d"
MEMORY_OK = bootinfo.memory_ok       # the real one: conftest.py replaces it in every test
REAL_LINUX = sys.platform.startswith("linux")


class Base(unittest.TestCase):
    platform = "linux"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.proc = self.tmp / "proc"
        self.proc.mkdir()
        self.patch(sys, "platform", self.platform)
        self.patch(proctree, "PROC", str(self.proc))
        self.patch(bootinfo, "PROC", str(self.proc))

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def status(self, pid, tgid):
        (self.proc / str(pid)).mkdir(exist_ok=True)
        (self.proc / str(pid) / "status").write_text(
            f"Name:\tfirefox\nState:\tS (sleeping)\nTgid:\t{tgid}\nNgid:\t0\nPid:\t{pid}\n")

    def kill_says(self, error=None):
        def kill(pid, sig):
            assert sig == 0, "a liveness check sends no signal"
            if error:
                raise error
        self.patch(os, "kill", kill)


def callers():
    """Every liveness check -> a function pid -> what it says."""
    return {
        "jobs": lambda pid: jobs.pid_alive(pid),
        "webruns": webruns._alive,
        "termrepos": termrepos._alive,
        "termguard": lambda pid: termguard.owner_alive({"pid": pid}),
        "termwait": lambda pid: termwait.alive({"state": "running", "host_pid": pid}),
        "reqclose": orch_reqclose._pid_alive,
        "in_flight": lambda pid: orch_trigger.in_flight({"pid": pid, "ts": time.time()}),
        "not void": lambda pid: not orch_trigger.void({"pid": pid, "manual": True}),
        "proctree": proctree._exists,
    }


class TestLinuxTid(Base):
    def setUp(self):
        super().setUp()
        self.patch(jobs, "_row", lambda *a: False)        # `ps` failed: only the pid's own existence answers

    def says(self, want):
        for name, alive in callers().items():
            with self.subTest(name):
                self.assertIs(alive(TID), want)

    def test_linux_tid_is_gone_in_every_check(self):
        self.kill_says()
        self.status(TID, OTHER)
        self.says(False)

    def test_linux_tid_of_another_user_is_gone_in_every_check(self):
        self.kill_says(PermissionError(1, "not permitted"))
        self.status(TID, OTHER)
        self.says(False)

    def test_linux_tid_a_process_is_alive_in_every_check(self):
        self.kill_says()
        self.status(TID, TID)
        self.says(True)

    def test_linux_tid_without_proc_keeps_the_old_answer(self):
        self.kill_says()
        self.says(True)                                   # no such file
        self.status(TID, "x")
        self.says(True)                                   # unreadable number
        (self.proc / str(TID) / "status").write_text("Name:\tx\n")
        self.says(True)                                   # no Tgid line

    def test_linux_tid_each_caller_keeps_its_permission_rule(self):
        self.kill_says(PermissionError(1, "not permitted"))
        self.status(TID, TID)
        got = {name: alive(TID) for name, alive in callers().items()}
        self.assertEqual(got, {"jobs": True, "webruns": False, "termrepos": True, "termguard": True, "termwait": False,
                               "reqclose": True, "in_flight": False, "not void": True, "proctree": False})
        self.assertIs(jobs.pid_alive(TID, expect="x"), False)

    def test_linux_tid_old_pane_host_is_gone_and_a_failed_ps_is_not(self):
        self.kill_says()
        looked = []
        self.status(TID, OTHER)
        self.assertIs(proctree.lives((TID, "start"), TAIL, lambda p: looked.append(p)), False)
        self.status(TID, TID)                             # a process, and `ps` gives nothing: could not look
        self.assertIsNone(proctree.lives((TID, "start"), TAIL, lambda p: looked.append(p)))
        self.assertEqual(looked, [TID])

    def test_linux_tid_number_taken_by_a_thread_while_ps_looked(self):
        self.kill_says()
        self.status(TID, TID)
        self.assertIs(proctree.lives((TID, "start"), TAIL, lambda p: self.status(TID, OTHER)), False)

    def test_linux_tid_no_bare_liveness_kill_left(self):
        bare = re.compile(r"os\.kill\(.+, *0\)")
        code = ROOT / "ccbridge"
        hits = [f"{p.relative_to(code).as_posix()}: {ln.strip()}" for p in sorted(code.glob("*.py")) + sorted((code / "macos").glob("*.py"))
                for ln in p.read_text(encoding="utf-8").splitlines() if bare.search(ln) and "`os.kill" not in ln]
        self.assertEqual(hits, ["proctree.py: os.kill(pid, 0)"])


class TestLinuxTidOnMac(Base):
    platform = "darwin"

    def test_linux_tid_rule_is_not_asked_on_macos(self):
        self.kill_says()
        self.status(TID, OTHER)
        self.assertIsNone(proctree.probe(TID))


@unittest.skipUnless(REAL_LINUX, "needs a Linux kernel")
class TestRealLinux(unittest.TestCase):
    def test_linux_tid_of_a_live_thread(self):
        stop, tid = threading.Event(), []
        ready = threading.Event()

        def run():
            tid.append(threading.get_native_id())
            ready.set()
            stop.wait(30)
        th = threading.Thread(target=run)
        th.start()
        try:
            self.assertTrue(ready.wait(10))
            os.kill(tid[0], 0)                            # the trap: the kernel answers for the thread
            self.assertIs(proctree.lives((tid[0], None), TAIL, lambda p: None), False)
            self.assertIsNone(proctree.lives((os.getpid(), None), TAIL, lambda p: None))
        finally:
            stop.set()
            th.join()

    def test_linux_tags_of_a_real_child(self):
        from test_linux_real import started
        tag = proctree.new_tag()
        # `cat` waits for its input; not python: `started` tells the child from this process by the program
        p = subprocess.Popen(["/bin/cat", "-", f"{proctree.TAG_VAR}={tag[::-1]}"], stdin=subprocess.PIPE,
                             env=proctree.tagged_env(os.environ, tag))
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdin.close()))
        started(p.pid, "/bin/cat")
        self.assertEqual(proctree.env_tags(p.pid) & {tag, tag[::-1]}, {tag})
        self.assertIn(tag, proctree.ps_table()[p.pid][3])
        self.assertTrue(proctree.kill_orphans(None, None, tag))
        self.assertEqual(p.wait(timeout=5), -9)

    def test_linux_boot_facts_of_this_machine(self):
        with mock.patch.dict(bootinfo._cache, {"ts": None, "at": None}):
            self.assertLess(0, bootinfo.boot_ts())
            self.assertLess(bootinfo.boot_ts(), time.time())
        self.assertIsNotNone(MEMORY_OK({})[0])


TAG, START = "0123456789abcdef" * 2, "Sat Dec 19 10:00:00 2026"


class TestLinuxLeftovers(Base):
    """The kill tags of /proc/<pid>/environ; `ps` is two plain listings (procps has no -E)."""

    def setUp(self):
        super().setUp()
        self.listings, self.asked = [], []

        def ps(cmd, until=None):
            self.asked.append(cmd)
            got = self.listings[min(len(self.asked), len(self.listings)) - 1]
            return got and {pid: (1, pid, start, text) for pid, (start, text) in got.items()}
        self.patch(proctree, "_ps", ps)

    def process(self, pid, env=b"", uid=None, state="S (sleeping)"):
        d = self.proc / str(pid)
        d.mkdir(exist_ok=True)
        uid = os.getuid() if uid is None else uid
        (d / "status").write_text(f"Name:\tx\nState:\t{state}\nTgid:\t{pid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "environ").write_bytes(env)

    def unreadable(self, pid, error):
        real = open

        def opens(path, *a, **k):
            if str(path) == f"{self.proc}/{pid}/environ":
                raise error
            return real(path, *a, **k)
        p = mock.patch.object(procenv, "open", opens, create=True)
        p.start()
        self.addCleanup(p.stop)

    def table(self, *listings):
        self.listings, self.asked = list(listings), []
        return proctree.ps_table()

    def test_linux_tags_from_the_environment_never_the_arguments(self):
        arg = TAG[::-1]
        self.process(50, f"A=1\0{proctree.TAG_VAR}={TAG}\0B=x {proctree.TAG_VAR}={arg}\0".encode())
        one = {50: (START, f"/usr/bin/python3 x {proctree.TAG_VAR}={arg}")}
        t = self.table(one)
        self.assertEqual(t, {50: (1, 50, START, frozenset({TAG}), "/usr/bin/python3")})
        self.assertNotIsInstance(t, proctree.Tagless)
        self.assertEqual(self.asked, [proctree.PS_NOENV] * 2)
        self.assertEqual(proctree.env_tags(50), {TAG})
        self.assertEqual(proctree.env_tags(51), frozenset())

    def test_linux_tags_need_the_same_process_before_and_after_the_read(self):
        self.process(50, f"{proctree.TAG_VAR}={TAG}\0".encode())
        one = {50: (START, "x"), 60: (START, "y")}
        self.process(60)
        t = self.table(one, {50: ("Sat Dec 19 10:00:09 2026", "x"), 60: one[60]})
        self.assertEqual(t[50][3], frozenset())                      # whose environment it was is not known
        self.assertIsInstance(t, proctree.Tagless)
        t = self.table(one, {60: one[60]})                           # ended meanwhile
        self.assertEqual(t[50][3], frozenset())
        self.assertNotIsInstance(t, proctree.Tagless)

    def test_linux_tags_failed_ps_is_could_not_look(self):
        self.process(50, f"{proctree.TAG_VAR}={TAG}\0".encode())
        self.assertIsNone(self.table(None))
        t = self.table({50: (START, "x")}, None)
        self.assertIsInstance(t, proctree.Tagless)
        self.assertEqual(t[50][3], frozenset())
        with mock.patch.object(proctree, "kill_found", lambda find, snapshot: snapshot()):
            one = {50: (START, "x")}
            for listings, looked in (([None], False), ([one, None], False), ([one], True)):
                self.listings, self.asked = listings, []
                self.assertIs(proctree.kill_orphans(None, None, TAG), looked)

    def test_linux_tags_hidden_environment_is_no_tag(self):
        """A non-dumpable process of ours: "(sd-pam)" (one per login) and ssh-agent always refuse."""
        for pid, text, error in ((50, "(sd-pam)", PermissionError(13, "denied")),
                                 (51, "/usr/bin/ssh-agent -s", PermissionError(1, "not permitted"))):
            self.process(pid)
            self.unreadable(pid, error)
            self.process(60, f"{proctree.TAG_VAR}={TAG}\0".encode())
            t = self.table({pid: (START, text), 60: (START, "x")})
            self.assertNotIsInstance(t, proctree.Tagless)
            self.assertEqual((t[pid][3], t[60][3]), (frozenset(), {TAG}))
            self.assertEqual(proctree.env_tags(pid), frozenset())

    def test_linux_tags_other_read_error_is_could_not_look(self):
        one = {50: (START, "x")}
        self.unreadable(50, OSError(5, "input/output error"))
        for what, kw, tagless in (("ours", {}, True), ("another user's", {"uid": os.getuid() + 1}, False),
                                  ("zombie", {"state": "Z (zombie)"}, False)):
            with self.subTest(what):
                self.process(50, **kw)
                t = self.table(one)
                self.assertEqual(t[50][3], frozenset())
                self.assertIs(isinstance(t, proctree.Tagless), tagless)
        (self.proc / "50" / "status").unlink()                       # gone
        self.assertNotIsInstance(self.table(one), proctree.Tagless)

    def test_linux_tags_empty_environment_is_no_tag(self):
        self.process(50)
        self.assertNotIsInstance(self.table({50: (START, "x")}), proctree.Tagless)

    def test_linux_pane_with_dead_unrecorded_host_starts(self):
        class Started(BaseException):
            pass

        def popen(argv, *a, **k):
            self.assertIn("ccbridge.ptyhost", [str(x) for x in argv])
            raise Started()
        dead = 2 ** 22 + 7                                            # past every pid of both systems
        self.listings = [{60: (START, "/usr/bin/x")}]
        self.process(60, b"PATH=/usr/bin\0")
        repo = self.tmp / "repo"
        repo.mkdir()
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")}):
            d = termsess.pane_dir("k", 0)
            ptyhost.write_json(str(d / "state.json"), {
                "state": "running", "host_pid": dead, "host_start": START, "child_pid": dead, "child_start": START,
                "tag": TAG, "repo": str(repo)})

            def start():
                with mock.patch.object(subprocess, "Popen", popen):
                    termsess.start("k", str(repo), 0, command=lambda *a, **k: {
                        "argv": ["/bin/sleep", "1"], "cwd": str(repo), "env": {}})
            with mock.patch.object(proctree, "ps_table", lambda until=None: None), \
                    self.assertRaisesRegex(termsess.TermError, "was not looked for"):
                start()                                               # could not look: still refused
            with self.assertRaises(Started):
                start()


class TestLinuxMidExec(Base):
    """An environ file is empty without an error while a program starts (exec): the tag must not be missed, and the
    rule that kills must not take it for "no environment"."""
    TAGGED = f"PATH=/bin\0{proctree.TAG_VAR}={TAG}\0".encode()

    def setUp(self):
        super().setUp()
        self.reads, self.files, self.now = [], {}, 0.0
        clock = mock.Mock(monotonic=lambda: self.now, sleep=self.sleep)
        self.patch(procenv, "time", clock)
        p = mock.patch.object(procenv, "open", self.opens, create=True)
        p.start()
        self.addCleanup(p.stop)

    def sleep(self, seconds):
        self.now += seconds

    def opens(self, path, *a, **k):
        pid, name = str(path).split("/")[-2:]
        if name == "environ" and int(pid) in self.files:
            self.reads.append(int(pid))
            left = self.files[int(pid)]
            got = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(got, Exception):
                raise got
            return io.BytesIO(got)
        return open(path, *a, **k)

    def process(self, pid, *reads, at=(0, 0), state="S", flags=0x400000):
        """`reads`: what each read of environ gives, the last one for ever; `at`: env_start, env_end."""
        d = self.proc / str(pid)
        d.mkdir(exist_ok=True)
        self.files[pid] = list(reads)
        (d / "status").write_text(f"State:\t{state}\nUid:\t{os.getuid()}\t{os.getuid()}\n")
        (d / "stat").write_text(f"{pid} (a) b) {state} 1 1 1 0 -1 {flags} " + "0 " * 40 + f"{at[0]} {at[1]} 0\n")

    def test_linux_mid_exec_first_read_empty_then_the_entries(self):
        for at in ((0, 0), (4096, 8192)):                      # recorded after / before the look at stat
            for empty in (1, 5):
                with self.subTest(at=at, empty=empty):
                    self.process(50, *[b""] * empty, self.TAGGED, at=at)
                    self.assertEqual(proctree.env_tags(50), {TAG})
                    self.process(50, *[b""] * empty, self.TAGGED, at=at)
                    self.assertIn(b"PATH=/bin", procenv.whole(50))

    def test_linux_mid_exec_in_a_table(self):
        self.process(50, b"", self.TAGGED)
        self.process(51, b"A=b\0")
        self.patch(proctree, "_ps", lambda cmd, until=None: {p: (1, p, START, "x") for p in (50, 51)})
        table = proctree.ps_table()
        self.assertEqual((table[50][3], table[51][3]), ({TAG}, frozenset()))
        self.assertEqual(self.reads.count(51), 1)

    def test_linux_mid_exec_really_no_environment(self):
        self.process(50, b"", at=(4096, 4096))
        self.assertEqual((procenv.environ(50), procenv.whole(50)), ([], []))
        self.assertLessEqual(self.now, 4 * procenv.STEP, "known after one more read, not after the whole limit")

    def test_linux_mid_exec_a_second_exec_meanwhile_is_not_sure(self):
        self.process(50, b"", at=(4096, 4096))
        places = iter(range(4096, 10 ** 9, 4096))              # every look finds a new address
        self.patch(procenv, "_place", lambda pid: next(places))
        self.assertIsNone(procenv.whole(50))

    def test_linux_mid_exec_stays_empty(self):
        self.process(50, b"")
        self.assertEqual(procenv.environ(50), [])
        self.assertIsNone(procenv.whole(50), "not certain: never \"no environment\"")
        self.assertLess(self.now, 2 * (procenv.AGAIN + 2 * procenv.STEP))

    def test_linux_mid_exec_not_for_a_zombie_or_a_kernel_thread(self):
        for k in ({"state": "Z"}, {"flags": 0x208040}):
            with self.subTest(k):
                self.process(50, b"", **k)
                self.assertEqual((procenv.environ(50), procenv.whole(50)), ([], None))
        self.assertEqual(self.now, 0)

    def test_linux_mid_exec_gone_or_unreadable_on_the_second_read(self):
        self.process(50, b"", FileNotFoundError(2, "gone"))
        self.assertEqual(procenv.environ(50), [])
        self.process(50, b"", OSError(5, "input/output error"))
        self.assertIsNone(procenv.environ(50), "could not look")
        self.process(50, b"", OSError(5, "input/output error"))
        self.assertIsNone(procenv.whole(50))

    def test_linux_mid_exec_many_empty_ones_share_one_limit(self):
        for pid in range(100, 500):
            self.process(pid, b"")
        self.process(500, *[b""] * 20, self.TAGGED)
        envs = procenv.environs(range(100, 501))
        self.assertEqual(sum(e == [] for e in envs.values()), 400)
        self.assertIn(b"PATH=/bin", envs[500])
        self.assertLess(self.now, procenv.AGAIN + 2 * procenv.STEP)


JOB_TAG, OTHER_START = "0f" * 16, "Sat Dec 19 10:00:09 2026"
VAR = proctree.TAG_VAR


class TestLinuxEnvironmentReaders(Base):
    """Who asked `ps -E`: our parent 50 (a shell), above it 40 (claude) and 30 (the pane's host), and other processes."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")})
        env.start()
        self.addCleanup(env.stop)
        for v in orch_ident._WORKER_VARS + (orch_ident.ENV,):
            os.environ.pop(v, None)
        self.addCleanup(orch_ident.forget)
        self.rows, self.runs, self.at = {}, 0, None        # at: (number of a run, what it and the later ones list)
        self.patch(subprocess, "run", self.ps)
        self.patch(os, "getppid", lambda: 50)
        self.patch(os, "getsid", lambda pid: 7)
        self.patch(os, "getpgid", lambda pid: 7)
        self.process(os.getpid(), 50, "python3 -m ccbridge watch", f"{VAR}={TAG}")
        self.process(50, 40, "/bin/zsh -c x", "HOME=/x", f"{VAR}={TAG}")
        self.process(40, 30, "claude", "HOME=/x", "CLAUDECODE=1", f"{VAR}={TAG}")
        self.process(30, 1, "python3 -m ccbridge.ptyhost /d", "HOME=/x")

    def ps(self, argv, **k):
        self.runs += 1
        rows = self.at[1] if self.at and self.runs >= self.at[0] else self.rows
        if "-E" in argv or rows is None:                   # procps: "unsupported SysV option"
            return subprocess.CompletedProcess(argv, 1, "", "error")
        return subprocess.CompletedProcess(argv, 0, "".join(
            f"{p} {pp} {p} {st} {cmd}\n" for p, (pp, st, cmd) in rows.items()), "")

    def process(self, pid, ppid, cmd, *env):
        self.rows[pid] = (ppid, START, cmd)
        d = self.proc / str(pid)
        d.mkdir(exist_ok=True)
        (d / "status").write_text(f"State:\tS (sleeping)\nTgid:\t{pid}\nUid:\t{os.getuid()}\t{os.getuid()}\n")
        (d / "environ").write_bytes(b"".join(x.encode() + b"\0" for x in env))
        (d / "cmdline").write_bytes(b"".join(x.encode() + b"\0" for x in cmd.split()))

    def unreadable(self, pid, error=OSError(5, "input/output error")):
        def opens(path, *a, **k):
            if str(path) == f"{self.proc}/{pid}/environ":
                raise error
            return open(path, *a, **k)
        return mock.patch.object(procenv, "open", opens, create=True)

    def test_linux_environment_readers_a_pane_gets_its_identity(self):
        self.assertIs(orch_ident.worker_above(TAG), False)
        self.assertIs(orch_ident.worker_above(), True)                # the tag is not this host's
        self.patch(orch_base, "_known_pane_hosts", lambda: {30: ("/d", TAG, START)})
        self.patch(watch_round, "table", proctree.ps_table)
        self.patch(orch_ident, "pane_of_dir", lambda d: ("repo/p1", "/repo"))
        orch_ident.forget()
        self.assertEqual(orch_ident.whoami(), ("repo/p1", "/repo", "pane"))

    def test_linux_environment_readers_a_worker_is_seen(self):
        for env in (f"{VAR}={TAG},{JOB_TAG}", f"{VAR}=short", "BEACON_RUN=r", "BEACON_WATCHDOG=1"):
            with self.subTest(env):
                self.process(40, 30, "claude", "HOME=/x", env)
                self.assertIs(orch_ident.worker_above(TAG), True)
        self.process(40, 30, "claude")                                # its runner is seen by the command line
        self.process(30, 1, "python3 -m ccbridge _runner /h/jobs/j1")
        self.assertIs(orch_ident.worker_above(TAG), True)

    def test_linux_environment_readers_arguments_never_count(self):
        text = f"BEACON_RUN=r {VAR}={JOB_TAG}"
        self.process(50, 40, f"/bin/zsh -c {text}", "HOME=/x", f"NOTE=a {text}")      # nor the inside of a value
        self.assertIs(orch_ident.worker_above(TAG), False)
        self.process(60, 1, f"/bin/x {text}", f"NOTE=a {text}")
        got = jobstray.attribute([{"pid": 60, "start": START}], tags={JOB_TAG: "J"})
        self.assertEqual(got[0]["attr"], ("none",))
        with mock.patch.object(stopall_bg.OS, "files", lambda self, pid: {}):
            osl = stopall_bg.OS()
            self.assertEqual([x["pid"] for x in stopall_bg.find_procs(osl.ps(), osl.ps(False))], [])

    def test_linux_environment_readers_above_us_fail_closed(self):
        with self.unreadable(40):
            self.assertIs(orch_ident.worker_above(TAG), True)
        with self.unreadable(40, PermissionError(13, "denied")):      # hidden: the residual, as on macOS
            self.assertIs(orch_ident.worker_above(TAG), False)
        self.process(60, 1, "/bin/x")
        with self.unreadable(60):                                     # not above us
            self.assertIs(orch_ident.worker_above(TAG), False)
        reused = dict(self.rows)
        reused[40] = (30, OTHER_START, "claude")
        for what, rows in (("reused", reused), ("ps failed", None)):
            for run in (2, 3):                                        # after the read; worker_above's own plain look
                with self.subTest(what, run=run):
                    self.runs, self.at = 0, (run, rows)
                    self.assertIs(orch_ident.worker_above(TAG), True)

    def test_linux_environment_readers_strays(self):
        self.process(60, 1, "/bin/a", "HOME=/x", f"{VAR}={JOB_TAG}")
        for pid in (61, 63, 64):
            self.process(pid, 1, "/bin/b", "HOME=/x")
        self.process(62, 1, "/bin/c")
        want = {60: ("job", "J"), 61: ("none",), 62: ("hidden",), 65: ("unknown",)}
        ents = [{"pid": p, "start": START} for p in want]
        jobstray.attribute(ents, tags={JOB_TAG: "J"})
        self.assertEqual({e["pid"]: e["attr"] for e in ents}, want)
        for error, attr in ((OSError(5, "input/output error"), "unknown"), (PermissionError(13, "denied"), "hidden")):
            with self.subTest(attr), self.unreadable(63, error):
                got = jobstray.attribute([{"pid": 63, "start": START}], tags={})
                self.assertEqual(got[0]["attr"], (attr,))

    def test_linux_environment_readers_stop_all(self):
        self.process(60, 1, "python3 train.py", "HOME=/x y", "API_TOKEN=s", f"{VAR}={JOB_TAG}")
        osl = stopall_bg.OS()
        self.patch(osl, "files", lambda pid: {})
        self.patch(stopall_bg, "osl", osl)
        found = [x for x in stopall_bg.find_procs(osl.ps(), osl.ps(False)) if x["pid"] == 60]
        self.assertEqual([(x["start"], x["argv"]) for x in found], [(START, ["python3", "train.py"])])
        self.assertEqual(found[0]["env"], {"HOME": "/x y", VAR: JOB_TAG})
        self.assertIsNone(osl.procargs(99))
        with self.unreadable(60):
            self.assertIsNone(osl.ps())                               # could not look, never "nothing runs"
            self.assertIn(60, osl.ps(False))


BTIME, HOST = 1797000000, 70


class TestLinuxSteadyStart(Base):
    """`ps` as procps computes it: lstart = btime + the process's start ticks (here: seconds after the boot)."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")})
        env.start()
        self.addCleanup(env.stop)
        (self.proc / "sys" / "kernel" / "random").mkdir(parents=True)
        (self.proc / "sys" / "kernel" / "random" / "boot_id").write_text("b\n")
        self.clock(0)
        self.up, self.runs, self.during = {HOST: 500}, 0, []
        self.patch(proctree, "_exists", lambda pid: pid in self.up)
        self.patch(subprocess, "run", self.ps)

    def clock(self, step):
        (self.proc / "stat").write_text(f"cpu 1\nbtime {BTIME + step}\n")

    def lstart(self, up):
        return time.strftime("%a %b %e %H:%M:%S %Y", time.localtime(bootinfo.btime() + up))

    def ps(self, argv, **k):
        self.runs += 1
        cols = argv[argv.index("-o") + 1].split(",")
        out = ""
        for pid, up in self.up.items():
            val = {"pid=": pid, "ppid=": 1, "pgid=": pid, "uid=": os.getuid(), "stat=": "S", "lstart=": self.lstart(up),
                   "command=": f"python3 {TAIL}"}
            out += " ".join(str(val[c]) for c in cols) + "\n"
        if self.during:
            self.clock(self.during.pop(0))
        return subprocess.CompletedProcess(argv, 0, out, "")

    readers = {
        "ps_table": lambda: proctree.ps_table()[HOST][2],
        "ancestry": lambda: proctree._ps(proctree.PS_NOENV)[HOST][2],
        "jobs": lambda: jobs.proc_start(HOST),
        "ptyhost": lambda: ptyhost.proc_info(HOST)[0],
        "jobstray": lambda: {p: st for p, st, _c in jobstray.orphans(0)}[HOST],
    }

    def test_linux_steady_start_in_every_reader(self):
        self.assertEqual(self.readers["jobs"](), " ".join(self.lstart(500).split()))      # the first look of this boot
        for name, start in self.readers.items():
            with self.subTest(name):
                self.clock(0)
                before = start()
                for step in (420, -420, 7 * 3600, 1):
                    self.clock(step)
                    self.assertEqual(start(), before)
                self.up[HOST] += 1                                    # its number belongs to another process now
                self.assertNotEqual(start(), before)
                self.up[HOST] -= 1

    def test_linux_steady_start_the_first_ps_of_a_boot_keeps_its_btime(self):
        for name, start in self.readers.items():
            with self.subTest(name):
                (self.tmp / "home" / "boot.json").unlink() if (self.tmp / "home" / "boot.json").exists() else None
                self.clock(0)
                before = start()                                      # nothing asked for the boot time before it
                self.clock(420)
                self.assertEqual(start(), before)

    def test_linux_steady_start_old_pane_host_still_lives(self):
        host = (HOST, ptyhost.proc_info(HOST)[0])
        self.clock(420)
        self.assertIs(proctree.lives(host, TAIL, ptyhost.proc_info), True)
        self.up[HOST] = 900
        self.assertIs(proctree.lives(host, TAIL, ptyhost.proc_info), False)

    def test_linux_steady_start_clock_moves_during_ps(self):
        before = ptyhost.proc_info(HOST)[0]
        self.runs, self.during = 0, [420]
        self.assertEqual(ptyhost.proc_info(HOST)[0], before)
        self.assertEqual(self.runs, 2)                                # looked again, once
        self.runs, self.during = 0, [60, 120, 180]
        ptyhost.proc_info(HOST)
        self.assertEqual(self.runs, 2)

    def test_linux_steady_start_without_a_step_is_the_text_of_ps(self):
        for text in ("Sat Dec 19 10:00:00 2026", "not a date at all"):
            got, fix = proctree.steady(lambda: 7)
            self.assertEqual((got, fix(text.split())), (7, text))
        self.clock(420)
        self.assertEqual(proctree.steady(lambda: 7)[1]("not a date at all".split()), "not a date at all")

    def test_linux_steady_start_unreadable_facts_shift_nothing(self):
        ptyhost.proc_info(HOST)
        self.clock(420)
        text = " ".join(self.lstart(500).split())
        (self.tmp / "home" / "boot.json").write_text("{broken")
        self.assertEqual(ptyhost.proc_info(HOST)[0], text)
        with mock.patch.object(bootinfo, "btime", lambda: None):
            self.assertEqual(proctree.steady(lambda: 7)[1](text.split()), text)

    def stopped(self, up, started):
        """What `ccbridge stop` would kill of one orphan in the job's dir: `up` s after the boot, job at `started`."""
        self.up, hit = {HOST: up}, []
        job = SimpleNamespace(id="j", meta={"cwd": str(self.tmp / "w"), "started_ts": started, "kill_tag": "ab" * 16},
                              p=lambda n: self.tmp / n, update=lambda **k: None)

        def table(*a):
            return {p: (1, p, st, "") for p, st, _c in jobstray.orphans(0)}

        def kill_found(find):
            now = table()
            hit.extend(find(now))
            return [(p, now[p][2], "") for p in find(now)]
        with mock.patch.object(jobstray, "cwds", lambda pids=(): {p: str(self.tmp / "w") for p in pids}), \
                mock.patch.object(jobstray, "_other_job_dirs", lambda d: []), \
                mock.patch.object(jobstray, "OWN", ()), \
                mock.patch.object(proctree, "ps_table", table), \
                mock.patch.object(proctree, "kill_found", kill_found):
            lines = jobkill.sweep(job, {}, why="ccbridge stop")
        self.assertNotIn("failed", " ".join(lines))
        return sorted(set(hit))         # the fake process stays: every look finds it

    def test_linux_steady_start_stop_spares_an_older_daemon(self):
        (self.tmp / "w").mkdir()
        (self.proc / str(HOST)).mkdir()
        (self.proc / str(HOST) / "environ").write_bytes(b"")          # it shed its environment (`jobstray._shed`)
        (self.proc / str(HOST) / "stat").write_text(f"{HOST} (x) S " + "1 " * 46 + "4096 4096 0\n")      # env_start, env_end
        self.assertEqual(self.stopped(4000, BTIME + 3600), [HOST], "no step: a stray of the job")
        self.assertEqual(self.stopped(2400, BTIME + 3600), [], "no step: older than the job")
        self.clock(-1800)                                             # set back before the job began
        self.assertEqual(self.stopped(2400, BTIME - 1800 + 3600), [], "20 min older than the job")
        self.assertEqual(self.stopped(4000, BTIME - 1800 + 3600), [HOST], "began during the job")
        self.assertEqual(self.stopped(2400, BTIME + 3600), [], "set back during the job")
        self.clock(1800)                                              # forward: may miss a stray, takes nothing older
        self.assertEqual(self.stopped(2400, BTIME + 1800 + 3600), [])
        self.assertEqual(self.stopped(2400, BTIME + 3600), [], "forward during the job")

    def test_linux_steady_start_inside_the_boot_json_lock(self):
        """A `ps` in `update`'s fn, with no btime kept: it must not wait for the lock its own thread holds."""
        seen = []
        look = lambda d: seen.append(ptyhost.proc_info(HOST))         # noqa: E731
        th = threading.Thread(target=lambda: bootinfo.update(look), daemon=True)
        th.start()
        th.join(10)
        self.assertFalse(th.is_alive())
        self.assertEqual(len(seen), 1)
        self.assertNotIn("linux_boot", bootinfo.read())
        ptyhost.proc_info(HOST)
        self.assertEqual(bootinfo.read()["linux_boot"], {"boot_id": "b", "btime": float(BTIME)})

    def stat_file(self, pid, ticks, state="S", tgid=None):
        self.status(pid, pid if tgid is None else tgid)
        (self.proc / str(pid) / "stat").write_text(f"{pid} (a) b) {state} " + "1 " * 18 + f"{ticks} 0\n")

    def test_linux_round_start_is_the_one_ps_shows(self):
        """The watch round's check of a `ps` row without a `ps`, also after a step of the clock."""
        tick, at = os.sysconf("SC_CLK_TCK"), BTIME + 10 ** 6
        self.stat_file(HOST, 500 * tick + tick // 2)
        start = ptyhost.proc_info(HOST)[0]
        for step in (0, 420, -421, 7 * 3600 + 1):
            with self.subTest(step):
                self.clock(step)
                self.assertEqual(watch_round.kernel_start(HOST), BTIME + step + 500.5)
                self.assertIs(watch_round.same(HOST, start, at), True)
                self.stat_file(HOST, 501 * tick)                       # its number belongs to another process now
                self.assertIs(watch_round.same(HOST, start, at), False)
                self.stat_file(HOST, 500 * tick + tick // 2)
        self.clock(0)
        self.assertIs(watch_round.same(HOST, start, BTIME + 400), False, "it started after that look")

    def test_linux_round_start_gone_zombie_thread_unreadable(self):
        self.stat_file(HOST, 500)
        self.stat_file(TID, 500, tgid=OTHER)
        self.assertIs(watch_round.kernel_start(TID), False)
        self.assertIs(watch_round.kernel_start(HOST + 1), False)
        self.stat_file(HOST, 500, state="Z")
        self.assertIs(watch_round.kernel_start(HOST), False)
        self.stat_file(HOST, "x")
        self.assertIsNone(watch_round.kernel_start(HOST))
        self.stat_file(HOST, 500)
        (self.proc / "stat").unlink()                                  # no btime: `ps` is asked
        self.assertIsNone(watch_round.kernel_start(HOST))

    def test_linux_steady_start_a_dry_run_records_no_btime(self):
        with bootinfo.writes_nothing():
            ptyhost.proc_info(HOST)
            self.assertFalse(bootinfo.path().exists())
            with bootinfo.writes_nothing():
                pass
            ptyhost.proc_info(HOST)                                    # the inner one's end ends only itself
            self.assertFalse(bootinfo.path().exists())
        ptyhost.proc_info(HOST)
        self.assertEqual(bootinfo.read()["linux_boot"]["btime"], BTIME)


class TestNotUtf8(Base):
    def test_a_folder_name_that_is_not_utf8_has_every_key(self):
        """Linux file names are bytes; Python gives the others as surrogates, which a plain .encode() refuses."""
        name, plain = os.fsdecode(b"caf\xe9"), "caf"
        repo = str(self.tmp / name)
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")}):
            termsess.term_dir().mkdir(parents=True, exist_ok=True)
            for what, key in {"waiting marker": eureka_guard._marker, "log": logs.repo_key,
                              "request": lambda r: orch_reqs.req_key("idea", r, None, "q", "b"),
                              "pane": lambda r: termsess.pane_path(r, 1),
                              "pane, listed": lambda r: termrepos.pane_dir_path(r, 1)}.items():
                with self.subTest(what):
                    self.assertNotEqual(key(repo), key(str(self.tmp / plain)))
            with termclose._close_lock(repo):
                pass

    def test_a_folder_name_that_is_not_utf8_is_written_and_read_back(self):
        name = os.fsdecode(b"caf\xe9")
        repo, me = str(self.tmp.resolve() / name), name + "/p1"
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")}):
            eureka_guard.mark_waiting(repo, "t1")
            self.assertEqual(jobs.read_json(eureka_guard._marker(repo))["repo"], repo)
            eureka_store.create_req({"id": "REQ-1", "repo": repo})
            self.assertEqual(jobs.read_json(eureka_store.req_dir("REQ-1") / "req.json")["repo"], repo)
            self.assertNotEqual(watch_cursor.File(me, "c").path, watch_cursor.File("caf/p1", "c").path)
            self.assertNotEqual(eureka_ids.slug(me), eureka_ids.slug(os.fsdecode(b"caf\xe8") + "/p1"))
            # one such name in a message hides it neither from that pane nor from one with an ordinary accent
            orch_comm.append("app:x", [me, "caf\u00e9/p1"], "hello \u2713")
            for who in (me, "caf\u00e9/p1"):
                got, _ = orch_comm.Reader(who).since(None)
                self.assertEqual([(m["to"], m["text"]) for m in got], [([me, "caf\u00e9/p1"], "hello \u2713")])

    def test_a_task_of_such_a_folder_is_refused_and_nothing_is_left(self):
        """Half a task (task.json, then an error at the first line with the name) is open and on no page of the board."""
        odd = str(self.tmp.resolve() / os.fsdecode(b"caf\xe9"))
        link = self.tmp / "link"
        calls = {"task": lambda: tasks.new_task("x", owner="unknown", repo=odd),
                 "inside it": lambda: tasks.new_task("x", owner="unknown", repo=odd + "/sub"),
                 "title": lambda: tasks.new_task(os.path.basename(odd), owner="unknown", repo=str(self.tmp)),
                 "task new": lambda: orch_tasks.create_task(config.load(), odd, "x", "spec", "- [ ] P1: x"),
                 "plan new": lambda: orch_plans.create_plan(config.load(), "x", "- [ ] P1: x", workdir=odd)}
        os.symlink(odd, link)                    # APFS has no such folder, but takes the name as a link's target
        calls["a link to it"] = lambda: tasks.new_task("x", owner="unknown", repo=str(link))
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")}), \
                mock.patch.object(orch_tasks, "refuse_inside_worker"), \
                mock.patch.object(orch_plans, "refuse_inside_worker"), \
                mock.patch.object(orch_plans, "beacon_paths", return_value=("/b", "/p")), \
                mock.patch.object(orch_tasks, "beacon_paths", return_value=("/b", "/p")), \
                mock.patch.object(worktree, "git", side_effect=AssertionError("git was asked")):
            for what, call in calls.items():
                with self.subTest(what):
                    with self.assertRaisesRegex(orch_base.OrchestratorError, r"not UTF-8: .*caf\\udce9"):
                        call()
                    self.assertFalse(config.tasks_dir().exists() and list(config.tasks_dir().iterdir()))
            t = tasks.new_task("caf\u00e9", owner="unknown", repo=str(self.tmp / "caf\u00e9"))      # an ordinary accent
            self.assertEqual([x.id for x in tasks.all_tasks()], [t.id])

    def test_a_file_that_could_be_written_before_stays_the_same(self):
        obj = {"a": "\u00e9 \u2713 \U0001f600 \\ \" \n \x7f \u2028", "b": [1, None, {"\u00e9": 1.5}]}
        jobs.write_json(self.tmp / "x.json", obj)
        self.assertEqual((self.tmp / "x.json").read_bytes(),
                         (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        bad = dict(obj, a=obj["a"] + "\\" + os.fsdecode(b"\xe9"))        # a backslash just before the escape
        jobs.write_json(self.tmp / "x.json", bad)
        self.assertEqual(jobs.read_json(self.tmp / "x.json"), bad)


class TestLinuxSteadyStartOnMac(Base):
    platform = "darwin"

    def test_linux_steady_start_macos_reads_nothing_more(self):
        with mock.patch.object(bootinfo, "_proc", side_effect=AssertionError("read on macOS")):
            got, fix = proctree.steady(lambda: 7)
            self.assertEqual((bootinfo.clock_shift(), bootinfo.wall(5.5), bootinfo.wall(None)), (0, 5.5, None))
        self.assertEqual((got, fix(["Sat", "Dec", "19"])), (7, "Sat Dec 19"))


SECRET = "ab" * 32
URL = f"http://127.0.0.1:9141/#/terminal?k={SECRET}&x=\"'"
FAKE_XDG = r"""#!/bin/sh
out="$(dirname "$0")"
printf '%s\n' "$#" "$1" > "$out/argv"
cat "$1" > "$out/page"
ls -ln "$1" | cut -c1-10 > "$out/mode"
env > "$out/env"
"""


class TestLinuxOpenUrl(Base):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home"), "DISPLAY": ":0",
                                           "PATH": f"{self.bin}:/usr/bin:/bin"})
        env.start()
        self.addCleanup(env.stop)
        self.patch(cli_term, "PAGE_S", 5.0)
        self.slept = []
        self.patch(cli_term, "_sleep", self.slept.append)
        self.patch(cli_term.boardproof, "host", lambda port, v6=False: "127.0.0.1")     # no board runs here

    def xdg(self, text=FAKE_XDG):
        (self.bin / "xdg-open").write_text(text)
        (self.bin / "xdg-open").chmod(0o755)

    def pages(self):
        return list((self.tmp / "home" / "term" / cli_term.PAGE_DIR).glob("*"))

    def got(self, name):
        return (self.bin / name).read_text()

    def test_linux_open_url_by_a_private_page(self):
        self.xdg()
        self.assertIsNone(cli_term.open_in_browser(URL))
        n, path = self.got("argv").splitlines()
        self.assertEqual(n, "1")
        self.assertNotIn(SECRET, path)
        self.assertNotIn(SECRET, self.got("env"))
        self.assertEqual(self.got("mode").strip(), "-rw-------")
        d = Path(path).parent
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        self.assertEqual(d.parent, self.tmp / "home" / "term")
        m = re.search(r'http-equiv="refresh" content="0;url=([^"]*)"', self.got("page"))
        self.assertEqual(html.unescape(m.group(1)), URL)

    def test_linux_open_url_page_stays_for_the_browser_then_goes(self):
        self.xdg()                                        # returns at once, as when a browser already runs
        seen = []
        self.patch(cli_term, "_sleep", lambda s: seen.append((s, len(self.pages()))))
        self.assertIsNone(cli_term.open_in_browser(URL))
        self.assertEqual(len(seen), 1)
        self.assertGreater(seen[0][0], 0)
        self.assertEqual(seen[0][1], 1)
        self.assertEqual(self.pages(), [])

    def test_linux_open_url_xdg_open_that_became_the_browser(self):
        self.patch(cli_term, "PAGE_S", 0.2)
        p = mock.Mock(**{"wait.side_effect": subprocess.TimeoutExpired("xdg-open", 0.2)})
        self.xdg()
        with mock.patch.object(subprocess, "Popen", return_value=p):
            self.assertIsNone(cli_term.open_in_browser(URL))
        p.kill.assert_not_called()
        self.assertEqual(self.pages(), [])

    def test_linux_open_url_page_removed_when_it_fails_or_is_interrupted(self):
        self.xdg("#!/bin/sh\nexit 3\n")
        self.assertEqual(cli_term.open_in_browser(URL), "xdg-open exit 3")
        self.assertEqual(self.pages(), [])
        with mock.patch.object(subprocess, "Popen", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            cli_term.open_in_browser(URL)
        self.assertEqual(self.pages(), [])

    def test_linux_open_url_removes_pages_a_killed_command_left(self):
        self.xdg()
        d = termauth.term_dir() / cli_term.PAGE_DIR
        d.mkdir()
        for name, age in (("old.html", 3600), ("new.html", 1)):      # new: another command's, still being read
            (d / name).write_text("x")
            os.utime(d / name, (time.time() - age,) * 2)
        self.assertIsNone(cli_term.open_in_browser(URL))
        self.assertEqual([p.name for p in self.pages()], ["new.html"])

    def term_open(self):
        out = io.StringIO()
        args = mock.Mock(port=9141, print=False, rotate=False)
        with mock.patch.object(cli_term.orchestrator, "refuse_inside_worker"), \
                mock.patch.object(cli_term, "in_session", lambda: False), contextlib.redirect_stdout(out):
            return cli_term.term_open(args), out.getvalue()

    def test_linux_open_url_says_it_waits_and_what_to_do(self):
        self.xdg()
        for hidden, todo in ((False, "open the URL above yourself"),
                             (True, "run `ccbridge term open` in your own shell")):
            out, before = io.StringIO(), []
            self.patch(cli_term, "_sleep", lambda s: before.append(out.getvalue()))
            args = mock.Mock(port=9141, print=False, rotate=False)
            with mock.patch.object(cli_term.orchestrator, "refuse_inside_worker"), \
                    mock.patch.object(cli_term, "in_session", lambda: hidden), contextlib.redirect_stdout(out):
                self.assertEqual(cli_term.term_open(args), 0)
            says = before[0].splitlines()[1:]                         # said before the wait, after the URL's line
            self.assertEqual(says, [f'waiting up to 5 s for the browser to read the login page; if it shows "file not '
                                    f'found", {todo}'])
            self.assertEqual("k=" in out.getvalue(), not hidden)

    def test_linux_open_url_without_xdg_open_or_display(self):
        with mock.patch.object(cli_term.shutil, "which", lambda name: None):
            rc, text = self.term_open()
        self.assertEqual(rc, 1)
        self.assertIn("could not open the browser (no xdg-open): open the URL above yourself", text)
        self.xdg()
        with mock.patch.dict(os.environ):
            os.environ.pop("DISPLAY")
            os.environ.pop("WAYLAND_DISPLAY", None)
            rc, text = self.term_open()
            self.assertEqual(rc, 1)
            self.assertIn("(no display)", text)
            self.assertFalse((self.bin / "argv").exists())
            self.assertEqual(self.pages(), [])
            os.environ["WAYLAND_DISPLAY"] = "wayland-0"
            self.assertEqual(self.term_open()[0], 0)


    def test_linux_browser_env_has_no_tag_and_no_wiring(self):
        from ccbridge import ledgerio, termlaunch
        drop = set(termlaunch.MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS + orch_ident._WORKER_VARS
                   + (orch_ident.ENV, proctree.TAG_VAR, ptyhost.HOST_TAG_VAR))
        keep = {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0", "XAUTHORITY": "/h/.Xauthority", "LANG": "vi_VN.UTF-8",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus", "XDG_RUNTIME_DIR": "/run/user/1000",
                "XDG_CURRENT_DESKTOP": "XFCE", "XDG_DATA_DIRS": "/usr/share", "BROWSER": "firefox", "HOME": "/h"}
        self.xdg()
        with mock.patch.dict(os.environ, {**keep, **{k: "ab" * 16 for k in drop},
                                          "PYTHONPATH": f"{ROOT}{os.pathsep}/h/py"}):
            self.assertIsNone(cli_term.open_in_browser(URL))
            self.assertIn(proctree.TAG_VAR, os.environ, "only the browser's copy is cleaned")
            path = os.environ["PATH"]
        got = dict(ln.split("=", 1) for ln in self.got("env").splitlines() if "=" in ln)
        self.assertEqual(drop & set(got), set())
        self.assertEqual({k: got.get(k) for k in keep}, keep)
        self.assertEqual((got["PATH"], got["PYTHONPATH"]), (path, "/h/py"))


class TestLinuxOpenUrlOnMac(Base):
    platform = "darwin"

    def test_linux_browser_env_is_not_asked_on_macos(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(cli_term.subprocess, "run", return_value=done) as run, \
                mock.patch.object(cli_term, "browser_env", side_effect=AssertionError("Linux only")):
            self.assertIsNone(cli_term.open_in_browser("http://x/#k"))
        self.assertNotIn("env", run.call_args[1])

    def test_linux_open_url_macos_still_uses_osascript_stdin(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(cli_term.subprocess, "run", return_value=done) as run:
            self.assertIsNone(cli_term.open_in_browser("http://x/#k"))
        self.assertEqual(run.call_args[0][0], ["osascript", "-"])
        self.assertEqual(run.call_args[1]["input"], 'open location "http://x/#k"\n')


def meminfo(avail, stotal, sfree, total=8000000):
    return (f"MemTotal:        {total} kB\nMemFree:          100000 kB\nMemAvailable:    {avail} kB\n"
            f"SwapCached:            0 kB\nSwapTotal:       {stotal} kB\nSwapFree:        {sfree} kB\n"
            "HugePages_Total:       0\n")


class TestLinuxBoot(Base):
    def setUp(self):
        super().setUp()
        self.patch(bootinfo, "_cache", {"ts": None, "at": None})

        def no_command(*a, **k):
            raise AssertionError(f"no sysctl on Linux: {a}")
        self.patch(bootinfo, "_run", no_command)
        self.patch(bootinfo, "_sysctl_boottime", no_command)

    def stepped(self, btime, boot_id="11111111-2222-3333-4444-555555555555"):
        """boot_ts() of another process (no cache) once the kernel says `btime` and `boot_id`."""
        (self.proc / "stat").write_text(f"btime {btime}\n")
        f = self.proc / "sys" / "kernel" / "random" / "boot_id"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(boot_id + "\n")
        bootinfo._cache.update(ts=None, at=None)
        return bootinfo.boot_ts()

    def home(self):
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")})
        env.start()
        self.addCleanup(env.stop)
        return self.tmp / "home" / "boot.json"

    def test_linux_boot_ts_survives_a_clock_step(self):
        self.home()
        self.patch(bootinfo, "_run", lambda *a, **k: None)           # no `last`
        first = self.stepped(1797000000)
        recover._first_sight({}, first, first + 60)
        for step in (600, -600):
            self.assertEqual(self.stepped(1797000000 + step), first)
        self.assertIsNotNone(recover._mine(bootinfo.read(), bootinfo.boot_ts()))
        self.assertIs(bootinfo.loop_guard({})[0], False)
        self.assertEqual(self.stepped(1797009000, "another-boot"), 1797009000.0)
        self.assertEqual(self.stepped(1797009900, "another-boot"), 1797009000.0)
        self.assertEqual(len(bootinfo.read()["boots"]), 1, "the rest of boot.json stays")

    def went_back(self):
        """The boot's first command ran while the clock was 7 h ahead; it is right again. -> (boot_ts, boot by the
        right clock, now)."""
        self.home()
        now = int(time.time())
        first = self.stepped(now - 600 + 7 * 3600)
        self.assertEqual(self.stepped(now - 600), first)              # the boot's name stays
        return first, now - 600, now

    def test_linux_boot_hold_counts_after_the_clock_went_back(self):
        first, true, now = self.went_back()
        self.assertEqual(bootinfo.wall(first), true)
        termrestore.hold("ve")
        self.assertTrue(termrestore.status()["held"])
        self.assertIn("held", recover.hold_state(bootinfo.read(), first, now)[0])
        bootinfo.update(lambda d: d.update(held=None, hold_until=now + 60))
        self.assertEqual(termrestore.status()["hold_until"], now + 60)
        self.assertIn("hold window", recover.hold_state(bootinfo.read(), first, now)[0])
        recover._first_sight({}, first, now)
        self.assertEqual(bootinfo.read()["hold_until"], now + 60)     # kept, no new window
        bootinfo.update(lambda d: d.update(go={"by": "ve", "ts": now}))
        self.assertIsNotNone(recover.hold_state(bootinfo.read(), first, now)[1])
        old = {"by": "ve", "ts": true - 5}                            # another boot's
        bootinfo.update(lambda d: d.update(go=old, held=old, hold_until=true - 5))
        self.assertEqual(recover.hold_state(bootinfo.read(), first, now), (None, None))
        self.assertIsNone(termrestore.status()["held"])

    def test_linux_boot_crash_after_the_clock_went_back_is_not_the_restart(self):
        first, true, now = self.went_back()
        host = {"started": now - 60, "state": "running"}
        pane = {"key": "k", "pane": 1, "repo": str(self.tmp)}
        with mock.patch.object(termsess, "read_state", lambda d: host), \
                mock.patch.object(termsess, "_lives", lambda h, d: False):
            self.assertEqual(termrestore.classify(pane, first)[0], "skipped")
            host["started"] = true - 60
            self.assertEqual(termrestore.classify(pane, first)[0], "pending")
        job = SimpleNamespace(id="j", status=lambda m: "lost",
                              meta={"kind": "claude", "status": "running", "started_ts": now - 60})
        with mock.patch.object(jobs, "all_jobs", lambda: [job]), \
                mock.patch.object(recover_jobs.tasks, "all_tasks", lambda: []):
            self.assertEqual(recover_jobs.collect(first, {})[0], [])
            job.meta["started_ts"] = true - 60
            self.assertEqual([c["job"] for c in recover_jobs.collect(first, {})[0]], [job])
        plan = SimpleNamespace(data={"mode": "plan"}, status=lambda: "open")
        with mock.patch.object(orch_owner, "derived_owner", lambda t: ("app:x", "")), \
                mock.patch.object(orch_owner.orch_ident, "valid", lambda o: True), \
                mock.patch.object(orch_owner, "last_seen", lambda o, t, seen: now - 60):
            self.assertIn("alive", orch_owner.orphaned(plan, now, first, {})[1])

    def test_linux_boot_ts_another_process_was_first(self):
        path = self.home()
        path.parent.mkdir()
        real = bootinfo.update

        def late(fn):                                                 # written between our look and our lock
            path.write_text(json.dumps({"linux_boot": {"boot_id": "b", "btime": 5.0}}))
            return real(fn)
        with mock.patch.object(bootinfo, "update", late):
            self.assertEqual(self.stepped(1797000000, "b"), 5.0)

    def test_linux_boot_ts_without_boot_id_or_boot_json_is_btime(self):
        path = self.home()
        self.assertEqual(self.stepped(1797000000, ""), 1797000000.0)
        self.assertFalse(path.exists())
        path.parent.mkdir()
        for text in ("{broken", "[]"):                                # damaged: today's answer, and never written over
            path.write_text(text)
            self.assertEqual(self.stepped(1797000600), 1797000600.0)
            self.assertEqual(path.read_text(), text)
        path.unlink()
        with mock.patch.object(bootinfo.jobs, "write_json", side_effect=PermissionError(13, "read-only")):
            self.assertEqual(self.stepped(1797000700), 1797000700.0)

    def mem(self, *a, cfg=None):
        (self.proc / "meminfo").write_text(meminfo(*a))
        return MEMORY_OK(cfg or {})

    def test_linux_boot_ts_from_btime(self):
        (self.proc / "stat").write_text("cpu  1 2 3\nintr 5 btime 7\nctxt 9\nbtime 1797000000\nprocesses 4\n")
        self.assertEqual(bootinfo.boot_ts(), 1797000000.0)
        (self.proc / "stat").unlink()
        self.assertEqual(bootinfo.boot_ts(), 1797000000.0)           # cached

    def test_linux_boot_ts_unreadable_is_none_and_not_cached(self):
        self.assertIsNone(bootinfo.boot_ts())
        for text in ("cpu 1\n", "btime x\n", "btime 0\n"):
            (self.proc / "stat").write_text(text)
            self.assertIsNone(bootinfo.boot_ts())
        (self.proc / "stat").write_text("btime 1797000000\n")
        self.assertEqual(bootinfo.boot_ts(), 1797000000.0)

    def test_linux_boot_memory_low_only_when_both_are_low(self):
        self.assertEqual(self.mem(800000, 4000000, 1024000), (False, "swap free 1000 MB, memory free 10% "
                                                                     "(< 2048 MB and < 15%)"))
        self.assertIs(self.mem(800000, 4000000, 3000000)[0], True)
        self.assertIs(self.mem(4000000, 4000000, 0)[0], True)
        self.assertIs(self.mem(800000, 4000000, 1024000, cfg={"boot_mem_free_min_pct": 5})[0], True)

    def test_linux_boot_memory_without_swap_decides_alone(self):
        self.assertEqual(self.mem(4000000, 0, 0), (True, "no swap, memory free 50%"))
        self.assertEqual(self.mem(800000, 0, 0), (False, "no swap, memory free 10% (< 15%)"))

    def test_linux_boot_memory_unreadable_is_no_information(self):
        self.assertIsNone(MEMORY_OK({})[0])
        whole = meminfo(4000000, 0, 0)
        for key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            (self.proc / "meminfo").write_text(re.sub(rf"(?m)^{key}:.*\n", "", whole))
            self.assertIsNone(MEMORY_OK({})[0], key)


if __name__ == "__main__":
    unittest.main()
