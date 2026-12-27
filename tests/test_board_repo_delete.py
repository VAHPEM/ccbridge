# -*- coding: utf-8 -*-
"""The Plans page's repository rows delete a repo too: "Delete <repo>…" in a listable row's facts (the shared dialog,
preview through /api/term/repos/delete with `term_key`), "Remove from list…" on a row whose folder is gone or is the home
folder (/api/term/repos/forget), the history line in both tabs. Node against the fake server (the backend's contract:
`listable`, `unlisted`, `term_key`, `history`)."""
import json
import os
import unittest

from test_web_board import NODE, WEB
from test_web_finder import run_js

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
    const runs = D.H.fixture("runs.json");
    if (!extra.older) mark(runs);
    const R = {"/api/runs.json": {status: 200, body: runs}};
    const t = await D.page("#/plans", R, {repoDialog: require(%s)});
    t.routes = R;
    t.srv.handlers["/api/term/repos/delete"] = async (o) => {
      const b = JSON.parse(o.body); calls.push(["delete", b]); if (extra.noLogin) return {status: 401, body: {error: "locked"}};
      if (b.confirm === undefined) return {status: 200, body: {name: "ccbridge", path: "/Users/ve/ccbridge", dirty: !!extra.dirty,
        refusal: extra.refusal || null, history: extra.history || {tasks: 3, open: 0}}};
      return {status: 200, body: {trashed_to: "/t", history_trashed_to: "/h", history_error: null}};
    };
    t.srv.handlers["/api/term/repos/forget"] = async (o) => {
      const b = JSON.parse(o.body); calls.push(["forget", b]);
      if (b.confirm === undefined) return {status: 200, body: {name: "mast", path: b.path, unlisted: "missing",
        history: {tasks: 2, open: 0}, refusal: extra.refusal || null}};
      return {status: 200, body: {name: "mast", path: b.path, trashed_to: "/t", moved: 2}};
    };
    return {t, calls};
  };
  const rows = (t) => t.all((e) => e.hasClass("pl-rrow"));
  const row = (t, name) => rows(t).find((r) => r.findAll((e) => e.tagName === "A").some((a) => a.textContent === name));
  /** The button of the repository whose facts are open: its key is rx:<mode>:<name>:<term_key>:<folder>, one only. */
  const action = (t, name) => {
    const own = new RegExp("^rx:(.*:)?" + name + "(:|$)");
    const l = t.all((e) => own.test(e.getAttribute("data-k") || ""));
    if (l.length > 1) throw new Error(l.length + " buttons of " + name);
    return l[0];
  };
  /** Open the row's facts; its "Delete …" / "Remove from list…" button (undefined: it has none). */
  const control = async (t, name) => {
    await t.press(row(t, name).byClass("pl-fold")[0]);
    return action(t, name);
  };
  const openDlg = async (t, name) => { await t.press(await control(t, name)); };
  const dlg = (t) => t.doc.body.byClass("rdlg")[0] || null;
  const ps = (t) => dlg(t).findAll((e) => e.tagName === "P").map((p) => p.textContent);
  const btn = (t, text) => dlg(t).findAll((e) => e.tagName === "BUTTON").find((b) => b.textContent === text);
