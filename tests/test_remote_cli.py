# -*- coding: utf-8 -*-
"""G-16: `ccbridge device list|approve|revoke` and `ccbridge remote status|setup` (cli_remote). Temp CCBRIDGE_HOME;
tailscale is a fake (`cli_remote.run` / `find_tailscale`): nothing real runs, no network."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import boardproof, cli, cli_remote, cli_term, config, orchestrator, termauth, termdevice  # noqa: E402

TS = "/opt/fake/tailscale"
STATUS = json.dumps({"Self": {"DNSName": "mac.tail1234.ts.net.", "HostName": "mac"}})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-remote-cli-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(boardproof, "host", return_value="127.0.0.1")      # no board runs here
        self.proof = p.start()
        self.addCleanup(p.stop)
        self.calls = []
        self.serve_status = '{"TCP": {"443": {"HTTPS": true}}, "Web": {"x:443": {"Handlers": {"/": ' \
                            '{"Proxy": "http://127.0.0.1:8765"}}}}}'

    def fake_run(self, argv, timeout=20):
        self.calls.append(list(argv))
        if argv[1:3] == ["status", "--json"]:
            return 0, STATUS, ""
        if argv[1:4] == ["serve", "status", "--json"]:
            return 0, self.serve_status, ""
        if argv[1:3] == ["serve", "--bg"]:
            return 0, "Available within your tailnet", ""
        return 1, "", "unexpected"

    def fake_serve(self, argv, timeout=60, poll=0.2):
        self.calls.append(list(argv))
        return 0, "Available within your tailnet", "", "", False

    def cli(self, *argv, worker=False, tailscale=TS, session=False):
        out, err = io.StringIO(), io.StringIO()
        patches = [mock.patch.object(cli_remote, "run", self.fake_run),
                   mock.patch.object(cli_remote, "run_serve", self.fake_serve),
                   mock.patch.object(cli_remote, "find_tailscale", return_value=tailscale),
                   mock.patch.object(cli_term, "in_session", return_value=session)]
        if worker:                                   # the real guard, inside a Claude Code session
            patches.append(mock.patch.dict(os.environ, {"CLAUDECODE": "1"}))
        else:
            patches.append(mock.patch.object(orchestrator, "refuse_inside_worker", return_value=None))
        with contextlib.ExitStack() as st:
            for p in patches:
                st.enter_context(p)
            st.enter_context(contextlib.redirect_stdout(out))
            st.enter_context(contextlib.redirect_stderr(err))
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()


class DeviceCli(Base):
    def test_list_approve_revoke(self):
        self.assertEqual(self.cli("device", "list")[:2], (0, "no remote devices\n"))
        _, code = termdevice.register("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/604.1", "ve@example.com")
        rc, out, _ = self.cli("device", "list")
        self.assertEqual(rc, 0)
        self.assertIn(code, out)
        self.assertIn("pending", out)
        self.assertIn("iPhone Safari", out)
        self.assertIn("ve@example.com", out)
        self.assertEqual(self.cli("device", "approve", code.lower())[0], 0)
        self.assertEqual(termdevice.devices()[0]["state"], "approved")
        self.assertEqual(self.cli("device", "approve", "ZZZZZZ")[0], 1)
        self.assertEqual(self.cli("device", "revoke")[0], 2)             # neither CODE nor --all
        self.assertEqual(self.cli("device", "revoke", code)[0], 0)
        self.assertEqual(termdevice.devices(), [])
        self.assertEqual(self.cli("device", "revoke", code)[0], 1)       # already gone

    def test_revoke_all_ends_logins(self):
        secret = termauth.ensure_secret()
        dev, _ = termdevice.register("ua", "")
        v = termauth.login_cookie(secret, 8765, dev=termdevice.digest(dev)).split(";")[0].split("=", 1)[1]
        lo = termauth.login_cookie(secret, 8765).split(";")[0].split("=", 1)[1]
        self.assertTrue(termauth.still_valid(v, 8765))
        rc, out, _ = self.cli("device", "revoke", "--all")
        self.assertEqual(rc, 0, out)
        self.assertFalse(termauth.still_valid(v, 8765))
        self.assertTrue(termauth.still_valid(lo, 8765))                  # the Mac's own browser login stays

    def test_approve_revoke_refused_inside_worker(self):
        _, code = termdevice.register("ua", "")
        for argv in (("device", "approve", code), ("device", "revoke", code), ("device", "revoke", "--all")):
            rc, out, err = self.cli(*argv, worker=True)
            self.assertEqual(rc, 2, argv)
            self.assertIn("refused", err)
        self.assertEqual([d["state"] for d in termdevice.devices()], ["pending"])
        self.assertEqual(self.cli("device", "list", worker=True)[0], 0)  # reading is fine


class FakePopen:
    """Child that prints `out` / `err` then blocks until killed (a Serve not yet enabled)."""
    instances = []

    def __init__(self, argv, out=b"", err=b"", blocks=True, **kw):
        import io as _io
        self.stdout, self.stderr = _io.BytesIO(out), _io.BytesIO(err)
        self.blocks, self.killed, self.returncode = blocks, False, (None if blocks else 0)
        FakePopen.instances.append(self)

    def poll(self):
        return self.returncode if not self.blocks or self.killed else None

    def kill(self):
        self.killed, self.returncode = True, -9

    def wait(self, timeout=None):
        return self.returncode


class RunServe(unittest.TestCase):
    def go(self, out=b"", err=b"", blocks=True, timeout=0.5):
        FakePopen.instances = []
        mk = lambda argv, **kw: FakePopen(argv, out, err, blocks)
        with mock.patch.object(cli_remote.subprocess, "Popen", mk):
            return cli_remote.run_serve(["x"], timeout=timeout, poll=0.01), FakePopen.instances[0]

    def test_enable_link_in_stdout_kills_child(self):
        (code, out, err, link, to), p = self.go(out=b"\nServe is not enabled\nhttps://login.tailscale.com/f/serve?node=1\n")
        self.assertEqual(link, "https://login.tailscale.com/f/serve?node=1")
        self.assertTrue(p.killed)
        self.assertFalse(to)

    def test_enable_link_in_stderr(self):
        (_, _, _, link, _), p = self.go(err=b"HTTPS is not enabled\nhttps://login.tailscale.com/admin/dns\n")
        self.assertEqual(link, "https://login.tailscale.com/admin/dns")
        self.assertTrue(p.killed)

    def test_plain_timeout_no_enable_link_keeps_partial_output(self):
        (code, out, err, link, to), p = self.go(out=b"starting", timeout=0.1)
        self.assertTrue(to)
        self.assertEqual((link, out), ("", "starting"))
        self.assertTrue(p.killed)

    def test_success_without_enable_link_unchanged(self):
        (code, out, err, link, to), p = self.go(out=b"Available within your tailnet", blocks=False)
        self.assertEqual((link, to, out), ("", False, "Available within your tailnet"))
        self.assertFalse(p.killed)

    def test_text_decodes_bytes_and_none(self):
        self.assertEqual(cli_remote._text(None), "")
        self.assertEqual(cli_remote._text(b"a\xffb"), "a\ufffdb")


class RemoteCli(Base):
    def test_setup_writes_config_runs_serve_prints_url(self):
        rc, out, _ = self.cli("remote", "setup", "--port", "8765")
        self.assertEqual(rc, 0, out)
        self.assertEqual(config.load()["remote_host"], "mac.tail1234.ts.net")
        self.assertIn([TS, "serve", "--bg", "http://127.0.0.1:8765"], self.calls)
        lines = out.splitlines()
        run_line = next(i for i, ln in enumerate(lines) if ln.startswith("running: "))
        self.assertEqual(lines[run_line], f"running: {TS} serve --bg http://127.0.0.1:8765")
        self.assertIn(f"https://mac.tail1234.ts.net/#/terminal?k={termauth.read_secret()}", out)

    def test_setup_gives_no_secret_when_another_account_holds_the_port(self):
        """Also inside a session: a refusal publishes nothing and writes nothing."""
        self.proof.side_effect = boardproof.NotOwn("Port 8765 is held by another account.")
        for session in (False, True):
            with self.subTest(session=session):
                self.proof.reset_mock()
                rc, out, err = self.cli("remote", "setup", "--port", "8765", session=session)
                self.assertEqual((rc, out), (1, ""))
                self.assertIn("held by another account", err)
                self.assertIsNone(termauth.read_secret())
                self.assertFalse(any("--bg" in c for c in self.calls))
                self.assertFalse((self.tmp / "home" / "config.json").exists())
                self.proof.assert_called_once_with(8765)

    def test_setup_enable_link_in_stdout(self):
        url = "https://login.tailscale.com/f/serve?node=n123"
        self.fake_serve = lambda argv, timeout=60, poll=0.2: (0, f"\nServe is not enabled.\n  {url}\n", "", url, False)
        rc, out, _ = self.cli("remote", "setup", "--port", "8765")
        self.assertEqual(rc, 1)
        self.assertIn(f"open {url} on this Mac", out)
        self.assertIn("ccbridge remote setup` again", out)
        self.assertNotIn("exit 127", out)

    def test_setup_enable_link_in_stderr_after_timeout(self):
        url = "https://login.tailscale.com/f/serve?node=n9"
        self.fake_serve = lambda argv, timeout=60, poll=0.2: (127, "", f"visit: {url}", url, True)
        rc, out, _ = self.cli("remote", "setup")
        self.assertEqual(rc, 1)
        self.assertIn(url, out)

    def test_setup_timeout_without_enable_link(self):
        self.fake_serve = lambda argv, timeout=60, poll=0.2: (127, "partial out", "partial err", "", True)
        rc, out, _ = self.cli("remote", "setup")
        self.assertEqual(rc, 1)
        self.assertIn("timed out", out)
        self.assertIn("partial err", out)
        self.assertNotIn("exit 127", out)
        self.assertNotIn("open on the iPhone", out)

    def test_setup_inside_session_hides_secret(self):
        secret = termauth.ensure_secret()
        rc, out, _ = self.cli("remote", "setup", "--port", "8765", session=True)
        self.assertEqual(rc, 0, out)
        self.assertNotIn(secret, out)
        self.assertIn("https://mac.tail1234.ts.net/#/terminal", out)

    def test_setup_dry_run_only_prints(self):
        rc, out, _ = self.cli("remote", "setup", "--dry-run", "--port", "8765")
        self.assertEqual(rc, 0, out)
        self.assertIn(f"running: {TS} serve --bg http://127.0.0.1:8765", out)
        self.assertFalse((self.tmp / "home" / "config.json").exists())
        self.assertFalse(any(c[1:3] == ["serve", "--bg"] for c in self.calls))
        self.assertIsNone(termauth.read_secret())
        self.proof.assert_not_called()

    def test_setup_without_tailscale_prints_install_steps(self):
        rc, out, _ = self.cli("remote", "setup", tailscale=None)
        self.assertEqual(rc, 1)
        self.assertIn("tailscale up" if sys.platform.startswith("linux") else "App Store", out)
        self.assertIn("tailscale.com", out)
        self.assertIn("SAME account", out)
        self.assertEqual(self.calls, [])

    def test_setup_refused_inside_worker(self):
        rc, out, err = self.cli("remote", "setup", worker=True)
        self.assertEqual(rc, 2)
        self.assertIn("refused", err)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.tmp / "home" / "config.json").exists())

    def test_setup_without_dns_name(self):
        def no_name(argv, timeout=20):
            self.calls.append(argv)
            return (0, json.dumps({"Self": {}}), "") if argv[1] == "status" else (0, "", "")
        self.fake_run = no_name
        rc, out, _ = self.cli("remote", "setup")
        self.assertEqual(rc, 1)
        self.assertIn("tailnet name", out)
        self.assertFalse(any("--bg" in c for c in self.calls))

    def test_status(self):
        termdevice.register("ua", "")
        rc, out, _ = self.cli("remote", "status", "--port", "8765")
        self.assertEqual(rc, 0, out)
        self.assertIn(f"tailscale CLI: {TS}", out)
        self.assertIn("tailnet name: mac.tail1234.ts.net", out)
        self.assertIn("tailscale serve -> http://127.0.0.1:8765: yes", out)
        self.assertIn("remote_host: (empty: remote access off)", out)
        self.assertIn("pending", out)
        rc, out, _ = self.cli("remote", "status", tailscale=None)
        self.assertIn("not found", out)

    def test_find_tailscale(self):
        with mock.patch.object(cli_remote.shutil, "which", return_value="/usr/local/bin/tailscale"):
            self.assertEqual(cli_remote.find_tailscale(), "/usr/local/bin/tailscale")
        with mock.patch.object(cli_remote.shutil, "which", return_value=None), \
                mock.patch.object(cli_remote.os.path, "isfile", return_value=True), \
                mock.patch.object(cli_remote.os, "access", return_value=True):
            self.assertEqual(cli_remote.find_tailscale(), cli_remote.APP_CLI)
        with mock.patch.object(cli_remote.shutil, "which", return_value=None), \
                mock.patch.object(cli_remote.os.path, "isfile", return_value=False):
            self.assertIsNone(cli_remote.find_tailscale())


if __name__ == "__main__":
    unittest.main()
