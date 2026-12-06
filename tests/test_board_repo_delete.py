# -*- coding: utf-8 -*-
"""The Repositories tab (home page) deletes a repo too: a trash can on a listable row (the shared dialog, preview through
/api/term/repos/delete with `term_key`), "Remove from list…" on a row whose folder is gone or is the home folder
(/api/term/repos/forget), the history line in both tabs. Node against the harness's fake server (the backend's contract:
`listable`, `unlisted`, `term_key`, `history`)."""
import unittest

from test_web_board import NODE, app

SETUP = """
  const KEY = "0123456789ab";
  const mark = (runs) => {
    const r = runs.repos;
    r[0].listable = true; r[0].term_key = KEY;
    r[1].listable = false; r[1].unlisted = "missing";
    r[2].listable = false; r[2].unlisted = "home";
  };
  const boot = async (extra) => {
    extra = extra || {};
    const calls = [];
    const t = await H.boot({setup: (srv, runs) => {
      mark(runs);
      srv.handlers["/api/term/token"] = async () => extra.noLogin ? {status: 401, body: {error: "locked"}} : {status: 200, body: {token: "tok1"}};
      srv.handlers["/api/term/repos/delete"] = async (o) => {
        const b = JSON.parse(o.body); calls.push(["delete", b, o.headers["X-CCB-Token"]]);
        if (b.confirm === undefined) return {status: 200, body: {name: "ccbridge", path: "/Users/ve/ccbridge", dirty: !!extra.dirty,
          refusal: extra.refusal || null, history: extra.history || {tasks: 3, open: 0}}};
        return {status: 200, body: {trashed_to: "/t", history_trashed_to: "/h", history_error: null}};
      };
      srv.handlers["/api/term/repos/forget"] = async (o) => {
        const b = JSON.parse(o.body); calls.push(["forget", b, o.headers["X-CCB-Token"]]);
        if (b.confirm === undefined) return {status: 200, body: {name: "mast", path: b.path, unlisted: "missing",
          history: {tasks: 2, open: 0}, refusal: extra.refusal || null}};
        return {status: 200, body: {name: "mast", path: b.path, trashed_to: "/t", moved: 2}};
      };
    }});
    return {t, calls};
  };
  const row = (t, name) => t.doc.body.byClass("repo").find((r) => r.findAll((e) => e.tagName === "A").some((a) => a.textContent === name));
  const dlg = (t) => t.doc.body.byClass("rdlg")[0] || null;
  const ps = (t) => dlg(t).findAll((e) => e.tagName === "P").map((p) => p.textContent);
  const btn = (t, text) => dlg(t).findAll((e) => e.tagName === "BUTTON").find((b) => b.textContent === text);
"""


