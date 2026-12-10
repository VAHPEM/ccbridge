# -*- coding: utf-8 -*-
"""G-9b T39: two findings of the successful real repo-test run (T37b).

1. The worker builds the staged path itself (stage folder in full + sha256 of its tar): a path copied out of the
   gate's answer could carry Mast's `⟦untrusted-quote⟧` marks.
2. The snapshot leaves out the harness files and beacon's worker-rules block of CLAUDE.md."""
import hashlib
import json
import os
import shlex
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from test_mast_repotest import RepoTestBase, git  # noqa: E402
from test_mast_repotest_t38 import BEACON_HOME, BEACON_PY, HAS_BEACON  # noqa: E402

from ccbridge import harness, mast_policy, mast_repotest, orch_mast  # noqa: E402

BLOCK = "<!-- beacon:worker-rules:begin -->\n# Beacon worker rules\n\n- rule\n<!-- beacon:worker-rules:end -->\n"
HARNESS = [".mcp.json", ".claude/settings.local.json", ".claude/settings.json", ".claude/beacon",
           ".claude/beacon-setup.json", "CLAUDE.md.beacon-bak", ".mcp.json.beacon-bak",
           "CLAUDE.md.beacon-bak.old", ".claude/settings.local.json.beacon-bak.old.2"]


class TestRepoTestStagedPath(RepoTestBase):
    def test_repo_test_staged_path_prompt_gives_folder_and_rule(self):
        (self.tmp / "real").mkdir()
        (self.tmp / "link").symlink_to(self.tmp / "real")             # the gate compares real paths
        t = types.SimpleNamespace(id="t1", data={"workdir": str(self.wt), "mast_auto": {"repo_test": {
            "hosts": ["kali"], "commits": [self.base], "base": self.base}}})
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "link")}):
            text = orch_mast.repo_test_paragraph(t)
        folder = str(self.tmp / "real" / "mast-stage" / "t1" / "stage")
        self.assertIn(f"local_path={folder}/<sha256 of the tar>.tar", text)
        self.assertIn("shasum -a 256", text)
        self.assertNotIn("<task id>", text)

    def test_repo_test_staged_path_gate_answer_gives_rule_not_hash(self):
        tar = self.archive(self.base)
        sha = hashlib.sha256(tar.read_bytes()).hexdigest()
        d = self.up(tar)
        self.assertEqual(d.facts["rule"], "staged", d.reason)
        self.assertIn(f"local_path={self.staged}/<sha256 of the tar>.tar", d.reason)
        self.assertIn("shasum -a 256", d.reason)
        self.assertNotIn(sha, d.reason)                                # nothing to copy that Mast could quote-mark
        got = self.up(f"{self.staged}/{sha}.tar")                      # the path built by the rule
        self.assertEqual((got.action, got.facts["rule"]), ("allow", "upload"), got.reason)

    def test_repo_test_staged_path_refusal_repeats_the_rule(self):
        self.up(self.archive(self.base))
        d = self.up(self.staged / "⟦untrusted-quote⟧.tar")
        self.assertDenied(d, "not a staged copy", f"local_path={self.staged}/<sha256 of the tar>.tar",
                          "shasum -a 256")


