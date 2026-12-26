# -*- coding: utf-8 -*-
"""Closing ccbridge's Terminal windows, against a fake Terminal (no osascript, no real window)."""
import io
import os
import re
import shutil
import signal
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ccbridge import cli, jobs, view  # noqa: E402
from ccbridge.macos import windows  # noqa: E402

DENIED = "execution error: Not authorized to send Apple events to Terminal. (-1743)"


class FakeTerminal:
    """Stands in for `windows.osascript`: answers the three scripts windows.py sends."""

    def __init__(self, tabs, histories=None, denied=False, busy_polls=0):
        self.tabs = tabs                      # dicts: window, tabs, tty, busy, nproc
        self.histories = histories or {}
        self.denied = denied
        self.busy_polls = busy_polls          # CLOSE answers "busy" this many times first
        self.closed, self.calls = [], []

    def __call__(self, script, timeout=20):
        self.calls.append(script)
        if self.denied:
            return False, "", windows.explain(DENIED)
        if script == windows.LIST_TABS:
            return True, "\n".join(f"{t['window']}\t{t['tabs']}\t{t['tty']}\t{str(t['busy']).lower()}\t{t['nproc']}"
                                   for t in self.tabs), ""
        wid = int(re.search(r"window id (\d+)", script).group(1))
        tty = re.search(r'is not "([^"]+)"', script).group(1)
        mine = [t for t in self.tabs if t["window"] == wid]
        if "history of" in script:
            return True, (self.histories.get(wid, "") if mine and mine[0]["tty"] == tty else ""), ""
        if not mine:
            return True, "gone", ""
        t = mine[0]
        if t["tabs"] != 1:
            return True, "tabs", ""
        if t["tty"] != tty:
            return True, "other", ""
        if t["busy"] or self.busy_polls > 0:
            self.busy_polls -= 1
            return True, "busy", ""
        self.tabs.remove(t)
        self.closed.append(wid)
        return True, "closed", ""


def tab(window, tty, busy=False, nproc=2, tabs=1):
    return {"window": window, "tty": tty, "busy": busy, "nproc": nproc, "tabs": tabs}


class WinBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-win-"))
        self.old_home = os.environ.get("CCBRIDGE_HOME")
        os.environ["CCBRIDGE_HOME"] = str(self.tmp / "home")
        self.jobs_dir = os.path.abspath(str(self.tmp / "home" / "jobs"))
        # job status as recorded (no runner process in these tests)
        p = mock.patch.object(jobs.Job, "status", lambda self: self.meta.get("status", "unknown"))
        p.start()
        self.addCleanup(p.stop)
        for target, value in ((windows, "supported"), (windows, "in_terminal")):
            q = mock.patch.object(target, value, lambda: True)
            q.start()
            self.addCleanup(q.stop)
        self.spawned = []
        s = mock.patch.object(windows, "_spawn_detached", self.spawned.append)
        s.start()
        self.addCleanup(s.stop)

    def tearDown(self):
        if self.old_home is None:
            os.environ.pop("CCBRIDGE_HOME", None)
        else:
            os.environ["CCBRIDGE_HOME"] = self.old_home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def job(self, title, status):
        j = jobs.new_job(title, "claude", cwd=str(self.tmp))
        j.update(status=status)
        return j

    def fake(self, term):
        p = mock.patch.object(windows, "osascript", term)
        p.start()
        self.addCleanup(p.stop)
        return term


