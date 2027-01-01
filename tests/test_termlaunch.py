"""The Terminal tab launcher (`ccbridge.termlaunch`, Contract B): generated orchestrator instructions (prompt), the
argv of each pane, the child's environment, the settings (no edit denied) and the stable conversation per (repo, pane).
Hermetic: scratch CCBRIDGE_HOME and CLAUDE_CONFIG_DIR, fake claude (tests/fake_claude.py)."""
import contextlib
import json
import os
import stat
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from a_shell import SHELL
from mac_only import mac_branch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import tmp_owner  # noqa: E402
from ccbridge import config, eureka_ids, jobs, leanstart, ledgerio, orch_base, proctree, rulepack, runner, termlaunch  # noqa: E402

FAKE_CLAUDE = str(ROOT / "tests" / "fake_claude.py")


class TermBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tmp_owner.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.claude_dir = t / "ccb", t / "claude-config"
        self.repo = t / "work" / "myrepo"
        self.repo.mkdir(parents=True)
        env = {"CCBRIDGE_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.claude_dir),
               "CCBRIDGE_CLAUDE": FAKE_CLAUDE, "SHELL": SHELL}
        self.envp = mock.patch.dict(os.environ, env)
        self.envp.start()
        self.addCleanup(self.envp.stop)     # last, after a subclass's own clean-ups: a patch of `os.environ` they undo puts back what was there

    def tearDown(self):
        self.tmp.cleanup()

    def store_conversation(self, sid):
        d = self.claude_dir / "projects" / "-some-cwd"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.jsonl").write_text("{}\n")

    def argv(self, pane=1, **kw):
        return termlaunch.pane_command(str(self.repo), pane, **kw)["argv"]

    @staticmethod
    def opt(argv, flag):
        return argv[argv.index(flag) + 1]


class TestPrompt(TermBase):
    def test_prompt_has_rules_and_facts(self):
        p = termlaunch.build_prompt(str(self.repo), 2)
        self.assertIn(rulepack.pack("orchestrator").strip(), p)
        for phrase in ("Vietnamese", "watch --once", "in the background", "never answer"):
            self.assertIn(phrase.lower(), p.lower(), phrase)
        self.assertIn("**myrepo**", p)
        self.assertIn(f"`{self.repo}`", p)
        self.assertIn("pane **2** of up to 5", p)
        self.assertIn("panes (1, 3, 4, 5) may run", p)
        self.assertIn("`ccbridge app open myrepo`", p)
        self.assertIn("ask Ve once", p)                                  # unknown repo: no standard check known
        self.assertNotIn("Desktop Commander (", p)

    def test_prompt_size_under_15kb(self):
        self.assertLess(len(termlaunch.build_prompt(str(self.repo), 1).encode()), 15 * 1024)

    def test_prompt_known_repo_checks(self):
        cases = {"labhand": "~/venvs/lab/bin/python -m pytest -q -p no:cacheprovider tests",
                 "ccbridge": "tests/run_suite.sh --",
                 "mast": "~/venvs/mast/bin/python -m pytest -q -p no:cacheprovider tests"}
        for name, check in cases.items():
            r = Path(self.tmp.name) / name
            r.mkdir()
            p = termlaunch.build_prompt(str(r), 1)
            self.assertIn(f"Standard check: `{check}`", p)
        self.assertIn("background", termlaunch.build_prompt(str(Path(self.tmp.name) / "mast"), 1))

    def test_prompt_repo_key_matches_board(self):
        from ccbridge import webruns
        for given in (str(self.repo) + "/", str(self.repo)):
            self.assertEqual(termlaunch.repo_name(given), webruns.project_of({"repo": given}))
        odd = Path(self.tmp.name) / "a b#c"
        odd.mkdir()
        self.assertIn("`ccbridge app open 'a b#c'`", termlaunch.build_prompt(str(odd), 1))

    def test_prompt_override_appended(self):
        self.assertNotIn("Repo notes from Ve", termlaunch.build_prompt(str(self.repo), 1))
        o = self.home / "term" / "overrides" / "myrepo.md"
        o.parent.mkdir(parents=True)
        o.write_text("Always use worktrees here. XYZZY\n")
        p = termlaunch.build_prompt(str(self.repo), 3)
        self.assertIn("XYZZY", p)
        self.assertGreater(p.index("XYZZY"), p.index("# Facts"))

    def test_prompt_override_capped(self):
        o = self.home / "term" / "overrides" / "myrepo.md"
        o.parent.mkdir(parents=True)
        o.write_text("x" * 100000)
        p = termlaunch.build_prompt(str(self.repo), 1)
        self.assertLess(len(p), 40000)
        self.assertIn("override cut at", p)

    def test_prompt_tilde_repo_path(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.repo.parent)}):
            self.assertIn(f"`{self.repo}`", termlaunch.build_prompt("~/myrepo", 1))

    def test_prompt_bad_pane_or_path(self):
        for pane in (0, 7, -1, "1", True):
            with self.assertRaises(ValueError):
                termlaunch.build_prompt(str(self.repo), pane)
        with self.assertRaises(ValueError):
            termlaunch.build_prompt(str(self.repo / "missing"), 1)


