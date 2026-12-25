# -*- coding: utf-8 -*-
"""Short names on the run board's data (`webruns` / `webparts.Names`, task P49 · T4): every run carries `ref`, `label`
and `label_repo` from `names`, its steps / checks their S<n> / C<n> (`steps`), each repo row its plans in
`names.plans_order` (`plan_order`) (board_names_api); a poll reads no dossier and no names store for a name, and an
unchanged board gives an unchanged document (board_names_speed). In-process, a temporary CCBRIDGE_HOME."""
import builtins
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import names, names_store, webapi, webcache, webdelta, webparts, webruns  # noqa: E402


def graph(statuses):
    nodes = [{"id": f"P{i + 1}", "kind": "problem", "parent": None, "title": f"problem {i + 1}", "status": st}
             for i, st in enumerate(statuses)]
    nodes.append({"id": "P1.S1", "kind": "solution", "parent": "P1", "title": "s", "status": "done"})
    return {"schema": "beacon.graph/1", "title": "g", "nodes": nodes, "questions": []}


class NamesBoard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-boardnames-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.runs = self.tmp / "home", self.tmp / "runs"
        for d in (self.home / "tasks", self.home / "jobs", self.runs):
            d.mkdir(parents=True)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.tmp / "claude")})
        p.start()
        self.addCleanup(p.stop)
        names._cache.update(key=None, ix=None)
        names._dossiers.clear()
        names_store._roots.clear()
        self.repo = self.repo_dir("ccbridge")
        self.ts, self.items = 1_765_000_000, {}
        self.now = time.time()          # `doc`'s clock, held: `duration_s` moves in whole minutes between two builds

    def repo_dir(self, name):
        d = self.tmp / name
        (d / ".git").mkdir(parents=True, exist_ok=True)
        return os.path.realpath(str(d))

    def task(self, tid, title, repo=None, graph_doc=None, **d):
        self.ts += 10
        d = dict({"id": tid, "title": title, "status": "new", "jobs": [], "created_ts": self.ts,
                  "updated": "2026-12-11T10:00:00+0100", "repo": repo or self.repo,
                  "beacon_run": str(self.runs / tid)}, **d)
        (self.home / "tasks" / tid).mkdir(parents=True, exist_ok=True)
        (self.home / "tasks" / tid / "task.json").write_text(json.dumps(d))
        (self.runs / tid).mkdir(exist_ok=True)
        if graph_doc is not None:
            (self.runs / tid / "graph.json").write_text(json.dumps(graph_doc))
        return d

    def name(self, tid, **e):
        """One names.json entry (what `names_store.allocate` writes), the store written again."""
        self.items[tid] = dict({"path": e.pop("repo", self.repo), "created": self.ts}, **e)
        names_store.path().write_text(json.dumps({"v": 1, "items": self.items}))

    def doc(self):
        return webruns.runs_doc(str(self.runs), now=self.now)

    def by_id(self, doc):
        return {r["id"]: r for r in doc["runs"]}

    def fixture(self):
        """Plan P3 (two steps, a task T2 on step P1, its review, a REQ task, a no-plan task, an unnumbered task."""
        self.task("plan-a", "Names everywhere", mode="plan", status="active", links={"P1": "task-a", "P2": "task-gone"},
                  graph_doc=graph(["todo", "done"]))
        self.name("plan-a", kind="plan", title="Names everywhere", n=3)
        self.task("task-a", "Board shows names", plan="plan-a", graph_doc=graph(["todo", "pending_verification"]))
        self.name("task-a", kind="task", title="Board shows names", nums=[{"plan": "plan-a", "n": 2}])
        self.task("rev-a", "Independent review of task-a")
        self.name("rev-a", kind="review", of="task-a", r=1)
        self.task("req-a", "Eureka work", req="REQ-38")
        self.name("req-a", kind="task", title="Eureka work", nums=[{"req": "REQ-38", "n": 1}])
        self.task("loose-a", "Loose work")
        self.name("loose-a", kind="task", title="Loose work", nums=[{"n": 12}])
        self.task("fresh-a", "Not numbered yet")