class TestAutoClose(WinBase):
    def test_window_script_closes_itself_after_the_view(self):
        j = self.job("a", "running")
        s = view.window_script(j)
        v = s.index(f"-m ccbridge view {j.id} --follow")
        c = s.index(f'-m ccbridge _window close --job {j.id} --tty "$(tty)" || {{')
        self.assertLess(v, c)
        self.assertIn("read -r _", s[c:])          # only when the job still runs (view interrupted)
        plain = view.window_script(j, autoclose=False)
        self.assertNotIn("_window", plain)
        self.assertIn("read -r _", plain)

    def test_ended_job_hands_its_own_window_to_the_closer(self):
        for status in ("done", "stopped", "failed", "needs_human", "ended", "lost"):
            self.spawned.clear()
            j = self.job("a", status)
            # window 70 is a dead tab whose old tty is ours now; 12 is Ve's
            self.fake(FakeTerminal([tab(12, "/dev/ttys001"), tab(70, "/dev/ttys009", nproc=0),
                                    tab(77, "/dev/ttys009", busy=True, nproc=4)]))
            self.assertEqual(windows.close_job_window(j, "/dev/ttys009"), 0)
            self.assertEqual(len(self.spawned), 1, status)
            self.assertEqual(self.spawned[0][-4:], ["77", "/dev/ttys009", "--log", str(j.p("window.log"))])

    def test_closer_waits_for_the_shell_then_closes_only_that_window(self):
        term = self.fake(FakeTerminal([tab(12, "/dev/ttys001"), tab(77, "/dev/ttys009", nproc=0)], busy_polls=2))
        self.assertEqual(windows.close_if_idle(77, "/dev/ttys009", wait=5, step=0.01), "closed")
        self.assertEqual(term.closed, [77])
        self.assertEqual(windows.close_if_idle(77, "/dev/ttys009", wait=1, step=0.01), "gone")
        # a window whose tab moved to another tty, or that has several tabs, is never closed
        term.tabs[:] = [tab(80, "/dev/ttys004"), tab(81, "/dev/ttys005", tabs=2)]
        self.assertEqual(windows.close_if_idle(80, "/dev/ttys009", wait=0), "other")
        self.assertEqual(windows.close_if_idle(81, "/dev/ttys005", wait=0), "tabs")
        self.assertEqual(term.closed, [77])

    def test_running_job_keeps_its_window(self):
        j = self.job("a", "running")
        term = self.fake(FakeTerminal([tab(77, "/dev/ttys009", busy=True)]))
        self.assertEqual(windows.close_job_window(j, "/dev/ttys009"), 1)
        self.assertEqual(term.calls, [])
        self.assertEqual(self.spawned, [])

    def test_window_with_several_tabs_is_left_open(self):
        j = self.job("a", "done")
        self.fake(FakeTerminal([tab(77, "/dev/ttys009", busy=True, tabs=2)]))
        self.assertEqual(windows.close_job_window(j, "/dev/ttys009"), 0)
        self.assertEqual(self.spawned, [])
        self.assertIn("2 tabs", j.p("window.log").read_text())

    def test_permission_denied_changes_nothing_for_the_job(self):
        j = self.job("a", "done")
        j.update(result_marker="kept")
        before = j.p("meta.json").read_text()
        self.fake(FakeTerminal([], denied=True))
        self.assertEqual(windows.close_job_window(j, "/dev/ttys009"), 0)
        self.assertEqual(self.spawned, [])
        self.assertEqual(j.p("meta.json").read_text(), before)
        self.assertIn("refused Apple Events", j.p("window.log").read_text())
        self.assertTrue(windows.close_if_idle(77, "/dev/ttys009").startswith("error: macOS refused"))

    def test_not_a_tty_or_not_terminal_is_a_no_op(self):
        term = self.fake(FakeTerminal([]))
        self.assertFalse(windows.close_own_window("not a tty")[0])
        with mock.patch.object(windows, "in_terminal", lambda: False):
            self.assertFalse(windows.close_own_window("/dev/ttys009")[0])
        self.assertEqual(term.calls, [])

    def test_off_macos_everything_is_a_no_op(self):
        j = self.job("a", "done")
        with mock.patch.object(windows, "supported", lambda: False), \
                mock.patch.object(windows, "in_terminal", lambda: False), \
                mock.patch.object(view.sys, "platform", "linux"):
            self.assertEqual(view.open_window(j), (False, "not macOS"))
            self.assertEqual(windows.close_job_window(j, "/dev/ttys009"), 0)
            rep = windows.cleanup()
            self.assertEqual(rep["errors"], [])
            self.assertIn("nothing to do", windows.report_lines(rep, False)[0])


class VirtualClock:
    """windows' `time` for tests whose fake tab stays busy: `close_if_idle` polls the (fake) Terminal against its own
    limit (8 s from `scan`), and each sleep advances this clock instead of the wall clock; same limit, same polls."""
    def __init__(self):
        import time as real
        self.real, self.offset = real, 0.0

    def time(self):
        return self.real.time() + self.offset

    def sleep(self, seconds):
        self.offset += max(0.0, seconds)

    def strftime(self, *a):
        return self.real.strftime(*a)


