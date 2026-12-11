# -*- coding: utf-8 -*-
"""The arbiter on job slots and holds: `tick` starts queued tasks in `resources.arbiter_order` (each start still
checked under the start lock), `resources.blockers` lets a task take R only when nobody ahead of it in that order
waits for R, nothing running is ever stopped, `board` / `resources` say why a task waits, `arbiter=fifo` is the old
queued-first-first order."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import R, ResBase  # noqa: E402

from ccbridge import config, jobs, resources, tasks  # noqa: E402
from ccbridge import orch_board  # noqa: E402

WORDS = "Ve: this plan goes first, it blocks the release"


class ArbiterBase(ResBase):
    def plan(self, level=None):
        ck = self.tmp / f"plan{self.n}.md"
        ck.write_text("# A plan\n- [ ] P1 step\n")
        before = {t.id for t in tasks.all_tasks()}
        self.cc("plan", "new", "--title", "A plan", "--checklist", str(ck), "--workdir", str(self.dir()))
        p = [t for t in tasks.all_tasks() if t.id not in before][0]
        if level:
            self.cc("plan", "priority", p.id, level, "--ve-words", WORDS)
        return p

    def runner(self, name):
        """A task with no hold whose job runs until release(name): it fills the one job slot."""
        t, p = self.task(env={"FAKE_BEACON_WAIT_FILE": self.go(name)})
        self.assertEqual(t.status(), "running", p.stdout)
        return t

    def row(self, board, t):
        return [ln for ln in board.splitlines() if ln.strip().startswith(orch_board.named(t.id) + " ")][0]


class TestArbiterSlots(ArbiterBase):
    def setUp(self):
        super().setUp()
        self.cc("config", "max_parallel=1")

    def slot_race(self, fifo):
        if fifo:
            self.cc("config", "arbiter=fifo")
        hi = self.plan("high")
        a = self.runner("a")
        n1, p = self.task()
        self.assertEqual(n1.status(), "queued", p.stdout)
        h1, p = self.task("--plan", hi.id)
        self.assertEqual(h1.status(), "queued", p.stdout)
        board = self.cc("board").stdout
        self.release("a")
        self.wait_job(a)
        out = self.tick(extra_env={"FAKE_BEACON_WAIT_FILE": self.go("next")}).stdout
        return n1, h1, board, out

    def test_arbiter_tick_starts_the_high_priority_task_first(self):
        n1, h1, board, out = self.slot_race(fifo=False)
        self.assertIn(f"started queued task {orch_board.named(h1.id)} (", out)
        self.assertNotIn(f"started queued task {orch_board.named(n1.id)} (", out)
        self.assertEqual(tasks.resolve(n1.id).status(), "queued")
        # the board said why n1 waits: who is ahead, its level, when aging lifts n1
        self.assertIn(f"behind {h1.id} (high); normal -> high in 30 min", self.row(board, n1))
        self.assertIn("prio high", self.row(board, h1))
        self.assertNotIn("behind", self.row(board, h1))
        self.release("next")

    def test_arbiter_fifo_kill_switch_starts_the_older_task_first(self):
        n1, h1, board, out = self.slot_race(fifo=True)
        self.assertIn(f"started queued task {orch_board.named(n1.id)} (", out)
        self.assertNotIn(f"started queued task {orch_board.named(h1.id)} (", out)
        self.assertEqual(tasks.resolve(h1.id).status(), "queued")
        self.assertNotIn("behind", board)
        self.assertNotIn("-> high in", board)
        self.release("next")

    def test_arbiter_never_preempts_a_running_job(self):
        a = self.runner("a")
        hi = self.plan("high")
        h1, _ = self.task("--plan", hi.id)
        self.assertEqual(h1.status(), "queued")
        out = self.tick().stdout
        self.assertNotIn("started queued task", out)
        self.assertEqual(tasks.resolve(a.id).status(), "running")
        self.assertIn(a.last_job.meta.get("status"), jobs.ACTIVE)
        self.release("a")


class TestArbiterHolds(ArbiterBase):
    def test_arbiter_hold_goes_to_the_task_ahead_in_arbiter_order(self):
        a = self.holder("a")
        hi = self.plan("high")
        b, _ = self.task("--hold", R)                  # queued first, normal
        c, _ = self.task("--hold", R, "--plan", hi.id)  # queued later, high: ahead of b
        self.assertEqual((b.status(), c.status()), ("queued", "queued"))
        self.assertEqual([t.id for t in resources.queued_ordered()], [c.id, b.id])
        self.assertEqual(resources.blockers(b.id, [R], held={}), [(R, c.id, None)])
        self.assertEqual(resources.blockers(c.id, [R], held={}), [])
        board = self.cc("board").stdout                 # a live holder is named first
        self.assertIn(f"waiting for {R} (held by {a.id}", self.row(board, b))
        self.assertIn(f"waiting for {R} (held by {a.id}", self.row(board, c))
        self.release("a")
        self.wait_job(a)
        board = self.cc("board").stdout                 # R free: b waits behind c
        self.assertIn(f"waiting for {R}: behind {c.id} (high); normal -> high in 30 min", self.row(board, b))
        self.assertNotIn("waiting for", self.row(board, c))
        rep = self.cc("resources").stdout
        self.assertLess(rep.index(f"waiting: {c.id} ·"), rep.index(f"waiting: {b.id} ·"))
        self.assertIn(f"behind {c.id} (high); normal -> high in", rep)
        self.assertIn("resources free: `ccbridge tick` starts it", rep)
        out = self.tick(extra_env={"FAKE_BEACON_WAIT_FILE": self.go("c")}).stdout
        self.assertIn(f"started queued task {orch_board.named(c.id)} (", out)
        self.assertIn(f"still queued {orch_board.named(b.id)}", out)
        self.assertEqual(tasks.resolve(b.id).status(), "queued")
        self.release("c")

    def test_arbiter_fifo_hold_goes_to_the_older_waiter(self):
        self.cc("config", "arbiter=fifo")
        a = self.holder("a")
        hi = self.plan("high")
        b, _ = self.task("--hold", R)
        c, _ = self.task("--hold", R, "--plan", hi.id)
        self.assertEqual(resources.blockers(c.id, [R], held={}), [(R, b.id, None)])
        self.release("a")
        self.wait_job(a)
        self.assertIn(f"waiting for {R}: {b.id} queued earlier", self.row(self.cc("board").stdout, c))
        out = self.tick(extra_env={"FAKE_BEACON_WAIT_FILE": self.go("b")}).stdout
        self.assertIn(f"started queued task {orch_board.named(b.id)} (", out)
        self.assertEqual(tasks.resolve(c.id).status(), "queued")
        self.release("b")


class TestArbiterQueueOrder(ArbiterBase):
    """queued_view / queued_ordered over task.json alone (tasks queued by hand, no job)."""

    def queued(self, n, ts, owner=None):
        out = []
        for i in range(n):
            t = tasks.new_task(f"q{len(tasks.all_tasks())}", repo=str(self.dir()), workdir=str(self.tmp))
            t.update(status="queued", queued_ts=ts + i * 0.0, **({"owner": owner} if owner else {}))
            out.append(t)
        return out

    def test_arbiter_fifo_is_exactly_queued_oldest_first(self):
        now = time.time()
        a = self.queued(3, now - 100)           # equal queued_ts: ties by id, as before
        b = self.queued(1, now - 500)
        cfg = dict(config.load(), arbiter="fifo")
        old = [t.id for t in resources.queued_oldest_first()]
        self.assertEqual([t.id for t in resources.queued_ordered(cfg=cfg)], old)
        self.assertEqual(old[0], b[0].id)
        self.assertEqual(old[1:], sorted(t.id for t in a))
        self.assertEqual(resources.queued_view(cfg=cfg)[1], {})
        # priority mode, all normal, no owner: the same order (FIFO among equals)
        self.assertEqual([t.id for t in resources.queued_ordered(cfg=config.load())], old)

    def test_arbiter_b30_default_fifo_across_owners(self):
        now = time.time()
        a1, a2 = self.queued(2, now - 60, owner="orch-a")
        b1, = self.queued(1, now - 30, owner="orch-b")
        order = [t.id for t in resources.queued_ordered(cfg=config.load(), now=now)]
        self.assertEqual(order, sorted([a1.id, a2.id]) + [b1.id])        # equal queued_ts: ties by id

    def test_arbiter_priority_rr_round_robin_across_owners(self):
        now = time.time()
        a1, a2 = self.queued(2, now - 60, owner="orch-a")
        b1, = self.queued(1, now - 30, owner="orch-b")
        order = [t.id for t in resources.queued_ordered(cfg=dict(config.load(), arbiter="priority_rr"), now=now)]
        self.assertEqual(order, [a1.id, b1.id, a2.id])

    def test_arbiter_aging_lifts_a_low_task(self):
        now = time.time()
        lo = self.plan("low")
        old, = self.queued(1, now - 61 * 60)
        old.update(plan=lo.id)
        new, = self.queued(1, now - 5)
        cfg = config.load()
        order, info = resources.queued_view(cfg=cfg, now=now)
        self.assertEqual([t.id for t in order], [old.id, new.id])      # low + 2 levels after 60 min: high
        self.assertEqual(info[old.id]["level"], "high")
        old.update(queued_ts=now - 10 * 60)
        order, info = resources.queued_view(cfg=cfg, now=now)
        self.assertEqual([t.id for t in order], [new.id, old.id])
        self.assertEqual(info[old.id]["level"], "low")
        self.assertEqual(resources.explain(old.id, [], info, cfg, now), "low -> normal in 20 min")


class TestWebReasonsFollowArbiter(ArbiterBase):
    """F1: the board server's runs.json reasons (`webruns.queued_reasons`) explain hold waits in the arbiter's
    order, like `resources` / `board`; arbiter fifo keeps the queued-first-first text."""
    def recs(self, now):
        def rec(tid, d, status):
            return {"id": tid, "d": d, "status": status, "meta": None, "jst": None, "jid": None}
        return [rec("plan-hi", {"mode": "plan", "priority": "high", "created_ts": now - 100}, "plan"),
                rec("t-n", {"holds": ["ollama"], "queued_ts": now - 20, "created_ts": now - 20}, "queued"),
                rec("t-h", {"holds": ["ollama"], "queued_ts": now - 10, "created_ts": now - 10, "plan": "plan-hi"},
                    "queued")]

    def test_priority_puts_the_high_task_first(self):
        from ccbridge import webruns
        now = time.time()
        out = webruns.queued_reasons(self.recs(now), dict(config.DEFAULTS, arbiter="priority"), now)
        self.assertIsNone(out["t-h"])
        self.assertEqual(out["t-n"], "waiting for ollama: behind t-h (high); normal -> high in 30 min")

    def test_fifo_keeps_queued_first_first(self):
        from ccbridge import webruns
        now = time.time()
        out = webruns.queued_reasons(self.recs(now), dict(config.DEFAULTS, arbiter="fifo"), now)
        self.assertIsNone(out["t-n"])
        self.assertEqual(out["t-h"], "waiting for ollama: t-n queued earlier")


if __name__ == "__main__":
    unittest.main()
