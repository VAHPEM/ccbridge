# -*- coding: utf-8 -*-
"""A rule's entry in the merge queue (`merge_gate`), driven by the real runner (`mergeq_run.main`, in this process) in a
temporary repository with the fake suite of test_merge_queue; and `merge_checks.whose_red`."""
import os
import sys
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_rule as base  # noqa: E402
from test_merge_queue import git  # noqa: E402

from ccbridge import (harness, merge_checks, merge_rule, mergeq, mergeq_patch, mergeq_run, next_step,  # noqa: E402
                      orch_merge, orchestrator, tasks)
from ccbridge.orch_base import OrchestratorError  # noqa: E402

TEARDOWN = f"""import os, re
def teardown_project(project, dry_run=False):
    p = os.path.join(project, "CLAUDE.md")
    text = open(p, "rb").read()
    open(p, "wb").write(re.sub(rb"\\n?{harness.BEGIN.decode()}.*?{harness.END.decode()}\\n", b"", text, flags=re.S))
    return ["torn down"]
"""
HAND = ["enqueued", "enqueued_ts", "message", "task", "trailers"]


class QueueBase(base.RuleBase):
    def by_rule(self, *ts):
        """What the caller of the rule will do: the checks again, then the entry."""
        for t in ts:
            rule, why = merge_checks.run_again(self.cfg, tasks.resolve(t.id))
            self.assertEqual(why, "")
            orch_merge.enqueue(tasks.resolve(t.id), self.cfg, rule=rule)

    def queue(self):
        return mergeq.read("proj")["queue"]

    def head(self, ref="main"):
        return git("rev-parse", ref, cwd=self.repo).strip()

    def in_suite(self, text):
        """A shell line run at the first suite run from now on."""
        if self.log.exists():
            self.log.unlink()
        os.environ["FAKE_SUITE_HOOK"] = text

    def states_of(self, *ts):
        res = self.results()
        return [res[t.id]["state"] for t in ts]


