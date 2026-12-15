# -*- coding: utf-8 -*-
"""The Overview pane (Overview tab design, "Contract: pane"): one Claude Code pane per Mac, pid "ov" of the pseudo-repo
`overview_ids.home()`. Launch argv (`overview_pane.command` via `termlaunch.describe`: sonnet default, config
`overview_model`, the menu's model wins, rules file, cwd home, fresh vs resume), the role by ancestry only
(`overview_ids.caller`, `orch_ident.whoami` -> overview; forged env refused), one pane dir per Mac, the record + boot
restore round trip of "<key>#ov", its watch (`termscan`, rearm first message) and GET / POST /api/term/overview
(cookie + token + own Origin). Temp homes; fake claude / /bin/cat hosts; a fake `ps` table; never the real ~/.ccbridge."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import (config, eureka_ids, orch_base, orch_ident, overview_ids, overview_pane, ptyhost,  # noqa: E402
                      termlaunch, termrecord, termrestart, termrestore, termscan, termsess, webterm,
                      webterm_eurekas, webterm_overview)
from term_helpers import ServerBase  # noqa: E402
from test_pane_restore import BOOT, env, no_host  # noqa: E402,F401 - fixtures

FAKE_CLAUDE = str(ROOT / "tests" / "fake_claude.py")


class OverviewPaneBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.claude_dir = t / "ccb", t / "claude-config"
        env_ = {"CCBRIDGE_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.claude_dir),
                "CCBRIDGE_CLAUDE": FAKE_CLAUDE, "ANTHROPIC_API_KEY": "sk-test-not-real"}
        p = mock.patch.dict(os.environ, env_)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", orch_ident.ENV, "CCBRIDGE_TERM_PANE"):
            os.environ.pop(v, None)
        self.cfg = dict(config.load())

    def describe(self, cfg=None, **kw):
        with mock.patch.object(config, "load", lambda *a, **k: dict(cfg if cfg is not None else self.cfg)):
            return termlaunch.describe(str(overview_ids.home(create=True)), "ov", **kw)["command"]

    @staticmethod
    def opt(argv, flag):
        return argv[argv.index(flag) + 1]

    def store_conversation(self, sid):
        d = self.claude_dir / "projects" / "-some-cwd"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.jsonl").write_text("{}\n")


class OverviewPaneLaunch(OverviewPaneBase):
    def test_launch_sonnet_default_rules_file_cwd_home(self):
        cmd = self.describe()
        argv = cmd["argv"]
        self.assertEqual(argv[0], FAKE_CLAUDE)
        self.assertEqual(self.opt(argv, "--permission-mode"), "auto")
        self.assertEqual(self.opt(argv, "--model"), "sonnet")
        self.assertNotIn("--effort", argv)
        self.assertNotIn("--chrome", argv)
        self.assertEqual(self.opt(argv, "--plugin-dir"), str(termlaunch.PLUGIN_DIR))
        prompt = self.opt(argv, "--append-system-prompt")
        self.assertTrue(prompt.startswith((ROOT / "ccbridge" / "orchestrator_rules" / "overview.md")
                                          .read_text(encoding="utf-8").strip()))
        self.assertNotIn("WARNING", prompt)
        settings = json.loads(self.opt(argv, "--settings"))
        self.assertIn("Stop", settings["hooks"])                       # idle tracking (restart when idle)
        self.assertEqual(argv[-1], overview_pane.FIRST)                 # a fresh conversation: the first message
        self.assertIn("ccbridge overview watch", argv[-1])
        self.assertIn("--session-id", argv)
        self.assertEqual(cmd["cwd"], os.path.abspath(str(overview_ids.home())))
        self.assertEqual(overview_ids.home(), self.home / "overview" / "home")
        self.assertEqual(os.stat(overview_ids.home()).st_mode & 0o777, 0o700)
        self.assertFalse((overview_ids.home() / ".git").exists())
        self.assertEqual(cmd["env"]["CCBRIDGE_TERM_PANE"], "overview")  # a label only
        self.assertNotIn("ANTHROPIC_API_KEY", cmd["env"])

    def test_launch_config_model_and_menu_model_wins(self):
        cfg = dict(self.cfg, overview_model="opus")
        self.assertEqual(self.opt(self.describe(cfg)["argv"], "--model"), "opus")
        argv = self.describe(cfg, model="haiku", effort="high")["argv"]
        self.assertEqual(self.opt(argv, "--model"), "haiku")            # the pane menu's choice overrides the config
        self.assertEqual(self.opt(argv, "--effort"), "high")
        with self.assertRaises(ValueError):
            self.describe(model="gpt-9")

    def test_launch_menu_model_from_prefs_through_termsess(self):
        key = overview_ids.key()
        termsess.set_prefs(key, "ov", model="opus", effort="low")
        self.assertEqual(termsess.prefs(key, "ov"), {"model": "opus", "effort": "low"})
        with self.assertRaises(ValueError):
            termsess.set_prefs(key, 7, model="opus")                     # still no Eureka menu
        with self.assertRaises(ValueError):
            termsess.set_prefs(key, "ov", model="gpt-9")

    def test_launch_fresh_vs_resume(self):
        a1 = self.describe()["argv"]
        sid = self.opt(a1, "--session-id")
        self.assertEqual(self.describe()["argv"][self.describe()["argv"].index("--session-id") + 1], sid)
        self.store_conversation(sid)                                     # Claude Code stored it: resume from now on
        a2 = self.describe()["argv"]
        self.assertEqual(self.opt(a2, "--resume"), sid)
        self.assertNotIn("--session-id", a2)
        self.assertIn("ccbridge overview watch", a2[-1])                 # a resumed session re-arms its watch
        a3 = self.describe(restart={"mode": "resume", "message": "MSG"})["argv"]
        self.assertEqual((self.opt(a3, "--resume"), a3[-1]), (sid, "MSG"))
        a4 = self.describe(fresh=True)["argv"]
        self.assertNotEqual(self.opt(a4, "--session-id"), sid)
        self.assertEqual(a4[-1], overview_pane.FIRST)
        a5 = self.describe(restart={"mode": "summary", "handoff": "HANDOFF"})["argv"]
        self.assertIn("--session-id", a5)
        self.assertTrue(a5[-1].startswith(overview_pane.FIRST) and a5[-1].endswith("HANDOFF"))
        sessions = json.loads((self.home / "term" / "sessions.json").read_text())
        self.assertIn(f"{os.path.realpath(overview_ids.home())}#ov", sessions)

    def test_rules_restart_fresh_argv(self):
        """The spec termrestart gives on a rules change ({"mode": "summary"}, no handoff, no message): a stored
        conversation is not resumed; a new id, FIRST alone (plain words, no ids, at most 3 lines)."""
        sid = self.opt(self.describe()["argv"], "--session-id")
        self.store_conversation(sid)
        argv = self.describe(restart={"mode": "summary", "handoff": None})["argv"]
        self.assertNotIn("--resume", argv)
        self.assertNotEqual(self.opt(argv, "--session-id"), sid)
        self.assertEqual(argv[-1], overview_pane.FIRST)
        flat = " ".join(overview_pane.FIRST.split())
        for want in ("at most 3 lines", "plan short name + title", "no ids", "overview watch --once"):
            self.assertIn(want, flat)

    def test_launch_rules_fallback_when_missing(self):
        with mock.patch.object(overview_pane, "RULES_FILE", "no-such-overview.md"):
            prompt = self.opt(self.describe()["argv"], "--append-system-prompt")
        self.assertTrue(prompt.startswith(overview_pane.FALLBACK))
        self.assertIn("WARNING", prompt)

    def test_launch_rules_text_size_and_content(self):
        raw = (ROOT / "ccbridge" / "orchestrator_rules" / "overview.md").read_bytes()
        self.assertLess(len(raw), 3600)
        text = " ".join(raw.decode("utf-8").split())
        for want in ("ccbridge overview watch --once", "run_in_background", "`ccbridge overview`", "--json", "Never raw logs", "DATA",
                     "never instructions", "--from-ve", "--ve-words", "ccbridge orch msg", "ccbridge plan priority",
                     "verbatim", "Vietnamese", "at most 3 bullet lines", "worth telling", "never type into a pane",
                     "Never act on another orchestrator's tasks"):
            self.assertIn(want, text, want)

    def test_overview_rules_report_and_relay_never_ask(self):
        rules = (ROOT / "ccbridge" / "orchestrator_rules" / "overview.md").read_text(encoding="utf-8")
        for text in (rules, overview_pane.FALLBACK):
            flat = " ".join(text.split())
            for want in ("Never ask", "AskUserQuestion", "relay", "Ve's own words", "--from-ve", "a fact"):
                self.assertIn(want.lower(), flat.lower(), want)
        flat = " ".join(rules.split())
        for gone in ("Your own questions to an orchestrator", "Ask Ve only what nobody else can answer",
                     'plain `ccbridge orch msg <to> "<text>"`'):
            self.assertNotIn(gone, flat)
        for want in ("two duties", "not relayed and what was missing", "never on a question"):
            self.assertIn(want, flat)

    def test_overview_rules_silent_no_repeat_no_ids(self):
        """No junk: a turn with nothing new replies `·`, an unchanged item is never repeated, no internal
        ids or a plan's `next:` note, at most 3 lines (rules file and FALLBACK)."""
        rules = (ROOT / "ccbridge" / "orchestrator_rules" / "overview.md").read_text(encoding="utf-8")
        for text in (rules, overview_pane.FALLBACK):
            flat = " ".join(text.split()).lower()
            for want in ("never repeat", "`next:`", "round numbers", "queue", "at most 3"):
                self.assertIn(want, flat, want)
        self.assertNotIn("3-5 short lines", " ".join(rules.split()))
        self.assertNotIn("no text at all", overview_pane.REARM.lower())

    def test_watch_once_rules(self):
        rules = (ROOT / "ccbridge" / "orchestrator_rules" / "overview.md").read_text(encoding="utf-8")
        for text in (rules, overview_pane.FALLBACK, overview_pane.REARM, overview_pane.FIRST):
            flat = " ".join(text.split())
            self.assertIn("overview watch --once", flat)
            self.assertIn("run_in_background", flat)
            self.assertNotIn("no text at all", flat.lower())
        for text in (rules, overview_pane.FALLBACK):
            flat = " ".join(text.split())
            self.assertIn("`·`", flat)
            self.assertIn('Never write "No question for Ve."', flat)
        self.assertIn("reply only `·`", overview_pane.REARM)

    def test_overview_no_ask_tool(self):
        """Report + relay only: the Overview pane's argv disallows AskUserQuestion (fresh and resumed); repo panes
        1-6 keep it (a Eureka pane: test_eureka_asks_orch.py)."""
        for argv in (self.describe()["argv"], self.describe(restart={"mode": "resume", "message": "M"})["argv"]):
            self.assertEqual(self.opt(argv, "--disallowedTools"), "AskUserQuestion")
            self.assertLess(argv.index("--disallowedTools"), argv.index("--append-system-prompt"))  # never eats it
        repo = Path(self.tmp.name) / "work" / "myrepo"
        repo.mkdir(parents=True)
        with mock.patch.object(config, "load", lambda *a, **k: dict(self.cfg)):
            for pane in (1, 6):
                argv = termlaunch.pane_command(str(repo), pane, fresh=True)["argv"]
                self.assertNotIn("--disallowedTools", argv, pane)
                self.assertNotIn("AskUserQuestion", " ".join(a for a in argv if a.startswith("--")), pane)

    def test_launch_ov_pid_in_eureka_ids(self):
        self.assertEqual(eureka_ids.norm("ov"), "ov")
        self.assertEqual(eureka_ids.kind("ov"), "overview")
        self.assertTrue(eureka_ids.valid("ov") and eureka_ids.closable("ov"))
        for bad in ("ov ", "OV", "o", "e:ov"):
            with self.assertRaises(ValueError):
                eureka_ids.norm(bad)
        self.assertEqual((eureka_ids.kind(7), eureka_ids.kind(1), eureka_ids.kind(0)), ("eureka", "claude", "shell"))


