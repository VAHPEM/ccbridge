# -*- coding: utf-8 -*-
"""Short names (`ccbridge/names.py`, store `names_store.py`): numbering at creation (names_alloc), the resolver
(names_resolve), labels (names_label), orchestrator names (names_owner), the plans' order (names_order) and the cost of
a board poll (names_perf). In-process, a temporary CCBRIDGE_HOME."""
import builtins
import io
import json
import os
import shutil
import statistics
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import ownclock
import tmp_owner
from ccbridge import names, names_store, orch_ident, tasks


class NamesBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccbridge-names-"))
        self.addCleanup(tmp_owner.remove, self.tmp)
        self.home = self.tmp / "home"
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CCBRIDGE_ORCH", None)
        orch_ident.forget()
        self.addCleanup(orch_ident.forget)
        names._cache.update(key=None, ix=None)
        names._dossiers.clear()
        names_store._roots.clear()
        self.repo = self.repo_dir("ccbridge")
        self.n = 0

    def repo_dir(self, name):
        d = self.tmp / name
        (d / ".git").mkdir(parents=True, exist_ok=True)
        return d

    def make(self, title="work", repo=None, allocate=True, **data):
        self.n += 1
        data.setdefault("owner", "ccbridge/p1")
        t = tasks.new_task(title, task_id=f"t1211-{100000 + self.n}-{tasks.jobs.slug(title, 12)}",
                           repo=str(repo or self.repo), **data)
        if allocate:
            names_store.allocate(t)
        return t

    def plan(self, title="a plan", repo=None, **data):
        return self.make(title, repo, mode="plan", **data)


