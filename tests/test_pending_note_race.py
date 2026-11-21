# -*- coding: utf-8 -*-
"""Review F3: a start clears only the `pending_note` it delivered (test_pending_note_race_*).

start_task reads `pending_note` under the start lock, puts it in the new session's prompt and clears it after
beacon's steps. A `task continue --note X` running meanwhile (it checked the status before that job existed, then its
own start is refused: "job ... already runs") appends X and keeps it pending for the next start; the in-flight start
must not erase X (it was a blind `pending_note=None`)."""
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import ResBase  # noqa: E402

from ccbridge import config, orch_base, orch_tasks  # noqa: E402

LATE = "LATE NOTE from a concurrent task continue"


class TestPendingNoteRaceUnit(unittest.TestCase):
    def clear(self, delivered, current):
        d = {"pending_note": current}
        orch_tasks._delivered(delivered)(d)
        return d["pending_note"]

    def test_pending_note_race_clear_only_delivered(self):
        sep = orch_tasks.NOTE_SEP
        self.assertIsNone(self.clear("a", "a"))
        self.assertEqual(self.clear("a", "a" + sep + "b"), "b")             # b appended meanwhile: kept
        self.assertEqual(self.clear("", "b"), "b")                          # nothing delivered, b arrived later
        self.assertEqual(self.clear("a", "ab"), "ab")                       # not the delivered note: untouched
        self.assertIsNone(self.clear("a", None))


class TestPendingNoteRace(ResBase):
    def test_pending_note_race_concurrent_continue_note_survives(self):
        t, _ = self.task(env={"FAKE_BEACON_WAIT_FILE": self.go("first")})
        self.cc("stop", t.last_job.id, check=False)            # problems still open: the task can be continued
        self.release("first")
        self.wait_job(t)
        at_graph, go_on, seen = threading.Event(), threading.Event(), {}
        real_graph, real_state = orch_tasks.write_graph, orch_tasks.ledger_state

        def graph(cfg, run):                  # the other start (tick): prompt written, pending_note already read
            at_graph.set()
            go_on.wait(60)
            return real_graph(cfg, run)

        def other_start():
            try:
                seen["job"], _ = orch_tasks.start_task(t, config.load(), window=False)
            except BaseException as e:      # noqa: BLE001
                seen["start_error"] = e

        def state(cfg, task):                 # continue's slow ledger helper: meanwhile tick starts the task
            th = threading.Thread(target=other_start)
            seen["thread"] = th
            th.start()
            at_graph.wait(60)
            return real_state(cfg, task)

        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(orch_tasks, "write_graph", graph), \
                mock.patch.object(orch_tasks, "ledger_state", state):
            try:
                orch_tasks.continue_task(t, config.load(), note=LATE, window=False)
                seen["continue"] = "started"
            except orch_base.OrchestratorError as e:
                seen["continue"] = str(e)
            finally:
                go_on.set()
                if "thread" in seen:
                    seen["thread"].join(60)
        self.assertNotIn("start_error", seen)
        self.assertIn("already runs", seen["continue"])                 # its own start was refused
        prompt = seen["job"].p("append_prompt.txt").read_text()
        self.assertNotIn(LATE, prompt)                                  # the running session never got it...
        self.assertEqual(t.data.get("pending_note"), LATE)            # ...so it is still pending for the next


if __name__ == "__main__":
    unittest.main()