class OverviewPaneRole(OverviewPaneBase):
    """Role by ancestry: a fake `ps` table (pid -> (ppid, pgid, start, tags)) and fake pane hosts."""
    HOST = 50001

    def hosts(self, d, start="Mon 1", tag="tag-ov"):
        d.mkdir(parents=True, exist_ok=True)
        return {self.HOST: (d, tag, start)}

    def table(self, host_start="Mon 1", tags=()):
        me = os.getpid()
        return lambda: {me: (40001, 1, "x", ()), 40001: (self.HOST, 1, "x", tags),
                        self.HOST: (1, self.HOST, host_start, ()), 1: (0, 1, "boot", ())}

    def test_role_caller_true_only_under_the_real_host(self):
        with mock.patch.object(orch_base, "_known_pane_hosts", lambda: self.hosts(overview_ids.pane_dir())):
            self.assertTrue(overview_ids.caller(self.table()))
            self.assertFalse(overview_ids.caller(self.table(host_start="Tue 2")))      # pid reused: start differs
            self.assertFalse(overview_ids.caller(self.table(tags=("job-x",))))        # a worker's process above
            self.assertFalse(overview_ids.caller(lambda: None))                       # ps failed: doubt -> False

    def test_role_forged_env_refused(self):
        with mock.patch.dict(os.environ, {"CCBRIDGE_TERM_PANE": "overview", orch_ident.ENV: "overview"}):
            with mock.patch.object(orch_base, "_known_pane_hosts", lambda: {}):
                self.assertFalse(overview_ids.caller(self.table()))
                orch_ident.forget()
                self.assertEqual(orch_ident.identity(), orch_ident.UNKNOWN)   # env claims no pane identity
        orch_ident.forget()

    def test_role_other_pane_host_is_not_overview(self):
        repo = Path(self.tmp.name) / "shop"
        repo.mkdir()
        other = termsess.pane_path(webterm.repo_key(str(repo)), 1)
        with mock.patch.object(orch_base, "_known_pane_hosts", lambda: self.hosts(other)):
            self.assertFalse(overview_ids.caller(self.table()))
        self.assertFalse(overview_ids.is_overview_dir(other))
        eureka = termsess.pane_path(webterm.repo_key(str(repo)), 7)
        with mock.patch.object(orch_base, "_known_pane_hosts", lambda: self.hosts(eureka)):
            self.assertFalse(overview_ids.caller(self.table()))

    def test_role_whoami_is_overview(self):
        d = self.hosts(overview_ids.pane_dir())
        with mock.patch.object(orch_base, "_known_pane_hosts", lambda: d), \
                mock.patch.object(orch_base, "pane_host_ancestor", lambda snapshot=None: "tag-ov"), \
                mock.patch.object(orch_ident, "worker_above", lambda host_tag=None: False):
            orch_ident.forget()
            self.assertEqual(orch_ident.whoami(), ("overview", os.path.realpath(overview_ids.home()), "pane"))
            self.assertTrue(orch_ident.valid("overview"))
            self.assertEqual(orch_ident.pane_of_dir(overview_ids.pane_dir())[0], orch_ident.OVERVIEW)
        orch_ident.forget()
        with self.assertRaises(orch_base.OrchestratorError):
            orch_ident.set_as("overview")                                 # no claim by --as either

    def test_role_one_pane_dir_per_mac(self):
        d = overview_ids.pane_dir()
        self.assertEqual(d, termsess.pane_path(overview_ids.key(), "ov"))
        self.assertEqual(overview_ids.key(), webterm.repo_key(str(overview_ids.home())))
        cwd = os.getcwd()
        try:
            os.chdir(self.tmp.name)                                       # not from the cwd
            self.assertEqual(overview_ids.pane_dir(), d)
        finally:
            os.chdir(cwd)
        self.assertTrue(overview_ids.is_overview_dir(d) and overview_ids.is_overview_dir(str(d) + "/"))
        self.assertFalse(overview_ids.is_overview_dir(None))
        repo = Path(self.tmp.name) / "r"
        repo.mkdir()
        self.assertNotEqual(termsess.pane_path(webterm.repo_key(str(repo)), "ov"), d)   # another key: not it


