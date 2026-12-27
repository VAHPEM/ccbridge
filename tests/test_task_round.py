# -*- coding: utf-8 -*-
"""`ccbridge task round TASK --file F`: a `## Round <n>` note in the task's spec by a command, the same with files and with the store."""
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store_both  # noqa: E402
from test_ccbridge import DETACH, Base  # noqa: E402
from test_review_loop import ReviewBase, finding  # noqa: E402

from ccbridge import config, jobs, orch_adopt, orch_review, orch_round, orchestrator, store_door_switch, store_tasks, tasks  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402


class TaskRound(Base):
    def setUp(self):
        super().setUp()
        self.t = tasks.new_task("round", repo=str(self.tmp), status="queued")
        self.t.write("spec.md", "# goal\n")

    def note(self, text):
        p = self.tmp / "note.md"
        p.write_text(text, encoding="utf-8")
        return str(p)

    def round(self, text, *more, **kw):
        return self.cc("task", "round", self.t.id, "--file", self.note(text), *more, **kw)

    def both(self):
        return self.t.read("spec.md"), self.t.read("decisions.md")

    def test_numbers_title_and_decision(self):
        p = self.round("\n  - keep é\n\n## Why\nbecause\n\n")
        self.assertIn(f"## Round 2 appended to {self.t.where('spec.md')}", p.stdout)
        self.assertNotIn("longer than", p.stdout)
        p = self.round("again", "--title", "after  the\nreview")
        self.assertIn("## Round 3 appended", p.stdout)
        spec, dec = self.both()
        self.assertEqual(spec, "# goal\n\n## Round 2\n  - keep é\n\n## Why\nbecause\n\n## Round 3 after the review\nagain\n")
        self.assertEqual(dec.count(f"· round {self.t.id}\n"), 2)
        self.assertIn("Round 3 added to the spec: after the review", dec)

    def test_number_follows_the_highest(self):
        self.t.append("spec.md", "\n## Round 7 (independent review x)\n- F1")
        self.assertIn("## Round 8 appended", self.round("more").stdout)

    def test_stdin(self):
        p = subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", "task", "round", self.t.id, "--file", "-"], input="from a pipe\n",
                           capture_output=True, text=True, env=self.env, cwd=str(self.tmp), timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.t.read("spec.md").endswith("\n## Round 2\nfrom a pipe\n"))

    def refused(self, says, text="a note", **kw):
        was = self.both()
        p = self.round(text, check=False, **kw)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(says, p.stderr)
        self.assertEqual(self.both(), was)

    def test_refusals_change_nothing(self):
        for text in ("", " \n\t\n", "\ufeff\n"):
            self.refused("the note is empty", text)
        for text in ("## Round 4\nx", "\n\n## round\nx", "\ufeff## Round 2 (a)\nx"):
            self.refused("its own `## Round` heading", text)
        for var in ("CLAUDECODE", "BEACON_WATCHDOG"):
            self.refused("refused", extra_env={var: "1"})
        for st in tasks.FINAL:
            self.t.update(status=st)
            self.refused(f"is already {st}")
        self.t.update(status="queued", mode="plan")
        self.refused("is a plan")
        self.assertNotEqual(self.cc("task", "round", self.t.id, "--file", str(self.tmp / "none"), check=False).returncode, 0)

    def test_only_a_task_of_the_caller(self):
        """The commands' guard knows it: another person's task, an adopted plan's old owner."""
        from ccbridge.cli_parser import build_parser
        args = build_parser().parse_args(["task", "round", self.t.id, "--file", "x"])
        self.assertEqual(orch_adopt._target(args), self.t.id)
        with store_door_switch.core_thread():           # ana's own act: at the store's door nobody does it for her
            self.t.update(owner="ana:app:x")
        self.refused("ana")

    def test_long_spec_says_the_worker_does_not_see_it(self):
        self.t.append("spec.md", "x" * 16000)
        self.assertIn("the worker does not see its end", self.round("more").stdout)

    def test_many_at_once_get_their_own_numbers(self):
        """Processes, each with a note of its own."""
        n, ps = 6, []
        for i in range(n):
            f = self.tmp / f"n{i}.md"
            f.write_text(f"note {i}\n")
            ps.append(subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "task", "round", self.t.id, "--file", str(f)], env=self.env,
                                       cwd=str(self.tmp), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        said = [p.communicate(timeout=120) for p in ps]
        self.assertEqual([p.returncode for p in ps], [0] * n, said)
        spec = self.t.read("spec.md")
        self.assertEqual([int(x) for x in orch_review.re.findall(r"(?m)^## Round (\d+)$", spec)], list(range(2, n + 2)))
        for i, (out, _err) in enumerate(said):
            self.assertIn(f"\n{out.split(' appended')[0]}\nnote {i}\n", spec)

    def test_second_waits_for_the_first(self):
        """The first has read its number and stands before the append: the second reads only after it."""
        real, inside, go, done = tasks.Task.append, threading.Event(), threading.Event(), []

        def append(t, name, text):
            if name == "spec.md" and "first" in text:
                inside.set()
                go.wait(20)
            return real(t, name, text)
        with mock.patch.object(orch_round, "refuse_inside_worker"), mock.patch.object(tasks.Task, "append", append):
            a = threading.Thread(target=lambda: done.append(orchestrator.task_round(self.t, "first")))
            b = threading.Thread(target=lambda: done.append(orchestrator.task_round(self.t, "second")))
            a.start()
            self.assertTrue(inside.wait(20))
            b.start()
            b.join(0.5)
            self.assertTrue(b.is_alive())
            go.set()
            a.join(30)
            b.join(30)
        self.assertEqual(self.t.read("spec.md"), "# goal\n\n## Round 2\nfirst\n\n## Round 3\nsecond\n", done)

    def test_finished_while_it_waited(self):
        if tasks.on():
            self.skipTest("files: the lock of `review apply`")
        with mock.patch.object(orch_round, "refuse_inside_worker"):
            got = []

            def run():
                try:
                    orchestrator.task_round(self.t, "late")
                except OrchestratorError as e:
                    got.append(str(e))
            with jobs.locked(self.t.p("review.lock")):
                th = threading.Thread(target=run)
                th.start()
                th.join(0.5)
                self.assertTrue(th.is_alive())
                self.t.update(status="done")
            th.join(30)
        self.assertIn("is already done", got[0])
        self.assertEqual(self.t.read("spec.md"), "# goal\n")