class TestArgv(TermBase):
    @mac_branch(termlaunch)
    def test_argv_shell_pane(self):
        r = termlaunch.pane_command(str(self.repo), 0)
        self.assertEqual(r["argv"], [SHELL, "-l"])
        self.assertEqual(r["cwd"], str(self.repo))
        with self.shells("/opt/homebrew/bin/fish", "/bin/zsh", account="/bin/tcsh"):
            for var, want in (("", "/bin/zsh"), ("/opt/homebrew/bin/fish", "/opt/homebrew/bin/fish")):
                with mock.patch.dict(os.environ, {"SHELL": var}):
                    self.assertEqual(self.argv(0), [want, "-l"])
        self.assertFalse((self.home / "term" / "sessions.json").exists())

    @contextlib.contextmanager
    def shells(self, *there, account=""):
        """Only the programs `there` exist; `account`: the shell the password file names."""
        with mock.patch.object(termlaunch.shutil, "which", lambda p, *a, **kw: p if p in there else None), \
                mock.patch.object(termlaunch.pwd, "getpwuid", lambda uid: mock.Mock(pw_shell=account)):
            yield

    def test_argv_shell_pane_never_a_shell_that_is_not_there(self):
        bash, zsh, fish = "/bin/bash", "/bin/zsh", "/usr/bin/fish"
        for linux, var, account, there, want in (
                (True, zsh, bash, (bash, fish), bash),              # a Mac's $SHELL on a Linux without zsh
                (True, zsh, fish, (bash, fish), fish),              # the account's own before the usual ones
                (True, "", "", (bash, zsh), bash),
                (True, "", "/usr/sbin/nologin", ("/usr/sbin/nologin", bash), bash),
                (False, "", "", (bash, zsh), zsh),
                (True, zsh, zsh, (), "/bin/sh")):
            with self.subTest(var=var, account=account, there=there), self.shells(*there, account=account), \
                    mock.patch.object(proctree, "_linux", lambda linux=linux: linux), \
                    mock.patch.dict(os.environ, {"SHELL": var}):
                self.assertEqual(termlaunch.login_shell(), want)

    def test_argv_shell_pane_env_names_the_shell_that_runs(self):
        gone = str(Path(self.tmp.name) / "no-such-shell")
        for var in (gone, "", os.path.basename(SHELL), SHELL):      # missing, unset, a bare name, right
            with self.subTest(var=var), mock.patch.dict(os.environ, {"SHELL": var}):
                d = termlaunch.describe(str(self.repo), 0)
                c = d["command"]
                self.assertTrue(os.path.isabs(c["argv"][0]) and os.access(c["argv"][0], os.X_OK), c["argv"])
                self.assertEqual(c["env"]["SHELL"], c["argv"][0])
                self.assertEqual("SHELL" in d["added"], var != SHELL)
                out = subprocess.run([c["argv"][0], "-c", 'echo "$SHELL"'], env=c["env"], cwd=c["cwd"],
                                     capture_output=True, text=True, timeout=30).stdout
                self.assertEqual(out.strip(), c["argv"][0])
        with mock.patch.dict(os.environ, {"SHELL": gone}):          # a claude pane's environment stays as it is
            self.assertEqual(termlaunch.pane_command(str(self.repo), 1)["env"]["SHELL"], gone)

    def test_argv_shell_pane_account_unknown(self):
        with self.shells("/bin/bash"), mock.patch.object(termlaunch.pwd, "getpwuid", side_effect=KeyError), \
                mock.patch.dict(os.environ, {"SHELL": ""}):
            self.assertEqual(termlaunch.login_shell(), "/bin/bash")

    def test_argv_claude_pane(self):
        r = termlaunch.pane_command(str(self.repo), 1)
        a = r["argv"]
        self.assertEqual(a[0], FAKE_CLAUDE)
        self.assertEqual(r["cwd"], str(self.repo))
        self.assertEqual(self.opt(a, "--permission-mode"), "auto")
        self.assertNotIn("bypassPermissions", a)
        self.assertNotIn("--bare", a)
        self.assertNotIn("-p", a)
        self.assertNotIn("--print", a)
        self.assertEqual(self.opt(a, "--append-system-prompt"), termlaunch.build_prompt(str(self.repo), 1))
        self.assertNotIn("--plugin-dir", a)
        json.loads(self.opt(a, "--settings"))
        self.assertIn("--session-id", a)

    def test_argv_bad_pane_or_path(self):
        for pane in (8, -1, None, 1.0):
            with self.assertRaises(ValueError):
                termlaunch.pane_command(str(self.repo), pane)
        f = self.repo / "file.txt"
        f.write_text("x")
        for bad in (str(f), str(self.repo / "nope"), ""):
            with self.assertRaises(ValueError):
                termlaunch.pane_command(bad, 0)

    def test_argv_relative_repo_made_absolute(self):
        old = os.getcwd()
        os.chdir(self.repo.parent)
        try:
            r = termlaunch.pane_command("myrepo", 2)
        finally:
            os.chdir(old)
        self.assertEqual(os.path.realpath(r["cwd"]), os.path.realpath(self.repo))
        self.assertTrue(os.path.isabs(r["cwd"]))

    def test_argv_creates_notes_and_reports_dirs(self):
        self.argv(1)
        self.assertTrue((self.home / "reports" / "myrepo").is_dir())
        self.assertTrue((self.home / "scratch" / "orchestrator").is_dir())