class TestRepoTestHarness(RepoTestBase):
    def write(self, rel, text):
        p = self.wt / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode())

    def commit(self, **files):
        for rel, text in files.items():
            self.write(rel, text)
            git(self.wt, "add", "-f", rel)
        git(self.wt, "commit", "-qm", "more")
        self.base = git(self.wt, "rev-parse", "HEAD").decode().strip()

    def wire(self):
        for rel in HARNESS:
            self.write(rel, "harness\n")

    def snapshot(self):
        """-> {path: content} of the snapshot commit, read from its tar's commit."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        p = subprocess.run(["/bin/sh", "-c", mast_repotest.snapshot_cmd(self.base)], cwd=self.wt, env=env,
                           capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        commit = p.stdout.strip().splitlines()[-1]
        alt = {"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(self.wt / "tmp" / "repo-test" / "objects")}
        names = git(self.wt, "ls-tree", "-r", "--name-only", commit, env=alt).decode().splitlines()
        return {n: git(self.wt, "cat-file", "blob", f"{commit}:{n}", env=alt).decode() for n in names}

    def test_repo_test_harness_files_and_block_left_out(self):
        self.commit(**{"CLAUDE.md": "# map\n", ".claude/rules/r.md": "r\n"})
        self.wire()
        self.write("CLAUDE.md", "# map\n\n" + BLOCK)
        self.write("new.py", "N = 1\n")
        got = self.snapshot()
        self.assertEqual(sorted(got), [".claude/rules/r.md", "CLAUDE.md", "a.py", "new.py"])
        self.assertEqual(got["CLAUDE.md"], "# map\n")

    def test_repo_test_harness_block_only_keeps_base_bytes(self):
        self.commit(**{"CLAUDE.md": "# map"})                          # no newline at the end: beacon adds one
        self.write("CLAUDE.md", "# map\n\n" + BLOCK)
        self.assertEqual(self.snapshot()["CLAUDE.md"], "# map")

    def test_repo_test_harness_real_change_outside_block_kept(self):
        self.commit(**{"CLAUDE.md": "# map\nold\n"})
        self.write("CLAUDE.md", "# map\nnew\n\n" + BLOCK + "after\n")
        self.assertEqual(self.snapshot()["CLAUDE.md"], "# map\nnew\nafter\n")

    def test_repo_test_harness_claude_md_made_by_beacon_left_out(self):
        self.write("CLAUDE.md", BLOCK)
        self.assertNotIn("CLAUDE.md", self.snapshot())

    def test_repo_test_harness_new_claude_md_of_the_repo_kept(self):
        self.write("CLAUDE.md", "mine\n\n" + BLOCK)
        self.assertEqual(self.snapshot()["CLAUDE.md"], "mine\n")

    def test_repo_test_harness_tracked_wired_file_stays_as_base(self):
        self.commit(**{".mcp.json": "{}\n"})
        self.write(".mcp.json", '{"mcpServers": {"beacon": {}}}\n')
        self.assertEqual(self.snapshot()[".mcp.json"], "{}\n")

    def test_repo_test_harness_linked_claude_md(self):
        self.write("AGENTS.md", "agents\n")
        (self.wt / "CLAUDE.md").symlink_to("AGENTS.md")
        git(self.wt, "add", "AGENTS.md", "CLAUDE.md")
        self.commit()
        self.write("AGENTS.md", "agents\n\n" + BLOCK)
        self.assertEqual(self.snapshot()["AGENTS.md"], "agents\n")

    def test_repo_test_harness_list_is_orchestrators(self):
        from ccbridge import orch_base, orch_finish
        self.assertIs(orch_base.WIRED_FILES, harness.WIRED_FILES)
        self.assertIs(orch_finish.WIRED_FILES, harness.WIRED_FILES)

    @unittest.skipUnless(HAS_BEACON, "beacon-frozen is not installed")
    def test_repo_test_harness_command_passes_beacons_guard(self):
        """The worker runs the command under beacon's guard, which refuses a Bash command naming a wired file."""
        probe = ("import json, os, sys\nimport beacon.hooks as h\nrun = sys.argv[1]\n"
                 "roots = [os.path.realpath(run), os.path.realpath(os.path.dirname(os.path.abspath(h.__file__)))]\n"
                 "print(json.dumps(h.guard('Bash', {'command': sys.argv[2]}, roots, {}, None, os.getcwd())))\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BEACON", "PYTHON"))}
        env["PYTHONPATH"] = BEACON_HOME

        # As in a real task: the run folder and the worktree both carry the task id, ccbridge is installed elsewhere.
        task = "t1207-000000-some-repo-task"
        run, wt = self.tmp / "beacon-runs" / task, self.tmp / "worktrees" / task
        run.mkdir(parents=True)
        wt.mkdir(parents=True)

        def guard(command):
            p = subprocess.run([BEACON_PY, "-s", "-c", probe, str(run), command], capture_output=True,
                               text=True, timeout=120, env=env, stdin=subprocess.DEVNULL, cwd=wt)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            return json.loads(p.stdout.strip().splitlines()[-1])

        from ccbridge import harness as core_harness       # the default: core's harness.py, wherever ccbridge is
        self.assertIn(shlex.quote(os.path.abspath(core_harness.__file__)), mast_repotest.snapshot_cmd(self.base))
        cmd = mast_repotest.snapshot_cmd(self.base, "/opt/tools/ccbridge/ccbridge/harness.py")
        self.assertIn("/opt/tools/ccbridge/ccbridge/harness.py", cmd)
        self.assertIsNone(guard(cmd))
        self.assertTrue(guard("git add -- . ':(exclude).mcp.json'"))     # why the list is not in the command
        # A command holding the task id is refused (its `$C.tar` target is not computable): ccbridge must not be
        # run from a task's own worktree when it writes the prompt.
        self.assertTrue(guard(cmd.replace("/opt/tools/ccbridge", str(wt))))


if __name__ == "__main__":
    unittest.main()
