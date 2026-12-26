# -*- coding: utf-8 -*-
"""What people see of the merge queue is the same from rows as from files (docs/design/STORE.md 3.1; step 6b): `merge status`, the watch, the pages'
facts, the Overview, Stop all, the copy for the box; and how many questions a round asks. The watch's events:
test_store_merge_rows_flows.py; `merge hold` / `shadow`: test_store_merge_rows_rules.py."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

import store_both
from store_both import QueueOn
from test_merge_queue import DEAD, MQBase

from ccbridge import (boardfacts, cli, mergeq, mergeq_patch, mergeq_run, orch_aware, orch_merge, overview_feed, stopall_parts, store_merge,
                      store_public, store_tasks, termwait, watch_round)


class Seen(MQBase):
    """One story, told in either setting; `story()` -> what each reader said, with times, ids and folders made alike."""

    def alike(self, x, ids):
        s = json.dumps(x, default=str, sort_keys=True).replace(str(self.tmp), "TMP")
        for i, tid in enumerate(ids):
            s = s.replace(tid, f"TASK{i}").replace(tid.split("-", 2)[2], f"T{i}")
        s = re.sub(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\+\d{4})?", "WHEN", s)
        s = re.sub(r"\b\d{10}\.\d+", "0", s)
        return re.sub(r"\b[0-9a-f]{10,40}\b", "SHA", s)

    def look(self):
        with watch_round.one():
            return {"status": orch_merge.merge_status(), "one": orch_merge.merge_status(str(self.repo)), "items": orch_merge.merge_items(),
                    "pending": sorted(orch_merge.merge_pending()), "entries": orch_aware._merge_entries(), "stop": stopall_parts.live_merge(),
                    "queues": [boardfacts.queues(st) for _n, st in mergeq.states()],
                    "overview": [e["text"] for e in overview_feed.merges(0, set())]}

    def story(self):
        ts = [self.task("a", {"a.txt": "a\n"}), self.task("b", {"fail_b.txt": "b\n"}), self.task("c", {"c.txt": "c\n"})]
        ids, out = [t.id for t in ts], []
        out.append(self.look())
        self.enqueue(ts[0], ts[1])
        out.append(self.look())
        mergeq_run.take("proj", 1)
        self.enqueue(ts[2])
        mergeq.update("proj", lambda st: st.update(runner=dict(DEAD)))
        out.append(self.look())
        self.run_queue()
        out.append(self.look())
        for x in out:                   # where the log is differs: a file's path, or the command that prints it
            x["status"], x["one"] = (re.sub(r"\n  log: .*", "", x[k]) for k in ("status", "one"))
        return json.loads(self.alike(out, ids))


class TestSame(unittest.TestCase):
    maxDiff = None

    def test_every_reader_says_the_same(self):
        got = []
        for kind in (Seen, type("SeenOn", (QueueOn, Seen), {})):
            case = kind("story")
            case.setUp()
            try:
                got.append(case.story())
                case.tearDown()
            finally:
                case.doCleanups()
        self.assertEqual(got[0], got[1])
        self.assertIn("running batch", json.dumps(got[0]))
        self.assertIn("merge_failed", json.dumps(got[0]))


class On(QueueOn, MQBase):
    pass


class TestQuestions(On):
    def test_a_round_asks_the_same_number_for_one_queue_and_for_six(self):
        t = self.task("a", {})
        counts = []
        for n in (1, 6):
            for i in range(n):
                mergeq.update(f"q{i}", lambda st: mergeq.add_result(st, t.id, "failed", "x"))
            asked, real = [], store_tasks.rows
            with mock.patch.object(store_tasks, "rows", side_effect=lambda sql, args=None: asked.append(sql) or real(sql, args)), \
                    mock.patch.object(store_tasks, "LOOK", 60), watch_round.one():
                orch_merge.merge_status(), orch_merge.merge_items(), orch_merge.merge_pending(), orch_merge.merge_tick()
                orch_aware._merge_entries(), termwait._waiting_stored({}), stopall_parts.live_merge()
            counts.append(sum("merge_queue" in s for s in asked))
        self.assertEqual(counts, [1, 1])
        for f in (orch_merge.merge_status, orch_merge.merge_items, orch_merge.merge_pending, orch_merge.merge_tick, orch_aware._merge_entries,
                  stopall_parts.live_merge):
            asked = []
            with mock.patch.object(store_tasks, "rows", side_effect=lambda sql, args=None: asked.append(sql) or real(sql, args)):
                f()
            self.assertEqual(len(asked), 1, f.__name__)                     # also outside a round

    def test_a_change_in_a_round_is_seen_in_it(self):
        t = self.task("a", {"a.txt": "a\n"})
        with watch_round.one():
            self.assertEqual(orch_merge.merge_pending(), set())
            self.enqueue(t)
            self.assertEqual(orch_merge.merge_pending(), {t.id})


class TestCommands(On):
    def said(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(list(argv))
        return out.getvalue()

    def test_status_names_the_command_for_the_log_and_that_prints_it(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertIn("log: ccbridge merge status --repo proj --log", self.said("merge", "status"))
        text = self.said("merge", "status", "--repo", "proj", "--log")
        self.assertRegex(text, r"\n  \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} b1: started: ")
        self.assertIn(f"{a.id} finished: merge queue: merged into main", text)

    def test_status_leaves_out_another_persons_private_repository(self):
        """As the lists of tasks do; and Stop all takes the batch only for the owner of its tasks."""
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        store_both.works_for(self.db, "ve")
        self.db.admin("UPDATE repos SET person = 've'")
        self.assertIn(a.id, self.said("merge", "status"))
        self.assertIn(a.id, self.said("merge", "status", "--repo", "proj", "--log"))
        mergeq.update("proj", lambda st: mergeq.add_result(st, a.id, "failed", "x"))
        self.assertEqual(len(orch_merge.merge_items()), 1)
        mergeq_run.take("proj", 1)
        store_both.works_for(self.db, "ana")
        self.assertEqual(self.said("merge", "status"), "no merge queue has been used yet\n")
        for repo in ("proj", str(self.repo)):
            self.assertEqual(self.said("merge", "status", "--repo", repo, "--log"), "merge queue proj: a private repository of somebody else\n")
        self.assertEqual((orch_merge.merge_items(), orch_merge.merge_pending(), orch_merge.merge_tick(), orch_aware._merge_entries()), ([], set(), [], {}))
        store_public.write()
        self.assertNotIn(a.id, (self.home / "public" / "merge.json").read_text())
        self.assertEqual(stopall_parts.live_merge(), [])
        store_both.works_for(self.db, "ve")
        self.assertEqual([x["name"] for x in stopall_parts.live_merge()], ["proj"])

    def test_the_copy_for_the_box(self):
        a = self.task("a", {"a.txt": "a\n"})
        with mock.patch.object(store_public, "in_box", return_value=True):
            (self.home / "public").mkdir()
            self.assertIn("the board server has written no public/merge.json yet", self.said("merge", "status"))
            self.enqueue(a)
            want = orch_merge.merge_status()
            store_public.write()
            with mock.patch.object(mergeq, "read", side_effect=AssertionError("the store is not there")), \
                    mock.patch.object(mergeq, "states", side_effect=AssertionError("the store is not there")):
                for argv in (("--repo", "proj"), ("--repo", str(self.repo)), ()):
                    head, _, rest = self.said("merge", "status", *argv).partition("\n")
                    self.assertIn("a copy the board server wrote", head)
                    self.assertEqual(rest, want + "\n")
                self.assertIn("no merge queue has been used yet", self.said("merge", "status", "--repo", "other"))
        with mock.patch.object(store_public, "in_box", return_value=False):       # the suite itself may run in a box
            self.assertNotIn("a copy", self.said("merge", "status"))


class TestStop(On):
    def test_stop_all_finds_the_suite_by_its_row_and_by_nothing_else(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        mergeq_run.take("proj", 1)
        wt = mergeq.qdir("proj") / "wt"
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            from ccbridge import jobs
            self.assertFalse(mergeq_patch.kill_suite(wt))                   # none written down
            store_merge.suite("proj", p.pid, "Thu Jan  1 00:00:00 1970")
            self.assertFalse(mergeq_patch.kill_suite(wt))                   # another process has that pid now
            self.assertIsNone(p.poll())
            store_merge.suite("proj", p.pid, jobs.proc_start(p.pid))
            self.assertTrue(mergeq_patch.kill_suite(wt))
            self.assertEqual(p.wait(20), -9)
        finally:
            p.poll() is None and p.kill()
            p.wait()
        x, = stopall_parts.live_merge()
        self.assertEqual(stopall_parts.stop_merge(x), x)                    # no runner: put back at the front
        st = mergeq.read("proj")
        self.assertEqual(([e["task"] for e in st["queue"]], st["running"]), ([a.id], None))
        self.assertEqual(stopall_parts.live_merge(), [])


class TestOff(MQBase):
    def test_the_files_need_no_client_and_none_of_the_stores_code(self):
        """A process of its own: enqueue's look and `merge status` with `store` off."""
        code = ("import sys\nfrom ccbridge import mergeq, orch_merge, mergeq_run\nprint(orch_merge.merge_status())\nmergeq.read('proj')\n"
                "print([m for m in sys.modules if m.startswith('ccbridge.store_') and m[15:] in ('merge', 'kv', 'tasks') or 'psycopg' in m])\n")
        mergeq.update("proj", lambda st: st.update(repo="x"))
        p = subprocess.run([sys.executable, "-c", code], env=dict(os.environ, PYTHONPATH=store_both.store_cluster.ROOT), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines()[-1], "[]")
        self.assertIn("merge queue proj (x): 0 queued; runner none; flakes 0", p.stdout)
        self.assertEqual(sorted(x.name for x in mergeq.qdir("proj").iterdir()), ["state.json", "state.json.lock"])