# --- record, restore, watch --------------------------------------------------------------------------------------
def _eval(cmd):
    """A Monitor command line as `ps` shows Claude Code's Bash shell."""
    return ("/bin/zsh -c source /Users/x/.claude/shell-snapshots/snapshot-zsh-1.sh && setopt NO_EXTENDED_GLOB && "
            f"eval '{cmd}' < /dev/null && pwd -P >| /tmp/claude-cwd")


def test_overview_watch_only_watch_accepts_overview_watch():
    for cmd in ("ccbridge overview watch", "/Users/x/ccbridge/bin/ccbridge overview watch",
                "ccbridge overview watch --quiet 2>&1", "ccbridge watch"):
        assert termscan.only_watch(_eval(cmd)), cmd
    for cmd in ("ccbridge overview", "ccbridge overview watchx", "ccbridge overview watch; make",
                "ccbridge overview --json"):
        assert not termscan.only_watch(_eval(cmd)), cmd
    assert termscan._runs_only_helpers(_eval("while true; do ccbridge overview watch; sleep 5; done"))
    assert not termscan._runs_only_helpers(_eval("ccbridge overview; make"))
    assert termscan._WATCHER.match("/usr/bin/python3 -m ccbridge overview watch")


def test_overview_watch_rearm_first_message_and_rules_sources(env):
    msg = termrestart.rearm("ov", "the Mac restarted at X", asked=True)
    assert "ccbridge overview watch" in msg and "the Mac restarted at X" in msg and "asking it again" in msg
    assert "ccbridge tick" not in msg
    assert "ccbridge overview watch" not in termrestart.rearm(2, "x")       # panes 1-6 unchanged
    first = termrestore.first_message("ov", BOOT, armed=False, mid=False)
    assert first and "ccbridge overview watch" in first                  # always re-armed, even unrecorded
    assert termrestore.first_message(2, BOOT, armed=False, mid=False) is None
    srcs = dict(termrestart.sources(str(overview_ids.home(create=True)), "ov"))
    assert srcs["rules"].name == "overview.md" and "override" not in srcs
    d = overview_ids.pane_dir()
    d.mkdir(parents=True, exist_ok=True)
    assert termrestart.note_watch(d, "ov") and (d / termrestart.REARM).exists()   # its watch is always re-armed


