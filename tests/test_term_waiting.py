# -*- coding: utf-8 -*-
"""Round 2: which Claude panes wait for Ve. The hook's states (`termhook`: question / permission / elicitation /
asked at a turn's end), the reader (`termwait`: cleared when Ve types), the macOS notifier (`termnotify`: argv, no
shell, one per episode, one per repo per minute, `term_notify` off switch, no Claude text)."""
import io
import json
import os
import subprocess
import sys
import time
from unittest import mock

from mac_only import mac_branch
from term_helpers import TermBase

from ccbridge import config, termhook, termlaunch, termnotify, termsess, termwait


def act(d):
    return json.loads((d / "activity.json").read_text())


def line(kind, content):
    role = "assistant" if kind == "assistant" else "user"
    return json.dumps({"type": kind, "message": {"role": role, "content": content}})


def stand_in(test):
    """The pid of a harmless process that plays a pane's host (never this process: the cleanup kills every host_pid
    it finds in a state.json); one per test, reaped at its end."""
    p = getattr(test, "_stand_in", None)
    if p is None:
        p = test._stand_in = subprocess.Popen(["/bin/sleep", "600"])
        test.addCleanup(lambda: (p.kill(), p.wait()))
    return p.pid


class WaitBase(TermBase):
    def pane(self, key="k1", pane=1, repo="/x/my-repo", running=True):
        d = termsess.pane_dir(key, pane)
        (d / "started.json").write_text(json.dumps({"key": key, "pane": pane, "repo": repo}))
        (d / "state.json").write_text(json.dumps({"state": "running" if running else "exited", "host_pid": stand_in(self)}))
        return d

    def hook(self, d, event, payload=None):
        termhook.update(str(d), event, payload or {})

    def transcript(self, *lines):
        p = self.tmp / "t.jsonl"
        p.write_text("\n".join(lines) + "\n")
        return {"transcript_path": str(p)}


