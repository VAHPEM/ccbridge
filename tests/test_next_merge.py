# -*- coding: utf-8 -*-
"""Into the merge queue by rule (`next_merge`, config `next_step` = `all`): the round, the process of its own, the marks
`hold_merge` / `allow_passing`, what the board says. Temporary repositories, a faked ledger, the fake suite of
test_merge_queue; `shadow` is in test_next_shadow.py."""
import fcntl
import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_args import GIVEN  # noqa: E402
import test_merge_rule as base  # noqa: E402
import test_merge_rule_queue as queue_base  # noqa: E402

from ccbridge import (cli_next, cli_parser, jobs, merge_checks, merge_gate, merge_marks, merge_rule, mergeq,  # noqa: E402
                      next_merge, next_step, orch_board, orch_merge, orch_problems, orchestrator, pause, repoid, reqbg_stopall, stopall,
                      stopall_bg, stopall_parts, stopall_safe, tasks, watch_round, workflow_file)
from ccbridge.orch_base import OperationFailed, OrchestratorError  # noqa: E402

# the detached process loads this before anything else: the ledger and the runner's start are the test's fakes there too
SITE = """import json, os
from ccbridge import merge_checks, merge_rule, mergeq, orch_problems
def state(cfg, t):
    return json.load(open(os.path.join(os.path.dirname(__file__), "states.json")))[t.id]
merge_rule.ledger_state = merge_checks.ledger_state = state
orch_problems._check_where = lambda cfg, t: (t.data["workdir"], 30)
mergeq.spawn = lambda name: 0
"""


class Died(BaseException):
    """The process ends here."""