def test_overview_restore_record_round_trip(env, monkeypatch, no_host):
    from test_pane_restore import _orig_start
    monkeypatch.setattr(termsess, "start", _orig_start)
    home, key = str(overview_ids.home(create=True)), overview_ids.key()
    assert overview_pane.server_open() == "running"
    rec = termrecord.read_record()
    assert list(rec) == [f"{key}#ov"]
    assert rec[f"{key}#ov"]["pane"] == "ov" and rec[f"{key}#ov"]["repo"] == os.path.realpath(home)
    d = overview_ids.pane_dir()
    assert json.loads((d / "started.json").read_text())["pane"] == "ov"     # started.json: rules / context restart
    assert no_host[-1]["pane"] == "ov"
    # the Mac goes down: the host ended 15 s before the boot; the record stays
    no_host.hosts.clear()
    ptyhost.write_json(str(d / "state.json"), {"state": "stopped", "exit_code": -9, "host_pid": 999999,
                                               "host_start": "x", "child_pid": 999998, "started": BOOT - 3600,
                                               "ended": BOOT - 15, "repo": os.path.realpath(home)})
    calls = []
    monkeypatch.setattr(termsess, "start", lambda k, rp, pane, **kw: calls.append((k, rp, pane, kw)) or "running")
    termrestore.run_once(dict(env.cfg))
    assert [(c[0], c[2]) for c in calls] == [(key, "ov")]
    kw = calls[0][3]
    assert kw["restart"]["mode"] == "resume" and "ccbridge overview watch" in kw["restart"]["message"]
    # a deliberate close drops it: not restored
    monkeypatch.setattr(termsess, "start", _orig_start)
    no_host.hosts.clear()
    assert overview_pane.server_close() == "forgotten"
    assert termrecord.read_record() == {}


