# -*- coding: utf-8 -*-
"""Deleting a repo from the Terminal tab: the sidebar's delete control and its in-page dialog (node, against the
harness's fake server), and POST /api/term/repos/delete on the real board server (cookie / token / Origin rules,
preview with `dirty`, refusal 409, the move to the Trash of the temporary HOME; Finder is never reached:
`termdelete.finder_trash` is patched to refuse)."""
import json
import os
import subprocess
import unittest
from unittest import mock

from term_helpers import ServerBase, key_of  # noqa: F401
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import termdelete, termrepos

PICK = """
  const row = (name) => t.page().byClass("trepow").find((w) => txt(w.byClass("tn")[0]) === name);
  const dlg = () => t.page().byClass("tdeldlg")[0] || null;
  const btns = () => dlg().findAll((e) => e.tagName === "BUTTON");
  const okBtn = () => btns().find((b) => b.textContent === "Move to Trash");
  const type = async (v) => { const i = dlg().byClass("tdelname")[0]; i.value = v; i.dispatch("input"); await t.settle(); };
  const texts = () => dlg().findAll((e) => e.tagName === "P").map(txt);
  const names = () => t.page().byClass("trepo").map((a) => txt(a.byClass("tn")[0]));
"""


@unittest.skipIf(NODE is None, "node not installed")
class TestDeleteDialogPage(unittest.TestCase):
    def test_delete_dialog_typed_name_then_next_repo(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", del: {dirty: true}});
          """ + PICK + """
          const before = names();
          const x = row("mast").byClass("tdel")[0];
          x.click(); await t.settle();
          const shown = texts();
          const disabled0 = okBtn().disabled;
          await type("mas"); const disabled1 = okBtn().disabled;
          okBtn().click(); await t.settle();
          const noPost = t.ts.log.filter((l) => l.path === "/api/term/repos/delete" && l.body.confirm !== undefined).length;
          await type("mast"); const disabled2 = okBtn().disabled;
          okBtn().click(); await t.settle(); await t.settle();
          const posts = t.ts.log.filter((l) => l.path === "/api/term/repos/delete").map((l) => [l.body, l.token]);
          return {before, shown, disabled0, disabled1, disabled2, noPost, posts, after: names(), hash: t.win.location.hash,
                  dlg: !!dlg(), confirms: t.confirms.length, label: x.getAttribute("aria-label")};
        """)
        self.assertEqual(out["before"], ["ccbridge", "mast", "labhand"])
        self.assertEqual(out["shown"][0], "Delete “mast”?")
        self.assertIn("/Users/ve/work/mast goes to the Trash", out["shown"][1])
        self.assertIn("uncommitted changes", out["shown"][2])
        self.assertIn("Type mast to confirm:", out["shown"])
        self.assertTrue(out["disabled0"])
        self.assertTrue(out["disabled1"])
        self.assertEqual(out["noPost"], 0)                    # a wrong name never posts
        self.assertFalse(out["disabled2"])
        self.assertEqual([p[0] for p in out["posts"]], [{"repo": "mast"}, {"repo": "mast", "confirm": "mast"}])
        self.assertTrue(all(p[1] for p in out["posts"]))      # the token header on both
        self.assertEqual(out["after"], ["ccbridge", "labhand"])
        self.assertEqual(out["hash"], "#/terminal/labhand")  # the next repo
        self.assertFalse(out["dlg"])
        self.assertEqual(out["confirms"], 0)                  # never window.confirm
        self.assertEqual(out["label"], "move mast to the Trash")

    def test_delete_dialog_clean_repo_no_warning_cancel(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/ccbridge"});
          """ + PICK + """
          row("labhand").byClass("tdel")[0].click(); await t.settle();
          const shown = texts();
          btns().find((b) => b.textContent === "Cancel").click(); await t.settle();
          return {shown, dlg: !!dlg(), after: names(), hash: t.win.location.hash,
                  deletes: t.ts.log.filter((l) => l.path === "/api/term/repos/delete" && l.body.confirm).length};
        """)
        self.assertFalse(any("uncommitted" in s for s in out["shown"]))
        self.assertFalse(out["dlg"])
        self.assertEqual(out["deletes"], 0)
        self.assertEqual(out["after"], ["ccbridge", "mast", "labhand"])
        self.assertEqual(out["hash"], "#/terminal/ccbridge")

    def test_delete_dialog_last_repo_goes_to_previous(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/labhand"});
          """ + PICK + """
          row("labhand").byClass("tdel")[0].click(); await t.settle();
          await type("labhand"); okBtn().click(); await t.settle(); await t.settle();
          return {after: names(), hash: t.win.location.hash};
        """)
        self.assertEqual(out["after"], ["ccbridge", "mast"])
        self.assertEqual(out["hash"], "#/terminal/mast")

    def test_delete_dialog_refusal_and_failure_shown(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", del: {refusal: "open ccbridge task(s) use it: <b>t1</b>"}});
          """ + PICK + """
          row("mast").byClass("tdel")[0].click(); await t.settle();
          const refused = {texts: texts(), buttons: btns().map(txt), input: dlg().byClass("tdelname").length};
          btns()[0].click(); await t.settle();
          t.ts.del = {fail: "delete refused after stopping the panes: live job(s) use it: j1"};
          row("mast").byClass("tdel")[0].click(); await t.settle();
          await type("mast"); okBtn().click(); await t.settle();
          const err = dlg().byClass("tderr")[0];
          const tags = new Set(dlg().findAll(() => true).map((e) => e.tagName));
          return {refused, err: txt(err), errCls: err.className, after: names(), bold: tags.has("B")};
        """)
        self.assertEqual(out["refused"]["buttons"], ["Close"])
        self.assertEqual(out["refused"]["input"], 0)
        self.assertIn("It cannot be deleted: open ccbridge task(s) use it: <b>t1</b>", out["refused"]["texts"])
        self.assertEqual(out["err"], "Delete failed: delete refused after stopping the panes: live job(s) use it: j1")
        self.assertEqual(out["errCls"], "tderr")
        self.assertEqual(out["after"], ["ccbridge", "mast", "labhand"])
        self.assertFalse(out["bold"])                          # text, never markup

    def test_delete_dialog_keys_escape_enter_tab(self):
        """Review R3 F7: Escape cancels (focus back on the row's x), Enter in the field confirms once the name
        matches, Tab / Shift+Tab stay inside the dialog."""
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          """ + PICK + """
          const key = (e, k, more) => e.dispatch("keydown", Object.assign({key: k}, more || {}));
          const x = row("mast").byClass("tdel")[0];
          x.click(); await t.settle();
          const inp = () => dlg().byClass("tdelname")[0];
          key(inp(), "Escape"); await t.settle();
          const afterEsc = {open: !!dlg(), focusX: t.doc.activeElement === x};
          x.click(); await t.settle();
          await type("mas");
          key(inp(), "Enter"); await t.settle();
          const wrongEnter = {open: !!dlg(), posts: t.ts.log.filter((l) => l.path === "/api/term/repos/delete" && l.body.confirm).length};
          const tab1 = key(inp(), "Tab");                       // input -> Cancel: the browser's own move
          btns().find((b) => b.textContent === "Cancel").focus();
          const onCancel = txt(t.doc.activeElement);
          const tab2 = key(t.doc.activeElement, "Tab");         // last -> wraps to the input
          const wrapped = t.doc.activeElement === inp();
          key(inp(), "Tab", {shiftKey: true});                  // first -> wraps to the last
          const back = txt(t.doc.activeElement);
          await type("mast");
          key(inp(), "Enter"); await t.settle(); await t.settle();
          return {afterEsc, wrongEnter, onCancel, wrapped, back, tab2: !!tab2.defaultPrevented, tab1: !!tab1.defaultPrevented,
                  posts: t.ts.log.filter((l) => l.path === "/api/term/repos/delete" && l.body.confirm).map((l) => l.body),
                  after: names(), open: !!dlg()};
        """)
        self.assertEqual(out["afterEsc"], {"open": False, "focusX": True})
        self.assertEqual(out["wrongEnter"], {"open": True, "posts": 0})
        self.assertEqual(out["onCancel"], "Cancel")
        self.assertFalse(out["tab1"])                         # not at an end: the browser moves the focus
        self.assertTrue(out["wrapped"])
        self.assertTrue(out["tab2"])
        self.assertEqual(out["back"], "Cancel")
        self.assertEqual(out["posts"], [{"repo": "mast", "confirm": "mast"}])
        self.assertEqual(out["after"], ["ccbridge", "labhand"])
        self.assertFalse(out["open"])

    def test_delete_dialog_shared_ask_escape_cancels(self):
        """Review R3 F7: the shared in-page confirm (closing a pane) answers "no" on Escape and traps Tab."""
        out = run_node("""
          const p = (s) => ({state: s, exit_code: null});
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), p("running")]}});
          await t.settle();
          const card = t.split().find((c) => c.k === "pane2");
          card.close.click(); await t.settle();
          const open1 = !!t.dialog();
          const b = t.dialog().findAll((e) => e.tagName === "BUTTON");
          b[1].focus();
          t.doc.activeElement.dispatch("keydown", {key: "Tab"});
          const wrapped = t.doc.activeElement === b[0];
          t.doc.activeElement.dispatch("keydown", {key: "Escape"}); await t.settle();
          return {open1, wrapped, open2: !!t.dialog(), cards: t.split().map((c) => c.k),
                  closes: t.ts.log.filter((l) => l.path === "/api/term/close").length};
        """)
        self.assertTrue(out["open1"])
        self.assertTrue(out["wrapped"])
        self.assertFalse(out["open2"])
        self.assertIn("pane2", out["cards"])
        self.assertEqual(out["closes"], 0)

    def test_delete_dialog_escapes_names(self):
        out = run_node("""
          const evil = '<img src=x onerror="alert(1)">';
          const t = await H.boot({hash: "#/terminal", repos: [{key: "e1", name: evil, path: "/tmp/" + evil}]});
          """ + PICK + """
          t.page().byClass("tdel")[0].click(); await t.settle();
          const tags = new Set(t.page().findAll(() => true).map((e) => e.tagName));
          return {title: texts()[0], ph: dlg().byClass("tdelname")[0].placeholder, img: tags.has("IMG")};
        """)
        self.assertEqual(out["title"], 'Delete “<img src=x onerror="alert(1)">”?')
        self.assertEqual(out["ph"], '<img src=x onerror="alert(1)">')
        self.assertFalse(out["img"])


class TestDeleteDialogEndpoint(ServerBase):
    def setUp(self):
        super().setUp()
        self.user_home = self.tmp / "u"
        self.user_home.mkdir()
        p = mock.patch.dict(os.environ, {"HOME": str(self.user_home)})
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(termdelete, "finder_trash", side_effect=termdelete.FinderRefused("test: no Finder"))
        p2.start()
        self.addCleanup(p2.stop)

    def made(self):
        st, doc = self.post("/api/term/repos/new", {})
        self.assertEqual(st, 200, doc)
        return doc

    def test_delete_dialog_endpoint_preview_dirty_and_delete(self):
        r = self.made()
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"]})
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc, {"preview": True, "name": "new-repository", "path": r["path"], "dirty": False,
                               "refusal": None})
        with open(os.path.join(r["path"], "x.txt"), "w") as f:
            f.write("x")
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"]})
        self.assertIs(doc["dirty"], True)
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"], "confirm": "new-repo"})
        self.assertEqual(st, 409)
        self.assertIn("type the folder's name", doc["error"])
        self.assertTrue(os.path.isdir(r["path"]))
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"], "confirm": "new-repository"})
        self.assertEqual(st, 200, doc)
        trashed = str(self.user_home / ".Trash" / "new-repository")
        self.assertEqual(doc, {"name": "new-repository", "path": r["path"], "trashed_to": trashed})
        self.assertTrue(os.path.isfile(os.path.join(trashed, "x.txt")))
        self.assertNotIn(r["key"], [x["key"] for x in json.loads(self.req("/api/term/repos")[2])["repos"]])
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"], "confirm": "new-repository"})
        self.assertEqual(st, 404)

    def test_delete_dialog_endpoint_refusal_in_preview(self):
        r = self.made()
        from ccbridge import tasks
        tasks.new_task("x", repo=r["path"], workdir=r["path"])
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"]})
        self.assertEqual(st, 200)
        self.assertIn("open ccbridge task", doc["refusal"])
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"], "confirm": "new-repository"})
        self.assertEqual(st, 409)
        self.assertTrue(os.path.isdir(r["path"]))

    def test_delete_dialog_endpoint_auth_and_bad_bodies(self):
        r = self.made()
        body = {"repo": r["key"], "confirm": "new-repository"}
        for kw in ({"X-CCB-Token": "wrong"}, {"Origin": "http://evil.example"}, {"Cookie": "ccb_term=forged"}):
            with self.subTest(kw=kw):
                st, _ = self.post("/api/term/repos/delete", body, **kw)
                self.assertIn(st, (401, 403))
        for bad in ({"repo": 5}, {"repo": r["key"], "confirm": 5}):
            st, _ = self.post("/api/term/repos/delete", bad)
            self.assertEqual(st, 400, bad)
        st, _ = self.post("/api/term/repos/delete", {"repo": "nope"})
        self.assertEqual(st, 404)
        self.assertTrue(os.path.isdir(r["path"]))
        self.assertFalse((self.user_home / ".Trash").exists())
