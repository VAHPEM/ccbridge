# -*- coding: utf-8 -*-
"""A live repo list without a new timer (P2): the existing 15 s panes poll carries `repos_version` (termpoll: two
`stat`s of the registry files); the page re-reads /api/term/repos only when it changed, once when the page / window
is back (visibilitychange, focus), never while hidden; an open repo that was renamed is followed to its new entry
(`renamed_from`). The real server + termrepos with a temporary HOME, and term.js in the node harness."""
import json
import os
import unittest
from unittest import mock

from term_helpers import key_of
from test_term_repos_listing import ListingBase
from test_web_board import NODE, code_only, read, term_src
from test_web_terminal import run_node

from ccbridge import termpoll, termrepos


class TestServerVersion(ListingBase):
    def panes(self, key):
        st, _, body = self.req("/api/term/panes?repo=" + key, headers=self.auth())
        return st, json.loads(body)

    def version(self, key):
        st, doc = self.panes(key)
        self.assertEqual(st, 200, doc)
        return doc["repos_version"]

    def test_term_repos_live_version_changes_with_the_registry_only(self):
        v0 = self.version(self.key)
        self.assertEqual(self.version(self.key), v0)                    # nothing changed: same version
        made = self.new_repo()
        v1 = self.version(self.key)
        self.assertNotEqual(v1, v0)                                     # a new repo
        self.assertEqual(self.version(made["key"]), v1)                 # one fingerprint for every repo's poll
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude-config")}):
            termrepos.rename(made["path"], "shiny", detach=False)
        v2 = self.version(self.key)
        self.assertNotEqual(v2, v1)                                     # a rename
        st, doc = self.panes(made["key"])                               # the key is the repository's and stays, with the new version
        self.assertEqual((st, doc.get("repos_version")), (200, v2))
        dest = os.path.join(os.path.dirname(made["path"]), "shiny")
        row = next(r for r in self.listing() if r["key"] == key_of(dest))
        self.assertEqual(row["key"], made["key"])
        self.assertEqual(row["renamed_from"], made["path"])             # what the page follows

    def test_term_repos_live_version_needs_the_login(self):
        st, _, body = self.req("/api/term/panes?repo=" + self.key)      # no cookie / token: nothing leaks
        self.assertEqual(st, 401)
        self.assertNotIn(b"repos_version", body)

    def test_term_repos_live_version_without_files_and_cheap(self):
        for p in (termrepos.registry_path(), termrepos.status_path()):
            if p.exists():
                p.unlink()
        v = termpoll.repos_version()
        self.assertRegex(v, r"^[0-9a-f]{16}$")
        self.assertEqual(termpoll.repos_version(), v)
        src = read_py("termpoll.py")
        src = src.split('"""', 2)[2]                                 # the code, not the docstring
        for bad in ("listdir", "scandir", "walk(", "subprocess", "json.load", "open("):   # stats only
            self.assertNotIn(bad, src)


def read_py(name):
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ccbridge", name),
              encoding="utf-8") as f:
        return f.read()


