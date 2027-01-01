# -*- coding: utf-8 -*-
"""`watch_sort.TABLE`: which line of `ccbridge watch` wakes its pane. A case per row (`test_every_row_has_a_case` compares), an unknown
line is ACT, a row that raises is ACT; the rows that ask for a task's state run on real tasks, reviews and a merge queue."""
import sys
import time
import types
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_next_step import DONE, Settled  # noqa: E402

from ccbridge import mergeq, next_back, next_merge, next_step, tasks, watch_sort as ws  # noqa: E402

ACT, INFORM = ws.ACT, ws.INFORM


def item(tid="t1", **more):
    return dict({"id": tid, "attention": "", "waits_for_finish": False}, **more)


def task(status="done", **data):
    return types.SimpleNamespace(id="t1", data=data, status=lambda: status)


def look(t=None, **more):
    return ws.Look({}, {"t1": t} if t else {}, **more)


def rec(key, ok):
    return task("review", next_steps=[{"key": key, "text": "x", "ok": ok}])


def applied(**findings):
    return task("running", reviews={"r1": {"findings": findings}})


RULE, NO_RULE = "a rule started or closed a review, queued a merge, sent work back", "a step by rule that was refused, or only recorded"
OTHER = "any other automatic step: it failed, or a step or merge waits"
# (row, item, signal, look, the answer)
CASES = [
    ("a question that says that nothing waits for it", item(asked={"5": "later"}), "q:5", look(), INFORM),
    ("a question", item(asked={"5": "now"}), "q:5", look(), ACT),
    ("a question", item(asked={"5": "tool"}), "q:5", look(), ACT),
    ("a question", item(asked={"5": "ve"}), "q:5", look(), ACT),
    ("a question", item(asked={"5": "later"}), "q:5", look(first=lambda i, s: time.time() - ws.LATER_S - 1), ACT),      # its 30 minutes are over
    ("a candidate to check by hand", item(), "v:P1", look(), ACT),
    ("a problem that a worker proposes", item(), "p:P9", look(), ACT),
    ("a waiting task's job started", item(), "started:j1", look(), INFORM),
    ("a job waits for the usage limit and goes on by itself", item(), "usage:j1:1", look(), INFORM),
    ("a token alert", item(), "tokens:job:j1", look(), ACT),
    ("a finding of the token audit", item(), "audit:x", look(), ACT),
    (RULE, item(), "auto:next:t1:review:abc", look(rec("review:abc", True)), INFORM),
    (RULE, item(), "auto:next:t1:merge:abc", look(rec("merge:abc", True)), INFORM),
    (NO_RULE, item(), "auto:next:t1:merge:abc", look(rec("merge:abc", False)), ACT),
    (NO_RULE, item(), "auto:next:t1:shadow:abc", look(rec("shadow:abc", True)), ACT),
    ("the automatic round applied a review", item(attention="auto: applied review r1 to t1: x"), "auto:review:r1", look(applied(F1="P2", F2="skipped: known")), INFORM),
    ("the automatic round applied a review", item(attention="auto: applied review r1 to t1: no findings"), "auto:review:r1", look(task("review")), INFORM),
    ("an applied review with a finding that was not reproduced", item(attention="auto: applied review r1 to t1: x"), "auto:review:r1",
     look(applied(F1="P2", F2="undecided (exit 2, no output)")), ACT),
    ("an applied review with a finding that was not reproduced", item(attention="auto: applied review r1 to t1: x"), "auto:review:r1",
     look(applied(F1="P2", F2="not reproduced (FIXED)")), ACT),
    (OTHER, item(attention="auto: review apply t1 --review r1 did not finish: x"), "auto:review:r1", look(), ACT),
    ("the automatic round continued a task", item(attention="auto: continued t1 (trigger verify)"), "auto:continue:j1", look(), INFORM),
    (OTHER, item(attention="auto: could not continue t1: x"), "auto:continue:j1", look(), ACT),
    ("the short path's second try started", item(attention="auto: the local attempt did not pass (x); continued with opus"),
     "auto:small:j1", look(), INFORM),
    (OTHER, item(attention="auto: the second try with opus did not start: x"), "auto:small:j1", look(), ACT),
    (OTHER, item(), "auto:step-left:p1:1", look(), ACT),            # a plan's steps are all done but the ones without a check
    (OTHER, item(), "auto:waits:t1:abc", look(), ACT),
    ("a task that ended, stalled, failed or waits for its finish", item(), "state:failed_to_start::x", look(task("failed_to_start")), ACT),
    ("a review is needed, or no further one", item(), "review:need::abc", look(task("running")), ACT),
    ("merged: main is to be scanned and pushed", item(), "merge:done:proj:4", look(), ACT),
    ("a conflict that a rule sends back", item(), "merge:conflict:proj:4", look(rec("back:conflict:4", True)), INFORM),
    ("a red merge that a rule sends back", item(), "merge:failed:proj:4", look(rec("back:red:4", True)), INFORM),
    ("any other merge result", item(), "merge:refused:proj:4", look(rec("back:red:4", True)), ACT),
    ("a plan's decision warning", item(), "decision:p:s:w", look(), ACT),
    ("a plan without an owner", item(), "plan:orphan:p", look(), ACT),
    ("a request's event", item(), "req:done:completed:pass", look(), ACT),
    ("a locked goal", item(), "goal:locked", look(), ACT),
    ("a pane that an error stopped", item(), "pane:x", look(), ACT),
    ("what a restart left", item(), "recover:waits:t1", look(), ACT),
    ("a watched review task is over", item(), "end:done", look(task(review_of="t0")), INFORM),
    ("a watched task is over", item(), "end:done", look(task()), ACT),
    ("a watched task is over", item(), "end:abandoned", look(task("abandoned", review_of="t0")), ACT),
    ("Stop all or a pause", item(), "halt:x", look(), ACT),
    ("a next plan is free", item(), "nextplan:x", look(), ACT),
    ("a WORKFLOW.md that is refused", item(), "workflow:k:0f", look(), ACT),
    ("a message", item(), "msg:1", look(), ACT),
    ("a reply is due", item(), "reply:1:0", look(), ACT),
    ("Ve answered", item(), "answer:1", look(), ACT),
]
ON_TASKS = ("a settled task that a rule, a review or the queue has", "a review is needed and a rule starts it, or it runs")     # `TestTasks`


