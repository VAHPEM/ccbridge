# -*- coding: utf-8 -*-
"""G-9b T38: the two defects the first real repo-test run (T37) found.

1. The stage lies outside the run folder (`~/.ccbridge/mast-stage/<task>/stage`): beacon's PreToolUse hook refuses
   every MCP call naming the run folder, so the step-2 upload_file never reached Mast. The worker still cannot write
   it (sandbox denyWrite, Edit deny rules), and the gate still checks the staged file at step 2.
2. The snapshot is the base tree plus the worker's visible changes: a tracked file the sandbox hides stays as in the
   base; a changed file that cannot be read fails the command."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_mast_repotest import RepoTestBase, git  # noqa: E402

from ccbridge import config, mast_policy, mast_protect, mast_repotest, mast_sandbox, orch_finish  # noqa: E402

BEACON_HOME = os.path.expanduser(config.DEFAULTS["beacon_home"])
BEACON_PY = os.path.expanduser(config.DEFAULTS["beacon_python"])
HAS_BEACON = os.path.isfile(os.path.join(BEACON_HOME, "beacon", "hooks.py")) and os.access(BEACON_PY, os.X_OK)

# beacon's own PreToolUse check, run by beacon's python (never imported here): roots as `hooks.protected_paths`
# makes them (the run dir and the beacon package), the step-2 upload_file call as Claude Code passes it to the hook.
PROBE = r"""
import json, os, sys
import beacon.hooks as h
run, tool, args = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
roots = [os.path.realpath(run), os.path.realpath(os.path.dirname(os.path.abspath(h.__file__)))]
print(json.dumps({"reason": h.guard(tool, args, roots, {}, None, run)}))
"""


def beacon_guard(run, local_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BEACON", "PYTHON"))}
    env["PYTHONPATH"] = BEACON_HOME
    args = {"host": "kali", "local_path": local_path, "name": "ccb-t1/repo.tar"}
    p = subprocess.run([BEACON_PY, "-s", "-c", PROBE, run, "mcp__mast__upload_file",
                        json.dumps(args)], capture_output=True, text=True, timeout=120, env=env,
                       stdin=subprocess.DEVNULL, cwd=run)
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout.strip().splitlines()[-1])["reason"]


class StageHome(RepoTestBase):
    def setUp(self):
        super().setUp()
        self.home = self.tmp / "ccb"
        self.run_dir = self.tmp / "beacon-runs" / "t1"
        self.run_dir.mkdir(parents=True)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        opts = mast_policy.with_stage(dict(self.gate.options, stage=None))
        self.gate = mast_repotest.RepoTestGate(opts)
        self.staged = Path(opts["stage"])


class TestRepoTestStageOutside(StageHome):
    def test_repo_test_stage_outside_run_folder(self):
        stage = mast_policy.stage_dir("t1")
        self.assertEqual(stage, str(self.home / "mast-stage" / "t1" / "stage"))
        run = os.path.realpath(self.run_dir)
        self.assertFalse(os.path.realpath(stage).startswith(run + os.sep), stage)
        self.assertEqual(mast_policy.with_stage({"task": "t1"})["stage"], stage)
        for bad in ("", "..", "a/b", "."):
            with self.assertRaises(mast_policy.MastError):
                mast_policy.stage_dir(bad)

    @unittest.skipUnless(HAS_BEACON, "beacon (beacon_home / beacon_python) is not installed")
    def test_repo_test_stage_outside_beacon_hook_lets_step2_through(self):
        d = self.up(self.archive(self.base))
        self.assertEqual(d.facts.get("rule"), "staged", d.reason)
        staged = d.facts["staged"]
        self.assertIsNone(beacon_guard(str(self.run_dir), staged))       # the step-2 call reaches Mast
        old = os.path.join(self.run_dir, "mast", "stage", os.path.basename(staged))     # the T36 place: refused
        self.assertIn("beacon supervisor", beacon_guard(str(self.run_dir), old) or "")
        self.assertEqual(self.up(staged).action, "allow")

    def test_repo_test_stage_outside_worker_write_routes_denied(self):
        with mock.patch.object(mast_protect, "_ifconfig", lambda: ""), \
                mock.patch.object(mast_sandbox, "lab_hosts", lambda src: []):
            sp = mast_sandbox.spec(str(self.wt), str(self.run_dir), "", "")
        stage = mast_policy.stage_dir("t1")
        root = str(self.home / "mast-stage")
        dw = [v for k, v, _ in sp["sandbox"] if k[-1] == "denyWrite"]
        self.assertIn(root, dw)                                         # Bash: the OS sandbox
        self.assertTrue(any(stage.startswith(d + os.sep) for d in dw))
        self.assertIn(f"Edit(/{root}/**)", sp["deny"])                  # Write / Edit / NotebookEdit: Edit rules
        self.assertIn(("permissions", "blockWritesOutsideWorkingDirectories"),
                      [k for k, v, _ in sp["sandbox"] if v is True])
        mcp = mast_protect.worker_mcp_rules(cfg={})                    # file-writing MCP servers: denied
        self.assertIn("mcp__plugin_desktop-commander_desktop-commander__*", mcp)
        self.assertIn("mcp__filesystem__*", mcp)

    def test_repo_test_stage_outside_gate_refuses_bad_staged_file(self):
        staged = Path(self.up(self.archive(self.base)).facts["staged"])
        self.assertEqual(staged.parent, self.staged)
        os.chmod(staged, 0o600)
        data = bytearray(staged.read_bytes())
        data[data.index(b"print(1)") + 6] = ord("9")
        staged.write_bytes(bytes(data))
        self.assertDenied(self.up(staged), "upload refused")            # content no longer matches its name
        staged.unlink()
        staged.mkdir()                                                  # not a regular file
        self.assertDenied(self.up(staged), "upload refused")
        staged.rmdir()
        os.mkfifo(staged)
        self.assertDenied(self.up(staged), "upload refused")
        fifo = self.stage / "f.tar"                                     # the outbox: the worker can make one there
        os.mkfifo(fifo)
        self.assertDenied(self.up(fifo), "upload refused")              # refused, never a gate hung in open()

    def test_repo_test_stage_outside_removed_at_teardown(self):
        self.up(self.archive(self.base))
        home = self.home / "mast-stage" / "t1"
        self.assertTrue(any(self.staged.iterdir()))
        t = mock.Mock(id="t1", data={})
        lines = orch_finish.strip_mast(t)
        self.assertFalse(home.exists())
        self.assertTrue(any("removed the repo-test stage" in x for x in lines), lines)
        self.assertEqual(orch_finish.strip_mast(t), [])


class TestRepoTestSnapshotHidden(RepoTestBase):
    """The snapshot of T37 lost the coach's read-denied vendor/ folder: the tests failed on import on the VM."""

    def setUp(self):
        super().setUp()
        (self.wt / "vendor").mkdir()
        (self.wt / "vendor" / "lib.py").write_text("VENDORED = 1\n")
        (self.wt / "c.py").write_text("C = 1\n")
        (self.wt / "gone.py").write_text("G = 1\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-qm", "with vendor")
        self.base = git(self.wt, "rev-parse", "HEAD").decode().strip()
        self.addCleanup(self._unhide)

    def _unhide(self):
        for p in (self.wt / "vendor", self.wt / "c.py"):
            if p.exists():
                os.chmod(p, 0o755 if p.is_dir() else 0o644)

    def snapshot(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(["/bin/sh", "-c", mast_repotest.snapshot_cmd(self.base)], cwd=self.wt, env=env,
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)

    def snapgit(self, *args):
        return git(self.wt, *args, env={"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(self.wt / "tmp" / "repo-test" / "objects")})

    def tree(self, commit):
        out = self.snapgit("ls-tree", "-r", commit)
        return {ln.split("\t", 1)[1]: ln.split()[2] for ln in out.decode().splitlines()}

    def test_repo_test_snapshot_hidden_tracked_file_keeps_base_blob(self):
        (self.wt / "a.py").write_text("print(2)\n")                     # changed
        (self.wt / "new.py").write_text("N = 1\n")                      # untracked, new
        (self.wt / "gone.py").unlink()                                  # removed
        base = self.tree(self.base)
        os.chmod(self.wt / "vendor", 0)                                 # what the sandbox's denyRead does
        p = self.snapshot()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        commit = p.stdout.strip().splitlines()[-1]
        got = self.tree(commit)
        self.assertEqual(got["vendor/lib.py"], base["vendor/lib.py"])
        self.assertEqual(got["c.py"], base["c.py"])
        self.assertNotEqual(got["a.py"], base["a.py"])
        self.assertIn("new.py", got)
        self.assertNotIn("gone.py", got)
        self.assertFalse(any(k.startswith("tmp/") for k in got), got)
        self.assertEqual(self.snapgit("rev-parse", f"{commit}^").decode().strip(), self.base)
        os.chmod(self.wt / "vendor", 0o755)
        self.assertTrue((self.wt / "tmp" / "repo-test" / f"{commit}.tar").is_file())
        self.assertEqual(git(self.wt, "status", "--porcelain", "--", "a.py").decode()[:2], " M")   # real index

    def test_repo_test_snapshot_hidden_changed_unreadable_file_fails(self):
        (self.wt / "c.py").write_text("C = 2  # changed\n")
        os.chmod(self.wt / "c.py", 0)
        p = self.snapshot()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertFalse(list((self.wt / "tmp" / "repo-test").glob("*.tar")))


if __name__ == "__main__":
    unittest.main()
