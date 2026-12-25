# -*- coding: utf-8 -*-
"""Terminal-tab panes named after their plan (P49 · T5): `GET /api/term/panes?repo=K` (termpoll.panes_answer) gives
each orchestrator pane `name` = names.owner_label of its identity and `plans` (the full labels behind "P3 + P4");
the shell keeps its own; the name follows plan new / rename / finish / abandon on the next poll; a poll with nothing
changed reads no dossier; the markers poll is untouched. Temporary CCBRIDGE_HOME only: no pane is started."""
import builtins
import contextlib
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ccbridge import jobs, names, names_store, orch_ident, tasks, termctx, termidle, termpoll, termscan, termsess, \
    termwait


class Base(unittest.TestCase):
    PANES = (0, 1, 2, 3, 7)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-tpn-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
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
        self.repo = self.tmp / "ccbridge"
        (self.repo / ".git").mkdir(parents=True)
        self.n = 0
        for target, kw in ((termsess, {"listed": lambda key: list(self.PANES)}),
                           (termctx, {"pane_entry": lambda key, rp, p: {"pane": p, "state": "running", "kind":
                                      "shell" if p == 0 else "eureka" if p == 7 else "claude"}}),
                           (termscan, {"one_table": contextlib.nullcontext}),
                           (termwait, {"all_waiting": lambda: {}}),
                           (termidle, {"states": lambda: {}, "running": lambda listing: {}})):
            for name, fn in kw.items():
                p = mock.patch.object(target, name, fn)
                p.start()
                self.addCleanup(p.stop)

    def plan(self, title, owner, repo=None):
        self.n += 1
        t = tasks.new_task(title, task_id=f"t1211-{200000 + self.n}-{jobs.slug(title, 12)}",
                           repo=str(repo or self.repo), mode="plan", owner=owner)
        names_store.allocate(t)
        return t

    def poll(self):
        status, doc = termpoll.panes_answer("k1", {"k1": str(self.repo)}.get)
        self.assertEqual(status, 200)
        return {e["pane"]: e for e in doc["panes"]}

    def name(self, pane):
        return self.poll()[pane].get("name")


class TestApi(Base):
    def test_term_names_api_no_plan_eureka_shell(self):
        got = self.poll()
        self.assertEqual(got[1]["name"], "ccbridge · pane 1")
        self.assertEqual(got[3]["name"], "ccbridge · pane 3")
        self.assertEqual(got[7]["name"], "Eureka ccbridge")                 # eureka_names (no REQ yet)
        self.assertEqual(got[1]["plans"], [])
        self.assertNotIn("name", got[0])                         # the shell keeps "Terminal" (the page's own)
        self.assertNotIn("plans", got[0])

    def test_term_names_api_one_open_plan(self):
        self.plan("demo off when idle, token-audit items", "ccbridge/p1")
        got = self.poll()
        self.assertEqual(got[1]["name"], "P1: demo off when idle, token-audit items")
        self.assertEqual(got[2]["name"], "ccbridge · pane 2")    # another pane's plan is not its own

    def test_term_names_api_two_plans_hover_lists_full_labels(self):
        self.plan("first thing", "ccbridge/p2")
        self.plan("someone else's", "ccbridge/p1")
        self.plan("third thing", "ccbridge/p2")
        got = self.poll()[2]
        self.assertEqual(got["name"], "P1 + P3")
        self.assertEqual(got["plans"], ["P1: first thing", "P3: third thing"])
        self.assertEqual(self.poll()[1]["plans"], [])            # one plan: its name is the full label already

    def test_term_names_api_hover_cross_repo(self):
        """A pane may own plans of another repo (`plan new --repo`): each P<n> of the hover resolves in its own repo,
        not the pane's (ccbridge P1 is pane 2's; pane 1 owns ccbridge P2 and beacon P1, and beacon P2 + P3)."""
        other = self.tmp / "beacon"
        (other / ".git").mkdir(parents=True)
        self.plan("ccbridge first plan, not this pane's", "ccbridge/p2")
        self.plan("ccbridge plan of pane one", "ccbridge/p1")
        self.plan("beacon plan of pane one", "ccbridge/p1", other)
        got = self.poll()[1]
        self.assertEqual(got["name"], "P1 + P2")
        self.assertEqual(sorted(got["plans"]), ["beacon P1: beacon plan of pane one",
                                                "ccbridge P2: ccbridge plan of pane one"])
        self.plan("beacon second", "ccbridge/p2", other)
        self.plan("beacon third", "ccbridge/p1", other)
        got = self.poll()[1]
        self.assertEqual(got["name"], "P1 + P2 + P3")
        self.assertEqual(sorted(got["plans"]), ["beacon P1: beacon plan of pane one",
                                                "beacon P3: beacon third", "ccbridge P2: ccbridge plan of pane one"])

    def test_term_names_api_closed_plans_check_mark_until_new(self):
        a = self.plan("first", "ccbridge/p1")
        b = self.plan("second", "ccbridge/p1")
        b.update(status="abandoned", finished="2026-12-11T10:00:00+0700")
        a.update(status="done", finished="2026-12-11T11:00:00+0700")
        self.assertEqual(self.name(1), "✓ P1: first")
        self.plan("third", "ccbridge/p1")
        self.assertEqual(self.name(1), "P3: third")

    def test_term_names_api_follows_new_rename_finish_abandon_next_poll(self):
        self.assertEqual(self.name(1), "ccbridge · pane 1")
        a = self.plan("draft title", "ccbridge/p1")                       # plan new
        self.assertEqual(self.name(1), "P1: draft title")
        a.update(title="settled title")                                    # what `ccbridge rename` writes
        names_store.retitle(a.id, "settled title")
        self.assertEqual(self.name(1), "P1: settled title")
        b = self.plan("second", "ccbridge/p1")
        got = self.poll()[1]
        self.assertEqual((got["name"], got["plans"]), ("P1 + P2", ["P1: settled title", "P2: second"]))
        b.update(status="abandoned", finished="2026-12-11T10:00:00+0700")  # abandon
        self.assertEqual(self.name(1), "P1: settled title")
        a.update(status="done", finished="2026-12-11T11:00:00+0700")       # finish
        self.assertEqual(self.name(1), "✓ P1: settled title")

    def test_term_names_api_uses_identity_of_the_real_repo_folder(self):
        link = self.tmp / "alias"
        link.symlink_to(self.repo)                                          # orch_ident: basename of the realpath
        self.plan("via link", "ccbridge/p1")
        status, doc = termpoll.panes_answer("k1", {"k1": str(link)}.get)
        self.assertEqual({e["pane"]: e.get("name") for e in doc["panes"]}[1], "P1: via link")

    def test_term_names_api_names_failure_never_breaks_the_poll(self):
        with mock.patch.object(names, "owner_label", side_effect=ValueError("broken store")):
            got = self.poll()
        self.assertEqual(got[1]["state"], "running")
        self.assertNotIn("name", got[1])                                    # the page keeps "Claude Code 1"


    def test_term_names_api_plan_labels_in_plans_order(self):
        ps = [self.plan(f"plan {i}", "ccbridge/p1") for i in range(1, 5)]
        ps[3].update(status="done", finished="2026-12-11T10:00:00+0700")
        ps[1].update(status="abandoned", finished="2026-12-11T10:00:00+0700")
        status, doc = termpoll.panes_answer("k1", {"k1": str(self.repo)}.get)
        self.assertEqual(doc["plan_labels"], [{"id": ps[2].id, "label": "P3: plan 3"},
                                              {"id": ps[0].id, "label": "P1: plan 1"},
                                              {"id": ps[3].id, "label": "P4: plan 4"},
                                              {"id": ps[1].id, "label": "P2: plan 2"}])
        self.assertEqual([x["id"] for x in doc["plan_labels"]], names.plans_order("ccbridge"))


