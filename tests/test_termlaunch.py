"""The Terminal tab launcher (`ccbridge.termlaunch`, Contract B): generated orchestrator instructions (prompt), the
argv of each pane, the child's environment, the settings (no edit denied) and the stable conversation per (repo, pane).
Hermetic: scratch CCBRIDGE_HOME and CLAUDE_CONFIG_DIR, fake claude (tests/fake_claude.py)."""
import contextlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from a_shell import SHELL
from mac_only import mac_branch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import config, eureka_ids, orch_base, proctree, runner, termlaunch  # noqa: E402

FAKE_CLAUDE = str(ROOT / "tests" / "fake_claude.py")


class TermBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.claude_dir = t / "ccb", t / "claude-config"
        self.repo = t / "work" / "myrepo"
        self.repo.mkdir(parents=True)
        env = {"CCBRIDGE_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.claude_dir),
               "CCBRIDGE_CLAUDE": FAKE_CLAUDE, "SHELL": SHELL}
        self.envp = mock.patch.dict(os.environ, env)
        self.envp.start()

    def tearDown(self):
        self.envp.stop()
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
        for phrase in ("ccbridge orchestrator", "8 jobs", "Vietnamese", "Ve (VAHPEM)", "Stop conditions",
                       "watch --once", "in the background", "~/.ccbridge/reports/", "ccbridge-orchestrate",
                       "never answer", "ve0912084386@gmail.com"):
            self.assertIn(phrase.lower(), p.lower(), phrase)
        self.assertIn("**myrepo**", p)
        self.assertIn(f"`{self.repo}`", p)
        self.assertIn("pane **2** of up to 6", p)
        self.assertIn("panes (1, 3, 4, 5, 6) may run", p)
        self.assertIn("http://127.0.0.1:8765/#/r/myrepo", p)
        self.assertIn("ask Ve once", p)                                  # unknown repo: no standard check known
        self.assertIn("There is no `send_later` here", p)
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
        self.assertIn("/#/r/a%20b%23c", termlaunch.build_prompt(str(odd), 1))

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

    def test_prompt_rules_single_source_on_disk(self):
        rules = ROOT / "ccbridge" / "orchestrator_rules"
        self.assertTrue((rules / "rules.md").is_file())
        skill = rules / "plugin" / "skills" / "ccbridge-orchestrate" / "SKILL.md"
        self.assertTrue(skill.read_text().startswith("---\nname: ccbridge-orchestrate\n"))
        manifest = json.loads((rules / "plugin" / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(manifest["name"], "ccbridge-orchestrator")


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
        self.assertEqual(self.opt(a, "--plugin-dir"), str(ROOT / "ccbridge" / "orchestrator_rules" / "plugin"))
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


class TestChromeRules(TermBase):
    """What an orchestrator pane is told about the browser: a short section in the rules, the details in the skill."""

    HEADING = "## Browser (Claude in Chrome)"
    SKILL = termlaunch.PLUGIN_DIR / "skills" / termlaunch.SKILL / "SKILL.md"

    @staticmethod
    def flat(text):
        return " ".join(text.split())

    def test_chrome_rules_short_section_in_every_prompt(self):
        prompt = termlaunch.build_prompt(str(self.repo), 1)
        self.assertIn(self.HEADING, prompt)
        body = prompt.split(self.HEADING, 1)[1].split("\n## ", 1)[0].strip()
        self.assertTrue(3 <= len(body.splitlines()) <= 5, body)
        for phrase in ("live checks of UI work after a merge", "the run board",
                       "screenshots Ve asks for", "opens the board link himself", "Never type passwords, keys",
                       "never act in Ve's accounts beyond the task", "the skill"):
            self.assertIn(phrase, self.flat(body), phrase)
        self.assertNotIn("never open it yourself", self.flat(prompt))       # would forbid the live check

    def test_chrome_rules_details_in_the_skill(self):
        text = self.SKILL.read_text()
        self.assertIn("## 12. Browser (Claude in Chrome)", text)
        section = self.flat(text.split("## 12. Browser (Claude in Chrome)", 1)[1].split("\n## ", 1)[0])
        for phrase in ("term_chrome", "`tabs_context_mcp` first", "new tab of your own tab group",
                       "close the tabs you opened", "alert / confirm / prompt", "block the extension",
                       "2-3 failed attempts", "tell Ve", "`read_page` / `find` to screenshots",
                       "Browser extension is not connected", "`/chrome` -> Reconnect", "`/login` sign-in",
                       "setup-token", "Terminal tab starts its panes", "when a live check must not"):
            self.assertIn(phrase, section, phrase)

    def test_skill_lessons_of_29_nov(self):
        skill = self.flat(self.SKILL.read_text())
        for phrase in ("a name not used before", "explicit rewrite", "started a task with an old spec",
                       "After a Mac restart jobs show `lost`", "the worktree keeps the edits",
                       "`task continue <task> --note ...`", "re-run it with them idle",
                       "never relax the check","keeps its old model unless `--model` is passed",
                       "restarts the board after a merge that changed `ccbridge/*.py`", "`/login` sign-in"):
            self.assertIn(phrase, skill, phrase)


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
        self.assertFalse([a for a in argv if a.lower().startswith("--disallowed")])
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
        self.assertIn("Direct edits: the only exceptions", p)
        for phrase in ("small fix", "too broken to start a worker", "never inside a worktree a worker",
                       "never on files an open task touches"):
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