class TestFullscreen(TermBase):
    """The Claude panes' screen (`termlaunch.SCREEN`): the input box stays in place while the conversation scrolls."""
    VARS = {"CLAUDE_CODE_NO_FLICKER": "1", "CLAUDE_CODE_SCROLL_SPEED": "6"}

    def setUp(self):
        super().setUp()
        for k in (*self.VARS, termlaunch.SCREEN_VAR):
            os.environ.pop(k, None)                      # restored by the base's patch

    def screen(self, pane, base=None):
        with mock.patch.dict(os.environ, base or {}):
            env = termlaunch.pane_command(str(self.repo), pane)["env"]
        return {k: env[k] for k in self.VARS if k in env}

    def test_fullscreen_orchestrator_and_eureka_panes_never_the_shell(self):
        for pane in (1, 6, 7, "e:myrepo/p3"):
            self.assertEqual(self.screen(pane), self.VARS, pane)
        self.assertEqual(self.screen(0), {})
        d = termlaunch.describe(str(self.repo), 1)
        self.assertLessEqual(set(self.VARS), set(d["added"]))
        again = termlaunch.pane_command(str(self.repo), 1, restart={"mode": "resume"})["env"]
        self.assertEqual(again["CLAUDE_CODE_NO_FLICKER"], "1")              # how a running pane gets it: a restart

    def test_fullscreen_every_way_a_claude_pane_starts(self):
        repo = str(self.repo)
        for pane in (1, 7, "e:myrepo/p3"):                          # resumed below: each has a stored conversation
            self.store_conversation(self.opt(termlaunch.pane_command(repo, pane)["argv"], "--session-id"))
        resume, summary = {"mode": "resume", "message": "go on"}, {"mode": "summary", "handoff": "so far"}
        ways = [("resumed", 1, {}, "--resume"), ("resumed, model and effort", 1, {"model": "opus", "effort": "high"}, "--resume"),
                ("restarted", 1, {"restart": resume}, "--resume"), ("restarted, model", 1, {"restart": resume, "model": "opus"}, "--resume"),
                ("eureka restarted", 7, {"restart": resume}, "--resume"), ("owner's eureka", "e:myrepo/p3", {"restart": resume}, "--resume"),
                ("new session", 2, {}, "--session-id"), ("new, model and effort", 3, {"model": "opus", "effort": "high"}, "--session-id"),
                ("new conversation", 1, {"fresh": True}, "--session-id"), ("after a summary", 1, {"restart": summary}, "--session-id"),
                ("eureka new", 7, {"fresh": True}, "--session-id")]
        for what, pane, kw, flag in ways:
            cmd = termlaunch.pane_command(repo, pane, **kw)
            self.assertIn(flag, cmd["argv"], what)
            self.assertEqual({k: cmd["env"].get(k) for k in self.VARS}, self.VARS, what)
        with self.assertRaisesRegex(ValueError, "Overview pane is gone"):       # ccbridge's own folder: no way starts it
            termlaunch.pane_command(repo, "ov")

    def test_fullscreen_config_key_turns_it_off(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({"pane_fullscreen": False}))
        for pane in (0, 1, 7):
            self.assertEqual(self.screen(pane), {}, pane)
        self.assertEqual(self.screen(1, {"CLAUDE_CODE_NO_FLICKER": "1"}), {"CLAUDE_CODE_NO_FLICKER": "1"})     # the user's own
        with self.assertRaises(SystemExit):
            config.save({"pane_fullscreen": "off"})

    def test_fullscreen_a_value_of_the_user_wins(self):
        for pane in (1, 7):
            self.assertEqual(self.screen(pane, {"CLAUDE_CODE_NO_FLICKER": "0"}), dict(self.VARS, CLAUDE_CODE_NO_FLICKER="0"))
            self.assertEqual(self.screen(pane, {"CLAUDE_CODE_SCROLL_SPEED": "7"}), dict(self.VARS, CLAUDE_CODE_SCROLL_SPEED="7"))
        self.assertEqual(self.screen(0, {"CLAUDE_CODE_NO_FLICKER": "0"}), {"CLAUDE_CODE_NO_FLICKER": "0"})

    def test_fullscreen_a_board_started_from_a_pane_does_not_take_it_for_the_users(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SCROLL_SPEED": "7"}):
            pane = termlaunch.pane_command(str(self.repo), 1)["env"]        # the board's environment from here on
        self.assertEqual(self.screen(0, pane), {"CLAUDE_CODE_SCROLL_SPEED": "7"})
        self.assertEqual(self.screen(2, pane), dict(self.VARS, CLAUDE_CODE_SCROLL_SPEED="7"))
        (self.home / "config.json").write_text(json.dumps({"pane_fullscreen": False}))
        self.assertEqual(self.screen(2, pane), {"CLAUDE_CODE_SCROLL_SPEED": "7"})

    def speed(self, value):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({"pane_scroll_speed": value}))

    def save_in_claude(self, text):
        """What `/scroll-speed` leaves in the user's settings (its format: docs/ARCHITECTURE.md)."""
        self.claude_dir.mkdir(parents=True, exist_ok=True)
        (self.claude_dir / "settings.json").write_text(text)

    def test_fullscreen_scroll_speed_is_the_configured_one(self):
        for value, want in ((1, "1"), (0.25, "0.25"), (2.5, "2.5"), (6.0, "6"), (20, "20")):
            self.speed(value)
            for pane in (1, 7, "e:myrepo/p3"):
                self.assertEqual(self.screen(pane), dict(self.VARS, CLAUDE_CODE_SCROLL_SPEED=want), (value, pane))
            self.assertEqual(self.screen(0), {}, value)
        self.assertEqual(self.screen(1, {"CLAUDE_CODE_SCROLL_SPEED": "7"}), dict(self.VARS, CLAUDE_CODE_SCROLL_SPEED="7"))
        (self.home / "config.json").write_text(json.dumps({"pane_scroll_speed": 9, "pane_fullscreen": False}))
        self.assertEqual(self.screen(1), {})

    def test_fullscreen_scroll_speed_refuses_a_bad_value(self):
        self.assertEqual(config.load()["pane_scroll_speed"], 6)
        config.save({"pane_scroll_speed": 8})
        for bad in (0, -1, 20.5, 10 ** 400, True, None, "fast", "6", [6], {}, float("nan"), float("inf")):
            with self.subTest(bad), self.assertRaisesRegex(SystemExit, "pane_scroll_speed must be a number"):
                config.save({"pane_scroll_speed": bad})
        self.assertEqual(config.load()["pane_scroll_speed"], 8)             # a refused value changed nothing

    def test_fullscreen_scroll_speed_saved_in_claude_code_is_left_alone(self):
        self.save_in_claude(json.dumps({"env": {"CLAUDE_CODE_SCROLL_SPEED": "9"}}))
        for pane in (1, 7, "e:myrepo/p3"):
            self.assertEqual(self.screen(pane), {"CLAUDE_CODE_NO_FLICKER": "1"}, pane)
        env = termlaunch.pane_command(str(self.repo), 1)["env"]
        self.assertEqual(env[termlaunch.SCREEN_VAR], "CLAUDE_CODE_NO_FLICKER=1")
        # a value in the board's own environment is passed on, as before
        self.assertEqual(self.screen(1, {"CLAUDE_CODE_SCROLL_SPEED": "7"}), dict(self.VARS, CLAUDE_CODE_SCROLL_SPEED="7"))
        for nothing in ("{}", '{"env": {}}', '{"env": {"CLAUDE_CODE_SCROLL_SPEED": null}}', '{"env": 3}', "[]", "{broken", ""):
            self.save_in_claude(nothing)
            self.assertEqual(self.screen(1), self.VARS, nothing)

    def test_fullscreen_a_changed_speed_is_not_the_users_in_a_board_started_from_a_pane(self):
        self.speed(9)
        pane = termlaunch.pane_command(str(self.repo), 1)["env"]
        self.assertEqual(pane["CLAUDE_CODE_SCROLL_SPEED"], "9")
        self.assertEqual(self.screen(0, pane), {})
        self.speed(4)
        self.assertEqual(self.screen(2, pane), dict(self.VARS, CLAUDE_CODE_SCROLL_SPEED="4"))

    def test_fullscreen_variables_reach_no_worker_runner_or_verify(self):
        """A job started from a Claude pane: what ccbridge set for the pane's screen stays behind, the user's own goes on."""
        job = mock.Mock(dir=self.home, p=lambda name: self.home / name, runner_pid=1)
        self.home.mkdir(parents=True, exist_ok=True)
        for own in ({}, {"CLAUDE_CODE_SCROLL_SPEED": "7"}, {"CLAUDE_CODE_NO_FLICKER": "0"}):
            with mock.patch.dict(os.environ, own):
                pane = termlaunch.pane_command(str(self.repo), 1)["env"]
            self.assertIn(termlaunch.SCREEN_VAR, pane)
            with mock.patch.dict(os.environ, pane, clear=True), mock.patch("ccbridge.jobunit.start", return_value=False), \
                    mock.patch.object(jobs.subprocess, "Popen", return_value=mock.Mock(returncode=0)) as popen:
                jobs.spawn_runner(job)
                envs = {"worker": runner.child_env(), "runner": popen.call_args.kwargs["env"], "verify": ledgerio.helper_env("/bh")}
            for who, env in envs.items():
                left = {k: env[k] for k in (*self.VARS, termlaunch.SCREEN_VAR) if k in env}
                with self.subTest(who, own=own):
                    self.assertEqual(left, own)


