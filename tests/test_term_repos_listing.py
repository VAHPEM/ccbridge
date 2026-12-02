# -*- coding: utf-8 -*-
"""GET /api/term/repos: a termrepos registry repo carries `created_ts` and `rename` (what web/term.js reads), any other
repo only `rename` when it has a status; end to end, the server's own answer puts a repo made by "+ New" first on a freshly loaded page. The real
termrepos with a temporary HOME."""
import json
import os
import time
import unittest
from unittest import mock

from term_helpers import ServerBase, key_of
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import termrepos

BASIC = {"key", "name", "path"}


class ListingBase(ServerBase):
    def setUp(self):
        super().setUp()
        user_home = self.tmp / "u"                             # `create(parent="~")`: never the real home
        user_home.mkdir()
        p = mock.patch.dict(os.environ, {"HOME": str(user_home)})
        p.start()
        self.addCleanup(p.stop)

    def listing(self):
        st, _, body = self.req("/api/term/repos")
        self.assertEqual(st, 200, body)
        return json.loads(body)["repos"]

    def new_repo(self):
        st, doc = self.post("/api/term/repos/new", {})
        self.assertEqual(st, 200, doc)
        return doc


class TestListingFields(ListingBase):
    def test_repos_created_ts_on_registry_entries_only(self):
        before = int(time.time())
        made = self.new_repo()
        board, mine = self.listing()
        self.assertEqual(set(board), BASIC)
        self.assertEqual(board["key"], self.key)
        self.assertEqual(set(mine), BASIC | {"created_ts"})
        self.assertEqual({k: mine[k] for k in BASIC}, made)
        self.assertIs(type(mine["created_ts"]), int)
        self.assertTrue(before <= mine["created_ts"] <= time.time(), mine)

    def test_repos_created_ts_and_rename_on_a_registry_repo_the_board_lists_too(self):
        made = self.new_repo()
        self.task("t-b", made["path"], ts=1_700_000_020)       # now a board repo as well: one entry, still marked
        termrepos.set_status(made["path"], state="failed", reason="r" * 5000, old_path=made["path"],
                             path=made["path"] + "-x", name="x", pid=1)
        rows = self.listing()
        self.assertEqual(sorted(r["key"] for r in rows), sorted([self.key, made["key"]]))
        mine = next(r for r in rows if r["key"] == made["key"])
        self.assertIn("created_ts", mine)
        self.assertEqual(dict(mine["rename"], ts=0), {"state": "failed", "reason": "r" * 1000, "ts": 0})
        self.assertIsInstance(mine["rename"]["ts"], int)

    def test_repos_created_ts_survives_a_rename_and_says_where_from(self):
        made = self.new_repo()
        ts = self.listing()[1]["created_ts"]
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude-config")}):
            termrepos.rename(made["path"], "shiny", detach=False)
        dest = os.path.join(os.path.dirname(made["path"]), "shiny")
        mine = next(r for r in self.listing() if r["key"] == key_of(dest))
        self.assertEqual((mine["name"], mine["created_ts"]), ("shiny", ts))
        self.assertNotIn("rename", mine)                         # a successful rename is no note
        self.assertEqual(mine["renamed_from"], made["path"])     # only where from: the tab follows an open repo

    def test_repos_created_ts_not_on_an_unregistered_repo_which_still_shows_its_rename(self):
        real = os.path.realpath(self.repo)
        termrepos.set_status(real, state="failed", reason="x", old_path=real, pid=1)
        [board] = self.listing()
        self.assertEqual(set(board), BASIC | {"rename"})
        self.assertEqual(dict(board["rename"], ts=0), {"state": "failed", "reason": "x", "ts": 0})

    def test_repos_created_ts_listing_survives_a_broken_rename_status(self):
        with mock.patch.object(termrepos, "rename_status", side_effect=TypeError("bad record")):
            self.assertEqual([set(r) for r in self.listing()], [BASIC])

    def test_repos_created_ts_listing_survives_a_non_numeric_status_ts(self):
        made = self.new_repo()
        for bad in ("yesterday", None, [], {}, 10 ** 400, float("nan"), float("inf")):
            with self.subTest(ts=str(bad)[:20]):
                doc = {made["path"]: {"state": "renamed", "old_path": "/old", "ts": bad}}
                termrepos.status_path().write_text(json.dumps(doc), encoding="utf-8")
                self.assertIsNone(termrepos.rename_status(made["path"]))        # like a record with no ts: expired
                [row] = termrepos.extra_repos()
                self.assertEqual((row["path"], "rename" in row), (made["path"], False))
                self.assertEqual(set(self.listing()[1]), BASIC | {"created_ts"})


@unittest.skipUnless(NODE, "node not found")
class TestPageReload(ListingBase):
    def test_new_repo_first_reload_server_answer_to_page(self):
        made = self.new_repo()
        termrepos.set_status(made["path"], state="failed", reason="nope", old_path=made["path"])
        served = self.listing()                                # what a reloaded page gets: no memory of "+ New"
        self.assertEqual([r["key"] for r in served], [self.key, made["key"]])   # the server's order: board first
        out = run_node("""
          const t = await H.boot({hash: "#/terminal", repos: %s});
          return t.page().byClass("trepo").map((a) => [txt(a.byClass("tn")[0]), a.byClass("trst").map(txt)]);
        """ % json.dumps(served))
        self.assertEqual(out, [["new-repository", ["rename failed"]], ["repo", []]])


if __name__ == "__main__":
    unittest.main()
