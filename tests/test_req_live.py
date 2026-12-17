# -*- coding: utf-8 -*-
"""`req_live`: what a sleeping REQ's worker does while its Eureka sleeps (tests carry `live_work`)."""
import json
import os
import tempfile
import time
import types
import unittest
from unittest import mock

from ccbridge import config, eureka_names, eureka_store, req_live, tasks, webeureka


def sleeping(rid, until=3600):
    return {"id": rid, "state": "working", "repo": "/tmp/r", "owner": "app:x", "created_ts": 1,
            "sleep": {"at": "x", "ts": time.time() - 60, "until": "x", "until_ts": time.time() + until, "why": "ci",
                      "handoff": "handoffs/1.md", "by": "req sleep", "seen": [], "seen_ts": None, "woke": None,
                      "resumed": None}}


def put(rid_doc, tid, want, tmp):
    """A task dir named by the REQ's `tasks`; its status is `want` (patched in `Live.setUp`)."""
    d = config.tasks_dir() / tid
    d.mkdir(parents=True, exist_ok=True)
    (d / "task.json").write_text(json.dumps({"id": tid, "req": rid_doc["id"], "want": want}))
    rid_doc.setdefault("tasks", []).append(tid)
    return rid_doc


class Live(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        st = mock.patch.object(tasks.Task, "status", lambda t: t.data["want"])
        st.start()
        self.addCleanup(st.stop)
        self.all = mock.patch.object(tasks, "all_tasks", side_effect=AssertionError("all_tasks"))
        self.all.start()
        self.addCleanup(self.all.stop)

    def test_live_work_scan_marks_and_owner_order(self):
        rs = [sleeping("REQ-1"), sleeping("REQ-2"), sleeping("REQ-3"), {"id": "REQ-4", "state": "working"}]
        put(rs[0], "t-1", "running", self.tmp)
        put(rs[1], "t-2", "queued", self.tmp)
        found = req_live.scan(rs)
        self.assertEqual([req_live.mark(r, found) for r in rs], ["working", "queued", "asleep", "waiting"])
        self.assertEqual(req_live.owner_mark(rs[1:3], found), ("queued", ["REQ-2 · t-2"]))
        self.assertEqual(req_live.owner_mark(rs[2:], found), ("waiting", []))
        self.assertEqual(req_live.owner_mark(rs[:1], found)[0], "working")

    def test_live_work_could_not_look_reads_waiting_never_asleep(self):
        rs = [put(sleeping("REQ-1"), "t-1", "running", self.tmp)]
        with mock.patch.object(tasks.Task, "status", side_effect=OSError("x")):
            found = req_live.scan(rs)
        self.assertEqual(req_live.mark(rs[0], found), "waiting")

    def test_live_cost_no_all_tasks_one_scan_for_several_owners(self):
        a, b = put(sleeping("REQ-1"), "t-1", "running", self.tmp), put(sleeping("REQ-2"), "t-2", "queued", self.tmp)
        b["owner"] = "app:y"
        with mock.patch.object(tasks.Task, "status", autospec=True, side_effect=lambda t: t.data["want"]) as st:
            found = req_live.scan([a, b])
            self.assertEqual(st.call_count, 2)                     # only the sleepers' own tasks
        self.assertEqual((req_live.mark(a, found), req_live.mark(b, found)), ("working", "queued"))
        with mock.patch.object(req_live, "scan", wraps=req_live.scan) as sc:
            eureka_names.name("/tmp/r", "app:x", [a, b], found)
            eureka_names.name("/tmp/r", "app:y", [a, b], found)
            self.assertEqual(sc.call_count, 0)                     # the answer's scan is reused

    def test_live_cost_gone_task_is_not_running(self):
        r = put(sleeping("REQ-1"), "t-1", "running", self.tmp)
        r["tasks"].append("t-gone")
        found = req_live.scan([r])
        self.assertEqual(found["REQ-1"]["unsure"], False)
        self.assertEqual(len(found["REQ-1"]["running"]), 1)

    def test_live_cost_unreadable_task_is_could_not_look(self):
        r = put(sleeping("REQ-1"), "t-1", "running", self.tmp)
        (config.tasks_dir() / "t-1" / "task.json").write_text("{not json")
        self.assertEqual(req_live.mark(r, req_live.scan([r])), "waiting")

    def test_live_work_unreadable_bg_json_is_unsure(self):
        r = sleeping("REQ-1")
        d = eureka_store.req_dir("REQ-1")
        d.mkdir(parents=True)
        (d / "bg.json").write_text("{broken")
        self.assertEqual(req_live.mark(r, req_live.scan([r])), "waiting")

    def test_live_work_empty_bg_json_is_not_unsure(self):
        for text in ("{}", "{}\n"):
            r = sleeping("REQ-1")
            d = eureka_store.req_dir("REQ-1")
            d.mkdir(parents=True, exist_ok=True)
            (d / "bg.json").write_text(text)
            self.assertEqual(req_live.mark(r, req_live.scan([r])), "asleep")

    def test_live_work_failed_scan_is_unsure_in_eureka_json(self):
        r = sleeping("REQ-1")
        d = eureka_store.req_dir("REQ-1")
        d.mkdir(parents=True)
        (d / "req.json").write_text(json.dumps(dict(r, kind="plan", repo="/tmp/r")))
        with mock.patch.object(req_live, "scan", side_effect=OSError("x")):
            doc = webeureka.eureka_doc(None)
        self.assertEqual([x["sleep"]["live"] for x in doc["reqs"]], ["unsure"])

    def test_live_work_pane_name_suffix_only_for_the_asleep_mark(self):
        r = sleeping("REQ-1")
        r.update(title="T")
        self.assertTrue(eureka_names.name("/tmp/r", "app:x", [r]).endswith("(asleep)"))
        put(r, "t-1", "running", self.tmp)
        n = eureka_names.name("/tmp/r", "app:x", [r])
        self.assertIn("REQ-1", n)
        self.assertFalse(n.endswith("(asleep)"), n)


if __name__ == "__main__":
    unittest.main()