class NextBase(queue_base.QueueBase):
    """`self.tick()`: one round. The check process runs in this process when `self.inline`, else it is only noted."""
    inline = True

    def write_cfg(self, **more):
        super().write_cfg(**dict({"next_step": self.switch}, **more))

    def setUp(self):
        super().setUp()
        next_step._SEEN.clear()
        self.began = []
        for p in (mock.patch.object(next_step, "ledger_state", side_effect=lambda cfg, t: self.states[t.id]),
                  mock.patch.object(merge_marks, "ledger_state", side_effect=lambda cfg, t: self.states[t.id]),
                  mock.patch.object(orch_merge.orch_owner, "refuse_not_owner"),
                  mock.patch.object(orch_merge.orch_owner, "effective_owner", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def start_check(self, t, key, fd):
        self.began.append((t.id, key))
        if self.inline:
            self.go(t, key)

    def go(self, t, key):
        return next_merge.main([t.id, key])

    def tick(self):
        next_step._SEEN.clear()
        with mock.patch.object(next_merge, "_spawn", side_effect=self.start_check):
            return next_step.run(self.cfg, window=False)

    def queued(self):
        return [e["task"] for e in self.queue()]

    def book(self, t):
        return tasks.resolve(t.id).read("decisions.md")

    def board(self, t):
        t = tasks.resolve(t.id)
        return next_step.say(self.cfg, t, dict(self.states[t.id], status=t.status()), tasks.all_tasks())

    def step(self, t):
        got = [r for r in next_step.records(tasks.resolve(t.id).data) if r["key"].startswith(("merge:", "shadow:"))]
        return got[-1] if got else None

    def later(self):
        """The next whole second: a decision of this one still counts as "since the checks" (the book has no finer time)."""
        time.sleep(1.01 - time.time() % 1)

    def until(self, what, seconds=60):
        end = time.time() + seconds
        while not what():
            self.assertLess(time.time(), end, "it did not happen in time")
            time.sleep(0.05)


class TestIntoTheQueue(NextBase):
    def real(self, t, cmd):
        """A tick with a real detached process, whose check is `cmd`. -> the tick's text"""
        site = self.tmp / "site"
        site.mkdir(exist_ok=True)
        (site / "sitecustomize.py").write_text(SITE)
        self.states[t.id]["problems"][0]["verify_cmd"] = cmd
        (site / "states.json").write_text(json.dumps(self.states))
        next_step._SEEN.clear()
        with mock.patch.dict(os.environ, PYTHONPATH=str(site)):
            return orch_board.tick_items(self.cfg, window=False)[0]

    def test_clean_review_merges_end_to_end(self):
        """From a tick to a moved main; the checks run in a real detached process, outside the tick and every lock."""
        t = self.ready("a")
        t.update(low_left={"r0": 2})
        text = self.real(t, f"touch {self.tmp}/began; while [ ! -e {self.tmp}/go ]; do sleep 0.05; done")
        self.assertIn("by rule: its checks run again, then it goes into the merge queue", text)
        self.until(lambda: (self.tmp / "began").exists())
        self.assertTrue(next_merge.running(t))
        self.assertEqual(self.queued(), [])                             # not before the checks passed
        with next_step._rule_lock([t]) as free:
            self.assertTrue(free)                                       # no lock is held while they run
        self.assertEqual((self.tick(), self.began), ([], []))           # and nothing starts twice
        self.assertIn("goes into the merge queue by rule: its checks run again now", self.board(t))
        (self.tmp / "go").touch()
        self.until(lambda: not next_merge.running(t))
        self.assertEqual(self.queued(), [t.id], t.p("merge-checks.log").read_text())
        self.assertTrue(self.queue()[0]["rule"]["tree"])
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual(self.states_of(t), ["done"], self.results())
        self.assertIn("a.py", self.main_files())
        self.assertEqual(tasks.resolve(t.id).status(), "done")
        self.assertIn("Low-findings-left: 2 low findings left", base.git("log", "-3", "--format=%B", "main", cwd=self.repo))
        self.assertEqual(self.book(t).count("by rule: merge enqueue"), 1)

    def test_clean_review_merges_once(self):
        t = self.ready("a")
        for _ in range(3):
            self.tick()
        self.assertEqual((len(self.began), self.queued(), self.book(t).count("merge enqueue")), (1, [t.id], 1))
        self.run_queue()
        self.assertEqual((self.states_of(t), self.tick(), len(self.began)), (["done"], [], 1))

    def test_clean_review_merges_once_across_restart(self):
        """The process dies before or after any of its writes: another one finishes the step, the queue gets one entry."""
        real, cuts = next_step._put, 0
        for cut in range(6):
            t, calls = self.ready(f"t{cut}"), []

            def put(t_, key, **f):
                calls.append(f)
                here = len(calls) == cut // 2 + 1
                if here and cut % 2 == 0:
                    raise Died()
                real(t_, key, **f)
                if here:
                    raise Died()
            with mock.patch.object(next_step, "_put", side_effect=put):
                try:
                    self.tick()
                except Died:
                    cuts += 1
            for _ in range(3):
                self.tick()
            self.assertEqual(self.queued(), [t.id], cut)
            self.assertEqual(self.book(t).count("merge enqueue"), 1, cut)
            self.assertIn("in the merge queue by rule", next_merge.said(self.cfg, tasks.resolve(t.id)), cut)
            mergeq.update("proj", lambda st: st["queue"].clear())
            t.update(status="abandoned")
        self.assertEqual(cuts, 6)               # started, passed, over: each before and after

    def test_clean_review_merges_once_across_restart_in_the_enqueue(self):
        """The entry is in the queue and the process dies before it could say so, also when a batch refused it meanwhile."""
        for ran in (False, True):
            t = self.ready(f"m{int(ran)}")
            with mock.patch.object(mergeq, "ensure_runner", side_effect=Died), self.assertRaises(Died):
                self.tick()
            self.assertIsNone(self.step(t).get("text"))
            if ran:
                self.put(t, "late.py", "x = 1\n")
                self.run_queue()
                self.assertEqual(self.states_of(t), ["refused"])
                os.unlink(os.path.join(t.data["workdir"], "late.py"))
            self.go(t, self.step(t)["key"])
            self.assertEqual((self.step(t)["text"], self.book(t).count("merge enqueue")), ("queued for the merge", 1))
            self.assertEqual(self.queued(), [] if ran else [t.id])
            mergeq.update("proj", lambda st: st["queue"].clear())
            t.update(status="abandoned")

    def test_clean_review_merges_a_step_that_never_speaks_ends(self):
        self.inline = False
        t = self.ready("a")
        for _ in range(next_merge.STARTS + 2):
            self.tick()
        self.assertEqual(len(self.began), next_merge.STARTS)
        self.assertIn(f"ended {next_merge.STARTS} times without a result", self.step(t)["text"])
        self.assertEqual(self.queued(), [])

    def test_clean_review_merges_checks_red_stays_out(self):
        t = self.ready("a")
        self.states[t.id]["problems"][0]["verify_cmd"] = "echo broken; exit 3"
        for _ in range(3):
            self.tick()
        self.assertEqual((self.queued(), len(self.began)), ([], 1))
        self.assertIn("the check of P1 fails when it runs again (exit 3: broken)", self.step(t)["text"])
        self.assertIn("waits for its orchestrator: not put into the merge queue: the check of P1 fails", self.board(t))
        self.assertIn("left to the orchestrator", self.book(t))

    def test_clean_review_merges_refused_until_decided(self):
        t = self.ready("a")
        flag = self.tmp / "repaired"            # outside the ledger: what the rule reads stays the same
        self.states[t.id]["problems"][0]["verify_cmd"] = f"test -e {flag}"
        self.tick()
        flag.touch()
        self.tick()                             # nobody said anything: still refused
        self.assertEqual((self.queued(), len(self.began)), ([], 1))
        tasks.resolve(t.id).log_decision("set verify", "P1", "looked at it again", "why")
        self.later()
        self.tick()
        self.assertEqual((self.queued(), len(self.began)), ([t.id], 2))

    def test_clean_review_merges_red_suite_is_not_queued_again(self):
        t = self.ready("a", {"fail_a.txt": "a\n"})
        self.tick()
        self.assertEqual(self.queued(), [t.id])
        self.run_queue()
        self.assertNotEqual(self.states_of(t), ["done"])
        for _ in range(2):
            self.tick()
        self.assertEqual((self.queued(), [k.split(":")[0] for _t, k in self.began]), ([], ["merge", "back"]))
        self.assertIn("waits for its orchestrator: red in the merge queue, not surely its fault", self.board(t))

    def test_clean_review_merges_never_a_refused_check_as_by_hand(self):
        t = self.ready("a")
        for rule in (None, {}, {"tree": "x"}, "yes"):
            with self.assertRaisesRegex(OrchestratorError, "by rule without the work its checks passed on"):
                orch_merge.enqueue(t, self.cfg, rule=rule)
        self.assertEqual(self.queued(), [])
        orch_merge.enqueue(t, self.cfg)
        self.assertNotIn("rule", self.queue()[0])

    def test_clean_review_merges_two_at_a_time(self):
        """Two check runs on the machine, and none while a job waits for a slot."""
        ts, held = [self.ready(x) for x in "abc"], {}
        self.addCleanup(lambda: [os.close(fd) for fd in held.values()])
        self.start_check = lambda t, key, fd: held.update({t.id: os.dup(fd)})
        waiting = self.task("w", {"w.txt": "w\n"})
        waiting.update(status="queued")
        self.assertEqual((self.tick(), held), ([], {}))
        waiting.update(waiting_for="mac-desktop")                       # it waits for a machine, not for the CPU
        self.tick()
        self.tick()
        self.assertEqual(len(held), next_merge.SLOTS)
        self.assertTrue(all(next_merge.running(tasks.resolve(x)) for x in held))
        first = next(iter(held))
        os.close(held.pop(first))
        self.assertFalse(next_merge.running(tasks.resolve(first)))
        tasks.resolve(first).update(status="abandoned")
        self.tick()
        self.assertEqual({first, *held}, {t.id for t in ts})

    def test_clean_review_merges_by_hand_wins(self):
        t = self.ready("a")
        with next_step.by_hand(t):
            self.assertEqual((self.tick(), self.began), ([], []))
        orchestrator.merge_enqueue(tasks.resolve(t.id), self.cfg, message="Mine")
        self.tick()
        self.assertEqual(([(e["task"], e.get("rule")) for e in self.queue()], self.began), ([(t.id, None)], []))

    def test_clean_review_merges_by_hand_wins_during_the_checks(self):
        t, real = self.ready("a"), merge_checks.run_again

        def run(cfg, t_):
            got = real(cfg, t_)
            orchestrator.merge_hold(tasks.resolve(t.id), why="wait for the other one")
            return got
        with mock.patch.object(merge_checks, "run_again", side_effect=run):
            self.tick()
        self.assertEqual((len(self.began), self.queued()), (1, []))

    def test_clean_review_merges_by_hand_wins_dequeue(self):
        t = self.ready("a")
        self.tick()
        orch_merge.dequeue(tasks.resolve(t.id), why="not yet")
        self.assertIn("waits for its orchestrator: it is marked to wait before its merge", " ".join(self.tick()))
        self.assertEqual((self.tick(), self.queued(), len(self.began)), ([], [], 1))

    def test_clean_review_merges_a_running_command_is_no_lasting_reason(self):
        t = self.ready("a")
        with mock.patch.object(merge_rule, "why_not", return_value=next_merge.MOMENT[0]):
            self.assertEqual(self.tick(), [])
        self.tick()
        self.assertEqual(self.queued(), [t.id])

    def test_clean_review_merges_paused(self):
        t = self.ready("a")
        for p in (mock.patch.object(next_step.pause, "line", return_value="ccbridge is paused"),
                  mock.patch.object(stopall, "stopped", return_value=True)):
            with p:
                self.assertEqual((self.tick(), self.began), ([], []))
        self.inline = False
        self.tick()
        for _ in range(next_merge.STARTS + 1):          # a pause while the checks run is no fault of the step
            with mock.patch.object(next_step.pause, "line", return_value="ccbridge is paused"):
                self.go(t, self.began[0][1])
            self.assertEqual((self.queued(), self.step(t).get("text")), ([], None))
            self.tick()
        self.go(t, self.began[0][1])
        self.assertEqual(self.queued(), [t.id])

    def test_clean_review_merges_once_two_panes(self):
        """Another pane's whole look falls between this one's look and its start: one process. And a process that finds its step
        over when it has the lock leaves it alone, also when the queue took the task and gave it back meanwhile."""
        self.inline, fds = False, []
        self.addCleanup(lambda: [os.close(fd) for fd in fds])
        t, room, other = self.ready("a", {"fail_a.txt": "a\n"}), next_merge._no_room, []
        self.start_check = lambda t_, key, fd: (self.began.append((t_.id, key)), fds.append(os.dup(fd)))

        def between(ts):
            if not other:
                other.append(1)
                next_merge.turn(self.cfg, tasks.resolve(t.id), tasks.all_tasks())
            return room(ts)
        with mock.patch.object(next_merge, "_no_room", side_effect=between):
            self.tick()
        self.assertEqual((len(other), len(self.began), self.step(t)["n"]), (1, 1, 1))
        key, again, nested = self.began[0][1], merge_checks.run_again, []

        def run(cfg, t_):
            got = again(cfg, t_)
            if not nested:
                nested.append(1)
                self.go(t, key)
                self.assertEqual(self.queued(), [t.id])
                self.run_queue()
            return got
        with mock.patch.object(merge_checks, "run_again", side_effect=run):
            self.go(t, key)
        self.assertEqual((self.queued(), self.step(t)["text"]), ([], "queued for the merge"))
        self.assertEqual(self.book(t).count("by rule: merge enqueue"), 1)

    def test_clean_review_merges_paused_in_the_enqueue(self):
        """A Pause, or a command by hand that waits, begins while the queue's own checks run: not over."""
        for mode in ("all", "shadow"):
            self.switch = mode
            self.write_cfg()
            for name in ("pause", "hand"):
                t, real, undo = self.ready(f"{mode}{name}"), orch_merge.refuse_conflict, []

                def conflict(t_, *a):
                    if not undo and name == "pause":
                        p = mock.patch.object(next_step.pause, "line", return_value="ccbridge is paused")
                        p.start()
                        undo.append(p.stop)
                    elif not undo:
                        fd = next_step._open(t_, "step.want")
                        fcntl.flock(fd, fcntl.LOCK_SH)
                        undo.append(lambda: os.close(fd))
                    return real(t_, *a)
                with mock.patch.object(orch_merge, "refuse_conflict", side_effect=conflict):
                    self.tick()
                self.assertEqual((len(undo), self.queued(), self.step(t).get("text")), (1, [], None))
                undo[0]()
                with mock.patch.object(merge_checks, "run_again", side_effect=AssertionError):      # they passed already
                    self.tick()
                self.assertEqual(self.queued(), [t.id] if mode == "all" else [])
                self.assertEqual(self.step(t)["ok"], True)
                mergeq.update("proj", lambda st: st["queue"].clear())
                t.update(status="abandoned")

    def test_clean_review_merges_a_failed_look_in_the_step_is_tried_again(self):
        for lasts in (False, True):
            t, real = self.ready(f"l{int(lasts)}"), merge_checks.run_again
            self.began.clear()
            got = [(None, f"{merge_checks.FAILED} (OSError: gone)")]
            with mock.patch.object(merge_checks, "run_again", side_effect=lambda *a: got[0] if lasts or len(self.began) < 2
                                   else real(*a)):
                for _ in range(next_merge.STARTS + 2):
                    self.tick()
            self.assertEqual(len(self.began), next_merge.STARTS if lasts else 2)
            self.assertEqual(self.queued(), [] if lasts else [t.id])
            if lasts:
                self.assertIn("could not run again (OSError: gone)", self.step(t)["text"])
            mergeq.update("proj", lambda st: st["queue"].clear())
            t.update(status="abandoned")

    def test_clean_review_merges_wiring_edit_is_news(self):
        """What finish commits and the review's tree leaves out: new, changed, staged and committed."""
        self.inline = False
        t = self.ready("a")
        wd = t.data["workdir"]
        self.tick()
        self.put(t, ".claude/x.md", "hello\n")
        self.go(t, self.began[0][1])
        for _ in range(3):
            self.tick()
        self.assertEqual((len(self.began), self.queued()), (1, []))
        self.assertIn("waits for its orchestrator: it changes a file on a risk path: .claude/x.md", self.board(t))

        def now():
            return next_merge._inputs(self.cfg, tasks.resolve(t.id), [], {})
        seen = [now()]
        self.assertEqual(now(), seen[0])
        for step in (lambda: self.put(t, ".claude/x.md", "other text\n"), lambda: base.git("add", "-f", ".claude/x.md", cwd=wd),
                     lambda: base.git("commit", "-q", "-m", "x", cwd=wd), lambda: self.put(t, "AGENTS.md", "x\n")):
            step()
            seen.append(now())
        self.assertEqual(len(set(seen)), len(seen))

    def test_clean_review_merges_finish_exclude_edit_is_news(self):
        """Tracked files in a `finish_exclude` folder are committed by a finish: an edit there, and its end, are news."""
        (self.repo / "notes").mkdir()
        (self.repo / "notes/n.txt").write_text("1\n")
        base.git("add", "-A", cwd=self.repo)
        base.git("commit", "-qm", "n", cwd=self.repo)
        self.write_cfg(finish_exclude=["notes/", "/", "gone.md"])
        t = self.ready("a")
        self.put(t, "notes/n.txt", "changed\n")
        self.tick()
        self.assertIn("is not what review", self.board(t))
        self.put(t, "notes/n.txt", "1\n")
        self.tick()
        self.assertEqual(self.queued(), [t.id])

    def test_clean_review_merges_other_work_drops_the_kept_answer(self):
        """The process finds another key than the round's: the next round asks again, and never starts one for ever."""
        self.inline = False
        t = self.ready("a")
        self.tick()
        with mock.patch.object(next_merge, "_key", return_value="merge:other"):
            self.go(t, self.began[0][1])
        self.assertEqual(tasks.resolve(t.id).data[next_merge.ANSWER]["inputs"], "")
        self.assertEqual(self.step(t)["n"], 1)
        with mock.patch.object(merge_rule, "why_not", side_effect=merge_rule.why_not) as asked:
            self.tick()
        self.assertEqual(asked.call_count, 1)

    def test_clean_review_merges_process_refuses_a_worker(self):
        self.inline = False
        t = self.ready("a")
        self.tick()
        key = self.began[0][1]
        next_step._put(t, key, rule=merge_checks.run_again(self.cfg, t)[0])
        was = tasks.resolve(t.id).data
        with mock.patch.dict(os.environ, {"CCBRIDGE_KILL_TAG": "job:x"}), self.assertRaisesRegex(OrchestratorError, "refused"):
            self.go(t, key)
        self.assertEqual((tasks.resolve(t.id).data, self.queued()), (was, []))
        self.go(t, key)
        self.assertEqual(self.queued(), [t.id])

    def test_clean_review_merges_new_code_asks_again(self):
        t = self.ready("a")
        with mock.patch.object(merge_rule, "MERGE_RISK", ("a.py",)):
            self.tick()
            self.assertIn("risk path", self.board(t))
        self.tick()
        self.assertEqual(self.queued(), [])                     # the same code: the answer is kept
        copy = self.tmp / "merge_rule.py"
        copy.write_bytes(Path(merge_rule.__file__).read_bytes() + b"\n# the updated code\n")
        was = next_merge.CODE
        with mock.patch.object(merge_rule, "__file__", str(copy)):
            new = next_merge._code()
        self.assertNotEqual(new, was)
        with mock.patch.object(next_merge, "CODE", new):
            self.tick()
        self.assertEqual(self.queued(), [t.id])

    def real_stops(self):
        """Stop all and Pause with real signals, and only this test's check process to find."""
        for m, name in ((stopall_bg, "find_procs"), (stopall_bg, "find_launchd"), (stopall_parts, "live_vms")):
            p = mock.patch.object(m, name, return_value=[])         # never the machine's own
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(stopall_bg, "osl", stopall_bg.OS())    # the real one, for the one item left: this test's process
        p.start()
        self.addCleanup(p.stop)

    def test_clean_review_merges_pause_and_safe_stop_end_the_checks(self):
        """The same for a Pause and for Stop all's safe mode, which waits until the process is gone."""
        t = self.ready("a")
        self.real_stops()
        for how in ("pause", "safe"):
            pids = self.tmp / f"pids-{how}"
            self.real(t, f"setsid sleep 600 & echo $$ $! > {pids}; wait")
            self.until(lambda: pids.exists() and len(pids.read_text().split()) == 2)
            item, = reqbg_stopall.find(self.cfg)
            if how == "pause":
                got = pause.pause("test")
                self.assertEqual((got["errors"], got["counts"]["bg"]), ([], 1))
            else:
                self.assertEqual(stopall.stop_all("test", mode="safe")["errors"], [])
                self.until(lambda: stopall_safe.step() == "done")
                self.assertEqual(stopall.read()["state"], "stopped")
            for pid in [item["pid"], *map(int, pids.read_text().split())]:
                self.until(lambda: not jobs.pid_alive(pid))
            self.assertEqual((self.tick(), self.queued(), self.step(t).get("text"), self.step(t)["n"]), ([], [], None, 0))
            if how == "pause":
                pause.resume("test")
        stopall._update(lambda d: d.update(state="running", stopped={k: [] for k in stopall.KINDS}))
        self.real(t, "true")
        self.until(lambda: self.queued() == [t.id])
        self.until(lambda: not next_merge.running(t))

    def test_clean_review_merges_stop_all_ends_the_checks(self):
        """A real detached process whose check would never end: Stop all lists it, ends it and all it started; nothing is
        queued; after Restart all a later round goes on, however often that happened."""
        t = self.ready("a")
        self.real_stops()
        for n in range(next_merge.STARTS + 1):
            pids = self.tmp / f"pids{n}"
            self.real(t, f"[ -e {self.tmp}/go ] && exit 0; setsid sleep 600 & echo $$ $! > {pids}; wait")
            self.until(lambda: pids.exists() and len(pids.read_text().split()) == 2)
            item, = reqbg_stopall.find(self.cfg)
            self.assertEqual((item["kind"], item["task"]), ("rulecheck", t.id))
            got = stopall.stop_all("test", mode="now")
            self.assertEqual((got["errors"], [x["what"] for x in got["stopped"]["bg"]]),
                             ([], [f"checks of task {t.id} before its merge by rule"]))
            for pid in [item["pid"], *map(int, pids.read_text().split())]:
                self.until(lambda: not os.path.exists(f"/proc/{pid}") if sys.platform == "linux" else not jobs.pid_alive(pid))
            self.assertFalse(next_merge.running(t))
            self.assertEqual((self.tick(), self.queued(), self.step(t).get("text")), ([], [], None))
            self.assertEqual(reqbg_stopall.find(self.cfg), [])
            self.assertEqual(reqbg_stopall.start(item, self.cfg, "test", "")[0], "skipped")
            stopall._update(lambda d: d.update(state="running", stopped={k: [] for k in stopall.KINDS}))
        (self.tmp / "go").touch()
        self.real(t, "true")
        self.until(lambda: self.queued() == [t.id])
        self.until(lambda: not next_merge.running(t))

    def test_clean_review_merges_paused_mode_set_back(self):
        """`next_step` set back from `all` after the runner's last look: main does not move."""
        t = self.ready("a")
        self.tick()
        was, looked = self.head(), merge_gate.last_call

        def last(run, entries):
            self.assertEqual([e["task"] for e in entries], [t.id])
            self.switch = "review"
            return looked(run, entries)
        with mock.patch.object(merge_gate, "last_call", side_effect=last):
            self.run_queue()
        self.assertEqual((self.states_of(t), self.head()), (["refused"], was))
        self.assertIn("next_step is review now, not all", self.results()[t.id]["detail"])


class TestMarks(NextBase):
    def test_clean_review_merges_hold_merge(self):
        t = self.ready("a")
        out = orchestrator.merge_hold(t, why="waits for the\n other task")
        self.assertIn("no rule merges it now: waits for the other task", out[0])
        self.tick()
        self.assertEqual((self.queued(), self.began), ([], []))
        self.assertIn("marked to wait before its merge: waits for the other task", self.board(t))
        self.assertIn(f"`ccbridge merge hold {t.id} --clear`", "\n".join(next_merge.show(self.cfg, tasks.resolve(t.id))))
        for bad in ({}, {"why": " "}, {"why": "x", "clear": True}):
            with self.assertRaises(OrchestratorError):
                orchestrator.merge_hold(tasks.resolve(t.id), **bad)
        orchestrator.merge_hold(tasks.resolve(t.id), clear=True)
        self.later()
        self.tick()
        self.assertEqual(self.queued(), [t.id])

    def test_clean_review_merges_hold_merge_owner_only(self):
        t = self.ready("a")
        for who in (("x", None, "worker"), ("orch-b", None, "env")):
            with mock.patch.object(orch_merge.orch_owner, "effective_owner", return_value="orch-a"), \
                    mock.patch.object(orch_merge.orch_ident, "whoami", return_value=who), \
                    self.assertRaisesRegex(OrchestratorError, "only the owner"):
                orchestrator.merge_hold(t, why="x")
        with mock.patch.object(orch_merge, "refuse_inside_worker", side_effect=OrchestratorError("inside a worker")), \
                self.assertRaisesRegex(OrchestratorError, "inside a worker"):
            orchestrator.merge_hold(t, why="x")
        self.assertNotIn("hold_merge", tasks.resolve(t.id).data)

    def test_clean_review_merges_hold_merge_at_task_new(self):
        p = cli_parser.build_parser()
        new = ["task", "new", *GIVEN, "--repo", ".", "--spec", "s", "--checklist", "c"]
        self.assertEqual(cli_next.fields(p.parse_args(new + ["--hold-merge", "after  the\nother"])), {"hold_merge": "after the other"})
        self.assertEqual(cli_next.fields(p.parse_args(new)), {})
        with self.assertRaises(cli_next.UsageError):
            cli_next.fields(p.parse_args(new + ["--hold-merge", " "]))
        for argv in (["merge", "hold", "T", "--why", "x"], ["merge", "hold", "T", "--clear"], ["merge", "shadow"]):
            self.assertTrue(callable(p.parse_args(argv).fn))
        self.assertIn(("merge", "hold"), cli_next.BY_HAND)

    def add(self, t, title="a new problem here", fail=None, **kw):
        """`problem add` with its ledger call faked; `fail`: what that raises."""
        probs = self.states[t.id]["problems"]

        def op(cfg, t_, name, **a):
            pid = f"P{len(probs) + 1}"
            if not (fail or "").startswith("refused"):
                probs.append(base.problem(pid, title=title))
            if fail:
                raise OrchestratorError(fail)
            return {"id": pid, "status": "todo", "verify_cmd": a.get("verify")}
        with mock.patch.object(orch_problems, "ledger_op", side_effect=op), \
                mock.patch.object(orch_problems, "ledger_state", side_effect=lambda cfg, t_: {"problems": list(probs)}), \
                mock.patch.object(orch_problems, "maybe_wrap", return_value=("", [])), \
                mock.patch.object(orch_problems, "check_verify_fails", return_value=(["ran"], None)):
            return orchestrator.add_problem(self.cfg, tasks.resolve(t.id), title, "because it was found in the review",
                                            verify="true", why="found", **kw)

    def passing(self, t):
        return tasks.resolve(t.id).data.get("allow_passing")

    def test_clean_review_merges_allow_passing(self):
        t = self.ready("a")
        self.add(t)
        self.assertEqual(self.passing(t), [])
        self.add(t, "another problem", allow_passing=True)
        self.assertEqual(self.passing(t), ["P3"])
        self.states[t.id]["problems"][2]["status"] = "todo"
        for allow, want in ((False, []), (True, ["P3"]), (True, ["P3"]), (False, [])):
            with mock.patch.object(orch_problems, "ledger_op"), \
                    mock.patch.object(orch_problems, "ledger_state", side_effect=lambda cfg, t_: self.states[t.id]), \
                    mock.patch.object(orch_problems, "_handoff", return_value=(None, "")), \
                    mock.patch.object(orch_problems, "check_verify_fails", return_value=(["ran"], None)):
                orchestrator.set_verify(self.cfg, tasks.resolve(t.id), "P3", "true", allow_passing=allow, why="w")
            self.assertEqual(self.passing(t), want)

    def test_clean_review_merges_allow_passing_refused_or_broken_off(self):
        t = self.ready("a")
        with self.assertRaises(OrchestratorError):
            self.add(t, fail="refused: no", allow_passing=True)
        self.assertEqual(self.passing(t), [])
        with self.assertRaises(OperationFailed):                # it exists all the same
            self.add(t, "half made problem", fail="ledger op 'add_problem' timed out", allow_passing=True)
        self.assertEqual(self.passing(t), ["P2"])
        with mock.patch.object(merge_marks, "ledger_state", side_effect=OrchestratorError("no")), \
                self.assertRaisesRegex(OperationFailed, "timed out"):
            self.add(t, "a third problem", fail="ledger op 'add_problem' timed out", allow_passing=True)
        self.assertNotIsInstance(self.passing(t), list)         # not known: the task waits
        self.assertIn("not recorded whether a check was allowed", self.why(t))

    def test_clean_review_merges_allow_passing_two_at_once(self):
        """The second command ends while the first still runs: neither id is lost."""
        t = self.ready("a")

        def inner(cfg, t_, *_a, **_k):
            merge_marks.adding(lambda *a, **k: ({"id": "P8"}, []))(cfg, t_, "x", "y", verify="v", allow_passing=True)
            self.assertNotIsInstance(self.passing(t), list)
            return {"id": "P7"}, []
        merge_marks.adding(inner)(self.cfg, t, "x", "y", verify="v", allow_passing=True)
        self.assertEqual(self.passing(t), ["P7", "P8"])

    def test_clean_review_merges_allow_passing_waits(self):
        t = self.ready("a")
        t.update(allow_passing=["P1"])
        self.tick()
        self.assertEqual(self.began, [])
        self.assertIn("the check of P1 was allowed to pass before the work was done", self.board(t))


class TestSaid(NextBase):
    def test_clean_review_merges_waits_and_says_why(self):
        t = self.ready("a", {"risky/x.py": "x = 1\n"})
        want = "waits for its orchestrator: it changes a file on a risk path: risky/x.py"
        self.assertEqual(self.tick(), [f"{t.id}: {want}"])
        self.assertEqual((self.tick(), self.began, self.queued()), ([], [], []))        # once per reason
        self.assertIn(want, self.board(t))
        self.assertIn(f"next: {want}", next_merge.show(self.cfg, tasks.resolve(t.id)))
        sig = next_merge.signals(self.cfg, tasks.resolve(t.id))
        self.assertEqual(list(sig.values()), [f"{t.id}: {want}"])
        self.assertTrue(next(iter(sig)).startswith(f"auto:waits:{t.id}:"))
        self.assertEqual(sig, next_merge.signals(self.cfg, tasks.resolve(t.id)))
        orchestrator.merge_hold(tasks.resolve(t.id), why="later")
        self.assertEqual(next_merge.signals(self.cfg, tasks.resolve(t.id)), {})          # of before the decision
        self.assertIn("marked to wait before its merge: later", " ".join(self.tick()))
        self.assertFalse(set(sig) & set(next_merge.signals(self.cfg, tasks.resolve(t.id))))

    def test_clean_review_merges_said_before_it_starts(self):
        self.inline = False
        t = self.ready("a")
        self.assertEqual(self.board(t), "")                     # no round has looked yet
        self.tick()
        self.assertIn("goes into the merge queue by rule: its checks run again first", self.board(t))
        with mock.patch.object(next_step.pause, "line", return_value="ccbridge is paused"):
            self.assertIn("once this ends: ccbridge is paused", self.board(t))
        self.go(t, self.began[0][1])
        self.assertIn("in the merge queue by rule", next_merge.said(self.cfg, tasks.resolve(t.id)))

    def test_clean_review_merges_said_costs_one_look(self):
        """`why_not` is asked again only when something it reads changed; the board never asks it."""
        t = self.ready("a", {"risky/x.py": "x = 1\n"})
        with mock.patch.object(merge_rule, "why_not", side_effect=merge_rule.why_not) as asked:
            for _ in range(3):
                self.tick()
                self.board(t)
            self.assertEqual(asked.call_count, 1)
            self.write_cfg(review_risk_paths={"proj": ["*/x.py"]})
            self.tick()
            self.assertEqual(asked.call_count, 2)
            self.write_cfg(review_risk_paths={"proj": ["other/**"]})
            self.put(t, "risky/x.py", "x = 2\n")                # a small edit: no review is due, the answer is a new one
            self.tick()
            self.assertEqual(asked.call_count, 3)
            self.assertIn("its work is not what review", self.board(t))

    def test_clean_review_merges_said_few_looks_a_round(self):
        """Many tasks at once do not hold up a tick: the rest is looked at in the next rounds."""
        for x in "abc":
            self.ready(x, {f"risky/{x}.py": "x = 1\n"})
        with mock.patch.object(next_merge, "LOOKS", 2):
            got = []
            for _ in range(3):
                with watch_round.one():
                    got.append(len(self.tick()))
        self.assertEqual(got, [2, 1, 0])

    def test_clean_review_merges_a_failing_look_starves_nobody(self):
        """More tasks than a round has looks fail every time: the others are looked at, and the failing ones in turn."""
        bad, asked, real = [self.ready(x).id for x in "abcd"], [], merge_rule.why_not
        good = self.ready("z")

        def why(cfg, t, entry=None):
            asked.append(t.id)
            return f"{next_merge.FAILED} whether it may merge by rule (OSError: gone)" if t.id in bad else real(cfg, t, entry)

        def rounds(n):
            for _ in range(n):
                with watch_round.one():
                    self.tick()
        with mock.patch.object(next_merge, "LOOKS", 2), mock.patch.object(merge_rule, "why_not", side_effect=why):
            rounds(3)
            self.assertEqual(self.queued(), [good.id])
            asked.clear()
            rounds(4)
            self.assertEqual({x: asked.count(x) for x in bad}, dict.fromkeys(bad, 2))
            late = self.ready("zz")                             # a new one comes before all that fail
            rounds(1)
            self.assertIn(late.id, self.queued())
            back = bad.pop()
            rounds(2)
            self.assertIn(back, self.queued())

    def test_clean_review_merges_two_versions_starve_nobody(self):
        """An old watch beside new code: each finds the other's answers of no use, and still every task gets its look."""
        for x in "abcd":
            self.ready(x, {f"risky/{x}.py": "x = 1\n"})
        good = self.ready("z")
        with mock.patch.object(next_merge, "LOOKS", 2):
            for code in ("old", "new") * 2:
                with mock.patch.object(next_merge, "CODE", code), watch_round.one():
                    self.tick()
        self.assertEqual(self.queued(), [good.id])

    def test_clean_review_merges_a_failing_key_is_a_failed_look(self):
        t = self.ready("a")
        with mock.patch.object(next_merge, "_key", side_effect=OSError("gone")):
            self.assertIn("could not be checked", " ".join(self.tick()))
        self.assertEqual(tasks.resolve(t.id).data[next_merge.ANSWER]["inputs"], "")
        self.tick()
        self.assertEqual(self.queued(), [t.id])

    def test_clean_review_merges_an_error_is_asked_again(self):
        t = self.ready("a")
        with mock.patch.object(merge_rule, "ledger_state", side_effect=OSError("gone")):
            self.assertIn("could not be checked", " ".join(self.tick()))
            self.assertEqual(self.tick(), [])                   # said once
        self.tick()
        self.assertEqual(self.queued(), [t.id])


class TestWhoseAndWhichRepository(NextBase):
    """The id of a repository and the person of a task (`repoid`, `orch_person`) in the step."""

    def other(self, name):
        p = self.tmp / "other" / name
        p.mkdir(parents=True)
        base.git("init", "-q", "-b", "main", cwd=p)
        base.git("commit", "-q", "--allow-empty", "-m", "x", cwd=p)
        repoid.meet(str(p))
        return str(p)

    def test_clean_review_merges_the_second_repository_of_a_name(self):
        """Its queue lies in `<name>-<id>`: the entry a dead process made is found there, and the other repository's queue stays empty."""
        self.other("proj")
        rid = repoid.meet(str(self.repo))
        self.write_cfg(merge_queue={rid: True}, merge_suite={rid: f"{sys.executable} {self.suite}"}, review_risk_paths={rid: ["risky/**"]})
        t = self.ready("a")
        self.assertEqual(mergeq.folder_of(str(self.repo)), f"proj-{rid}")
        with mock.patch.object(mergeq, "ensure_runner", side_effect=Died), self.assertRaises(Died):
            self.tick()
        self.go(t, self.step(t)["key"])
        self.assertEqual((self.step(t)["text"], self.step(t)["ok"]), ("queued for the merge", True))
        self.assertEqual(([e["task"] for e in mergeq.read(f"proj-{rid}")["queue"]], self.queued()), ([t.id], []))

    def test_clean_review_merges_shadow_looks_at_its_own_queue(self):
        self.other("proj")
        rid = repoid.meet(str(self.repo))
        self.write_cfg(merge_queue={rid: True}, merge_suite={rid: "true"}, review_risk_paths={rid: ["risky/**"]})
        t = self.ready("a")
        with mock.patch.object(orch_merge, "refuse_conflict") as asked, mock.patch.object(merge_rule, "why_not", return_value=""):
            orch_merge.would_refuse(t, self.cfg, {})
        self.assertEqual(asked.call_args[0][2], f"proj-{rid}")

    def test_clean_review_merges_a_joined_clone_is_asked_again(self):
        """The settings are found by the repository's name, which `repo join` changes without a word in task.json."""
        lone = self.other("lone")
        self.write_cfg(merge_queue={"lone": True}, merge_suite={"lone": "true"}, review_risk_paths={"lone": ["risky/**"]})
        t = self.ready("a")
        self.inline = False
        self.tick()
        self.assertIn("no merge queue with a suite", self.board(t))
        inputs = lambda: next_merge._inputs(self.cfg, tasks.resolve(t.id), [], self.states[t.id])
        was = inputs()
        self.assertEqual(inputs(), was)
        repoid.join(str(self.repo), lone)
        self.assertNotEqual(inputs(), was)
        self.tick()
        self.assertNotIn("no merge queue with a suite", self.board(t))

    def test_clean_review_merges_a_changed_workflow_file_is_asked_again(self):
        """What the repository's WORKFLOW.md says, and whether the box is on (its suite counts only then), are part of the kept answer."""
        self.write_cfg(review_risk_paths={})
        t = self.ready("a")
        self.inline = False
        self.tick()
        self.assertIn("no list of risk paths", self.board(t))
        inputs = lambda: next_merge._inputs(self.cfg, tasks.resolve(t.id), [], self.states[t.id])
        was = inputs()
        self.assertEqual(inputs(), was)
        with mock.patch.object(next_merge.box, "on", return_value=True):
            boxed = inputs()
        with mock.patch.object(next_merge.box, "on", return_value=False):
            self.assertNotEqual(inputs(), boxed)
        self.main_commit({"WORKFLOW.md": '---\nreview_risk_paths: ["risky/**"]\n---\n'})
        self.assertNotEqual(inputs(), was)
        self.tick()
        self.assertNotIn("no list of risk paths", self.board(t))
        self.assertIn(workflow_file, next_merge._DECIDES)

    def test_clean_review_merges_a_joined_clone_of_the_same_name_is_asked_again(self):
        """The settings stand under the other clone's id: the join changes the id alone, the name stays."""
        far = self.other("proj")
        rid = repoid.meet(far)
        self.write_cfg(merge_queue={rid: True}, merge_suite={rid: "true"}, review_risk_paths={rid: ["risky/**"]})
        t = self.ready("a")
        self.inline = False
        self.tick()
        self.assertIn("no merge queue with a suite", self.board(t))
        name = repoid.name(str(self.repo))
        repoid.join(str(self.repo), far)
        self.assertEqual(repoid.name(str(self.repo)), name)
        self.tick()
        self.assertNotIn("no merge queue with a suite", self.board(t))

    def test_clean_review_merges_never_another_persons_task(self):
        t = self.ready("a")
        with mock.patch.object(orch_merge.orch_owner, "effective_owner", return_value="ana:app:x"):
            self.assertEqual((self.tick(), self.began, self.queued()), ([], [], []))
            with self.assertRaisesRegex(OrchestratorError, "is ana's"):
                orch_merge.would_refuse(t, self.cfg, {})
        self.inline = False                     # given away while its checks run: neither queued nor refused for good
        self.tick()
        key = self.began[0][1]
        with mock.patch.object(orch_merge.orch_owner, "effective_owner", return_value="ana:app:x"):
            self.go(t, key)
        self.assertEqual((self.queued(), self.step(t).get("text"), self.step(t)["n"]), ([], None, 0))
        self.go(t, key)                         # and given back
        self.assertEqual(self.queued(), [t.id])
