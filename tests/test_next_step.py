# -*- coding: utf-8 -*-
"""The next step starts by itself (`next_step`). `test_next_step_review*`: a review starts, a clean one is closed, through the
CLI and the fake beacon; `TestNoMerge`: no rule queues a merge with `off`, `review` or `shadow` (`all`: test_next_merge.py); `test_next_step_limits*`: what
wins over a rule and what a rule never does; `test_next_step_seen*`: decisions.md, the event, the board."""
import contextlib
import fcntl
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import DETACH  # noqa: E402
from test_merge_queue import MQBase, git  # noqa: E402
from test_review_loop import finding, write_review  # noqa: E402
from test_review_need import NeedBase  # noqa: E402

from ccbridge import (cli_parser, cli_watch, config, jobs, mergeq, model_table, next_step, orch_base, orch_board, orchestrator,  # noqa: E402
                      review_need, stopall, tasks)
from ccbridge.orch_base import OrchestratorError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DONE = {"problems": [{"id": "P1", "title": "P1: a", "status": "done"}], "questions": [], "pending": [], "proposed": []}
real_put = next_step._put


# --- rules 1 and 2 ----------------------------------------------------------------------------------------------------
class ReviewRules(NeedBase):
    def setUp(self):
        super().setUp()
        self.cc("config", "next_step=review", "auto_round_grace=0")

    def big(self, n=120, *more):
        t = self.settled_task(*more)
        self.change(t, n)
        return t

    def reviews(self, t):
        return [r for r in tasks.all_tasks() if r.data.get("review_of") == t.id]

    def ended(self, t, found):
        """The rule's review of `t`, ended with `found` in its folder."""
        rev = self.settle(self.reviews(t)[-1])
        write_review(Path(rev.data["workdir"]) / "review", found)
        return rev

    def finished(self, t, sev, n):
        """A round done by hand: reviewed tree number `n`, its finding made a problem."""
        self.change(t, 100 + n, f"round{n}.py")
        rev, _ = self.review_new(t)
        self.settle(rev)
        write_review(t.p("reviews") / rev.id, [finding("F1", sev=sev)])
        tasks.resolve(t.id).update(lambda d: d.setdefault("reviews", {}).update({rev.id: {"findings": {"F1": "P9"}}}))
        tasks.resolve(rev.id).update(status="done")
        return rev


