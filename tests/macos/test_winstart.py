# -*- coding: utf-8 -*-
"""Starting ccbridge's Terminal windows (winstart.py): nothing typed, no focus taken, failed starts closed,
one shared settings file and launcher (a request per window).

Never opens a real window: `subprocess.run` is replaced, scripts and the launcher run in real `/bin/zsh -f`
and `/bin/sh` only."""
import os
import plistlib
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from ccbridge import jobs, view  # noqa: E402
from ccbridge.macos import windows, winprofile, winstart  # noqa: E402
from mac_only import mac_only  # noqa: E402
from test_windows import FakeTerminal, WinBase, tab  # noqa: E402

SHELLS = ("/bin/zsh -f", "/bin/sh")
STRAY = "n"                                     # one key pressed while the window starts (Ve's zsh_history)


def spool():
    return Path(os.environ["CCBRIDGE_HOME"]) / winstart.SPOOL


def requests():
    """The script paths queued in the spool, oldest first."""
    d = spool()
    return [p.read_text().rstrip("\n") for p in sorted(d.glob("*.req"))] if d.is_dir() else []


class FakeOpen:
    """Stands in for subprocess.run: records argv, the .terminal file's bytes and the queued requests at the call."""

    def __init__(self, rc=0):
        self.rc, self.calls, self.raw, self.settings, self.requests = rc, [], [], [], []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        with open(argv[-1], "rb") as fh:
            self.raw.append(fh.read())
        self.settings.append(plistlib.loads(self.raw[-1]))
        self.requests.append(requests())
        return subprocess.CompletedProcess(argv, self.rc, "", "" if self.rc == 0 else "no Terminal")


def shell_env(home):
    env = {k: v for k, v in os.environ.items() if k not in ("TERM_PROGRAM", "TERM_SESSION_ID")}
    env["CCBRIDGE_HOME"] = home
    return env


def run_in_shell(shell, stdin_text, env=None, cwd=None):
    """`shell` reading `stdin_text` as typed input (what a Terminal window's pty would deliver)."""
    return subprocess.run(shell.split(), input=stdin_text, capture_output=True, text=True, timeout=60, env=env,
                          cwd=cwd)


def launch(sh="/bin/sh", stdin="", env=None):
    """One window's process: what Terminal runs from the shared settings (the launcher), in a real shell."""
    return subprocess.run(sh.split() + ["-c", winstart.command()], input=stdin, capture_output=True, text=True,
                          timeout=60, env=env)


class WinStartBase(WinBase):
    def setUp(self):
        super().setUp()
        self.opened = FakeOpen()
        p = mock.patch.object(winstart, "_run", self.opened)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(view.sys, "platform", "darwin")
        p.start()
        self.addCleanup(p.stop)

    def marker_script(self, name="marker", log=None):
        """A window script of this home (`<home>/cleanup/<name>.command`) that leaves a marker (or a log line)."""
        marker = self.tmp / (name + ".ran")
        d = self.tmp / "home" / "cleanup"
        d.mkdir(parents=True, exist_ok=True)
        script = d / (name + ".command")
        body = f"echo {name} >> '{log}'\n" if log else f"echo ran > '{marker}'\n"
        script.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        script.chmod(0o700)
        return script, marker