class TestChromeFlag(TermBase):
    """`--chrome` (Claude in Chrome): every Claude pane unless `term_chrome` is false; never the shell or a worker."""

    def config(self, **kv):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps(kv))

    def test_pane_chrome_flag_on_every_claude_pane_not_the_shell(self):
        for pane in termlaunch.CLAUDE_PANES:
            self.assertEqual(self.argv(pane).count("--chrome"), 1, pane)
        self.assertNotIn("--chrome", self.argv(0))

    def test_pane_chrome_flag_kept_on_resume_new_conversation_and_model(self):
        sid = self.opt(self.argv(1), "--session-id")
        self.store_conversation(sid)
        resumed = self.argv(1, model="haiku", effort="low")
        self.assertIn("--resume", resumed)
        self.assertIn("--chrome", resumed)
        self.assertIn("--chrome", self.argv(1, fresh=True))

    def test_pane_chrome_flag_config_turns_it_off_and_on(self):
        self.config(term_chrome=False)
        for pane in (0, 1, 6):
            self.assertNotIn("--chrome", self.argv(pane), pane)
        self.config(term_chrome=True)
        self.assertIn("--chrome", self.argv(1))

    def test_pane_chrome_flag_bad_value_refused(self):
        for bad in ("false", "yes", 0, 1, None, []):
            with self.subTest(bad=bad):
                self.config(term_chrome=bad)
                with self.assertRaises(SystemExit) as e:
                    self.argv(1)
                self.assertIn("term_chrome", str(e.exception))
        (self.home / "config.json").unlink()
        with self.assertRaises(SystemExit):
            config.save({"term_chrome": "off"})
        self.assertFalse((self.home / "config.json").exists())
        config.save({"term_chrome": False})
        self.assertIs(config.load()["term_chrome"], False)

    def test_pane_chrome_flag_does_not_decide_a_worker_job(self):
        """`term_chrome` is the panes' key only; workers have `worker_chrome` and their meta (test_worker_chrome.py)."""
        meta = {"claude": FAKE_CLAUDE, "session_id": "00000000-0000-0000-0000-000000000000",
                "permission_mode": "auto", "cwd": str(self.repo), "beacon_python": "py",
                "beacon_home": "bh", "beacon_run": "r"}
        self.config(term_chrome=True)
        for cmd in (runner.claude_command(meta, config.load(), "brief"),
                    runner.claude_command(dict(meta, resume=True, allow_mac=True), config.load(), "brief"),
                    runner.beacon_command(meta, "APPENDED")):
            self.assertNotIn("--chrome", cmd)