@unittest.skipUnless(NODE, "node not found")
class TestPageLive(unittest.TestCase):
    PRE = """
      const reposGets = (t) => t.ts.log.filter((x) => x.method === "GET" && x.path === "/api/term/repos").length;
      const panesGets = (t) => t.ts.log.filter((x) => x.path.startsWith("/api/term/panes")).length;
      const names = (t) => t.page().byClass("trepo").map((a) => txt(a.byClass("tn")[0]));
      const POLL = 15000;
      const polls = (t) => t.timers.delays().filter((d) => d === POLL).length;
      const BOARD = 2500;                                            // board.js's own runs.json poll (not the tab's)
      const others = (t) => t.timers.delays().filter((d) => d !== POLL && d !== 60 && d !== BOARD);   // 60: FIT_MS fits
    """

    def node(self, body):
        return run_node(self.PRE + body)

    def test_term_repos_live_refetch_only_when_the_version_changes(self):
        out = self.node("""
          const t = await H.boot({hash: "#/terminal/ccbridge"});
          await t.openAll();
          const start = reposGets(t);
          for (let i = 0; i < 4; i++) await t.timers.fire();          // four polls, nothing changed
          const same = [reposGets(t) - start, polls(t), others(t)];
          t.ts.repos = t.ts.repos.concat([{key: "made", name: "new-repository-3", path: "/Users/ve/new-repository-3", created_ts: 9}]);
          t.ts.reposVersion = "v2";
          await t.timers.fire();                                       // the next poll sees the new version
          const after = [reposGets(t) - start, names(t)];
          await t.timers.fire();
          return {same, after, again: reposGets(t) - start};
        """)
        self.assertEqual(out["same"], [0, 1, []])          # no list request, ONE poll timer, no other timer
        self.assertEqual(out["after"], [1, ["new-repository-3", "ccbridge", "mast", "labhand"]])
        self.assertEqual(out["again"], 1)

    def test_term_repos_live_version_change_during_a_list_read_is_not_lost(self):
        out = self.node("""
          const t = await H.boot({hash: "#/terminal/ccbridge"});
          await t.openAll();
          t.ts.holdRepos = true;
          t.doc.dispatch("visibilitychange");                          // a list read starts: its answer is the old list
          await t.settle();
          t.ts.repos = t.ts.repos.concat([{key: "made", name: "made", path: "/Users/ve/made", created_ts: 9}]);
          t.ts.reposVersion = "v2";
          await t.timers.fire();                                       // the poll sees v2 while that read is under way
          t.ts.release();
          await t.settle();
          const mid = names(t).includes("made");
          await t.timers.fire();
          return {mid, after: names(t).includes("made")};
        """)
        self.assertEqual(out, {"mid": False, "after": True})

    def test_term_repos_live_no_new_timer_and_only_markers_without_an_open_repo(self):
        out = self.node("""
          const t = await H.boot({hash: "#/terminal"});
          const n = t.ts.log.length;
          const pending = t.timers.delays().filter((d) => d !== BOARD);
          for (let i = 0; i < 3; i++) await t.timers.fire();
          return {pending, requests: t.ts.log.slice(n).map((x) => x.path)};
        """)
        self.assertEqual(out["pending"], [15000])             # the one poll timer: the list's markers, no list read
        self.assertEqual(out["requests"], ["/api/term/panes?markers=1"] * 3)
        js = code_only(term_src())
        self.assertNotIn("setInterval", js)
        self.assertEqual(js.count("POLL_MS);"), 1)        # the one existing poll timer, no second periodic request

    def test_term_repos_live_hidden_runs_nothing_visible_refetches_once(self):
        out = self.node("""
          const t = await H.boot({hash: "#/terminal/ccbridge"});
          await t.openAll();
          const start = t.ts.log.length;
          t.doc.hidden = true; t.doc.dispatch("visibilitychange");
          const hiddenTimers = polls(t);
          for (let i = 0; i < 3; i++) await t.timers.fire();
          const whileHidden = t.ts.log.slice(start).map((x) => x.path);
          t.doc.hidden = false; t.doc.dispatch("visibilitychange");
          await H.settle();
          const back = [reposGets(t), polls(t)];
          const before = reposGets(t);
          t.win.fire("focus"); await H.settle();
          return {hiddenTimers, whileHidden, back, focus: reposGets(t) - before};
        """)
        self.assertEqual(out["hiddenTimers"], 0)
        self.assertEqual(out["whileHidden"], [])
        self.assertEqual(out["back"][1], 1)
        self.assertEqual(out["focus"], 1)

    def test_term_repos_live_follows_a_renamed_open_repo(self):
        for gone in (False, True):
            with self.subTest(old_key_answers_404=gone):
                out = self.node("""
                  const repos = [{key: "nr", name: "new-repository", path: "/Users/ve/new-repository", created_ts: 5},
                                 {key: "mast", name: "mast", path: "/Users/ve/work/mast"}];
                  const t = await H.boot({hash: "#/terminal/nr", repos});
                  await t.openAll();
                  t.ts.repos = [{key: "shiny", name: "shiny", path: "/Users/ve/shiny", created_ts: 5,
                                 renamed_from: "/Users/ve/new-repository"}, repos[1]];
                  t.ts.panes.shiny = [0, 1].map(() => ({state: "running", exit_code: null}));
                  if (%s) delete t.ts.panes.nr; else t.ts.reposVersion = "v2";
                  await t.timers.fire();
                  await t.openAll();
                  return {hash: t.win.location.hash, title: txt(t.page().byClass("ttitle")[0].findAll((e) => e.tagName === "H1")[0]),
                          names: names(t), notes: t.page().byClass("trst").map(txt),
                          unknown: t.page().findAll((e) => (e.textContent || "").startsWith("Unknown repository")).length};
                """ % ("true" if gone else "false"))
                self.assertEqual(out["hash"], "#/terminal/shiny")
                self.assertEqual(out["title"], "shiny")
                self.assertEqual(out["names"], ["shiny", "mast"])
                self.assertEqual(out["notes"], [])                     # no "renamed from" note
                self.assertEqual(out["unknown"], 0)

    def test_term_repos_live_a_new_failure_shows_after_opening(self):
        out = self.node("""
          const repos = [{key: "bad1", name: "foo", path: "/t/foo", rename: {state: "failed", reason: "one", ts: 5}},
                         {key: "b", name: "b", path: "/t/b"}];
          const t = await H.boot({hash: "#/terminal/bad1", repos});
          const line = () => t.page().byClass("trepo")[0].byClass("trst").map(txt);
          const opened = line();
          t.ts.repos = [Object.assign({}, repos[0], {rename: {state: "failed", reason: "two", ts: 8}}), repos[1]];
          t.win.fire("focus"); await H.settle();
          return {opened, again: line()};
        """)
        self.assertEqual(out["opened"], [])
        self.assertEqual(out["again"], ["rename failed"])


if __name__ == "__main__":
    unittest.main()
