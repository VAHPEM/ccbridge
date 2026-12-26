# -*- coding: utf-8 -*-
"""The model of an independent review (`model_table.pick`, `for_review`): opus whenever in doubt; a named weaker one is refused
for a risk diff, by the same scope."""
import json
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_need import NeedBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import config, harness, model_table, orch_review, review_need, tasks  # noqa: E402

WHY = ("--model-why", "a small diff, no risk path")


class TestModelTableReview(NeedBase):
    def setUp(self):
        super().setUp()
        self.risk(["core/**"])

    def risk(self, globs):
        self.cc("config", "review_risk_paths=" + json.dumps({"repo": globs}))

    def put(self, t, name, text="x\n"):
        p = Path(t.data["workdir"], name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def settled_task(self, *more, extra_env=None):
        """The wiring as beacon really leaves it in CLAUDE.md (the fake's block has other marks): it is no change of the task."""
        t = super().settled_task(*more, extra_env=extra_env)
        self.put(t, "CLAUDE.md", f"\n{harness.BEGIN.decode()}\nrules\n{harness.END.decode()}\n")
        return t

    def pick(self, t, **kw):
        return model_table.pick(config.load(), t, **kw)

    def plain(self):
        """A task whose only change is no risk path."""
        t = self.settled_task()
        self.put(t, "big.py")
        return t

    def opus_for(self, t, names):
        for name in names:
            with self.subTest(name=name):
                self.put(t, name)
                model, why = self.pick(t)
                self.assertEqual(model, "opus")
                self.assertIn(f"risk path {name}", why)
                Path(t.data["workdir"], name).unlink()
        self.assertEqual(self.pick(t)[0], "sonnet")

    def test_model_table_auto_review_risk_path_is_opus(self):
        self.opus_for(self.plain(), ("core/a.py", "ccbridge/config.py"))             # the repository's list, the built-in one

    def test_model_table_rules_folder_and_md_risk_files_count(self):
        self.opus_for(self.plain(), (".claude/rules/x.md", "core/notes.md", "ccbridge/orchestrator_rules/src/a.md", "sub/CLAUDE.md"))

    def test_model_table_auto_review_plain_diff_is_sonnet(self):
        model, why = self.pick(self.plain())
        self.assertEqual(model, "sonnet", why)
        self.assertRegex(why, r"^no risk path in the \d+ changed files?$")

    def opus_with(self, t, word, **field):
        t.update(**field)
        model, why = self.pick(t)
        self.assertEqual(model, "opus", field)
        self.assertIn(word, why)
        t.update(**{k: None for k in field})
        self.assertEqual(self.pick(t)[0], "sonnet")

    def test_model_table_auto_review_with_focus_is_opus(self):
        t = self.plain()
        self.assertEqual(self.pick(t, focus="the lock"), ("opus", "the review has a focus of its own"))
        self.opus_with(t, "focus", review_focus="the lock")

    def test_model_table_auto_review_untrusted_is_opus(self):
        t = self.plain()
        self.opus_with(t, "untrusted", untrusted="a page")
        self.opus_with(t, "--allow-desktop", allow_desktop=True)
        self.opus_with(t, "a lab hold", holds=["kali"])
        self.opus_with(t, "lab access it gave back", allow_labhand=False, had_labhand=True)      # what it read there stays read

    def test_model_table_auto_review_unreadable_diff_is_opus(self):
        t = self.plain()
        with mock.patch.object(model_table, "scope", side_effect=OSError("git is away")):
            self.assertEqual(self.pick(t), ("opus", "the changed files cannot be read (git is away)"))
        self.assertEqual(self.pick(t, base="0" * 40)[0], "opus")
        self.assertEqual(self.pick(t, since="no-such-review")[0], "opus")

    def test_model_table_auto_review_no_risk_list_is_opus(self):
        t = self.plain()
        self.risk([])
        model, why = self.pick(t)
        self.assertEqual(model, "opus")
        self.assertIn("no list of risk paths", why)

    def test_model_table_auto_review_fix_round_judges_only_the_round(self):
        t = self.settled_task()
        self.put(t, "core/a.py")
        rev, _ = self.review_new(t, "--model", "opus", *WHY)
        self.settle(rev)
        self.put(t, "big.py")
        self.assertEqual(self.pick(t)[0], "opus")                           # the whole change holds the risk path
        self.assertEqual(self.pick(t, since=rev.id)[0], "sonnet", self.pick(t, since=rev.id))       # the fix round does not
        self.put(t, "core/a.py", "y\n")
        self.assertEqual(self.pick(t, since=rev.id)[0], "opus")

    def test_model_table_base_review_judges_the_joined_diff(self):
        base = git("rev-parse", "HEAD", cwd=self.repo).strip()
        Path(self.repo, "core").mkdir()
        Path(self.repo, "core/merged.py").write_text("x\n")                 # a task that was merged since `base`
        git("add", "-A", cwd=self.repo)
        git("commit", "-qm", "merged since", cwd=self.repo)
        t = self.plain()
        self.assertEqual(self.pick(t)[0], "sonnet", self.pick(t))
        model, why = self.pick(t, base=base)
        self.assertEqual(model, "opus")
        self.assertIn("core/merged.py", why)

    def not_new(self, t, *models):
        n = len(tasks.all_tasks())
        for m in models:
            _, p = self.review_new(t, "--model", m, *WHY, check=False)
            self.assertEqual(p.returncode, 2, (m, p.stderr))
            self.assertIn("The model table:", p.stderr)
        self.assertEqual(len(tasks.all_tasks()), n)
        self.assertEqual(list(t.p("reviews").glob("*")) if t.p("reviews").exists() else [], [])

    def test_model_table_review_refuses_local_and_haiku(self):
        self.not_new(self.plain(), "haiku", "claude-haiku-5-5", "local")

    def test_model_table_review_of_a_risk_diff_refuses_sonnet(self):
        t = self.plain()
        self.put(t, "core/a.py")
        self.not_new(t, "sonnet", "claude-sonnet-5-6", "gpt-x")
        Path(t.data["workdir"], "core/a.py").unlink()
        rev, _ = self.review_new(t, "--model", "sonnet", *WHY)
        self.assertEqual((rev.data["model"], rev.data["model_why"]), ("sonnet", WHY[1]))

    def test_model_table_continue_of_a_risk_review_refuses_sonnet(self):
        t = self.plain()
        rev, _ = self.review_new(t, "--model", "opus", *WHY)
        self.settle(rev)
        self.put(t, "core/a.py")
        for m in ("sonnet", "haiku", "local"):
            p = self.cc("task", "continue", rev.id, "--no-window", "--model", m, "--model-why", "another try of it", check=False)
            self.assertEqual(p.returncode, 2, (m, p.stdout))
            self.assertIn("The model table:", p.stderr)
        d = tasks.resolve(rev.id).data
        self.assertEqual((d["model"], d["model_why"], len(d["jobs"])), ("opus", WHY[1], 1))

    def test_model_table_review_new_without_a_model_picks(self):
        t = self.settled_task()
        self.put(t, "big.py")
        got = []

        def create(cfg, *a, **kw):
            got.append((kw["model"], kw["model_why"]))
            raise RuntimeError("stop here")
        for name, model in ((None, "sonnet"), ("core/a.py", "opus")):
            if name:
                self.put(t, name)
            with mock.patch.dict("os.environ", self.env), mock.patch.object(orch_review, "create_task", create), \
                    self.assertRaisesRegex(RuntimeError, "stop here"):
                orch_review.review_new(config.load(), t, window=False)
            self.assertEqual(got[-1][0], model)
            self.assertGreater(len(got[-1][1]), 8)

    def test_model_table_printed_hints_carry_both_options(self):
        t = self.settled_task()
        self.change(t, 120)
        self.put(t, "core/it's.py")
        self.settle_all()
        cmd = self.cc("tick").stdout.split("-> ccbridge ", 1)[1].splitlines()[0]
        self.assertIn(f"review new {t.id} --model opus --model-why ", cmd)
        with mock.patch.object(model_table, "pick", side_effect=AssertionError("asked twice for one tree")):
            self.assertIn("--model opus", model_table.review_cmd(config.load(), t))
        words = shlex.split(cmd)
        self.assertIn("core/it's.py", words[words.index("--model-why") + 1])
        words = words[:words.index("--model-why") + 2]
        p = self.cc(*words, "--no-window")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(review_need.reviews_of(t.id)), 1)

    def test_model_table_printed_hint_follows_a_change_under_claude(self):
        """`review_need`'s tree leaves `.claude/` out, the pick counts it: a kept pick must not outlive a change there."""
        t = self.settled_task()
        self.change(t, 120)
        self.settle_all()

        def printed():
            return self.cc("tick").stdout.split("-> ccbridge ", 1)[1].splitlines()[0]
        self.assertIn("--model sonnet", printed())
        self.put(t, ".claude/rules/x.md")
        cmd = printed()
        self.assertIn("--model opus", cmd)
        self.assertIn("risk path .claude/rules/x.md", cmd)
        self.put(t, ".claude/rules/x.md", "another text\n")
        self.assertIn("--model opus", printed())
        Path(t.data["workdir"], ".claude/rules/x.md").unlink()
        self.assertIn("--model sonnet", printed())
        self.put(t, ".claude/rules/x.md")
        words = shlex.split(printed())
        p = self.cc(*words[:words.index("--model-why") + 2], "--no-window", check=False)
        self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main()