class TestGate(QueueBase):
    def test_merge_rule_end_to_end(self):
        t = self.ready("a")
        self.by_rule(t)
        self.assertEqual(self.queue()[0]["rule"]["review"], merge_rule.review_need.reviews_of(t.id)[0].id)
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual((self.states_of(t), self.results()[t.id]["rule"]), (["done"], True), self.results())
        self.assertEqual((self.main_files(), tasks.resolve(t.id).status()), (["README.md", "a.py"], "done"))
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())
        self.assertIn("by rule: merge enqueue", tasks.resolve(t.id).read("decisions.md"))
        # one that changes between queueing and the fast-forward does not reach main
        b, c = self.ready("b"), self.ready("c")
        was = self.head()
        self.by_rule(b)
        self.put(b, "b.py", "x = 2\n")
        self.run_queue()
        self.by_rule(c)
        self.in_suite(f"echo more >> {c.data['workdir']}/c.py")
        self.run_queue()
        self.assertEqual((self.states_of(b, c), self.head()), (["refused"] * 2, was))
        for x in (b, c):
            self.assertRegex(self.results()[x.id]["detail"], "may not merge by rule: its work is not what review")
            self.assertTrue(self.results()[x.id]["rule"])
            self.assertEqual(tasks.resolve(x.id).status(), "review")

    def test_merge_rule_end_to_end_main_merged_in(self):
        """main moved in the same file while the task ran: the worker merged it, no new review is needed."""
        self.main_commit({"f.py": base.LINES}, "the file")
        t = self.ready("a", {"f.py": base.LINES + "mine\n"})
        self.main_commit({"f.py": "top\n" + base.LINES, "risky/m.py": "m\n"})
        self.merge_main(t)
        self.by_rule(t)
        self.run_queue()
        self.assertEqual(self.states_of(t), ["done"], self.results())
        self.assertEqual((self.repo / "f.py").read_text(), "top\n" + base.LINES + "mine\n")

    def test_merge_rule_end_to_end_wired(self):
        """The worker rules' block in CLAUDE.md is no change of the task, before the teardown and after it; an edit beside
        it is."""
        self.main_commit({"CLAUDE.md": "# Rules\n\nkeep\n"})
        (self.home / "beacon" / "project.py").write_text(TEARDOWN)
        block = "\n" + (harness.BEGIN + b"\nrules\n" + harness.END).decode() + "\n"
        a, b = self.ready("a", review=False), self.ready("b", review=False)
        for t in (a, b):
            self.put(t, "CLAUDE.md", "# Rules\n\nkeep\n" + block)
            t.update(wired=True)
            self.review(t)
            self.by_rule(t)
        self.put(b, "CLAUDE.md", "# Rules\n\nkept\n" + block)
        self.run_queue()
        self.assertEqual(self.states_of(a, b), ["done", "refused"], self.results())
        self.assertIn("risk path: CLAUDE.md", self.results()[b.id]["detail"])
        self.assertEqual((self.repo / "CLAUDE.md").read_text(), "# Rules\n\nkeep\n")
        self.assertIn("rules", Path(b.data["workdir"], "CLAUDE.md").read_text().splitlines())     # not torn down

    def test_merge_rule_result_says_so(self):
        """Also a red suite and a conflict: the step that sends work back tells a rule's entry by it."""
        a, b = self.ready("a", {"fail_a.txt": "x\n"}), self.ready("b", {"README.md": "hello\nmine\n"})
        self.by_rule(a, b)
        self.main_commit({"README.md": "hello\ntheirs\n"})
        self.run_queue()
        self.assertEqual([(self.results()[t.id]["state"], self.results()[t.id]["rule"]) for t in (a, b)],
                         [("failed", True), ("conflict", True)])

    def test_merge_rule_stale_in_prepare(self):
        """The first look comes before the teardown: worktree, branch and task stay as they were."""
        t = self.ready("a")
        self.by_rule(t)
        wd = t.data["workdir"]
        self.put(t, "a.py", "x = 2\n")
        head, was, dirty = self.head(), self.head(t.data["branch"]), git("status", "--porcelain", "-uall", cwd=wd)
        with mock.patch.object(orchestrator, "finish_prepare") as torn:
            self.run_queue()
        torn.assert_not_called()
        self.assertEqual(self.states_of(t), ["refused"])
        self.assertIn("left the merge queue", self.results()[t.id]["detail"])
        self.assertEqual((self.head(), self.head(t.data["branch"]), git("status", "--porcelain", "-uall", cwd=wd)),
                         (head, was, dirty))
        d = tasks.resolve(t.id)
        self.assertEqual((d.status(), d.data.get("finish_error"), d.data.get("queue_commit")), ("review", None, None))
        self.assertEqual((self.runs(), self.queue()), ([], []))

    def test_merge_rule_stale_in_prepare_any_reason(self):
        for n, change in enumerate((lambda t: t.update(hold_merge="wait"),
                                    lambda t: t.log_decision("problem add", "P2", "more", ""),
                                    lambda t: self.review(t),
                                    lambda t: self.review(t, status="active"),
                                    lambda t: self.states[t.id].update(questions=[{"id": 1}]))):
            t = self.ready(f"t{n}")
            self.by_rule(t)
            change(tasks.resolve(t.id))
            self.run_queue()
            self.assertEqual(self.states_of(t), ["refused"], n)
        t = self.ready("sw")
        self.by_rule(t)
        self.switch = "review"                  # set back while it waits in the queue
        self.run_queue()
        self.assertIn("next_step is review", self.results()[t.id]["detail"])

    def test_merge_rule_stale_before_forward(self):
        """Something new after the test and before main moves: main stays."""
        flag = self.tmp / "flag"
        for n, line in enumerate(("echo more >> {wd}/a{n}.py", "echo new > {wd}/new.md", "touch {flag}")):
            t = self.ready(f"a{n}")
            self.by_rule(t)
            merge_rule.ledger_state.side_effect = lambda cfg, x: dict(
                self.states[x.id], questions=[{"id": 1}] if flag.exists() else [])
            was = self.head()
            self.in_suite(line.format(wd=t.data["workdir"], n=n, flag=flag))
            self.run_queue()
            self.assertEqual(len(self.runs()), 1)                   # it was tested, so it had passed the first look
            self.assertEqual((self.states_of(t), self.head()), (["refused"], was))
            self.assertIn("may not merge by rule", self.results()[t.id]["detail"])

    def test_merge_rule_others_go_on(self):
        a, b, c = self.ready("a"), self.ready("b"), self.task("c", {"c.txt": "c\n"})
        self.by_rule(a, b)
        self.enqueue(c)
        self.put(a, "a.py", "x = 2\n")
        self.run_queue()
        self.assertEqual(self.states_of(a, b, c), ["refused", "done", "done"], self.results())
        self.assertEqual(self.main_files(), ["README.md", "b.py", "c.txt"])
        d, e = self.ready("d"), self.ready("e")
        self.by_rule(d, e)
        self.in_suite(f"echo more >> {d.data['workdir']}/d.py")     # right before the fast-forward
        self.run_queue()
        self.assertEqual(self.states_of(d, e), ["refused", "done"], self.results())
        self.assertNotIn("d.py", self.main_files())
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())

    def test_merge_rule_others_go_on_when_a_look_breaks(self):
        a, b = self.ready("a"), self.ready("b")
        self.by_rule(a, b)
        real = merge_rule.why_not
        with mock.patch.object(merge_rule, "why_not",
                               side_effect=lambda c, t, e: 1 / 0 if t.id == a.id else real(c, t, e)):
            self.run_queue()
        self.assertEqual(self.states_of(a, b), ["refused", "done"], self.results())

    def test_merge_rule_hand_between_the_look_and_the_forward(self):
        """A command that comes after a task's own look, while the others are looked at, wins: the task leaves the batch."""
        a, b, c = self.ready("a"), self.ready("b"), self.task("c", {"c.txt": "c\n"})
        self.by_rule(a, b)
        self.enqueue(c)
        real, got = merge_rule.why_not, []

        def hand():
            with next_step.by_hand(a, "task ask-ve"):
                tasks.resolve(a.id).ask_ve("may this go to main at all?")
                got.append("a.py" not in self.main_files())
        th = threading.Thread(target=hand, daemon=True)

        def why_not(cfg, t, entry=None):
            if t.id == b.id and len(self.runs()) == 1 and not th.ident:
                th.start()
                th.join(1)
                got.append(th.is_alive())                           # it waits for the gate
            return real(cfg, t, entry)
        with mock.patch.object(merge_rule, "why_not", side_effect=why_not):
            self.run_queue()
        th.join(20)
        self.assertEqual(got, [True, True])
        self.assertEqual(self.states_of(a, b, c), ["refused", "done", "done"], self.results())
        self.assertIn("a command by hand", self.results()[a.id]["detail"])
        self.assertEqual((self.main_files(), self.runs()[-1]["tree"]), (["README.md", "b.py", "c.txt"], self.main_tree()))
        self.assertTrue(tasks.resolve(a.id).data["needs_ve"])

    def test_merge_rule_pause_between_the_look_and_the_forward(self):
        """A Pause that begins after the last look, or a state that cannot be read: every rule's entry leaves; one by hand goes on."""
        real_why, real_blocked = merge_rule.why_not, next_step.blocked
        for n, (then, said) in enumerate((("ccbridge is paused", "ccbridge is paused"), (OSError("gone"), "cannot be read"))):
            a, b, c = self.ready(f"a{n}"), self.ready(f"b{n}"), self.task(f"c{n}", {f"c{n}.txt": "c\n"})
            self.by_rule(a, b)
            self.enqueue(c)
            looked = []

            def why_not(cfg, t, entry=None):
                got = real_why(cfg, t, entry)
                if len(self.runs()) == 1 + 2 * n and t.id == b.id:  # the last look before main would move
                    self.assertIsNone(got)
                    looked.append(t.id)
                return got

            def blocked(cfg):
                if not looked:
                    return real_blocked(cfg)
                if isinstance(then, Exception):
                    raise then
                return then
            with mock.patch.object(merge_rule, "why_not", side_effect=why_not), \
                    mock.patch.object(next_step, "blocked", side_effect=blocked):
                self.run_queue()
            self.assertEqual(self.states_of(a, b, c), ["refused", "refused", "done"], self.results())
            self.assertIn(said, self.results()[a.id]["detail"])
            self.assertIn(f"c{n}.txt", self.main_files())
            self.assertNotIn(f"a{n}.py", self.main_files())

    def test_merge_rule_hand_running_at_the_forward(self):
        """One that runs already when the gate begins; and no lock is left behind."""
        a, b, x = self.ready("a"), self.ready("b"), self.ready("x")
        self.by_rule(a, b)
        real, on = mergeq_run._merge, [x, a]

        def merge(*args):
            with next_step.by_hand(on.pop()):
                return real(*args)
        with mock.patch.object(mergeq_run, "_merge", side_effect=merge):
            self.run_queue()
        self.assertEqual(self.states_of(a, b), ["refused", "done"], self.results())
        self.assertIn("a command by hand, or another step", self.results()[a.id]["detail"])
        with next_step._rule_lock([a, b]) as free:
            self.assertTrue(free)

    def test_merge_rule_refused_at_enqueue(self):
        t = self.ready("a")
        rule, _ = merge_checks.run_again(self.cfg, t)
        self.put(t, "a.py", "x = 2\n")
        with self.assertRaisesRegex(OrchestratorError, "does not merge by rule: its work is not what review"):
            orch_merge.enqueue(t, self.cfg, rule=rule)
        self.review(t)
        with self.assertRaisesRegex(OrchestratorError, "changed since its checks ran"):
            orch_merge.enqueue(tasks.resolve(t.id), self.cfg, rule=rule)
        self.assertEqual(self.queue(), [])


