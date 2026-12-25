# -*- coding: utf-8 -*-
"""5 Claude Code panes and 1 terminal per repository (`termclose.LIMIT`): refused by `termsess.start`, so by every caller,
and said by the page. A repository that has six from before keeps them: nothing is ended by the change, an extra pane
restarts and closes like any other, and a closed one does not come back. Real PTY hosts with fake commands in a temp
home; the page under node (tests/fixtures/webterm/harness.js)."""
import json
import threading
import unittest
from unittest import mock

from term_helpers import key_of
from test_term_v2 import V2Base
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import orch_handoff, termclose, termpoll, termsess


class TermPaneLimit(V2Base):
    def start(self, pane):
        return self.post("/api/term/start", {"repo": self.key, "pane": pane})

    def fill(self, *panes, limit=6):
        """Panes started by a version that allowed `limit`."""
        with mock.patch.object(termclose, "LIMIT", limit):
            for p in panes:
                self.assertEqual(self.start(p), (200, {"pane": p, "state": "running"}))

    def state(self, pane):
        return termsess.status(self.key, pane)["state"]

    def test_term_pane_limit_five_and_one_terminal(self):
        self.fill(0, 1, 2, 3, 4, 5, limit=5)
        st, doc = self.start(6)
        self.assertEqual(st, 400)
        self.assertIn("at most 5 Claude Code panes", doc["error"])
        with self.assertRaises(termsess.PaneLimit):                         # not the page's check alone
            termsess.start(self.key, str(self.repo), 6)
        self.assertFalse((termsess.pane_path(self.key, 6) / "state.json").exists())     # nothing was started
        self.assertEqual(self.ids(), [0, 1, 2, 3, 4, 5])
        other = self.tmp / "other"                                          # each repository has its own five
        other.mkdir()
        self.assertEqual(termsess.start(key_of(str(other)), str(other), 5), "running")
        termsess.start(self.key, str(self.repo), 7)                         # a Eureka does not count
        self.assertEqual(self.start(1)[0], 200)                             # it runs already

    def test_term_pane_limit_six_from_before_run_on_until_closed(self):
        self.fill(1, 2, 3, 4, 5, 6)
        hosts = {p: termsess.read_state(termsess.pane_path(self.key, p))["host_pid"] for p in range(1, 7)}
        self.assertEqual(self.ids(), [1, 2, 3, 4, 5, 6])
        self.assertEqual({p: termsess.read_state(termsess.pane_path(self.key, p))["host_pid"] for p in range(1, 7)}, hosts)
        self.assertEqual(self.post("/api/term/stop", {"repo": self.key, "pane": 6})[0], 200)
        self.assertNotEqual(self.state(6), "running")
        self.assertEqual(self.start(6), (200, {"pane": 6, "state": "running"}))      # its restart
        self.assertEqual(self.post("/api/term/close", {"repo": self.key, "pane": 6})[0], 200)
        self.assertEqual(self.start(6)[0], 400)                             # closed: it does not come back
        self.assertEqual(self.ids(), [1, 2, 3, 4, 5])

    def test_term_pane_limit_an_extra_pane_takes_a_place(self):
        self.fill(1, 2, 3, 4, 6)
        st, doc = self.start(5)
        self.assertEqual((st, "close one first" in doc["error"]), (400, True))
        self.assertEqual(self.post("/api/term/close", {"repo": self.key, "pane": 6})[0], 200)
        self.assertEqual(self.start(5)[0], 200)

    def test_term_pane_limit_two_starts_at_once_take_one_place(self):
        self.fill(1, 2, 3, 6)
        real, inside, both, got = termclose.full, [], threading.Event(), {}

        def slow(key, pane):
            why = real(key, pane)
            inside.append(pane)
            if len(inside) == 2:
                both.set()
            both.wait(1)                                                    # without the lock the other counts here too
            return why

        def go(p):
            try:
                got[p] = termsess.start(self.key, str(self.repo), p)
            except termsess.PaneLimit:
                got[p] = "limit"
        with mock.patch.object(termclose, "full", slow):
            ts = [threading.Thread(target=go, args=(p,), daemon=True) for p in (4, 5)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(60)
                self.assertFalse(t.is_alive(), "deadlock")
        self.assertEqual(sorted(got.values()), ["limit", "running"])
        self.assertEqual(len(self.ids()), 5)

    def test_term_pane_limit_start_during_close_is_refused(self):
        self.fill(1, 2, 3, 4, 5, 6)
        real, got = termclose._close_lock, {}
        asked = threading.Event()

        def lock(key):
            if threading.current_thread() is t:
                asked.set()                                                 # the start is about to wait for the close
            return real(key)

        def go():
            got["start"] = self.start(6)
        t = threading.Thread(target=go, daemon=True)

        def keep():                                                         # in the close, right before the stop
            with mock.patch.object(termclose, "_close_lock", lock):
                self.post = post                                            # called in this process, see below
                t.start()
                asked.wait(1.5)
            return False
        post = self.post
        self.assertEqual(termsess.forget(self.key, 6, keep=keep), "forgotten")
        t.join(60)
        self.assertFalse(t.is_alive(), "deadlock")
        self.assertEqual(got["start"][0], 400)
        self.assertIn("at most 5 Claude Code panes", got["start"][1]["error"])
        self.assertEqual(self.ids(), [1, 2, 3, 4, 5])

    def test_term_pane_limit_handoff_never_picks_a_sixth(self):
        self.assertEqual(list(orch_handoff.SLOTS), [1, 2, 3, 4, 5])

    def test_term_pane_limit_slots_of_the_repo_list(self):
        self.fill(0, 1, 2, 3)
        self.post("/api/term/stop", {"repo": self.key, "pane": 3})

        def act(pane, **doc):
            (termsess.pane_path(self.key, pane) / "activity.json").write_text(json.dumps(doc))
        act(1, state="busy", turn=1)
        act(2, state="idle", turn=1)
        rows = [{"key": self.key, "path": str(self.repo)}, {"key": "nothing-open", "path": "/x"}, {"key": None}]
        self.assertEqual(termpoll.slots(rows), {self.key: {"0": "open", "1": "working", "2": "idle", "3": "stopped"}})
        act(2, state="idle", turn=1, agents=["a"])
        (termsess.pane_path(self.key, 1) / "activity.json").unlink()
        self.assertEqual(termpoll.slots(rows)[self.key], {"0": "open", "1": "running", "2": "working", "3": "stopped"})
        self.assertEqual(termpoll.markers_answer(rows)[1]["slots"], termpoll.slots(rows))


R = "{state: 'running', exit_code: null}"
SENT = "t.ts.log.filter((l) => l.method === 'POST' && /\\/(start|stop|close)$/.test(l.path)).map((l) => l.path.split('/').pop() + l.body.pane)"


@unittest.skipIf(NODE is None, "node not installed")
class TermPaneLimitPage(unittest.TestCase):
    def test_term_pane_limit_page_opens_five_then_says_why(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          for (let i = 0; i < 4; i++) { t.add(); await t.settle(); }
          t.plus().click();
          const items = t.menuItems().map((b) => [b.childNodes[0].textContent, b.disabled, b.childNodes[1].textContent]);
          t.menuItems()[1].click(); await t.settle();
          return {items, sent: %s, titles: t.split().map((s) => s.title), full: [t.plus().disabled, t.plus().getAttribute("title")]};
        """ % SENT)
        self.assertEqual(out["items"], [["Claude Code", True, "at most 5 Claude Code panes"], ["Terminal", False, ""]])
        self.assertEqual(out["sent"], ["start1", "start2", "start3", "start4", "start5", "start0"])
        self.assertEqual(out["titles"], ["Terminal", "Claude Code 1", "Claude Code 2", "Claude Code 3", "Claude Code 4", "Claude Code 5"])
        self.assertEqual(out["full"], [True, "Every pane is open (5 Claude Code and the terminal): close one first"])

    def test_term_pane_limit_page_ends_nothing_that_runs(self):
        out = run_node("""
          const R = () => (%s);
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [R(), R(), R(), R(), R(), R(), R()]}});
          await t.openAll();
          const before = [t.split().map((s) => s.k), %s, t.page().byClass("tcount")[0].textContent];
          t.split().find((s) => s.k === "pane6").close.click(); await t.answerDialog(true);
          return {before, sent: %s, after: t.split().map((s) => s.k), count: t.page().byClass("tcount")[0].textContent};
        """ % (R, SENT, SENT))
        self.assertEqual(out["before"], [["pane0", "pane1", "pane2", "pane3", "pane4", "pane5", "pane6"], [],
                                         "6 of 5 Claude Code (1 too many: it stays until you close it), 1 of 1 terminal"])
        self.assertEqual(out["sent"], ["close6"])
        self.assertEqual(out["after"], ["pane0", "pane1", "pane2", "pane3", "pane4", "pane5"])
        self.assertEqual(out["count"], "5 of 5 Claude Code, 1 of 1 terminal")


if __name__ == "__main__":
    unittest.main()
