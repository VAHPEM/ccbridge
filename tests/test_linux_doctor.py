# -*- coding: utf-8 -*-
"""`ccbridge doctor` on Linux: Mac-only parts are marked so, never a failure; a missing piece comes with its command.
Linux is simulated (`sys.platform` patched); no real claude, beacon or Keychain is asked."""
import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tmp_owner  # noqa: E402
from ccbridge import boardserver, cli_admin, ext, orchestrator, proctree, reqbg_bwrap  # noqa: E402

MAC_ROWS = ("Terminal windows", "keep awake", "labhand-mac")
LACKS_MCP = """/bin/cat >&2 <<'X'
Traceback (most recent call last):
  File "%s", line 1, in <module>
ModuleNotFoundError: No module named 'mcp'
X
exit 1""" % ("/a/long/path" * 20)


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + text + "\n")
    path.chmod(0o755)
    return str(path)


class Base(unittest.TestCase):
    platform, keys = "linux", ("CREDS",)            # which program keeps the API key: a fake that is not there

    def setUp(self):
        tmp = tmp_owner.TemporaryDirectory(prefix="ccb-linuxdoc-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.bhome = self.tmp / "bhome"
        (self.bhome / "beacon").mkdir(parents=True)
        (self.bhome / "beacon" / "__init__.py").write_text("")
        self.py = script(self.tmp / "py", "echo 'mcp ok; orchestrator actor: True'")
        self.bin = self.tmp / "bin"
        for prog in ("git", "rsync", "xdg-open"):
            script(self.bin / prog, "exit 0")
        self.claude = self.claude_says("claude", "true")
        env = {"HOME": str(self.tmp), "CCBRIDGE_HOME": str(self.tmp / "home"), "PATH": str(self.bin),
               "CCBRIDGE_BEACON_HOME": str(self.bhome), "CCBRIDGE_BEACON_PYTHON": self.py,
               **{f"CCBRIDGE_TEST_{x}": str(self.tmp / "none") for x in self.keys}}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(sys, "platform", self.platform),
                  mock.patch.object(cli_admin, "find_claude", lambda cfg: self.claude),
                  mock.patch.object(proctree, "PS", self.claude),          # any program: whether it is there
                  mock.patch.object(cli_admin, "_coach_row", lambda cfg, row: None),
                  mock.patch.object(cli_admin, "_version_of", lambda prog: "1"),
                  mock.patch.object(boardserver, "running", lambda: None),
                  mock.patch("ccbridge.cli_stray.stray_rows", lambda row: None),
                  mock.patch("ccbridge.cli_pause.doctor_row", lambda row: None),
                  mock.patch.object(reqbg_bwrap, "probe", lambda home=None: None),
                  mock.patch.object(orchestrator, "usage_waits", lambda cfg: []),
                  mock.patch("ccbridge.macos.winstart.doctor_row", lambda which: ("OK", "open")),
                  mock.patch("ccbridge.macos.winprofile.profile_drift", lambda: ("OK", "clean"))):
            p.start()
            self.addCleanup(p.stop)

    def claude_says(self, name, logged_in):
        return script(self.tmp / name, "case $1 in auth) echo '{\"loggedIn\": %s}';; *) echo 2.1;; esac" % logged_in)

    def doctor(self):
        """-> (exit code, {row name: (level, the line)})"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_admin.cmd_doctor(None)
        rows = {}
        for ln in out.getvalue().splitlines():
            level, _, rest = ln.partition(" ")
            what = rest.strip().partition(":")[0]
            self.assertNotIn(what, rows, "one row each")
            rows[what] = (level, ln)
        return code, rows


class TestLinuxDoctor(Base):
    def test_mac_rows_are_marked_never_a_failure(self):
        rows = self.doctor()[1]
        for what in MAC_ROWS:
            self.assertEqual(rows[what][0], "INFO", rows[what])
            self.assertIn("Mac only", rows[what][1])
        self.assertNotIn("Terminal profile", rows)
        self.assertEqual(rows["API billing"][0], "INFO")             # off, and no key: said with its command, no warning
        self.assertIn("systemd-creds", rows["API billing"][1])

    def test_a_complete_machine_has_no_failure(self):
        with mock.patch.object(ext, "doctor_rows", lambda row: None):
            code, rows = self.doctor()
        self.assertEqual(code, 0)
        self.assertEqual([r for r in rows.values() if r[0] in ("FAIL", "WARN")], [])
        for what in ("git", "ps", "rsync", "REQ background runs", "xdg-open", "beacon", "claude", "login"):
            self.assertEqual(rows[what][0], "OK", rows[what])

    def test_missing_programs_name_their_command(self):
        for p in self.bin.iterdir():
            p.unlink()
        with mock.patch.object(proctree, "PS", str(self.tmp / "no-ps")):
            code, rows = self.doctor()
        self.assertEqual(code, 1)
        for what, level, package in (("git", "FAIL", "git"), ("ps", "FAIL", "procps"), ("rsync", "WARN", "rsync"),
                                     ("xdg-open", "WARN", "xdg-utils")):
            self.assertEqual(rows[what][0], level)
            self.assertTrue(rows[what][1].endswith(f"sudo apt install {package}"), rows[what])

    def test_claude_missing_or_logged_out(self):
        self.claude = self.claude_says("claude2", "false")
        self.assertIn("claude auth login", self.doctor()[1]["login"][1])
        self.claude = str(self.tmp / "none")
        self.assertIn("claude.ai/install.sh", self.doctor()[1]["claude"][1])

    def test_beacons_python_lacks_mcp(self):
        script(self.tmp / "py", LACKS_MCP)           # Ve's Kali: the first 160 letters do not name the module
        level, line = self.doctor()[1]["beacon"]
        self.assertEqual(level, "WARN")
        self.assertIn("No module named 'mcp'", line)
        self.assertIn("python3 -m venv", line)
        self.assertIn("pip install 'mcp>=1.7,<3'", line)

    def test_beacon_missing(self):
        (self.tmp / "py").unlink()
        self.assertIn("python3 -m venv", self.doctor()[1]["beacon"][1])
        (self.bhome / "beacon" / "__init__.py").unlink()
        self.assertIn("ccbridge refresh-frozen", self.doctor()[1]["beacon"][1])

    def test_beacons_python_cannot_start(self):
        (self.tmp / "py").write_text("#!/no/such/interpreter\n")        # a `py` copied from another machine
        level, line = self.doctor()[1]["beacon"]
        self.assertEqual(level, "WARN")
        self.assertIn("python3 -m venv", line)

    def test_plugins_name_their_command(self):
        with mock.patch.object(ext, "_get", lambda name: (None, "absent: no x", True)):
            rows = self.doctor()[1]
        self.assertIn("git clone https://github.com/VAHPEM/ccbridge-mast.git", rows["mast plugin"][1])
        self.assertEqual(rows["token audit plugin"][0], "INFO")


class TestLinuxDoctorOnMac(Base):
    platform, keys = "darwin", ("SECURITY",)

    def test_macos_rows_stay(self):
        rows = self.doctor()[1]
        for what in ("Terminal windows", "Terminal profile", "labhand-mac", "API billing"):
            self.assertIn(what, rows)
        self.assertEqual([r for r in rows.values() if "Mac only" in r[1] or "apt install" in r[1]], [])
        for what in ("git", "ps", "xdg-open", "keep awake", "REQ background runs"):
            self.assertNotIn(what, rows)


if __name__ == "__main__":
    unittest.main()