class TestByHand(QueueBase):
    def owner(self):
        return mock.patch.multiple(orch_merge.orch_owner, refuse_not_owner=mock.DEFAULT,
                                   effective_owner=mock.Mock(return_value=None))

    def test_merge_rule_by_hand_unchanged(self):
        """An entry by hand has the same fields, is never asked, and its result carries nothing new."""
        a, b = self.task("a", {"risky/a.py": "a\n"}), self.task("b", {"fail_b.txt": "b\n"})
        with mock.patch.object(merge_rule, "why_not") as asked:
            self.enqueue(a, trailers=["Reviewed-by: X"], message="Mine")
            self.assertEqual(sorted(self.queue()[0]), HAND)
            self.assertEqual((self.queue()[0]["trailers"], self.queue()[0]["message"]), (["Reviewed-by: X"], "Mine"))
            self.run_queue()
            self.enqueue(b)
            self.run_queue()
        asked.assert_not_called()
        self.assertEqual(self.states_of(a, b), ["done", "failed"])
        self.assertEqual([r.get("rule") for r in self.results().values()], [None, None])
        self.assertIn("Mine", git("log", "--format=%s", "main", cwd=self.repo).splitlines())

    def test_merge_rule_by_hand_unchanged_dequeue(self):
        self.switch = "review"
        t = self.task("a", {"a.txt": "a\n"})
        self.enqueue(t)
        with self.owner():
            orch_merge.dequeue(tasks.resolve(t.id), "not yet")
        self.assertNotIn("hold_merge", tasks.resolve(t.id).data)

    def test_merge_rule_dequeue_holds(self):
        t = self.ready("a")
        self.by_rule(t)
        with self.owner():
            orch_merge.dequeue(tasks.resolve(t.id), "Ve looks first")
            self.assertEqual((self.queue(), tasks.resolve(t.id).data["hold_merge"]), ([], "Ve looks first"))
            self.refused(t, "marked to wait before its merge: Ve looks first")
            with self.assertRaises(OrchestratorError):          # not queued: nothing written
                orch_merge.dequeue(tasks.resolve(t.id), "again")
        self.assertEqual(tasks.resolve(t.id).data["hold_merge"], "Ve looks first")

    def test_merge_rule_enqueue_by_hand_takes_over(self):
        t = self.ready("a")
        self.by_rule(t)
        self.put(t, "a.py", "x = 2\n")
        self.enqueue(t, message="By hand")
        self.assertEqual(sorted(self.queue()[0]), HAND)
        with self.assertRaises(OrchestratorError):              # one by hand already: refused as ever
            self.enqueue(t)
        self.run_queue()
        self.assertEqual(self.states_of(t), ["done"], self.results())
        self.assertNotIn("rule", self.results()[t.id])
        self.assertEqual((self.repo / "a.py").read_text(), "x = 2\n")

    def test_merge_rule_take_over_warns(self):
        """The review warning of a plain enqueue, also where a rule's entry becomes one by hand."""
        self.write_cfg(review_min_lines=5)
        big = "".join(f"y{i} = {i}\n" for i in range(30))
        a, b, c = self.ready("a"), self.ready("b"), self.ready("c")
        self.by_rule(a, c)
        for t in (a, b):
            self.put(t, "more.py", big)                             # work no review saw
            said = orch_merge.enqueue(tasks.resolve(t.id), self.cfg)
            self.assertRegex("\n".join(said), r"WARNING \(not blocking\): .*needs review")
        self.assertNotIn("WARNING", " ".join(orch_merge.enqueue(tasks.resolve(c.id), self.cfg)))

    def test_merge_rule_enqueue_by_hand_in_a_running_batch(self):
        """Taken over while its batch runs: the look before the fast-forward no longer asks the rule."""
        t = self.ready("a")
        self.by_rule(t)
        real = mergeq_run._merge

        def merge(run, *a):
            self.switch = "review"              # a reason, were it still the rule's
            self.enqueue(t)
            self.assertNotIn("rule", mergeq.read("proj")["running"]["entries"][0])
            return real(run, *a)
        with mock.patch.object(mergeq_run, "_merge", side_effect=merge):
            self.run_queue()
        self.assertEqual((self.states_of(t), self.results()[t.id].get("rule")), (["done"], None), self.results())

    def test_merge_rule_requeue_keeps_the_hand(self):
        t = self.ready("a")
        self.by_rule(t)
        e = dict(self.queue()[0])
        self.enqueue(t)
        mergeq.requeue_front("proj", [e])
        self.assertEqual(sorted(self.queue()[0]), HAND)


