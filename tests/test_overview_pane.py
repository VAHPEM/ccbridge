# -*- coding: utf-8 -*-
"""The Overview pane is gone (the board's Home replaced it): nothing starts it, each way answers `overview_pane.GONE`. One
still open from an earlier version keeps its limited role, by ancestry only (`overview_ids.caller`, `orch_ident.whoami`;
forged env refused), is never restarted and can be stopped. Temp homes; fake hosts; a fake `ps` table; never the real
~/.ccbridge."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import (config, eureka_ids, orch_base, orch_ident, overview_ids, overview_pane, ptyhost,  # noqa: E402
                      termlaunch, termrecord, termrestore, termscan, termsess, webterm,
                      webterm_eurekas)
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


class OverviewPaneGone(OverviewPaneBase):
    def test_no_launch(self):
        for kw in ({}, {"fresh": True}, {"model": "opus"}, {"restart": {"mode": "resume", "message": "M"}}):
            with self.assertRaisesRegex(ValueError, "The Overview pane is gone"):
                self.describe(**kw)
        self.assertEqual(len(overview_pane.GONE.split(". ")), 1)          # one sentence

    def test_repo_panes_keep_the_question_tool(self):
        repo = Path(self.tmp.name) / "work" / "myrepo"
        repo.mkdir(parents=True)
        for pane in (1, 6):
            argv = termlaunch.pane_command(str(repo), pane, fresh=True)["argv"]
            denied = argv[argv.index("--disallowedTools") + 1].split(",") if "--disallowedTools" in argv else []
            self.assertNotIn("AskUserQuestion", denied, pane)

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


def test_overview_restore_record_round_trip(env, monkeypatch, no_host):
    from test_pane_restore import _orig_start
    monkeypatch.setattr(termsess, "start", _orig_start)
    home, key = str(overview_ids.home(create=True)), overview_ids.key()
    assert termsess.start(key, home, "ov") == "running"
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
    assert calls == []                              # no page shows or stops it any more: it stays closed
    # a deliberate close drops it: not restored
    monkeypatch.setattr(termsess, "start", _orig_start)
    no_host.hosts.clear()
    assert termsess.forget(key, "ov") == "forgotten"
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


def test_overview_stop_all_stops_it_and_restart_all_leaves_it(env, monkeypatch):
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
    assert stops == [(key, "ov")]
    monkeypatch.setattr(termsess, "_lives", lambda host, d, until=None: False)
    calls = []
    monkeypatch.setattr(termsess, "start", lambda k, rp, pane, **kw: calls.append((k, rp, pane, kw)) or "running")
    assert sp.start_pane(got, {}, "Ve", "2026-12-12T10:00") == ("skipped", overview_pane.GONE)
    assert calls == []


def test_overview_restart_command_refuses_and_stops_nothing(env, monkeypatch, capsys):
    from ccbridge import cli
    stops = []
    monkeypatch.setattr(termsess, "stop", lambda k, n: stops.append((k, n)))
    assert cli.main(["overview", "restart"]) == 2 and stops == []
    assert overview_pane.GONE in capsys.readouterr().out


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))
