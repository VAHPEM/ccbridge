# -*- coding: utf-8 -*-
"""ledgerio.ensure_server starts this home's board and replaces a running one whose code differs from the checkout's (its
record's `code`), only from the main checkout; a program on the socket that is not proven to be the board is never
stopped; two callers at once start one server. A board never answers with a file of a run."""
import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tmp_owner  # noqa: E402
from board_http import allow_board  # noqa: E402

from ccbridge import boardserver, boardsock, graphserver, ledgerio  # noqa: E402

REAL_MAIN_CHECKOUT = graphserver.main_checkout


def direct(what):
    """`ensure_server`'s result without the direct spawn's reason (no service in tests)."""
    return what.split(" (directly: ")[0]


def other_board(folder, home, runs, first="", **env):
    """A board of an earlier version, started by its own code as a process (`first`: a line it runs before it listens):
    this package, copied to `folder` with other code. -> the process, once it answers."""
    shutil.copytree(graphserver.PKG, Path(folder) / "ccbridge", ignore=shutil.ignore_patterns("__pycache__", "vendor"))
    f = Path(folder) / "ccbridge" / "graphserver.py"
    f.write_text(f.read_text().replace('if __name__ == "__main__":\n', 'if __name__ == "__main__":\n' + "".join(
        "    " + ln + "\n" for ln in first.splitlines() if ln)) + "# an earlier version\n")
    p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", "8765", str(runs)], cwd=str(folder),
                         env=dict(os.environ, PYTHONPATH=str(folder), CCBRIDGE_HOME=str(home), **env),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.monotonic() + 60
    while (boardserver.running() or {}).get("pid") != p.pid:
        if p.poll() is not None or time.monotonic() > end:
            p.kill()
            raise AssertionError(f"the earlier board does not answer ({p.wait()})")
        time.sleep(0.05)
    return p


class GraphBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccbridge-graph-"))
        self.addCleanup(tmp_owner.remove, self.tmp)
        self.home, self.runs = self.tmp / "home", self.tmp / "runs"
        (self.runs / "r1").mkdir(parents=True)
        (self.runs / "r1" / "graph.json").write_text('{"schema": "graph", "nodes": []}')
        self.cfg = {"beacon_runs": str(self.runs)}
        for p in (mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)}),
                  mock.patch.object(boardserver, "SPAWN_WAIT", 60.0)):          # a loaded machine
            p.start()
            self.addCleanup(p.stop)
        allow_board(self.addCleanup, self.home)

    def get(self, path="/api/run/r1.json"):
        return boardsock.request("GET", path)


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

    def old_server(self):
        p = other_board(self.tmp / "old", self.home, self.runs)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def pid(self):
        return boardsock.state()["pid"]

    def test_graph_restart_same_code_kept(self):
        self.assertEqual(direct(ledgerio.ensure_server(self.cfg)), "started")
        pid = self.pid()
        st, _, body = self.get()
        self.assertEqual((st, json.loads(body)["schema"]), (200, "graph"))
        self.assertEqual(self.get("/r1/graph.json")[0], 404)              # no file, no directory listing
        self.assertEqual(ledgerio.ensure_server(self.cfg), "already running")
        self.assertEqual(self.pid(), pid)
        self.assertEqual(boardsock.state()["code"], graphserver.fingerprint())

    def test_load_robust_graph_server_slow_start(self):
        # a loaded machine: the server needs 3.5 s before it listens
        real = subprocess.Popen

        def slow_popen(args, *a, **kw):
            if "ccbridge.graphserver" in args:
                args = ["/bin/sh", "-c", 'sleep 3.5; exec "$0" "$@"', *args]
            return real(args, *a, **kw)
        with mock.patch.object(boardserver.subprocess, "Popen", slow_popen):
            self.assertEqual(direct(ledgerio.ensure_server(self.cfg)), "started")
        self.assertEqual(self.get()[0], 200)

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
        with mock.patch.object(graphserver, "current_code", return_value="0" * 16):   # the checkout changed
            what = ledgerio.ensure_server(self.cfg)
        self.assertEqual(direct(what), f"replaced the board running other code (pid {old}); started")
        self.assertTrue(gone(old))
        self.assertNotEqual(self.pid(), old)
        self.assertEqual(self.get()[0], 200)

    def test_graph_restart_earlier_version_replaced(self):
        p = self.old_server()
        self.assertNotEqual(boardsock.state()["code"], graphserver.fingerprint())
        what = ledgerio.ensure_server(self.cfg)
        self.assertIn(f"replaced the board running other code (pid {p.pid})", what)
        p.wait(timeout=10)
        self.assertEqual(boardsock.state()["code"], graphserver.fingerprint())
        self.assertEqual(self.get("/api/runs.json")[0], 200)

    def test_graph_restart_program_the_record_does_not_name_left_alone(self):
        p = subprocess.Popen([sys.executable, "-c", "from ccbridge import boardsock; import time; s = boardsock.listen(); "
                              "print('up', flush=True); time.sleep(60)"], cwd=str(graphserver.PKG.parent),
                             stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.assertEqual(p.stdout.readline(), b"up\n")
        for named in (None, os.getpid()):
            if named:
                (self.home / "run" / "board.json").write_text(json.dumps({"pid": named, "code": "0" * 16, "by": "direct",
                                                                          "why": "", "ts": time.time()}))
            self.assertIn("not started: ", ledgerio.ensure_server(self.cfg))
            self.assertIsNone(p.poll())

    def test_graph_restart_not_ours_to_stop(self):
        self.old_server()
        with mock.patch.object(boardserver.os, "kill", side_effect=PermissionError("not permitted")):
            what = ledgerio.ensure_server(self.cfg)      # no traceback: reported, nothing started
        self.assertIn("could not be stopped", what)

    def test_graph_restart_other_checkout_left_alone(self):
        """R3 F2: a task worktree / copy with other code never stops the live server."""
        ledgerio.ensure_server(self.cfg)
        old = self.pid()
        with mock.patch.object(graphserver, "main_checkout", return_value=False), \
                mock.patch.object(graphserver, "current_code", return_value="0" * 16):
            what = ledgerio.ensure_server(self.cfg)
        self.assertIn("only the main ccbridge checkout replaces it", what)
        self.assertIn("left alone", what)
        self.assertEqual(self.pid(), old)
        os.kill(old, 0)                                   # still running
        self.assertEqual(boardsock.state()["code"], graphserver.fingerprint())

    def test_graph_restart_after_a_plugin_repo_finish(self):
        """Review F1: a finish / merge-queue batch on a plugin repo the board loads restarts a board on other code;
        an unrelated repo never does."""
        from ccbridge import ext, orchestrator
        plug, other = self.tmp / "ccbridge-mast", self.tmp / "other"
        (plug / "ccbridge_mast").mkdir(parents=True)
        other.mkdir()
        cfg = dict(self.cfg, plugins={"mast": str(plug), "tokaudit": str(self.tmp / "nowhere")})
        with mock.patch.object(ext, "plugin_dir", getattr(ext.plugin_dir, "real", ext.plugin_dir)), \
                mock.patch.object(boardserver, "running", return_value={"pid": 1, "code": "stale-code"}), \
                mock.patch.object(ledgerio, "ensure_server", return_value="restarted") as es:
            self.assertEqual(orchestrator.restart_board(cfg, str(other)), [])
            es.assert_not_called()
            self.assertEqual(orchestrator.restart_board(cfg, str(plug)), ["run board: restarted"])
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
        ths = [threading.Thread(target=lambda: out.append(ledgerio.ensure_server(self.cfg))) for _ in range(3)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        self.assertEqual(sorted(map(direct, out)), ["already running", "already running", "started"])
        self.assertEqual(boardsock.state()["code"], graphserver.fingerprint())


if __name__ == "__main__":
    unittest.main()