class TestReviewRules(ReviewRules):
    def test_next_step_review_starts_once_with_the_focus(self):
        focus = self.tmp / "focus.md"
        focus.write_text("hunt the lost last line\n")
        t = self.big(120, "--review-focus-file", str(focus))
        out = self.cc("tick").stdout
        (rev,) = self.reviews(t)
        self.assertIn(f"{t.id}: by rule: review {rev.id} started", out)
        self.assertIn("hunt the lost last line", rev.read("spec.md"))
        self.settle(rev)
        self.cc("tick")
        self.cc("tick")
        self.assertEqual(len(self.reviews(t)), 1)

    def test_next_step_review_none_below_the_threshold_or_off(self):
        t = self.big(10)
        self.cc("tick")
        self.change(t, 120)
        self.cc("config", "next_step=off")
        self.cc("tick")
        self.assertEqual(self.reviews(t), [])

    def test_next_step_review_two_ticks_at_once_start_one(self):
        t = self.big()
        ps = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "tick", "--no-window"], env=self.env, cwd=str(ROOT),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(4)]
        said = "\n---\n".join(p.communicate(timeout=120)[0] for p in ps)
        self.assertEqual(len(self.reviews(t)), 1, said)
        self.assertEqual(tasks.resolve(t.id).read("decisions.md").count("by rule: review "), 1)

    def test_next_step_review_restart_in_the_step(self):
        """The process died after its record: with no review it is started, with one it is only told."""
        t = self.big()
        with mock.patch.dict(os.environ, self.env):
            key = f"review:{review_need.now_tree(config.load(), tasks.resolve(t.id), fresh=True)}"
        t.update(next_steps=[{"key": key, "ts": time.time() - 5}])
        self.cc("tick")
        (rev,) = self.reviews(t)
        self.assertEqual(next_step.record(tasks.resolve(t.id).data, key)["text"], f"review {rev.id} started")
        # the review exists, the record's end was lost: only told
        self.settle(rev)
        with mock.patch.dict(os.environ, self.env):
            cfg, cur = config.load(), tasks.resolve(t.id)
            cur.update(next_steps=[{"key": key, "ts": time.time() - 3600}])
            need = {"kind": "need", "rev": "", "tree": key.partition(":")[2]}
            self.assertEqual(next_step._review(cfg, cur, need).go(True, False), f"review {rev.id} started")
        self.assertEqual(len(self.reviews(t)), 1)

    def test_next_step_review_fix_round_since_the_last(self):
        t = self.big()
        rev = self.finished(t, "high", 1)
        self.change(t, 130, "fix.py")
        self.cc("tick")
        new = [r for r in self.reviews(t) if r.id != rev.id]
        self.assertEqual([r.data.get("review_since") for r in new], [rev.id])

    def test_next_step_review_clean_is_closed(self):
        t = self.big()
        self.cc("tick")
        rev = self.ended(t, [])
        out = self.cc("tick").stdout
        self.assertIn(f"by rule: review {rev.id} closed: no findings", out)
        self.assertEqual(tasks.resolve(rev.id).status(), "done")
        self.assertEqual(tasks.resolve(t.id).status(), "review")            # it waits for its orchestrator
        self.assertNotIn("closed", self.cc("tick").stdout.split("ccbridge board")[0])

    def test_next_step_review_early_round_with_a_low_finding_stays(self):
        t = self.big()
        self.cc("tick")
        rev = self.ended(t, [finding("F1", sev="low")])
        self.cc("tick")
        self.assertEqual(tasks.resolve(rev.id).status(), "review")          # auto_round is off: as before
        self.cc("config", 'auto_round={"repo": true}')
        self.cc("tick")
        self.assertEqual(tasks.resolve(rev.id).status(), "done")
        self.assertEqual(tasks.resolve(t.id).data["reviews"][rev.id]["findings"], {"F1": "P2"})

    def test_next_step_review_late_round(self):
        t = self.big()
        old = [self.finished(t, "high", 1).id, self.finished(t, "high", 2).id]
        self.change(t, 130, "fix.py")
        self.cc("tick")
        (rev,) = [r for r in self.reviews(t) if r.id not in old]
        rev = self.settle(rev)
        folder = Path(rev.data["workdir"]) / "review"
        write_review(folder, [finding("F1", sev="medium")])
        self.cc("tick")
        self.assertEqual(tasks.resolve(rev.id).status(), "review")          # medium counts in every round
        write_review(folder, [finding("F1", sev="low", title="a typo in a comment")])
        out = self.cc("tick").stdout
        self.assertIn("closed: only low findings in a late round", out)
        self.assertEqual(tasks.resolve(rev.id).status(), "done")
        d = tasks.resolve(t.id)
        self.assertNotIn(rev.id, d.data["reviews"])                         # no finding decided
        self.assertIn("F1 a typo in a comment", d.read("decisions.md"))
        self.assertIn(f"1 low finding left (in decisions.md; review {rev.id})", self.cc("task", "show", t.id).stdout)
        self.assertIn("1 low finding left", self.cc("board").stdout)
        self.assertTrue((d.p("reviews") / rev.id / "findings.json").is_file())


