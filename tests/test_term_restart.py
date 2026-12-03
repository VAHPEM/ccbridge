# -*- coding: utf-8 -*-
"""Claude panes restart by themselves when their rules change (`ccbridge.termrestart`, `termhook`): rule
fingerprints and the stale marker (pane_rules_stale), restart only when idle (pane_restart_waits), the conversation
and the earlier output kept (pane_restart_context). Real PTY hosts on a temporary home, harmless children (`sh`,
`cat`), never `claude`: the hook signals are written as Claude Code's hooks would (`termhook.py`)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from term_helpers import PATH, ROOT, TermBase, key_of, wait_until

from ccbridge import config, eureka_launch, ptyhost, termctx, termhandoff, termlaunch, termrestart, termsess

HOOK = str(ROOT / "ccbridge" / "termhook.py")
REAL_WIRED = termrestart.wired          # RestartBase stands it in


class Cmd:
    """A pane command factory that records each call (fresh, restart, model / effort) and runs `cat`."""

    def __init__(self):
        self.calls = []

    def __call__(self, repo_path, pane, *, fresh=False, restart=None, **choice):
        self.calls.append({"pane": pane, "fresh": fresh, "restart": restart, **choice})
        n = len(self.calls)
        script = f"printf 'START-{n}\\n'; exec /bin/cat"
        if pane == 2:   # a background Bash command of Claude Code: argv names shell-snapshots
            script = "/bin/sh -c 'sleep 60; :' /x/shell-snapshots/snap.sh & " + script
        return {"argv": ["/bin/sh", "-c", script], "cwd": repo_path, "env": {"PATH": PATH, "TERM": "xterm"}}


class RestartBase(TermBase):
    def setUp(self):
        super().setUp()
        rules = self.tmp / "rules"
        shutil.copytree(termlaunch.RULES_DIR / "plugin", rules / "plugin")
        (rules / "rules.md").write_text("rules v1\n")
        (rules / "eureka.md").write_text("eureka v1\n")
        self.rules = rules
        for p in (mock.patch.object(termlaunch, "RULES_DIR", rules),
                  mock.patch.object(termlaunch, "PLUGIN_DIR", rules / "plugin"),
                  mock.patch.object(termctx, "usage", lambda repo, pane: {"context_tokens": self.tokens}),
                  mock.patch.object(termrestart, "wired", lambda repo: self.wiring)):
            p.start()
            self.addCleanup(p.stop)
        self.tokens, self.wiring = 1000, ""
        self.cmd = Cmd()
        p = mock.patch.object(termsess, "pane_command", self.cmd)     # what a restart's start runs
        p.start()
        self.addCleanup(p.stop)
        self.key = key_of(self.repo)
        self.cfg = dict(config.load(), pane_auto_restart=True, pane_resume_max_tokens=150000)

    def start(self, pane=1):
        self.assertEqual(termsess.start(self.key, str(self.repo), pane, command=self.cmd), "running")
        return termsess.pane_path(self.key, pane)

    def host(self, pane=1):
        return termsess.read_state(termsess.pane_path(self.key, pane)).get("host_pid")

    def hook(self, d, event, payload=None):
        """Run termhook.py as the pane's --settings command does: the pane dir on its command line, no env var."""
        env = {k: v for k, v in os.environ.items() if k != termlaunch.DIR_VAR}
        subprocess.run([sys.executable, "-I", HOOK, event, str(d)], input=json.dumps(payload or {}), text=True,
                       env=env, check=True, timeout=20)

    def fork(self, script):
        """The handoff fork (`termhandoff`) runs `script` (sh; $1 = the handoff file, $2 = the nonce) in place of
        the real program; the pane's conversation id is known."""
        argv = lambda prog, sid, p, nonce: ["/bin/sh", "-c", script, "fork", str(p), nonce]  # noqa: E731
        for p in (mock.patch.object(termhandoff, "argv", argv),
                  mock.patch.object(termctx, "session_id", lambda repo, pane: "11111111-2222-3333-4444-555555555555")):
            p.start()
            self.addCleanup(p.stop)

    def round_until(self, want, pane=1):
        got = []
        ok = wait_until(lambda: got.append(self.check(pane)) or got[-1] == want, timeout=20)
        self.assertTrue(ok, got[-5:])

    def output(self, pane=1):
        """The running pane's replay ring as a fresh client sees it."""
        s = termsess.attach(self.key, pane)
        self.assertIsNotNone(s)
        rd, out = ptyhost.MsgReader(), b""
        s.settimeout(0.5)
        try:
            while True:
                data = s.recv(65536)
                if not data:
                    break
                out += b"".join(p for k, p in rd.feed(data) if k == b"o")
        except OSError:
            pass
        s.close()
        return out

    def check(self, pane=1):
        return termrestart.check_pane(termsess.pane_path(self.key, pane), self.cfg)

    def change_rules(self):
        (self.rules / "rules.md").write_text("rules v2\n")


