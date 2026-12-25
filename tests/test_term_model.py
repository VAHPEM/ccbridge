# -*- coding: utf-8 -*-
"""A pane's model / effort: a change in a running pane offers a restart that continues the conversation
(`model_apply_now`), and the pane shows what the running session was started with (`model_shown`). Page tests on the
webterm harness; server tests on a temp home with fake panes."""
import contextlib
import json
import os
import signal
import threading
import unittest

from term_helpers import alive, sh, wait_until
from test_term_v2 import V2Base
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import graphserver, termlaunch, termsess

PAGE = """
  const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [{state: "running", exit_code: null},
    {state: "running", exit_code: null, model: "sonnet", started: {model: "sonnet", effort: null}}]}});
  await t.openAll();
  const c = () => t.cards()[1];
  const [sm, se] = c().findAll((e) => e.tagName === "SELECT");
  const run = () => { const e = c().byClass("trun")[0]; return [e.textContent, e.className]; };
  const dlg = () => t.page().byClass("tconfirm").map((d) => txt(d.findAll((e) => e.tagName === "P")[0]));
  const pick = async (sel, v) => { sel.value = v; sel.dispatch("change"); await t.settle(); };
  const press = async (label) => { t.btn(t.page().byClass("tconfirm")[0], label).click(); await t.settle(); };
  const hint = () => { const h = c().byClass("thint")[0]; return [h.className, txt(h.findAll((e) => e.tagName === "SPAN")[0])]; };
  const calls = () => t.ts.log.filter((l) => /(start|stop|prefs)$/.test(l.path) && l.body.pane === 1)
    .map((l) => l.path.split("/").pop() + (l.path.endsWith("start") ? ":" + !!l.body.fresh : ""));
  const from = calls().length;
  const done = () => calls().slice(from);
"""


CLOSE = """
  const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [{state: "running", exit_code: null},
    {state: "running", exit_code: null}, {state: "running", exit_code: null, model: "fable", effort: "max"},
    {state: "running", exit_code: null}]}});
  await t.openAll();
  const asked = async (i) => { t.split()[i].close.click(); await t.settle();
    const s = txt(t.dialog().findAll((e) => e.tagName === "P")[0]); await t.answerDialog(false); return s; };
"""


