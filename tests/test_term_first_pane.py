# -*- coding: utf-8 -*-
"""Closing pane 1 (`termclose`): every Claude pane of a repo closes while another one exists, the last one never.
`close_pane1`: the server on real PTY hosts with fake commands in a temp home. `pane1_page`: the page under node
against tests/fixtures/webterm/harness.js."""
import threading
import unittest
from unittest import mock

from term_helpers import alive, key_of, wait_until
from test_term_v2 import V2Base
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import stopall_parts, termclose, termrecord, termrestart, termsess

CLOSES = "t.ts.log.filter((l) => l.path === '/api/term/close').map((l) => l.body.pane)"
STARTS = "t.ts.log.filter((l) => l.path === '/api/term/start').map((l) => l.body.pane)"


class ClosePane1(V2Base):
    def start(self, *panes):
        for p in panes:
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": p})[1], {"pane": p, "state": "running"})

    def close(self, pane):
        return self.post("/api/term/close", {"repo": self.key, "pane": pane})

    def test_close_pane1_stops_forgets_and_stays_away(self):
        self.start(1, 2)
        child = termsess.read_state(termsess.pane_path(self.key, 1))["child_pid"]
        self.assertIn(f"{self.key}#1", termrecord.read_record())
        self.assertEqual(self.close(1), (200, {"pane": 1, "state": "forgotten"}))
        self.assertTrue(wait_until(lambda: not alive(child)))
        self.assertFalse(termsess.pane_path(self.key, 1).exists())
        self.assertEqual(self.ids(), [2])                                   # not listed: the page never starts it
        self.assertEqual(list(termrecord.read_record()), [f"{self.key}#2"])  # nor the boot restore
        termrecord.seed()
        self.assertEqual(list(termrecord.read_record()), [f"{self.key}#2"])
        termsess._locks.clear()                                             # a new board server: all from disk
        self.assertEqual(self.ids(), [2])
        self.start(1)                                                       # "+" brings it back
        self.assertEqual(self.ids(), [1, 2])

    def test_close_pane1_last_claude_pane_refused_and_untouched(self):
        self.start(0, 1)
        with mock.patch.object(termsess, "stop") as stop:
            st, doc = self.close(1)                                         # the shell does not count
            self.assertEqual(st, 400)
            self.assertIn("last Claude pane", doc["error"])
            stop.assert_not_called()
        self.assertEqual(termsess.status(self.key, 1)["state"], "running")
        self.start(2)
        self.assertEqual(self.close(1)[0], 200)
        self.assertEqual(self.close(2)[0], 400)                             # the rule holds for pane 2 as well
        self.assertEqual(self.ids(), [0, 2])
        self.assertIn(f"{self.key}#2", termrecord.read_record())
        self.assertEqual(self.close(0)[0], 200)                             # the shell always closes

    def test_close_pane1_a_stopped_pane_counts_other_repos_and_eurekas_do_not(self):
        other = self.tmp / "other"
        other.mkdir()
        termsess.start(key_of(str(other)), str(other), 2)
        termsess.start(self.key, str(self.repo), 7)
        termsess.start(self.key, str(self.repo), "e:app:bob")
        self.start(1)
        self.assertEqual(self.close(1)[0], 400)
        self.assertEqual(termsess.forget(self.key, 7), "forgotten")         # never held back
        termsess.start(self.key, str(self.repo), 5)                         # a leftover of the 6-pane era counts
        self.post("/api/term/stop", {"repo": self.key, "pane": 5})
        self.assertNotEqual(termsess.status(self.key, 5)["state"], "running")
        self.assertEqual(self.close(1)[0], 200)

    def test_close_pane1_and_2_at_once_leave_one(self):
        self.start(1, 2)
        real, inside, both = termclose._forget, [], threading.Event()

        def slow(key, pane, keep):
            inside.append(pane)
            if len(inside) == 2:
                both.set()
            both.wait(1)                                                    # without the lock the other gets here too
            return real(key, pane, keep)
        got = {}

        def close(p):
            try:
                got[p] = termsess.forget(self.key, p)
            except termclose.LastPane:
                got[p] = "last"
        with mock.patch.object(termclose, "_forget", slow):
            ts = [threading.Thread(target=close, args=(p,), daemon=True) for p in (1, 2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(60)
                self.assertFalse(t.is_alive(), "deadlock")
        self.assertEqual(sorted(got.values()), ["forgotten", "last"])
        left = [p for p in got if got[p] == "last"]
        self.assertEqual(self.ids(), left)
        self.assertEqual(termsess.status(self.key, left[0])["state"], "running")

    def test_close_pane1_waits_for_a_start_of_the_other_pane(self):
        self.start(1, 2)
        d = termsess.pane_path(self.key, 2)
        doc, locked, go = (d / "state.json").read_text(), threading.Event(), threading.Event()

        def restart():                                                      # mid start: its state.json is away
            with termsess._lock(self.key, 2):
                (d / "state.json").unlink()
                locked.set()
                go.wait(10)
                (d / "state.json").write_text(doc)
        t = threading.Thread(target=restart, daemon=True)
        t.start()
        self.assertTrue(locked.wait(10))
        threading.Timer(0.2, go.set).start()
        self.assertEqual(termsess.forget(self.key, 1), "forgotten")         # a pane mid start counts as the other one
        t.join(10)
        self.assertEqual(self.ids(), [2])

    def test_close_pane1_failed_start_is_still_listed(self):
        self.start(1, 2)
        termsess.stop(self.key, 1)
        with mock.patch.object(termsess.subprocess, "Popen", side_effect=OSError(35, "no fork")):
            with self.assertRaises(OSError):
                termsess.start(self.key, str(self.repo), 1)
        self.assertFalse((termsess.pane_path(self.key, 1) / "state.json").exists())
        self.assertEqual(self.ids(), [1, 2])                                # nobody closed it
        self.assertEqual(self.close(1)[0], 200)                             # and it closes like any other
        self.assertEqual(self.ids(), [2])

    def test_close_pane1_list_does_not_wait_for_a_start(self):
        self.start(1, 2)
        d, got = termsess.pane_path(self.key, 2), []
        doc = (d / "state.json").read_text()
        with termsess._lock(self.key, 2), termsess._Flock(d):               # a slow start holds both
            (d / "state.json").unlink()
            t = threading.Thread(target=lambda: got.append(termsess.listed(self.key)), daemon=True)
            t.start()
            t.join(5)
            (d / "state.json").write_text(doc)                              # the teardown finds its host by it
            self.assertEqual(got, [[1, 2]])

    def test_close_pane1_not_started_again_by_a_restart(self):
        self.start(1, 2)
        self.close(1)
        with self.assertRaisesRegex(termsess.TermError, "closed meanwhile"):     # every restart passes a prelude
            termsess.start(self.key, str(self.repo), 1, prelude=b"old")
        item = {"key": self.key, "repo": str(self.repo), "pane": 1}
        self.assertEqual(stopall_parts.start_pane(item, {}, "Ve", "now"), ("skipped", "it was closed"))
        out = termrestart.after_rename([(self.key, 1)], [str(self.repo)], str(self.repo))    # closed while a rename ran
        self.assertIn("closed meanwhile", out[0][2])
        self.assertEqual(self.ids(), [2])
        d = termsess.pane_path(self.key, 2)
        termsess.stop(self.key, 2)
        (d / "state.json").unlink()                                         # a start that failed is not a Close
        self.assertEqual(termsess.start(self.key, str(self.repo), 2, prelude=b"old"), "running")


@unittest.skipIf(NODE is None, "node not installed")
class Pane1Page(unittest.TestCase):
    """x = the cards with a Close button."""
    HEAD = """
          const x = () => t.split().filter((c) => c.close).map((c) => c.k);
          const k = () => t.split().map((c) => c.k);
          const run = () => ({state: "running", exit_code: null});
    """

    def page(self, panes, body):
        return run_node("const t = await H.boot({hash: '#/terminal/mast', panes: {mast: %s}}); %s await t.openAll(); %s"
                        % (panes, self.HEAD, body))

    def test_pane1_page_close_confirms_and_shrinks(self):
        out = self.page("[null, {state: 'running'}, {state: 'running'}]", """
          const same = t.split().map((c) => [c.close.tagName, c.close.textContent, c.close.className, c.close.getAttribute("aria-label")]);
          t.split()[0].close.click(); await t.settle();
          const asked = [!!t.dialog(), %s];
          await t.answerDialog(false);
          const kept = k();
          t.split()[0].close.click(); await t.settle(); await t.answerDialog(true);
          return {same, asked, kept, closed: %s, after: [t.layout(), k(), x()], starts: %s};
        """ % (CLOSES, CLOSES, STARTS))
        self.assertEqual(out["same"][0][:3], out["same"][1][:3])               # the same x, the same place
        self.assertEqual(out["same"][0][3].replace("1", "2"), out["same"][1][3])
        self.assertEqual(out["asked"], [True, []])
        self.assertEqual(out["kept"], ["pane1", "pane2"])
        self.assertEqual(out["closed"], [1])
        self.assertEqual(out["after"], ["tgrid n1", ["pane2"], []])            # the last one has no x
        self.assertEqual(out["starts"], [])

    def test_pane1_page_closed_one_is_not_drawn_nor_started_on_reopen(self):
        out = self.page("[null, null, {state: 'stopped'}]", """
          const first = [k(), x(), %s];
          await t.go("#/terminal/labhand"); await t.go("#/terminal/mast"); await t.timers.fire();
          return {first, again: k(), starts: t.ts.log.filter((l) => l.path === '/api/term/start' && l.body.repo === 'mast').length};
        """ % STARTS)
        self.assertEqual(out, {"first": [["pane2"], [], []], "again": ["pane2"], "starts": 0})

    def test_pane1_page_no_claude_pane_still_starts_pane1(self):
        out = self.page("[{state: 'running'}]", "return [k(), x(), %s];" % STARTS)
        self.assertEqual(out, [["pane0", "pane1"], ["pane0"], [1]])

    def test_pane1_page_x_follows_plus_and_close(self):
        out = self.page("[null, {state: 'running'}]", """
          const r = [x()];
          t.add(); await t.settle(); r.push(x());
          t.split()[0].close.click(); await t.settle(); await t.answerDialog(true); r.push([k(), x()]);
          t.add(); await t.settle(); r.push([k(), x()], %s);
          return r;
        """ % STARTS)
        self.assertEqual(out, [[], ["pane1", "pane2"], [["pane2"], []], [["pane1", "pane2"], ["pane1", "pane2"]], [2, 1]])

    def test_pane1_page_poll_adds_and_removes_cards_and_x(self):
        out = self.page("[null, {state: 'running'}]", """
          const p = t.ts.panes.mast, r = [x()];
          p[2] = run(); await t.timers.fire(); await t.settle(); r.push([k(), x()]);
          p[1] = null; await t.timers.fire(); await t.settle(); r.push([k(), x()]);
          p[5] = run(); await t.timers.fire(); await t.settle(); r.push([k(), x()]);   // started elsewhere
          r.push(%s);
          return r;
        """ % STARTS)
        self.assertEqual(out, [[], [["pane1", "pane2"], ["pane1", "pane2"]], [["pane2"], []], [["pane2", "pane5"], ["pane2", "pane5"]], []])

    def test_pane1_page_reconnect_never_revives_a_closed_one(self):
        out = self.page("[null, {state: 'running'}, {state: 'running'}]", """
          t.ts.panes.mast[1] = null;                          // closed on the phone: the socket drops here
          t.WS.all.find((w) => w.url.endsWith("pane=1")).drop();
          await t.timers.fire(); await t.settle();
          return [k(), x(), %s];
        """ % STARTS)
        self.assertEqual(out, [["pane2"], [], []])

    def test_pane1_page_unread_list_draws_nothing_and_is_read_again(self):
        out = run_node("""
          const t = await H.boot({hash: "#/", panes: {mast: [null, null, {state: "running"}]}}); %s
          t.ts.fail["/api/term/panes"] = "busy";
          await t.go("#/terminal/mast");
          const bad = [k(), txt(t.page().byClass("tgrid")[0])];
          delete t.ts.fail["/api/term/panes"];
          await t.timers.fire(); await t.settle();
          return [bad, k(), x(), %s];
        """ % (self.HEAD, STARTS))
        self.assertEqual(out[0][0], [])
        self.assertIn("Could not read the panes", out[0][1])
        self.assertEqual(out[1:], [["pane2"], [], []])

    def test_pane1_page_refused_close_keeps_the_card(self):
        out = self.page("[null, {state: 'running'}, {state: 'running'}]", """
          t.ts.panes.mast[2] = null;                          // the other one went meanwhile
          t.split()[0].close.click(); await t.settle(); await t.answerDialog(true);
          const msg = t.split()[0].c.byClass("tmsg")[0].textContent;
          await t.timers.fire(); await t.settle();
          return [msg, k(), x()];
        """)
        self.assertIn("last Claude pane", out[0])
        self.assertEqual(out[1:], [["pane1"], []])

    def test_pane1_page_removed_card_drops_its_question(self):
        new = "t.split()[0].c.findAll((e) => e.tagName === 'BUTTON' && e.textContent === 'New conversation')[0].click()"
        for ask in ("t.split()[0].close.click()", new):
            out = self.page("[null, {state: 'running'}, {state: 'running'}]", """
              %s; await t.settle();
              const before = !!t.dialog();
              t.ts.panes.mast[1] = null;                        // closed on the phone meanwhile
              await t.timers.fire(); await t.settle();
              return [before, k(), !!t.dialog(), %s];
            """ % (ask, CLOSES))
            self.assertEqual(out, [True, ["pane2"], False, []])

    def test_pane1_page_question_of_another_card_stays(self):
        out = self.page("[null, {state: 'running'}, {state: 'running'}, {state: 'running'}]", """
          t.split()[1].close.click(); await t.settle();
          t.ts.panes.mast[1] = null;
          await t.timers.fire(); await t.settle();
          const r = [k(), !!t.dialog()];
          await t.answerDialog(true);
          return [r, %s];
        """ % CLOSES)
        self.assertEqual(out, [[["pane2", "pane3"], True], [2]])


if __name__ == "__main__":
    unittest.main()