class TestWaitingStates(WaitBase):
    def test_term_waiting_states_dialogs(self):
        d = self.pane()
        for event, kind in (("askq", "question"), ("perm", "permission"), ("elicit", "elicitation")):
            self.hook(d, "prompt")
            self.hook(d, event)
            self.assertEqual((act(d)["state"], act(d)["ask"]), ("waiting", kind))
            self.assertEqual(termwait.pane_ask(str(d))[0], kind)
        self.hook(d, "askq")
        self.hook(d, "askdone")                                    # the question was answered
        self.assertEqual((act(d)["state"], act(d)["ask"]), ("busy", None))
        self.assertEqual(termwait.pane_ask(str(d)), (None, None))

    def test_term_waiting_states_turn_end_question_only(self):
        d = self.pane()
        ask = self.transcript(line("user", "do it"), line("assistant", [{"type": "text", "text": "Done.\n\nShould "
                                                                         "I also push it?**"}]),
                              line("assistant", [{"type": "tool_use", "name": "x"}]))
        self.hook(d, "stop", ask)
        self.assertEqual(act(d)["ask"], "asked")
        plain = self.transcript(line("user", "go"), line("assistant", [{"type": "text", "text": "Is it ok? Yes.\n\n"
                                                                        "All tests pass."}]))
        self.hook(d, "stop", plain)                                # a turn that simply ended waits for nothing
        self.assertEqual((act(d)["state"], act(d)["ask"]), ("idle", None))
        notext = self.transcript(line("assistant", [{"type": "text", "text": "Earlier turn?"}]), line("user", "go"),
                                 line("assistant", [{"type": "tool_use", "name": "x"}]))
        self.hook(d, "stop", notext)                               # this turn had no text: the old one never counts
        self.assertIsNone(act(d)["ask"])
        self.hook(d, "stop", {"last_assistant_message": "Which one do you want?"})
        self.assertEqual(act(d)["ask"], "asked")
        self.hook(d, "stop", {"transcript_path": str(self.tmp / "missing.jsonl")})
        self.assertIsNone(act(d)["ask"])

    def test_term_waiting_states_only_boolean_stored(self):
        d = self.pane()
        self.hook(d, "stop", self.transcript(line("user", "x"), line("assistant", "SECRET-TEXT here?")))
        raw = (d / "activity.json").read_text()
        self.assertNotIn("SECRET", raw)
        self.assertEqual(set(json.loads(raw)), {"state", "event", "at", "agents", "turn", "first", "wait_at", "ask",
                                                "ask_at"})

    def test_term_waiting_states_bounded_read_of_a_big_transcript(self):
        d = self.pane()
        big = [line("user", "x" * 1000) for _ in range(800)]           # ~800 KB, more than TAIL_MAX
        self.hook(d, "stop", self.transcript(*big, line("assistant", "Ready to merge?")))
        self.assertEqual(act(d)["ask"], "asked")
        with mock.patch("builtins.open", side_effect=OSError("boom")):
            self.assertFalse(termhook.asked(self.transcript(line("assistant", "x?"))))

    def test_term_waiting_states_cleared_by_prompt_start_and_typing(self):
        d = self.pane()
        self.hook(d, "perm")
        self.hook(d, "prompt")
        self.assertIsNone(act(d)["ask"])
        self.hook(d, "askq")
        self.hook(d, "start", {"source": "resume"})
        self.assertIsNone(act(d)["ask"])
        self.hook(d, "perm")
        self.hook(d, "substart", {"agent_id": "a"})                  # other events keep it
        self.assertEqual(act(d)["ask"], "permission")
        at = act(d)["ask_at"]
        (d / "input.json").write_text(json.dumps({"at": at + 1, "draft": True}))   # a key that answers nothing
        self.assertEqual(termwait.pane_ask(str(d))[0], "permission")
        (d / "input.json").write_text(json.dumps({"at": at + 1, "draft": True, "digit": at + 1}))
        self.assertEqual(termwait.pane_ask(str(d)), (None, None))
        self.hook(d, "stop", {"last_assistant_message": "Go on?"})
        at = act(d)["ask_at"]
        (d / "input.json").write_text(json.dumps({"at": at + 1, "draft": True}))   # typing, not sent yet
        self.assertEqual(termwait.pane_ask(str(d))[0], "asked")
        (d / "input.json").write_text(json.dumps({"at": at + 2, "draft": False, "sent": at + 2}))  # Enter
        self.assertEqual(termwait.pane_ask(str(d)), (None, None))

    def test_term_waiting_states_idle_after_esc_drops_dialogs_keeps_asked(self):
        d = self.pane()
        self.hook(d, "perm")
        self.hook(d, "idle")
        self.assertIsNone(act(d)["ask"])
        self.hook(d, "stop", {"last_assistant_message": "Go on?"})
        self.hook(d, "idle")
        self.assertEqual(act(d)["ask"], "asked")

    def test_term_waiting_states_ended_pane_and_all_waiting(self):
        a, b, c = self.pane("k1", 1), self.pane("k1", 3), self.pane("k2", 2, running=False)
        self.pane("k3", 1)
        for d, ev in ((a, "perm"), (b, "askq"), (c, "perm")):
            self.hook(d, ev)
        w = termwait.all_waiting()
        self.assertEqual(sorted(w), ["k1"])                             # k2's host ended, k3 waits for nothing
        self.assertEqual([(x["pane"], x["kind"]) for x in w["k1"]], [(1, "permission"), (3, "question")])
        self.assertEqual(termwait.all_waiting(names=True)["k1"][0]["name"], "my-repo")

    def test_term_waiting_states_hooks_registered_and_cli(self):
        h = termlaunch.hooks()
        args = {(ev, e.get("matcher")): e["hooks"][0]["command"].split()[-2] for ev, es in h.items() for e in es}
        self.assertEqual(args[("PreToolUse", "AskUserQuestion")], "askq")
        self.assertEqual(args[("PostToolUse", "AskUserQuestion")], "askdone")
        self.assertEqual(args[("Notification", "permission_prompt")], "perm")
        self.assertEqual(args[("Notification", "elicitation_dialog|elicitation_url_dialog")], "elicit")
        d = self.pane()
        script = os.path.join(os.path.dirname(termhook.__file__), "termhook.py")
        r = subprocess.run([sys.executable, "-I", script, "askq", str(d)], input=b"{}", capture_output=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
        self.assertEqual(act(d)["ask"], "question")


class TestWaitingNotify(WaitBase):
    def notifier(self, waiting):
        self.calls, self.now = [], [1000.0]
        return termnotify.Notifier(run=self.calls.append, clock=lambda: self.now[0], waiting=lambda: waiting)

    def test_term_waiting_notify_argv_no_shell_no_claude_text(self):
        w = {"k1": [{"pane": 2, "kind": "permission", "at": 5.0, "name": 'evil" & do shell script "x\n'}]}
        n = self.notifier({})
        n.round()                                                       # first round: seeds
        n.waiting = lambda: w
        self.assertEqual(len(n.round()), 1)
        a = self.calls[0]
        self.assertEqual(a[0], "/usr/bin/osascript")
        self.assertEqual(a[1:7], ["-e", "on run argv", "-e",
                                  'display notification (item 1 of argv) with title "ccbridge"', "-e", "end run"])
        self.assertEqual(a[7], "--")
        self.assertEqual(a[8], 'evil" & do shell script "x: pane 2 is waiting for you (permission)')
        self.assertEqual(len(a), 9)                                     # the text only as an argv item

    @mac_branch(termnotify)
    def test_term_waiting_notify_real_run_uses_no_shell(self):
        n = termnotify.Notifier(waiting=lambda: {})
        with mock.patch.object(subprocess, "run") as run:
            n.run(["/usr/bin/osascript", "x"])
        self.assertNotIn("shell", run.call_args.kwargs)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/osascript", "x"])

    def test_term_waiting_notify_text_from_name_and_pane_only(self):
        d = self.pane("k1", 4, repo="/x/proj")
        self.hook(d, "stop", {"last_assistant_message": "CLAUDE-SAYS-THIS should I?"})
        n = termnotify.Notifier(run=[].append, waiting=lambda: termwait.all_waiting(names=True))
        n.seen = {}
        sent = n.round()
        self.assertEqual(sent, ["proj: pane 4 is waiting for you (question)"])

    def test_term_waiting_notify_one_per_episode_and_debounce(self):
        ws = {"k1": [{"pane": 1, "kind": "permission", "at": 1.0, "name": "r"}]}
        n = self.notifier(ws)
        n.waiting = lambda: {}
        n.round()
        n.waiting = lambda: ws
        self.assertEqual(len(n.round()), 1)
        self.assertEqual(n.round(), [])                                  # same episode: once
        ws["k1"].append({"pane": 2, "kind": "question", "at": 2.0, "name": "r"})
        self.now[0] += 30
        self.assertEqual(n.round(), [])                                  # same repo within a minute: held back
        self.now[0] += 31
        self.assertEqual(n.round(), ["r: pane 2 is waiting for you (question)"])   # still waiting: posted now
        ws["k2"] = [{"pane": 1, "kind": "asked", "at": 3.0, "name": "s"}]
        self.assertEqual(len(n.round()), 1)                              # another repo: not limited
        ws["k1"][0]["at"] = 9.0                                          # pane 1 answered, waits again: new episode
        self.now[0] += 61
        self.assertEqual(n.round(), ["r: pane 1 is waiting for you (permission)"])
        self.assertEqual(len(self.calls), 4)

    def test_term_waiting_notify_seeds_at_start_and_off_switch(self):
        ws = {"k1": [{"pane": 1, "kind": "permission", "at": 1.0, "name": "r"}]}
        n = self.notifier(ws)
        self.assertEqual(n.round(), [])                                  # waiting before the server started
        self.assertEqual(n.round(), [])
        (self.home / "config.json").write_text(json.dumps({"term_notify": False}))
        ws["k1"].append({"pane": 2, "kind": "question", "at": 2.0, "name": "r"})
        self.assertFalse(termnotify.enabled())
        self.assertEqual(n.round(), [])
        self.assertEqual(self.calls, [])
        self.assertIs(config.load()["term_notify"], False)
        (self.home / "config.json").write_text(json.dumps({"term_notify": True}))
        self.assertEqual(n.round(), [])                                  # back on: what waits now counts as seen
        self.assertTrue(config.DEFAULTS["term_notify"])

    def test_term_waiting_notify_loop_runs_and_stops(self):
        class N:
            count = 0

            def round(self):
                N.count += 1
                raise RuntimeError("one failing round never stops the loop")
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            done = termnotify.start_loop(every=0.01, notifier=N(), awake=mock.Mock(), closed=mock.Mock())
            end = time.time() + 60
            while N.count < 3 and time.time() < end:
                time.sleep(0.01)
            done.set()
        self.assertGreaterEqual(N.count, 3)
