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
from ccbridge import cli, cli_watch, eureka_store, jobs, orch_reqtasks, orchestrator, tasks  # noqa: E402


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


def put_req(rid, state="submitted", repo="/nowhere/repo", **more):
    doc = dict({"id": rid, "repo": repo, "state": state, "created": jobs.now_iso(), "updated": jobs.now_iso(),
                "ack": None, "input": [], "tasks": [], "blocks": []}, **more)
    d = eureka_store.req_dir(rid)
    d.mkdir(parents=True, exist_ok=True)
    jobs.write_json(d / "req.json", doc)


def pane_item(repo, pane):
    sig = f"pane:stuck:k:{pane}:1.000"
    return {"id": f"pane:k:{pane}", "kind": "pane", "status": "stuck", "repo": repo, "attention": "", "signals": [sig],
            "waits_for_finish": False, "lines": {sig: f"pane {pane} of {os.path.basename(repo)}: stuck"}}


CLOSED = "watch: every watched REQ is acked or canceled"


class TestWatchReq(Base):
    ASKED = [{"question": "which set?", "answer": None}]

    def test_watch_req_only_those_reqs_and_no_task_or_merge_items(self):
        old = "2020-01-01T00:00:00+0000"
        put_req("REQ-1", "completed", verdict="reject")
        put_req("REQ-2", "input_required", input=self.ASKED)
        put_req("REQ-3", "completed", verdict="adopt")              # not watched
        put_req("REQ-4", created=old, updated=old)                  # no pane for years
        put_req("REQ-5", repo="/other/repo", created=old)           # untaken: its pane runs, nothing worked there
        merge = {"id": "t9", "kind": "merge", "signals": ["merge:1"], "lines": {"merge:1": "t9: merge_done"}}
        others = [item("t1", ["q:Q1"]), merge, item("audit-followup:k", ["audit:x"], "audit follow-up")]
        with mock.patch.object(orch_reqtasks, "pane_alive", side_effect=lambda repo, owner=None, ran=False: repo == "/other/repo"):
            rc, out, calls = self.run_watch([others, []], req_ids={"REQ-1", "REQ-2", "REQ-4", "REQ-5"})
        self.assertEqual((rc, len(calls)), (0, 2))                  # still open: the rounds ran out
        self.assertEqual([x.split(": ")[:2] for x in out],
                         [["REQ-1", "req_done"], ["REQ-2", "req_input"], ["REQ-4", "req_nopane"],
                          ["REQ-5", "req_untaken"]], out)

    def test_watch_req_budget_line(self):
        put_req("REQ-1", "working", tasks=["t0"])
        put_req("REQ-2", "working", tasks=["t0"])
        with mock.patch.object(orch_reqtasks, "exhausted", return_value=True):
            _, out, _ = self.run_watch([[]], req_ids={"REQ-2"})
        self.assertEqual([x.split(": ")[:2] for x in out], [["REQ-2", "req_budget_exhausted"]], out)

    def test_watch_req_ends_once_every_one_is_acked_or_canceled(self):
        put_req("REQ-1", "completed", verdict="reject")
        put_req("REQ-2", "working")
        steps = [lambda: None,
                 lambda: put_req("REQ-1", "completed", verdict="reject", ack={"none": True}),
                 lambda: put_req("REQ-2", "failed"),            # failed, not acked: req_done, watch goes on
                 lambda: put_req("REQ-2", "canceled")]
        out = []

        def sleep(_s):
            steps.pop(0)()
        steps.pop(0)
        with mock.patch.object(orchestrator, "tick_items", return_value=("", [])) as tick:
            rc = cli_watch.watch({}, req_ids={"REQ-1", "REQ-2"}, interval=0, rounds=10, out=out.append, sleep=sleep)
        self.assertEqual((rc, tick.call_count), (0, 4))
        self.assertEqual(out[-1], CLOSED)
        self.assertEqual([x.split(":")[0] for x in out[:-1]], ["REQ-1", "REQ-2", "REQ-2"], out)
        self.assertEqual(out.count(CLOSED), 1)

    def test_watch_req_unknown_id_exit_2_before_the_first_round(self):
        put_req("REQ-1")
        with mock.patch.object(orchestrator, "tick_items", return_value=("", [])) as tick:
            for bad in ("REQ-9", "nope", "-x", " "):
                self.assertEqual(cli.main(["watch", "--req", "REQ-1", f"--req={bad}", "--rounds", "1"]), 2, bad)
        tick.assert_not_called()

    def test_watch_req_cli_repeatable_and_short_ids(self):
        put_req("REQ-1", "canceled", ack={"none": True})
        put_req("REQ-2", "canceled", ack={"none": True})
        ns = cli.build_parser().parse_args(["watch", "--req", "REQ-1", "--req", "2"])
        self.assertEqual(ns.req, ["REQ-1", "2"])
        with mock.patch.object(cli_watch, "watch", return_value=0) as watch:
            self.assertEqual(cli.main(["watch", "--req", "req-1", "--req", "2"]), 0)
        self.assertEqual(watch.call_args.kwargs["req_ids"], {"REQ-1", "REQ-2"})

    def test_watch_req_with_task_ends_only_when_both_are_over(self):
        t1 = tasks.new_task("one", repo="/the/repo")
        put_req("REQ-1", "working", repo="/the/repo")
        put_req("REQ-2", "completed", repo="/the/repo", verdict="adopt")     # the task's repo, not watched
        jobs.write_json(t1.p("task.json"), dict(t1.data, status="done"))
        rc, out, calls = self.run_watch([[item(t1.id, ["q:Q1"]), item("t-other", ["q:Q1"])], []],
                                        task_ids={t1.id}, req_ids={"REQ-1"}, rounds=2)
        self.assertEqual((rc, len(calls)), (0, 2))                           # the REQ is open: no early exit
        self.assertEqual(out, [f"{t1.id}: open question Q1: `ccbridge questions {t1.id}`", f"{t1.id}: task done"])
        put_req("REQ-1", "canceled", repo="/the/repo", ack={"none": True})
        rc, out, calls = self.run_watch([[]], task_ids={t1.id}, req_ids={"REQ-1"}, rounds=5)
        self.assertEqual((rc, len(calls)), (0, 1))
        self.assertEqual(out, [f"{t1.id}: task done",
                               "watch: every watched task is finished and every watched REQ is acked or canceled"])

    def test_watch_req_stuck_eureka_pane_of_its_open_repo(self):
        put_req("REQ-1", "working", repo="/the/repo")
        put_req("REQ-2", "completed", repo="/done/repo", verdict="reject")
        panes = [pane_item("/the/repo", 7), pane_item("/the/repo", 1), pane_item("/done/repo", 7),
                 pane_item("/other/repo", 7)]
        _, out, _ = self.run_watch([panes], req_ids={"REQ-1", "REQ-2"})
        self.assertEqual([x for x in out if x.startswith("pane")], ["pane 7 of repo: stuck"], out)


if __name__ == "__main__":
    unittest.main()