# --- a settled task in a real git worktree, in this process -------------------------------------------------------------
class Settled(MQBase):
    """`self.started`: the tasks a rule started a review for; the real merge queue is there and must stay empty."""
    def setUp(self):
        super().setUp()
        next_step._SEEN.clear()
        self.state, self.started = dict(DONE), []
        for p in (mock.patch.object(next_step, "ledger_state", side_effect=lambda cfg, t: self.state),
                  mock.patch.object(orchestrator, "review_new", side_effect=self._review_new)):
            p.start()
            self.addCleanup(p.stop)

    def write_cfg(self, **more):
        super().write_cfg(**dict({"next_step": "review", "auto_round_grace": 0}, **more))

    def _review_new(self, cfg, t, **_):
        self.started.append(t.id)
        return mock.Mock(id="r1", status=lambda: "queued"), []

    def ready(self, name, files=None):
        """A task whose job ended; without `files` its change needs a review."""
        t = self.task(name, files or {f"{name}.py": "x = 1\n" * 150})
        t.update(status="active")
        self.job(t, "done")
        return tasks.resolve(t.id)

    def job(self, t, status):
        """A job of the task that ended so: an end that is recorded stays (config `store` on), so each has its own."""
        j = jobs.new_job("x", "beacon", cwd=t.data["workdir"], task=t.id)
        j.update(status=status, ended_ts=time.time())
        t.add_job(j)

    def round(self):
        next_step._SEEN.clear()
        return next_step.run(self.cfg, window=False)

    def queued(self):
        return [e["task"] for e in mergeq.read("proj")["queue"]]