class TestCleanup(WinBase):
    def setUp(self):
        super().setUp()
        self.clock = VirtualClock()
        p = mock.patch.object(windows, "time", self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.a = self.job("legacy wait", "done")        # legacy window waiting for Enter
        self.b = self.job("dead tab", "failed")         # tab that already shows [Process completed]
        self.c = self.job("running", "running")         # live window of a running job
        self.d = self.job("multi", "stopped")           # its window has two tabs
        J = self.jobs_dir
        self.term = self.fake(FakeTerminal(
            [tab(10, "/dev/ttys001"),                                   # Ve's shell
             tab(11, "/dev/ttys002", nproc=0),                          # Ve's dead tab, mentions B only in text
             tab(20, "/dev/ttys003", busy=True, nproc=4),               # A, waiting for Enter
             tab(21, "/dev/ttys004", nproc=0),                          # B, dead
             tab(22, "/dev/ttys005", busy=True, nproc=4),               # C, running
             tab(23, "/dev/ttys006", busy=True, nproc=4, tabs=2),       # D, but two tabs
             tab(24, "/dev/ttys007", nproc=0),                          # another home's job
             tab(30, "/dev/ttys008", busy=True, nproc=4)],              # the helper window itself
            histories={
                11: f"Last login\nve@mac ~ % echo ccbridge · {self.b.id}\nccbridge · {self.b.id}\n",
                21: f"Last login\nve@mac ~ % {J}/{self.b.id}/view.command ; exit;\n"
                    f"ccbridge · {self.b.id} · claude · dead tab\n■ job ended: failed\n\n[Process completed]\n",
                24: f"ve@mac ~ % /elsewhere/jobs/{self.b.id}/view.command ; exit;\nccbridge · {self.b.id}\n"}))
        self.ps = {"ttys001": [(100, "-zsh")],
                   "ttys003": [(110, "login -pf ve"), (111, "-zsh"), (112, f"/bin/sh {J}/{self.a.id}/view.command")],
                   "ttys005": [(130, "-zsh"), (131, f"/bin/sh {J}/{self.c.id}/view.command"),
                               (132, f"python -m ccbridge view {self.c.id} --follow")],
                   "ttys006": [(140, f"/bin/sh {J}/{self.d.id}/view.command")],
                   "ttys008": [(150, f"/bin/sh {self.tmp}/home/cleanup/x.command")]}
        for target, value in ((windows, "ps_by_tty"),):
            p = mock.patch.object(target, value, lambda: self.ps)
            p.start()
            self.addCleanup(p.stop)
        # what `ps` says at the moment of killing (pid -> ppid, tty, command); 999 is the legacy wait's child
        self.table = {pid: (1, tty, cmd) for tty, rows in self.ps.items() for pid, cmd in rows}
        self.table[999] = (112, "ttys003", "sleep 1")
        self.table[998] = (112, "ttys009", "a child that moved to another tty")
        p = mock.patch.object(windows, "ps_table", lambda: self.table)
        p.start()
        self.addCleanup(p.stop)
        self.killed = []

    def kill(self, pid, sig):
        self.killed.append((pid, sig))
        if pid == 112:                                  # the legacy script ends: its tab goes idle
            t = next(t for t in self.term.tabs if t["window"] == 20)
            t["busy"], t["nproc"] = False, 0

    def test_dry_run_lists_without_touching_anything(self):
        rep = windows.scan(own_tty="/dev/ttys008", dry_run=True, kill=self.kill)
        self.assertEqual(sorted(i["window"] for i in rep["would_close"]), [20, 21])
        self.assertEqual({i["window"]: i["job"] for i in rep["would_close"]}, {20: self.a.id, 21: self.b.id})
        self.assertEqual(sorted(i["window"] for i in rep["kept"]), [22, 23])
        self.assertEqual((rep["closed"], rep["errors"], self.killed, self.term.closed), ([], [], [], []))

    def test_closes_only_ccbridge_windows_of_ended_jobs(self):
        rep = windows.scan(own_tty="/dev/ttys008", kill=self.kill)
        self.assertEqual(sorted(i["window"] for i in rep["closed"]), [20, 21])
        self.assertEqual(sorted(self.term.closed), [20, 21])
        self.assertEqual(self.killed, [(999, signal.SIGHUP), (112, signal.SIGHUP)])
        kept = {i["window"]: i["why"] for i in rep["kept"]}
        self.assertIn("running", kept[22])
        self.assertIn("2 tabs", kept[23])
        self.assertEqual(rep["errors"], [])
        left = sorted(t["window"] for t in self.term.tabs)
        self.assertEqual(left, [10, 11, 22, 23, 24, 30])

    def test_permission_denied_is_reported(self):
        self.term.denied = True
        rep = windows.scan(own_tty="/dev/ttys008", kill=self.kill)
        self.assertEqual(len(rep["errors"]), 1)
        self.assertIn("refused Apple Events", rep["errors"][0]["why"])
        self.assertEqual(self.killed, [])

    def run_cli(self, *argv, opener_tty="/dev/ttys008", denied=False):
        """`ccbridge cleanup` with the helper window simulated: the opener runs the helper in-process."""
        seen = {}

        def opener(script):
            text = Path(script).read_text()
            seen["script"] = text
            out = re.search(r"--out (\S+)", text).group(1)
            self.term.denied = denied
            windows.run_helper(out, "--dry-run" in text, opener_tty)
            return True, ""
        real_cleanup = windows.cleanup
        buf = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE")}
        with mock.patch.object(windows, "cleanup", lambda dry_run=False: real_cleanup(dry_run, timeout=5, opener=opener)), \
                mock.patch.object(windows, "_kill", self.kill), \
                mock.patch.dict(os.environ, env, clear=True), redirect_stdout(buf):
            rc = cli.main(["cleanup", *argv])
        return rc, buf.getvalue(), seen

    def test_cli_dry_run_then_real(self):
        rc, out, seen = self.run_cli("--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("--dry-run", seen["script"])
        self.assertIn('--tty "$(tty)"', seen["script"])
        self.assertIn(f"would close  window 20 (ttys003) · job {self.a.id} (done)", out)
        self.assertIn(f"would close  window 21 (ttys004) · job {self.b.id} (failed)", out)
        self.assertIn("left open    window 22", out)
        self.assertEqual(self.term.closed, [])
        # the helper window closes itself afterwards (window 30 on the helper's tty)
        self.assertEqual(self.spawned[-1][-2:], ["30", "/dev/ttys008"])
        rc, out, _ = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertIn(f"closed       window 20 (ttys003) · job {self.a.id} (done)", out)
        self.assertEqual(sorted(self.term.closed), [20, 21])
        rc, out, _ = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertIn("nothing to close", out)
        self.assertEqual(list((self.tmp / "home" / "cleanup").iterdir()), [])

    def test_cli_permission_denied_exits_non_zero(self):
        rc, out, _ = self.run_cli(denied=True)
        self.assertEqual(rc, 1)
        self.assertIn("NOT CLOSED", out)
        self.assertIn("refused Apple Events", out)

    def test_helper_that_never_reports_is_an_error(self):
        rep = windows.cleanup(timeout=0.5, opener=lambda script: (True, ""))
        self.assertIn("did not report", rep["errors"][0]["why"])
        rep = windows.cleanup(timeout=0.5, opener=lambda script: (False, "no Terminal"))
        self.assertIn("no Terminal", rep["errors"][0]["why"])

    def test_reused_pid_is_never_killed(self):
        # between the scan's ps snapshot and the kill, the legacy script exited and pid 112 now runs
        # something else (still on that tty, or elsewhere): neither it nor its children are touched
        for entry in ((1, "ttys003", "sleep 300"), (1, "ttys010", f"/bin/sh {self.jobs_dir}/{self.a.id}/view.command")):
            self.killed.clear()
            self.table[112] = entry
            rep = windows.scan(own_tty="/dev/ttys008", kill=self.kill)
            self.assertEqual(self.killed, [])
            self.assertNotIn(20, self.term.closed)      # its tab is still busy: reported, left open
            self.assertIn("something still runs", {i["window"]: i["why"] for i in rep["errors"]}[20])
            self.assertGreaterEqual(self.clock.offset, 8.0)     # it waited the full limit for the tab first
            self.clock.offset = 0.0

    def test_gone_pid_is_not_killed_and_idle_window_closes(self):
        del self.table[112]
        t = next(t for t in self.term.tabs if t["window"] == 20)
        t["busy"] = False                               # Ve pressed Enter meanwhile
        rep = windows.scan(own_tty="/dev/ttys008", kill=self.kill)
        self.assertEqual(self.killed, [])
        self.assertIn(20, self.term.closed)
        self.assertEqual(rep["errors"], [])

    def test_ps_failure_at_kill_time_kills_nothing(self):
        with mock.patch.object(windows, "ps_table", lambda: None):
            rep = windows.scan(own_tty="/dev/ttys008", kill=self.kill)
        self.assertEqual(self.killed, [])
        self.assertNotIn(20, self.term.closed)
        self.assertIn("ps failed", {i["window"]: i["why"] for i in rep["errors"]}[20])

    def test_kill_targets_reads_ps_fresh(self):
        calls = []
        with mock.patch.object(windows, "ps_table", lambda: calls.append(1) or self.table):
            windows.scan(own_tty="/dev/ttys008", kill=self.kill)
        self.assertEqual(len(calls), 1)                 # once per live window killed, at that moment

    def test_hidden_window_cleanup_refused_inside_worker(self):
        out = self.tmp / "home" / "cleanup" / "x.json"
        out.parent.mkdir(parents=True)
        out.with_suffix(".command").write_text("")
        with mock.patch.object(windows, "_kill", self.kill), mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), \
                redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            rc = cli.main(["_window", "cleanup", "--out", str(out), "--tty", "/dev/ttys008"])
        self.assertEqual(rc, 2)
        self.assertEqual((self.killed, self.term.closed), ([], []))
        self.assertFalse(out.exists())

    def test_every_failure_path_removes_the_helper_files(self):
        d = self.tmp / "home" / "cleanup"
        rep = windows.cleanup(timeout=0.3, opener=lambda script: (True, ""))
        self.assertIn("did not report", rep["errors"][0]["why"])
        self.assertEqual(list(d.iterdir()), [])
        rep = windows.cleanup(timeout=0.3, opener=lambda script: (False, "no Terminal"))
        self.assertIn("no Terminal", rep["errors"][0]["why"])
        self.assertEqual(list(d.iterdir()), [])

        def boom(script):
            raise RuntimeError("opener crashed")
        with self.assertRaises(RuntimeError):
            windows.cleanup(timeout=0.3, opener=boom)
        self.assertEqual(list(d.iterdir()), [])

    def test_late_helper_does_nothing_after_timeout(self):
        seen = {}
        windows.cleanup(timeout=0.2, opener=lambda script: seen.setdefault("s", Path(script)) and (True, ""))
        out = seen["s"].with_suffix(".json")
        with redirect_stdout(io.StringIO()):
            windows.run_helper(out, False, "/dev/ttys008")     # the helper finally starts
        self.assertEqual((self.killed, self.term.closed, out.exists()), ([], [], False))
        self.assertEqual(self.spawned[-1][-2:], ["30", "/dev/ttys008"])   # it still closes its own window

    def test_stale_files_are_swept(self):
        d = self.tmp / "home" / "cleanup"
        d.mkdir(parents=True)
        old = [d / "a.json", d / "a.command", d / "b.json.tmp123"]
        for f in old + [d / "fresh.json", d / "notes.txt"]:
            f.write_text("{}")
        for f in old + [d / "notes.txt"]:
            os.utime(f, (1, 1))
        windows._sweep(d)
        self.assertEqual(sorted(f.name for f in d.iterdir()), ["fresh.json", "notes.txt"])

    def test_orphaned_helper_window_is_closed_by_a_later_cleanup(self):
        h = str(self.tmp / "home" / "cleanup") + "/"
        self.term.tabs.append(tab(40, "/dev/ttys011", nproc=0))
        self.term.tabs.append(tab(41, "/dev/ttys012", nproc=0))       # Ve echoing the marker: not enough
        self.term.histories[40] = (f"% {h}20261115-1-1.command ; exit;\nccbridge cleanup · 20261115-1-1\n"
                                   "NOT CLOSED   refused\n\n[Process completed]\n")
        self.term.histories[41] = "% echo ccbridge cleanup · 20261115-1-1\nccbridge cleanup · 20261115-1-1\n"
        rep = windows.scan(own_tty="/dev/ttys008", kill=self.kill)
        self.assertIn(40, self.term.closed)
        self.assertNotIn(41, self.term.closed)
        self.assertIn("earlier `ccbridge cleanup 20261115-1-1` helper", "\n".join(windows.report_lines(rep, False)))

    def test_history_needs_both_markers_of_one_job(self):
        p = self.jobs_dir + "/"
        self.assertEqual(windows._job_of_history(f"% {p}J1/view.command ; exit;\nccbridge · J1\n", p), "J1")
        self.assertIsNone(windows._job_of_history(f"% {p}J1/view.command ; exit;\n", p))
        self.assertIsNone(windows._job_of_history("ccbridge · J1\n", p))
        self.assertIsNone(windows._job_of_history(
            f"% {p}J1/view.command ; exit;\n% {p}J2/view.command ; exit;\nccbridge · J1\n", p))
        self.assertEqual(windows._job_of_command(f"/bin/sh {p}J1/view.command", p), "J1")
        self.assertIsNone(windows._job_of_command(f"/bin/sh /other/jobs/J1/view.command", p))
        self.assertIsNone(windows._job_of_command(f"vim {p}J1/view.command", p))


if __name__ == "__main__":
    unittest.main()