class TestRulesStale(RestartBase):
    def test_pane_rules_stale_fingerprint_sources(self):
        repo, other = str(self.repo), str(self.tmp)
        fp1, fp7 = termrestart.fingerprint(repo, 1), termrestart.fingerprint(repo, 7)
        self.assertEqual(fp1, termrestart.fingerprint(repo, 3))
        self.change_rules()
        fp1b = termrestart.fingerprint(repo, 1)
        self.assertNotEqual(fp1, fp1b)
        self.assertEqual(fp7, termrestart.fingerprint(repo, 7), "pane 7 does not load rules.md")
        (self.rules / "eureka.md").write_text("eureka v2\n")
        self.assertNotEqual(fp7, termrestart.fingerprint(repo, 7))
        skill = next(p for p in (self.rules / "plugin").rglob("*") if p.is_file())
        before = (termrestart.fingerprint(repo, 1), termrestart.fingerprint(repo, 7))
        skill.write_text(skill.read_text() + "\nmore\n")
        self.assertNotEqual(before[0], termrestart.fingerprint(repo, 1))
        self.assertNotEqual(before[1], termrestart.fingerprint(repo, 7))
        a, b = termrestart.fingerprint(repo, 1), termrestart.fingerprint(other, 1)
        ov = termlaunch.override_path(termlaunch.repo_name(repo))
        ov.parent.mkdir(parents=True, exist_ok=True)
        ov.write_text("notes\n")
        self.assertNotEqual(a, termrestart.fingerprint(repo, 1), "the repo's override is a source")
        self.assertEqual(b, termrestart.fingerprint(other, 1), "another repo's override is not")

    def test_pane_rules_stale_recorded_at_start_and_marked(self):
        d1, d0 = self.start(1), self.start(0)
        rec = json.loads((d1 / "started.json").read_text())
        self.assertEqual((rec["key"], rec["pane"], rec["repo"]), (self.key, 1, os.path.realpath(self.repo)))
        self.assertEqual(rec["rules"], termrestart.fingerprint(str(self.repo), 1))
        self.assertFalse((d0 / "started.json").exists(), "pane 0 records no rules")
        self.assertEqual(termctx.pane_entry(self.key, str(self.repo), 1)["rules"]["stale"], False)
        self.change_rules()
        m = termctx.pane_entry(self.key, str(self.repo), 1)["rules"]
        self.assertEqual((m["stale"], m["auto"]), (True, True))
        self.assertNotIn("rules", termctx.pane_entry(self.key, str(self.repo), 0))
        self.assertEqual(termrestart.check_all(self.cfg).get((self.key, 0)), None, "pane 0 is never checked")

    def test_pane_rules_stale_only_affected_repo(self):
        other = self.tmp / "other"
        other.mkdir()
        self.start(1)
        okey = key_of(other)
        termsess.start(okey, str(other), 1, command=self.cmd)
        ov = termlaunch.override_path("other")
        ov.parent.mkdir(parents=True, exist_ok=True)
        ov.write_text("new notes\n")
        self.assertTrue(termrestart.marker(okey, 1)["stale"])
        self.assertFalse(termrestart.marker(self.key, 1)["stale"])

    def test_pane_rules_stale_before_fingerprints_never_auto(self):
        d = self.start(1)
        ptyhost.write_json(str(d / "started.json"), {"model": None, "effort": None})
        self.hook(d, "stop")
        m = termrestart.marker(self.key, 1)
        self.assertEqual((m["stale"], m["auto"]), (True, False))
        pid = self.host()
        self.assertNotEqual(self.check(), "restarted")
        termrestart.check_all(self.cfg)
        self.assertEqual(pid, self.host())

    def test_pane_rules_stale_hooks_in_settings(self):
        for st in (termlaunch.settings(), eureka_launch.settings()):
            h = st["hooks"]
            for ev in ("SessionStart", "UserPromptSubmit", "Stop", "Notification", "SubagentStart", "SubagentStop"):
                self.assertIn(ev, h)
                self.assertIn("termhook.py", h[ev][0]["hooks"][0]["command"])
            matchers = {e["matcher"]: e["hooks"][0]["command"].split()[-2] for e in h["Notification"]}
            self.assertEqual(matchers["idle_prompt"], "idle")
            self.assertEqual(matchers["permission_prompt"], "perm")           # waiting too (termhook.STATES)
            self.assertEqual(h["SessionStart"][0]["matcher"], "startup|resume|clear")
            self.assertTrue(all(e["hooks"][0]["command"].endswith(" " + termlaunch.DIR_SLOT)
                                for es in h.values() for e in es))
        self.assertIn(termlaunch.DIR_VAR, termlaunch.MARKERS, "never passed on to a nested pane / job")

    def test_pane_rules_stale_board_marker(self):
        js = (ROOT / "ccbridge" / "web" / "term.js").read_text()
        self.assertIn("rules updated: restarts when idle", js)
        self.assertIn("e.rules = rulesOf(x.rules)", js)