class TestWhoseRed(QueueBase):
    A = "tests/test_x.py::test_a"

    def setUp(self):
        super().setUp()
        self.main_commit({"tests/test_x.py": "x\n"})

    def red(self, t, ids=(A,), **kw):
        got = merge_checks.whose_red(self.cfg, tasks.resolve(t.id), list(ids), **kw)
        self.assertEqual(list((self.home / "vlint").glob("red-*")), [])                 # nothing left behind
        self.assertNotIn("red-", git("worktree", "list", "--porcelain", cwd=self.repo))
        return got

    def test_merge_rule_red_is_the_tasks(self):
        t = self.ready("t", {"fail_a.txt": "x\n"})
        wd = t.data["workdir"]
        was, dirty = self.head(), git("status", "--porcelain", "-uall", cwd=wd)
        self.assertEqual(self.red(t), ("yes", f"fails with the task and not on main alone: {self.A}"))
        self.assertEqual([r["ids"] for r in self.runs()], [[self.A], [self.A]])         # those tests only, on both
        self.assertEqual((self.head(), git("status", "--porcelain", "-uall", cwd=wd)), (was, dirty))
        self.assertEqual(self.red(t, [self.A, "tests/test_x.py::test_b"])[0], "yes")

    def test_merge_rule_red_passes_alone(self):
        self.assertEqual(self.red(self.ready("t")), ("no", "the tests pass when they run alone with the task"))

    def test_merge_rule_red_main(self):
        self.main_commit({"fail_a.txt": "x\n"})
        self.assertEqual(self.red(self.ready("t")), ("no", f"main is red by itself: {self.A}"))

    def test_merge_rule_red_not_clear(self):
        t = self.ready("t", {"fail_a.txt": "x\n"})
        self.assertEqual(self.red(t, []), ("not clear", "no failing test is named"))
        self.assertEqual(self.red(t, seconds=0)[0], "not clear")
        real = mergeq_patch.run_suite

        def silent(cmd, wt, out, *a):           # red without a test's name
            real(cmd, wt, out, *a)
            return False, []
        with mock.patch.object(mergeq_patch, "run_suite", side_effect=silent):
            self.assertEqual(self.red(t)[0], "not clear")
        with mock.patch.object(mergeq_patch, "build", side_effect=OSError("disk")):
            self.assertRegex(self.red(t)[1], "could not be tried .*disk")
        c = self.ready("c", {"README.md": "hello\nmine\n"})
        self.main_commit({"README.md": "hello\ntheirs\n"})
        self.assertEqual(self.red(c)[0], "not clear")                                   # does not merge

    def test_merge_rule_red_not_clear_after_the_limit(self):
        t = self.ready("t", {"fail_a.txt": "x\n"})
        self.suite.write_text("import time\ntime.sleep(300)\n")
        t0 = time.monotonic()
        self.assertEqual(self.red(t, seconds=1)[0], "not clear")
        self.assertLess(time.monotonic() - t0, 120)