class TestApi(NamesBoard):
    def test_board_names_api_run_fields(self):
        self.fixture()
        runs = self.by_id(self.doc())
        got = {k: (runs[k]["ref"], runs[k]["label"]) for k in ("plan-a", "task-a", "rev-a", "req-a", "loose-a")}
        self.assertEqual(got, {"plan-a": ("P3", "P3: Names everywhere"), "task-a": ("P3.T2", "P3 · T2: Board shows names"),
                               "rev-a": ("P3.T2.R1", "P3 · T2 review"), "req-a": ("REQ-38.T1", "REQ-38 · T1: Eureka work"),
                               "loose-a": ("P0.T12", "T12 (no plan): Loose work")})
        for tid in got:                                 # exactly what names says: the single source
            self.assertEqual(runs[tid]["label"], names.label(tid))
            self.assertEqual(runs[tid]["label_repo"], names.label(tid, repo=True))
        self.assertEqual(runs["task-a"]["label_repo"], "ccbridge P3 · T2: Board shows names")

    def test_board_names_api_steps_and_checks(self):
        self.fixture()
        doc = self.doc()
        runs = self.by_id(doc)
        self.assertEqual(runs["plan-a"]["steps"], {"P1": "S1", "P2": "S2"})
        self.assertEqual(runs["task-a"]["steps"], {"P1": "C1", "P2": "C2"})
        self.assertEqual(runs["loose-a"]["steps"], {})
        need = [n for n in doc["needs"] if n["run"] == "task-a" and n["kind"] == "verify"]
        self.assertEqual(len(need), 1)
        self.assertEqual(need[0]["node"], "P2")                         # the ledger's id stays the link
        self.assertTrue(need[0]["text"].startswith("C2 waits for verification"), need[0]["text"])

    def test_board_names_api_plans_order_running_first_then_newest(self):
        for tid, n, st in (("p-old-done", 1, "done"), ("p-run-1", 2, "active"), ("p-done-3", 3, "abandoned"),
                           ("p-run-4", 4, "active")):
            self.task(tid, f"plan {n}", mode="plan", status=st)
            self.name(tid, kind="plan", title=f"plan {n}", n=n)
        self.task("p-new", "unnumbered plan", mode="plan", status="active")
        doc = self.doc()
        row = [x for x in doc["repos"] if x["project"] == "ccbridge"][0]
        self.assertEqual(row["plan_order"], names.plans_order(self.repo) + ["p-new"])
        self.assertEqual(row["plan_order"], ["p-run-4", "p-run-1", "p-done-3", "p-old-done", "p-new"])
        # a plan ending moves it among the finished ones at the next build
        self.task("p-run-4", "plan 4", mode="plan", status="done")
        row = [x for x in self.doc()["repos"] if x["project"] == "ccbridge"][0]
        self.assertEqual(row["plan_order"], ["p-run-1", "p-run-4", "p-done-3", "p-old-done", "p-new"])

    def test_board_names_api_plans_order_two_folders_running_first(self):
        """Review F2: one project in two folders (each numbered on its own): the repo row lists the running plans of
        both folders before any finished one, each folder's own order (names.plans_order) kept inside a group."""
        b = self.repo_dir("b/ccbridge")
        for tid, n, st, repo in (("a-run-1", 1, "active", None), ("a-done-2", 2, "done", None),
                                 ("b-run-1", 1, "active", b), ("b-done-2", 2, "done", b), ("b-run-3", 3, "active", b)):
            kw = {"repo": repo} if repo else {}
            self.task(tid, f"plan {tid}", mode="plan", status=st, **kw)
            self.name(tid, kind="plan", title=f"plan {tid}", n=n, **kw)
        rows = [x for x in self.doc()["repos"] if x["project"] == "ccbridge"]
        self.assertTrue(rows)                                                   # a row per folder of the project
        for row in rows:
            order = row["plan_order"]
            self.assertEqual(sorted(order[:3]), ["a-run-1", "b-run-1", "b-run-3"], order)
            self.assertEqual(sorted(order[3:]), ["a-done-2", "b-done-2"], order)
            self.assertLess(order.index("b-run-3"), order.index("b-run-1"))     # newest P first within a folder

    def test_board_names_api_not_numbered_falls_back_to_id(self):
        self.fixture()
        r = self.by_id(self.doc())["fresh-a"]
        self.assertEqual(r["ref"], "fresh-a")
        self.assertEqual(r["label"], names.label("fresh-a"))
        self.assertTrue(r["label"].startswith("fresh-a"), r["label"])
        # its title changes: the label follows (an unnumbered label is made again when the title changed)
        self.task("fresh-a", "Renamed work")
        self.assertEqual(self.by_id(self.doc())["fresh-a"]["label"], "fresh-a: Renamed work")

    def test_board_names_api_mixed_repo_prefix(self):
        other = self.repo_dir("mast")
        self.task("plan-c", "C plan", mode="plan", status="active")
        self.name("plan-c", kind="plan", title="C plan", n=1)
        self.task("plan-m", "M plan", mode="plan", status="active", repo=other)
        self.name("plan-m", kind="plan", title="M plan", n=1, repo=other)
        runs = self.by_id(self.doc())
        self.assertEqual((runs["plan-c"]["label"], runs["plan-m"]["label"]), ("P1: C plan", "P1: M plan"))
        self.assertEqual((runs["plan-c"]["label_repo"], runs["plan-m"]["label_repo"]),
                         ("ccbridge P1: C plan", "mast P1: M plan"))

    def test_board_names_api_store_change_relabels(self):
        self.fixture()
        self.assertEqual(self.by_id(self.doc())["fresh-a"]["ref"], "fresh-a")
        self.name("fresh-a", kind="task", title="Not numbered yet", nums=[{"plan": "plan-a", "n": 3}])
        r = self.by_id(self.doc())["fresh-a"]
        self.assertEqual((r["ref"], r["label"]), ("P3.T3", "P3 · T3: Not numbered yet"))

    def test_board_names_api_delta_carries_new_label(self):
        self.fixture()
        old = webcache.Encoded(json.dumps(self.doc()).encode())
        v = webdelta.Versions()
        v.answer(old, None)
        self.name("loose-a", kind="task", title="Loose work", nums=[{"n": 12}, {"plan": "plan-a", "n": 4}])
        new = webcache.Encoded(json.dumps(self.doc()).encode())
        delta = json.loads(v.answer(new, old.tag).raw)
        self.assertNotIn("doc", delta)
        self.assertEqual([(r["id"], r["ref"], r["label"]) for r in delta["runs"]],
                         [("loose-a", "P3.T4", "P3 · T4: Loose work")])

    def test_board_names_api_odd_graph_node_ids(self):
        """A graph.json node id that is no string (a hand-edited or torn file) is no step name and no 500."""
        self.fixture()
        g = graph(["pending_verification"])
        g["nodes"].append({"id": ["P7"], "kind": "problem", "title": "odd", "status": "pending_verification"})
        (self.runs / "task-a" / "graph.json").write_text(json.dumps(g))
        doc = self.doc()
        self.assertEqual(self.by_id(doc)["task-a"]["steps"], {"P1": "C1"})
        self.assertEqual(sorted(n["text"][:2] for n in doc["needs"] if n["run"] == "task-a" and n["kind"] == "verify"),
                         ["C1", "wa"])

    def test_board_names_api_broken_store_ids(self):
        self.fixture()
        with mock.patch.object(names, "index", side_effect=ValueError("broken")):
            webparts.board_of(os.path.normpath(str(self.runs))).names.ix = object()     # force a fresh start
            r = self.by_id(self.doc())["plan-a"]
        self.assertEqual(r["ref"], "plan-a")


