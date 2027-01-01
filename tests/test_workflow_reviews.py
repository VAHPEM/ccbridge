# -*- coding: utf-8 -*-
"""Reviews as a repository's WORKFLOW.md asks for them: sonnet, and opus for a risk path; one question for Ve past `review_rounds_max`; no
code review of what is judged by eye. Through the CLI and the fake beacon; the file itself: test_workflow_file.py."""
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_rule import RuleBase  # noqa: E402
from test_next_step import ReviewRules  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import askq_file, config, harness, model_table, review_need, tasks, workflow_file  # noqa: E402


class FileBase(ReviewRules):
    def workflow(self, *lines):
        (self.repo / "WORKFLOW.md").write_text("---\n" + "\n".join(("auto_round: false", *lines)) + "\n---\n")
        git("add", "WORKFLOW.md", cwd=self.repo)
        git("commit", "-q", "-m", "settings", cwd=self.repo)

    def settled_task(self, *more, extra_env=None):
        """The wiring as beacon really leaves it in CLAUDE.md (as test_model_table_review.py): it is no change of the task."""
        t = super().settled_task(*more, extra_env=extra_env)
        Path(t.data["workdir"], "CLAUDE.md").write_text(f"\n{harness.BEGIN.decode()}\nrules\n{harness.END.decode()}\n")
        return t

    def put(self, t, name, n=120):
        Path(t.data["workdir"], name).parent.mkdir(parents=True, exist_ok=True)
        self.change(t, n, name)

    def pick(self, t, **kw):
        with mock.patch.dict(os.environ, self.env):
            return model_table.pick(config.load(), tasks.resolve(t.id), **kw)

    def need(self, t):
        with mock.patch.dict(os.environ, self.env):
            return review_need.check(config.load(), tasks.resolve(t.id), fresh=True)

    def questions(self):
        return [e for e in askq_file.entries(self.env["CCBRIDGE_HOME"])]


class TestModel(FileBase):
    def test_workflow_review_model(self):
        t = self.big(120, "--worktree", "yes")                      # a commit on main is not the task's own change
        self.assertEqual(self.pick(t)[0], "opus")                   # no file, no list of risk paths: as before
        self.workflow()
        self.assertEqual(self.pick(t)[0], "sonnet")                 # the default of a repository with a file
        self.workflow("review_risk_paths: [core/**]")
        self.assertEqual(self.pick(t)[0], "sonnet")
        self.put(t, "core/a.py", 1)
        self.assertEqual(self.pick(t), ("opus", "risk path core/a.py"))
        self.workflow("review_model: opus")
        self.assertEqual(self.pick(t), ("opus", "the repository's WORKFLOW.md says so (review_model)"))
        self.workflow("mast: false")                                # refused: as before
        self.assertIn("no list of risk paths", self.pick(t)[1])

    def test_workflow_review_starts_on_sonnet_by_rule(self):
        self.workflow()
        t = self.big()
        self.cc("tick")
        (rev,) = self.reviews(t)
        self.assertEqual(rev.data["model"], "sonnet")

    def test_workflow_review_settings_that_change_are_measured_again(self):
        """The measure and the picked model are kept with the task's tree: a new commit of the file is asked anew."""
        self.workflow()
        t = self.settled_task("--worktree", "yes")
        self.put(t, "core/a.py", 5)
        self.assertIsNone(self.need(t))
        with mock.patch.dict(os.environ, self.env):
            cfg, t = config.load(), tasks.resolve(t.id)
            self.assertIsNone(review_need.check(cfg, t))
            self.assertIn("--model sonnet", model_table.review_cmd(cfg, t))
            self.workflow("review_risk_paths: [core/**]")
            self.assertEqual(review_need.check(cfg, t)["risk"], "core/a.py")
            self.assertIn("--model opus", model_table.review_cmd(cfg, t))


