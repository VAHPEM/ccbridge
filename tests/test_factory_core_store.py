# -*- coding: utf-8 -*-
"""The merges of `test_factory_merge.py` on the real store, with two people in it: the core's process has a Linux account that is neither one's, so
whatever asks the store "who am I" is refused there as in the machine. The first person's repository is private: the core merges it all the same."""
import contextlib
import json
import unittest

from store_both import QueueOn, works_for
from test_factory_merge import TestFactoryMerge as Base

from ccbridge import mergeq, orch_ident, repoid, store, store_people, tasks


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


del Base
if __name__ == "__main__":
    unittest.main()