class TestRestartWaits(RestartBase):
    def test_pane_restart_waits_for_turn_prompt_agents(self):
        d = self.start(1)
        self.change_rules()
        pid = self.host()
        self.assertEqual(self.check(), "no hook signal yet")
        self.hook(d, "prompt")
        self.assertEqual(self.check(), "turn running")
        self.hook(d, "wait", {"notification_type": "permission_prompt"})
        self.assertEqual(self.check(), "waiting for Ve's answer")
        self.hook(d, "substart", {"agent_id": "a1"})
        self.hook(d, "stop")
        self.assertEqual(self.check(), "subagents running")
        self.assertEqual(pid, self.host(), "a busy pane is never restarted")
        self.hook(d, "substop", {"agent_id": "a1"})
        self.assertEqual(self.check(), "restarted", "checked again later: restarts once idle")
        self.assertNotEqual(pid, self.host())

    def test_pane_restart_waits_prompt_sent_during_round(self):
        d = self.start(1)
        self.change_rules()
        self.hook(d, "stop")
        pid = self.host()

        def usage(repo, pane):                       # Ve sends a prompt between the idle check and the restart
            self.hook(d, "prompt")
            return {"context_tokens": self.tokens}
        with mock.patch.object(termctx, "usage", usage):
            self.assertEqual(self.check(), "turn running")
        self.assertEqual(pid, self.host(), "a turn begun during the round is never cut off")
        self.assertIsNone(termrestart.last_restart(os.path.realpath(self.repo), 1))

    def test_pane_restart_waits_for_typing_quiet(self):
        d = self.start(1)
        self.change_rules()
        self.hook(d, "stop")
        s = termsess.attach(self.key, 1)
        ptyhost.send_msg(s, b"i", b"x\r")
        self.assertTrue(wait_until(lambda: (d / "input.json").exists()))
        s.close()
        self.assertEqual(self.check(), "typed recently")
        at = json.loads((d / "input.json").read_text())["at"]
        self.assertEqual(termrestart.check_pane(d, self.cfg, now=at + termrestart.QUIET + 1), "restarted")

    def test_pane_restart_waits_for_background_command(self):
        d = self.start(2)
        self.change_rules()
        self.hook(d, "stop")
        self.assertTrue(wait_until(lambda: termrestart._shell_children(termsess.read_state(d)["child_pid"])))
        pid = self.host(2)
        self.assertEqual(self.check(2), "background command running")
        self.assertEqual(pid, self.host(2))

    def test_pane_restart_waits_for_wiring_and_config(self):
        d = self.start(1)
        self.change_rules()
        self.hook(d, "stop")
        pid = self.host()
        self.wiring = "a worker's wiring is in the checkout"
        self.assertEqual(self.check(), self.wiring)
        self.wiring = ""
        self.cfg["pane_auto_restart"] = False
        self.assertIn("pane_auto_restart", self.check())
        self.assertEqual(pid, self.host())

    def test_pane_restart_waits_wired_checkout_detected(self):
        self.assertEqual(REAL_WIRED(str(self.repo)), "")
        (self.repo / ".mcp.json").write_text('{"mcpServers": {"beacon": {}}}')
        self.assertIn("wiring", REAL_WIRED(str(self.repo)))

    def test_pane_restart_waits_never_pane0_and_loop(self):
        self.start(0)
        d = self.start(1)
        self.change_rules()
        self.hook(d, "stop")
        p0 = self.host(0)
        out = termrestart.check_all(self.cfg)
        self.assertEqual(out[(self.key, 1)], "restarted")
        self.assertEqual(p0, self.host(0))
        calls = []
        with mock.patch.object(termrestart, "check_all", lambda: calls.append(1)):
            done = termrestart.start_loop(every=0.02)
            self.assertTrue(wait_until(lambda: len(calls) >= 2))
            done.set()
            time.sleep(0.1)

    def test_pane_restart_waits_hook_script(self):
        d = self.tmp / "pd"
        d.mkdir()
        self.hook(d, "start")
        self.assertEqual(json.loads((d / "activity.json").read_text())["state"], "idle")
        self.hook(d, "prompt")
        self.hook(d, "substart", {"agent_id": "x"})
        doc = json.loads((d / "activity.json").read_text())
        self.assertEqual((doc["state"], doc["agents"]), ("busy", ["x"]))
        r = subprocess.run([sys.executable, HOOK, "stop"], input="not json", text=True, capture_output=True,
                           env={"PATH": PATH, termlaunch.DIR_VAR: str(d)})
        self.assertEqual((r.returncode, r.stdout), (0, ""), "no pane dir: a no-op, never a failure")