@unittest.skipIf(NODE is None, "node not installed")
class ModelPage(unittest.TestCase):
    def test_model_apply_now_confirm_restarts_resuming(self):
        out = run_node(PAGE + """
          const socks = t.WS.live().length;
          await pick(sm, "fable");
          const asked = dlg();
          const before = done();
          await press("Restart");
          return {asked, before, after: done(), dlg: dlg(), run: run(), hint: hint()[0], socks: [socks, t.WS.live().length]};
        """)
        self.assertEqual(out["asked"], ["Restart Claude Code 1 with fable? The conversation continues."])
        self.assertEqual(out["before"], ["prefs"])                          # nothing stops before the yes
        self.assertEqual(out["after"], ["prefs", "stop", "start:false"])    # fresh false: the conversation resumes
        self.assertEqual((out["dlg"], out["hint"]), ([], "thint hidden"))
        self.assertEqual(out["run"], ["runs: fable", "trun"])
        self.assertEqual(out["socks"][0], out["socks"][1])                  # re-attached

    def test_model_apply_now_no_keeps_for_next_start(self):
        out = run_node(PAGE + """
          await pick(sm, "opus");
          await press("Cancel");
          return {calls: done(), hint: hint(), run: run(), saved: t.ts.panes.mast[1].model};
        """)
        self.assertEqual(out["calls"], ["prefs"])
        self.assertEqual(out["hint"], ["thint", "Model saved: applies at the next start. To switch now, type in the pane:"])
        self.assertEqual(out["run"], ["runs: sonnet", "trun diff"])
        self.assertEqual(out["saved"], "opus")

    def test_model_apply_now_effort_default_and_combined_wording(self):
        out = run_node(PAGE + """
          await pick(se, "high");
          const one = dlg();
          await press("Cancel");
          await pick(sm, "default");
          const both = dlg();
          await pick(sm, "sonnet"); await pick(se, "default");
          return {one, both, gone: dlg(), hint: hint()[1], calls: done()};
        """)
        self.assertEqual(out["one"], ["Restart Claude Code 1 with effort high? The conversation continues."])
        self.assertEqual(out["both"], ["Restart Claude Code 1 with the default model and effort high? The conversation continues."])
        self.assertEqual(out["gone"], [])                                    # back to what runs: nothing to restart
        self.assertEqual(out["hint"], "Effort saved: Claude Code 1 already runs with it.")
        self.assertEqual(out["calls"], ["prefs"] * 4)

    def test_model_apply_now_newer_choice_replaces_the_question(self):
        out = run_node(PAGE + """
          await pick(sm, "opus"); await pick(sm, "haiku");
          const asked = dlg();
          await press("Restart");
          return {asked, calls: done(), run: run()};
        """)
        self.assertEqual(out["asked"], ["Restart Claude Code 1 with haiku? The conversation continues."])
        self.assertEqual(out["calls"], ["prefs", "prefs", "stop", "start:false"])
        self.assertEqual(out["run"], ["runs: haiku", "trun"])

    def test_model_apply_now_pane_ended_meanwhile_is_not_started(self):
        out = run_node(PAGE + """
          await pick(sm, "opus");
          t.WS.all[1].recv(JSON.stringify({type: "exit", code: 1}));
          await press("Restart");
          return {calls: done(), hint: hint()[1], run: run()[1]};
        """)
        self.assertEqual(out["calls"], ["prefs"])
        self.assertEqual(out["hint"], "Model saved: applies at the next start.")
        self.assertEqual(out["run"], "trun hidden")

    def test_model_apply_now_stopped_pane_asks_nothing(self):
        out = run_node(PAGE + """
          t.btn(c(), "Stop").click(); await t.settle();
          await pick(sm, "fable");
          const asked = dlg();
          t.btn(c(), "Start").click(); await t.settle();
          return {asked, run: run()};
        """)
        self.assertEqual(out["asked"], [])
        self.assertEqual(out["run"], ["runs: fable", "trun"])

    def test_model_apply_now_started_again_meanwhile_is_not_restarted_twice(self):
        out = run_node(PAGE + """
          await pick(sm, "opus");
          t.btn(c(), "Stop").click(); await t.settle();
          t.btn(c(), "Start").click(); await t.settle();
          await press("Restart");
          return {calls: done(), run: run()};
        """)
        self.assertEqual(out["calls"], ["prefs", "stop", "start:false"])
        self.assertEqual(out["run"], ["runs: opus", "trun"])

    def test_model_apply_now_choice_still_saving_reaches_the_start(self):
        out = run_node(PAGE + """
          t.btn(c(), "Stop").click(); await t.settle();
          sm.value = "fable"; sm.dispatch("change");
          t.btn(c(), "Start").click();
          await t.settle();
          return {calls: done(), disabled: sm.getAttribute("disabled"), run: run()};
        """)
        self.assertEqual(out["calls"], ["stop", "prefs", "start:false"])
        self.assertIsNone(out["disabled"])
        self.assertEqual(out["run"], ["runs: fable", "trun"])

    def test_model_apply_now_failed_stop_does_not_start(self):
        out = run_node(PAGE + """
          await pick(sm, "opus");
          t.ts.fail["/api/term/stop"] = "nope";
          await press("Restart");
          return {calls: done(), run: run()};
        """)
        self.assertEqual(out["calls"], ["prefs", "stop"])
        self.assertEqual(out["run"], ["runs: sonnet", "trun diff"])

    def test_model_shown_in_header(self):
        out = run_node("""
          const p = (started, model) => ({state: "running", exit_code: null, started, model});
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p(), p({model: null, effort: null}, "fable"),
            p({model: "fable", effort: "max"}, "fable"), p(null)]}});
          await t.openAll();
          const of = (i) => t.cards()[i].byClass("trun").map((e) => [e.textContent, e.className]);
          const shown = [0, 1, 2, 3].map(of);
          t.btn(t.cards()[1], "Stop").click(); await t.settle();
          const stopped = of(1);
          t.ts.panes.mast[2].started = {model: "opus", effort: null};      // restarted elsewhere: the poll shows it
          await t.timers.fire();
          return {shown, stopped, polled: of(2)};
        """)
        self.assertEqual(out["shown"][0], [])                                       # the shell has no model
        self.assertEqual(out["shown"][1], [["runs: default", "trun diff"]])         # menu says fable, session does not
        self.assertEqual(out["shown"][2], [["runs: fable · max", "trun diff"]])     # the menu's effort is default
        self.assertEqual(out["shown"][3], [["runs: unknown", "trun"]])
        self.assertEqual(out["stopped"], [["", "trun hidden"]])
        self.assertEqual(out["polled"], [["runs: opus", "trun diff"]])


