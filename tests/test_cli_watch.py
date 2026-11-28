# -*- coding: utf-8 -*-
"""`ccbridge watch` (`cli_watch`): one compact line per event that needs the orchestrator, nothing while nothing
happens, never the same event twice in a run, `--task` / `--plan` filters, queued tasks started through
`orchestrator.tick_items` (like `tick`), exit once every watched task is finished. Hermetic: scratch CCBRIDGE_HOME."""
import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import cli, cli_watch, jobs, orchestrator, tasks  # noqa: E402


def item(tid, signals, attention="", status="running", wff=False):
    return {"id": tid, "status": status, "attention": attention, "signals": list(signals), "waits_for_finish": wff}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.envp = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(Path(self.tmp.name) / "ccb")})
        self.envp.start()
        for var in ("CLAUDECODE", "BEACON_WATCHDOG"):
            os.environ.pop(var, None)

    def tearDown(self):
        self.envp.stop()
        self.tmp.cleanup()

    def run_watch(self, rounds_items, **kw):
        """Run watch over scripted tick rounds; -> (printed lines, tick calls)."""
        out, script = [], list(rounds_items)
        calls = []

        def tick(cfg, window=True):
            calls.append(window)
            return "board", script.pop(0) if script else []
        with mock.patch.object(orchestrator, "tick_items", side_effect=tick):
            rc = cli_watch.watch({}, kw.pop("task_ids", ()), kw.pop("plan_ids", ()), interval=0,
                                 rounds=kw.pop("rounds", len(rounds_items)), out=out.append, sleep=lambda s: None,
                                 **kw)
        return rc, out, calls