class TestStrayKeystroke(WinStartBase):
    @mac_only("Terminal windows")
    def test_stray_keystroke_broke_the_typed_start_in_a_real_shell(self):
        """The old launch, reproduced: Terminal typed `<path> ; exit;`, a stray key glued in front: never ran."""
        script, marker = self.marker_script()
        for sh in SHELLS:
            r = run_in_shell(sh, f"{STRAY}{script} ; exit;\n", cwd=str(self.tmp))
            self.assertFalse(marker.exists(), sh)
            self.assertNotEqual(r.returncode, 0, sh)
            self.assertIn("o such file or directory", r.stderr, sh)

    @mac_only("Terminal windows")
    def test_stray_keystroke_cannot_stop_the_job_view_window(self):
        j = self.job("view", "done")
        path = os.path.abspath(str(j.p("view.command")))
        for i, sh in enumerate(SHELLS):
            self.assertEqual(view.open_window(j), (True, ""))
            st = self.opened.settings[i]
            self.assertIs(st["RunCommandAsShell"], True)             # the command IS the window's process
            self.assertEqual(st["CommandString"], winstart.command())
            self.assertEqual(self.opened.requests[i], [path])
            # the window's command, run by a real shell while stray keys (and even the old typed text) arrive
            r = launch(sh, f"{STRAY}{path} ; exit;\n", shell_env(os.environ["CCBRIDGE_HOME"]))
            self.assertIn(winstart.START + path, r.stdout, (sh, r.stderr))
            self.assertIn(f"ccbridge · {j.id}", r.stdout, (sh, r.stderr))   # the viewer really ran
            self.assertEqual(r.returncode, 0, (sh, r.stderr))
        self.assertEqual(requests(), [])

    @mac_only("Terminal windows")
    def test_stray_keystroke_cannot_stop_a_marker_script(self):
        script, marker = self.marker_script()
        for sh in SHELLS:
            marker.unlink(missing_ok=True)
            self.assertEqual(winstart.open_window(script), (True, ""))
            r = launch(sh, f"{STRAY}{script} ; exit;\n")
            self.assertEqual((r.returncode, marker.read_text().strip()), (0, "ran"), (sh, r.stderr))

    @mac_only("Terminal windows")
    def test_stray_keystroke_cannot_stop_the_cleanup_helper(self):
        rep = windows.cleanup(timeout=0.2)                       # no opener: the real launch, subprocess faked
        self.assertTrue(rep["errors"])                           # no helper ran: it never reports
        self.assertEqual(len(self.opened.calls), 1)
        st, path = self.opened.settings[0], self.opened.calls[0][-1]
        self.assertEqual(path, winstart.settings_path())
        self.assertIs(st["RunCommandAsShell"], True)
        self.assertEqual(st["CommandString"], winstart.command())
        [helper] = self.opened.requests[0]
        self.assertEqual(Path(helper).parent, self.tmp / "home" / "cleanup")
        self.assertTrue(helper.endswith(".command"))
        self.assertEqual(sorted(os.listdir(self.tmp / "home" / "cleanup")), [])   # script and report removed
        # the next window still runs its own script, whatever is typed meanwhile (the helper's
        # leftover request names a script that is gone: dropped, not run, not in the way)
        script, marker = self.marker_script("x")
        for sh in SHELLS:
            marker.unlink(missing_ok=True)
            winstart.open_window(script)
            r = launch(sh, f"{STRAY}\n")
            self.assertEqual((r.returncode, marker.exists()), (0, True), (sh, r.stderr))
        self.assertEqual(requests(), [])

    def test_stray_keystroke_settings_hold_no_look_or_profile_keys(self):
        st = plistlib.loads(winstart.settings())
        self.assertEqual(set(st), {"type", "name", "ProfileCurrentVersion", "CommandString", "RunCommandAsShell",
                                   "shellExitAction"})

    def test_stray_keystroke_open_failure_is_reported(self):
        self.opened.rc = 1
        j = self.job("view", "done")
        self.assertEqual(view.open_window(j), (False, "no Terminal"))
        with mock.patch.object(winstart, "_run", side_effect=OSError("boom")):
            self.assertEqual(view.open_window(j), (False, "boom"))
        self.assertEqual([p.name for p in Path(j.dir).iterdir() if ".tmp" in p.name], [])


class TestNoFocusSteal(WinStartBase):
    def assert_background(self, argv):
        self.assertEqual(argv, ["open", "-g", "-a", "Terminal", winstart.settings_path()])
        self.assertTrue(argv[4].endswith(".terminal"))

    def test_no_focus_steal_job_view_window(self):
        j = self.job("view", "running")
        view.open_window(j)
        self.assert_background(self.opened.calls[0])
        for text in (j.p("view.command").read_text(), winstart.launcher().decode()):
            for word in ("activate", "osascript", "open "):
                self.assertNotIn(word, text)

    def test_no_focus_steal_cleanup_helper(self):
        seen = {}

        def run(argv, **kw):
            seen["script"] = Path(requests()[0]).read_text()
            return self.opened(argv, **kw)
        with mock.patch.object(winstart, "_run", run):
            windows.cleanup(timeout=0.2)
        self.assert_background(self.opened.calls[0])
        for word in ("activate", "osascript", "open "):
            self.assertNotIn(word, seen["script"])


