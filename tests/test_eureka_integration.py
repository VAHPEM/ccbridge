# -*- coding: utf-8 -*-
"""Cross-task check of the Eureka parts (store-core, pane, role gate, page layout) with no seam between them patched:
`ccbridge req new` runs the real `orch_reqs._open_pane`, which opens pane 7 through `POST /api/term/eureka` of a real
board server on a thread; the pane's PTY host runs the real launcher with a fake claude, and that fake claude (a real
process below the host) asks `eureka_role.caller_role` who it is; `ccbridge eureka close` removes the role record and
the shell card comes back. Temp HOME and ccbridge home. The one patch: `boardserver.ensure_server` (it would start or
replace a detached server; the thread server stands in for it, on its own free port, never 8765)."""
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import unittest
from unittest import mock

from term_helpers import ROOT, ServerBase, wait_until
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import cli, eureka_role, termsess

REAL_PANE_COMMAND = termsess.pane_command          # the real launcher (termlaunch), captured before any patch

# the panes' `claude`: reports who ccbridge says it is, tries an Eureka-forbidden command, then stays alive
FAKE = """#!{python}
import json, os, subprocess, sys
sys.path.insert(0, {root!r})
from ccbridge import eureka_role
env = {{k: v for k, v in os.environ.items() if k != "CLAUDECODE"}}
refused = subprocess.run([sys.executable, "-m", "ccbridge", "eureka", "open", "--repo", os.getcwd()]
                         if os.environ["CCBRIDGE_TERM_PANE"].endswith(":eureka") else [sys.executable, "-c", ""],
                         cwd={root!r}, env=env, capture_output=True, text=True, timeout=60)
doc = {{"pane": os.environ["CCBRIDGE_TERM_PANE"], "role": list(eureka_role.caller_role()),
       "code": refused.returncode, "err": refused.stderr}}
path = os.path.join({out!r}, "who.%d" % os.getpid())
with open(path + ".tmp", "w") as f:
    json.dump(doc, f)
os.replace(path + ".tmp", path + ".json")
os.execv("/bin/cat", ["/bin/cat"])
"""


class EurekaIntegration(ServerBase):
    CMD = staticmethod(REAL_PANE_COMMAND)

    def setUp(self):
        super().setUp()
        (self.home / "graph-server.pid").write_text(f"{os.getpid()}\n")       # the board runs in this process
        user, self.out = self.tmp / "user", self.tmp / "who"
        user.mkdir()
        self.out.mkdir()
        fake = self.tmp / "fake-claude"
        fake.write_text(FAKE.format(python=sys.executable, root=str(ROOT), out=str(self.out)))
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        env = mock.patch.dict(os.environ, {
            "HOME": str(user), "SHELL": "/bin/sh", "CCBRIDGE_CLAUDE": str(fake),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude-config"), "CCBRIDGE_GRAPH_PORT": str(self.port),
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})
        env.start()
        self.addCleanup(env.stop)
        server = mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "already running"))
        server.start()
        self.addCleanup(server.stop)
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "first"]):
            subprocess.run(["git", "-C", str(self.repo)] + args, check=True, capture_output=True)

    def ccbridge(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        self.assertEqual(code or 0, 0, f"ccbridge {' '.join(argv)}: {out.getvalue()}{err.getvalue()}")
        return out.getvalue()

    def panes(self):
        st, _h, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 200, body)
        return {p["pane"]: p for p in json.loads(body)["panes"]}

    def who(self, count):
        files = wait_until(lambda: len(list(self.out.glob("who.*.json"))) >= count and list(self.out.glob("*.json")),
                           timeout=60)
        self.assertTrue(files, f"fewer than {count} fake claudes reported")
        return {d["pane"].rsplit(":", 1)[1]: d for d in (json.loads(f.read_text()) for f in files)}

    def cards(self, panes):
        return run_node("return T.cards(%s);" % json.dumps(sorted(panes)))

    def test_req_new_opens_pane7_with_role_and_close_removes_it(self):
        repo = os.path.realpath(self.repo)
        # a full tab first: the shell and three Claude panes
        for pane in (0, 1, 2, 3):
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": pane})[0], 200, pane)
        shell = termsess.read_state(termsess.pane_path(self.key, 0))["host_pid"]

        self.ccbridge("goal", "new", "--repo", repo, "--title", "faster start")
        out = self.ccbridge("req", "new", "--repo", repo, "--title", "t", "--kind", "experiment", "--goal", "G-1",
                            "--question", "is B faster than A?", "--decision", "which to ship", "--default", "keep A")
        self.assertIn("REQ-1 created (submitted)", out)
        self.assertIn("Eureka pane of repo: running", out)       # the real _open_pane, no WARNING

        d = termsess.pane_path(self.key, 7)
        role = json.loads((d / "role.json").read_text())
        self.assertEqual((role["role"], os.path.realpath(role["repo"])), ("eureka", repo))
        self.assertEqual(self.panes()[7]["role"], "eureka")

        seen = self.who(4)                                        # panes 1..3 and 7
        self.assertEqual(seen["eureka"]["role"], ["eureka", repo])
        self.assertEqual(seen["eureka"]["code"], 2, seen["eureka"]["err"])        # gated by ancestry, no CLAUDECODE
        self.assertIn("not for the Eureka pane", seen["eureka"]["err"])
        for n in ("1", "2", "3"):
            self.assertEqual(seen[n]["role"], ["factory", None], n)
        self.assertEqual(eureka_role.caller_role(), ("factory", None))            # this process is under no pane

        if NODE is not None:
            self.assertEqual(self.cards(self.panes()), [0, 1, 2, 3])              # no Eureka card in the Terminal tab (G-13: Eureka tab)
        self.assertEqual(termsess.read_state(termsess.pane_path(self.key, 0))["host_pid"], shell)   # still running

        self.ccbridge("req", "cancel", "REQ-1", "--why", "end of the check")
        self.assertIn("closed", self.ccbridge("eureka", "close", "--repo", repo))
        self.assertFalse((d / "role.json").exists())
        left = self.panes()
        self.assertNotIn(7, left)
        self.assertEqual(left[0]["state"], "running")
        self.assertEqual(termsess.read_state(termsess.pane_path(self.key, 0))["host_pid"], shell)
        if NODE is not None:
            self.assertEqual(self.cards(left), [0, 1, 2, 3])                      # the shell card is back
        self.assertFalse(eureka_role.eureka_alive())


if __name__ == "__main__":
    unittest.main()
