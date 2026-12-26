# -*- coding: utf-8 -*-
"""ledgerio.ensure_server replaces a running ccbridge graph server whose code differs from the checkout's (its
`X-Ccbridge-Code` header, none from a server older than the header), only when graph-server.pid names it and that
pid runs `-m ccbridge.graphserver PORT`; a server the pid file does not name and a pid reused by another program are
never stopped; two callers at once start one server."""
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_graph_host import GraphBase, direct  # noqa: E402

from ccbridge import boardproof, graphserver, ledgerio  # noqa: E402

REAL_MAIN_CHECKOUT = graphserver.main_checkout

# a ccbridge graph server from before the code header (mark header only, plain static files)
OLD_SERVER = '''
import functools, http.server, sys

class H(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("X-Ccbridge-Graph", "1")
        super().end_headers()

port, root = int(sys.argv[1]), sys.argv[2]
with http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(H, directory=root)) as s:
    s.serve_forever()
'''


def gone(pid, within=10):
    """True once `pid` (a child of this process, or not) has exited; reaps it when it is our child."""
    end = time.time() + within
    while time.time() < end:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return True
        except ChildProcessError:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
        time.sleep(0.05)
    return False


class TestGraphRestart(GraphBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(graphserver, "main_checkout", return_value=True)   # as from Ve's ~/ccbridge
        p.start()
        self.addCleanup(p.stop)

    def old_server(self, record=True):
        pkg = self.tmp / "old" / "ccbridge"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "graphserver.py").write_text(OLD_SERVER)
        p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(self.port), str(self.runs)],
                             cwd=str(self.tmp / "old"), env=dict(os.environ, PYTHONPATH=str(self.tmp / "old")),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.pids.append(p.pid)
        if record:
            self.home.mkdir(parents=True, exist_ok=True)
            (self.home / "graph-server.pid").write_text(f"{p.pid}\n")
        for _ in range(100):
            if ledgerio._answers(f"http://127.0.0.1:{self.port}/") is not None:
                break
            time.sleep(0.05)
        self.assertEqual(ledgerio._probe(f"http://127.0.0.1:{self.port}/"), (True, None))
        return p

    def pid(self):
        return int((self.home / "graph-server.pid").read_text().split()[0])

    def test_graph_restart_same_code_kept(self):
        self.assertEqual(direct(ledgerio.ensure_server(self.cfg)[1]), "started")
        boardproof.host(self.port, wait=0)       # graph-server.pid names it by now: it gets the login
        pid = self.pid()
        self.assertEqual(ledgerio.ensure_server(self.cfg)[1], "already running")
        self.assertEqual(self.pid(), pid)
        self.assertEqual(ledgerio._probe(f"http://127.0.0.1:{self.port}/")[1], graphserver.fingerprint())

    def test_graph_restart_fingerprint_plugin_dir_from_config(self):
        """The fingerprint covers the plugin packages ext would load (config `plugins`), not a `plugins/` beside the
        package: a change in a temporary plugin dir changes it; an in-tree `plugins/` does not count."""
        root = self.home / "checkout"
        pkg, plugs = root / "ccbridge", self.tmp / "plugdir"
        mast, tok = plugs / "ccbridge_mast", plugs / "ccbridge_tokaudit" / "sub"
        for d in (pkg, mast, tok, root / "plugins" / "x"):
            d.mkdir(parents=True)
        (pkg / "a.py").write_text("A = 1\n")
        (mast / "b.py").write_text("B = 1\n")
        (tok / "c.py").write_text("C = 1\n")
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({"plugins": {"mast": str(plugs), "tokaudit": str(plugs)}}))
        names = [n for n, _ in graphserver.plugin_files()]
        self.assertEqual(names, ["ccbridge_mast/b.py", "ccbridge_tokaudit/sub/c.py"])
        seen = [graphserver.fingerprint(pkg)]
        (mast / "b.py").write_text("B = 2\n")                      # a Mast plugin-only change
        seen.append(graphserver.fingerprint(pkg))
        (tok / "c.py").write_text("C = 2\n")                       # a token-audit plugin change, in a subpackage
        seen.append(graphserver.fingerprint(pkg))
        (pkg / "a.py").write_text("A = 2\n")
        seen.append(graphserver.fingerprint(pkg))
        self.assertEqual(len(set(seen)), 4)
        (root / "plugins" / "x" / "d.py").write_text("D = 1\n")    # the old in-tree place: not loaded, not counted
        self.assertEqual(graphserver.fingerprint(pkg), seen[-1])

    def test_graph_restart_fingerprint_covers_macos_folder(self):
        """A Mac's board and merge runner load `ccbridge/macos/`: a change there is new code, under its own name."""
        pkg = self.tmp / "tree" / "ccbridge"
        (pkg / "macos").mkdir(parents=True)
        (pkg / "a.py").write_text("A = 1\n")
        seen = [graphserver.fingerprint(pkg)]
        (pkg / "macos" / "a.py").write_text("A = 1\n")
        seen.append(graphserver.fingerprint(pkg))
        (pkg / "macos" / "a.py").write_text("A = 2\n")
        seen.append(graphserver.fingerprint(pkg))
        self.assertEqual(len(set(seen)), 3)

    def test_graph_restart_fingerprint_plugin_default_dirs(self):
        """No `plugins` in the config: the default dirs ext loads (in the suite: the plugin checkouts)."""
        from ccbridge import ext
        files = dict(graphserver.plugin_files())
        for n in ext.NAMES:
            init = os.path.join(ext.plugin_dir(n)[0], "ccbridge_" + n, "__init__.py")
            self.assertEqual(str(files["ccbridge_%s/__init__.py" % n]), init)
        other = self.tmp / "copy"
        (other / "ccbridge_mast").mkdir(parents=True)
        (other / "ccbridge_mast" / "__init__.py").write_text("X = 1\n")
        self.assertNotEqual(graphserver.fingerprint(plugin_dirs={"mast": str(other)}), graphserver.fingerprint())

    def test_graph_restart_changed_code_replaced(self):
        ledgerio.ensure_server(self.cfg)
        old = self.pid()
        self.pids.append(old)
        with mock.patch.object(graphserver, "current_code", return_value="0" * 16):   # the checkout changed
            _, what = ledgerio.ensure_server(self.cfg)
        self.assertEqual(direct(what), f"replaced the graph server running other code (pid {old}); started")
        boardproof.host(self.port, wait=0)       # graph-server.pid names the new one
        self.assertTrue(gone(old))
        self.assertNotEqual(self.pid(), old)
        self.assertEqual(self.get(f"127.0.0.1:{self.port}")[0], 200)

    def test_graph_restart_server_older_than_the_header_replaced(self):
        p = self.old_server()
        _, what = ledgerio.ensure_server(self.cfg)
        self.assertIn(f"replaced the graph server running other code (pid {p.pid})", what)
        p.wait(timeout=10)
        st, body, _ = self.get(f"127.0.0.1:{self.port}", "/api/runs.json")      # the new endpoints answer
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["schema"], "ccbridge.runs/2")

    def test_graph_restart_unrecorded_server_left_alone(self):
        p = self.old_server(record=False)
        _, what = ledgerio.ensure_server(self.cfg)
        self.assertIn("graph-server.pid does not name it: left alone", what)
        time.sleep(0.2)
        self.assertIsNone(p.poll())
        self.assertFalse((self.home / "graph-server.pid").exists())

    def test_graph_restart_pid_reused_by_another_program_left_alone(self):
        p = self.old_server(record=False)
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.pids.append(other.pid)
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "graph-server.pid").write_text(f"{other.pid}\n")
        _, what = ledgerio.ensure_server(self.cfg)
        self.assertIn("left alone", what)
        time.sleep(0.2)
        self.assertIsNone(p.poll())
        self.assertIsNone(other.poll())

    def test_graph_restart_other_port_in_pid_file_left_alone(self):
        # graph-server.pid names a ccbridge graph server, but one serving another port: not the one answering here
        p = self.old_server(record=False)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "-m", "ccbridge.graphserver",
                                  str(self.port + 1), "x"], start_new_session=True)
        self.pids.append(other.pid)
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "graph-server.pid").write_text(f"{other.pid}\n")
        _, what = ledgerio.ensure_server(self.cfg)
        self.assertIn("left alone", what)
        self.assertIsNone(p.poll())
        self.assertIsNone(other.poll())

    def test_graph_restart_other_checkout_left_alone(self):
        """R3 F2: a task worktree / copy with other code never stops the live server."""
        ledgerio.ensure_server(self.cfg)
        old = self.pid()
        with mock.patch.object(graphserver, "main_checkout", return_value=False), \
                mock.patch.object(graphserver, "current_code", return_value="0" * 16):
            _, what = ledgerio.ensure_server(self.cfg)
        self.assertIn("only the main ccbridge checkout replaces it", what)
        self.assertIn("left alone", what)
        self.assertEqual(self.pid(), old)
        os.kill(old, 0)                                   # still running
        self.assertEqual(ledgerio._probe(f"http://127.0.0.1:{self.port}/")[1], graphserver.fingerprint())

    def test_graph_restart_after_a_plugin_repo_finish(self):
        """Review F1: a finish / merge-queue batch on a plugin repo the board loads restarts a board on other code;
        an unrelated repo never does."""
        from ccbridge import ext, orchestrator
        plug, other = self.tmp / "ccbridge-mast", self.tmp / "other"
        (plug / "ccbridge_mast").mkdir(parents=True)
        other.mkdir()
        cfg = dict(self.cfg, plugins={"mast": str(plug), "tokaudit": str(self.tmp / "nowhere")})
        with mock.patch.object(ext, "plugin_dir", getattr(ext.plugin_dir, "real", ext.plugin_dir)), \
                mock.patch.object(ledgerio, "_probe", return_value=(True, "stale-code")), \
                mock.patch.object(ledgerio, "ensure_server", return_value=("http://127.0.0.1:1", "restarted")) as es:
            self.assertEqual(orchestrator.restart_board(cfg, str(other)), [])
            es.assert_not_called()
            self.assertEqual(orchestrator.restart_board(cfg, str(plug)), ["run board http://127.0.0.1:1: restarted"])
            es.assert_called_once_with(cfg)

    def test_graph_restart_main_checkout_rule(self):
        mc = REAL_MAIN_CHECKOUT
        main, wt, copy = self.tmp / "main", self.tmp / "wts" / "t1", self.tmp / "copy"
        (main / ".git").mkdir(parents=True)
        wt.mkdir(parents=True)
        (wt / ".git").write_text("gitdir: /x/.git/worktrees/t1\n")
        copy.mkdir()
        cfg = {"worktrees_dir": str(self.tmp / "wts")}
        self.assertTrue(mc(cfg, main))
        self.assertFalse(mc(cfg, wt))                     # a linked worktree
        self.assertFalse(mc(cfg, copy))                   # a copy without git
        (wt / ".git").unlink()
        (wt / ".git").mkdir()
        self.assertFalse(mc(cfg, wt))                     # a full clone under worktrees_dir
        self.assertTrue(mc({}, wt))

    def test_graph_restart_worker_graph_refused(self):
        """R3 F2: `ccbridge graph` inside a worker session is refused before it reaches the server."""
        import contextlib
        import io
        from ccbridge import cli, orchestrator
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), contextlib.redirect_stderr(err), \
                mock.patch.object(orchestrator, "write_graph") as wg:
            rc = cli.main(["graph", "t1"])
        self.assertEqual(rc, 2)
        self.assertIn("refused: CLAUDECODE is set", err.getvalue())
        wg.assert_not_called()

    def test_graph_restart_concurrent_callers_start_one(self):
        out = []
        ths = [threading.Thread(target=lambda: out.append(ledgerio.ensure_server(self.cfg)[1])) for _ in range(3)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        self.assertEqual(sorted(map(direct, out)), ["already running", "already running", "started"])
        self.assertEqual(graphserver.own_server(self.home / "graph-server.pid", self.port), self.pid())


if __name__ == "__main__":
    unittest.main()
