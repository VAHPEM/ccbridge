# -*- coding: utf-8 -*-
"""A Claude pane's title names the plan it works on: "<n> · <plan's title>" (`termpoll.pane_title`), "+2" for further open
plans, "<n> · free" without one; the poll with the store off and on, and the page (tests/fixtures/webterm/harness.js)."""
import argparse
import os
import shutil
import unittest
from unittest import mock

import test_store_panes
import test_term_pane_names
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import cli_names, config, jobs, names_store, orch_base, tasks


class Poll(test_term_pane_names.Base):
    PANES = (0, 1, 2, 3, 4, 5, 6, 7)

    def test_panetitle_one_plan(self):
        long = "one database for every state file, step by step, with a way back at each step"
        self.plan(long, "ccbridge/p4")
        got = self.poll()[4]
        self.assertEqual((got["name"], got["plans"]), ("4 · " + long, ["P1: " + long]))

    def test_panetitle_several_plans_last_worked_first(self):
        first, second, _third = (self.plan(x, "ccbridge/p1") for x in ("first", "second", "third"))
        for n, (plan, at) in enumerate(((first, "10:00:01"), (second, "10:00:05"))):
            t = tasks.new_task("work", task_id=f"t1212-{200000 + n}-work", repo=str(self.repo), plan=plan.id, owner="ccbridge/p1")
            names_store.allocate(t)
            when = f"2026-12-12T{at}+0700"
            jobs.write_json(t.p("task.json"), dict(t.data, created=when, updated=when))
        got = self.poll()[1]
        self.assertEqual((got["name"], got["plans"]), ("1 · second +2", ["P1: first", "P2: second", "P3: third"]))
        second.update(status="done", finished="2026-12-12T11:00:00+0700")
        self.assertEqual(self.name(1), "1 · first +1")

    def test_panetitle_no_plan_is_free(self):
        a = self.plan("mine", "ccbridge/p2")
        self.assertEqual([self.name(n) for n in (1, 2, 6)], ["1 · free", "2 · mine", "6 · free"])
        a.update(owner="ccbridge/p6")                                       # taken over
        self.assertEqual([self.name(n) for n in (1, 2, 6)], ["1 · free", "2 · free", "6 · mine"])
        a.update(status="done", finished="2026-12-12T11:00:00+0700")
        self.assertEqual(self.name(6), "6 · free")

    def test_panetitle_unreadable_records_are_never_free(self):
        if tasks.on():
            self.skipTest("the records are tables")
        a, gone = self.plan("mine", "ccbridge/p1"), self.plan("deleted", "ccbridge/p2")
        shutil.rmtree(gone.dir)
        self.assertEqual([self.name(n) for n in (1, 2)], ["1 · mine", "2 · free"])     # a deleted plan blocks nothing
        for path in (names_store.path(), a.p("task.json")):
            good = path.read_bytes()
            for bad in (b"{not json", b"", b"[]", b"{}", b"null", b"\xff\xfe"):
                with self.subTest(file=path.name, bad=bad):
                    path.write_bytes(bad)
                    self.assertEqual([self.name(n) for n in (1, 2)], [None, None])
                    with mock.patch.object(jobs, "read_json", side_effect=AssertionError("a file was read again")):
                        self.assertIsNone(self.name(1))
            path.write_bytes(good)
            self.assertEqual([self.name(n) for n in (1, 2)], ["1 · mine", "2 · free"])

    @unittest.skipIf(os.geteuid() == 0, "root enters every folder")
    def test_panetitle_tasks_folder_not_accessible_is_never_free(self):
        if tasks.on():
            self.skipTest("the records are tables")
        self.plan("mine", "ccbridge/p1")
        root = config.tasks_dir()
        self.addCleanup(root.chmod, 0o700)
        root.chmod(0)
        self.assertEqual([self.name(n) for n in (1, 2)], [None, None])
        root.chmod(0o700)
        self.assertEqual([self.name(n) for n in (1, 2)], ["1 · mine", "2 · free"])

    def test_panetitle_renamed_plan_shows_its_short_name(self):
        a = self.plan("The board is served only to the app's own window and to nothing else", "ccbridge/p1")
        self.name(1)
        with mock.patch.object(orch_base, "refuse_inside_worker"):
            cli_names.cmd_rename(argparse.Namespace(task=a.id, title="Board only as the app", why=None))
        got = self.poll()[1]
        self.assertEqual((got["name"], got["plans"]), ("1 · Board only as the app", ["P1: Board only as the app"]))

    def test_panetitle_pane_0_and_eureka_as_before(self):
        self.plan("a plan", "ccbridge/p1")
        got = self.poll()
        self.assertEqual({"name", "plans"} & set(got[0]), set())             # the page's own "Terminal"
        self.assertEqual((got[7]["name"], got[7]["plans"]), ("Eureka ccbridge", []))


