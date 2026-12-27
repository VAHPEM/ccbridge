# -*- coding: utf-8 -*-
"""`ccbridge names backfill [--dry-run]` (`names_store.backfill`): every existing plan and task numbered by creation
time, deterministic, idempotent, after the existing numbers, touching only the names store; fast for 1000 dossiers."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import ownclock
import tmp_owner
from ccbridge import names, names_store

ROOT = Path(__file__).resolve().parent.parent


class BackfillBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccbridge-names-bf-"))
        self.addCleanup(tmp_owner.remove, self.tmp)
        self.use_home(self.tmp / "home")
        self.repo = self.tmp / "ccbridge"
        (self.repo / ".git").mkdir(parents=True)

    def use_home(self, home):
        self.home = home
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        names._cache.update(key=None, ix=None)
        names._dossiers.clear()

    def dossier(self, tid, ts, **data):
        d = self.home / "tasks" / tid
        d.mkdir(parents=True)
        data.setdefault("repo", str(self.repo))
        (d / "task.json").write_text(json.dumps(dict(data, id=tid, title=data.get("title", tid), created_ts=ts)))
        (d / "decisions.md").write_text("# decisions\n")
        return tid

    def legacy(self):
        """Ids out of creation order on purpose: the creation time decides."""
        self.p1 = self.dossier("t0101-000003-zz-plan", 300, mode="plan", title="old plan")
        self.p2 = self.dossier("t0101-000001-aa-plan", 400, mode="plan", title="new plan")
        self.a = self.dossier("t0101-000009-task-a", 500, plan=self.p1)
        self.b = self.dossier("t0101-000002-task-b", 450, plan=self.p1)
        self.c = self.dossier("t0101-000005-task-c", 460, plan=self.p2)
        self.rv = self.dossier("t0101-000010-review-b", 600, plan=self.p1, review_of=self.b)
        self.q = self.dossier("t0101-000011-req", 610, req="REQ-38")
        self.loose = self.dossier("t0101-000012-loose", 100)

    def snapshot(self):
        out = {}
        for p in sorted(self.home.rglob("*")):
            if p.is_file() and p.name not in ("names.json", "names.lock"):
                out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
        return out


class TestBackfill(BackfillBase):
    def test_names_backfill_numbers_by_creation_time(self):
        self.legacy()
        new, kept = names_store.backfill()
        self.assertEqual((len(new), kept), (8, 0))
        refs = {t: names.ref(t) for t in (self.p1, self.p2, self.a, self.b, self.c, self.rv, self.q, self.loose)}
        self.assertEqual(refs, {self.p1: "P1", self.p2: "P2", self.b: "P1.T1", self.a: "P1.T2", self.c: "P2.T1",
                                self.rv: "P1.T1.R1", self.q: "REQ-38.T1", self.loose: "P0.T1"})
        self.assertEqual(names.label(self.p2), "P2: new plan")

    def test_names_backfill_deterministic_and_idempotent(self):
        self.legacy()
        names_store.backfill()
        first = names_store.path().read_bytes()
        st = os.stat(names_store.path())
        new, kept = names_store.backfill()
        self.assertEqual((new, kept), ([], 8))
        self.assertEqual(names_store.path().read_bytes(), first)
        self.assertEqual(os.stat(names_store.path()).st_mtime_ns, st.st_mtime_ns)      # not even rewritten
        other = self.tmp / "home2"                      # the same dossiers in another home: the same numbers
        shutil.copytree(self.home / "tasks", other / "tasks")
        self.use_home(other)
        names_store.backfill()
        self.assertEqual(json.loads(names_store.path().read_text()), json.loads(first))

    def test_names_backfill_later_run_numbers_only_missing_after_existing(self):
        self.legacy()
        names_store.backfill()
        late_plan = self.dossier("t0101-000000-older-id", 50, mode="plan", title="found late")   # oldest of all
        late_task = self.dossier("t0101-000013-late", 700, plan=self.p1)
        new, kept = names_store.backfill()
        self.assertEqual((sorted(new), kept), (sorted([late_plan, late_task]), 8))
        self.assertEqual((names.ref(late_plan), names.ref(late_task)), ("P3", "P1.T3"))
        self.assertEqual(names.ref(self.p1), "P1")                                 # existing numbers stay

    def test_names_backfill_dry_run_writes_nothing(self):
        self.legacy()
        before = self.snapshot()
        new, _ = names_store.backfill(dry_run=True)
        self.assertEqual(len(new), 8)
        self.assertFalse(names_store.path().exists())
        self.assertFalse(names_store.lock_path().exists())
        self.assertEqual(self.snapshot(), before)

    def test_names_backfill_touches_only_the_store(self):
        self.legacy()
        before = self.snapshot()
        names_store.backfill()
        after = self.snapshot()
        after.pop(str(self.home / "store" / "freeze.lock"), None)   # each write holds it shared (`store_freeze`), with the store off too
        self.assertEqual(after, before)
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["names.json", "names.lock", "store", "tasks"])
        self.assertEqual([p.name for p in (self.home / "store").iterdir()], ["freeze.lock"])

    def test_names_backfill_1000_dossiers_fast(self):
        for i in range(1000):
            kind = {"mode": "plan"} if i % 20 == 0 else {"plan": f"t0101-{(i // 20) * 20:06d}-x"}
            self.dossier(f"t0101-{i:06d}-x", 1000 + i, **kind)
        t0 = ownclock.now()                     # its own work and waits, not the machine's load
        new, _ = names_store.backfill()
        took = ownclock.now() - t0
        self.assertEqual(len(new), 1000)
        self.assertLess(took, 5.0)
        self.assertEqual(names.ref("t0101-000999-x"), "P50.T19")

    def test_names_backfill_cli(self):
        self.legacy()
        env = dict(os.environ, CCBRIDGE_HOME=str(self.home), PYTHONPATH=str(ROOT))
        for v in ("CLAUDECODE", "BEACON_RUN", "BEACON_WATCHDOG"):
            env.pop(v, None)
        detach = [sys.executable, "-S", str(ROOT / "tests" / "detach.py")]      # no Claude Code above it (P12)
        run = lambda *a: subprocess.run([*detach, sys.executable, "-m", "ccbridge", "names", "backfill", *a],  # noqa
                                        env=env, capture_output=True, text=True, timeout=60, cwd=str(self.tmp))
        p = run("--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("would number 8", p.stdout)
        self.assertFalse(names_store.path().exists())
        p = run()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("numbered 8", p.stdout)
        self.assertIn("ccbridge P1 · T1", p.stdout)
        self.assertIn("numbered 0", run().stdout)


if __name__ == "__main__":
    unittest.main()
