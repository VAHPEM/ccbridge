# -*- coding: utf-8 -*-
"""`task new --repo-test HOSTS [--repo-test-commit SHA]`: Mast's repo-test gate plugin for a task whose lab work is
running its repo's tests. The record (task.json `mast_auto.repo_test`), decisions.md / `task show`, the policy copy's
[gate] table, the plugin copy under <run>/mast/plugin with its sha256, the server's PYTHONPATH, the worker prompt's
paragraph; the refusals change nothing; without the flag everything is as before."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mast_auto import TOMLLIB, WIRES, WHY, AutoBase  # noqa: E402

from ccbridge import logmast, mast, mast_guard, mast_policy, orch_mast, tasks  # noqa: E402
from ccbridge.mast_policy import MastError  # noqa: E402


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@x")
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


class RepoTestBase(AutoBase):
    def git_repo(self):
        d = self.dir()
        git(d, "init", "-q")
        (d / "a.py").write_text("x = 1\n")
        git(d, "add", "a.py")
        git(d, "commit", "-qm", "base")
        (d / "b.py").write_text("y = 1\n")
        git(d, "add", "b.py")
        git(d, "commit", "-qm", "second")
        return d

    def rt_task(self, *more, repo=None, check=True):
        repo = repo or self.git_repo()
        before = {t.id for t in tasks.all_tasks()}
        p = self.cc("task", "new", "--repo", str(repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--allow-labhand", *more, check=check)
        new = [t for t in tasks.all_tasks() if t.id not in before]
        return (new[0] if new else None), p


class TestRepoTestWiring(RepoTestBase):
    @WIRES
    def test_repo_test_record_log_policy_plugin_prompt(self):
        repo = self.git_repo()
        first = git(repo, "rev-parse", "HEAD~1")
        t, p = self.rt_task("--hold", "kali", "--hold", "utm", "--repo-test", "kali,windows",
                            "--repo-test-commit", first[:8], repo=repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("repo-test: hosts kali, windows", p.stdout)
        self.wait_job(t)
        t = tasks.resolve(t.id)
        base = t.data["base_commit"]
        git_dir = os.path.realpath(str(repo / ".git"))      # recorded at creation (R6 P5), never the worktree's .git
        self.assertEqual(t.data["mast_auto"]["repo_test"], {"hosts": ["kali", "windows"], "commits": [base, first],
                                                            "base": base, "git_dir": git_dir})
        line = f"(repo-test: hosts kali, windows; commits {base[:7]}, {first[:7]})"
        self.assertIn("Mast on (automatic) " + line, t.p("decisions.md").read_text())
        self.assertIn("mast on " + line, self.cc("task", "show", t.id).stdout)
        mdir = t.data["mast_dir"]
        pol = Path(mdir, "policy.toml").read_text()
        self.assertIn('\n[gate]\nplugin = "ccb_repotest:RepoTestGate"\n', pol)
        self.assertIn('hosts = ["kali", "windows"]', pol)
        self.assertIn(f'base = "{base}"', pol)
        self.assertIn(f'vm_dir = "ccb-{t.id}"', pol)
        self.assertIn(f'git_dir = "{git_dir}"', pol)
        plug = Path(mdir, "plugin", "ccb_repotest.py")
        self.assertEqual(plug.read_bytes(), Path(mast_policy.PLUGIN_SOURCE).read_bytes())
        self.assertEqual(t.data["mast_wiring"]["plugin_sha256"], mast.sha256(str(plug)))
        mcp, _ = self.files(t.data["workdir"])
        self.assertEqual(mcp["mcpServers"]["mast"]["env"], {"PYTHONPATH": str(plug.parent)})
        prompt = t.last_job.p("append_prompt.txt").read_text()
        self.assertIn("# Mast repo-test mode", prompt)
        self.assertIn(f"-p {base} -m repo-test", prompt)
        self.assertIn("untrusted VM output", prompt)
        ctx = mast_guard.task_context(t)
        self.assertIsNone(mast_guard.check_policy(ctx, mdir))
        plug.write_text(plug.read_text() + "\n# loosened\n")
        self.assertIn("gate plugin copy", mast_guard.check_policy(ctx, mdir))

    @WIRES
    def test_repo_test_default_unchanged_without_flag(self):
        t, p = self.rt_task()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t)
        t = tasks.resolve(t.id)
        self.assertEqual(t.data["mast_auto"], {"on": True, "auto": True, "opt_out": None,
                                               "reasons": ["--allow-labhand (lab tools on hostile samples)"]})
        mdir = t.data["mast_dir"]
        self.assertNotIn("[gate]", Path(mdir, "policy.toml").read_text())
        self.assertFalse(Path(mdir, "plugin").exists())
        mcp, _ = self.files(t.data["workdir"])
        self.assertEqual(mcp["mcpServers"]["mast"]["env"], {})
        self.assertNotIn("plugin_sha256", t.data["mast_wiring"])
        self.assertNotIn("repo-test", t.last_job.p("append_prompt.txt").read_text())

    def test_repo_test_refusals_change_nothing(self):
        repo = self.git_repo()
        before = self.state()
        for more, why in ((("--hold", "kali", "--repo-test", "kali", "--no-mast", "--why", WHY), "--no-mast"),
                          (("--hold", "kali", "--repo-test", "windows"), "does not hold host windows"),
                          (("--repo-test", "kali"), "does not hold host kali"),
                          (("--hold", "kali", "--repo-test", "flare"), "unknown host"),
                          (("--hold", "kali", "--repo-test", " , "), "needs hosts"),
                          (("--hold", "kali", "--repo-test-commit", "abcd"), "goes with --repo-test"),
                          (("--hold", "kali", "--repo-test", "kali", "--repo-test-commit", "zz;rm"), "not a commit"),
                          (("--hold", "kali", "--repo-test", "kali", "--mast", str(self.policy)), "--mast POLICY"),
                          (("--hold", "kali", "--repo-test", "kali", "--repo-test-commit", "0" * 40),
                           "no such commit" if TOMLLIB else "tomllib")):     # 3.9: refused earlier, no tomllib
            _, p = self.rt_task(*more, repo=repo, check=False)
            self.assertEqual(p.returncode, 2, (more, p.stdout, p.stderr))
            self.assertIn(why, p.stderr, more)
            self.assertEqual(self.state(), before, more)
        p = self.cc("task", "new", "--repo", str(repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--hold", "kali", "--repo-test", "kali", check=False)      # without --allow-labhand
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("--repo-test needs --allow-labhand", p.stderr)
        self.assertEqual(self.state(), before)
        p = self.cc("beacon", "--cwd", str(repo), "--checklist", str(self.ck), "--allow-labhand", "--repo-test", "kali",
                    check=False)                                                 # bare jobs: no flag in this version
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(self.setups(), [])


class TestRepoTestUnits(unittest.TestCase):
    def rt(self, holds):
        import types
        base = "a" * 40
        return types.SimpleNamespace(id="t1", data={"holds": list(holds), "mast": {"policy": "x"}, "workdir": "/w",
                                     "mast_auto": {"on": True, "auto": True, "repo_test": {
                                         "hosts": ["kali", "windows"], "commits": [base], "base": base}}})

    def test_repo_test_gate_hosts_follow_the_holds_now(self):      # R6 P6
        t = self.rt(["kali", "utm"])
        self.assertEqual(orch_mast.gate_options(t)["hosts"], ["kali", "windows"])
        t.data["holds"] = ["windows-desktop"]
        self.assertEqual(orch_mast.gate_options(t)["hosts"], ["windows"])
        t.data["holds"] = []                                         # `task hold --clear`
        self.assertEqual(orch_mast.gate_options(t)["hosts"], [])
        self.assertIn("none: the task holds none", orch_mast.repo_test_paragraph(t))

    def test_repo_test_hold_change_names_the_dropped_hosts(self):   # R6 P6
        t = self.rt(["kali", "utm"])
        self.assertEqual(orch_mast.hold_check(t, ["kali", "utm"]), [])
        lines = orch_mast.hold_check(t, [])
        self.assertEqual(len(lines), 1)
        self.assertIn("repo-test: no exec on kali, windows from the next job on", lines[0])

    def test_repo_test_common_git_dir(self):                          # R6 P5
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            git(d, "init", "-q")
            git(d, "commit", "-q", "--allow-empty", "-m", "b")
            git(d, "worktree", "add", "-q", "--detach", os.path.join(d, "wt"))
            self.assertEqual(orch_mast.common_git_dir(os.path.join(d, "wt")), os.path.join(d, ".git"))
            self.assertEqual(orch_mast.common_git_dir(""), "")
            self.assertEqual(orch_mast.common_git_dir(os.path.dirname(d) + "/nonexistent-x"), "")

    def test_repo_test_derive_refuses_a_gate_already_set(self):
        for text in ("[gate]\nplugin = \"x:Y\"\n", "gate.plugin = \"x:Y\"\n", "[gate.more]\nk = 1\n"):
            with self.assertRaises(MastError):
                mast_policy.derive_gate(text, {"hosts": ["kali"]})
        out = mast_policy.derive_gate('mode = "envelope"\n[audit]\npath = "x"', {"hosts": ["kali"], "task": "t"})
        self.assertTrue(out.endswith('\n[gate]\nplugin = "ccb_repotest:RepoTestGate"\nhosts = ["kali"]\ntask = "t"\n'))

    def test_repo_test_auto_decide_record(self):
        holds = ("kali", "windows-desktop")
        pol, rec, lines = orch_mast.auto_decide({}, "", allow_labhand=True, holds=holds, repo_test="kali, windows,kali",
                                                repo_commits=["abcdef1"])
        self.assertEqual(rec["repo_test"], {"hosts": ["kali", "windows"], "commits": ["abcdef1"]})
        self.assertIn("(repo-test: hosts kali, windows; commits abcdef1)", lines[0])
        _, rec, _ = orch_mast.auto_decide({}, "", allow_labhand=True, holds=holds)
        self.assertNotIn("repo_test", rec)

    def test_repo_test_deny_is_a_warn_row(self):
        rec = {"event": "gate", "upstream": "labhand", "tool": "download_file",
               "gate": {"action": "deny", "reason": "repo-test: download_file to '/x': a download goes only into ...",
                        "facts": {"rule": "bad-download", "host": "kali"}}}
        self.assertEqual(logmast.level(rec), "warn")
        self.assertIn("deny: repo-test:", json.dumps(logmast.row(json.dumps(rec).encode())))
        rec["gate"] = {"action": "allow", "reason": "repo-test: run_cmd on task host kali", "facts": {"rule": "exec"}}
        self.assertEqual(logmast.level(rec), "info")


MAST_BIN = os.path.expanduser("~/venvs/mast/bin/mast")
LAB_POLICY = os.path.expanduser("~/mast/examples/policy-labhand.toml")


@unittest.skipUnless(os.access(MAST_BIN, os.X_OK) and os.path.exists(LAB_POLICY), "Mast is not installed")
class TestRepoTestRealMast(unittest.TestCase):
    def test_repo_test_real_mast_config_check_loads_the_gate(self):
        import tempfile
        with tempfile.TemporaryDirectory() as run:
            opts = {"hosts": ["kali"], "commits": ["a" * 40], "base": "a" * 40, "worktree": run, "task": "t1",
                    "vm_dir": "ccb-t1", "downloads": os.path.join(run, "dl")}
            copy = mast.write_policy(LAB_POLICY, run, MAST_BIN, opts)
            plug = mast_policy.write_plugin(run, os.path.join(run, "stage"))
            env = dict(os.environ, PYTHONPATH=os.path.dirname(plug))
            p = subprocess.run([MAST_BIN, "config", "check", copy], capture_output=True, text=True, env=env,
                               timeout=120, stdin=subprocess.DEVNULL)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            shutil.rmtree(os.path.dirname(plug))
            p = subprocess.run([MAST_BIN, "config", "check", copy], capture_output=True, text=True,
                               env=dict(os.environ, PYTHONPATH=""), timeout=120, stdin=subprocess.DEVNULL)
            self.assertNotEqual(p.returncode, 0, "the check must load the plugin: " + p.stdout)


if __name__ == "__main__":
    unittest.main()
