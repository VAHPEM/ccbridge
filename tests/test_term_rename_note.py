# -*- coding: utf-8 -*-
"""No green rename notes (P1): a successful rename shows nothing under the repo (the server sends no note, only
`renamed_from` for the tab to follow an open repo); a running one a neutral "renaming…"; a failed / partial one ONE
short red line whose full reason is only in its `title`, gone once Ve opens that repo or a later rename succeeds.
The real termrepos with a temporary HOME (GET /api/term/repos) and term.js in the node harness."""
import json
import os
import unittest
from unittest import mock

from term_helpers import key_of
from test_term_repos_listing import ListingBase
from test_web_board import NODE, read, term_src
from test_web_terminal import run_node

from ccbridge import termrepos


class TestServerNoSuccessNote(ListingBase):
    def rename(self, path, name):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude-config")}):
            return termrepos.rename(path, name, detach=False)

    def row(self, path):
        return next(r for r in self.listing() if r["key"] == key_of(path))

    def test_term_rename_no_note_after_a_successful_rename(self):
        made = self.new_repo()
        self.rename(made["path"], "shiny")
        dest = os.path.join(os.path.dirname(made["path"]), "shiny")
        self.assertEqual(termrepos.rename_status(dest)["state"], "renamed")     # the record exists (repo list, log)
        row = self.row(dest)
        self.assertNotIn("rename", row)                                        # ...but the board gets no note
        self.assertEqual(row["renamed_from"], made["path"])
        self.assertNotIn("reason", json.dumps(row))

    def test_term_rename_no_note_failed_is_short_with_its_time(self):
        made = self.new_repo()
        termrepos.set_status(made["path"], state="failed", reason="x" * 3000, old_path=made["path"], pid=1)
        rn = self.row(made["path"])["rename"]
        self.assertEqual(set(rn), {"state", "reason", "ts"})                    # no old_path: nothing to print it from
        self.assertEqual((rn["state"], len(rn["reason"])), ("failed", 1000))
        self.assertIsInstance(rn["ts"], int)
        self.assertNotIn("renamed_from", self.row(made["path"]))

    def test_term_rename_no_note_a_later_success_clears_the_failure(self):
        made = self.new_repo()
        termrepos.set_status(made["path"], state="failed", reason="nope", old_path=made["path"], pid=1)
        self.rename(made["path"], "shiny")
        dest = os.path.join(os.path.dirname(made["path"]), "shiny")
        self.assertNotIn("rename", self.row(dest))
        self.assertIsNone(termrepos.rename_status(made["path"]))

    def test_term_rename_no_note_deleting_and_broken_records_add_nothing(self):
        made = self.new_repo()
        for rec in ({"state": "deleting", "pid": os.getpid()}, {"state": "odd"}, {"state": "renamed", "old_path": 5}):
            with self.subTest(rec=rec):
                termrepos.status_path().write_text(json.dumps({made["path"]: dict(rec, ts=1)}), encoding="utf-8")
                row = self.row(made["path"])
                self.assertFalse({"rename", "renamed_from"} & set(row), row)


@unittest.skipUnless(NODE, "node not found")
class TestPageNoSuccessNote(unittest.TestCase):
    def test_term_rename_no_note_render(self):
        out = run_node("""
          const why = "another repo is named 'x' (/Users/ve/x-pane1.md exists (/Users/ve/new-repository-2-pane1.md left as is))";
          const repos = [{key: "ok1", name: "renamed", path: "/t/renamed", renamed_from: "/t/new-repository"},
                         {key: "old1", name: "legacy", path: "/t/legacy", rename: {state: "renamed", reason: "r", old_path: "/t/o"}},
                         {key: "bad1", name: "foo", path: "/t/foo", rename: {state: "failed", reason: why, ts: 5}},
                         {key: "par1", name: "bar", path: "/t/bar", rename: {state: "partial", reason: "undo failed", ts: 6}},
                         {key: "run1", name: "baz", path: "/t/baz", rename: {state: "renaming", reason: "long text", ts: 7}}];
          const t = await H.boot({hash: "#/terminal", repos});
          const rows = () => t.page().byClass("trepo").map((a) => a.byClass("trst").map((e) => [txt(e), e.className, e.getAttribute("title")]));
          const first = rows();
          await t.go("#/terminal/bad1");                       // Ve opens the repo: its failed line goes
          const opened = rows();
          await t.go("#/terminal/par1");
          const both = rows();
          return {first, opened, both, pure: [T.renameLine(null), T.renameLine({state: "renamed", reason: "x"}), T.renameLine({state: "failed", reason: ""})]};
        """)
        why = ("another repo is named 'x' (/Users/ve/x-pane1.md exists (/Users/ve/new-repository-2-pane1.md "
               "left as is))")
        self.assertEqual(out["first"], [
            [], [],
            [["rename failed", "trst bad", "rename failed: " + why]],
            [["rename partly rolled back", "trst bad", "rename partly rolled back: undo failed"]],
            [["renaming…", "trst", "renaming…"]]])
        self.assertEqual(out["opened"][2], [])
        self.assertEqual(out["both"][2:4], [[], []])
        self.assertEqual(out["pure"], [None, None, ["rename failed", "bad", "rename failed"]])

    def test_term_rename_no_note_css_has_no_green(self):
        css = read("board.css")
        self.assertNotIn(".trst.ok", css)
        self.assertNotIn("renamed from", term_src())


if __name__ == "__main__":
    unittest.main()