class TestDoctorRow(WinStartBase):
    def test_doctor_terminal_windows_row(self):
        from ccbridge import cli_admin
        j = self.job("doc", "running")
        view.open_window(j)
        argv = self.opened.calls[0]
        level, detail = winstart.doctor_row(lambda name: "/usr/bin/" + name if name == "open" else None)
        self.assertEqual(level, "OK")
        self.assertIn(" ".join(argv[:4]) + " <home>/" + Path(argv[4]).name, detail)   # the real launch argv
        self.assertIn("nothing typed", detail)
        self.assertEqual(winstart.doctor_row(lambda name: None)[0], "WARN")     # the launch needs `open`
        src = Path(cli_admin.__file__).read_text()                               # doctor shows this row
        self.assertNotIn("open -a Terminal", src)
        self.assertIn("winstart.doctor_row(shutil.which)", src)


class TestFailedStartClosed(WinStartBase):
    def setUp(self):
        super().setUp()
        self.ps = {}
        p = mock.patch.object(windows, "ps_by_tty", lambda: self.ps)
        p.start()
        self.addCleanup(p.stop)
        self.p = self.jobs_dir + "/"

    def failed(self, path, stray=STRAY):
        return (f"Last login: Wed Dec 10 08:26:33 on ttys004\nve@mac ~ % {stray}{path} ; exit;\n"
                f"zsh: no such file or directory: {stray}{path}\n\nSaving session...\n[Process completed]\n")

    def scan(self, histories):
        tabs = [tab(50 + i, f"/dev/ttys0{50 + i}", nproc=0) for i in range(len(histories))]
        term = self.fake(FakeTerminal(tabs, histories={50 + i: h for i, h in enumerate(histories)}))
        rep = windows.scan(own_tty="/dev/ttys999", kill=lambda *a: None)
        return term, rep

    def test_failed_start_closed_once_its_job_stopped(self):
        done, stopped, running = self.job("a", "done"), self.job("b", "stopped"), self.job("c", "running")
        bash = (f"-bash: k{self.p}{stopped.id}/view.command: No such file or directory\n")
        term, rep = self.scan([self.failed(f"{self.p}{done.id}/view.command"),
                               f"% k{self.p}{stopped.id}/view.command ; exit;\n" + bash,
                               self.failed(f"{self.p}{running.id}/view.command")])
        self.assertEqual(sorted(term.closed), [50, 51])
        self.assertEqual({i["window"]: i["job"] for i in rep["closed"]}, {50: done.id, 51: stopped.id})
        self.assertIn("running", {i["window"]: i["why"] for i in rep["kept"]}[52])

    def test_failed_start_closed_never_closes_other_windows(self):
        j = self.job("a", "done")
        other_home = f"/Users/someone/.ccbridge/jobs/{j.id}/view.command"
        cases = [
            self.failed(other_home),                                       # outside this home's jobs/
            self.failed(f"{self.p}J1/view.command"),                       # not a job id's shape
            self.failed(f"{self.p}{j.id}/other.command"),                  # not the view script
            f"% n{self.p}{j.id}/view.command ; exit;\n",                    # no shell error: not a failed start
            f"% cat x\nzsh: no such file or directory: n{self.p}{j.id}/view.command\n",   # no start line
            self.failed(f"{self.p}{j.id}/view.command") + self.failed(f"{self.p}{self.job('b', 'done').id}"
                                                                      "/view.command"),   # two jobs
            "ve@mac ~ % ls\nfoo bar\n[Process completed]\n",                  # any other text
        ]
        term, rep = self.scan(cases)
        self.assertEqual((term.closed, rep["closed"]), ([], []))

    def test_failed_start_closed_history_rules(self):
        p, jid = self.p, "20261210-082633-req-29-independent-recomputation"
        path = f"{p}{jid}/view.command"
        self.assertIsNone(winstart.job_of_history(self.failed(path), p))       # no such job in this home
        os.makedirs(f"{p}{jid}")
        Path(f"{p}{jid}/meta.json").write_text("{}")
        self.assertEqual(winstart.job_of_history(self.failed(path), p), jid)
        for stray in ("v", "e", "s", "k", "xy"):
            self.assertEqual(winstart.job_of_history(self.failed(path, stray), p), jid, stray)
        self.assertIsNone(winstart.job_of_history(self.failed(path, ""), p))   # not glued: no failed start
        # a window started the new way: START line and header
        self.assertEqual(winstart.job_of_history(f"{winstart.START}{path}\nccbridge · {jid} · claude\n", p), jid)
        self.assertIsNone(winstart.job_of_history(f"{winstart.START}{path}\n", p))

    def test_failed_start_closed_keeps_users_mistyped_path(self):
        """F1: a user's own dead tab that mistyped a ccbridge path is not ccbridge's window."""
        j = self.job("a", "done")
        ghost = f"{self.p}20261210-090000-abc/view.command"                 # no such job in this home
        user_ls = (f"ve@mac ~ % ls x{self.p}{j.id}/view.command ; exit;\n"   # `ls` errs, not the shell
                   f"ls: x{self.p}{j.id}/view.command: No such file or directory\n\n[Process completed]\n")
        for text in (self.failed(ghost), user_ls, user_ls.replace(f"{j.id}", "20261210-090000-abc")):
            self.assertIsNone(winstart.job_of_history(text, self.p), text)
        term, rep = self.scan([self.failed(ghost), user_ls])
        self.assertEqual((term.closed, rep["closed"]), ([], []))

    def test_failed_start_closed_start_line_needs_this_homes_path(self):
        """F2: a START line of another home whose path ends with this home's is not this home's window."""
        j = self.job("a", "done")
        for other in (f"/Volumes/Backup{self.p}", f"x{self.p}"):
            text = f"{winstart.START}{other}{j.id}/view.command\nccbridge · {j.id}\n\n[Process completed]\n"
            self.assertIsNone(winstart.job_of_history(text, self.p), other)
            typed = f"% {other}{j.id}/view.command ; exit;\nccbridge · {j.id}\n"   # older typed form too
            self.assertIsNone(winstart.job_of_history(typed, self.p), other)
        term, rep = self.scan([f"{winstart.START}/Volumes/Backup{self.p}{j.id}/view.command\nccbridge · {j.id}\n"])
        self.assertEqual((term.closed, rep["closed"]), ([], []))


