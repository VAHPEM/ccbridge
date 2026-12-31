# -*- coding: utf-8 -*-
"""Short names through real commands (fake beacon, a temporary CCBRIDGE_HOME): every resolver form accepted where a
task or plan id is taken (`cli_base.resolve_refs`), S<n> for plan steps and C<n> for a task's problems, exit 2 with
the candidates (names_cli); `rename`, `names show`, the name lines of `plan new` / `task new`, `plan decisions --md`
with S<n> (names_cmd)."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_args import GIVEN, KIND  # noqa: E402
from test_plan_link import PlanLinkBase  # noqa: E402
from test_tasks import DETACH, git  # noqa: E402

from ccbridge import names, names_store, tasks  # noqa: E402


class NamesCliBase(PlanLinkBase):
    def setUp(self):
        super().setUp()
        self.env.pop("CCBRIDGE_ORCH", None)
        names._cache.update(key=None, ix=None)
        names._dossiers.clear()

    def cc_in(self, cwd, *args, check=True):
        p = subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", *args], capture_output=True, text=True,
                           env=self.env, cwd=str(cwd), timeout=300)
        if check and p.returncode != 0:
            raise AssertionError(f"ccbridge {args} -> {p.returncode}\n{p.stdout}\n{p.stderr}")
        return p

    def shown_id(self, *form, cwd=None):
        out = self.cc_in(cwd or self.tmp, "names", "show", *form).stdout
        return out.splitlines()[0].split()[-1]


class TestNamesCli(NamesCliBase):
    def test_names_cli_every_form_resolves(self):
        p, _ = self.plan("first plan")
        t, _ = self.new_task(None, None, "--plan", "repo:P1", "--step", "P1")          # --plan takes a short ref too
        self.assertEqual(self.data(t.id)["plan"], p.id)
        for form in ("repo:P1", "repo P1", "REPO:p1", p.id):
            self.assertEqual(self.shown_id(form), p.id, form)
        for form in ("repo:P1.T1", "repo P1 · T1", "repo P1·T1", "repo P1 T1", "repo:p1.t1", t.id):
            self.assertEqual(self.shown_id(form), t.id, form)
        for form in ("P1", "P1.T1", "P1 · T1"):                         # the repo from the current directory
            self.assertIn(self.shown_id(form, cwd=self.repo), (p.id, t.id), form)
        self.assertEqual(self.shown_id("P1.T1", cwd=self.repo / ".git"), t.id)

    def test_names_cli_real_commands_take_short_refs(self):
        p, _ = self.plan()
        t, _ = self.new_task(None, None, "--plan", p.id, "--step", "P1")
        self.cc("task", "note", "repo P1 · T1", "a note through its short name")
        self.assertIn("a note through its short name", t.read("progress.md"))
        self.assertIn(f"task {t.id}", self.cc("task", "show", "repo:P1.T1").stdout)
        self.assertIn(f"plan {p.id}", self.cc("graph", "repo:P1").stdout + self.cc("plan", "show", "repo:P1").stdout)
        out = self.cc_in(self.repo, "plan", "link", "P1", "S2", "P1.T1", "--why", "short names").stdout
        self.assertIn(f"P2 -> {t.id}", out)
        self.assertEqual(self.data(p.id)["links"], {"P1": t.id, "P2": t.id})

    def test_names_cli_step_alias_on_plans(self):
        p, _ = self.plan()
        self.assertIn("added P1.S", self.cc("plan", "add", "repo:P1", "S1", "a solution").stdout)
        self.assertIn("P1.S", self.cc("plan", "start", "repo:P1", "S1.1").stdout)
        out = self.cc("plan", "decide", "repo:P1", "S2", "--build", "--why", "not a decision, just work").stdout
        self.assertIn("P2 -> build", out)
        bad = self.cc("plan", "start", "repo:P1", "C1", check=False)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("a plan's step is S<n>", bad.stderr)

    def test_names_cli_check_alias_on_tasks(self):
        t, _ = self.new_task()
        self.assertEqual(names.ref(t.id), "P0.T1")
        out = self.cc("lead", "repo:P0.T1", "C1", "an idea", "--why", "the C alias").stdout
        self.assertIn(f"under P1 in {t.id}", out)
        bad = self.cc("lead", "repo:P0.T1", "S1", "an idea", "--why", "wrong letter", check=False)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("a task's checklist problem is C<n>", bad.stderr)

    def test_names_cli_ambiguous_or_unknown_exit_2_with_candidates(self):
        self.plan("in repo")
        other = self.tmp / "other"
        (other / ".git").mkdir(parents=True)
        self.cc("plan", "new", "--title", "in other", "--checklist", str(self.ck), "--workdir", str(other))
        p = self.cc("task", "show", "P1", check=False)                 # no repo here, no identity
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("say which repo, e.g. ccbridge:P1", p.stderr)
        self.assertIn("other:P1 (P1: in other)", p.stderr)
        self.assertIn("repo:P1 (P1: in repo)", p.stderr)
        p = self.cc("task", "show", "repo:P7", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("no P7 in repo repo", p.stderr)
        p = self.cc("names", "show", "t", check=False)                 # an ambiguous id prefix
        self.assertEqual(p.returncode, 2)
        self.assertIn("matches", p.stderr)


    def test_names_cli_task_new_repo_flag_picks_the_plan_repo(self):
        here, _ = self.plan("cwd repo plan")
        other = self.tmp / "other"
        other.mkdir()
        git("init", "-q", "-b", "main", cwd=other)
        (other / "README.md").write_text("other\n")
        git("add", "-A", cwd=other)
        git("commit", "-q", "-m", "init", cwd=other)
        self.cc("plan", "new", "--title", "other plan", "--checklist", str(self.ck), "--workdir", str(other))
        theirs = [t for t in tasks.all_tasks() if t.data.get("mode") == "plan" and t.id != here.id][0]
        self.cc_in(self.repo, "task", "new", *KIND, *GIVEN, "--repo", str(other), "--spec", str(self.spec), "--checklist",
                   str(self.ck), "--plan", "P1", "--step", "P1")                       # cwd: this repo; --repo: the other one
        made = [t for t in tasks.all_tasks() if t.data.get("mode") != "plan"]
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].data["plan"], theirs.id)


    def test_names_cli_req_and_idea_task_args_take_short_refs(self):
        import os
        from unittest import mock
        from ccbridge import cli_base, cli_parser, names_store
        with mock.patch.dict(os.environ, self.env, clear=True):
            names._cache.update(key=None, ix=None)
            t = tasks.new_task("loose", task_id="t1211-100001-loose", repo=str(self.repo), owner="x/p1")
            names_store.allocate(t)
            cwd = os.getcwd()
            self.addCleanup(os.chdir, cwd)
            os.chdir(str(self.tmp))                                    # outside the repo: --repo names it
            for argv, dests in ((["req", "new", "--repo", str(self.repo), "--title", "t", "--kind", "discovery", "--question", "q",
                                  "--decision", "d", "--from-task", "P0.T1", "--blocks", "P0.T1"],
                                 ("from_task", "blocks")),
                                (["idea", "park", "--repo", str(self.repo), "--from-task", "P0.T1", "--text", "x"],
                                 ("from_task",))):
                args = cli_parser.build_parser().parse_args(argv)
                cli_base.resolve_refs(args)
                for k in dests:
                    v = getattr(args, k)
                    self.assertEqual(v[0] if isinstance(v, list) else v, t.id, (argv[:2], k))

class TestNamesCmd(NamesCliBase):
    def test_names_cmd_plan_new_and_task_new_print_names(self):
        p, out = self.plan("My plan")
        self.assertIn("  name P1 · repo P1: My plan", out)
        t, out = self.new_task(None, None, "--plan", p.id, "--step", "P1")
        self.assertIn("  name P1.T1 · repo P1 · T1: Make work.txt", out)
        t2, out = self.new_task()
        self.assertIn("  name P0.T1 · repo T1 (no plan): Make work.txt", out)

    def test_names_cmd_names_show(self):
        p, _ = self.plan("Shown plan")
        out = self.cc("names", "show", "repo:P1").stdout.splitlines()
        self.assertEqual(out, [f"id     {p.id}", "ref    P1", "label  repo P1: Shown plan"])

    def test_names_cmd_rename(self):
        p, _ = self.plan("a long working title for the plan")
        out = self.cc("rename", "repo:P1", "demo off when idle", "--why", "the plan is settled").stdout
        self.assertIn(f"{p.id}: P1: demo off when idle", out)
        self.assertNotIn("warning", out)
        self.assertEqual(self.data(p.id)["title"], "demo off when idle")
        self.assertIn("rename", p.read("decisions.md"))
        self.assertEqual(names_store.read()["items"][p.id]["title"],
                         "demo off when idle")
        long = "x" * 49
        p2 = self.cc("rename", p.id, long)
        self.assertEqual(p2.returncode, 0)
        self.assertIn("warning: the plan title is 49 characters", p2.stdout)
        self.assertEqual(self.data(p.id)["title"], long)
        t, _ = self.new_task()
        self.assertNotIn("warning", self.cc("rename", "repo:P0.T1", "y" * 70).stdout)   # tasks: no warning

    def test_names_cmd_plan_decisions_md_shows_steps(self):
        self.plan()
        md = self.cc("plan", "decisions", "repo:P1", "--md").stdout.splitlines()
        self.assertTrue(md[2].startswith("| S1 |"), md)
        self.assertTrue(md[3].startswith("| S2 |"), md)
        self.assertIn("S1", self.cc("plan", "decisions", "repo:P1").stdout)


if __name__ == "__main__":
    unittest.main()