class PollStoreOn(test_store_panes.PanesOn, Poll):
    def test_panetitle_store_on_gives_the_same(self):
        self.assertTrue(tasks.on())
        self.plan("one\u202e <b>x</b>", "ccbridge/p1")
        self.plan("two", "ccbridge/p2")
        self.plan("three", "ccbridge/p2")
        got = self.poll()
        self.assertEqual({n: (got[n].get("name"), got[n].get("plans")) for n in (0, 1, 2, 3)},
                         {0: (None, None), 1: ("1 · one <b>x</b>", ["P1: one <b>x</b>"]), 2: ("2 · two +1", ["P2: two", "P3: three"]),
                          3: ("3 · free", [])})


@unittest.skipIf(NODE is None, "node not installed")
class Page(unittest.TestCase):
    def boot(self, first, body):
        return run_node("""
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, Object.assign({state: "running", exit_code: null}, %s)]}});
          await t.openAll();
          const tt = () => t.cards()[0].byClass("tt")[0], head = () => [txt(tt()), tt().getAttribute("title")], p = t.ts.panes.mast[1];
          %s""" % (first, body))

    def test_panetitle_page_follows_a_change(self):
        out = self.boot('{name: "1 · free", plans: []}', """
          const card = t.cards()[0], out = [head()];
          for (const x of [{name: "1 · Store", plans: ["P2: Store"]}, {name: "1 · Store +1", plans: ["P2: Store", "P3: Board"]}, {name: "1 · free", plans: []}]) {
            Object.assign(p, x); await t.timers.fire(); out.push(head());                    // one poll each
          }
          return {out, same: card === t.cards()[0]};""")
        self.assertEqual(out, {"out": [["1 · free", "1 · free"], ["1 · Store", "P2: Store"], ["1 · Store +1", "P2: Store\nP3: Board"],
                                       ["1 · free", "1 · free"]], "same": True})

    def test_panetitle_name_is_text_never_html(self):
        out = self.boot('{name: "1 · <img src=x onerror=alert(1)> +1", plans: ["P1: <img src=x onerror=alert(1)>", "P2: <b>b</b>"]}', """
          const kinds = () => tt().childNodes.filter((n) => n.tagName).map((n) => n.tagName), one = [head(), kinds()];
          Object.assign(p, {name: "1 · <b>b</b>", plans: ["P2: <b>b</b>"]}); await t.timers.fire();
          return [one, [head(), kinds()]];""")
        self.assertEqual(out[0], [["1 · <img src=x onerror=alert(1)> +1", "P1: <img src=x onerror=alert(1)>\nP2: <b>b</b>"], ["SPAN", "SPAN"]])
        self.assertEqual(out[1], [["1 · <b>b</b>", "P2: <b>b</b>"], []])

    def test_panetitle_confirmations_name_the_pane_number(self):
        out = self.boot('{name: "1 · free", plans: []}', """
          Object.assign(p, {name: "1 · Store", plans: ["P2: Store"]}); await t.timers.fire();
          t.btn(t.cards()[0], "New conversation").click(); await t.settle();
          const asked = txt(t.dialog()); await t.answerDialog(false);
          return {asked, labels: t.cards()[0].byClass("tch")[0].findAll((e) => e.tagName === "BUTTON" || e.tagName === "SELECT")
            .map((e) => e.getAttribute("aria-label")).filter((v) => v)};""")
        self.assertIn("Stop pane 1 · Store and start a new conversation?", out["asked"])
        self.assertGreater(len(out["labels"]), 4)
        self.assertEqual([v for v in out["labels"] if "pane 1 · Store" not in v], [])


if __name__ == "__main__":
    unittest.main()