class TestCcbridgeProfile(WinStartBase):
    """P7: Terminal keeps an opened settings file as a profile named after the FILE (live check 10 Dec)."""

    def test_ccbridge_profile_one_file_for_every_window(self):
        a, b = self.job("a", "running"), self.job("b", "running")
        view.open_window(a)
        view.open_window(b)
        windows.cleanup(timeout=0.2)
        paths = [c[-1] for c in self.opened.calls]
        self.assertEqual(paths, [str(self.tmp / "home" / "ccbridge.terminal")] * 3)   # one file, one profile
        for st in self.opened.settings:
            self.assertEqual(st["name"], "ccbridge")
        self.assertEqual(sorted(os.listdir(self.tmp / "home" / "cleanup")), [])

    def test_ccbridge_profile_closes_on_exit_and_sets_nothing_else(self):
        st = plistlib.loads(winstart.settings())
        self.assertEqual(st["shellExitAction"], 0)               # close the window when its process exits
        self.assertEqual(st, {"type": "Window Settings", "name": "ccbridge", "ProfileCurrentVersion": 2.07,
                              "CommandString": winstart.command(), "RunCommandAsShell": True,
                              "shellExitAction": 0})              # no look, font, colour or default keys
        view.open_window(self.job("a", "running"))
        argv = self.opened.calls[0]
        self.assertEqual(argv[:4], ["open", "-g", "-a", "Terminal"])  # never `defaults`: preferences untouched
        for src in (winstart, view, windows):
            text = Path(src.__file__).read_text()
            for word in ("com.apple.Terminal", "Default Window Settings", "Startup Window Settings", "defaults "):
                self.assertNotIn(word, text, src.__name__)


