# -*- coding: utf-8 -*-
"""What ccbridge's Mac-only code does on Linux: a clear refusal or a quiet no-op, never a traceback and never a start of
a Mac program. Linux is simulated (`sys.platform` patched, a fake /proc); on a real Linux the same tests run as they are."""
import contextlib
import errno
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ccbridge import (billing, boardserver, bootinfo, cli, cli_autostart, cli_jobs, cli_remote,  # noqa: E402
                      jobstray, keepawake, orch_base, orch_tasks, proctree, reqbg_proc, runner, stopall_bg, stopall_vms,
                      termdelete, termforget, termguard, termlaunch, termnotify, termproject, termrepos,
                      view, windows)

MAC_PROGRAMS = {"osascript", "open", "launchctl", "sandbox-exec", "utmctl", "sysctl", "caffeinate", "defaults",
                "security", "lsof"}


class Base(unittest.TestCase):
    """Linux, a home of its own, and a `subprocess` in which the Mac's programs are missing; each try is recorded."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-linux-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.proc = self.tmp / "proc"
        self.proc.mkdir()
        self.patch(sys, "platform", "linux")
        self.patch(proctree, "PROC", str(self.proc))
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "CCBRIDGE_HOME": str(self.home / ".ccbridge")})
        env.start()
        self.addCleanup(env.stop)
        for k in ("XDG_DATA_HOME", "CCBRIDGE_LAUNCHCTL", "SHELL"):
            os.environ.pop(k, None)
        self.tried = []
        real = subprocess.Popen
        case = self

        class Popen(real):
            def __init__(self, argv, *a, **kw):
                prog = os.path.basename(argv[0] if isinstance(argv, (list, tuple)) else str(argv).split()[0])
                if prog in MAC_PROGRAMS:
                    case.tried.append(prog)
                    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), prog)
                super().__init__(argv, *a, **kw)
        self.patch(subprocess, "Popen", Popen)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def nothing_tried(self):
        self.assertEqual(self.tried, [], "a Mac program was started")

    def said(self, fn, *a):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fn(*a)
        return rc, out.getvalue(), err.getvalue()


class TestQuiet(Base):
    def test_start_at_login_is_refused(self):
        self.patch(cli_autostart.orchestrator, "refuse_inside_worker", lambda: None)
        for op in ("install", "uninstall"):
            rc, out, err = self.said(cli_autostart.cmd_autostart, SimpleNamespace(op=op))
            self.assertEqual((rc, out), (2, ""))
            self.assertIn("refused: start at login is Mac only", err)
            self.assertIn("ccbridge serve", err)
        self.assertFalse((self.home / "Library").exists())
        self.nothing_tried()

    def test_start_at_login_status(self):
        self.patch(cli_autostart.ledgerio, "_probe", lambda url: (None, ""))
        rc, out, _ = self.said(cli_autostart.cmd_autostart, SimpleNamespace(op="status"))
        self.assertEqual(rc, 0)
        self.assertIn("Mac only", out)
        self.assertNotIn("plist:", out)
        self.nothing_tried()

    def test_the_board_starts_without_launchd(self):
        target, why = boardserver.agent_target({"graph_port": 1, "beacon_runs": "~/x"})
        self.assertIsNone(target)
        self.assertIn("no launchd", why)

    def test_notices_windows_and_keepawake_do_nothing(self):
        termnotify.osascript(termnotify.argv("x"))
        runner.notify({"notify": True}, "t", "m")
        self.assertEqual(view.open_window(None), (False, "not macOS"))
        self.assertFalse(windows.in_terminal())
        self.assertIn("only on macOS", windows.cleanup()["skipped"])
        r = keepawake.Round(is_busy=lambda: True, want=lambda: True)
        self.assertEqual((r.round(), r.child), (False, None))
        self.nothing_tried()

    def test_a_notice_still_goes_to_the_phone(self):
        sent = []
        self.patch(termnotify.ntfy, "notify", lambda msg, key=None: sent.append(msg))
        termnotify.post(termnotify.osascript, "pane 2 waits")
        self.assertEqual(sent, ["pane 2 waits"])
        self.nothing_tried()

    def test_no_keychain_no_utm(self):
        os.environ.pop(billing.TEST_SECURITY, None)
        self.assertIsNone(billing.read_key())
        self.patch(stopall_vms.shutil, "which", lambda *a, **k: None)
        self.patch(stopall_vms, "UTMCTL_APP", str(self.tmp / "no-utmctl"))
        self.assertEqual(stopall_vms.live_vms({}), [])

    def test_restart_facts_without_the_macs_files(self):
        self.patch(bootinfo, "LAST", str(self.tmp / "no-last"))
        self.patch(bootinfo, "DIAG_DIR", str(self.tmp / "no-reports"))
        self.assertEqual(bootinfo.last_unclean(time.time())[0], None)
        self.assertEqual(bootinfo.reset_reports(0, time.time()), [])

    def test_the_shell_pane_has_a_shell_linux_has(self):
        self.patch(termlaunch, "_check", lambda repo, pane: str(self.tmp))
        self.assertEqual(termlaunch.describe(str(self.tmp), 0)["command"]["argv"], ["/bin/bash", "-l"])

    def test_tailscale_advice(self):
        self.patch(cli_remote.orchestrator, "refuse_inside_worker", lambda: None)
        self.patch(cli_remote, "find_tailscale", lambda: None)
        self.patch(cli_remote, "_port", lambda a: 1)
        rc, out, _ = self.said(cli_remote.remote_setup, SimpleNamespace())
        self.assertEqual(rc, 1)
        self.assertIn("tailscale.com/download/linux", out)
        self.assertNotIn("Mac", out)


class TestRefused(Base):
    def test_a_background_run_never_starts_without_its_sandbox(self):
        self.patch(reqbg_proc, "SANDBOX_EXEC", str(self.tmp / "no-sandbox-exec"))
        with self.assertRaisesRegex(RuntimeError, "only in its sandbox, which exists only on macOS"):
            reqbg_proc.preflight(str(self.home))
        self.nothing_tried()

    def test_mac_desktop_access(self):
        self.patch(orch_tasks, "refuse_inside_worker", lambda: None)
        self.patch(orch_tasks.stopall, "refuse", lambda: None)
        with self.assertRaisesRegex(orch_base.OrchestratorError, "--allow-mac is Mac only"):
            orch_tasks.create_task({}, str(self.tmp), "t", "spec", "P1: x", allow_mac=True, no_ab=True)
        self.assertFalse((self.home / ".ccbridge").exists(), "nothing was made")
        orch_base.refuse_mac_access(False)

    def test_mac_desktop_access_of_a_beacon_job(self):
        self.patch(cli_jobs.orchestrator, "beacon_paths", lambda cfg: (str(self.tmp / "b"), "py"))
        (self.tmp / "list.md").write_text("- [ ] P1 x\n")
        project = self.tmp / "project"
        project.mkdir()
        args = SimpleNamespace(cwd=str(project), permission_mode="auto", run=None, checklist=str(self.tmp / "list.md"),
                               title="x", model="", allow_labhand=False, allow_mac=True)
        with self.assertRaisesRegex(orch_base.OrchestratorError, "--allow-mac is Mac only"):
            cli_jobs.cmd_beacon(args)

    def test_system_folders_are_this_systems(self):
        for d in ("/", "/home", "/etc", "/usr", str(self.home), str(self.home / ".config"),
                  str(self.home / "Documents")):
            self.assertTrue(termguard.path_refusal(os.path.realpath(d)), d)
        self.assertIsNone(termguard.path_refusal(str(self.home / "Documents" / "project")))
        users = os.path.realpath("/home")                # nothing is made there
        if os.path.isdir(users):
            self.assertIn("a user's home folder", termguard.path_refusal(os.path.join(users, "another-user")))
            self.assertIsNone(termguard.path_refusal(os.path.join(users, "another-user", "project")))
            with mock.patch.object(sys, "platform", "darwin"):
                self.assertIsNone(termguard.path_refusal(os.path.join(users, "another-user")), "macOS: as before")


class TestProcesses(Base):
    """`lsof` and launchd: /proc, and no job at all."""

    def process(self, pid, cwd, out=None):
        d = self.proc / str(pid)
        (d / "fd").mkdir(parents=True)
        (d / "cwd").symlink_to(cwd)
        if out:
            (d / "fd" / "1").symlink_to(out)
        (d / "fd" / "2").symlink_to("/dev/null")

    def test_open_files(self):
        log = self.tmp / "run.log"
        log.write_text("x")
        self.process(41, self.tmp, log)
        osl = stopall_bg.OS()
        self.assertEqual(osl.files(41), {"cwd": str(self.tmp), "1": str(log)})
        self.assertEqual(osl.files(42), {}, "gone")
        self.nothing_tried()

    def test_folders_of_processes(self):
        self.process(41, self.tmp)
        self.process(42, self.home)
        (self.proc / "43").mkdir()                       # its cwd cannot be read
        (self.proc / "uptime").write_text("1")
        self.assertEqual(jobstray.cwds(), {41: str(self.tmp), 42: str(self.home)})
        self.assertEqual(jobstray.cwds([42, 99]), {42: str(self.home)})
        self.patch(proctree, "PROC", str(self.tmp / "none"))
        self.assertEqual(jobstray.cwds(), {})
        self.nothing_tried()

    def test_no_launchd_jobs(self):
        osl = stopall_bg.OS()
        self.assertEqual(osl.launchctl(["list"]), (0, "", ""))
        rc, _, why = osl.launchctl(["remove", "x"])
        self.assertEqual((rc, why), (None, "no launchd on Linux"))
        self.assertEqual(stopall_bg.find_launchd({}, []), [])
        self.nothing_tried()


class TestNamesThatAreNotUtf8(unittest.TestCase):
    """`repo delete` / `forget` print the name after the move: a strict UTF-8 terminal must not make it exit 2."""
    NAME, PATH = "caf\udce9", "/h/caf\udce9"

    def run_cli(self, *args, errors="strict"):
        out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors=errors) for _ in range(2))
        done = {"name": self.NAME, "path": self.PATH, "trashed_to": "/h/T/" + self.NAME, "moved": 1}
        look = {"name": self.NAME, "path": self.PATH, "unlisted": None, "refusal": None,
                "history": {"tasks": 1, "open": 0}}
        with mock.patch.object(cli.orchestrator, "refuse_inside_worker"), \
                mock.patch.object(cli.orchestrator, "orch_touch"), \
                mock.patch.object(termdelete, "delete", return_value=done), \
                mock.patch.object(termforget, "forget", return_value=done), \
                mock.patch.object(termforget, "preview", return_value=look), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            rc = cli.main(["repo", *args])
        out.flush()
        err.flush()
        return rc, out.buffer.getvalue(), err.buffer.getvalue()

    def test_a_finished_move_is_exit_0(self):
        for args in (("delete", self.PATH, "--confirm", self.NAME), ("forget", self.PATH, "--confirm", self.NAME),
                     ("forget", self.PATH)):
            with self.subTest(args[0], confirm=len(args) > 2):
                rc, out, err = self.run_cli(*args)
                self.assertEqual((rc, err), (0, b""))
                self.assertIn(b"caf\\udce9", out)

    def test_a_stream_that_can_write_it_stays_as_it_is(self):
        rc, out, _ = self.run_cli("forget", self.PATH, "--confirm", self.NAME, errors="surrogateescape")
        self.assertEqual(rc, 0)
        self.assertIn(b"caf\xe9", out)


class TestTrash(Base):
    """The freedesktop.org home Trash: files/<name> and info/<name>.trashinfo."""

    def setUp(self):
        super().setUp()
        self.bin = self.home / ".local" / "share" / "Trash"
        self.repo = self.home / "work" / "dự án 1"
        self.make()

    def make(self):
        self.repo.mkdir(parents=True)
        (self.repo / "a.txt").write_text("a")

    def info(self, name):
        lines = (self.bin / "info" / f"{name}.trashinfo").read_text(encoding="ascii").splitlines()
        self.assertEqual(lines[0], "[Trash Info]")
        return dict(x.split("=", 1) for x in lines[1:])

    def test_a_folder_goes_there_and_can_be_put_back(self):
        to = termdelete.trash(str(self.repo))
        self.assertEqual(to, str(self.bin / "files" / self.repo.name))
        self.assertFalse(self.repo.exists())
        self.assertEqual((Path(to) / "a.txt").read_text(), "a")
        info = self.info(self.repo.name)
        self.assertEqual(unquote(info["Path"]), str(self.repo))
        time.strptime(info["DeletionDate"], "%Y-%m-%dT%H:%M:%S")
        self.nothing_tried()

    def test_the_same_name_again_never_replaces(self):
        first = termdelete.trash(str(self.repo))
        for _ in range(2):
            self.make()
            termdelete.trash(str(self.repo))
        self.assertEqual((Path(first) / "a.txt").read_text(), "a")
        files, infos = os.listdir(self.bin / "files"), os.listdir(self.bin / "info")
        self.assertEqual(len(files), 3)
        self.assertEqual(sorted(f"{f}.trashinfo" for f in files), sorted(infos))

    def test_a_file_without_its_info_is_not_replaced(self):
        (self.bin / "files" / self.repo.name).mkdir(parents=True)
        to = termdelete.trash(str(self.repo))
        self.assertNotEqual(to, str(self.bin / "files" / self.repo.name))
        self.assertEqual(os.listdir(self.bin / "info"), [f"{os.path.basename(to)}.trashinfo"])

    def test_another_disk_is_refused_and_nothing_moves(self):
        def rename(a, b):
            raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
        self.patch(termforget.os, "rename", rename)
        with self.assertRaisesRegex(OSError, "another disk than the Trash.*nothing was moved"):
            termdelete.trash(str(self.repo))
        self.assertTrue((self.repo / "a.txt").exists())
        self.assertEqual(os.listdir(self.bin / "info"), [])

    def test_xdg_data_home(self):
        os.environ["XDG_DATA_HOME"] = str(self.tmp / "data")
        self.assertTrue(termdelete.trash(str(self.repo)).startswith(str(self.tmp / "data" / "Trash" / "files")))

        self.make()
        os.environ["XDG_DATA_HOME"] = "relative"         # the specification: ignored
        self.assertTrue(termdelete.trash(str(self.repo)).startswith(str(self.bin / "files")))

    def test_a_folder_that_holds_the_trash_is_refused_before_anything_is_made(self):
        self.assertIsNone(termguard.path_refusal(str(self.repo)))
        os.environ["XDG_DATA_HOME"] = str(self.repo / "data")
        self.assertIn("holds the Trash", termguard.path_refusal(str(self.repo)))
        self.assertIn("holds the Trash", termdelete.refusal(str(self.repo)))
        self.assertEqual(os.listdir(self.repo), ["a.txt"])
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIsNone(termguard.path_refusal(str(self.repo)))
        del os.environ["XDG_DATA_HOME"]
        self.bin.mkdir(parents=True)
        (self.bin / "files").symlink_to(self.repo / "bin")
        self.assertIn("holds the Trash", termguard.path_refusal(str(self.repo)))

    def test_a_name_that_is_not_utf8(self):
        """Linux allows any bytes; APFS does not, so the two writers are called with such a name."""
        bad = os.fsdecode(b"/home/ve/caf\xe9 \xc4\x91")
        termrepos.term_dir().mkdir(parents=True, exist_ok=True)
        termrepos._log_to("delete.log", f"ok {bad} -> x")
        self.assertIn("caf\\udce9 đ -> x\n", (termrepos.term_dir() / "delete.log").read_text(encoding="utf-8"))
        termforget._write_manifest(self.tmp, {"repo": bad})
        text = (self.tmp / "manifest.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(text), {"repo": bad})
        self.assertIn("đ", text, "a readable name stays readable")

    def test_history_folder(self):
        a, b = termforget._folder("x"), termforget._folder("x")
        self.assertNotEqual(a, b)
        for d in (a, b):
            self.assertEqual((d.parent, d.is_dir()), (self.bin / "files", True))
            self.assertIn("/.ccbridge/ccbridge history x", unquote(self.info(d.name)["Path"]))
        self.assertFalse((self.home / ".Trash").exists())


class TestTranscripts(Base):
    def test_a_stat_without_lock_flags(self):
        self.assertEqual(termproject._flags(SimpleNamespace(st_mode=0)), 0)
        a, b = self.tmp / "a.jsonl", self.tmp / "b.jsonl"
        a.write_text(json.dumps({"n": 1}) + "\n")
        real = os.lstat

        def lstat(p, **kw):
            st = real(p, **kw)
            return SimpleNamespace(**{k: getattr(st, k) for k in dir(st) if k.startswith("st_") and k != "st_flags"})
        with mock.patch.object(termproject.os, "lstat", lstat):
            self.assertFalse(termproject._copy_file(str(a), str(b)))
        self.assertEqual(b.read_text(), a.read_text())


if __name__ == "__main__":
    unittest.main()
