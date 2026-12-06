# -*- coding: utf-8 -*-
"""POST /api/term/repos/forget: exactly the delete endpoint's auth, a preview that writes nothing, wrong confirm, and
the delete preview's `history`. Hermetic: tests/term_helpers.py's ServerBase."""
import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ServerBase  # noqa: E402

from ccbridge import termdelete  # noqa: E402

URL = "/api/term/repos/forget"


class TestWebtermForget(ServerBase):
    def setUp(self):
        super().setUp()
        self.user_home = self.tmp / "u"
        self.user_home.mkdir()
        for p in (mock.patch.dict(os.environ, {"HOME": str(self.user_home)}),
                  mock.patch.object(termdelete, "finder_trash", side_effect=termdelete.FinderRefused("no"))):
            p.start()
            self.addCleanup(p.stop)
        self.gone = str(self.tmp / "gone-repo")
        self.task("t-gone", self.gone)
        d = self.home / "tasks" / "t-gone" / "task.json"
        d.write_text(json.dumps(dict(json.loads(d.read_text()), status="done")))

    def snap(self):
        return sorted(str(p) for p in (self.home / "tasks").rglob("*")) + sorted(
            str(p) for p in (self.user_home / ".Trash").rglob("*"))

    def test_forget_endpoint_preview_writes_nothing_then_confirm_moves(self):
        before = self.snap()
        st, doc = self.post(URL, {"path": self.gone})
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc, {"preview": True, "name": "gone-repo", "path": self.gone, "unlisted": "missing",
                               "history": {"tasks": 1, "open": 0}, "refusal": None})
        self.assertEqual(self.snap(), before)
        st, doc = self.post(URL, {"path": self.gone, "confirm": "gone-rep"})
        self.assertEqual(st, 409)
        self.assertIn("type the folder's name", doc["error"])
        self.assertEqual(self.snap(), before)
        st, doc = self.post(URL, {"path": self.gone, "confirm": "gone-repo"})
        self.assertEqual(st, 200, doc)
        self.assertEqual((doc["name"], doc["path"], doc["moved"]), ("gone-repo", self.gone, 1))
        self.assertTrue(os.path.isfile(os.path.join(doc["trashed_to"], "tasks", "t-gone", "task.json")))
        st, doc = self.post(URL, {"path": self.gone, "confirm": "gone-repo"})
        self.assertEqual(st, 409)                                     # nothing left to remove

    def test_forget_endpoint_refusals_and_bad_bodies(self):
        st, doc = self.post(URL, {"path": str(self.repo), "confirm": os.path.basename(self.repo)})
        self.assertEqual(st, 409)
        self.assertIn("delete the repo instead", doc["error"])       # an existing, open-task repo
        for bad in ({"path": 5}, {"path": self.gone, "confirm": 5}, {}):
            st, _ = self.post(URL, bad)
            self.assertEqual(st, 400, bad)
        self.assertTrue((self.home / "tasks" / "t-gone").is_dir())

    def test_forget_endpoint_auth_like_delete(self):
        body = {"path": self.gone, "confirm": "gone-repo"}
        for kw in ({"X-CCB-Token": "wrong"}, {"Origin": "http://evil.example"}, {"Cookie": "ccb_term=forged"}):
            with self.subTest(kw=kw):
                st, _ = self.post(URL, body, **kw)
                self.assertIn(st, (401, 403))
        st, _, _ = self.req(URL, "POST", body=body, headers={"Origin": self.origin, "X-CCB-Token": self.token})
        self.assertEqual(st, 401)                                     # no cookie
        st, _, _ = self.req(URL, "POST", body=body, headers={"Origin": self.origin, "Cookie": self.cookie})
        self.assertIn(st, (401, 403))                                 # no token
        st, _, _ = self.req(URL, "GET", headers=self.auth())
        self.assertEqual(st, 405)
        self.assertTrue((self.home / "tasks" / "t-gone").is_dir())

    def test_forget_delete_preview_carries_history(self):
        st, r = self.post("/api/term/repos/new", {})
        self.assertEqual(st, 200, r)
        self.task("t-mine", r["path"])
        d = self.home / "tasks" / "t-mine" / "task.json"
        d.write_text(json.dumps(dict(json.loads(d.read_text()), status="done")))
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"]})
        self.assertEqual((st, doc["history"]), (200, {"tasks": 1, "open": 0}))
        st, doc = self.post("/api/term/repos/delete", {"repo": r["key"], "confirm": "new-repository"})
        self.assertEqual(st, 200, doc)
        self.assertTrue(os.path.isfile(os.path.join(doc["history_trashed_to"], "tasks", "t-mine", "task.json")))
        self.assertIsNone(doc["history_error"])
