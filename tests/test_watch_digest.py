# -*- coding: utf-8 -*-
"""What needs nobody does not end `watch --once`: it is kept on disk and comes once, in one digest, with the next line that needs somebody or
after 30 minutes (`watch_digest`), also after a stopped watch, a restarted pane, a compaction. Scripted tick rounds, no pane."""
import json
import sys
import threading
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_watch_cursor  # noqa: E402
from test_watch_cursor import LINE_Q1, ME, Q1, item, merge  # noqa: E402

from test_g11c import G11CBase  # noqa: E402
from test_next_step import ReviewRules  # noqa: E402
from test_review_loop import finding, write_review  # noqa: E402

from ccbridge import cli_watch, config, orchestrator, store, store_freeze, tasks, watch_cursor as wc, watch_digest as wd, watch_sort  # noqa: E402


def started(tid, n=1):
    return item(tid, [f"started:j{n}"], f"started job j{n} (it was queued)")


S1, S2 = started("t1"), started("t2", 2)
L1, L2 = "t1: started: started job j1 (it was queued)", "t2: started: started job j2 (it was queued)"


def digest(*lines):
    return "\n".join([f"digest, nothing to do ({len(lines)}):", *(f"  - {x}" for x in lines)])


class TestDigest(test_watch_cursor.Base):
    def held(self, conv="s:conv-a"):
        return wd.of(self.cursor(conv), ME)

    def lines(self):
        return [h["line"] for h in self.held()._doc()[0]]

    def age(self, seconds):
        """Every kept line is that much older."""
        p = self.held().path
        doc = json.loads(p.read_text())
        doc["held"] = [dict(h, at=h["at"] - seconds) for h in doc["held"]]
        doc["first"] = {k: at - seconds for k, at in doc["first"].items()}
        p.write_text(json.dumps(doc))

    def wakes(self):
        return [json.loads(x) for x in (self.home / "watch" / "wakes.jsonl").read_text().splitlines()]

    def test_inform_does_not_end_it_and_comes_with_the_next_act_line(self):
        rc, out, calls = self.run_watch([[S1], [S1, S2], [S1, S2, Q1]], cursor=self.cursor())
        self.assertEqual((rc, out, calls), (0, [LINE_Q1, digest(L1, L2)], 3))
        self.assertEqual(self.run_watch([[S1, S2, Q1]], rounds=2, cursor=self.cursor())[1], [])        # once
        self.assertEqual([(w["act"], w["kept"], w["shown"]) for w in self.wakes()], [(0, 1, 0), (0, 1, 0), (1, 0, 2)])

    def test_an_act_line_that_is_there_at_the_start_ends_it_at_once(self):
        self.assertEqual(self.run_watch([[Q1, S1]], cursor=self.cursor()), (0, [LINE_Q1, digest(L1)], 1))

    def test_after_thirty_minutes_it_comes_alone(self):
        self.assertEqual(self.run_watch([[S1]], rounds=2, cursor=self.cursor())[1], [])
        self.age(wd.WAIT_S - 60)
        self.assertEqual(self.run_watch([[S1]], rounds=2, cursor=self.cursor())[1], [])
        self.age(61)
        self.assertEqual(self.run_watch([[S1]], cursor=self.cursor()), (0, [digest(L1)], 1))
        self.assertEqual(self.lines(), [])

    def test_kept_over_a_stopped_watch_a_restart_and_a_new_conversation(self):
        self.run_watch([[S1]], rounds=1, cursor=self.cursor())                      # the watch ends without a line
        rc, out, _ = self.run_watch([[], [Q1]], cursor=self.cursor("s:conv-b"))     # another conversation, S1 is off the board
        self.assertEqual(out, [LINE_Q1, digest(L1)])
        self.assertEqual(self.run_watch([[S1]], rounds=2, cursor=self.cursor("s:conv-c"))[1], [])
        self.assertEqual(self.lines(), [])                                          # shown once, whatever comes after

    def test_a_kill_between_any_two_writes_loses_nothing(self):
        class Killed(BaseException):
            pass
        for at in ("claim", "show"):
            what, line = started("t-" + at, at), f"t-{at}: started: started job j{at} (it was queued)"
            if at == "claim":           # kept, not yet in the cursor
                with mock.patch.object(wc.File, "tell", side_effect=Killed), self.assertRaises(Killed):
                    self.run_watch([[what]], cursor=self.cursor())
            else:                       # kept and in the cursor; cut before the digest is out
                self.run_watch([[what]], rounds=1, cursor=self.cursor())
                with mock.patch.object(wd.Held, "show", side_effect=Killed), self.assertRaises(Killed):
                    self.run_watch([[what, item("q" + at, ["q:1"])]], cursor=self.cursor())
            out = self.run_watch([[what, item("n" + at, ["q:1"])]], cursor=self.cursor())[1]
            self.assertEqual(out[-1], digest(line), at)

    def test_what_cannot_be_kept_is_printed_at_once(self):
        with mock.patch.object(wd.Held, "_write", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.run_watch([[S1]], cursor=self.cursor())[:2], (0, [L1]))

    def test_no_cursor_on_disk_no_digest(self):
        self.assertIsNone(wd.of(wc.Memory()))
        self.assertEqual(self.run_watch([[S1]])[:2], (0, [L1]))

    def test_it_becomes_an_act_line_when_its_reason_is_gone(self):
        q = dict(item("t1", ["q:5"], "1 open question(s)"), asked={"5": "later"})
        line = "t1: open question 5: `ccbridge questions t1`"
        self.assertEqual(self.run_watch([[q]], rounds=2, cursor=self.cursor())[1], [])
        rc, out, _ = self.run_watch([[q], [dict(q, asked={"5": "now"})]], cursor=self.cursor())        # its job ended
        self.assertEqual(out, [line])                                               # not in the digest as well
        self.assertEqual(self.lines(), [])
        self.assertEqual(self.run_watch([[q]], rounds=2, cursor=self.cursor())[1], [])                 # told: never quiet again
        self.assertEqual(self.lines(), [])

    def test_a_later_question_is_an_act_line_after_thirty_minutes(self):
        q = dict(item("t1", ["q:5"]), asked={"5": "later"})
        self.run_watch([[q]], rounds=1, cursor=self.cursor())
        self.age(watch_sort.LATER_S + 1)
        self.assertEqual(self.run_watch([[q]], cursor=self.cursor())[1], ["t1: open question 5: `ccbridge questions t1`"])

    def test_the_marks_of_a_question(self):
        q = dict(item("t1", ["q:5", "q:6"]), asked={"5": "tool", "6": "ve"})
        self.assertEqual(self.run_watch([[q]], cursor=self.cursor())[1],
                         ["t1: open question 5 (the check, not the work): `ccbridge questions t1`",
                          "t1: open question 6 (words for Ve): `ccbridge questions t1`"])

    def test_a_kept_line_brings_no_rules_card(self):
        with mock.patch.object(watch_sort, "sort", return_value=watch_sort.INFORM), \
                mock.patch.object(cli_watch.cli_rules, "deliver", side_effect=AssertionError("a card")):
            self.assertEqual(self.run_watch([[merge("t1", 1)]], rounds=2, cursor=self.cursor())[1], [])
        self.assertEqual(len(self.lines()), 1)

    def test_a_line_printed_after_a_later_review_is_left_out(self):
        """Kept under any key of the state line, printed under another one since: out. Printed only before it was kept: shown."""
        for n, (before, act, after, shown) in enumerate((("", "", "~closed:r1", 0), ("", "~closed:r1", "~closed:r2", 0), ("", "", "", 0),
                                                         ("~closed:r1", "~closed:r2", None, 1), ("~closed:r1", "~closed:r2", "~closed:r2", 0))):
            with self.subTest(before=before, act=act, after=after):
                key, out = wc.sig_key(f"t{n}", "state:review:j1"), []
                if before:
                    self.cursor().claim([(key + before, "sig", "old")])
                self.assertEqual(len(self.held().keep([(key + act, "sig", "the line")])), 1)
                if after is not None:
                    self.cursor().claim([(key + after, "sig", "the line")])
                self.assertEqual(self.held().show(out.append), shown)
                self.assertEqual(out, [digest("the line")] * shown)

    def test_two_watches_of_a_pane_show_it_once(self):
        self.run_watch([[S1]], rounds=1, cursor=self.cursor())
        out = []
        both = [threading.Thread(target=h.show, args=(out.append,)) for h in (self.held(), self.held())]
        for t in both:
            t.start()
        for t in both:
            t.join(20)
        self.assertEqual(out, [digest(L1)])

    def test_a_batch_comes_as_one_wake(self):
        m1, m2 = merge("t1", 1), merge("t2", 2)
        with mock.patch.object(watch_sort, "landing", side_effect=[{"t1", "t2"}, set()]):
            rc, out, calls = self.run_watch([[m1], [m1, m2]], cursor=self.cursor())
        self.assertEqual((out[:2], calls), (["t1: merge_done: merged (seq 1)", "t2: merge_done: merged (seq 2)"], 2))

    def test_messages_and_errors_wake_and_bring_it(self):
        self.run_watch([[S1]], rounds=1, cursor=self.cursor())
        self.msgs = [{"id": "m1", "text": "please answer"}]
        self.assertEqual(self.run_watch([[]], cursor=self.cursor(), me=ME)[1], ["msg m1: please answer", digest(L1)])
        self.msgs = []
        self.run_watch([[S2]], rounds=1, cursor=self.cursor())
        with mock.patch.object(cli_watch, "_round", side_effect=ValueError("x")):
            self.assertEqual(self.run_watch([[]], cursor=self.cursor())[1], ["watch: error: ValueError: x", digest(L2)])

    def test_an_unreadable_file_costs_no_other_line(self):
        self.run_watch([[S1]], rounds=1, cursor=self.cursor())
        with mock.patch.object(wd.Held, "_doc", side_effect=OSError(5, "io")):
            self.assertEqual(self.run_watch([[S1, Q1]], cursor=self.cursor())[1], [LINE_Q1])
        self.assertEqual(self.lines(), [L1])

    def test_a_measure_that_cannot_be_written_costs_nothing(self):
        with mock.patch.object(store_freeze, "write", side_effect=store.StoreError("frozen")):
            self.held().count(1, 0)
        self.assertFalse((self.home / "watch" / "wakes.jsonl").exists())