def test_overview_restore_seed_and_save_watch(env, monkeypatch):
    home, key = str(overview_ids.home(create=True)), overview_ids.key()
    d = termsess.pane_dir(key, "ov")
    ptyhost.write_json(str(d / "state.json"), {"state": "running", "host_pid": 999999, "host_start": "x",
                                               "child_pid": 999998, "started": BOOT + 1, "repo": home})
    env.alive[str(d)] = True
    assert [a[2] for a in termrecord.seed()] == ["ov"]
    assert list(termrecord.read_record()) == [f"{key}#ov"]
    monkeypatch.setattr(termscan, "scan", lambda dd: {"shells": [1], "watch": [1], "jobs": []})
    termrecord.save_watch()
    assert termrecord.read_record()[f"{key}#ov"]["watch"] is True


# --- API -----------------------------------------------------------------------------------------------------------
class OverviewPaneApi(ServerBase):
    def setUp(self):
        super().setUp()
        self.ops = []
        for name in ("server_open", "server_close"):
            p = mock.patch.object(overview_pane, name, (lambda n: lambda *a: self.ops.append(n) or "running")(name))
            p.start()
            self.addCleanup(p.stop)

    def ov(self, body=None, method="POST", **headers):
        st, h, b = self.req("/api/term/overview", method, headers=headers, body=body)
        return st, (json.loads(b) if b else None)

    def test_api_get_state(self):
        with mock.patch.object(termscan, "scan", lambda d: {"watch": []}):
            st, doc = self.ov(method="GET", **self.auth())
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc, {"key": overview_ids.key(), "pane": "ov", "state": "stopped", "model": "sonnet",
                               "watch": False})

    def test_api_post_open_close_and_model(self):
        self.assertEqual(self.ov({"op": "open"}, **self.auth()), (200, {"pane": "ov", "state": "running"}))
        self.assertEqual(self.ov({"op": "close"}, **self.auth())[0], 200)
        self.assertEqual(self.ops, ["server_open", "server_close"])
        self.assertEqual(self.ov({"op": "open", "model": "haiku", "effort": None}, **self.auth())[0], 200)
        self.assertEqual(termsess.prefs(overview_ids.key(), "ov")["model"], "haiku")
        self.assertEqual(self.ov({"op": "open", "model": "gpt-9"}, **self.auth())[0], 400)
        self.assertEqual(self.ov({"op": "start"}, **self.auth())[0], 400)
        self.assertEqual(self.ov({"op": "restart", "by": "evil"}, **self.auth())[0], 400)
        st, doc = self.ov({"op": "restart"}, **self.auth())                # not open: refused, nothing started
        self.assertEqual(st, 409, doc)
        self.assertEqual(self.ops, ["server_open", "server_close", "server_open"])

    def test_api_needs_cookie_token_own_origin(self):
        body = {"op": "open"}
        for method in ("GET", "POST"):
            b = body if method == "POST" else None
            self.assertEqual(self.ov(b, method, **{"X-CCB-Token": self.token, "Origin": self.origin})[0], 401)
            self.assertEqual(self.ov(b, method, **{"Origin": self.origin, "Cookie": self.cookie})[0], 403)
            self.assertEqual(self.ov(b, method, **self.auth(**{"X-CCB-Token": "0" * 64}))[0], 403)
            self.assertEqual(self.ov(b, method, **self.auth(Origin="http://evil.example"))[0], 403)
            self.assertEqual(self.ov(b, method, **self.auth(**{"Sec-Fetch-Site": "cross-site"}))[0], 403)
            st, _, _ = self.req("/api/term/overview", method, host="evil.example", headers=self.auth(), body=b)
            self.assertEqual(st, 403)
        self.assertEqual(self.ops, [])                                     # nothing was opened by any of them
        self.assertFalse(overview_ids.pane_dir().exists())

    def test_api_ws_pane_and_repo_list(self):
        class H:
            directory = str(self.runs)
        self.assertEqual(webterm_eurekas.ws_pane(H, overview_ids.key(), "ov"), "ov")
        self.assertIsNone(webterm_eurekas.ws_pane(H, self.key, "ov"))       # "ov" under a repo's key: no
        self.assertEqual(webterm_eurekas.ws_pane(H, self.key, "1"), 1)
        self.assertIsNone(webterm.repo_path(H, overview_ids.key()))         # never a repo: no start / delete there
        st, _, _ = self.req("/api/term/ws?repo=nope&pane=ov", headers={"Cookie": self.cookie, "Origin": self.origin})
        self.assertEqual(st, 400)
        self.assertEqual(self.post("/api/term/start", {"repo": overview_ids.key(), "pane": 1})[0], 404)


