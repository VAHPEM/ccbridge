# -*- coding: utf-8 -*-
"""The merge queue: the short list before the whole suite (`mergeq_shortlist`), the task at fault named by small runs
(`mergeq_culprit`), a queued task taken out (`mergeq_dequeue`). Fakes of test_merge_queue: temp repos, a scratch
CCBRIDGE_HOME, a fake suite; two tests run real pytest on a few one-line tests in a temp repo."""
import contextlib
import io
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

from ccbridge import (cli, config, mergeq, mergeq_guards, mergeq_patch as mp, mergeq_run, orch_ident, orch_merge,  # noqa: E402
                      orchestrator, tasks)
from ccbridge.orch_base import OrchestratorError  # noqa: E402

SHORT = "tests/test_short.py"
X = "tests/test_x.py::test_"

# short_fail.txt: test_short.py is red; short_silent.txt: its run is red without a test's name; short_dirty.txt: its run
# edits the tree; pair_a.txt + pair_b.txt: test_pair fails only with both; test_inv is red with inv_red.txt until
# inv_listed.txt is there, and with inv_new.txt always
SUITE = mq.FAKE_SUITE.replace("tree = subprocess.run", r'''
S = "tests/test_short.py"
if os.path.exists("short_fail.txt") and (not ids or any(i.split("::")[0] == S for i in ids)):
    fails.append(S + "::test_s")
if os.path.exists("pair_a.txt") and os.path.exists("pair_b.txt") and (not ids or "tests/test_x.py::test_pair" in ids):
    fails.append("tests/test_x.py::test_pair")
if (os.path.exists("inv_red.txt") and not os.path.exists("inv_listed.txt") or os.path.exists("inv_new.txt")) and (
        not ids or "tests/test_x.py::test_inv" in ids):
    fails.append("tests/test_x.py::test_inv")
if os.path.exists("short_dirty.txt") and ids == [S]:
    open("README.md", "a").write("dirt\n")
    open("left.txt", "w").write("x")
if os.path.exists("short_silent.txt") and ids == [S]:
    print("no tests ran")
    sys.exit(5)
tree = subprocess.run''', 1)


class Base(mq.MQBase):
    def setUp(self):
        super().setUp()
        self.suite.write_text(SUITE)
        self.write_cfg(merge_shortlist=[SHORT, "tests/test_absent.py"])

    def on_main(self, files):
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        mq.git("add", "-A", cwd=self.repo)
        mq.git("commit", "-q", "-m", "more", cwd=self.repo)

    def whole(self):
        return [r for r in self.runs() if not r["ids"]]

    def states(self, *ts):
        res = self.results()
        return [res[t.id]["state"] for t in ts]

    def events(self):
        return (mergeq.qdir("proj") / "events.log").read_text()