@unittest.skipIf(NODE is None, "node not installed")
class ModelClose(unittest.TestCase):
    def test_model_pref_persists_close_confirm_says_the_choice_goes(self):
        """Close is the one path that drops the choice (the loss Ve hit): its confirm has to say so."""
        out = run_node(CLOSE + """
          const both = await asked(2), none = await asked(3);
          const sel = t.cards()[2].findAll((e) => e.tagName === "SELECT")[1];      // effort back to default
          sel.value = "default"; sel.dispatch("change"); await t.settle(); await t.answerDialog(false);
          return [both, none, await asked(2)];
        """)
        end = "? Its session is stopped and the layout shrinks."
        self.assertEqual(out[0], "Close Claude Code 2" + end + " Its model choice (fable) and effort choice (max) are forgotten.")
        self.assertEqual(out[1], "Close Claude Code 3" + end)
        self.assertEqual(out[2], "Close Claude Code 2" + end + " Its model choice (fable) is forgotten.")


class ModelServer(V2Base):
    def setUp(self):
        super().setUp()
        self.argvs = []

        def cmd(repo, pane, fresh=False, model=None, effort=None):
            c = sh("exec cat")(repo, pane, fresh=fresh)
            real = termlaunch.pane_command(repo, pane, fresh=fresh, model=model, effort=effort)["argv"]
            self.argvs.append(real)
            c["argv"] = c["argv"] + real[1:]                  # the real launcher's flags after the fake child
            return c
        termsess.pane_command = cmd

    def entry(self, pane):
        return {x["pane"]: x for x in self.panes()}[pane]

    def choice(self, pane):
        e = self.entry(pane)
        return e["model"], e["effort"]

    def last_flags(self):
        a = self.argvs[-1]
        return a[a.index("--model") + 1], a[a.index("--effort") + 1]

    def test_model_pref_persists_stop_start_new_conversation_host_death(self):
        start = {"repo": self.key, "pane": 2}
        self.post("/api/term/prefs", dict(start, model="fable", effort="max"))     # chosen before any start
        for fresh in (False, True):                                                # start; New conversation
            self.post("/api/term/start", dict(start, fresh=fresh))
            self.assertEqual(self.last_flags(), ("fable", "max"))
            self.post("/api/term/stop", start)
            self.assertEqual(self.choice(2), ("fable", "max"))
        self.post("/api/term/start", start)
        d = termsess.pane_path(self.key, 2)
        st = json.loads((d / "state.json").read_text())
        os.kill(st["host_pid"], signal.SIGKILL)                                    # the host dies uncleanly
        with contextlib.suppress(ProcessLookupError):                              # its end may have ended the child already
            os.kill(st["child_pid"], signal.SIGKILL)
        self.assertTrue(wait_until(lambda: not alive(st["host_pid"])))
        self.assertEqual(self.choice(2), ("fable", "max"))
        self.post("/api/term/start", start)
        self.assertEqual(self.last_flags(), ("fable", "max"))

    def test_model_pref_persists_board_and_mac_restart(self):
        """Nothing is held in the server: a new server (and, after a Mac restart, dead pids and a stale socket)
        reads the same choice from the pane's directory."""
        start = {"repo": self.key, "pane": 1}
        self.post("/api/term/start", start)
        self.post("/api/term/prefs", dict(start, model="fable", effort="max"))
        self.post("/api/term/stop", start)
        d = termsess.pane_path(self.key, 1)
        (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": 2 ** 22, "child_pid": 2 ** 22,
                                                  "repo": os.path.realpath(str(self.repo))}))
        (d / "s").touch()
        self.srv.shutdown()
        self.srv.server_close()
        self.srv = graphserver.make_server(self.port, self.runs, web_dir=self.web)     # the board starts again
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        self.assertEqual(self.choice(1), ("fable", "max"))
        self.post("/api/term/start", start)
        self.assertEqual(self.last_flags(), ("fable", "max"))

    def test_model_shown_is_what_the_host_was_started_with(self):
        self.post("/api/term/start", {"repo": self.key, "pane": 1})
        self.assertEqual(self.entry(1)["started"], {"model": None, "effort": None})
        self.post("/api/term/prefs", {"repo": self.key, "pane": 1, "model": "fable", "effort": "max"})
        self.post("/api/term/start", {"repo": self.key, "pane": 1})          # already running: nothing changes
        e = self.entry(1)
        self.assertEqual((e["model"], e["started"]), ("fable", {"model": None, "effort": None}))
        self.post("/api/term/stop", {"repo": self.key, "pane": 1})
        self.assertTrue(wait_until(lambda: termsess.status(self.key, 1)["state"] != "running", timeout=10))
        self.assertNotIn("started", self.entry(1))
        self.post("/api/term/start", {"repo": self.key, "pane": 1})
        self.assertEqual(self.entry(1)["started"], {"model": "fable", "effort": "max"})
        (termsess.pane_path(self.key, 1) / "started.json").unlink()        # a host from before the record
        self.assertIsNone(self.entry(1)["started"])
        self.post("/api/term/start", {"repo": self.key, "pane": 0})
        self.assertNotIn("started", self.entry(0))

    def test_model_apply_now_restart_keeps_the_session_id(self):
        self.post("/api/term/start", {"repo": self.key, "pane": 1})
        first = self.argvs[-1]
        sid = first[first.index("--session-id") + 1]
        d = self.cfg / "projects" / "x"
        d.mkdir(parents=True)
        (d / f"{sid}.jsonl").write_text("{}\n")                            # the stored conversation
        self.post("/api/term/prefs", {"repo": self.key, "pane": 1, "model": "fable", "effort": None})
        self.post("/api/term/stop", {"repo": self.key, "pane": 1})
        self.post("/api/term/start", {"repo": self.key, "pane": 1, "fresh": False})
        again = self.argvs[-1]
        self.assertEqual(again[again.index("--resume") + 1], sid)
        self.assertEqual(again[again.index("--model") + 1], "fable")

    def test_model_default_on_resume_switches_back_from_a_chosen_model(self):
        start = {"repo": self.key, "pane": 1}
        self.post("/api/term/prefs", dict(start, model="fable", effort=None))
        self.post("/api/term/start", start)
        first = self.argvs[-1]
        sid = first[first.index("--session-id") + 1]
        d = self.cfg / "projects" / "x"
        d.mkdir(parents=True)
        (d / f"{sid}.jsonl").write_text("{}\n")                            # the stored conversation
        self.post("/api/term/prefs", dict(start, model=None, effort=None))
        self.post("/api/term/stop", start)
        self.post("/api/term/start", start)
        again = self.argvs[-1]
        self.assertEqual(again[again.index("--resume") + 1], sid)
        self.assertEqual(again[again.index("--model") + 1], "default")
        self.assertEqual(self.entry(1)["started"], {"model": "default", "effort": None})
        self.post("/api/term/stop", start)
        self.post("/api/term/start", dict(start, fresh=True))                # a new conversation needs nothing
        self.assertNotIn("--model", self.argvs[-1])


if __name__ == "__main__":
    unittest.main()