class TestSharedLauncher(WinStartBase):
    """P10: a same-named settings file with other bytes became "ccbridge 1" (live check 2, 10 Dec 16:52):
    every window opens the same file with the same bytes; its own script comes from a request."""

    def test_shared_launcher_same_bytes_for_every_window(self):
        a, b = self.job("a", "running"), self.job("b", "done")
        view.open_window(a)
        s1 = os.stat(winstart.settings_path())
        l1 = os.stat(Path(os.environ["CCBRIDGE_HOME"]) / winstart.LAUNCHER)
        view.open_window(b)
        windows.cleanup(timeout=0.2)                             # a cleanup helper: the same bytes as a job view
        self.assertEqual(len(self.opened.raw), 3)
        self.assertEqual(set(self.opened.raw), {winstart.settings()})
        self.assertNotIn(str(a.dir), winstart.settings().decode() + winstart.launcher().decode())   # nothing per job
        s2 = os.stat(winstart.settings_path())
        l2 = os.stat(Path(os.environ["CCBRIDGE_HOME"]) / winstart.LAUNCHER)
        self.assertEqual((s1.st_ino, s1.st_mtime_ns, l1.st_ino), (s2.st_ino, s2.st_mtime_ns, l2.st_ino))  # not rewritten
        self.assertEqual(Path(winstart.settings_path()).read_bytes(), winstart.settings())
        self.assertEqual([r[0] for r in self.opened.requests[:2]],
                         [os.path.abspath(str(a.p("view.command")))] * 2)   # a's request still queued at b's open
        self.assertEqual(self.opened.requests[1][1], os.path.abspath(str(b.p("view.command"))))

    def test_shared_launcher_rewrites_a_changed_file(self):
        p = Path(winstart.settings_path())
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"old")
        winstart.open_window(self.marker_script()[0])
        self.assertEqual(p.read_bytes(), winstart.settings())
        self.assertEqual([n for n in os.listdir(p.parent) if ".tmp" in n], [])

    @mac_only("Terminal windows")
    def test_shared_launcher_two_windows_run_their_own_scripts(self):
        log = self.tmp / "ran.log"
        s1, _ = self.marker_script("one", log)
        s2, _ = self.marker_script("two", log)
        winstart.open_window(s1)
        winstart.open_window(s2)
        st = spool().stat()
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)        # private spool
        for sh in SHELLS:
            self.assertEqual(launch(sh).returncode, 0)
        self.assertEqual(log.read_text().split(), ["one", "two"])   # oldest request first, each once
        r = launch()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, winstart.NO_REQUEST))   # none left: one line, exit 0
        self.assertEqual(os.listdir(spool()), [])

    def test_shared_launcher_concurrent_windows_never_claim_one_request_twice(self):
        log = self.tmp / "ran.log"
        names = [f"w{i}" for i in range(8)]
        for n in names:
            winstart.open_window(self.marker_script(n, log)[0])
        procs = [subprocess.Popen(["/bin/sh", "-c", winstart.command()], stdout=subprocess.PIPE, text=True)
                 for _ in range(len(names) + 2)]
        outs = [p.communicate(timeout=60)[0] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * len(procs))
        self.assertEqual(sorted(log.read_text().split()), names)   # every script exactly once
        self.assertEqual(sum(o.strip() == winstart.NO_REQUEST for o in outs), 2)
        self.assertEqual(os.listdir(spool()), [])

    def foreign(self):
        """Existing scripts that are not a window script of this home (each would leave a marker if run)."""
        home = self.tmp / "home"
        out = []
        for rel in ("x.command", "other" + str(home) + "/cleanup/m.command", "home/jobs/a/b/view.command",
                    "home/jobs/x/other.command", "home/cleanup/.hidden.command", "home/cleanup/a b.command",
                    "home/cleanup/sub/m.command", "home/view.command"):
            p = self.tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"#!/bin/sh\necho ran >> '{self.tmp}/foreign.ran'\n", encoding="utf-8")
            out.append(str(p))
        (home / "jobs" / "a" / "b").mkdir(parents=True, exist_ok=True)
        out += [str(home / "jobs" / ".." / "view.command"), str(home / "cleanup" / ".." / "x.command")]
        return out

    def test_shared_launcher_refuses_foreign_scripts(self):
        paths = self.foreign()
        for p in paths:
            ok, why = winstart.open_window(p)
            self.assertFalse(ok, p)
            self.assertIn("not a ccbridge window script", why)
        self.assertEqual((self.opened.calls, requests()), ([], []))
        # requests written by someone else (not open_window): the launcher checks them itself
        spool().mkdir(parents=True, exist_ok=True)
        now = int(time.time())
        for i, p in enumerate(paths):
            (spool() / f"{now}.{i:09d}-1-x.req").write_text(p + "\n")
        good, marker = self.marker_script()
        (spool() / f"{now - winstart.MAX_WAIT - 5}.000000000-1-x.req").write_text(f"{good}\n")   # outdated
        (spool() / "junk.req").write_text(f"{good}\n")                                          # no time
        (self.tmp / "home" / winstart.LAUNCHER).write_bytes(winstart.launcher())  # as any earlier open left it
        r = launch()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, winstart.NO_REQUEST), r.stderr)
        self.assertFalse((self.tmp / "foreign.ran").exists())
        self.assertFalse(marker.exists())
        self.assertEqual(os.listdir(spool()), [])

    def test_shared_launcher_failed_open_leaves_no_request(self):
        script, _ = self.marker_script()
        self.opened.rc = 1
        self.assertEqual(winstart.open_window(script), (False, "no Terminal"))
        self.assertEqual(self.opened.requests, [[str(script)]])  # queued before the open, removed after
        with mock.patch.object(winstart, "_run", side_effect=OSError("boom")):
            self.assertEqual(winstart.open_window(script), (False, "boom"))
        with mock.patch.object(winstart, "_run", side_effect=subprocess.TimeoutExpired("open", 20)):
            self.assertFalse(winstart.open_window(script)[0])
        self.assertEqual(os.listdir(spool()), [])

    def test_shared_launcher_stale_requests_swept(self):
        script, _ = self.marker_script()
        winstart.open_window(script)
        [old] = list(spool().iterdir())
        t = time.time() - winstart.STALE_AFTER - 10
        os.utime(old, (t, t))
        (spool() / "claimed.1").write_text("x\n")                # a launcher killed mid-claim, fresh: kept
        winstart.open_window(script)
        left = sorted(os.listdir(spool()))
        self.assertNotIn(old.name, left)
        self.assertEqual(len(left), 2)
        self.assertIn("claimed.1", left)
        winstart.sweep(now=time.time() + winstart.STALE_AFTER + 10)
        self.assertEqual(os.listdir(spool()), [])
        self.assertEqual(windows.STALE_AFTER, winstart.STALE_AFTER)


