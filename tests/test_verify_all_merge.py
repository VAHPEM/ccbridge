# -*- coding: utf-8 -*-
"""The record of `verify-all` decides a merge, by rule and by hand: red, missing or older than the last change blocks it; a step without
a check still needs its orchestrator or a review."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_rule import problem  # noqa: E402
from test_verify_all import AllBase  # noqa: E402

from ccbridge import merge_checks, mergeq, orch_merge, tasks, verify_all  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402


class TestVerifyAllMerge(AllBase):
    def entry(self, t):
        rule, why = merge_checks.run_again(self.cfg, tasks.resolve(t.id))
        self.assertEqual(why, "")
        return {"task": t.id, "rule": rule, "enqueued_ts": time.time()}

    def by_hand(self, t):
        return orch_merge.enqueue(tasks.resolve(t.id), self.cfg)

    def blocked(self, t, rx):
        with self.assertRaisesRegex(OrchestratorError, rx):
            self.by_hand(t)
        self.assertEqual(mergeq.read("proj")["queue"], [])

    def test_verify_all_merge_rule_reads_the_record(self):
        t = self.ready("a")
        e = self.entry(t)
        self.free(t, e)
        rec = t.p("verify-all.json")
        good = rec.read_text()
        rec.unlink()
        self.refused(t, "its checks did not run again", e)
        rec.write_text(good.replace('"ok": true', '"ok": false'))
        self.refused(t, "the check of P1 fails when it runs again", e)
        rec.write_text(good)
        self.free(t, e)
        self.states[t.id]["problems"] = [problem(verify_cmd="true # other")]
        self.refused(t, "the check of P1 is new or was changed", e)

    def test_verify_all_merge_by_hand(self):
        t = self.ready("a")
        self.blocked(t, "its checks did not run again: run `ccbridge verify-all")
        self.all(t)
        self.put(t, "a.py", "x = 2\n")
        self.blocked(t, r"its work changed since its checks ran again \(a.py\)")
        self.states[t.id]["problems"] = [problem(verify_cmd="grep 'x = 1' a.py")]
        self.all(t)
        self.blocked(t, "the check of P1 fails")
        self.put(t, "a.py", "x = 1\n")
        self.all(t)
        self.assertIn("queued", self.by_hand(t)[0])

    def test_verify_all_merge_accepted_by_hand(self):
        """The orchestrator judged a step whose own check is broken: its red does not stop the merge, a second one's does."""
        t = self.ready("a")
        self.states[t.id]["problems"] = [problem(verify_cmd="false"), problem("P2", verify_cmd="false")]
        t.log_decision("verify", "P1", "the check itself is broken", "seen")
        self.all(t)
        self.blocked(t, "the check of P2 fails")
        self.states[t.id]["problems"][1]["verify_cmd"] = "true"
        self.all(t)
        self.assertIn("queued", self.by_hand(t)[0])

    def test_verify_all_merge_acceptance_does_not_cover_a_later_break(self):
        t = self.ready("a", {"a.py": "x = 1\n"})
        self.states[t.id]["problems"] = [problem(verify_cmd="grep -q 'x = 1' a.py")]
        t.log_decision("verify", "P1", "accepted while its check was still running", "seen")
        self.assertTrue(self.all(t)[1])
        self.put(t, "a.py", "x = 2\n")
        for _ in range(2):                                  # a second red run still knows that it passed
            said, ok = self.all(t)
            self.assertFalse(ok)
            self.assertIn("merge: blocked: the check of P1 fails", said)
            self.blocked(t, "the check of P1 fails .*it passed before, so its acceptance by hand does not cover this")
        self.put(t, "a.py", "x = 1\n")
        self.all(t)
        self.assertIn("queued", self.by_hand(t)[0])

    def test_verify_all_merge_new_acceptance_covers_a_later_break(self):
        """Broken by an edit, looked at and accepted again: queued. Green and broken once more: that acceptance is old too."""
        t = self.ready("a", {"a.py": "x = 1\n"})
        self.states[t.id]["problems"] = [problem(verify_cmd="grep -q 'x = 1' a.py")]
        self.all(t)
        self.put(t, "a.py", "x = 2\n")
        self.all(t)
        self.blocked(t, "the check of P1 fails")
        time.sleep(1.1)                                     # the book has whole seconds
        t.log_decision("reopen", "P1", "its check is red", "look again")
        t.log_decision("verify", "P1", "x = 2 is right, the check is out of date", "seen")
        self.assertIsNone(verify_all.by_hand(self.cfg, tasks.resolve(t.id)))
        self.assertTrue(self.all(t)[1])                     # a second red run keeps the time of the first
        for text in ("x = 1\n", "x = 2\n"):
            self.put(t, "a.py", text)
            self.all(t)
        self.blocked(t, "reopen P1, accept it again, then run `ccbridge verify-all")
        self.put(t, "a.py", "x = 1\n")
        self.all(t)
        self.assertIn("queued", self.by_hand(t)[0])

    def test_verify_all_merge_step_without_a_check(self):
        t = self.ready("a")
        self.states[t.id]["problems"].append(problem("P2", verify_cmd=None))
        e = self.entry(t)
        self.refused(t, "P2 has no check command, and it is not recorded who settled it", e)
        self.assertIn("P2 has no check command and neither you nor the last review judged it", self.all(t)[0])
        t.log_decision("verify", "P2", "looked at it", "ok")
        self.assertNotIn("P2 has no check command", self.all(t)[0])


del AllBase