class TestEnv(TermBase):
    LEAKS = {"ANTHROPIC_API_KEY": "sk-x", "ANTHROPIC_AUTH_TOKEN": "t", "BEACON_API_KEY": "b",
             "BEACON_API_KEY_FILE": "/k", "BEACON_RUN": "/r", "BEACON_WATCHDOG": "1", "BEACON_CANDIDATE": "c",
             proctree.TAG_VAR: "tag1", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s",
             "CLAUDE_CODE_ENTRYPOINT": "cli", "CCBRIDGE_TERM_TOKEN": "f" * 64, "CCBRIDGE_TERM_PANE": "x:1"}

    def test_env_strips_keys_and_markers(self):
        bh = Path(self.tmp.name) / "bhome"
        (bh / "beacon").mkdir(parents=True)
        (bh / "beacon" / "__init__.py").write_text("")
        pp = os.pathsep.join([str(bh), str(config.repo_root()), "/keep/me"])
        with mock.patch.dict(os.environ, dict(self.LEAKS, PYTHONPATH=pp, KEEP_ME="yes")):
            for pane in (0, 1):
                d = termlaunch.describe(str(self.repo), pane)
                env = d["command"]["env"]
                for k in self.LEAKS:
                    if pane == 1 and k == "CCBRIDGE_TERM_PANE":
                        continue
                    self.assertNotIn(k, env, (pane, k))
                    self.assertIn(k, d["removed"])
                self.assertEqual(env["PYTHONPATH"], "/keep/me")
                self.assertEqual(env["KEEP_ME"], "yes")
                self.assertEqual(env["CCBRIDGE_HOME"], str(self.home))
                self.assertTrue(env.get("TERM"))

    def test_env_claude_pane_label_no_token(self):
        env = termlaunch.pane_command(str(self.repo), 3)["env"]
        self.assertNotIn("CCBRIDGE_TERM_TOKEN", env)
        self.assertEqual(env["CCBRIDGE_TERM_PANE"], "myrepo:3")
        self.assertEqual(stat.S_IMODE((self.home / "term").stat().st_mode), 0o700)
        self.assertNotIn("CCBRIDGE_TERM_TOKEN", termlaunch.pane_command(str(self.repo), 0)["env"])

    def test_env_pane_env_alone_is_no_exemption(self):
        """R2 A01: a pane's env plus CLAUDECODE, with no pane host above, is refused (the real pane passes by
        ancestry: test_term_pane_exemption)."""
        env = termlaunch.pane_command(str(self.repo), 1)["env"]
        with mock.patch.dict(os.environ, dict(env, CLAUDECODE="1"), clear=True):
            with self.assertRaises(orch_base.OrchestratorError):
                orch_base.refuse_inside_worker()

    def test_env_worker_still_refused(self):
        env = termlaunch.pane_command(str(self.repo), 1)["env"]
        cases = [dict(env, CLAUDECODE="1", **{proctree.TAG_VAR: "job"}),           # a ccbridge job
                 dict(env, CLAUDECODE="1", BEACON_WATCHDOG="1"),                     # a beacon worker
                 dict(env, CLAUDECODE="1", **{"BEACON_" + "RUN": "run-1"}),          # a beacon-run session
                 dict(env, CLAUDECODE="1", CCBRIDGE_TERM_TOKEN="0" * 64)]            # a (retired) token
        for e in cases:
            with mock.patch.dict(os.environ, e, clear=True):
                with self.assertRaises(orch_base.OrchestratorError):
                    orch_base.refuse_inside_worker()

    def test_env_token_not_passed_to_workers(self):
        with mock.patch.dict(os.environ, {"CCBRIDGE_TERM_TOKEN": "a" * 64, "CCBRIDGE_TERM_PANE": "r:1"}):
            env = runner.child_env()
        self.assertNotIn("CCBRIDGE_TERM_TOKEN", env)
        self.assertNotIn("CCBRIDGE_TERM_PANE", env)