@unittest.skipIf(NODE is None, "node not installed")
class TestBoardRepoDelete(unittest.TestCase):
    def test_repo_delete_trash_button_opens_shared_dialog_with_term_key(self):
        out = app(SETUP + """
          const {t, calls} = await boot({dirty: true});
          const r = row(t, "ccbridge");
          const b = r.byClass("rdel")[0];
          const hash0 = t.win.location.hash;
          b.click(); await t.settle();
          const shown = ps(t);
          const focus = t.doc.activeElement.textContent;
          const early = calls.filter((c) => c[1].confirm !== undefined).length;
          btn(t, "Move to Trash").click(); await t.settle();
          return {label: b.getAttribute("aria-label"), shown, focus, early, calls, hash0, hash: t.win.location.hash,
                  open: !!dlg(t)};
        """)
        self.assertEqual(out["label"], "Delete ccbridge…")
        self.assertEqual(out["shown"][0], "Delete “ccbridge”?")
        self.assertIn("/Users/ve/ccbridge goes to the Trash", out["shown"][1])
        self.assertIn("uncommitted changes", out["shown"][2])
        self.assertEqual(out["focus"], "Cancel")
        self.assertEqual(out["early"], 0)
        self.assertEqual(out["calls"][0], ["delete", {"repo": "0123456789ab"}, "tok1"])
        self.assertEqual(out["calls"][1], ["delete", {"repo": "0123456789ab", "confirm": "ccbridge"}, "tok1"])
        self.assertFalse(out["open"])
        self.assertEqual(out["hash0"], out["hash"])             # no navigation, the Terminal tab is not opened

    def test_repo_delete_refusal_and_no_login(self):
        out = app(SETUP + """
          const a = await boot({refusal: "a task is open in this repo"});
          row(a.t, "ccbridge").byClass("rdel")[0].click(); await a.t.settle();
          const refused = {ps: ps(a.t), ok: !!btn(a.t, "Move to Trash"), close: !!btn(a.t, "Close")};
          const b = await boot({noLogin: true});
          row(b.t, "ccbridge").byClass("rdel")[0].click(); await b.t.settle();
          return {refused, locked: ps(b.t), calls: b.calls.length, ok: !!btn(b.t, "Move to Trash")};
        """)
        self.assertIn("It cannot be deleted: a task is open in this repo", out["refused"]["ps"])
        self.assertFalse(out["refused"]["ok"])
        self.assertTrue(out["refused"]["close"])
        self.assertTrue(any("ccbridge term open" in s for s in out["locked"]))
        self.assertEqual(out["calls"], 0)
        self.assertFalse(out["ok"])

    def test_repo_delete_row_leaves_without_reload(self):
        out = app(SETUP + """
          const {t, calls} = await boot();
          const before = t.doc.body.byClass("repo").length;
          row(t, "ccbridge").byClass("rdel")[0].click(); await t.settle();
          t.routes["/api/runs.json"].body.repos.shift();
          btn(t, "Move to Trash").click(); await t.settle(); await t.timers.fire(); await t.settle();
          return {before, after: t.doc.body.byClass("repo").length, gone: !row(t, "ccbridge")};
        """)
        self.assertEqual(out["after"], out["before"] - 1)
        self.assertTrue(out["gone"])

    def test_repo_delete_history_line_on_the_repositories_tab(self):
        out = app(SETUP + """
          const a = await boot();
          row(a.t, "ccbridge").byClass("rdel")[0].click(); await a.t.settle();
          const with3 = ps(a.t);
          const b = await boot({history: {tasks: 0, open: 0}});
          row(b.t, "ccbridge").byClass("rdel")[0].click(); await b.t.settle();
          return {with3, none: ps(b.t)};
        """)
        self.assertIn("Its 3 runs' history goes to the Trash too.", out["with3"])
        self.assertFalse(any("history" in s for s in out["none"]))

    def test_forget_unlisted_rows_mark_and_remove_from_list(self):
        out = app(SETUP + """
          const {t, calls} = await boot();
          const m = row(t, "mast"), l = row(t, "labhand"), c = row(t, "ccbridge");
          const marks = [m.byClass("rmark")[0].textContent, l.byClass("rmark")[0].textContent];
          const hasTrash = [m.byClass("rdel").length, l.byClass("rdel").length];
          const noForget = c.byClass("rrm").length;
          const b = m.byClass("rrm")[0];
          b.click(); await t.settle();
          const shown = ps(t);
          const label = b.textContent;
          t.routes["/api/runs.json"].body.repos.splice(1, 1);
          btn(t, "Remove from list").click(); await t.settle(); await t.timers.fire(); await t.settle();
          return {marks, hasTrash, noForget, shown, label, calls, gone: !row(t, "mast"), open: !!dlg(t)};
        """)
        self.assertEqual(out["marks"], ["folder missing", "home folder, not a repo"])
        self.assertEqual(out["hasTrash"], [0, 0])
        self.assertEqual(out["noForget"], 0)
        self.assertEqual(out["label"], "Remove from list…")
        self.assertEqual(out["shown"][0], "Remove “mast” from the list?")
        self.assertTrue(any("2 runs' history moves to the Trash" in s for s in out["shown"]))
        self.assertEqual(out["calls"][0][1], {"path": "/Users/ve/mast"})
        self.assertEqual(out["calls"][1], ["forget", {"path": "/Users/ve/mast", "confirm": "mast"}, "tok1"])
        self.assertTrue(out["gone"])
        self.assertFalse(out["open"])

    def test_forget_refusal_shown_nothing_removed(self):
        out = app(SETUP + """
          const {t, calls} = await boot({refusal: "an open task uses this repo"});
          row(t, "mast").byClass("rrm")[0].click(); await t.settle();
          return {ps: ps(t), ok: !!btn(t, "Remove from list"), calls: calls.length};
        """)
        self.assertIn("It cannot be removed: an open task uses this repo", out["ps"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["calls"], 1)                       # the preview only

    def test_repo_delete_older_server_rows_have_no_control(self):
        out = app("""
          const t = await H.boot();
          return {n: t.doc.body.byClass("rdel").length + t.doc.body.byClass("rrm").length};
        """)
        self.assertEqual(out["n"], 0)

    def test_repo_delete_escape_closes_and_tab_stays_inside(self):
        out = app(SETUP + """
          const {t} = await boot();
          row(t, "ccbridge").byClass("rdel")[0].click(); await t.settle();
          const tab = {key: "Tab", target: t.doc.activeElement, preventDefault() { this.p = true; }};
          t.doc.dispatch("keydown", tab);
          const trapped = !!tab.p || t.doc.body.byClass("rdlg")[0].findAll((e) => e === t.doc.activeElement).length === 1;
          t.doc.dispatch("keydown", {key: "Escape", target: t.doc.activeElement}); await t.settle();
          return {trapped, after: t.doc.body.byClass("rdlg").length};
        """)
        self.assertEqual(out["after"], 0)
        self.assertTrue(out["trapped"])

    def test_repo_delete_closes_when_the_route_changes(self):
        out = app(SETUP + """
          const {t} = await boot();
          row(t, "ccbridge").byClass("rdel")[0].click(); await t.settle();
          const before = t.doc.body.byClass("rdlg").length;
          await t.go("#/r/mast");
          return {before, after: t.doc.body.byClass("rdlg").length};
        """)
        self.assertEqual((out["before"], out["after"]), (1, 0))

    def test_repo_delete_terminal_dialog_has_no_fixed_rdlg_class(self):
        from test_web_terminal import run_node
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", del: {dirty: false}});
          t.page().byClass("trepow").find((w) => w.byClass("tn")[0].textContent === "mast").byClass("tdel")[0].click();
          await t.settle();
          return t.page().byClass("tdeldlg")[0].hasClass("rdlg");
        """)
        self.assertFalse(out)


@unittest.skipIf(NODE is None, "node not installed")
class TestTermHistoryLine(unittest.TestCase):
    def test_history_line_in_the_terminal_tab_dialog(self):
        from test_web_terminal import run_node
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", del: {dirty: false, history: {tasks: 4, open: 0}}});
          t.page().byClass("trepow").find((w) => w.byClass("tn")[0].textContent === "mast").byClass("tdel")[0].click();
          await t.settle();
          return t.page().byClass("tdeldlg")[0].findAll((e) => e.tagName === "P").map((p) => p.textContent);
        """)
        self.assertIn("Its 4 runs' history goes to the Trash too.", out)


if __name__ == "__main__":
    unittest.main()
