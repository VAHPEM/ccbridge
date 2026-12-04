# -*- coding: utf-8 -*-
"""Round 3 of the pane rules restart (independent review F01-F04): an unsent multi-line draft blocks a restart
(pane_multiline_draft), the handoff fork loads no user / project / local settings (pane_fork_settings_isolated), a
handoff fork never outlives its pane's restart round (pane_fork_not_orphaned), Esc on a permission prompt ends the
wait at idle_prompt (pane_esc_permission_prompt). Real PTY hosts and hook commands; the fork is the fake claude or a
shell stand-in, never `claude`."""
import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

from term_helpers import wait_until
from test_term_restart_r2 import R2Base, _alive

from ccbridge import ptyhost, termhandoff, termhook, termrestart, termsess

ROOT = Path(__file__).resolve().parent.parent


class TestMultilineDraft(R2Base):
    def typed(self, *chunks):
        path, last = str(self.tmp / "input.json"), [0.0, False]
        for i, c in enumerate(chunks):
            termhook.typed(path, c, last, now=1000.0 + 2 * i)
        return json.loads(Path(path).read_text())["draft"]

    def test_pane_multiline_draft_newline_keys_keep_draft(self):
        for chunks in ((b"first line", b"\n"), (b"first line \\", b"\r"), (b"first line \\\r",),
                       (b"first line", b"\x1b\r"), (b"\x1b[200~pasted\rtext\r\x1b[201~",),
                       (b"a", b"\r", b"b", b"\n")):
            self.assertTrue(self.typed(*chunks), chunks)
        for chunks in ((b"one line", b"\r"), (b"x", b"\n", b"more", b"\r"), (b"x\\", b"\n", b"\x03"),
                       (b"\x1b[200~p\x1b[201~", b"\r")):
            self.assertFalse(self.typed(*chunks), chunks)

    def test_pane_multiline_draft_blocks_restart(self):
        d = self.start(1)
        self.change_rules()
        self.fire(d, "Stop", {})
        pid = self.host()
        doc = self.type(b"first line")
        doc = self.type(b"\n")                         # Ctrl-J: a new line in the input box, nothing sent
        self.assertTrue(doc["draft"])
        later = doc["at"] + termrestart.QUIET + 1
        self.assertEqual(termrestart.check_pane(d, self.cfg, now=later), "unsent input in the pane")
        self.tokens = 200000
        self.assertEqual(termrestart.check_pane(d, self.cfg, now=later), "unsent input in the pane")
        self.assertEqual(pid, self.host(), "no restart over a multi-line draft, either mode")
        self.assertFalse(self.type(b"\r")["draft"], "a plain Enter sends it")

    def type(self, data):
        s = termsess.attach(self.key, 1)
        p = termsess.pane_path(self.key, 1) / "input.json"
        old = p.read_text() if p.exists() else ""
        time.sleep(1.05)                               # past the host's once-a-second write limit
        ptyhost.send_msg(s, b"i", data)
        self.assertTrue(wait_until(lambda: p.exists() and p.read_text() != old))
        s.close()
        return json.loads(p.read_text())


class TestForkSettings(R2Base):
    def test_pane_fork_settings_isolated(self):
        a = termhandoff.argv("/x/claude", "sid-1", "/x/handoff.md", "N")
        self.assertEqual(a[a.index("--setting-sources") + 1], "", "no user / project / local settings")
        self.assertEqual(a.count("--setting-sources"), 1)
        # the fake claude takes the argv as built (an empty value stays one argument)
        d = self.start(1)
        args = self.tmp / "fork-args.jsonl"
        env = {"CCBRIDGE_CLAUDE": str(ROOT / "tests" / "fake_claude.py"), "FAKE_CLAUDE_ARGS": str(args)}
        with mock.patch.dict(os.environ, env):
            ask = termhandoff.start(d, str(self.repo), "11111111-2222-3333-4444-555555555555")
        proc = termhandoff._procs.pop(str(d))
        self.assertEqual(proc.wait(timeout=20), 0, (d / "handoff.log").read_text()[-500:])
        got = json.loads(args.read_text().splitlines()[-1])
        self.assertEqual(got[got.index("--setting-sources") + 1], "")
        settings = json.loads(got[got.index("--settings") + 1])
        self.assertEqual(set(settings), {"permissions", "disableAllHooks"})
        self.assertTrue(ask["nonce"])