class TaskRoundOn(store_both.StoreOn, TaskRound):
    pass


class TaskRoundRead(ReviewBase):
    def test_worker_and_reviewer_read_it(self):
        impl = self.settled_task()
        f = self.tmp / "n.md"
        f.write_text("THE-NOTE of this round\n")
        self.cc("task", "round", impl.id, "--file", str(f))
        rev, _ = self.review_new(impl)
        self.assertIn("THE-NOTE", (impl.p("reviews") / rev.id / "pre" / "spec.md").read_text())
        self.settle(rev)
        self.cc("problem", "add", impl.id, "the note is not done yet", "--rationale", "because of it", "--why", "a defect found")
        self.cc("task", "continue", impl.id, "--note", "go on")
        self.settle(impl)
        first, last = impl.jobs[0], impl.last_job
        self.assertNotIn("THE-NOTE", first.p("append_prompt.txt").read_text())
        self.assertIn("## Round 2\nTHE-NOTE of this round\n", last.p("append_prompt.txt").read_text())

    def test_review_apply_counts_after_it(self):
        impl, rev = self.reviewed([finding("F1")])
        f = self.tmp / "n.md"
        f.write_text("a note\n")
        self.cc("task", "round", impl.id, "--file", str(f))
        self.assertEqual(self.apply(impl, rev).returncode, 0)
        self.assertIn(f"## Round 3 (independent review {rev.id})", impl.read("spec.md"))


class TaskRoundReadOn(store_both.StoreOn, TaskRoundRead):
    def test_review_apply_numbers_in_its_transaction(self):
        """Else a `task round` between its look at the spec and its append gets the same number."""
        impl, rev = self.reviewed([finding("F1")])
        real, seen = orch_review._round_no, []

        def number(spec):
            seen.append(store_tasks._now.tx is not None)
            return real(spec)
        with mock.patch.object(orch_review, "refuse_inside_worker"), mock.patch.object(orch_review, "_after"), \
                mock.patch.object(orch_review, "_round_no", number):
            orch_review.review_apply(config.load(), impl, rev, skips={"F1": "not worth a round"}, window=False)
        self.assertEqual(seen, [True])
        self.assertIn("## Round 2 (independent review", impl.read("spec.md"))


if __name__ == "__main__":
    unittest.main()
