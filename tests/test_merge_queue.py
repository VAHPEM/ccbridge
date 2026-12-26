# -*- coding: utf-8 -*-
"""The merge queue (`merge enqueue`, `mergeq*`, `orch_merge`): temp git repos, a scratch CCBRIDGE_HOME and a fake
suite (FAKE_SUITE below) that fails for each `fail_<name>.txt` in the tree it runs in and logs every run (its
tree and test ids) to a file outside the tree. The runner runs in-process (`mergeq_run.main`) except where a real
detached runner is the point (lost batch)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import (cli_watch, config, jobs, mergeq, mergeq_patch, mergeq_run, mergeq_store, mergetry, orch_finish,  # noqa: E402
                      orch_merge, orchestrator, repoid, tasks, worktree)
from ccbridge.orch_base import OrchestratorError  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12

FAKE_SUITE = r'''
import json, os, subprocess, sys
ids = sys.argv[1:]
names = sorted(f[5:-4] for f in os.listdir(".") if f.startswith("fail_") and f.endswith(".txt"))
fails = [f"tests/test_x.py::test_{n}" for n in names]
flaky = os.environ.get("FAKE_FLAKY_COUNTER")
if flaky and os.path.exists("flaky.txt"):
    n = int(open(flaky).read() or 0) if os.path.exists(flaky) else 0
    open(flaky, "w").write(str(n + 1))
    if n == 0:
        fails.append("tests/test_x.py::test_flaky")
if ids:
    fails = [f for f in fails if f in ids]
for f in sorted(os.listdir(".")):      # odep_<name>.txt holds a test file: test_<name> fails after it (or in the suite)
    if f.startswith("odep_") and f.endswith(".txt"):
        victim = f"tests/test_x.py::test_{f[5:-4]}"
        leak = open(f).read().strip()
        if not ids or (victim in ids and leak in ids and ids.index(leak) < ids.index(victim)):
            fails.append(victim)
for f in sorted(os.listdir(".")):      # reduced_<name>.txt holds a test file: <file>::test_<name> fails in any id run
    if ids and f.startswith("reduced_") and f.endswith(".txt") and open(f).read().strip() in ids:
        fails.append(open(f).read().strip() + "::test_" + f[8:-4])
tree = subprocess.run(["git", "write-tree"], capture_output=True, text=True).stdout.strip()
files = sorted(f for f in os.listdir(".") if not f.startswith("."))
hook = os.environ.get("FAKE_SUITE_HOOK")
log = os.environ["FAKE_SUITE_LOG"]
first = not os.path.exists(log)
with open(log, "a") as fh:
    fh.write(json.dumps({"tree": tree, "files": files, "ids": ids, "fails": fails}) + "\n")
if hook and (first or os.environ.get("FAKE_SUITE_HOOK_ALWAYS")):
    subprocess.run(["/bin/sh", "-c", hook], check=True)
for f in fails:
    print("FAILED " + f + " - boom")
print(f"{len(fails)} failed" if fails else "all passed")
sys.exit(1 if fails else 0)
'''


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=Setup", "-c", "user.email=setup@example.invalid", *args],
                          cwd=str(cwd), capture_output=True, text=True, check=True).stdout


DEAD = {"pid": 999999, "start": "Thu Jan  1 00:00:00 1970"}


def log_text(name="proj"):
    """The whole log of a queue, wherever it is kept."""
    return "\n".join(mergeq_store.log_tail(name, 10 ** 6))


class MQBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-mq-")).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)]))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.repo = self.tmp / "proj"
        self.repo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "README.md").write_text("hello\nline2\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "init", cwd=self.repo)
        self.suite = self.tmp / "fake_suite.py"
        self.suite.write_text(FAKE_SUITE)
        self.log = self.tmp / "suite.log"
        env = {"CCBRIDGE_HOME": str(self.home), "CCBRIDGE_NO_NOTIFY": "1", "CCBRIDGE_NO_WINDOW": "1",
               "CCBRIDGE_WORKTREES_DIR": str(self.tmp / "wt"), "FAKE_SUITE_LOG": str(self.log)}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ("CLAUDECODE", "BEACON_RUN", "BEACON_WATCHDOG", "CCBRIDGE_KILL_TAG"):
            os.environ.pop(k, None)
        self.write_cfg()
        self.cfg = config.load()
        self.spawned = []
        self.spawn_patch = mock.patch.object(mergeq, "spawn", side_effect=lambda name: self.spawned.append(name) or 0)
        self.spawn_patch.start()
        self.addCleanup(lambda: self.spawn_patch.is_local is None or self.spawn_patch.stop())

    def write_cfg(self, **more):
        cfg = {"git_name": "Tester", "git_email": "tester@example.invalid", "merge_queue": {"proj": True},
               "merge_suite": {"proj": f"{sys.executable} {self.suite}"}, "beacon_python": str(self.tmp / "nopy")}
        cfg.update(more)
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.cfg = config.load()

    def task(self, name, files, title=None, repo=None):
        """A task in review with a worktree off main and `files` ({path: text}) written there, uncommitted."""
        repo = repo or self.repo
        t = tasks.new_task(title or f"task {name}", repo=str(repo), worktree=True, mode="beacon", linked=[])
        wt, branch = self.tmp / "wt" / t.id, f"ccbridge/{t.id}"
        wt.parent.mkdir(exist_ok=True)
        worktree.git(["worktree", "add", "-q", "-b", branch, str(wt), "main"], repo)       # as `worktree.create`
        for rel, text in files.items():
            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
            (wt / rel).write_text(text)
        t.update(workdir=str(wt), branch=branch, base_branch="main", base_commit=git("rev-parse", "main",
                 cwd=repo).strip(), status="review")
        return tasks.resolve(t.id)

    def enqueue(self, *ts, **kw):
        for t in ts:
            orchestrator.merge_enqueue(tasks.resolve(t.id), self.cfg, **kw)

    def run_queue(self):
        return mergeq_run.main("proj")

    def queue_now(self):
        """The queue's state as it is on disk, for `left_dead` (`store_both.QueueOn`: its rows)."""
        return (mergeq.qdir("proj") / "state.json").read_text()

    def left_dead(self, was):
        """The state is `was` again and its runner is dead: what a killed runner leaves behind. -> the state"""
        st = dict(json.loads(was), runner=dict(DEAD))
        (mergeq.qdir("proj") / "state.json").write_text(json.dumps(st))
        return st

    def runs(self):
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines() if x.strip()]

    def results(self):
        return {r["task"]: r for r in mergeq.read("proj")["results"]}

    def main_tree(self):
        return git("rev-parse", "main^{tree}", cwd=self.repo).strip()

    def main_files(self):
        return sorted(git("ls-tree", "--name-only", "main", cwd=self.repo).split())