class TestSettings(TermBase):
    def settings(self):
        return json.loads(self.opt(self.argv(1), "--settings"))["permissions"]

    def test_settings_edits_allowed_no_deny_rule(self):
        p = self.settings()
        self.assertNotIn("deny", p)
        argv = self.argv(1)
        self.assertNotIn("deny", self.opt(argv, "--settings"))
        denied = self.opt(argv, "--disallowedTools").split(",")          # the lean set only: no file or shell tool
        self.assertEqual(denied, list(leanstart.PANE_TOOLS))
        self.assertFalse({"Edit", "Write", "Read", "Bash"} & set(denied))
        for sub in ("briefs", "scratch", "reports"):
            self.assertIn(f"Edit(/{self.home}/{sub}/**)", p["allow"])
        self.assertTrue(all(r.split("(", 1)[1].startswith("//") for r in p["allow"]))

    def test_settings_edit_rule_form_only_edit_rules(self):
        # Claude Code matches file permission checks only against Edit(path) rules and warns at startup for each
        # Write(path) / NotebookEdit(path) rule ("is not matched by file permission checks - only Edit(path) rules are").
        p = self.settings()
        self.assertTrue(p["allow"])
        for r in p["allow"]:
            self.assertRegex(r, r"^Edit\(//.+/\*\*\)$")
        self.assertFalse([r for r in p["allow"] if r.startswith(("Write(", "NotebookEdit(", "MultiEdit("))])

    def test_settings_edits_allowed_rules_say_when(self):
        p = " ".join(termlaunch.build_prompt(str(self.repo), 1).split())
        for phrase in ("Do not edit a repository yourself", "The one exception", "too broken to start a worker",
                       "never edit a worker's worktree or files of an open task"):
            self.assertIn(phrase, p)
        self.assertNotIn("You do not edit repository files", p)

    def test_settings_symlinked_home_allowed_by_both_paths(self):
        real = Path(self.tmp.name) / "realhome"
        (real / "briefs").mkdir(parents=True)
        link = Path(self.tmp.name) / "linkhome"
        link.symlink_to(real)
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(link)}):
            p = termlaunch.settings()["permissions"]["allow"]
        self.assertIn(f"Edit(/{link}/briefs/**)", p)
        self.assertIn(f"Edit(/{os.path.realpath(real)}/briefs/**)", p)

    def test_settings_glob_chars_escaped(self):
        odd = Path(self.tmp.name) / "we[ir]d*"
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(odd)}):
            p = termlaunch.settings()["permissions"]["allow"]
        self.assertIn("Edit(/" + str(odd.parent) + "/we\\[ir\\]d\\*/briefs/**)", p)