def pane(case, t, rounds, conv="s:a"):
    """`watch --once --task T` of a pane, on the real board: what it printed."""
    out = []
    with case.inproc() if hasattr(case, "inproc") else mock.patch.dict("os.environ", case.env):
        cli_watch.watch(config.load(), {t.id}, window=False, rounds=rounds, once=True, out=out.append, sleep=lambda s: None,
                        cursor=wc.File("demo/p1", conv))
    return out


class TestReviewClosedByRule(ReviewRules):
    """The task's state line was told before its review began; the review ends clean and a rule closes it."""
    def closed(self, looks):
        t = self.big(10)                                # below the review threshold: no rule has a next step
        self.assertIn("task finish", pane(self, t, 1)[0])
        rev, _ = self.review_new(t)                     # by hand
        if looks:
            self.assertEqual(pane(self, t, 2), [])
        self.settle(rev)
        write_review(Path(rev.data["workdir"]) / "review", [])
        self.assertIn("closed: no findings", self.cc("tick").stdout)
        out = pane(self, t, 3)
        self.assertEqual(tasks.resolve(rev.id).status(), "done")
        self.assertIn("task finish", out[0])
        self.assertFalse(out[0].startswith("digest"))
        self.assertEqual(pane(self, t, 2), [])          # once

    def test_a_line_kept_while_the_review_ran_comes_once(self):
        t = self.big(120)                               # above the threshold: the rule starts the review
        self.cc("tick")
        rev = self.reviews(t)[0]
        self.assertFalse([x for x in pane(self, t, 2) if "task finish" in x])
        self.ended(t, [])
        self.assertIn("closed: no findings", self.cc("tick").stdout)
        out = pane(self, t, 4)
        self.assertEqual(tasks.resolve(rev.id).status(), "done")
        self.assertEqual("\n".join(out).count("task finish"), 1, out)
        self.assertIn("task finish", out[0])

    def test_the_watch_ran_meanwhile(self):
        self.closed(True)

    def test_the_pane_was_busy_meanwhile(self):
        self.closed(False)


class TestNotReproduced(G11CBase):
    def test_it_wakes_and_names_the_finding(self):
        impl, rev = self.reviewed([finding("F1", "high")], {"F1": "#!/bin/sh\necho FIXED\nexit 1\n"})
        self.auto_on()
        line = next(x for x in self.cc("tick").stdout.splitlines() if x.startswith("auto: applied review "))
        self.assertIn("F1 not reproduced", line)
        what = {"id": impl.id, "status": "auto", "waits_for_finish": False, "attention": line, "signals": [f"auto:review:{rev.id}"]}
        with mock.patch.object(orchestrator, "tick_items", return_value=("", [what])):
            out = pane(self, impl, 2)
        self.assertIn("F1 not reproduced", out[0])
        self.assertFalse(out[0].startswith("digest"))