class TestMQEnqueueAndPass(MQBase):
    def test_mq_enqueue_refusals(self):
        t = self.task("a", {"a.txt": "a\n"})
        self.write_cfg(merge_queue={})
        with self.assertRaisesRegex(OrchestratorError, "merge queue is off"):
            orchestrator.merge_enqueue(t, self.cfg)
        self.write_cfg()
        p = tasks.new_task("a plan", repo=str(self.repo), mode="plan")
        with self.assertRaisesRegex(OrchestratorError, "plan"):
            orchestrator.merge_enqueue(p, self.cfg)
        r = self.task("r", {"r.txt": "r\n"})
        r.update(req="REQ-1")
        with self.assertRaisesRegex(OrchestratorError, "Eureka"):
            orchestrator.merge_enqueue(tasks.resolve(r.id), self.cfg)
        d = self.task("d", {"d.txt": "d\n"})
        d.update(status="done")
        with self.assertRaisesRegex(OrchestratorError, "already done"):
            orchestrator.merge_enqueue(tasks.resolve(d.id), self.cfg)
        (self.repo / "README.md").write_text("dirty\n")         # finish's own refusal: the checkout is dirty
        with self.assertRaisesRegex(OrchestratorError, "merge not possible"):
            orchestrator.merge_enqueue(t, self.cfg)
        self.assertIsNone(tasks.resolve(t.id).data.get("finish_error"))     # no side effect, unlike a finish
        git("checkout", "README.md", cwd=self.repo)
        self.assertEqual(mergeq.read("proj")["queue"], [])
        orchestrator.merge_enqueue(t, self.cfg)
        with self.assertRaisesRegex(OrchestratorError, "already in the merge queue"):
            orchestrator.merge_enqueue(tasks.resolve(t.id), self.cfg)
        self.assertEqual([e["task"] for e in mergeq.read("proj")["queue"]], [t.id])
        self.assertEqual(self.spawned, ["proj"])        # enqueue starts the repo's runner

    def test_mq_enqueue_cli_needs_a_known_task_and_no_suite_refuses(self):
        t = self.task("a", {"a.txt": "a\n"})
        self.write_cfg(merge_suite={})
        with self.assertRaisesRegex(OrchestratorError, "no suite command"):
            orchestrator.merge_enqueue(t, self.cfg)

    def test_mq_batch_pass_merges_fifo_with_one_suite_run(self):
        ts = [self.task(n, {f"{n}.txt": f"{n}\n"}) for n in ("a", "b", "c")]
        self.enqueue(*ts, trailers=["Reviewed-by: Orchestrator"])
        self.assertEqual(self.run_queue(), 0)
        runs = self.runs()
        self.assertEqual(len(runs), 1, runs)                                   # one suite run for the batch
        self.assertEqual(runs[0]["files"], ["README.md", "a.txt", "b.txt", "c.txt"])
        res = self.results()
        self.assertEqual([res[t.id]["state"] for t in ts], ["done"] * 3)
        self.assertTrue(all(tasks.resolve(t.id).status() == "done" for t in ts))
        subjects = git("log", "--format=%s", "main", cwd=self.repo)
        order = [subjects.index(f"task {n}") for n in ("a", "b", "c")]
        self.assertEqual(order, sorted(order, reverse=True))                   # FIFO: a merged first
        self.assertIn("Reviewed-by: Orchestrator", git("log", "-3", "--format=%B", "main", cwd=self.repo))
        st = mergeq.read("proj")
        self.assertEqual((st["queue"], st["running"], st["runner"]), ([], None, None))

    def test_mq_batch_pass_respects_merge_batch(self):
        self.write_cfg(merge_batch=2)
        ts = [self.task(n, {f"{n}.txt": f"{n}\n"}) for n in ("a", "b", "c")]
        self.enqueue(*ts)
        self.run_queue()
        self.assertEqual([r["files"] for r in self.runs()],
                         [["README.md", "a.txt", "b.txt"], ["README.md", "a.txt", "b.txt", "c.txt"]])
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt", "c.txt"])

    def test_mq_tree_of_main_equals_the_tested_tree(self):
        ts = [self.task("a", {"a.txt": "a\n", "AGENTS.md": "dropping\n"}), self.task("b", {"sub/b.txt": "b\n"})]
        self.enqueue(*ts)
        self.run_queue()
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())
        self.assertNotIn("AGENTS.md", self.main_files())                     # a dropping is never merged
        self.assertNotIn("WARNING", " ".join(r["detail"] for r in self.results().values()))