class TestRestartContext(RestartBase):
    def test_pane_restart_context_short_resumes_with_output(self):
        termsess.set_prefs(self.key, 1, model="sonnet", effort="high")
        d = self.start(1)
        old_fp = json.loads((d / "started.json").read_text())["rules"]
        self.assertTrue(wait_until(lambda: b"START-1" in self.output()))
        self.change_rules()
        self.hook(d, "stop")
        self.assertEqual(self.check(), "restarted")
        last = self.cmd.calls[-1]
        self.assertEqual(last["restart"], {"mode": "resume"})
        self.assertEqual((last["model"], last["effort"], last["fresh"]), ("sonnet", "high", False))
        out = wait_until(lambda: (lambda o: o if b"START-2" in o else None)(self.output()))
        self.assertIsNotNone(out)
        i1, isep, i2 = out.index(b"START-1"), out.index(b"rules updated"), out.index(b"START-2")
        self.assertTrue(i1 < isep < i2, out)
        self.assertEqual(out.count(b"pane restarted"), 1)
        e = termrestart.last_restart(os.path.realpath(self.repo), 1)
        self.assertEqual((e["mode"], e["old"], e["new"]), ("resume", old_fp, termrestart.fingerprint(str(self.repo), 1)))
        self.assertFalse(termrestart.marker(self.key, 1)["stale"])

    def test_pane_restart_context_long_forks_handoff_then_summary(self):
        d = self.start(1)
        self.change_rules()
        self.hook(d, "prompt")
        self.hook(d, "stop")
        self.tokens = 200000
        self.fork('printf "<!-- ccbridge handoff %s -->\\nHANDOFF: goal X, task t1 open\\n" "$2" > "$1"')
        pid = self.host()
        self.assertEqual(self.check(), "handoff being written")
        self.assertEqual(pid, self.host(), "the pane is not touched while its fork writes")
        self.assertFalse((d / "input.json").exists(), "nothing typed into the pane")
        self.round_until("restarted")
        last = self.cmd.calls[-1]
        self.assertEqual(last["restart"]["mode"], "summary")
        self.assertIn("HANDOFF: goal X", last["restart"]["handoff"])
        self.assertNotIn("ccbridge handoff", last["restart"]["handoff"], "the nonce line is not passed on")
        self.assertEqual(termrestart.last_restart(os.path.realpath(self.repo), 1)["mode"], "summary")
        self.assertTrue(wait_until(lambda: b"new conversation with a handoff" in self.output()))

    def test_pane_restart_context_no_handoff_falls_back_to_resume(self):
        d = self.start(1)
        self.change_rules()
        self.hook(d, "stop")
        self.tokens = 200000
        self.fork("exit 3")
        self.assertEqual(self.check(), "handoff being written")
        self.round_until("restarted")
        self.assertEqual(self.cmd.calls[-1]["restart"], {"mode": "resume"})
        self.assertIn("no handoff (done)", termrestart.last_restart(os.path.realpath(self.repo), 1)["reason"])

    def test_pane_restart_context_config_keys(self):
        cfg = config.load()
        self.assertEqual((cfg["pane_auto_restart"], cfg["pane_resume_max_tokens"]), (True, 150000))
        path = self.home / "config.json"
        for bad in ({"pane_resume_max_tokens": 0}, {"pane_resume_max_tokens": True}, {"pane_auto_restart": "yes"}):
            path.write_text(json.dumps(bad))
            with self.assertRaises(SystemExit):
                config.load()
        path.unlink()