class TestSpeed(Base):
    def test_term_names_speed_no_dossier_read_when_nothing_changed(self):
        for i in range(30):
            self.plan(f"plan {i}", f"ccbridge/p{1 + i % 3}")
        from ccbridge import termalias
        termalias.record_path().parent.mkdir(parents=True, exist_ok=True)
        termalias.record_path().write_text("[]")          # a rename record exists: a path lookup would read it
        first = self.poll()
        names._cache.update(key=None, ix=None)
        self.poll()                                         # the index rebuilt once with the record in its key
        reads, builds, opens = [], [], []
        real_read, real_build, real_open, real_io = jobs.read_json, names._build, builtins.open, io.open
        with mock.patch.object(jobs, "read_json", side_effect=lambda p, *a, **k: reads.append(str(p)) or
                               real_read(p, *a, **k)), \
                mock.patch.object(names, "_build", side_effect=lambda d: builds.append(1) or real_build(d)), \
                mock.patch.object(builtins, "open", side_effect=lambda *a, **k: opens.append(str(a[0])) or
                                  real_open(*a, **k)), \
                mock.patch.object(io, "open", side_effect=lambda *a, **k: opens.append(str(a[0])) or
                                  real_io(*a, **k)):
            again = self.poll()
        self.assertEqual(again, first)
        self.assertEqual((reads, builds, opens), ([], [], []))
        tasks.Task(self.home / "tasks" / sorted(os.listdir(self.home / "tasks"))[0]).update(status="done")
        with mock.patch.object(jobs, "read_json", side_effect=lambda p, *a, **k: reads.append(str(p)) or
                               real_read(p, *a, **k)):
            self.poll()
        self.assertEqual(len(reads), 1)                    # only the dossier that changed is read again
        self.assertTrue(reads[0].endswith("task.json"))

    def test_term_names_speed_markers_path_unchanged(self):
        """No pane, no name looked up; the panes there are carry theirs (test_web_term_plan_names.py)."""
        self.plan("a plan", "ccbridge/p1")
        with mock.patch.object(names, "owner_label", side_effect=AssertionError("names on the markers path")), \
                mock.patch.object(names, "index", side_effect=AssertionError("names on the markers path")):
            status, doc = termpoll.markers_answer([{"key": "k1", "path": str(self.repo)}])
        self.assertEqual(status, 200)
        self.assertEqual(sorted(doc), ["names", "quiet", "repos_version", "running", "slots", "waiting"])


if __name__ == "__main__":
    unittest.main()