class TestMQFailures(MQBase):
    def test_mq_conflict_leaves_the_batch_the_rest_merges(self):
        a = self.task("a", {"README.md": "hello\nmine\n"})
        b = self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        (self.repo / "README.md").write_text("hello\ntheirs\n")             # after the enqueue, which refuses a conflict
        git("commit", "-q", "-am", "main moved", cwd=self.repo)
        self.run_queue()
        res = self.results()
        self.assertEqual((res[a.id]["state"], res[b.id]["state"]), ("conflict", "done"))
        self.assertIn(f"merge enqueue {a.id}", res[a.id]["detail"])
        self.assertEqual(tasks.resolve(a.id).status(), "review")              # untouched: its worker merges main
        self.assertEqual(self.runs()[-1]["files"], ["README.md", "b.txt"])

    def test_mq_fail_one_task_gets_failed_with_its_test_ids(self):
        a = self.task("a", {"fail_alpha.txt": "x\n"})
        self.enqueue(a)
        self.run_queue()
        r = self.results()[a.id]
        self.assertEqual(r["state"], "failed")
        self.assertEqual(r["failing"], ["tests/test_x.py::test_alpha"])
        self.assertEqual(tasks.resolve(a.id).status(), "review")
        self.assertEqual(self.main_files(), ["README.md"])
        self.assertEqual(self.runs()[1]["ids"], ["tests/test_x.py::test_alpha"])   # re-run alone first

    def test_mq_flake_is_logged_counted_and_the_batch_re_run_once(self):
        os.environ["FAKE_FLAKY_COUNTER"] = str(self.tmp / "flaky.count")
        a = self.task("a", {"flaky.txt": "1\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "done")
        self.assertEqual([bool(r["ids"]) for r in self.runs()], [False, True, False])   # batch, alone, batch again
        self.assertEqual(mergeq.read("proj")["flakes"], 1)
        self.assertIn("flake", log_text())

    def test_mq_order_dependent_fails_together_is_failed_not_a_flake(self):
        a = self.task("a", {"odep_v.txt": "tests/test_leak.py\n", "tests/test_leak.py": "x\n",
                            "tests/test_zz.py": "z\n", "tests/helper.py": "h\n"})
        self.enqueue(a)
        self.run_queue()
        r = self.results()[a.id]
        self.assertEqual(r["state"], "failed")
        self.assertEqual(r["failing"], ["tests/test_x.py::test_v"])
        self.assertIn("order-dependent", r["detail"])
        self.assertIn("tests/test_leak.py", r["detail"])
        self.assertIn("pass alone", r["detail"])
        runs = self.runs()
        self.assertEqual(len(runs), 3, runs)                                  # batch, alone, together: no re-run
        self.assertEqual(runs[1]["ids"], ["tests/test_x.py::test_v"])
        self.assertEqual(runs[2]["ids"], ["tests/test_leak.py", "tests/test_x.py::test_v", "tests/test_zz.py"])
        self.assertEqual(mergeq.read("proj")["flakes"], 0)
        ev = log_text()
        self.assertIn("order-dependent", ev)
        self.assertIn("tests/test_x.py::test_v", ev)
        self.assertNotIn("flake:", ev)
        self.assertEqual(self.main_files(), ["README.md"])

    def test_mq_order_dependent_check_passes_together_is_a_flake_as_before(self):
        os.environ["FAKE_FLAKY_COUNTER"] = str(self.tmp / "flaky.count")
        a = self.task("a", {"flaky.txt": "1\n", "tests/test_new.py": "n\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "done")
        self.assertEqual([r["ids"] for r in self.runs()],
                         [[], ["tests/test_x.py::test_flaky"], ["tests/test_new.py", "tests/test_x.py::test_flaky"],
                          []])                                                # batch, alone, together, batch again
        self.assertEqual(mergeq.read("proj")["flakes"], 1)
        self.assertNotIn("order-dependent", log_text())

    def test_mq_order_dependent_only_when_the_failing_ids_fail_together(self):
        os.environ["FAKE_FLAKY_COUNTER"] = str(self.tmp / "flaky.count")      # review F1: another test failing in
        a = self.task("a", {"flaky.txt": "1\n", "tests/test_new.py": "n\n",    # the reduced session is no verdict
                            "reduced_needs_full_suite.txt": "tests/test_new.py\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "done")
        runs = self.runs()
        self.assertEqual(runs[2]["fails"], ["tests/test_new.py::test_needs_full_suite"])   # together: not test_flaky
        self.assertEqual(runs[3]["ids"], [])                                               # flake: the batch re-run
        self.assertEqual(mergeq.read("proj")["flakes"], 1)
        self.assertNotIn("order-dependent", log_text())

    def test_mq_order_dependent_note_survives_the_detail_cap_with_long_ids(self):
        names = [f"v{i}_" + "p" * 170 for i in range(8)]                       # review F2: 8 ids of ~200 chars
        files = {f"odep_{n}.txt": "tests/test_leak.py\n" for n in names}
        a = self.task("a", dict(files, **{"tests/test_leak.py": "x\n"}))
        self.enqueue(a)
        self.run_queue()
        r = self.results()[a.id]
        self.assertEqual(r["state"], "failed")
        self.assertLessEqual(len(r["detail"]), mergeq.DETAIL_MAX)
        self.assertTrue(r["detail"].startswith("order-dependent: 8 failing test(s) pass alone"), r["detail"][:80])
        self.assertEqual(mergeq.read("proj")["flakes"], 0)

    def test_mq_order_dependent_check_git_error_is_todays_flake(self):
        os.environ["FAKE_FLAKY_COUNTER"] = str(self.tmp / "flaky.count")
        a = self.task("a", {"flaky.txt": "1\n", "tests/test_new.py": "n\n"})
        self.enqueue(a)
        with mock.patch.object(mergeq_patch, "changed_tests", side_effect=mergeq_run.worktree.GitError("boom")):
            self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "done")
        self.assertEqual(mergeq.read("proj")["flakes"], 1)
        self.assertIn("no order-dependence check", log_text())

    def test_mq_order_dependent_without_changed_test_files_is_todays_flake(self):
        a = self.task("a", {"odep_v.txt": "tests/test_leak.py\n", "tests/notes.txt": "n\n"})
        self.enqueue(a)
        self.run_queue()
        r = self.results()[a.id]
        self.assertEqual(r["state"], "failed")                                # failed again on the re-run
        self.assertNotIn("order-dependent", r["detail"])
        self.assertEqual([bool(x["ids"]) for x in self.runs()], [False, True, False])   # no together run
        self.assertEqual(mergeq.read("proj")["flakes"], 1)

    def test_mq_order_dependent_in_a_batch_bisects_to_the_culprit(self):
        a = self.task("a", {"a.txt": "a\n"})
        b = self.task("b", {"odep_v.txt": "tests/test_leak.py\n", "tests/test_leak.py": "x\n"})
        self.enqueue(a, b)
        self.run_queue()
        res = self.results()
        self.assertEqual(res[a.id]["state"], "done")
        self.assertEqual(res[b.id]["state"], "failed")
        self.assertIn("order-dependent", res[b.id]["detail"])
        self.assertEqual(mergeq.read("proj")["flakes"], 0)
        self.assertEqual(self.main_files(), ["README.md", "a.txt"])

    def test_mq_result_cap_thousands_of_failing_ids_stay_small(self):
        ids = [f"tests/test_big.py::test_{i:05d}_" + "p" * 60 for i in range(3000)]
        out = str(mergeq.qdir("proj") / "runs" / "b9-1.out")
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-old", "failed", "x" * 50000, failing=list(ids)))
        mergeq.update("proj", lambda st: st["results"][-1].update(failing=list(ids), detail="y" * 50000))  # pre-cap
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-big", "failed", "suite failed: " + ", ".join(ids),
                                                           failing=list(ids), out=out))
        self.assertLess(len(json.dumps(mergeq.read("proj"))), 20000)   # 2 x 3000 ids uncapped: >500 KB
        res = self.results()
        for t in ("t-old", "t-big"):
            self.assertEqual(len(res[t]["failing"]), mergeq.FAILING_KEEP)
            self.assertEqual(res[t]["failing_total"], 3000)
            self.assertLessEqual(len(res[t]["detail"]), mergeq.DETAIL_MAX)
        self.assertEqual(res["t-big"]["failing"], ids[:mergeq.FAILING_KEEP])
        line = mergeq.event_line(res["t-big"])
        self.assertIn("3000 test(s) failed", line[:240])                     # watch cuts at 240: count and output first
        self.assertIn(f"suite output: {out}", line[:240])
        text = orchestrator.merge_status()
        self.assertIn("3000 test(s) failed", text)
        self.assertIn(f"suite output: {out}", text)

    def test_mq_result_cap_small_result_unchanged(self):
        a = self.task("a", {"fail_alpha.txt": "x\n"})
        self.enqueue(a)
        self.run_queue()
        r = self.results()[a.id]
        self.assertEqual(r["failing"], ["tests/test_x.py::test_alpha"])
        self.assertNotIn("failing_total", r)
        self.assertIn("1 test(s) failed", mergeq.event_line(r))

    def test_mq_runs_prune_keeps_running_named_and_newest(self):
        runs = mergeq.qdir("proj") / "runs"
        runs.mkdir(parents=True)
        for i in range(1, 31):
            for suffix in ("-1.out", "-1-alone.out", "-2.out"):
                (runs / f"b{i}{suffix}").write_text("x\n")
        (runs / "notes.txt").write_text("keep\n")
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t1", "failed", "boom", out=str(runs / "b2-1.out")))
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t2", "done", f"merged (suite {runs / 'b4-2.out'})"))
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t3", "failed", "order-dependent: ... (output "
                                                           f"{runs / 'b6-1-together.out'})"))
        mergeq.update("proj", lambda st: st.update(running={"id": "b3", "tasks": []}))
        gone = mergeq.update("proj", lambda st: mergeq.prune_runs("proj", st))
        left = {f.split("-")[0] for f in os.listdir(runs) if f.endswith(".out")}
        want = {"b2", "b3", "b4", "b6"} | {f"b{i}" for i in range(26, 31)}
        self.assertEqual(left, want)
        self.assertEqual(len(gone), (30 - len(want)) * 3)
        self.assertTrue((runs / "notes.txt").exists())
        self.assertTrue((runs / "b3-1-alone.out").exists())                  # every output of the running batch

    def test_mq_runs_prune_when_a_batch_starts(self):
        runs = mergeq.qdir("proj") / "runs"
        runs.mkdir(parents=True)
        for i in range(1, 11):
            (runs / f"b{i}-1.out").write_text("x\n")
        mergeq.update("proj", lambda st: st.update(seq=20))
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.run_queue()
        left = sorted(os.listdir(runs))
        self.assertNotIn("b1-1.out", left)
        self.assertIn("b10-1.out", left)
        self.assertIn("b21-1.out", left)                                     # the batch's own output
        self.assertIn("runs/ pruned", log_text())

    def test_mq_bisect_finds_the_culprit_and_innocents_merge_after_their_exact_run(self):
        a, b, c = (self.task("a", {"a.txt": "a\n"}), self.task("b", {"fail_b.txt": "b\n"}),
                   self.task("c", {"c.txt": "c\n"}))
        self.enqueue(a, b, c)
        self.run_queue()
        res = self.results()
        self.assertEqual([res[t.id]["state"] for t in (a, b, c)], ["done", "failed", "done"])
        self.assertEqual(res[b.id]["failing"], ["tests/test_x.py::test_b"])
        self.assertNotIn("fail_b.txt", self.main_files())
        passing = [r for r in self.runs() if not r["fails"]]
        self.assertEqual(passing[-1]["tree"], self.main_tree())             # what merged was tested exactly
        self.assertIn(["README.md", "a.txt"], [r["files"] for r in passing])

    def test_mq_bisect_two_culprits(self):
        a, b, c = (self.task("a", {"fail_a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"}),
                   self.task("c", {"fail_c.txt": "c\n"}))
        self.enqueue(a, b, c)
        self.run_queue()
        res = self.results()
        self.assertEqual([res[t.id]["state"] for t in (a, b, c)], ["failed", "done", "failed"])
        self.assertEqual(self.main_files(), ["README.md", "b.txt"])
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())


class TestMQAccuracy(MQBase):
    def test_mq_main_moved_during_the_suite_means_a_re_test(self):
        a = self.task("a", {"a.txt": "a\n"})
        os.environ["FAKE_SUITE_HOOK"] = (f"cd {self.repo} && echo o > other.txt && git add other.txt && "
                                         "git -c user.name=X -c user.email=x@example.invalid commit -q -m other")
        self.enqueue(a)
        self.run_queue()
        runs = self.runs()
        self.assertEqual([r["files"] for r in runs], [["README.md", "a.txt"], ["README.md", "a.txt", "other.txt"]])
        self.assertEqual(self.results()[a.id]["state"], "done")
        self.assertEqual(runs[-1]["tree"], self.main_tree())
        self.assertIn("moved", log_text())

    def test_mq_patch_changed_after_the_test_means_a_re_test(self):
        a = self.task("a", {"a.txt": "a\n"})
        os.environ["FAKE_SUITE_HOOK"] = f"echo late > {a.data['workdir']}/late.txt"
        self.enqueue(a)
        self.run_queue()
        runs = self.runs()
        self.assertEqual(len(runs), 2)
        self.assertIn("late.txt", runs[-1]["files"])
        self.assertEqual(runs[-1]["tree"], self.main_tree())
        self.assertIn("changed after the test", log_text())

    def test_mq_finish_refused_on_a_queue_repo_without_no_queue(self):
        a = self.task("a", {"a.txt": "a\n"})
        head = git("rev-parse", "main", cwd=self.repo)
        with mock.patch.object(orch_finish, "refuse_inside_worker"):
            with self.assertRaisesRegex(OrchestratorError, "ccbridge merge enqueue"):
                orchestrator.finish_task(a, self.cfg)
            self.assertEqual(git("rev-parse", "main", cwd=self.repo), head)       # nothing changed
            self.assertEqual(tasks.resolve(a.id).status(), "review")
            self.assertTrue(os.path.exists(a.data["workdir"]))
            orchestrator.finish_task(tasks.resolve(a.id), self.cfg, no_queue_why="hotfix, suite run by hand")
        self.assertEqual(self.main_files(), ["README.md", "a.txt"])
        self.assertIn("--no-queue", tasks.resolve(a.id).read("progress.md"))

    def test_mq_finish_refusal_spares_no_commit_and_queue_off_repos(self):
        a = self.task("a", {"a.txt": "a\n"})
        with mock.patch.object(orch_finish, "refuse_inside_worker"):
            orchestrator.finish_task(a, self.cfg, commit=False)                 # --no-commit: unaffected
        self.write_cfg(merge_queue={"proj": False})
        b = self.task("b", {"b.txt": "b\n"})
        with mock.patch.object(orch_finish, "refuse_inside_worker"):
            orchestrator.finish_task(b, self.cfg)
        self.assertIn("b.txt", self.main_files())

    def test_mq_finish_refusal_cli_no_queue_needs_why(self):
        a = self.task("a", {"a.txt": "a\n"})
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.environ.get("PYTHONPATH") or str(ROOT), str(ROOT)]))
        p = subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", "task", "finish", a.id, "--no-queue"], env=env,
                           capture_output=True, text=True, cwd=str(self.tmp))
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("--why", p.stderr)

    def test_mq_worker_cannot_enqueue(self):
        a = self.task("a", {"a.txt": "a\n"})
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.environ.get("PYTHONPATH") or str(ROOT), str(ROOT)]), CLAUDECODE="1")
        p = subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", "merge", "enqueue", a.id], env=env,
                           capture_output=True, text=True, cwd=str(self.tmp))
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("refused", p.stderr)
        self.assertEqual(mergeq.read("proj")["queue"], [])