def row_of(lk, it, sig):
    return next(r for r in ws.TABLE if sig.startswith(r.sig) and (r.only is None or r.only(lk, it, sig)))


@pytest.mark.parametrize("what, it, sig, lk, want", CASES, ids=[f"{n}-{c[2]}-{c[4]}" for n, c in enumerate(CASES)])
def test_row(what, it, sig, lk, want):
    with mock.patch.object(next_back, "said", return_value=""):
        assert (row_of(lk, it, sig).what, ws.sort(lk, it, sig)) == (what, want)


def test_every_row_has_a_case():
    assert {r.what for r in ws.TABLE} == {c[0] for c in CASES} | set(ON_TASKS)
    assert len({r.what for r in ws.TABLE}) == len(ws.TABLE)


def test_an_unknown_line_wakes():
    for sig in ("", "something new", "merged:done", "Q:5", "state"):
        assert ws.sort(look(), item(), sig) == ACT


def test_a_row_that_cannot_be_judged_wakes():
    assert ws.sort(look(), item("gone"), "auto:next:gone:review:abc") == ACT            # no such task
    assert ws.sort(look(), item("gone"), "state:review:j1:") == ACT
    assert ws.sort(look(first=mock.Mock(side_effect=OSError)), item(asked={"5": "later"}), "q:5") == ACT


# --- questions: the four ways -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, want", [
    ("The verify command fails with exit 5: no tests ran. My default is to go on.", "tool"),
    ("Not blocking: I named the flag --quiet. Unless you object I proceed.", "later"),
    ("My default is A, but may I delete the old table?", "now"),
    ("Which licence do we buy?", "ve"),
    ("Which of the two names?", "now"),
    ("", "now"),
])
def test_way(text, want):
    assert ws.way(text) == want


def view(status="running", n=1, others=("in_progress",), kind="need_info", text="Not blocking, for the record."):
    return {"status": status, "questions": [{"id": k, "kind": kind, "node_id": "P1.S1", "question": text} for k in range(n)],
            "problems": [{"id": "P1", "status": "in_progress"}] + [{"id": f"P{k + 2}", "status": s} for k, s in enumerate(others)]}


def test_later_needs_a_running_worker_with_other_work_and_no_second_question():
    assert ws.asked(view()) == {"0": "later"}
    assert ws.asked(view(status="needs_orchestrator")) == {"0": "now"}
    assert ws.asked(view(others=("done",))) == ws.asked(view(others=())) == {"0": "now"}
    assert ws.asked(view(n=2)) == {"0": "now", "1": "now"}
    assert ws.asked(view(kind="need_permission")) == {"0": "now"}