class TestForkNotOrphaned(R2Base):
    def running_fork(self):
        d = termsess.pane_path(self.key, 1)
        self.fire(d, "UserPromptSubmit", {"prompt": "x"})
        self.fire(d, "Stop", {})
        self.tokens = 200000
        self.assertEqual(self.check(), "handoff being written")
        ask = json.loads((d / "restart.json").read_text())
        self.assertTrue(_alive(ask["pid"]))
        return d, ask

    def gone(self, d, ask):
        self.assertFalse((d / "restart.json").exists())
        self.assertNotIn(str(d), termhandoff._procs)
        self.assertTrue(wait_until(lambda: not _alive(ask["pid"])), "the fork's tree is killed")

    def test_pane_fork_not_orphaned(self):
        self.fork("sleep 60")
        self.start(1)
        self.change_rules()
        d, ask = self.running_fork()
        self.cfg["pane_auto_restart"] = False                    # Ve turns auto restart off
        self.assertEqual(self.check(), "auto restart off (pane_auto_restart)")
        self.gone(d, ask)
        self.cfg["pane_auto_restart"] = True
        d, ask = self.running_fork()
        (self.rules / "rules.md").write_text("rules v1\n")        # the rule change is reverted: fresh again
        self.assertEqual(self.check(), "fresh")
        self.gone(d, ask)
        self.change_rules()
        d, ask = self.running_fork()
        self.wiring = "a worker job is wired into the checkout"
        self.assertEqual(self.check(), self.wiring)
        self.gone(d, ask)
        self.wiring = ""

    def test_pane_fork_not_orphaned_by_stop_or_manual_start(self):
        self.fork("sleep 60")
        self.start(1)
        self.change_rules()
        d, ask = self.running_fork()
        termsess.stop(self.key, 1)                               # Ve stops the pane
        self.gone(d, ask)
        self.assertTrue(wait_until(lambda: termsess.status(self.key, 1)["state"] != "running", timeout=10))
        self.assertEqual(self.check(), "not running")
        self.start(1)                                            # started again by hand (fresh rules)
        (self.rules / "rules.md").write_text("rules v3\n")
        d, ask = self.running_fork()
        host = self.host()
        os.kill(host, 9)                                         # its host died: the next start is a new session
        self.assertTrue(wait_until(lambda: not _alive(host)))
        self.assertEqual(termsess.start(self.key, str(self.repo), 1, command=self.cmd), "running")
        self.gone(d, ask)

    def test_pane_fork_not_orphaned_check_all_after_stop(self):
        self.fork("sleep 60")
        self.start(1)
        self.change_rules()
        d, ask = self.running_fork()
        with mock.patch.object(termsess, "_drop_fork", lambda d: None):   # a stop that left restart.json behind
            termsess.stop(self.key, 1)
        self.assertTrue((d / "restart.json").exists())
        self.assertTrue(wait_until(lambda: termsess.status(self.key, 1)["state"] != "running", timeout=10))
        self.assertEqual(termrestart.check_all(self.cfg)[(self.key, 1)], "not running")
        self.gone(d, ask)


class TestEscPermission(R2Base):
    def test_pane_esc_permission_prompt(self):
        d = self.start(1)
        self.change_rules()
        pid = self.host()
        self.fire(d, "UserPromptSubmit", {"prompt": "edit x"})
        self.fire(d, "Notification", {"notification_type": "permission_prompt"})
        self.assertEqual(self.check(), "waiting for Ve's answer")
        self.assertEqual(pid, self.host())
        # Ve presses Esc on the dialog: the turn is interrupted, no Stop; ~60 s later Claude Code says idle_prompt
        self.fire(d, "Notification", {"notification_type": "idle_prompt", "message": "Claude is waiting for input"})
        self.assertEqual(self.act(d)["state"], "idle")
        self.assertEqual(self.check(), "restarted")
        self.assertNotEqual(pid, self.host())

    def test_pane_esc_permission_prompt_elicitation_still_waits(self):
        d = self.start(1)
        self.change_rules()
        self.fire(d, "UserPromptSubmit", {"prompt": "x"})
        self.fire(d, "Notification", {"notification_type": "elicitation_dialog"})
        self.assertEqual(self.check(), "waiting for Ve's answer", "a dialog with no idle_prompt after it waits")


if __name__ == "__main__":
    sys.exit("run with pytest")
