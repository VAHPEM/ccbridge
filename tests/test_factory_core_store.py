# -*- coding: utf-8 -*-
"""The merges of `test_factory_merge.py` on the real store, with two people in it: the core's process has a Linux account that is neither one's, so
whatever asks the store "who am I" is refused there as in the machine. The first person's repository is private: the core merges it all the same."""
import contextlib
import json
import unittest
from pathlib import Path
from unittest import mock

from store_both import QueueOn, works_for
from test_factory_merge import TestFactoryMerge as Base, git

from ccbridge import approvals, mergeq, mergeq_bare, orch_ident, orchestrator, repoid, store, store_people, tasks, webpeople


class TestFactoryCoreStore(QueueOn, Base):
    def stand_ins(self):
        return ()

    def setUp(self):
        super().setUp()
        works_for(self.db, "ve")
        self.db.admin("UPDATE repos SET person = 've' WHERE key = %s", (self.key,))

    @contextlib.contextmanager
    def nobody(self):
        works_for(self.db, "nobody")
        try:
            with self.assertRaises(store.StoreError):
                orch_ident.person()
            yield
        finally:
            works_for(self.db, "ve")

    def test_factory_merge_the_core_starts_a_runner_though_it_is_nobody(self):
        self.skipTest("the pauses are the store's here: tests/test_store_person_brake.py")

    def test_factory_core_store_what_is_written_is_the_tasks_persons(self):
        a = self.task("a", {"a.txt": "a\n"})
        with self.person():
            self.enqueue(a)
        before = self.db.admin("SELECT coalesce(max(id), 0) FROM events")[0][0]
        self.by_core()
        got = self.db.admin("SELECT actor, person FROM events WHERE id > %s AND task_id = %s", (before, a.id))
        self.assertTrue(got)
        self.assertLessEqual({who for who, _ in got}, {"merge queue", "ccbridge"}, got)
        self.assertLessEqual({p for _, p in got}, {"ve", None}, got)


    # --- approvals ------------------------------------------------------------------------------------------------------
    def risky(self, cfg=None):
        self.write_cfg(**(cfg or {"approvals": {"proj": True}, "review_risk_paths": {"proj": ["deploy/**"]}}))
        t = self.task("r", {"deploy/r.conf": "1\n"})
        with self.person():
            self.enqueue(t)
        return t

    def approve(self, t, version):
        self.db.admin("INSERT INTO approvals (what, version, person) VALUES (%s, %s, 've')", (f"merge:{t.id}", version))

    def test_factory_core_store_a_risky_task_waits_for_its_approval_in_the_core_too(self):
        """The core merges in its bare copy, whose path is in no setting: nothing may merge there without the click."""
        t, before, started = self.risky(), self.head(), []
        self.by_core()
        self.assertEqual((self.head(), self.results()), (before, {}))
        e = mergeq.read("proj")["queue"][0]
        self.assertEqual((e["approval"]["version"], e["approval"]["files"]), (e["head"], ["deploy/r.conf"]))
        with mock.patch.object(mergeq, "spawn", lambda n, *a, **k: started.append(n) or 1):
            with self.core():                                                   # the board's process: a private repository, and it is nobody
                mergeq.ensure_all()
                self.assertEqual(started, [])
                with webpeople.viewing("ve"):
                    row, = approvals.pending()
                    self.assertEqual((row["what"], row["version"], row["why"]), (f"merge:{t.id}", e["head"], ""))
                    self.assertIn("deploy/r.conf", approvals.patch(row)[0])
            with self.person():
                self.assertEqual(approvals.merges_new(), [(f"approval:merge:{t.id}:{e['head']}", "proj", t.id)])
            self.approve(t, e["head"])
            with self.person():
                self.assertEqual(approvals.merges_new(), [])
            with self.core():
                mergeq.ensure_all()
        self.assertEqual(started, ["proj"])
        self.by_core()
        self.assertEqual(self.results()[t.id]["state"], "done")
        self.assertNotEqual(self.head(), before)

    def test_factory_core_store_a_later_hand_over_needs_a_click_of_its_own(self):
        t = self.risky()
        self.by_core()
        old, wt = mergeq.read("proj")["queue"][0]["head"], tasks.resolve(t.id).data["workdir"]
        (Path(wt) / "deploy" / "r.conf").write_text("2\n")
        git("commit", "-qam", "one more", cwd=wt)
        self.approve(t, old)
        with self.person():
            orchestrator.merge_dequeue(t, "one more commit")
            self.enqueue(t)
        before = self.head()
        self.by_core()
        self.assertEqual((self.head(), self.results()), (before, {}))
        self.assertNotEqual(mergeq.read("proj")["queue"][0]["approval"]["version"], old)

    def test_factory_core_store_the_core_looks_once_more_right_before_main_moves(self):
        t, before, real = self.risky({"review_risk_paths": {"proj": ["deploy/**"]}}), self.head(), mergeq_bare.mergeq_store.about_to

        def on_now(name, ff=None):                                              # approvals are switched on while its suite ran
            if ff:
                self.write_cfg(approvals={"proj": True}, review_risk_paths={"proj": ["deploy/**"]})
            return real(name, ff) if ff else real(name)
        with mock.patch.object(mergeq_bare.mergeq_store, "about_to", on_now):
            self.by_core()
        self.assertEqual((self.head(), self.results()), (before, {}))
        self.assertIn("approval", mergeq.read("proj")["queue"][0])

    def test_factory_core_store_what_goes_back_to_the_queue_keeps_its_hand_over(self):
        a = self.task("a", {"a.txt": "a\n"})
        with self.person():
            self.enqueue(a)
        head = mergeq.read("proj")["queue"][0]["head"]
        with self.core():
            mergeq.requeue_front("proj", mergeq.read("proj")["queue"])          # an innocent one of a red batch, or after a Stop all
        self.assertEqual(mergeq.read("proj")["queue"][0]["head"], head)
        self.by_core()
        self.assertEqual(self.results()[a.id]["state"], "done")

    def test_factory_core_store_a_hosts_version_is_the_copys_commit(self):
        self.write_cfg(approvals_host=["proj"])
        with self.core():
            with webpeople.viewing("ve"):
                self.assertEqual([(x["what"], x["version"], x["why"]) for x in approvals.pending()], [("host:proj", self.head(), "")])
            with webpeople.viewing("bo"):                                       # it is private to the first person
                self.assertEqual(approvals.pending(), [])


del Base
if __name__ == "__main__":
    unittest.main()