class TestNoMerge(Settled):
    def test_next_step_never_merges(self):
        """`off`, `review`, `shadow`: settled with nothing left but the merge, it waits for its orchestrator, also with a mark of
        an older version. `shadow` says so (here: why a rule would wait too)."""
        a, b = self.ready("a", {"a.txt": "a\n"}), self.ready("b", {"b.txt": "b\n"})
        b.update(then_merge={"message": "Merge me by yourself", "ts": time.time()})
        for value in ("off", "review", "shadow"):
            self.write_cfg(next_step=value)
            for t in (a, b):
                self.assertIsNone(next_step.next_of(self.cfg, t, tasks.all_tasks()))
                self.assertEqual(next_step.say(self.cfg, t, dict(DONE, status="review"), tasks.all_tasks()), "")
            lines = self.round()
            self.assertEqual((len(lines), self.queued(), self.started), (2 if value == "shadow" else 0, [], []))
            self.assertTrue(all("shadow: by rule it would wait for its orchestrator" in x for x in lines))
            self.assertEqual([tasks.resolve(t.id).status() for t in (a, b)], ["review", "review"])

    def test_next_step_a_queued_task_gets_no_review(self):
        t = self.ready("a")
        orchestrator.merge_enqueue(t, self.cfg, message="Mine by hand")
        self.assertEqual((self.round(), self.started, self.queued()), ([], [], [t.id]))

    def test_next_step_off_or_review_only(self):
        for good in ("off", "review", "shadow", "all"):
            config.validate(dict(config.DEFAULTS, next_step=good))
        self.assertEqual(config.DEFAULTS["next_step"], "review")
        with self.assertRaises(SystemExit):
            config.validate(dict(config.DEFAULTS, next_step="merge"))
        self.assertEqual(next_step.mode({"next_step": "merge"}), "off")
        for argv in (["task", "mark", "T", "--clear"],
                     ["task", "new", "--repo", ".", "--spec", "s", "--checklist", "c", "--then-merge", "m"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                cli_parser.build_parser().parse_args(argv)


class TestOwnChange(Settled):
    def test_next_step_review_a_side_branch_is_the_tasks_change(self):
        t = self.ready("a", {"a.txt": "a\n"})
        wd = t.data["workdir"]
        git("checkout", "-q", "-b", "side", cwd=wd)
        Path(wd, "side.py").write_text("x = 1\n" * 500)
        git("add", "-A", cwd=wd)
        git("commit", "-q", "-m", "side", cwd=wd)
        git("checkout", "-q", t.data["branch"], cwd=wd)
        git("merge", "-q", "--no-commit", "--no-ff", "side", cwd=wd)
        self.assertEqual(review_need.check(self.cfg, t, [], fresh=True)["kind"], "need")
        git("merge", "--abort", cwd=wd)                 # main's code, staged: still not the task's
        (self.repo / "big.py").write_text("y = 1\n" * 500)
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "main", cwd=self.repo)
        git("merge", "-q", "--no-commit", "--no-ff", "main", cwd=wd)
        self.assertIsNone(review_need.check(self.cfg, t, [], fresh=True))


class TestLimits(Settled):
    def none(self):
        self.round()
        self.assertEqual((self.started, self.queued()), ([], []))

    def test_next_step_limits_pause_stop_and_usage(self):
        t = self.ready("a")
        with mock.patch.object(next_step.pause, "line", return_value="ccbridge is paused"):
            self.none()
        with mock.patch.object(stopall, "stopped", return_value=True):
            self.none()
        with mock.patch.object(orch_board, "usage_waits", return_value=[{"id": "x", "usage": {}}]), \
                mock.patch.object(next_step.digest, "usage_text", return_value="usage limit"):
            self.none()
        self.round()
        self.assertEqual(self.started, [t.id])

    def test_next_step_limits_pause_after_the_round_began(self):
        self.ready("a")
        with mock.patch.object(next_step, "blocked", side_effect=["", "paused"]):
            self.none()

    def test_next_step_limits_held_open_or_stopped_tasks(self):
        for value in ("shadow", "review"):
            self.write_cfg(next_step=value)
            self.started.clear()
            self.held_open_or_stopped(self.ready(f"a{value}"))

    def held_open_or_stopped(self, t):
        for change in ({"needs_ve": {"question": "x"}}, {"status": tasks.HELD}, {"error": "boom"}, {"req": "REQ-1"}):
            old = {k: t.data.get(k) for k in change}
            t.update(**change)
            self.none()
            t.update(**old)
        for more in ({"questions": [{"id": 1}]}, {"pending": [{"id": "P1"}]}, {"proposed": [{"id": "P2"}]},
                     {"problems": [{"id": "P1", "title": "a", "status": "todo"}]}):
            self.state = dict(DONE, **more)
            self.none()
        self.state = dict(DONE)
        self.job(t, "stopped")
        self.none()
        self.job(t, "done")
        self.round()
        self.assertEqual(self.started, [t.id])         # each of them was what held it
        t.update(status="abandoned")

    def test_next_step_limits_grace_after_a_decision(self):
        t = self.ready("a")
        self.write_cfg(auto_round_grace=60)
        t.log_decision("verify", "P1", "looked", "ok")
        self.none()
        self.assertGreater(next_step.next_of(self.cfg, t, tasks.all_tasks()).when, time.time() + 30)

    def test_next_step_limits_a_command_by_hand_wins(self):
        t = self.ready("a")
        with next_step.by_hand(t):
            self.none()
        fd = os.open(str(t.p("step.want")), os.O_RDWR | os.O_CREAT)      # it arrives while the rule is about to act
        seen = []

        def put(t_, k, **f):
            real_put(t_, k, **f)
            fcntl.flock(fd, fcntl.LOCK_SH)
            seen.append(k)
        with mock.patch.object(next_step, "_put", side_effect=put):
            self.none()
        os.close(fd)
        self.assertEqual((len(seen), next_step.records(tasks.resolve(t.id).data)), (1, []))
        self.round()
        self.assertEqual(self.started, [t.id])

    def test_next_step_limits_two_commands_by_hand_side_by_side(self):
        t = self.ready("a")
        with mock.patch.object(next_step, "HAND_WAIT", 0.3), next_step.by_hand(t):
            with next_step.by_hand(t):
                self.none()
            self.none()                                 # the first one still runs
        self.round()
        self.assertEqual(self.started, [t.id])

    def test_next_step_limits_by_hand_waits_for_a_running_step(self):
        t = self.ready("a")
        got = []

        def hand():
            try:
                with next_step.by_hand(t, "review new"):
                    got.append("ran")
            except OrchestratorError as e:
                got.append(str(e))
        with next_step._rule_lock([t]) as mine:
            self.assertTrue(mine)
            th = threading.Thread(target=hand)
            th.start()
            time.sleep(0.4)
            self.assertEqual(got, [])
            real_put(t, "review:abc", text="review r1 started", done_ts=time.time())
        th.join(20)
        self.assertIn("a review just started at the same moment, review r1 started", got[0])

    def test_next_step_limits_never_decides_answers_or_pushes(self):
        ops = []
        with mock.patch.object(orch_base, "ledger_op", side_effect=lambda *a, **k: ops.append(a)), \
                mock.patch.object(orchestrator, "ledger_op", side_effect=lambda *a, **k: ops.append(a)):
            for value in ("off", "review", "shadow"):
                self.write_cfg(next_step=value)
                self.started.clear()
                a, b = self.ready(f"a{value}"), self.ready(f"b{value}", {"fail_b.txt": "a\n"})
                for _ in range(3):
                    self.round()
                self.assertEqual((ops, self.queued(), len(self.started)), ([], [], int(value != "off")))
                for t in (a, b):
                    t.update(status="abandoned")
        for f in ("next_step.py", "cli_next.py"):
            src = (ROOT / "ccbridge" / f).read_text()
            for word in ("review_problem", "ledger_op", "set_verify", '"push"', "skips=", "force=True", "merge_enqueue", "mergeq"):
                self.assertNotIn(word, src)

    def test_next_step_limits_a_full_board_queues_the_review(self):
        t = self.ready("a")
        self.assertIn("review r1 queued", " ".join(self.round()))
        self.round()
        self.assertEqual(self.started, [t.id])


class TestSeen(Settled):
    def test_next_step_seen_in_decisions_event_and_board(self):
        t = self.ready("a")
        self.write_cfg(auto_round_grace=600)
        v = dict(DONE, status="review")
        t.log_decision("verify", "P1", "looked", "ok")
        said = next_step.say(self.cfg, t, v, tasks.all_tasks())
        self.assertRegex(said, r"by rule, in \d+ s, at the next tick / watch round after it: an independent review starts")
        self.write_cfg()
        self.assertIn("at the next tick / watch round: an independent review starts", next_step.say(self.cfg, t, v, tasks.all_tasks()))
        self.round()
        t = tasks.resolve(t.id)
        want = f"by rule: review r1 queued (instead of waiting for `{model_table.review_cmd(self.cfg, t)}`)"
        self.assertEqual(t.read("decisions.md").count(want), 1)
        (item,) = next_step.items([t])
        self.assertEqual(item["attention"], want)
        self.assertIn("by rule: review r1 queued", cli_watch.event_line(item, item["signals"][0]))
        self.assertEqual(next_step.items([t], now=time.time() + 7200), [])


class TestSeenByCommand(ReviewRules):
    def test_next_step_seen_on_the_board_before_and_after(self):
        t = self.big()
        cmd = f"`{model_table.review_cmd(config.load(), t)}`"
        before = self.cc("board").stdout
        self.assertIn("; by rule, at the next tick / watch round: an independent review starts", before)
        tick = self.cc("tick", "--no-window").stdout
        (rev,) = self.reviews(t)
        want = f"by rule: review {rev.id} started (instead of waiting for {cmd})"
        self.assertIn(f"{t.id}: by rule: review {rev.id} started", tick)
        after = self.cc("board").stdout
        self.assertIn(want, after)
        said = tasks.resolve(t.id).read("decisions.md")
        self.assertEqual(said.count(want), 1)
        for name, text in (("BOARD BEFORE", before), ("TICK", tick), ("BOARD AFTER", after), ("DECISIONS", said)):
            print(f"== {name}\n" + "\n".join(ln for ln in text.splitlines() if "by rule" in ln))