class TestAlloc(NamesBase):
    def test_names_alloc_plans_per_repo_from_one(self):
        a, b = self.plan("one"), self.plan("two")
        other = self.plan("elsewhere", repo=self.repo_dir("other"))
        self.assertEqual([names.ref(x.id) for x in (a, b, other)], ["P1", "P2", "P1"])
        self.assertEqual(names.number_of(other.id)["repo"], "other")

    def test_names_alloc_same_folder_name_two_repos_own_counters(self):
        a_dir, b_dir = self.repo_dir("a/foo"), self.repo_dir("b/foo")
        a, b = self.plan("in a", repo=a_dir), self.plan("in b", repo=b_dir)
        ta, tb = self.make("loose a", repo=a_dir), self.make("loose b", repo=b_dir)
        self.assertEqual([names.ref(x.id) for x in (a, b, ta, tb)], ["P1", "P1", "P0.T1", "P0.T1"])
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        for d, plan, loose in ((a_dir, a, ta), (b_dir, b, tb)):
            os.chdir(d)
            self.assertEqual(names.resolve("P1"), plan.id)
            self.assertEqual(names.resolve("P0.T1"), loose.id)
            self.assertEqual(names.plans_order(str(d)), [plan.id])
        self.assertEqual(names.resolve("P1", repo=str(b_dir)), b.id)
        with self.assertRaises(names.RefError) as cm:                  # the name alone: both repos, both paths
            names.resolve("foo:P1")
        self.assertIn(str(a_dir.resolve()), str(cm.exception))
        self.assertIn(str(b_dir.resolve()), str(cm.exception))

    def test_names_alloc_same_repo_path_case_one_counter(self):
        d = self.repo_dir("Work/Foo")
        alt = str(d).replace("/Work/Foo", "/work/foo")
        if not os.path.exists(alt) or not os.path.samefile(str(d), alt):
            self.skipTest("case-sensitive file system")
        a, b = self.plan("one", repo=d), self.plan("two", repo=alt)
        self.assertEqual([names.ref(x.id) for x in (a, b)], ["P1", "P2"])
        self.assertEqual(names.number_of(b.id)["repo"], "Foo")
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(alt)
        self.assertEqual(names.resolve("P1"), a.id)
        self.assertEqual(names.plans_order(alt), [b.id, a.id])

    def test_names_alloc_tasks_per_plan_in_join_order(self):
        p, q = self.plan("p"), self.plan("q")
        t1, u1, t2 = self.make("a", plan=p.id), self.make("b", plan=q.id), self.make("c", plan=p.id)
        self.assertEqual([names.ref(x.id) for x in (t1, u1, t2)], ["P1.T1", "P2.T1", "P1.T2"])
        self.assertEqual(names.number_of(t2.id), {"repo": "ccbridge", "plan": "P1", "task": "T2", "review": None,
                                                   "req": None})

    def test_names_alloc_link_later_gets_next_number_old_ref_resolves(self):
        p, q = self.plan("p"), self.plan("q")
        self.make("first", plan=q.id)
        t = self.make("moves", plan=p.id)
        self.assertEqual(names.ref(t.id), "P1.T1")
        t.update(plan=q.id)
        self.assertTrue(names_store.allocate(t, want=("tp", q.id)))
        self.assertEqual(names.ref(t.id), "P2.T2")
        self.assertEqual(names.resolve("P1.T1", repo="ccbridge"), t.id)      # the old ref keeps resolving
        self.assertFalse(names_store.allocate(t, want=("tp", q.id)))        # idempotent
        later = self.make("later", plan=p.id)
        self.assertEqual(names.ref(later.id), "P1.T2")                       # T1 of P1 never reused

    def test_names_alloc_reviews_take_no_t_number(self):
        p = self.plan()
        impl = self.make("impl", plan=p.id)
        r1 = self.make("Review", plan=p.id, review_of=impl.id)
        r2 = self.make("Review", plan=p.id, review_of=impl.id)
        nxt = self.make("next task", plan=p.id)
        self.assertEqual([names.ref(x.id) for x in (r1, r2, nxt)], ["P1.T1.R1", "P1.T1.R2", "P1.T2"])
        self.assertEqual(names.number_of(r2.id)["review"], 2)

    def test_names_alloc_req_tasks_per_req(self):
        a, b = self.make("x", req="REQ-38"), self.make("y", req="REQ-38")
        c = self.make("z", req="REQ-39")
        self.assertEqual([names.ref(x.id) for x in (a, b, c)], ["REQ-38.T1", "REQ-38.T2", "REQ-39.T1"])
        self.assertEqual(names.number_of(a.id)["req"], "REQ-38")
        self.assertIsNone(names.number_of(a.id)["plan"])

    def test_names_alloc_no_plan_tasks_p0_per_repo(self):
        a, b = self.make("a"), self.make("b", repo=self.repo_dir("other"))
        c = self.make("c")
        self.assertEqual([names.ref(x.id) for x in (a, b, c)], ["P0.T1", "P0.T1", "P0.T2"])
        self.assertEqual(names.number_of(b.id)["repo"], "other")

    def test_names_alloc_never_reused_after_abandon_or_deleted_dossier(self):
        a, b = self.plan("a"), self.plan("b")
        b.update(status="abandoned")
        shutil.rmtree(a.dir)                    # even a dossier gone keeps its number in the store
        c = self.plan("c")
        self.assertEqual(names.ref(b.id), "P2")
        self.assertEqual(names.ref(c.id), "P3")

    def test_names_alloc_renamed_repo_keeps_numbers(self):
        p = self.plan("before")
        t = self.make("task", plan=p.id)
        new = self.tmp / "ccbridge-two"
        os.rename(self.repo, new)
        rec = self.home / "term" / "renames.json"
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text(json.dumps({"renames": [{"old": str(self.repo), "new": str(new), "ts": time.time() + 1,
                                                "since": 0}]}))
        self.assertEqual(names.label(p.id, title=False, repo=True), "ccbridge-two P1")
        self.assertEqual(names.resolve("ccbridge-two:P1.T1"), t.id)
        time.sleep(1.1)
        q = self.make("after the rename", repo=new, mode="plan")
        self.assertEqual(names.ref(q.id), "P2")

    def test_names_alloc_concurrent_allocations_unique(self):
        ts = [self.plan(f"p{i}", allocate=False) for i in range(12)]
        th = [threading.Thread(target=names_store.allocate, args=(t,)) for t in ts]
        [x.start() for x in th]
        [x.join() for x in th]
        self.assertEqual(sorted(int(names.ref(t.id)[1:]) for t in ts), list(range(1, 13)))

    def test_names_alloc_failure_never_raises(self):
        t = self.plan(allocate=False)
        with mock.patch.object(names_store.jobs, "write_json", side_effect=OSError("disk full")):
            self.assertFalse(names_store.allocate(t))
        self.assertEqual(names.ref(t.id), t.id)          # not numbered: its full id


