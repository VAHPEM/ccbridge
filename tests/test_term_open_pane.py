# -*- coding: utf-8 -*-
"""R2 A04: `ccbridge term open` in a REAL pane (pane 0's login-shell environment from `termlaunch.pane_command`, run
under a real PTY host, argv swapped for a python probe, CLAUDECODE unset): the pane is recognised by ancestry alone,
`--print` is refused and the browser is opened through a fake `osascript` on PATH; the secret never reaches the pane's
output. The CLAUDECODE cases (mocked ancestry) and the plain shell are in `test_term_auth.TestTermOpen`."""
import os
import sys
import threading
import unittest

from term_helpers import ROOT, TermBase, wait_until

from ccbridge import graphserver, proctree, termauth, termlaunch, termsess, webterm

CAP = 120   # seconds; the wait ends on the host's exit event, this only bounds a hang

PROBE = r"""
import contextlib, io, os, sys, time
sys.path.insert(0, sys.argv[1])
from ccbridge import cli, orch_base
for _ in range(500):                      # the host writes state.json just after it forks us
    if os.getppid() in orch_base._known_pane_hosts():
        break
    time.sleep(0.02)
print("CLAUDECODE", bool(os.environ.get("CLAUDECODE")))
print("ANCESTRY", orch_base.pane_host_ancestor() is not None)
for argv in (["term", "open", "--print", "--port", sys.argv[2]], ["term", "open", "--port", sys.argv[2]]):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(argv)
        except SystemExit as e:
            rc = e.code
    print("RC", " ".join(argv), rc)
    print("OUT<<", out.getvalue(), ">>ERR<<", err.getvalue(), ">>")
print("PROBE_END")
"""

FAKE_OSASCRIPT = "#!/bin/sh\ncat > \"$(dirname \"$0\")/osascript.stdin\"\n"
FAKE_XDG_OPEN = "#!/bin/sh\ncat \"$1\" > \"$(dirname \"$0\")/page\"\n"      # Linux: a page that leads to the URL


class TestTermOpenRealPane(TermBase):
    def test_term_open_no_secret_real_pane_by_ancestry(self):
        runs = self.tmp / "runs"
        runs.mkdir()
        srv = graphserver.make_server(0, runs)                   # the board: `term open` looks for it
        port = str(srv.server_port)
        srv.RequestHandlerClass.port = srv.server_port
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        (self.home / "graph-server.pid").write_text(f"{os.getpid()}\n")       # the board runs in this process
        bindir = self.tmp / "bin"
        bindir.mkdir()
        for name, text in (("osascript", FAKE_OSASCRIPT), ("xdg-open", FAKE_XDG_OPEN)):
            (bindir / name).write_text(text)
            (bindir / name).chmod(0o755)
        real = termlaunch.pane_command(str(self.repo), 0, fresh=True)
        penv = {k: v for k, v in real["env"].items() if k != "CLAUDECODE"}
        penv.update(PATH=f"{bindir}:/usr/bin:/bin", CCBRIDGE_HOME=str(self.home), PYTHONDONTWRITEBYTECODE="1", DISPLAY=":0")

        def cmd(repo_path, pane, *, fresh=False):
            return {"argv": [sys.executable, "-c", PROBE, str(ROOT), port], "cwd": real["cwd"], "env": penv}
        key = webterm.repo_key(str(self.repo))   # its repo's own key: a dir no repo names is `eureka?` (G-13)
        termsess.start(key, str(self.repo), 0, command=cmd)
        d = termsess.pane_dir(key, 0)
        ended = wait_until(lambda: termsess.read_state(d).get("state") not in (None, "running"), timeout=CAP)
        text = (wait_until(lambda: termsess.replay(key, 0), timeout=5) or b"").decode(errors="replace")
        self.assertTrue(ended, f"probe host did not end in {CAP} s: {termsess.read_state(d)} {text!r}")
        self.assertIn("PROBE_END", text)
        self.assertIn("CLAUDECODE False", text)
        self.assertIn("ANCESTRY True", text)
        self.assertIn(f"RC term open --print --port {port} 2", text)              # refused
        self.assertIn(f"RC term open --port {port} 0", text)                      # browser only
        s = termauth.read_secret()
        self.assertTrue(s)
        self.assertNotIn(s, text)
        self.assertNotIn("?k=", text)
        if proctree._linux():
            self.assertIn(f'0;url=http://127.0.0.1:{port}/#/terminal?k={s}"', (bindir / "page").read_text())
            return
        self.assertEqual((bindir / "osascript.stdin").read_text(),
                         f'open location "http://127.0.0.1:{port}/#/terminal?k={s}"\n')


if __name__ == "__main__":
    unittest.main()