class TestMQReviewFixes(MQBase):
    """Review round 1 of the merge queue: each test fails without its fix."""

    def test_mq_changed_patch_of_a_later_task_stops_the_first_merge_too(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        os.environ["FAKE_SUITE_HOOK"] = f"echo late > {b.data['workdir']}/late.txt"
        self.enqueue(a, b)
        self.run_queue()
        log = log_text()
        self.assertLess(log.index("changed after the test"), log.index(f"{a.id} finished"))   # main+a never alone
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())
        self.assertEqual(len(self.runs()), 2)

    def test_mq_moved_forever_ends_in_failed_not_a_loop(self):
        a = self.task("a", {"a.txt": "a\n"})
        os.environ["FAKE_SUITE_HOOK"] = (f"cd {self.repo} && echo o >> other.txt && git add other.txt && "
                                         "git -c user.name=X -c user.email=x@example.invalid commit -q -m other")
        os.environ["FAKE_SUITE_HOOK_ALWAYS"] = "1"
        self.enqueue(a)
        with mock.patch.object(mergeq_run, "RETESTS", 2):
            self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "failed")
        self.assertEqual(len(self.runs()), 2)
        self.assertEqual(mergeq.read("proj")["queue"], [])

    def test_mq_batch_pass_never_mixes_two_repos_of_one_name(self):
        other = self.tmp / "elsewhere" / "proj"
        other.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=other)
        (other / "OTHER.md").write_text("x\n")
        git("add", "-A", cwd=other)
        git("commit", "-q", "-m", "init", cwd=other)
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"}, repo=other)
        with self.assertRaisesRegex(OrchestratorError, f"2 repositories are named 'proj': {other}, {self.repo}"):
            self.enqueue(a)                                 # the settings say `proj`: which one is not known
        ids, suite = [repoid.key(str(r)) for r in (self.repo, other)], f"{sys.executable} {self.suite}"
        self.write_cfg(merge_queue=dict.fromkeys(ids, True), merge_suite=dict.fromkeys(ids, suite))
        self.enqueue(a, b)
        queues = [mergeq.folder_of(str(r)) for r in (self.repo, other)]
        self.assertEqual((queues, self.spawned), (["proj", f"proj-{ids[1]}"], queues))
        for q in queues:
            mergeq_run.main(q)
        self.assertEqual([{r["task"]: r["state"] for r in mergeq.read(q)["results"]} for q in queues], [{a.id: "done"}, {b.id: "done"}])
        self.assertEqual(len(self.runs()), 2)
        self.assertEqual(sorted(git("ls-tree", "--name-only", "main", cwd=other).split()), ["OTHER.md", "b.txt"])

    def test_mq_single_runner_picks_up_a_task_queued_while_it_exits(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a)
        real, calls = mergeq_run.take, []

        def take(name, n):
            out = real(name, n)
            calls.append(out[0])
            if len(calls) == 2:     # the queue looked empty: an enqueue now finds the lock still held
                orchestrator.merge_enqueue(tasks.resolve(b.id), self.cfg)
            return out
        with mock.patch.object(mergeq_run, "take", take):
            self.run_queue()
        self.assertEqual(self.results()[b.id]["state"], "done")

    def test_mq_fail_once_per_task_on_a_runner_error(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)

        def boom(run, entries):
            mergeq_run.requeue_front(run.name, entries[1:])
            raise RuntimeError("disk gone")
        first = mergeq_run.take("proj", 3)
        with mock.patch.object(mergeq_run, "run_batch", boom), \
                mock.patch.object(mergeq_run, "take", side_effect=[first, ([], None)]):
            mergeq_run._work("proj")
        st = mergeq.read("proj")
        self.assertEqual([(r["task"], r["state"]) for r in st["results"]], [(a.id, "failed")])
        self.assertEqual([e["task"] for e in st["queue"]], [b.id])     # requeued, not also failed
        self.assertIsNone(st["running"])

    def test_mq_fail_a_batch_that_cannot_start_does_not_stay_running(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        first = mergeq_run.take("proj", 3)
        with mock.patch.object(mergeq_run, "Run", side_effect=KeyError("repo")), \
                mock.patch.object(mergeq_run, "take", side_effect=[first, ([], None)]):
            mergeq_run._work("proj")
        st = mergeq.read("proj")
        self.assertIsNone(st["running"])
        self.assertEqual(st["results"][-1]["state"], "failed")


class TestMQRound2(MQBase):
    """Review round 2 (F1 / F2): main moves once, to the tested commit, or not at all."""

    def head(self, ref="main"):
        return git("rev-parse", ref, cwd=self.repo).strip()

    def test_mq_tree_untracked_claude_command_is_tested_and_merged(self):
        a = self.task("a", {"a.txt": "a\n", ".claude/commands/x.md": "x\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "done")
        self.assertIn(".claude/commands/x.md", git("ls-tree", "-r", "--name-only", "main", cwd=self.repo).split())
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())       # the finish commit is what was tested

    def test_mq_tree_mismatch_leaves_main_unchanged_and_the_task_finishable(self):
        a = self.task("a", {"a.txt": "a\n"})
        before = self.head()
        self.enqueue(a)
        with mock.patch.object(mergeq_run.mp, "tree_of", return_value="0" * 40), \
                mock.patch.object(mergeq_run, "RETESTS", 1):
            self.run_queue()
        self.assertEqual(self.head(), before)                               # never moved
        self.assertIn("is not the tested tree", log_text())
        t = tasks.resolve(a.id)
        self.assertEqual(t.status(), "review")
        self.assertTrue(os.path.isdir(t.data["workdir"]))
        self.assertEqual(git("show", "--name-only", "--format=", t.data["branch"], cwd=self.repo).split(), ["a.txt"])
        self.enqueue(a)                                                     # prepared, not merged: finishable
        self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "done")
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())

    def test_mq_tree_failed_finish_commit_of_one_task_main_holds_only_tested_trees(self):
        self.write_cfg(merge_batch=2)
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\ngit diff --cached --name-only | grep -q '^b.txt$' && exit 1\nexit 0\n")
        hook.chmod(0o755)
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        self.run_queue()
        res = self.results()
        self.assertEqual((res[a.id]["state"], res[b.id]["state"]), ("done", "refused"))
        self.assertIn("main unchanged", res[b.id]["detail"])
        self.assertIn(self.main_tree(), {r["tree"] for r in self.runs()})
        self.assertEqual(self.main_files(), ["README.md", "a.txt"])
        tb = tasks.resolve(b.id)
        self.assertEqual(tb.status(), "review")
        self.assertTrue((Path(tb.data["workdir"]) / "b.txt").exists())

    def test_mq_tree_refused_at_the_gate_no_task_merges_untested(self):
        self.write_cfg(merge_batch=2)
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        before = self.head()
        self.enqueue(a, b)
        real = orchestrator.merge_refusal
        with mock.patch.object(orchestrator, "merge_refusal",
                               side_effect=lambda t, cfg: "held by the test" if t.id == b.id else real(t, cfg)):
            self.run_queue()
        runs = self.runs()
        self.assertEqual([r["files"] for r in runs], [["README.md", "a.txt", "b.txt"], ["README.md", "a.txt"]])
        self.assertEqual(self.main_tree(), runs[-1]["tree"])               # a alone merged only after its own run
        self.assertEqual(git("rev-list", "--count", f"{before}..main", cwd=self.repo).strip(), "1")   # moved once
        self.assertEqual(self.results()[b.id]["state"], "refused")
        tb = tasks.resolve(b.id)
        self.assertEqual(tb.status(), "review")                             # prepared, kept, finishable
        self.enqueue(b)
        self.run_queue()
        self.assertEqual(self.results()[b.id]["state"], "done")
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt"])
        self.assertEqual(self.runs()[-1]["tree"], self.main_tree())

    def test_mq_tree_checkout_that_cannot_fast_forward_is_refused_not_re_tested(self):
        a = self.task("a", {"a.txt": "a\n"})
        (self.repo / "a.txt").write_text("Ve's untracked file\n")       # git refuses to overwrite it
        before = self.head()
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(len(self.runs()), 1)
        r = self.results()[a.id]
        self.assertEqual(r["state"], "refused")
        self.assertIn("not fast-forwarded", r["detail"])
        self.assertEqual(self.head(), before)
        self.assertEqual((self.repo / "a.txt").read_text(), "Ve's untracked file\n")

    def test_mq_tree_checkout_on_another_branch_is_never_fast_forwarded(self):
        a = self.task("a", {"a.txt": "a\n"})
        before = self.head()
        self.enqueue(a)
        with mock.patch.object(mergeq_run.worktree, "current_branch", return_value="other"):
            self.run_queue()
        self.assertEqual(self.results()[a.id]["state"], "refused")
        self.assertEqual(self.head(), before)

    def test_mq_tree_lost_batch_does_not_requeue_a_task_already_told(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        entries, _ = mergeq_run.take("proj", 2)
        mergeq.update("proj", lambda st: mergeq.add_result(st, b.id, "conflict", "told"))
        entries, _ = mergeq_run.take("proj", 2)                         # its runner is gone: the batch is re-taken
        self.assertEqual([e["task"] for e in entries], [a.id])

    def test_mq_tree_conflict_on_the_rebuild_is_a_conflict(self):
        self.write_cfg(merge_batch=3)
        a, b, c = (self.task(n, {f"{n}.txt": n}) for n in "abc")
        real, calls = mergeq_run.mp.build, []

        def build(repo, wt, base, merges, ident=None):
            calls.append([m[0] for m in merges])
            merged, conflicts, head = real(repo, wt, base, merges, ident)
            if len(calls) == 1:
                conflicts[b.id] = "test conflict"
            elif len(calls) == 2:
                conflicts[c.id] = "test conflict 2"
            return [m for m in merged if m not in conflicts], conflicts, head
        self.enqueue(a, b, c)
        with mock.patch.object(mergeq_run.mp, "build", side_effect=build):
            self.run_queue()
        res = self.results()
        self.assertEqual([res[x.id]["state"] for x in (a, b, c)], ["done", "conflict", "conflict"])

class TestMQRunnerAndEvents(MQBase):
    def test_mq_single_runner_per_repo(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        fd = mergeq.hold_runner_lock("proj")                   # a live runner holds the repo's lock
        try:
            self.spawned.clear()
            self.assertEqual(mergeq.ensure_runner("proj"), [])
            self.assertEqual(self.spawned, [])
            self.assertEqual(self.run_queue(), 0)                # a second runner exits without work
            self.assertEqual(self.runs(), [])
            self.assertEqual(len(mergeq.read("proj")["queue"]), 1)
        finally:
            os.close(fd)
        self.assertEqual(mergeq.ensure_runner("proj"), ["merge queue proj: runner 0 started"])

    def test_mq_lost_batch_is_re_run_by_tick_with_a_real_runner(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)

        def lost(st):        # a batch whose runner died (Mac restart): recorded, no live runner
            st["running"] = {"id": "b9", "entries": st["queue"], "since": "x", "tasks": [a.id, b.id]}
            st["queue"] = []
            st["runner"] = {"pid": 999999, "start": "Thu Jan  1 00:00:00 1970"}
        mergeq.update("proj", lost)
        self.assertIn("runner gone", orchestrator.merge_status())
        self.spawn_patch.stop()                                  # the real spawn from here on
        self.spawn_patch.is_local = None
        self.assertIn("re-runs a batch", " ".join(orchestrator.merge_tick()))
        end = time.time() + 60
        while time.time() < end and len(mergeq.read("proj")["results"]) < 2:
            time.sleep(0.1)
        end = time.time() + 30
        while time.time() < end and not mergeq.runner_free("proj"):
            time.sleep(0.1)
        res = self.results()
        self.assertEqual([res[t.id]["state"] for t in (a, b)], ["done", "done"],
                         (mergeq.qdir("proj") / "runner.log").read_text()[-2000:])
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt"])
        self.assertIn("re-run from the start", log_text())

    def test_mq_status_shows_queue_running_batch_and_results(self):
        a, b = self.task("a", {"fail_a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a)
        self.run_queue()
        self.enqueue(b)
        mergeq.update("proj", lambda st: st.update(running={"id": "b7", "tasks": [a.id], "base": "abcdef1234567",
                                                            "since": "2026-12-07T10:00:00", "out": "/x/b7-1.out"}))
        text = orchestrator.merge_status()
        for want in (f"1. {b.id}", "running batch b7", "abcdef1234", "since 2026-12-07T10:00:00", "/x/b7-1.out",
                     f"{a.id}: merge_failed"):
            self.assertIn(want, text)
        self.assertIn("merge queue proj", orchestrator.merge_status(str(self.repo)))

    def test_mq_watch_and_tick_lines_for_the_owner(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"fail_b.txt": "b\n"})
        c = self.task("c", {"README.md": "other\n"})
        self.enqueue(a)
        self.run_queue()
        self.enqueue(b)
        self.run_queue()
        self.enqueue(c)
        (self.repo / "README.md").write_text("moved\n")                      # after the enqueue, which refuses a conflict
        git("commit", "-q", "-am", "moved", cwd=self.repo)
        self.run_queue()
        lines = []
        with mock.patch.object(orchestrator, "eureka_caller", return_value=("factory", None)):
            cli_watch.watch(self.cfg, {a.id, b.id, c.id}, rounds=1, window=False, out=lines.append)
        text = "\n".join(lines)
        self.assertIn(f"{a.id}: merge_done:", text)
        self.assertIn(f"{b.id}: merge_failed:", text)
        self.assertIn(f"{c.id}: merge_conflict:", text)
        self.assertLess(text.index(f"{a.id}: merge_done"), text.index(f"{a.id}: task done"))
        tick_text, items = orchestrator.tick_items(self.cfg, window=False)
        self.assertIn(f"{c.id}: merge_conflict", tick_text)
        self.assertIn(f"merge:conflict:proj:", " ".join(s for i in items for s in i.get("signals") or ()))
        board_text, _ = orchestrator.board(self.cfg)
        self.assertIn(f"{a.id}: merge_done", board_text)

    def test_mq_latest_result_failed_then_done_is_one_item(self):
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-a", "failed", "suite failed: x"))
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-b", "conflict", "does not merge"))
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-a", "done", "merged into main"))
        got = mergeq.items()
        self.assertEqual([(i["id"], i["attention"].split(": ")[1]) for i in got],
                         [("t-b", "merge_conflict"), ("t-a", "merge_done")])
        self.assertEqual(len([r for r in mergeq.read("proj")["results"] if r["task"] == "t-a"]), 2)  # status keeps both
        lines = []
        with mock.patch.object(orchestrator, "eureka_caller", return_value=("factory", None)):
            cli_watch.watch(self.cfg, rounds=1, window=False, out=lines.append)
        text = "\n".join(lines)
        self.assertIn("t-a: merge_done", text)
        self.assertNotIn("t-a: merge_failed", text)                          # a new watch replays no stale result

    def test_mq_latest_result_old_newest_hides_the_task(self):
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-a", "failed", "suite failed: x"))
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-a", "done", "merged"))
        later = time.time() + mergeq.EVENT_HOURS * 3600 + 60
        self.assertEqual(mergeq.items(now=later), [])

    def test_mq_latest_result_watch_prints_each_result_as_it_lands(self):
        mergeq.update("proj", lambda st: mergeq.add_result(st, "t-a", "failed", "suite failed: x"))
        lines, calls = [], []

        def sleep(_):                                                       # between rounds: the re-run merges it
            calls.append(1)
            if len(calls) == 1:
                mergeq.update("proj", lambda st: mergeq.add_result(st, "t-a", "done", "merged into main"))
        with mock.patch.object(orchestrator, "eureka_caller", return_value=("factory", None)):
            cli_watch.watch(self.cfg, rounds=3, window=False, out=lines.append, sleep=sleep)
        merge = [x for x in lines if x.startswith("t-a: merge_")]
        self.assertEqual([x.split(": ")[1] for x in merge], ["merge_failed", "merge_done"])

    def test_mq_watch_holds_a_task_end_until_its_merge_line(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        a.update(status="done")                     # finished by the runner, its result not written yet
        lines = []
        with mock.patch.object(orchestrator, "eureka_caller", return_value=("factory", None)):
            cli_watch.watch(self.cfg, {a.id}, rounds=1, window=False, out=lines.append)
        self.assertNotIn(f"{a.id}: task done", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()


class MQReenqueue(MQBase):
    """Run by the module-level test below (its id is named by the round-3 review's verify)."""
    def reenqueue_case(self):
        a = self.task("a", {"README.md": "hello\nmine\n"})
        b = self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        (self.repo / "README.md").write_text("hello\ntheirs\n")
        git("commit", "-q", "-am", "main moved", cwd=self.repo)
        real, seen = mergeq_patch.run_suite, {}

        def suite(*args, **kw):
            if not seen:                    # a has its conflict line; its owner re-enqueues during b's suite
                seen["pending"] = orchestrator.merge_pending()
                with mock.patch.object(mergetry, "conflict", return_value=None):       # not sure: it queues
                    orchestrator.merge_enqueue(tasks.resolve(a.id), self.cfg)
                with self.assertRaisesRegex(OrchestratorError, "already in the merge queue"):
                    orchestrator.merge_enqueue(tasks.resolve(b.id), self.cfg)    # b is still in the batch
            return real(*args, **kw)
        with mock.patch.object(mergeq_patch, "run_suite", side_effect=suite):
            self.run_queue()
        self.assertNotIn(a.id, seen["pending"])                               # told: watch does not wait on it
        self.assertIn(b.id, seen["pending"])
        res = mergeq.read("proj")["results"]                                  # the next batch took it
        self.assertEqual([r["state"] for r in res if r["task"] == a.id], ["conflict", "conflict"])
        self.assertEqual(self.results()[b.id]["state"], "done")
        self.assertNotIn(a.id, orchestrator.merge_pending())


def test_mq_reenqueue_after_its_result_while_the_batch_runs():
    """A task told to re-enqueue (conflict) while its batch still runs is queued again, not refused / dropped."""
    res = unittest.TestResult()
    MQReenqueue("reenqueue_case").run(res)
    assert not res.errors and not res.failures, (res.errors + res.failures)[0][1]