class TestResolve(NamesBase):
    def setUp(self):
        super().setUp()
        self.p = [self.plan("one"), self.plan("two"), self.plan("three")]
        self.t1 = self.make("first", plan=self.p[2].id)
        self.t2 = self.make("second", plan=self.p[2].id)
        self.rev = self.make("Review", plan=self.p[2].id, review_of=self.t2.id)
        self.rev2 = self.make("Review", plan=self.p[2].id, review_of=self.t2.id)
        self.req = self.make("eureka", req="REQ-38")
        self.loose = self.make("loose")

    def test_names_resolve_every_form(self):
        p3, t2 = self.p[2].id, self.t2.id
        forms = {"P3": p3, "p3": p3, "P3.T2": t2, "P3·T2": t2, "P3 · T2": t2, "P3 T2": t2, "p3.t2": t2,
                 "ccbridge:P3.T2": t2, "ccbridge P3": p3, "CCBRIDGE:p3": p3, "ccbridge P3 · T2": t2,
                 "P3.T2 review": self.rev.id, "P3.T2.R1": self.rev.id, "P3 · T2 review 2": self.rev2.id,
                 "P3.T2.r2": self.rev2.id, "REQ-38.T1": self.req.id, "req-38 · t1": self.req.id,
                 "P0.T1": self.loose.id, t2: t2}
        for text, want in forms.items():
            self.assertEqual(names.resolve(text, repo="ccbridge"), want, text)
        self.assertEqual(names.resolve(t2[:16]), t2)                    # an id prefix, as tasks.resolve takes it

    def test_names_resolve_repo_from_cwd(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        sub = self.repo / "deep" / "er"
        sub.mkdir(parents=True)
        os.chdir(sub)
        self.assertEqual(names.resolve("P3.T1"), self.t1.id)

    def test_names_resolve_repo_from_worktree_cwd(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        wt = self.tmp / "wt" / "x"
        wt.mkdir(parents=True)
        (wt / ".git").write_text(f"gitdir: {self.repo}/.git/worktrees/x\n")
        os.chdir(wt)
        self.assertEqual(names.resolve("P1"), self.p[0].id)

    def test_names_resolve_repo_from_identity(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.tmp)                                              # no repo here
        with mock.patch.object(orch_ident, "whoami", return_value=("ccbridge/p2", str(self.repo), "pane")):
            self.assertEqual(names.resolve("P2"), self.p[1].id)
        with mock.patch.object(orch_ident, "whoami", return_value=("app:cowork", None, "env")), \
                mock.patch("ccbridge.orch_comm.statuses", return_value={"app:cowork": {"repo": str(self.repo)}}):
            self.assertEqual(names.resolve("P2"), self.p[1].id)

    def test_names_resolve_refuses_without_repo(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.tmp)
        other = self.repo_dir("elsewhere")                             # P3 in two repos: still ask which
        for i in range(3):
            self.plan(f"other {i}", repo=other)
        with mock.patch.object(orch_ident, "whoami", return_value=("unknown", None, "unknown")):
            with self.assertRaises(names.RefError) as e:
                names.resolve("P3")
        self.assertIn("say which repo, e.g. ccbridge:P3", str(e.exception))
        self.assertIn("ccbridge:P3 (P3: three)", str(e.exception))     # the candidates
        self.assertEqual(names.resolve("REQ-38.T1"), self.req.id)       # a REQ needs no repo

    def test_names_resolve_unknown_lists_candidates(self):
        self.plan("other repo plan", repo=self.repo_dir("other"))
        with self.assertRaises(LookupError) as e:                       # a NameError-like LookupError
            names.resolve("P1", repo="nosuch")
        self.assertIsInstance(e.exception, NameError)
        self.assertIn("ccbridge:P1 (P1: one)", str(e.exception))
        self.assertIn("other:P1 (P1: other repo plan)", str(e.exception))
        for bad in ("P9", "P3.T7", "REQ-99.T1"):
            with self.assertRaises(names.RefError):
                names.resolve(bad, repo="ccbridge")
        with self.assertRaises(names.RefError):
            names.resolve("t1211-", repo="ccbridge")                    # an ambiguous id prefix

    def test_names_resolve_step_and_check_ids(self):
        self.assertEqual((names.step_label("P4"), names.check_label("P2")), ("S4", "C2"))
        self.assertEqual((names.step_id("S4"), names.check_id("C2"), names.step_id("P4"), names.check_id("P2")),
                         ("P4", "P2", "P4", "P2"))
        self.assertEqual((names.step_label("P4.S1"), names.step_id("S4.1"), names.step_id("s4.1")),
                         ("S4.1", "P4.S1", "P4.S1"))
        self.assertEqual((names.check_label("P2.S3"), names.check_id("C2.3")), ("C2.3", "P2.S3"))
        self.assertEqual(names.step_id(names.step_label("P4.S1.A2")), "P4.S1.A2")
        self.assertEqual(names.step_id("C4"), "C4")                    # the other letter: unchanged


class TestLabel(NamesBase):
    def test_names_label_formats(self):
        p = self.plan("demo off when idle, token-audit items")
        t = self.make("the names core", plan=p.id)
        r1, r2 = (self.make("Review", plan=p.id, review_of=t.id) for _ in range(2))
        q, loose = self.make("an experiment", req="REQ-38"), self.make("token audit follow-up")
        self.assertEqual(names.label(p.id), "P1: demo off when idle, token-audit items")
        self.assertEqual(names.label(t.id), "P1 · T1: the names core")
        self.assertEqual((names.label(r1.id), names.label(r2.id)), ("P1 · T1 review", "P1 · T1 review 2"))
        self.assertEqual(names.label(q.id), "REQ-38 · T1: an experiment")
        self.assertEqual(names.label(loose.id), "T1 (no plan): token audit follow-up")

    def test_names_label_repo_and_no_title(self):
        p = self.plan("plan title")
        t = self.make("task title", plan=p.id)
        self.assertEqual(names.label(t.id, repo=True), "ccbridge P1 · T1: task title")
        self.assertEqual(names.label(t.id, title=False), "P1 · T1")
        self.assertEqual(names.label(p.id, title=False, repo=True), "ccbridge P1")

    def test_names_label_cuts_long_titles(self):
        p = self.plan("x" * 61)
        ok = self.plan("y" * 60)
        self.assertEqual(names.label(p.id), "P1: " + "x" * 59 + "…")
        self.assertEqual(len(names.label(p.id)) - 4, 60)
        self.assertEqual(names.label(ok.id), "P2: " + "y" * 60)

    def test_names_label_not_numbered_shows_full_id(self):
        t = self.make("legacy work", allocate=False)
        self.assertEqual(names.label(t.id), f"{t.id}: legacy work")
        self.assertEqual(names.label(t.id, title=False), t.id)
        self.assertEqual(names.ref(t.id), t.id)
        self.assertIsNone(names.number_of(t.id))

    def test_names_label_rename_retitles(self):
        p = self.plan("long working title")
        p.update(title="short")
        names_store.retitle(p.id, "short")
        self.assertEqual(names.label(p.id), "P1: short")


class TestOwner(NamesBase):
    def test_names_owner_one_open_plan(self):
        self.plan("demo off when idle", owner="ccbridge/p1")
        self.assertEqual(names.owner_label("ccbridge/p1"), "P1: demo off when idle")
        self.assertEqual(names.owner_label("ccbridge/p1", repo=True), "ccbridge P1: demo off when idle")

    def test_names_owner_two_open_plans_numbers_ascending(self):
        self.plan("a", owner="ccbridge/p3")
        self.plan("b", owner="ccbridge/p1")
        self.plan("c", owner="ccbridge/p3")
        self.assertEqual(names.owner_label("ccbridge/p3"), "P1 + P3")
        self.assertEqual(names.owner_label("ccbridge/p3", repo=True), "ccbridge P1 + P3")

    def test_names_owner_closed_shows_check_most_recent(self):
        a, b = self.plan("first", owner="app:cowork"), self.plan("second", owner="app:cowork")
        b.update(status="abandoned", finished="2026-12-11T10:00:00+0700")
        a.update(status="done", finished="2026-12-11T11:00:00+0700")
        self.assertEqual(names.owner_label("app:cowork"), "✓ P1: first")
        self.assertEqual(names.owner_label("app:cowork", repo=True), "✓ ccbridge P1: first")
        self.plan("new one", owner="app:cowork")
        self.assertEqual(names.owner_label("app:cowork"), "P3: new one")

    def test_names_owner_never_owned_eureka_unknown(self):
        self.plan("someone else's", owner="ccbridge/p1")
        self.assertEqual(names.owner_label("ccbridge/p3"), "ccbridge · pane 3")
        self.assertEqual(names.owner_label("ccbridge/p3", repo=True), "ccbridge · pane 3")
        self.assertEqual(names.owner_label("app:cowork"), "app cowork")
        self.assertEqual(names.owner_label("ccbridge/eureka"), "ccbridge · Eureka")
        self.assertEqual(names.owner_label("unknown"), "unknown")
        self.assertEqual(names.owner_label("weird thing"), "weird thing")


class TestOrder(NamesBase):
    def test_names_order_running_first_newest_first(self):
        ps = [self.plan(f"p{i}") for i in range(1, 6)]
        ps[4].update(status="done")
        ps[1].update(status="abandoned")
        self.plan("elsewhere", repo=self.repo_dir("other"))
        want = [ps[3].id, ps[2].id, ps[0].id, ps[4].id, ps[1].id]
        self.assertEqual(names.plans_order("ccbridge"), want)
        self.assertEqual(names.plans_order(str(self.repo)), want)          # a path works too
        self.assertEqual(names.plans_order("nosuch"), [])


class TestPerf(NamesBase):
    def test_names_perf_index_once_no_file_opened_per_call(self):
        doc = {"v": 1, "items": {}}
        ids = []
        for i in range(1, 1001):
            tid = f"t1211-{i:06d}-synthetic"
            ids.append(tid)
            if i % 50 == 1:
                doc["items"][tid] = {"kind": "plan", "path": str(self.repo), "created": i, "title": f"plan {i}",
                                     "n": i // 50 + 1}
                plan = tid
            else:
                doc["items"][tid] = {"kind": "task", "path": str(self.repo), "created": i, "title": f"task {i}",
                                     "nums": [{"plan": plan, "n": i % 50 - 1 if i % 50 else 49}]}
        self.home.mkdir(parents=True, exist_ok=True)
        names_store.path().write_text(json.dumps(doc))
        names.label(ids[0])                                             # the first call builds the index
        builds, opens = [], []
        real_build, real_open, real_io, real_os = names._build, builtins.open, io.open, os.open
        with mock.patch.object(names, "_build", side_effect=lambda d: builds.append(1) or real_build(d)), \
                mock.patch.object(builtins, "open", side_effect=lambda *a, **k: opens.append(a) or real_open(*a, **k)), \
                mock.patch.object(io, "open", side_effect=lambda *a, **k: opens.append(a) or real_io(*a, **k)), \
                mock.patch.object(os, "open", side_effect=lambda *a, **k: opens.append(a) or real_os(*a, **k)):
            def cpu(fn):                                            # this thread's own work: the wall clock also counts the machine's load
                t0 = time.thread_time()
                fn()
                return time.thread_time() - t0

            def loop():
                n = 0
                for i in range(100_000):
                    n += i & 7

            def calls(some):
                for tid in some:
                    names.label(tid, repo=True)
                    names.resolve(names.ref(tid), repo="ccbridge")
            loops, took = [cpu(loop)], []
            for i in range(0, 1000, 100):                           # a loop beside each part: a busy core slows both
                took.append(cpu(lambda: calls(ids[i:i + 100])))
                loops.append(cpu(loop))
        self.assertEqual(builds, [])
        self.assertEqual(opens, [])
        ratio = statistics.median(t / max((a + b) / 2, 1e-4) for t, a, b in zip(took, loops, loops[1:]))
        self.assertLess(ratio, 30, (took, loops))              # 10 to 16 here; 0.5 s for all calls was 21 to 33
        t0, c0 = ownclock.now(), time.thread_time()            # CPU time misses waits: once more, beside the patches (the clock opens a file)
        calls(ids)
        waits = (ownclock.now() - t0) - (time.thread_time() - c0)
        self.assertLess(waits, 0.25, "label and resolve wait (a sleep, a lock, a process)")
        self.assertEqual(names.label(ids[1]), "P1 · T1: task 2")
        self.assertEqual(names.resolve("P20.T49", repo="ccbridge"), ids[-1])


if __name__ == "__main__":
    unittest.main()