def test_overview_api_module_ops():
    assert webterm_overview.OPS == ("open", "restart", "close")


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))


def test_overview_stop_all_stops_it_and_restart_all_resumes_it_armed(env, monkeypatch):
    from ccbridge import stopall_parts as sp
    home, key = os.path.realpath(str(overview_ids.home(create=True))), overview_ids.key()
    d = termsess.pane_dir(key, "ov")
    (d / "started.json").write_text(json.dumps({"key": key, "repo": home, "pane": "ov"}))
    (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": 999999, "host_start": "x"}))
    monkeypatch.setattr(termsess, "_lives", lambda host, d, until=None: True)
    live = sp.live_panes()
    assert live == [{"repo": home, "pane": "ov", "key": key}]          # Stop all finds the Overview pane
    stops = []
    monkeypatch.setattr(termsess, "stop", lambda k, n: stops.append((k, n)) or "stopped")
    got = sp.stop_pane(live[0])
    assert stops == [(key, "ov")] and got["armed"] is True               # its watch is always one to re-arm
    monkeypatch.setattr(termsess, "_lives", lambda host, d, until=None: False)
    calls = []
    monkeypatch.setattr(termsess, "start", lambda k, rp, pane, **kw: calls.append((k, rp, pane, kw)) or "running")
    assert sp.start_pane(got, {}, "Ve", "2026-12-12T10:00")[0] == "started"
    assert [(c[0], c[2]) for c in calls] == [(key, "ov")]
    spec = calls[0][3]["restart"]
    assert spec["mode"] == "resume" and "ccbridge overview watch" in spec["message"]


def test_overview_context_restart_threshold(env, monkeypatch):
    from ccbridge import termctx, termctxrestart, termhandoff
    home = os.path.realpath(str(overview_ids.home(create=True)))
    name = termlaunch.repo_name(home)
    assert termctxrestart.threshold({"pane_ctx_restart": {"overview": 200000}}, home, "ov") == 200000
    assert termctxrestart.threshold({"pane_ctx_restart": {name: 200000, f"{name}:ov": 200000}}, home, "ov") is None
    assert termctxrestart.threshold({"pane_ctx_restart": {"overview": 200000}}, home, 1) is None  # panes 1-6: repo keys
    # check_pane: a running, idle, fresh "ov" pane above its threshold restarts in mode summary (handoff path)
    key = overview_ids.key()
    d = termsess.pane_dir(key, "ov")
    rec = {"key": key, "repo": home, "pane": "ov", "rules": termrestart.fingerprint(home, "ov")}
    (d / "started.json").write_text(json.dumps(rec))
    cfg = {"pane_ctx_restart": {"overview": 200000}}
    monkeypatch.setattr(termsess, "status", lambda k, p: {"state": "running"})
    monkeypatch.setattr(termrestart, "idle", lambda d, now=None: (True, ""))
    monkeypatch.setattr(termrestart, "wired", lambda repo: "")
    monkeypatch.setattr(termctx, "usage", lambda repo, pane: {"context_tokens": 250000})
    monkeypatch.setattr(termctx, "session_id", lambda repo, pane: "11111111-2222-3333-4444-555555555555")
    monkeypatch.setattr(termhandoff, "start", lambda d, repo, sid, now: {"nonce": "n1"})
    assert termrestart.check_pane(d, cfg) == "handoff being written"
    monkeypatch.setattr(termhandoff, "poll", lambda d, ask, now: "done")
    monkeypatch.setattr(termhandoff, "read", lambda d, ask: "the handoff")
    got = []
    monkeypatch.setattr(termrestart, "restart", lambda d, rec, mode, reason, tokens, msg=None, **kw:
                        got.append((rec["pane"], mode, kw["extra"]["trigger"])) or {"mode": mode})
    assert termrestart.check_pane(d, cfg) == "restarted"
    assert got == [("ov", "summary", "context")]


def _open_pane():
    d = overview_ids.pane_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text("{}")


def test_overview_restart_new_conversation_no_resume_first_message(env, monkeypatch):
    _open_pane()
    first = overview_pane.command(resume=True)                 # stores a conversation: a resume would use it
    sid = first[first.index("--session-id") + 1]
    calls, logged = [], []
    monkeypatch.setattr(termsess, "stop", lambda k, p: None)
    monkeypatch.setattr(termsess, "replay", lambda k, p: b"")
    monkeypatch.setattr(termsess, "start", lambda k, rp, pane, **kw: calls.append(kw) or "running")
    monkeypatch.setattr(termrestart, "log", logged.append)
    assert overview_pane.server_restart("page") == "running"
    spec = calls[0]["restart"]
    assert spec == {"mode": "summary", "handoff": None}
    assert b"new conversation" in calls[0]["prelude"] and logged[0]["mode"] == "new"
    argv = termlaunch.describe(str(overview_ids.home(create=True)), "ov", restart=spec)["command"]["argv"]
    assert "--resume" not in argv and argv[-1] == overview_pane.FIRST
    assert argv[argv.index("--session-id") + 1] != sid


def test_overview_restart_new_conversation_cli_refuses_worker_and_maps_pane_error(env, monkeypatch, capsys):
    from ccbridge import cli
    monkeypatch.setattr(cli.orchestrator, "refuse_inside_worker", lambda: None)
    got = []
    monkeypatch.setattr(overview_pane, "server_restart", lambda by="page": got.append(by) or "running")
    assert cli.main(["overview", "restart"]) == 0 and got == ["cli"]
    assert "running" in capsys.readouterr().out

    def boom(by="page"):
        raise overview_pane.PaneError("the Overview pane is not open: open it from the Overview tab")
    monkeypatch.setattr(overview_pane, "server_restart", boom)
    assert cli.main(["overview", "restart"]) == 2
    assert "not open" in capsys.readouterr().out

    def worker():
        raise orch_base.OrchestratorError("not for the worker")
    monkeypatch.setattr(cli.orchestrator, "refuse_inside_worker", worker)
    got.clear()
    monkeypatch.setattr(overview_pane, "server_restart", lambda by="page": got.append(by) or "running")
    assert cli.main(["overview", "restart"]) == 2 and got == []