class TestRestartArgv(unittest.TestCase):
    """termlaunch / eureka_launch argv of a restart (fake claude, scratch homes)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.claude_dir, self.repo = t / "cc", t / "work" / "myrepo"
        self.repo.mkdir(parents=True)
        env = {"CCBRIDGE_HOME": str(t / "ccb"), "CLAUDE_CONFIG_DIR": str(self.claude_dir),
               "CCBRIDGE_CLAUDE": str(ROOT / "tests" / "fake_claude.py")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def store(self, sid):
        d = self.claude_dir / "projects" / "-x"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.jsonl").write_text("{}\n")

    def test_pane_restart_context_argv_resume_and_summary(self):
        sid, _ = termlaunch.session_for(str(self.repo), 1)
        self.store(sid)
        a = termlaunch.pane_command(str(self.repo), 1, restart={"mode": "resume"})["argv"]
        self.assertEqual(a[a.index("--resume") + 1], sid)
        b = termlaunch.pane_command(str(self.repo), 1, restart={"mode": "summary", "handoff": "HAND"})["argv"]
        self.assertEqual(b[-1], "HAND")
        self.assertNotIn("--resume", b)
        self.assertNotEqual(b[b.index("--session-id") + 1], sid, "a new conversation")
        with self.assertRaises(ValueError):
            termlaunch.pane_command(str(self.repo), 0, restart={"mode": "resume"})

    def test_pane_restart_context_eureka_argv(self):
        a = eureka_launch.command(str(self.repo))
        sid = a[a.index("--session-id") + 1]
        self.store(sid)
        r = eureka_launch.command(str(self.repo), resume=True)
        self.assertEqual(r[-2:], ["--resume", sid])
        h = eureka_launch.command(str(self.repo), handoff="HAND")
        self.assertTrue(h[-1].endswith("\n\nHAND"))
        self.assertNotEqual(h[h.index("--session-id") + 1], sid)


if __name__ == "__main__":
    unittest.main()


class TestRulesMarkerPage(unittest.TestCase):
    """The Terminal page's marker (term.js) on the fake board of tests/test_web_terminal.py."""

    def test_pane_rules_stale_marker_on_page(self):
        from test_web_terminal import run_node
        out = run_node("""
          const p = (rules) => ({state: "running", exit_code: null, started: {model: null, effort: null}, rules});
          const now = Date.now() / 1000;
          const t = await H.boot({shell: true, hash: "#/terminal/mast", panes: {mast: [p(),
            p({stale: true, auto: true, waiting: "turn running", last: null}),
            p({stale: false, auto: true, waiting: null, last: {at: now - 5, mode: "summary", reason: "rules updated (a -> b)"}}),
            p({stale: true, auto: false, waiting: null, last: null})]}});
          await t.openAll();
          const of = (i) => t.cards()[i].byClass("tctx").slice(1).map((e) => [e.textContent, e.className, e.getAttribute("title")]);
          const shown = [1, 2, 3].map(of);
          t.ts.panes.mast[1].rules = {stale: false, auto: true, waiting: null, last: null};
          await t.timers.fire();
          return {shown, after: of(1)};
        """)
        s1, s2, s3 = out["shown"]
        self.assertEqual(s1[0][:2], ["rules updated: restarts when idle", "tctx amber"])
        self.assertIn("now: turn running", s1[0][2])
        self.assertEqual(s2[0][:2], ["restarted: rules updated", "tctx amber"])
        self.assertIn("handoff summary", s2[0][2])
        self.assertEqual(s3[0][:2], ["rules updated: Restart to apply (keeps the conversation)", "tctx amber"])
        self.assertEqual(out["after"][0][:2], ["", "tctx amber hidden"])

    def test_pane_restart_context_page_reattaches_restarted_pane(self):
        from test_web_terminal import run_node
        out = run_node("""
          const p = () => ({state: "running", exit_code: null, started: {model: null, effort: null}});
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p(), p()]}});
          await t.openAll();
          const ws = t.WS.all.slice(-1)[0];
          ws.recv('{"type":"exit","code":null}');
          await t.settle();
          const exited = txt(t.cards()[1].byClass("tst")[0]);
          const n = t.WS.all.length;
          await t.timers.fire();
          await t.settle();
          return {exited, more: t.WS.all.length > n, word: txt(t.cards()[1].byClass("tst")[0])};
        """)
        self.assertIn("exited", out["exited"])
        self.assertTrue(out["more"], "a new socket to the restarted pane")
        self.assertEqual(out["word"], "running")


class TestRestartRecordCleared(RestartBase):
    def test_pane_restart_context_start_clears_old_request(self):
        d = self.start(1)
        ptyhost.write_json(str(d / "restart.json"), {"rules": "old", "asked": 1.0})
        self.hook(d, "stop")
        termsess.stop(self.key, 1)
        self.start(1)
        self.assertFalse((d / "restart.json").exists(), "a handoff request never outlives its session")
        self.assertFalse((d / "activity.json").exists(), "nor its hook signal")