class TestSpeed(NamesBoard):
    def test_board_names_speed_no_dossier_or_store_read_per_poll(self):
        self.fixture()
        first = self.doc()
        opened, real_open, real_io = [], builtins.open, io.open

        def spy(real):
            def f(file, *a, **k):
                opened.append(str(file))
                return real(file, *a, **k)
            return f

        with mock.patch.object(names, "_build", side_effect=AssertionError("index rebuilt")), \
                mock.patch.object(names, "_dossier", side_effect=AssertionError("dossier read for a name")), \
                mock.patch.object(names_store, "read", side_effect=AssertionError("store read")), \
                mock.patch.object(builtins, "open", spy(real_open)), mock.patch.object(io, "open", spy(real_io)):
            second = self.doc()
        self.assertEqual([p for p in opened if p.endswith(("task.json", "names.json", "graph.json"))], [])
        self.assertEqual(json.dumps(first), json.dumps(second))

    def test_board_names_speed_unchanged_board_same_version(self):
        self.fixture()
        webapi._last.clear()
        a = webapi._stable_body("runs-names-test", self.doc(), lambda: 1.0)
        b = webapi._stable_body("runs-names-test", self.doc(), lambda: 2.0)
        self.assertIs(a, b)                                     # same body, same ETag: the poll gets a 304
        self.assertEqual(a.tag, b.tag)
        # one run changes: the delta carries that run alone, no other run's names moved
        v = webdelta.Versions()
        v.answer(a, None)
        self.task("task-a", "Board shows names", plan="plan-a", status="active", updated="2026-12-11T11:00:00+0100")
        c = webapi._stable_body("runs-names-test", self.doc(), lambda: 3.0)
        delta = json.loads(v.answer(c, a.tag).raw)
        self.assertEqual([r["id"] for r in delta["runs"]], ["task-a"])
        self.assertLess(len(v.answer(c, a.tag).raw), len(c.raw) // 2)


if __name__ == "__main__":
    unittest.main()