class TestOwnerEureka(TermBase):
    """G-13: an owner's Eureka `e:<owner>` launches like pane 7 with its owner: own conversation, notes file, label."""

    def test_owner_eureka_argv_session_label_notes_bash_deny(self):
        d = termlaunch.describe(str(self.repo), "e:myrepo/p3")
        argv, env = d["command"]["argv"], d["command"]["env"]
        self.assertEqual(env["CCBRIDGE_TERM_PANE"], "myrepo:eureka:myrepo/p3")
        self.assertEqual(termlaunch.describe(str(self.repo), 7)["command"]["env"]["CCBRIDGE_TERM_PANE"], "myrepo:eureka")
        sid = self.opt(argv, "--session-id")
        sid7 = self.opt(termlaunch.pane_command(str(self.repo), 7)["argv"], "--session-id")
        self.assertNotEqual(sid, sid7)
        data = json.loads((self.home / "term" / "sessions.json").read_text())
        self.assertEqual(data[f"{os.path.realpath(self.repo)}#e:myrepo/p3"], sid)
        prompt = self.opt(argv, "--append-system-prompt")
        self.assertIn(str(self.home / "scratch" / "eureka" / "myrepo" / (eureka_ids.slug("myrepo/p3") + ".md")), prompt)
        self.assertIn("only REQs with owner `myrepo/p3`", prompt)
        self.assertTrue((self.home / "scratch" / "eureka" / "myrepo").is_dir())
        deny = json.loads(self.opt(argv, "--settings"))["permissions"]["deny"]
        self.assertIn(f"Bash(*{self.home / 'eureka'}*)", deny)
        self.assertTrue(any(r.startswith("Bash(*") and "term" in r for r in deny), deny)
        with self.assertRaises(ValueError):
            termlaunch.pane_command(str(self.repo), "e:myrepo/p3", model="opus")
        for bad in ("e:../x/p1", "e:app:Bob", "7", "e:"):
            with self.assertRaises(ValueError, msg=bad):
                termlaunch.pane_command(str(self.repo), bad)
            with self.assertRaises(ValueError, msg=bad):
                termlaunch.session_for(str(self.repo), bad)