class TestWatchEvents(Base):
    def test_watch_events_one_line_each_never_repeated(self):
        q = item("t1", ["q:Q1"], "1 open question(s): `ccbridge questions t1` then `ccbridge answer`")
        rounds = [[q], [q], [q, item("t1", ["q:Q1", "v:P2"], "1 candidate(s) to verify")], [], []]
        rc, out, calls = self.run_watch(rounds)
        self.assertEqual(rc, 0)
        self.assertEqual(out, ["t1: open question Q1: `ccbridge questions t1`",
                               "t1: candidate P2 to verify: `ccbridge verify t1 P2 --accept|--reject`"])
        self.assertEqual(len(calls), 5)                 # tick_items every round: queued tasks start like `tick`

    def test_watch_events_silent_while_nothing_happens(self):
        rc, out, _ = self.run_watch([[], [], [], [item("t1", ["state:queued:None:"], "waiting for a free slot")]])
        self.assertEqual(out, [])

    def test_watch_events_kinds(self):
        rounds = [[
            item("a", ["p:P4"], "1 proposed problem(s) to review (P4): ..."),
            item("b", ["state:needs_orchestrator:j1:"], "job ended (end_turn): read `ccbridge digest j1`, then ...",
                 status="needs_orchestrator"),
            item("c", ["state:needs_orchestrator:j2:"], "stalled (lighthouse_dry): act as the lighthouse: ...",
                 status="needs_orchestrator"),
            item("d", ["state:review:j3:"], "all problems settled: ...", status="review", wff=True),
            item("e", ["started:j9"], "started job j9 (it was waiting for kali)"),
            item("f", ["state:failed_to_start:None:boom"], "failed to start: boom", status="failed_to_start"),
        ]]
        _, out, _ = self.run_watch(rounds)
        self.assertEqual(out, [
            "a: proposed problem P4: `ccbridge problems a` then accept|reject",
            "b: job ended / needs orchestrator: job ended (end_turn): `ccbridge task show b`",
            "c: stall: stalled (lighthouse_dry): `ccbridge task show c`",
            "d: done: all problems settled; check the work, then `ccbridge task finish d`",
            "e: started: started job j9 (it was waiting for kali)",
            "f: failed_to_start: failed to start: boom",
        ])
        for line in out:
            self.assertNotIn("\n", line)
            self.assertLessEqual(len(line), cli_watch.LINE_MAX)

    def test_watch_events_line_is_capped(self):
        line = cli_watch.event_line(item("t", ["state:x:j:e"], "x" * 1000 + "\nmore"), "state:x:j:e")
        self.assertEqual(len(line), cli_watch.LINE_MAX)
        self.assertNotIn("\n", line)

    def test_watch_events_filter_task_and_plan(self):
        plan = tasks.new_task("plan", mode="plan")
        t1 = tasks.new_task("one", plan=plan.id)
        t2 = tasks.new_task("two")
        r = [[item(t1.id, ["q:Q1"]), item(t2.id, ["q:Q2"]), item(plan.id, ["v:P1"])]]
        _, out, _ = self.run_watch(r, task_ids={t2.id})
        self.assertEqual([x.split(":")[0] for x in out], [t2.id])
        _, out, _ = self.run_watch(r, plan_ids={plan.id})
        self.assertEqual(sorted(x.split(":")[0] for x in out), sorted([t1.id, plan.id]))
        _, out, _ = self.run_watch(r)
        self.assertEqual(len(out), 3)

    def test_watch_events_task_done_exits(self):
        t1 = tasks.new_task("one")
        t2 = tasks.new_task("two")

        def finish(t):
            jobs.write_json(t.p("task.json"), dict(t.data, status="done"))
        rounds = [[item(t1.id, ["q:Q1"])], [], [], []]
        out, script = [], list(rounds)

        def tick(cfg, window=True):
            n = len(rounds) - len(script)
            if n == 1:
                finish(t1)
            if n == 2:
                finish(t2)
            return "", script.pop(0) if script else []
        with mock.patch.object(orchestrator, "tick_items", side_effect=tick):
            rc = cli_watch.watch({}, {t1.id, t2.id}, (), interval=0, rounds=10, out=out.append, sleep=lambda s: 0)
        self.assertEqual(rc, 0)
        self.assertEqual(out, [f"{t1.id}: open question Q1: `ccbridge questions {t1.id}`", f"{t1.id}: task done",
                               f"{t2.id}: task done", "watch: every watched task is finished"])

    def test_watch_plan_ends_when_its_tasks_are_done(self):
        plan = tasks.new_task("plan", mode="plan")
        t1 = tasks.new_task("one", plan=plan.id)
        jobs.write_json(t1.p("task.json"), dict(t1.data, status="done"))
        rc, out, _ = self.run_watch([[]], plan_ids={plan.id}, rounds=5)
        self.assertEqual(rc, 0)
        self.assertEqual(out, [f"{t1.id}: task done", "watch: every watched task is finished"])

    def test_watch_survives_a_failing_round(self):
        calls, out = [], []

        def tick(cfg, window=True):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("task.json being replaced")
            return "", [item("t1", ["q:Q1"])]
        with mock.patch.object(orchestrator, "tick_items", side_effect=tick):
            rc = cli_watch.watch({}, interval=0, rounds=3, out=out.append, sleep=lambda s: None)
        self.assertEqual((rc, len(calls)), (0, 3))
        self.assertEqual(out, ["watch: error: OSError: task.json being replaced",
                               "t1: open question Q1: `ccbridge questions t1`"])

    def test_watch_gives_up_after_error_max_rounds_in_a_row(self):
        out = []
        with mock.patch.object(orchestrator, "tick_items", side_effect=ValueError("bad")):
            rc = cli_watch.watch({}, interval=0, out=out.append, sleep=lambda s: None)
        self.assertEqual(rc, 1)
        self.assertEqual(len(out), cli_watch.ERROR_MAX + 1)
        self.assertIn("giving up", out[-1])

    def test_watch_events_real_tick_on_empty_home_is_silent(self):
        out = []
        rc = cli_watch.watch({"max_parallel": 4}, rounds=2, interval=0, out=out.append, sleep=lambda s: 0,
                             window=False)
        self.assertEqual((rc, out), (0, []))

    def test_watch_events_cli_parser_guard_and_reexport(self):
        self.assertIs(cli.cmd_watch, cli_watch.cmd_watch)
        ns = cli.build_parser().parse_args(["watch", "--task", "a", "--task", "b", "--plan", "p", "--no-window"])
        self.assertEqual((ns.task, ns.plan, ns.no_window, ns.interval), (["a", "b"], ["p"], True, 10))
        with mock.patch.dict(os.environ, {"BEACON_WATCHDOG": "1"}), \
                mock.patch.object(orchestrator, "tick_items") as tick:
            rc = cli.main(["watch", "--rounds", "1"])
        self.assertEqual(rc, 2)
        tick.assert_not_called()
        with mock.patch.object(orchestrator, "tick_items", return_value=("", [])) as tick:
            rc = cli_watch.cmd_watch(argparse.Namespace(task=None, plan=None, interval=0, rounds=1,
                                                        no_window=True))
        self.assertEqual(rc, 0)
        self.assertEqual(tick.call_args.kwargs, {"window": False})

    def test_watch_events_unknown_task_exit_2(self):
        with mock.patch.object(orchestrator, "tick_items", return_value=("", [])):
            self.assertEqual(cli.main(["watch", "--task", "nope-x", "--rounds", "1"]), 2)


if __name__ == "__main__":
    unittest.main()