# --- rows that ask for the task's state: real tasks -------------------------------------------------------------------------
class TestTasks(Settled):
    def sorted(self, t, sig=None, finish=True, **more):
        ts = {x.id: x for x in tasks.all_tasks()}
        return ws.sort(ws.Look(self.cfg, ts, **more), item(t.id, waits_for_finish=finish), sig or f"state:review:{t.last_job.id}:")

    def test_the_next_step_by_rule_is_inform_and_none_is_act(self):
        big, small = self.ready("a"), self.ready("b", {"b.txt": "b\n"})
        self.write_cfg()
        self.assertEqual((self.sorted(big), self.sorted(big, "review:need::x")), (INFORM, INFORM))      # a rule starts its review
        self.assertEqual(self.sorted(small), ACT)                                   # nothing left but the finish: its orchestrator's
        self.write_cfg(next_step="off")
        self.assertEqual((self.sorted(big), self.sorted(big, "review:need::x")), (ACT, ACT))

    def test_an_open_review_or_the_queue_has_it(self):
        t, rev = self.ready("b", {"b.txt": "b\n"}), self.ready("rev", {"r.txt": "r\n"})
        rev.update(review_of=t.id)
        self.assertEqual(self.sorted(t), INFORM)
        self.assertEqual(self.sorted(t, finish=False), ACT)                         # a question of its own is open
        rev.update(status="done")
        self.assertEqual(self.sorted(t), ACT)
        self.assertEqual(self.sorted(t, merging={t.id}), INFORM)

    def test_an_undecided_finding_wakes_its_orchestrator(self):
        big = self.ready("a")
        self.write_cfg()
        self.assertEqual(self.sorted(big), INFORM)
        big.update(reviews={"r0": {"findings": {"F1": "undecided (exit 2, no output)"}}})
        self.assertEqual(self.sorted(big), ACT)

    def test_it_does_not_stay_quiet_for_ever(self):
        t = self.ready("a")
        self.assertEqual(self.sorted(t, first=lambda i, s: time.time() - 60), INFORM)
        self.assertEqual(self.sorted(t, first=lambda i, s: time.time() - ws.GOES_S - 1), ACT)

    def test_held_back_or_not_calm_is_act(self):
        t = self.ready("a")
        t.update(needs_ve="a word")
        self.assertEqual(self.sorted(t), ACT)
        t.update(needs_ve=None)
        self.write_cfg(next_step="all")
        with mock.patch.object(next_step, "next_of", return_value=None), \
                mock.patch.object(next_merge, "said", return_value="goes into the merge queue by rule: now"):
            self.assertEqual(self.sorted(t), INFORM)
            self.state = dict(DONE, problems=[{"id": "P1", "title": "a", "status": "blocked"}])     # no rule acts on it
            self.assertEqual(self.sorted(t), ACT)

    def test_a_merge_that_a_rule_still_looks_at(self):
        t, sig = self.ready("a"), "merge:conflict:proj:7"
        with mock.patch.object(next_back, "said", return_value="did not merge (conflict): a rule looks whether it goes back"):
            self.assertEqual(self.sorted(t, sig), INFORM)
            t.update(needs_ve="a word")
            self.assertEqual(self.sorted(t, sig), ACT)
        t.update(needs_ve=None)
        with mock.patch.object(next_back, "said", return_value="waits for its orchestrator: conflict"):
            self.assertEqual(self.sorted(t, sig), ACT)

    def test_a_state_line_is_new_after_a_review_that_a_rule_closed(self):
        t, rev = self.ready("b", {"b.txt": "b\n"}), self.ready("rev", {"r.txt": "r\n"})
        sig = f"state:review:{t.last_job.id}:"

        def key(s=sig):
            return ws.key_of(ws.Look(self.cfg, {x.id: x for x in tasks.all_tasks()}), item(t.id), s)
        plain = key()
        rev.update(review_of=t.id, auto_review={"ts": time.time(), "impl": t.id})
        self.assertEqual(key(), plain)                                              # it runs
        rev.update(status="done")
        self.assertNotEqual(key(), plain)
        self.assertEqual(ws.quiet_key(key()), ws.quiet_key(plain))                  # kept once, whatever was closed
        self.assertEqual(key("q:1"), f"s\t{t.id}\tq:1")
        rev.update(auto_review={"ts": "damaged", "impl": t.id})
        self.assertNotEqual(key(), plain)                                           # no broken round
        rev.update(auto_review=None)                                                # closed by hand: its orchestrator knows
        self.assertEqual(key(), plain)

    def test_a_batch_waits_for_its_last_result_but_not_for_ever(self):
        a, b = self.ready("a"), self.ready("b")
        name, now = mergeq.folder_of(a.data["repo"]), time.time()

        def batch(ts, results):
            return lambda st: st.update(running={"id": "b1", "since_ts": now - 50, "entries": [{"task": a.id}, {"task": b.id}],
                                                 "ff": {"head": "x", "ts": ts}},
                                        results=[{"task": x, "state": "done", "seq": n, "ts": now} for n, x in enumerate(results, 1)])
        mergeq.update(name, batch(now, [a.id]))
        self.assertEqual(ws.landing(now), {a.id, b.id})
        self.assertEqual(ws.landing(now + ws.LAND_S + 1), set())
        mergeq.update(name, batch(now, [a.id, b.id]))
        self.assertEqual(ws.landing(now), set())
        mergeq.update(name, batch(now, [a.id]))
        mergeq.update(name, lambda st: st["running"].pop("ff"))                     # its suite runs: an earlier result is told
        self.assertEqual(ws.landing(now), set())