class TestSession(TermBase):
    def test_session_first_launch_then_resume(self):
        a = self.argv(1)
        sid = self.opt(a, "--session-id")
        self.assertNotIn("--resume", a)
        self.assertEqual(self.opt(self.argv(1), "--session-id"), sid)        # nothing stored yet: same id again
        self.store_conversation(sid)
        b = self.argv(1)
        self.assertEqual(self.opt(b, "--resume"), sid)
        self.assertNotIn("--session-id", b)

    def test_session_fresh_makes_new_id(self):
        sid = self.opt(self.argv(1), "--session-id")
        self.store_conversation(sid)
        new = self.opt(self.argv(1, fresh=True), "--session-id")
        self.assertNotEqual(new, sid)
        self.assertEqual(self.opt(self.argv(1), "--session-id"), new)          # the fresh one sticks

    def test_session_per_pane_and_repo(self):
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        ids = {self.opt(self.argv(p), "--session-id") for p in (1, 2, 3)}
        ids.add(self.opt(termlaunch.pane_command(str(other), 1)["argv"], "--session-id"))
        self.assertEqual(len(ids), 4)

    def test_session_state_file_missing_or_corrupt(self):
        sid = self.opt(self.argv(2), "--session-id")
        state = self.home / "term" / "sessions.json"
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        state.write_text("{not json")
        new = self.opt(self.argv(2), "--session-id")
        self.assertRegex(new, r"^[0-9a-f-]{36}$")
        state.write_text(json.dumps({f"{os.path.realpath(self.repo)}#2": "../../etc/passwd"}))
        bad = self.argv(2)
        self.assertRegex(self.opt(bad, "--session-id"), r"^[0-9a-f-]{36}$")
        state.unlink()
        self.assertIn("--session-id", self.argv(2))

    def test_session_concurrent_launches_agree(self):
        out, errs = [], []

        def go():
            try:
                out.append(self.opt(self.argv(1), "--session-id"))
            except Exception as e:      # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=go) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])
        self.assertEqual(len(set(out)), 1)


if __name__ == "__main__":
    unittest.main()
