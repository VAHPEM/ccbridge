# -*- coding: utf-8 -*-
"""Config `next_step` = `shadow` (`next_shadow`): nothing is queued, what `all` would do is recorded, and the first act of
the orchestrator on the same work says whether they agree. And: `off` and `review` do as before."""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_next_merge as nm  # noqa: E402

from ccbridge import (config, merge_checks, merge_marks, mergeq, next_merge, next_shadow, next_step, orch_merge,  # noqa: E402
                      orchestrator, tasks)


class ShadowBase(nm.NextBase):
    switch = "shadow"

    def cases(self, t):
        return tasks.resolve(t.id).data.get(next_shadow.KEY) or []

    def state(self, t):
        return [c["state"] for c in self.cases(t)]

    def would(self, name, files=None):
        t = self.ready(name, files)
        self.tick()
        self.assertEqual(self.state(t), ["open"])
        return tasks.resolve(t.id)

    def by_hand(self, t):
        orchestrator.merge_enqueue(tasks.resolve(t.id), self.cfg)

    def report(self):
        return orchestrator.merge_shadow().splitlines()


class TestShadow(ShadowBase):
    def test_next_step_shadow_queues_nothing(self):
        t = self.ready("a")
        with mock.patch.object(orch_merge, "enqueue") as enqueue, mock.patch.object(merge_checks, "run_again", side_effect=merge_checks.run_again) as again:
            for _ in range(3):
                self.tick()
            enqueue.assert_not_called()
            self.assertEqual(again.call_count, 1)                   # the checks ran again, once
        self.assertEqual((self.queued(), len(self.began), self.head()), ([], 1, self.head("main")))
        case, = self.cases(t)
        self.assertEqual((case["state"], len(case["tree"]), bool(case["patch"])), ("open", 40, True))
        self.assertIn("shadow: would merge; its orchestrator queues it", self.board(t))
        self.assertIn("by rule: shadow: would merge", self.book(t))
        self.assertEqual(tasks.resolve(t.id).status(), "review")

    def test_next_step_shadow_queues_nothing_checks_red(self):
        t = self.ready("a")
        self.states[t.id]["problems"][0]["verify_cmd"] = "false"
        self.tick()
        self.assertEqual((self.cases(t), self.queued()), ([], []))
        self.assertIn("shadow: the check of P1 fails", self.board(t))

    def test_next_step_shadow_says_why_it_would_wait(self):
        t = self.ready("a", {"risky/x.py": "x = 1\n"})
        want = "shadow: by rule it would wait for its orchestrator: it changes a file on a risk path: risky/x.py"
        self.assertEqual((self.tick(), self.tick()), ([f"{t.id}: {want}"], []))
        self.assertEqual(list(next_merge.signals(self.cfg, tasks.resolve(t.id)).values()), [f"{t.id}: {want}"])

    def test_next_step_shadow_agrees(self):
        t = self.would("a")
        self.by_hand(t)
        self.assertEqual(self.state(t), ["agree"])
        self.assertEqual(self.report(), ["shadow: 1 agree, 0 differ, 0 open"])
        self.run_queue()
        self.assertEqual(self.states_of(t), ["done"])
        self.assertEqual(self.report(), ["shadow: 1 agree, 0 differ, 0 open"])

    def test_next_step_shadow_agrees_with_main_merged_in(self):
        """The worker only brought main in: the same own work, one case."""
        t = self.would("a")
        self.main_commit({"other.txt": "o\n"})
        self.merge_main(t)
        self.tick()
        self.assertEqual(self.state(t), ["open"])
        self.by_hand(t)
        self.assertEqual(self.report(), ["shadow: 1 agree, 0 differ, 0 open"])

    def test_next_step_shadow_agrees_read_from_the_merge(self):
        """The command died before it could say so: what was merged decides."""
        t = self.would("a")
        with mock.patch.object(next_shadow, "before_queue", return_value=lambda: None):
            self.by_hand(t)
        self.assertEqual(self.state(t), ["open"])
        self.run_queue()
        self.assertEqual(self.states_of(t), ["done"], self.results())
        self.assertEqual(self.report()[0], "shadow: 1 agree, 0 differ, 0 open")

    def test_next_step_shadow_differs_stays_counted(self):
        """A rule that would have been wrong: the later merge by hand takes nothing away."""
        t = self.would("a")
        t.log_decision("problem add", "P2", "it breaks the page", "seen in the browser")
        self.states[t.id]["problems"].append(nm.base.problem("P2", status="todo"))
        self.tick()
        self.assertEqual(self.report()[0], "shadow: 0 agree, 1 differ, 0 open")
        self.states[t.id]["problems"][1]["status"] = "done"
        self.put(t, "a.py", "x = 2\n")
        self.review(t)
        self.later()
        self.tick()
        self.assertEqual(self.state(t), ["differ", "open"])
        self.by_hand(t)
        self.assertEqual(self.state(t), ["differ", "agree"])
        self.run_queue()
        out = self.report()
        self.assertEqual((out[0], len(out)), ("shadow: 1 agree, 1 differ, 0 open", 2))
        self.assertRegex(out[1], rf"differs: {t.id}: a problem was added \(problem add P2\); the rule would have queued it at .* \(tree ")

    def test_next_step_shadow_differs_stays_counted_queued_at_once(self):
        """No round ran between the problem and the merge by hand: the first act decides, not the last."""
        t = self.would("a")
        t.log_decision("reject", "P1", "not right", "why")
        self.by_hand(t)
        self.assertEqual(self.state(t), ["differ"])
        self.assertIn("a step was rejected (reject P1)", self.report()[1])

    def test_next_step_shadow_differs_stays_counted_edit(self):
        """An edit without a word in the book, seen by a round, or only by the enqueue."""
        a, b = self.would("a"), self.would("b")
        self.put(a, "a.py", "x = 2\n")
        self.tick()
        self.assertEqual(self.state(a), ["differ"])
        self.put(b, "b.py", "x = 2\n")
        self.by_hand(b)
        self.assertEqual(self.state(b), ["differ"])
        self.assertEqual([x.count(next_shadow.EDITED) for x in self.report()], [0, 1, 1])

    def test_next_step_shadow_differs_stays_counted_hold_or_abandon(self):
        a, b = self.would("a"), self.would("b")
        orchestrator.merge_hold(a, why="after the other one")
        b.log_decision("task abandon", b.id, "was=review", "not wanted")
        b.update(status="abandoned")
        self.assertEqual(self.report()[0], "shadow: 0 agree, 2 differ, 0 open")

    def test_next_step_shadow_open_not_counted(self):
        t = self.would("a")
        self.assertEqual(self.report(), ["shadow: 0 agree, 0 differ, 1 open"])
        t.log_decision("note", t.id, "said nothing about the merge", "")
        self.assertEqual(self.report(), ["shadow: 0 agree, 0 differ, 1 open"])

    def test_next_step_shadow_restart_records_one_case(self):
        """The process dies after the case was written and before the step was over."""
        t = self.ready("a")
        with mock.patch.object(next_merge, "_over", side_effect=nm.Died), self.assertRaises(nm.Died):
            self.tick()
        self.assertEqual(self.state(t), ["open"])
        self.tick()
        self.assertEqual((self.state(t), self.step(t)["text"]), (["open"], "shadow: would merge; its orchestrator queues it"))

    def test_next_step_shadow_a_broken_record_never_stops_a_merge(self):
        t = self.would("a")
        with mock.patch.object(next_shadow, "_judge", side_effect=ValueError("broken")):
            self.by_hand(t)
        self.assertEqual(self.queued(), [t.id])

    def test_next_step_shadow_unknown_value_refused(self):
        for good in ("off", "review", "shadow", "all"):
            config.validate(dict(config.DEFAULTS, next_step=good))
            self.assertEqual(next_step.mode({"next_step": good}), good)
        self.assertEqual(config.DEFAULTS["next_step"], "review")
        for bad in ("merge", "ALL", "", None, True, 1, ["all"]):
            with self.assertRaisesRegex(SystemExit, "next_step must be off, review, shadow or all"):
                config.validate(dict(config.DEFAULTS, next_step=bad))
            self.assertEqual(next_step.mode({"next_step": bad}), "off")