""" % json.dumps(os.path.join(WEB, "board_repo_dialog.js"))


@unittest.skipIf(NODE is None, "node not installed")
class TestBoardRepoDelete(unittest.TestCase):
    def test_repo_delete_trash_button_opens_shared_dialog_with_term_key(self):
        out = run_js(SETUP + """
          const {t, calls} = await boot({dirty: true});
          const b = await control(t, "ccbridge");
          const hash0 = t.win.location.hash;
          await t.press(b);
          const shown = ps(t);
          const focus = t.doc.activeElement.textContent;
          const early = calls.filter((c) => c[1].confirm !== undefined).length;
          await t.press(btn(t, "Move to Trash"));
          return {label: b.textContent, shown, focus, early, calls, hash0, hash: t.win.location.hash, open: !!dlg(t)};
        """)
        self.assertEqual(out["label"], "Delete ccbridge…")
        self.assertEqual(out["shown"][0], "Delete “ccbridge”?")
        self.assertIn("/Users/ve/ccbridge goes to the Trash", out["shown"][1])
        self.assertIn("uncommitted changes", out["shown"][2])
        self.assertEqual(out["focus"], "Cancel")
        self.assertEqual(out["early"], 0)
        self.assertEqual(out["calls"][0], ["delete", {"repo": "0123456789ab"}])
        self.assertEqual(out["calls"][1], ["delete", {"repo": "0123456789ab", "confirm": "ccbridge"}])
        self.assertFalse(out["open"])
        self.assertEqual(out["hash0"], out["hash"])             # no navigation, the Terminal tab is not opened

    def test_repo_delete_two_folders_of_one_name(self):
        """Each folder's button asks about its own folder, also after the two changed places in the list."""
        out = run_js(SETUP + """
          const {t, calls} = await boot(), body = t.routes["/api/runs.json"].body, one = body.repos[0];
          const other = Object.assign({}, one, {repo: "/Users/ve/other/ccbridge", term_key: "ba9876543210", runs: 0});
          const list = async (...first) => {
            t.routes["/api/runs.json"] = {status: 200, body: Object.assign({}, body, {repos: first.concat(body.repos.slice(1))})};
            await t.timers.fire(); await t.settle();
          };
          await list(one, other);
          for (const i of [0, 1]) await t.press(rows(t).filter((x) => /^ccbridge/.test(x.textContent))[i].byClass("pl-fold")[0]);
          const keys = () => t.all((e) => /^rx:/.test(e.getAttribute("data-k") || "")).map((e) => e.getAttribute("data-k"));
          const ask = async () => {
            const out = [];
            for (const k of keys()) { calls.length = 0; await t.press(t.byKey(k)); out.push(calls.map((c) => c[1])); await t.press(btn(t, "Cancel")); }
            return out;
          };
          const first = keys(), before = await ask();
          await list(other, one);
          return {first, second: keys(), before, after: await ask()};
        """)
        a, b = [{"repo": "0123456789ab"}], [{"repo": "ba9876543210"}]
        self.assertEqual(len(set(out["first"])), 2, out["first"])
        self.assertEqual(out["second"], out["first"][::-1])
        self.assertEqual((out["before"], out["after"]), ([a, b], [b, a]))

    def test_repo_delete_refusal_and_no_login(self):
        out = run_js(SETUP + """
          const a = await boot({refusal: "a task is open in this repo"});
          await openDlg(a.t, "ccbridge");
          const refused = {ps: ps(a.t), ok: !!btn(a.t, "Move to Trash"), close: !!btn(a.t, "Close")};
          const b = await boot({noLogin: true});
          await openDlg(b.t, "ccbridge");
          return {refused, locked: ps(b.t), calls: b.calls.length, ok: !!btn(b.t, "Move to Trash")};
        """)
        self.assertIn("It cannot be deleted: a task is open in this repo", out["refused"]["ps"])
        self.assertFalse(out["refused"]["ok"])
        self.assertTrue(out["refused"]["close"])
        self.assertTrue(any("Press F5 to log in again" in s for s in out["locked"]))
        self.assertEqual(out["calls"], 1)                       # the preview, refused: nothing more was sent
        self.assertFalse(out["ok"])

    def test_repo_delete_row_leaves_without_reload(self):
        out = run_js(SETUP + """
          const {t} = await boot();
          const before = rows(t).length;
          await openDlg(t, "ccbridge");
          t.routes["/api/runs.json"].body.repos.shift();
          await t.press(btn(t, "Move to Trash")); await t.timers.fire(); await t.settle();
          return {before, after: rows(t).length, gone: !row(t, "ccbridge")};
        """)
        self.assertEqual(out["after"], out["before"] - 1)
        self.assertTrue(out["gone"])

    def test_repo_delete_history_line_on_the_plans_page(self):
        out = run_js(SETUP + """
          const a = await boot();
          await openDlg(a.t, "ccbridge");
          const with3 = ps(a.t);
          const b = await boot({history: {tasks: 0, open: 0}});
          await openDlg(b.t, "ccbridge");
          return {with3, none: ps(b.t)};
        """)
        self.assertIn("Its 3 runs' history goes to the Trash too.", out["with3"])
        self.assertFalse(any("history" in s for s in out["none"]))

    def test_forget_unlisted_rows_mark_and_remove_from_list(self):
        out = run_js(SETUP + """
          const {t, calls} = await boot();
          const marks = ["mast", "labhand"].map((n) => row(t, n).byClass("pl-chip").map((c) => c.textContent).filter((s) => /folder/.test(s)));
          const labels = [];
          for (const n of ["ccbridge", "labhand", "mast"]) labels.push((await control(t, n)).textContent);
          await t.press(action(t, "mast"));
          const shown = ps(t);
          t.routes["/api/runs.json"].body.repos.splice(1, 1);
          await t.press(btn(t, "Remove from list")); await t.timers.fire(); await t.settle();
          return {marks, labels, shown, calls, gone: !row(t, "mast"), open: !!dlg(t)};
        """)
        self.assertEqual(out["marks"], [["folder missing"], ["home folder, not a repository"]])
        self.assertEqual(out["labels"], ["Delete ccbridge…", "Remove from list…", "Remove from list…"])
        self.assertEqual(out["shown"][0], "Remove “mast” from the list?")
        self.assertTrue(any("2 runs' history moves to the Trash" in s for s in out["shown"]))
        self.assertEqual(out["calls"][0][1], {"path": "/Users/ve/mast"})
        self.assertEqual(out["calls"][1], ["forget", {"path": "/Users/ve/mast", "confirm": "mast"}])
        self.assertTrue(out["gone"])
        self.assertFalse(out["open"])

    def test_forget_refusal_shown_nothing_removed(self):
        out = run_js(SETUP + """
          const {t, calls} = await boot({refusal: "an open task uses this repo"});
          await openDlg(t, "mast");
          return {ps: ps(t), ok: !!btn(t, "Remove from list"), calls: calls.length};
        """)
        self.assertIn("It cannot be removed: an open task uses this repo", out["ps"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["calls"], 1)                       # the preview only

    def test_repo_delete_older_server_rows_have_no_control(self):
        out = run_js(SETUP + """
          const {t} = await boot({older: true});
          const found = [];
          for (const n of ["ccbridge", "mast", "labhand"]) found.push(!!(await control(t, n)));
          return {found, facts: t.all((e) => e.hasClass("pl-in")).length};
        """)
        self.assertEqual(out, {"found": [False] * 3, "facts": 3})

    def test_repo_delete_escape_closes_and_tab_stays_inside(self):
        out = run_js(SETUP + """
          const {t} = await boot();
          await openDlg(t, "ccbridge");
          const tab = {key: "Tab", target: t.doc.activeElement, preventDefault() { this.p = true; }};
          t.doc.dispatch("keydown", tab);
          const trapped = !!tab.p || dlg(t).findAll((e) => e === t.doc.activeElement).length === 1;
          t.doc.dispatch("keydown", {key: "Escape", target: t.doc.activeElement}); await t.settle();
          return {trapped, after: t.doc.body.byClass("rdlg").length};
        """)
        self.assertEqual(out["after"], 0)
        self.assertTrue(out["trapped"])

    def test_repo_delete_closes_when_the_page_is_left(self):
        out = run_js(SETUP + """
          const {t} = await boot();
          await openDlg(t, "ccbridge");
          const before = t.doc.body.byClass("rdlg").length;
          t.page.unmount(); await t.settle();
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