class TestShortlist(Base):
    def test_mergeq_shortlist_red_ends_the_batch_before_the_whole_suite(self):
        self.on_main({SHORT: "s\n"})
        a = self.task("a", {"short_fail.txt": "x\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(self.whole(), [])
        self.assertEqual(self.runs()[0]["ids"], [SHORT])                         # the absent file is skipped
        r = self.results()[a.id]
        self.assertEqual((r["state"], r["failing"]), ("failed", [SHORT + "::test_s"]))
        self.assertTrue(r["detail"].startswith(f"suite failed: {SHORT}::test_s"), r["detail"])
        self.assertTrue(r["out"].endswith("-short.out") and Path(r["out"]).exists(), r["out"])
        self.assertEqual(tasks.resolve(a.id).status(), "review")
        self.assertNotIn("short_fail.txt", self.main_files())

    def test_mergeq_shortlist_green_then_the_whole_suite_gates(self):
        self.on_main({SHORT: "s\n"})
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"fail_b.txt": "b\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual([r["ids"] for r in self.runs()], [[SHORT], []])
        self.assertRegex(self.results()[a.id]["detail"], r"suite \S+/b\d+-1\.out")   # the whole suite's output
        self.enqueue(b)
        self.run_queue()
        self.assertEqual(self.states(a, b), ["done", "failed"])

    def test_mergeq_shortlist_other_repositories_unaffected(self):
        self.enqueue(self.task("a", {"a.txt": "a\n"}))
        self.run_queue()
        self.assertEqual([r["ids"] for r in self.runs()], [[]])

    def test_mergeq_shortlist_file_the_batch_itself_adds_counts(self):
        a = self.task("a", {SHORT: "s\n", "short_fail.txt": "x\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual((self.whole(), self.states(a)), ([], ["failed"]))

    def test_mergeq_shortlist_red_without_a_name_lets_the_suite_decide(self):
        self.on_main({SHORT: "s\n"})
        a = self.task("a", {"short_silent.txt": "x\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual((len(self.whole()), self.states(a)), (1, ["done"]))
        self.assertIn("the whole suite decides", self.events())

    def test_mergeq_shortlist_leftovers_never_reach_the_suite(self):
        self.on_main({SHORT: "s\n"})
        a = self.task("a", {"short_dirty.txt": "x\n"})
        self.enqueue(a)
        seen, real = [], mp.run_suite

        def run_suite(cmd, wt, out, limit, ids=None):
            if not ids:
                seen.append(mq.git("status", "--porcelain", "-uall", cwd=wt))
            return real(cmd, wt, out, limit, ids)
        with mock.patch.object(mp, "run_suite", run_suite):
            self.run_queue()
        self.assertEqual((seen, self.states(a)), ([""], ["done"]))
        self.assertNotIn("left.txt", self.whole()[0]["files"])
        self.assertEqual(self.whole()[0]["tree"], self.main_tree())

    def test_mergeq_shortlist_config(self):
        self.assertEqual(config.DEFAULTS["merge_shortlist"], mergeq_guards.GUARDS)
        self.assertLessEqual({"tests/test_store_inventory.py", "tests/test_store_schema.py"}, set(mergeq_guards.GUARDS))
        for bad in (SHORT, [1], {"proj": []}):
            with self.assertRaisesRegex(SystemExit, "merge_shortlist"):
                self.write_cfg(merge_shortlist=bad)
        self.write_cfg(merge_shortlist=[])
        self.on_main({SHORT: "s\n"})
        self.enqueue(self.task("a", {"a.txt": "a\n"}))
        self.run_queue()
        self.assertEqual([r["ids"] for r in self.runs()], [[]])                  # empty: off


class TestCulprit(Base):
    def setUp(self):
        super().setUp()
        self.on_main({"tests/test_x.py": "# fake\n"})          # the fake suite's test ids are of this file

    def test_mergeq_culprit_named_without_halving_the_rest_merges_tested(self):
        ts = [self.task(n, {f"{n}.txt": "x\n"}) for n in ("a", "b", "c")]
        bad = self.task("bad", {"fail_bad.txt": "x\n"})
        self.write_cfg(merge_batch=4)
        self.enqueue(ts[0], bad, *ts[1:])
        self.run_queue()
        self.assertEqual(self.states(bad, *ts), ["failed", "done", "done", "done"])
        self.assertEqual(len(self.whole()), 2)                                   # the red batch, the rest
        self.assertEqual(self.whole()[-1]["tree"], self.main_tree())
        r = self.results()[bad.id]
        self.assertEqual(r["failing"], [X + "bad"])
        self.assertIn("this task alone", r["detail"])
        self.assertTrue(r["out"].endswith("-culprit.out") and Path(r["out"]).exists())
        small = [x["files"] for x in self.runs() if x["ids"]][1:]                # [0]: the flake check on the batch
        self.assertEqual([[f for f in fs if f not in ("README.md", "tests")] for fs in small],
                         [["a.txt"], ["fail_bad.txt"], ["b.txt"], ["c.txt"], []])       # last: main alone, green

    def test_mergeq_culprit_short_list_red_costs_one_whole_suite(self):
        self.on_main({SHORT: "s\n"})
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"short_fail.txt": "x\n"})
        self.enqueue(a, b)
        self.run_queue()
        self.assertEqual(self.states(a, b), ["done", "failed"])
        self.assertEqual(len(self.whole()), 1)                                   # the rest's only
        self.assertEqual(self.whole()[0]["tree"], self.main_tree())

    def test_mergeq_culprit_every_task_at_fault_main_green(self):
        a, b = self.task("a", {"fail_a.txt": "x\n"}), self.task("b", {"fail_b.txt": "x\n"})
        self.enqueue(a, b)
        self.run_queue()
        self.assertEqual(self.states(a, b), ["failed", "failed"])
        self.assertEqual([self.results()[t.id]["failing"] for t in (a, b)], [[X + "a"], [X + "b"]])
        self.assertEqual(len(self.whole()), 1)

    def _fallback(self, a, b):
        with mock.patch.object(mergeq_run, "_isolate", side_effect=mergeq_run._isolate) as iso:
            self.enqueue(a, b)
            self.run_queue()
        self.assertTrue(iso.called)
        for r in self.results().values():
            self.assertNotIn("this task alone", r["detail"])

    def test_mergeq_culprit_passes_alone_everywhere_falls_back_to_bisection(self):
        a, b = self.task("a", {"pair_a.txt": "x\n"}), self.task("b", {"pair_b.txt": "x\n"})
        self._fallback(a, b)
        self.assertEqual(self.states(a, b), ["done", "failed"])
        self.assertIn("bisected", self.results()[b.id]["detail"])
        self.assertIn(self.main_tree(), [r["tree"] for r in self.whole() if not r["fails"]])

    def test_mergeq_culprit_red_main_blames_nobody_by_small_runs(self):
        self.on_main({"fail_main.txt": "x\n"})
        before = self.main_tree()
        self._fallback(self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"}))
        self.assertEqual(self.main_tree(), before)                               # and nothing merges

    def test_mergeq_culprit_red_main_repaired_in_the_batch_blames_no_innocent_task(self):
        """main is red on test_inv, `fix` repairs it, `bad` breaks it another way: alone on main `innocent` is red too."""
        self.on_main({"inv_red.txt": "x\n"})
        self.write_cfg(merge_batch=3)
        fix, bad = self.task("fix", {"inv_listed.txt": "x\n"}), self.task("bad", {"inv_new.txt": "x\n"})
        innocent = self.task("innocent", {"innocent.txt": "x\n"})
        self.enqueue(fix, bad, innocent)
        self.run_queue()
        self.assertEqual(self.states(fix, bad, innocent), ["done", "failed", "done"])
        self.assertIn("bisected", self.results()[bad.id]["detail"])
        self.assertIn(self.main_tree(), [r["tree"] for r in self.whole() if not r["fails"]])

    def test_mergeq_culprit_fallback_result_names_the_batch_output(self):
        """The small runs before the bisection (the last: main alone) are not the output of the failed task's result."""
        self.on_main({"inv_red.txt": "x\n"})
        fix, bad = self.task("fix", {"inv_listed.txt": "x\n"}), self.task("bad", {"inv_new.txt": "x\n"})
        self._fallback(fix, bad)
        self.assertEqual(self.states(fix, bad), ["done", "failed"])
        r = self.results()[bad.id]
        self.assertEqual((r["failing"], Path(r["out"]).name), ([X + "inv"], "b1-1.out"))     # the red batch's suite run
        self.assertIn(X + "inv", Path(r["out"]).read_text())

    def test_mergeq_culprit_red_without_ids_and_unclear_runs_fall_back(self):
        run, entries = mock.Mock(cfg={}, wt=self.tmp), [{"task": "a"}, {"task": "b"}]
        self.assertEqual(mp.culprits(run, "base", entries, []), [])
        answers = {"a": ([X + "z"], "o"), "b": (None, "o")}
        with mock.patch.object(mp, "_failing_on", side_effect=lambda r, b, es, i: answers[es[0]["task"]]):
            self.assertEqual(mp.culprits(run, "base", entries, [X + "z"]), [])

    def test_mergeq_culprit_sample_asks_every_file_first(self):
        ids = [f"tests/test_a.py::t{i}" for i in range(50)] + ["tests/test_b.py::t"]
        got = mp.sample(ids)
        self.assertEqual((len(got), got[:3]), (mp.CULPRIT_IDS, [ids[0], ids[50], ids[1]]))

    def test_mergeq_culprit_real_pytest_tests_the_other_tree_does_not_have(self):
        """A new test in an old file and one in a new file: pytest stops at an id a tree lacks (`ERROR: not found`),
        which is no failure of the task that lacks it."""
        self.write_cfg(merge_suite={"proj": f"{sys.executable} -m pytest -q -p no:cacheprovider tests"})
        ok = "def test_ok():\n    assert True\n"
        self.on_main({"tests/test_old.py": ok, ".gitignore": "__pycache__/\n"})
        a = self.task("a", {"a.txt": "a\n"})
        b = self.task("b", {"tests/test_old.py": ok + "\n\ndef test_new():\n    assert False\n",
                            "tests/test_fresh.py": "def test_f():\n    assert False\n"})
        with mock.patch.object(mergeq_run, "_isolate", side_effect=AssertionError("bisected")):
            self.enqueue(a, b)
            self.run_queue()
        self.assertEqual(self.states(a, b), ["done", "failed"])
        self.assertEqual(sorted(self.results()[b.id]["failing"]),
                         ["tests/test_fresh.py::test_f", "tests/test_old.py::test_new"])

    def test_mergeq_culprit_real_pytest_found_and_missing_ids_in_one_run(self):
        """b lacks a's new test but breaks an old one: the missing id is dropped, the other still asked."""
        self.write_cfg(merge_suite={"proj": f"{sys.executable} -m pytest -q -p no:cacheprovider tests"})
        old = "import os\n\n\ndef test_old():\n    assert not os.path.exists('bad.txt')\n"
        self.on_main({"tests/test_old.py": old, ".gitignore": "__pycache__/\n"})
        a = self.task("a", {"tests/test_old.py": old + "\n\ndef test_new():\n    assert False\n"})
        b = self.task("b", {"bad.txt": "x\n"})
        self.enqueue(a, b)
        self.run_queue()
        self.assertEqual([self.results()[t.id]["failing"] for t in (a, b)],
                         [["tests/test_old.py::test_new"], ["tests/test_old.py::test_old"]])


class TestDequeue(Base):
    def setUp(self):
        super().setUp()
        self.me("repo/p1")

    def me(self, who, src="pane"):
        p = mock.patch.object(orch_ident, "whoami", lambda: (who, None, src))
        p.start()
        self.addCleanup(p.stop)

    def owned(self, name, owner="repo/p1"):
        t = self.task(name, {f"{name}.txt": "x\n"})
        t.update(owner=owner)
        return tasks.resolve(t.id)

    def snap(self, t):
        return {str(f): f.read_bytes() for d in (config.tasks_dir() / t.id, mergeq.qdir("proj"))
                for f in d.rglob("*") if f.is_file()}

    def refused(self, t, pattern):
        before = self.snap(t)
        with self.assertRaisesRegex(OrchestratorError, pattern):
            orchestrator.merge_dequeue(t)
        self.assertEqual(self.snap(t), before)

    def test_mergeq_dequeue_takes_it_out_logs_it_and_the_task_is_as_before(self):
        a, b = self.owned("a"), self.owned("b")
        data = {k: v for k, v in a.data.items() if k != "updated"}
        self.enqueue(a, b)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["merge", "dequeue", a.id, "--why", "one more fix"])
        self.assertEqual(code, 0)
        self.assertIn("position 1", out.getvalue())
        self.assertEqual([e["task"] for e in mergeq.read("proj")["queue"]], [b.id])
        self.assertEqual({k: v for k, v in tasks.resolve(a.id).data.items() if k != "updated"}, data)
        self.assertRegex(self.events(), rf"{a.id} dequeued by repo/p1 .*one more fix")
        self.assertIn(f"merge dequeue {a.id}", a.read("decisions.md"))
        self.assertIn("Why: one more fix", a.read("decisions.md"))
        self.assertNotIn(a.id, orchestrator.merge_pending())
        self.run_queue()
        self.assertEqual(self.states(b), ["done"])
        self.assertNotIn("a.txt", self.main_files())
        self.enqueue(a)                                                          # and it can go in again
        self.run_queue()
        self.assertEqual(self.states(a), ["done"])

    def test_mergeq_dequeue_refused_once_its_batch_has_begun(self):
        a, b = self.owned("a"), self.owned("b")
        self.enqueue(a)
        mergeq_run.take("proj", 3)
        self.enqueue(b)
        self.refused(a, "has begun")
        orchestrator.merge_dequeue(b)                                            # the next batch's: still free
        mergeq_run.requeue_front("proj", mergeq.read("proj")["running"]["entries"])
        self.refused(a, "has begun")                                             # a batch's last step lists it twice

    def test_mergeq_dequeue_refused_when_the_batch_begins_between_look_and_lock(self):
        a = self.owned("a")
        self.enqueue(a)
        real = mergeq.update

        def late(name, fn):
            with mock.patch.object(mergeq, "update", real):
                mergeq_run.take("proj", 3)
            return real(name, fn)
        with mock.patch.object(mergeq, "update", late):
            with self.assertRaisesRegex(OrchestratorError, "has begun"):
                orchestrator.merge_dequeue(a)
        self.assertEqual(mergeq.read("proj")["running"]["tasks"], [a.id])

    def test_mergeq_dequeue_refused_for_anyone_but_the_owner(self):
        a = self.owned("a")
        self.enqueue(a)
        self.me("repo/p2")
        self.refused(a, "only the owner")
        self.me(orch_ident.UNKNOWN, "worker")
        self.refused(a, "only the owner")
        self.assertEqual([e["task"] for e in mergeq.read("proj")["queue"]], [a.id])
        self.me(orch_ident.UNKNOWN, "unknown")                                   # Ve's own shell, as for every op
        orchestrator.merge_dequeue(a)
        self.assertEqual(mergeq.read("proj")["queue"], [])

    def test_mergeq_dequeue_plan_owner_governs(self):
        p = tasks.new_task("a plan", repo=str(self.repo), mode="plan", owner="repo/p2")
        a = self.owned("a")
        a.update(plan=p.id)
        self.enqueue(a)
        self.refused(tasks.resolve(a.id), "only the owner")
        self.me("repo/p2")
        orchestrator.merge_dequeue(tasks.resolve(a.id))
        self.assertEqual(mergeq.read("proj")["queue"], [])

    def test_mergeq_dequeue_refused_without_a_repo(self):
        p = tasks.new_task("a plan", repo=None, mode="plan", owner="repo/p1")
        self.refused(p, "has no repository")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["merge", "dequeue", p.id]), 2)
        self.assertIn("no merge queue", err.getvalue())

    def test_mergeq_dequeue_refused_when_not_queued_or_by_a_worker(self):
        a = self.owned("a")
        with self.assertRaisesRegex(OrchestratorError, "not in the merge queue"):
            orchestrator.merge_dequeue(a)
        self.assertFalse(mergeq.qdir("proj").exists())                           # nothing made either
        self.enqueue(a)
        with mock.patch.object(orch_merge, "refuse_inside_worker", side_effect=OrchestratorError("a worker")):
            self.refused(a, "a worker")