LIVE = "/tmp/ccblive.X/live.command"            # the live check's scratch script (10 Dec 16:23)


class TestLoginShellForm(WinStartBase):
    """P8: a window started from .terminal shows `login -pf <user> /bin/sh <script>` and `-sh <script>`."""

    def setUp(self):
        super().setUp()
        self.p = self.jobs_dir + "/"

    def test_login_shell_form_recognised(self):
        jid = "20261210-090831-coach-process-units-running-plan"
        path = f"{self.p}{jid}/view.command"
        measured = [f"login -pf vahpem /bin/sh {LIVE}", f"-sh {LIVE}"]  # exactly what ps showed live
        for cmd in measured:
            self.assertIsNone(windows._job_of_command(cmd, self.p), cmd)        # not ccbridge's script
            self.assertEqual(windows._job_of_command(cmd.replace(LIVE, path), self.p), jid, cmd)
        self.assertEqual(windows._job_of_command(f"/bin/sh {path}", self.p), jid)
        for cmd in ("login -pf vahpem", "-zsh", "-sh", f"-bash {path}", f"-zsh {path}", f"vim -sh {path}",
                    f"login -pf vahpem /bin/zsh {path}", f"login -pf vahpem -sh {path}", f"-sh {path} x",
                    f"-sh /Volumes/Backup{path}", f"-sh {self.p}{jid}/x/view.command", f"-sh {self.p}view.command",
                    f"-sh {self.tmp}/home/cleanup/x.command", f"login -pf a b /bin/sh {path}"):
            self.assertIsNone(windows._job_of_command(cmd, self.p), cmd)

    def scan_live(self, status):
        j = self.job("live", status)
        path = f"{self.p}{j.id}/view.command"
        term = self.fake(FakeTerminal([tab(60, "/dev/ttys060", busy=True, nproc=3)]))
        rows = [(600, 1, f"login -pf vahpem /bin/sh {path}"), (601, 600, f"-sh {path}"),
                (602, 601, f"python3 -m ccbridge view {j.id} --follow")]
        ps = {"ttys060": [(pid, cmd) for pid, _, cmd in rows]}
        table = {pid: (ppid, "ttys060", cmd) for pid, ppid, cmd in rows}
        table[603] = (601, "ttys061", "a child on another tty")
        killed = []

        def kill(pid, sig):
            killed.append(pid)
            term.tabs[0]["busy"] = False
        with mock.patch.object(windows, "ps_by_tty", lambda: ps), mock.patch.object(windows, "ps_table", lambda: table):
            rep = windows.scan(own_tty="/dev/ttys999", kill=kill)
            targets = windows.kill_targets([(600, j.id), (601, j.id)], "ttys060", self.p)
        return j, term, rep, killed, targets

    def test_login_shell_form_live_window_closed_once_job_stopped(self):
        j, term, rep, killed, targets = self.scan_live("done")
        self.assertEqual(({i["window"]: i["job"] for i in rep["closed"]}, term.closed), ({60: j.id}, [60]))
        self.assertEqual(sorted(killed), [600, 601, 602])        # the window's own tty only, never 603
        self.assertEqual(targets, [602, 601, 600])               # children first, the login last

    def test_login_shell_form_live_window_kept_while_job_runs(self):
        j, term, rep, killed, _ = self.scan_live("running")
        self.assertEqual((term.closed, killed, rep["closed"]), ([], [], []))
        self.assertEqual([i["job"] for i in rep["kept"]], [j.id])