class TestRounds(FileBase):
    def test_workflow_review_rounds_ask_ve_once_and_a_higher_limit_starts_one(self):
        """One task for the whole story: each round costs many process starts."""
        self.workflow("review_rounds_max: 3")
        t = self.big()
        self.finished(t, "high", 1)
        self.finished(t, "high", 2)
        self.change(t, 130, "fix.py")               # asks for a third
        for line in ("review_rounds_max: 3", "review_rounds_max: 0"):
            self.workflow(line, f"# {line}")
            self.assertIn("review new", self.need(t)["part"], line)
        self.workflow("review_rounds_max: 2")
        self.assertIn("Ve decides: it has had 2 review rounds", self.need(t)["part"])
        out = self.cc("tick").stdout
        self.assertIn("by rule: no further review after 2 rounds", out)
        self.cc("tick")
        self.change(t, 140, "fix.py")               # other work: the same question, no review
        self.cc("tick")
        (q,) = self.questions()
        self.assertEqual((q["task"], q["state"]), (t.id, askq_file.OPEN))
        self.assertIn("đã qua 2 vòng review", q["text"])
        self.assertIn("1 lỗi nghiêm trọng, 0 lỗi trung bình, 0 lỗi nhẹ", q["text"])
        self.assertEqual([o["label"] for o in q["options"]], ["Review thêm một lần (Recommended)", "Merge như hiện tại", "Dừng task tại đây"])
        self.assertTrue(all(o["description"] and "\n" not in o["description"] for o in q["options"]))
        self.assertIn("merge", q["parks"])
        self.assertEqual(len(self.reviews(t)), 2)
        self.assertEqual(tasks.resolve(t.id).data["needs_ve"]["ids"], [q["id"]])
        self.cc("task", "ask-ve", t.id, "--clear")
        self.cc("tick")                             # settled: neither the question again nor a review by rule
        self.assertEqual((len(self.questions()), len(self.reviews(t))), (1, 2))
        self.workflow("review_rounds_max: 3")       # a higher limit is obeyed at the next round
        self.cc("tick")
        self.assertEqual((len(self.questions()), len(self.reviews(t))), (1, 3))


class TestByEye(FileBase):
    def test_workflow_review_judged_by_eye(self):
        self.workflow('judged_by_eye: ["film/**", "core/**", work.txt]', "review_risk_paths: [core/**]")
        t = self.settled_task()
        self.put(t, "film/a.py", 300)
        n = self.need(t)
        self.assertEqual((n["kind"], n["sig"]), ("none", f"review:eye:{t.id}"))
        out = self.cc("tick").stdout
        self.assertIn("301 changed lines are judged by eye", out)
        self.assertEqual(self.reviews(t), [])
        self.assertEqual(self.pick(t, focus="look hard"), ("sonnet", "every changed file is judged by eye (WORKFLOW.md)"))
        self.put(t, "film/a.py", 20)
        self.assertIsNone(self.need(t))                             # a small one is not worth a line
        self.put(t, "core/c.py", 1)                                 # a risk path stays one, also when it is named by eye and no other code changed
        n = self.need(t)
        self.assertEqual((n["kind"], n["risk"]), ("need", "core/c.py"))
        self.assertIn("--model opus", n["part"])
        self.assertEqual(self.pick(t), ("opus", "risk path core/c.py"))
        Path(t.data["workdir"], "core/c.py").unlink()
        self.put(t, "film/a.py", 300)
        self.put(t, "src/b.py", 100)
        self.assertEqual(self.need(t)["lines"], 100)                # the rest is code
        self.assertEqual(self.pick(t)[0], "sonnet")


    def test_workflow_review_judged_by_eye_never_hides_a_risk_path(self):
        """The risk file is all that changed: no other code asks for the review in its place."""
        self.workflow('judged_by_eye: ["**"]', "review_risk_paths: [core/**]")
        cfg, repo = {}, str(self.repo)
        for path in ("core/c.py", "tests/conftest.py"):             # its own risk path, and one that every repository has
            self.assertEqual(workflow_file.by_eye(cfg, repo, [path, "film/a.py"]), {"film/a.py"})
            m = review_need.measure(cfg, repo, [(100, 0, path), (300, 0, "film/a.py")])
            self.assertEqual((m["lines"], m["eye"], m["docs_only"]), (100, 300, False))
            self.assertTrue(review_need.meets(cfg, m), path)


class TestMergeRule(RuleBase):
    def test_workflow_review_rounds_of_a_merge_by_rule(self):
        self.main_commit({"WORKFLOW.md": "---\nreview_rounds_max: 1\n---\n"})
        t = self.ready("a")
        self.free(t)
        self.put(t, "a.py", "x = 2\n")
        self.review(t)
        self.refused(t, "2 review rounds, more than 1")

    def test_workflow_review_the_file_itself_never_merges_by_rule(self):
        self.refused(self.ready("a", {"WORKFLOW.md": "---\n---\n"}), "risk path: WORKFLOW.md")