class TestAsToday(ShadowBase):
    def test_next_step_shadow_off_and_review_unchanged(self):
        """With `off` and `review` a clean task waits, nothing of the merge by rule is asked, written or said."""
        for self.switch in ("off", "review"):
            self.write_cfg()
            t = self.ready(f"x{self.switch}")
            before = tasks.resolve(t.id).data
            with mock.patch.object(next_merge, "turn", side_effect=next_merge.turn) as turn, \
                    mock.patch.object(next_merge, "ask", side_effect=AssertionError("asked")):
                self.assertEqual((self.tick(), self.tick()), ([], []))
                turn.assert_not_called()
            self.assertEqual((tasks.resolve(t.id).data, self.queued(), self.began), (before, [], []))
            self.assertEqual((self.board(t), next_merge.show(self.cfg, t), next_merge.signals(self.cfg, t)), ("", [], {}))
            self.assertEqual(self.report(), ["shadow: 0 agree, 0 differ, 0 open"])
            self.by_hand(t)
            self.assertEqual(self.queued(), [t.id])
            mergeq.update("proj", lambda st: st["queue"].clear())
            t.update(status="abandoned")

    def test_next_step_shadow_off_and_review_unchanged_mark_is_shown(self):
        self.switch = "review"
        self.write_cfg()
        t = self.ready("a")
        merge_marks.hold(t, why="after the other one")
        self.assertEqual(self.board(t), "; marked to wait before its merge: after the other one")