if __name__ == "__main__":
    unittest.main()


class TestTerminalProfileDrift(unittest.TestCase):
    """winprofile.profile_drift: read-only look at Terminal's profiles named ccbridge."""

    @staticmethod
    def prefs(**profiles):
        return plistlib.dumps({"Window Settings": profiles})

    @staticmethod
    def run_with(out=b"", rc=0, exc=None):
        def run(argv, **kw):
            assert argv[:3] == ["defaults", "export", "com.apple.Terminal"], argv
            if exc:
                raise exc
            return subprocess.CompletedProcess(argv, rc, out, b"")
        return winprofile.profile_drift(run)

    def good(self):
        return {k: v for k, v in plistlib.loads(winstart.settings()).items() if k in winprofile.MATTERS}

    def test_terminal_profile_drift_clean_and_none(self):
        self.assertEqual(self.run_with(self.prefs(Basic={}))[0], "OK")
        self.assertEqual(self.run_with(plistlib.dumps({}))[0], "OK")
        self.assertEqual(self.run_with(self.prefs(Basic={}, ccbridge=self.good()))[0], "OK")

    def test_terminal_profile_drift_stale_test_profile(self):
        stale = {"CommandString": "/bin/sh /tmp/ccblive2-a.X/view.command", "RunCommandAsShell": True,
                 "shellExitAction": 1}
        level, detail = self.run_with(self.prefs(ccbridge=stale))
        self.assertEqual(level, "WARN")
        self.assertIn("'ccbridge'", detail)
        self.assertIn("Settings > Profiles", detail)
        self.assertIn("recreates one clean", detail)

    def test_terminal_profile_drift_numbered_copies(self):
        g = self.good()
        level, detail = self.run_with(self.prefs(ccbridge=g, **{"ccbridge 2": g, "ccbridge 10": g, "ccbridge 3": g,
                                                               "ccbridge x": g}))
        self.assertEqual(level, "WARN")
        self.assertLess(detail.index("'ccbridge 2'"), detail.index("'ccbridge 3'"))
        self.assertLess(detail.index("'ccbridge 3'"), detail.index("'ccbridge 10'"))
        self.assertNotIn("'ccbridge', ", detail)
        self.assertNotIn("ccbridge x", detail)

    def test_terminal_profile_drift_could_not_look(self):
        for out in (self.run_with(rc=1), self.run_with(b"not a plist"), self.run_with(exc=OSError("no defaults")),
                    self.run_with(exc=subprocess.TimeoutExpired("defaults", 20)),
                    self.run_with(plistlib.dumps({"Window Settings": []})), self.run_with(plistlib.dumps([1]))):
            self.assertEqual(out[0], "INFO", out)
            self.assertIn("could not look", out[1])

    def test_terminal_profile_drift_doctor_wiring(self):
        from ccbridge import cli_admin
        self.assertIn("winprofile.profile_drift()", Path(cli_admin.__file__).read_text())
        self.assertIn("Terminal profile", winstart.doctor_row(lambda n: "/x")[1])
        self.assertNotIn('"write"', Path(winprofile.__file__).read_text())
