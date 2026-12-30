# -*- coding: utf-8 -*-
"""A merge when the core has an account of its own (docs/design/STORE.md 3.2, "Repositories"): the person's half (`mergeq_hand`) and the core's
(`mergeq_bare`), each played in turn by this process; the core's copy, the folder handed over in and the origin are folders here. Real accounts: `tests/vm/`."""
import contextlib
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_queue import MQBase, git  # noqa: E402

from ccbridge import (boardpeople, brake_people, commit_author, corehome, factory_core, factory_loops, factory_repo, mergeq, mergeq_bare, mergeq_hand, orch_ident,  # noqa: E402
                      orch_person, orchestrator, pause, repoid, stopall, store, store_factory, store_paused, store_people, tasks)
from ccbridge.orch_base import OrchestratorError  # noqa: E402


class TestFactoryMerge(MQBase):
    def stand_ins(self):
        """For the store, which is off here; `test_factory_core_store.py` runs all of this with it."""
        return ((store, "reader", lambda *a, **k: contextlib.nullcontext()), (orch_person, "known", lambda t: "ve"),
                (orch_ident, "person", lambda: "ve"), (orch_ident, "person_of", lambda o: "ve"))

    def setUp(self):
        super().setUp()
        self.me = mergeq_hand.account()
        self.inbox, self.copies = self.tmp / "in", self.home / "repos"
        (self.inbox / self.me).mkdir(parents=True)
        self.people = {"ve": {"name": "Tester", "email": "tester@example.invalid"}, "bo": {"name": "Bo", "email": "bo@example.invalid"}}
        for obj, name, new in ((mergeq_bare, "IN", str(self.inbox)), (mergeq_hand, "COPIES", str(self.copies)),
                               (boardpeople, "accounts", lambda: {"ve": self.me, "bo": "nobody"}), (store_people, "authors", lambda r: self.people), (commit_author, "_all", lambda: self.people),
                               *self.stand_ins()):
            p = mock.patch.object(obj, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.shut, self.paused = set(), set()
        self.key = repoid.meet(str(self.repo))
        self.origin = self.tmp / "origin.git"
        git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.tmp)
        bundle = self.tmp / "b"
        git("bundle", "create", "-q", str(bundle), "main", cwd=self.repo)
        factory_core.bare("proj.git", bundle, "main", str(self.origin))
        factory_core.write_table({self.key: {"dir": "proj.git", "branch": "main", "origin": str(self.origin), "path": str(self.repo)}})
        self.copy = self.copies / "proj.git"

    @contextlib.contextmanager
    def person(self):
        with mock.patch.object(corehome, "is_person", lambda: True), mock.patch.object(corehome, "is_core", lambda: False):
            yield

    @contextlib.contextmanager
    def nobody(self):
        """Who asks for the core's person gets the store's refusal, as in its account."""
        def person():
            raise store.StoreError("the Linux account factory is no active person of this store: nothing was changed")
        with mock.patch.object(orch_ident, "person", person), mock.patch.object(brake_people, "several", lambda: True), \
                mock.patch.object(store_paused, "now", lambda: self.shut), mock.patch.object(brake_people, "_docs", self.docs), \
                mock.patch.object(store_people, "people", lambda r: [{"id": p, "state": "active"} for p in self.people]):
            yield

    @contextlib.contextmanager
    def core(self):
        """The core sees no home: the clone and the worktrees are closed to it. And it is nobody."""
        with mock.patch.object(corehome, "is_core", lambda: True), mock.patch.object(corehome, "for_suites", lambda: []), self.nobody():
            os.chmod(self.repo, 0)
            try:
                yield
            finally:
                os.chmod(self.repo, 0o755)

    def docs(self, pid):
        stop, brake = stopall.SPEC[1]({}), pause.SPEC[1]({})
        return stop, dict(brake, paused=pid in self.paused)

    def test_factory_merge_the_core_starts_a_runner_though_it_is_nobody(self):
        a = self.task("a", {"a.txt": "a\n"})
        with self.person():
            self.enqueue(a)
        name, started = self.repo.name, []
        with self.core(), mock.patch.object(mergeq, "spawn", lambda n, *a, **k: started.append(n) or 1):
            self.assertFalse(pause.no_merge())
            self.paused = {"ve"}                                             # whose task it is: it waits, and no runner starts for it
            factory_loops.merges()
            self.assertEqual(started, [])
            self.paused = {"bo"}                                             # somebody else's pause keeps nothing of it
            factory_loops.merges()
            self.assertEqual(started, [name])
            self.paused = {"ve", "bo"}
            self.assertTrue(all(brake_people.held(p) for p in self.people))

    def test_factory_merge_the_core_looks_after_private_repositories_too(self):
        asked = []
        with mock.patch.object(mergeq, "states", lambda everyones=False: asked.append(everyones) or []):
            with self.core():
                factory_loops.merges()
            with self.person():
                mergeq.ensure_all()
        self.assertEqual(asked, [True, False])

    def test_factory_merge_the_core_has_no_brake_of_its_own(self):
        with self.core():
            self.assertFalse(stopall.stopped())
            self.assertIsNone(pause.line())
            self.assertIs(brake_people.cuts(), False)
            self.assertFalse(brake_people.holds([]))
            self.assertEqual(stopall.halting(lambda: 7), 7)

    def by_core(self):
        with self.core():
            self.assertEqual(self.run_queue(), 0)

    def head(self, ref="main", where=None):
        return git("rev-parse", ref, cwd=where or self.copy).strip()

    def test_factory_merge_leaves_a_copy_that_everybody_can_read(self):
        a = self.task("a", {"dir/a.txt": "a\n"})
        with self.person():
            self.enqueue(a)
        before, old = self.head(), os.umask(0o077)                           # as `factory_core.serve`
        try:
            self.by_core()
        finally:
            os.umask(old)
        self.assertNotEqual(self.head(), before)
        shut = [str(p) for top in ("objects", "refs") for p in (self.copy / top).rglob("*") if p.stat().st_mode & 0o004 == 0 or p.is_dir() and p.stat().st_mode & 0o001 == 0]
        self.assertEqual(shut, [])

    def test_factory_merge_two_tasks_from_hand_over_to_push(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        with self.person():
            self.enqueue(a, b)
        before = self.head(where=self.repo)
        self.by_core()
        self.assertEqual({t: r["state"] for t, r in self.results().items()}, {a.id: "done", b.id: "done"})
        self.assertEqual(self.head(where=self.repo), before)                 # the core touched no home
        self.assertNotIn(tasks.resolve(a.id).status(), tasks.FINAL)
        with self.person():
            self.assertEqual(mergeq_hand.settle(), 2)
            self.assertEqual(mergeq_hand.settle(), 0)
        self.assertEqual([tasks.resolve(t.id).status() for t in (a, b)], ["done", "done"])
        self.assertEqual(self.head(where=self.repo), self.head())            # the clone followed
        self.assertEqual(sorted(self.main_files()), ["README.md", "a.txt", "b.txt"])
        authors = set(git("log", "--format=%an <%ae>", f"{before}..main", cwd=self.copy).splitlines())
        self.assertEqual(authors, {"Tester <tester@example.invalid>"})
        made = git("log", "--merges", "--format=%cn <%ce>", f"{before}..main", cwd=self.copy).splitlines()
        self.assertEqual(set(made), {"ccbridge factory <factory@localhost>"})        # two tasks in one batch: the core's merges, with no name from its git
        self.assertEqual(list((self.inbox / self.me).glob("*.bundle")), [])
        self.assertEqual(git("for-each-ref", "--format=%(refname)", cwd=self.copy).split(), ["refs/heads/main"])
        with self.core():
            factory_loops.pushes()
            self.assertEqual(self.head(where=self.origin), self.head())
            with mock.patch.object(mergeq_bare, "git", side_effect=[self.head(), self.head()]):
                self.assertIsNone(mergeq_bare.push(self.copy, "main", str(self.origin)))         # nothing more to do

    def refused(self, t, why):
        base = self.head()
        self.by_core()
        r = self.results()[t.id]
        self.assertEqual(r["state"], "refused", r)
        self.assertIn(why, json.dumps(r))
        self.assertEqual(self.head(), base)
        self.assertNotIn(tasks.resolve(t.id).status(), tasks.FINAL)

    def handed(self, name="a"):
        t = self.task(name, {f"{name}.txt": "x\n"})
        with self.person():
            self.enqueue(t)
        return t, self.inbox / self.me / f"{t.id}.bundle"

    def test_factory_merge_an_owner_without_a_name_on_record_is_refused_on_both_sides(self):
        t, _ = self.handed()
        self.people.pop("ve")
        self.refused(t, "no git name and address on record")
        b = self.task("b", {"b.txt": "b\n"})
        with self.person(), self.assertRaisesRegex(OrchestratorError, "on record"):
            orchestrator.merge_enqueue(b, self.cfg)
        self.assertEqual(list((self.inbox / self.me).glob(f"{b.id}*")), [])

    def test_factory_merge_another_persons_name_on_a_commit_is_refused(self):
        t, _ = self.handed()                                                 # its commit is the tester's, who is bo from here on
        self.people["bo"]["email"] = "Tester@example.invalid"
        self.people["ve"]["email"] = "ve@example.invalid"
        self.refused(t, "whose author is bo")

    def test_factory_merge_what_was_handed_over_must_be_the_owners_and_what_the_entry_says(self):
        t, p = self.handed()
        kept = self.tmp / "elsewhere"
        p.rename(kept)
        self.refused(t, "was not handed over")
        t2, p2 = self.handed("b")
        p2.unlink()
        p2.symlink_to(kept)                                                  # a link is not followed
        self.refused(t2, "was not handed over")
        t3, _ = self.handed("c")
        with mock.patch.object(corehome, "uid_of", lambda n: os.getuid() + 1):
            self.refused(t3, "no plain file of its owner")
        t4, p4 = self.handed("d")
        head = git("rev-parse", "main", cwd=self.repo).strip()
        git("update-ref", mergeq_bare.HAND + t4.id, git("commit-tree", "-p", head, "-m", "other", "main^{tree}", cwd=self.repo).strip(), cwd=self.repo)
        p4.unlink()
        git("bundle", "create", "-q", str(p4), mergeq_bare.HAND + t4.id, cwd=self.repo)
        self.refused(t4, "its entry says")
        t5, p5 = self.handed("e")
        p5.write_bytes(b"no bundle")
        self.refused(t5, "cannot be read")

    def test_factory_merge_the_commit_an_entry_names_must_be_in_what_was_handed_over(self):
        from ccbridge import mergeq
        outside = git("commit-tree", "-p", "main", "-m", "other", "main^{tree}", cwd=self.copy).strip()
        for n, (commit, why) in enumerate(((outside, "not in what was handed over"), ("0" * 40, "not in what was handed over"), ("--all", "names no commit"), (7, "names no commit"))):
            t, _ = self.handed(f"n{n}")
            mergeq.update("proj", lambda st, commit=commit: st["queue"][-1].update(commit=commit))
            self.refused(t, why)

    def test_factory_merge_a_red_suite_moves_nothing(self):
        t, _ = self.handed("ok")
        bad = self.task("bad", {"fail_bad.txt": "x\n"})
        with self.person():
            self.enqueue(bad)
        self.by_core()
        self.assertEqual(self.results()[bad.id]["state"], "failed")
        self.assertNotIn("fail_bad.txt", git("ls-tree", "--name-only", "main", cwd=self.copy))
        self.assertIsNone(tasks.resolve(bad.id).data.get("queue_merged"))
        self.assertEqual(self.results()[t.id]["state"], "done", self.results())

    def test_factory_merge_without_a_copy_nothing_is_queued(self):
        factory_core.write_table({})
        t = self.task("a", {"a.txt": "a\n"})
        with self.person(), self.assertRaisesRegex(OrchestratorError, "factory repo"):
            orchestrator.merge_enqueue(t, self.cfg)
        self.assertNotIn(t.id, self.results())
        self.assertEqual(self.head("main", self.repo), self.head())

    def test_factory_merge_a_later_repository_gets_its_copy(self):
        factory_core.write_table({})
        import shutil
        shutil.rmtree(self.copy)
        (self.home / "mergeq").mkdir(exist_ok=True)
        with mock.patch.object(store_factory, "may_hand", lambda r, k: True), self.person():
            factory_repo._seen.clear()
            clock = mock.Mock(time_ns=time.time_ns, monotonic=time.monotonic, sleep=lambda s: factory_repo.look())
            with mock.patch.object(factory_repo, "time", clock):
                said = []
                self.assertEqual(factory_repo.hand(str(self.repo), said.append), 0)
        self.assertEqual(self.head(), self.head(where=self.repo))
        self.assertIn("pushed nowhere", said[-1])
        # its suite came with it: the core, whose settings never named this repository, tests and merges there
        cfg = json.loads((self.home / "config.json").read_text())
        suite = cfg["merge_suite"].pop("proj")
        self.assertEqual((cfg["merge_suite"][self.key], cfg["merge_queue"][self.key]), (suite, True))
        t = self.task("later", {"later.txt": "x\n"})
        with self.person():
            self.enqueue(t)
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.by_core()
        self.assertEqual(self.results()[t.id]["state"], "done", self.results())

    def test_factory_merge_a_suite_is_changed_by_who_handed_the_repository_over(self):
        d = {"n": "2", "key": self.key, "name": "proj", "branch": "main", "head": "0" * 40, "origin": "", "suite": "python3 other.py"}

        def suite():
            return json.loads((self.home / "config.json").read_text())["merge_suite"].get(self.key)
        factory_repo.take("ve", self.me, d)                 # came with `factory move`: nobody's to change this way
        self.assertIsNone(suite())
        factory_core.write_table({self.key: dict(mergeq_bare.table()[self.key], by="ve")})
        factory_repo.take("bo", "nobody", d)
        self.assertIsNone(suite())
        self.assertIn("python3 other.py", factory_repo.take("ve", self.me, d))
        self.assertEqual(suite(), "python3 other.py")

    def test_factory_merge_no_repository_is_handed_over_without_a_suite(self):
        self.write_cfg(merge_suite={})
        with self.person(), self.assertRaisesRegex(store.StoreError, "merge_suite"):
            factory_repo.hand(str(self.repo))
        self.assertFalse((self.inbox / self.me / factory_repo.ORDER).exists())

    def test_factory_merge_an_order_for_a_copy_is_believed_in_nothing(self):
        good = {"n": "1", "key": "0" * 12, "name": "x", "branch": "main", "head": "0" * 40, "origin": "", "suite": "true"}
        for change in ({"suite": ""}, {"suite": "a 'b"}, {"suite": "a\nb"}, {"suite": "a" * 901}, {"origin": "ext::sh -c id"}, {"origin": "/srv/factory/keys"}, {"origin": "file:///etc"}, {"origin": "git@-oProxyCommand=id:x"}, {"name": "../x"},
                       {"branch": "a/../b"}, {"branch": "-x"}, {"key": "../"}, {"head": "HEAD"}):
            with self.subTest(change), self.assertRaises(factory_repo.Refused):
                factory_repo.take("ve", self.me, dict(good, **change))
        with mock.patch.object(store_factory, "may_hand", lambda r, k: False), self.assertRaisesRegex(factory_repo.Refused, "private"):
            factory_repo.take("ve", self.me, good)


if __name__ == "__main__":
    unittest.main()
