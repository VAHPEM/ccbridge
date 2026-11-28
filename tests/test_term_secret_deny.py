# -*- coding: utf-8 -*-
"""The run board's Terminal secrets (<CCBRIDGE_HOME>/term: board.secret, orchestrator.token, overrides/, pane state)
are out of a worker's reach as far as ccbridge controls it (review r1-terminal F1 / N1): a --mast job's sandbox
denies reading and writing the dir (and Read / Edit rules cover the built-in tools); every worker session (single
job, beacon job) gets a deny-only `--settings` with Read / Edit denies for it (test_term_secret_deny_*), Bash
denies naming it (R2 A03, best effort) and denies for desktop / file MCP tools (R2 N1, test_worker_mcp_deny_*)."""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402
from test_mast_rev5 import Rev5Unit  # noqa: E402

from ccbridge import mast_protect, mast_sandbox, runner  # noqa: E402


def _settings_of(cmd):
    return json.loads(cmd[cmd.index("--settings") + 1])


def _assert_deny_only(tc, st):
    tc.assertEqual(list(st), ["permissions"])
    tc.assertEqual(list(st["permissions"]), ["deny"])


class TermSecretDenyMast(Rev5Unit):
    def _check(self, term):
        h = str(self.home)
        st, dw, deny = self.written()
        dr = st["sandbox"]["filesystem"]["denyRead"]
        self.assertIn(term, dr)
        self.assertIn(term, dw)
        for r in ("/" + term, "~" + term[len(h):]):
            for rule in (f"Read({r})", f"Read({r}/**)", f"Edit({r})", f"Edit({r}/**)"):
                self.assertIn(rule, deny)

    def test_term_secret_deny_mast_sandbox_read_and_write(self):
        term = self.ccb / "term"
        (term / "overrides").mkdir(parents=True)
        (term / "board.secret").write_text("S")
        self.wire()
        self._check(str(term))

    def test_term_secret_deny_mast_before_the_dir_exists(self):
        # a job wired before the board's first login still denies the dir that login creates
        self.assertFalse((self.ccb / "term").exists())
        self.wire()
        self._check(str(self.ccb / "term"))

    def test_term_secret_deny_mast_symlinked_home_both_spellings(self):
        real = self.root / "real-ccb"
        (real / "term").mkdir(parents=True)
        link = self.root / "ccb-link"
        os.symlink(real, link)
        os.environ["CCBRIDGE_HOME"] = str(link)     # Rev5Unit's patch.dict restores it
        paths = mast_sandbox.mast_protect.term_paths()
        self.assertEqual(paths, [str(link / "term"), os.path.realpath(str(real / "term"))])
        rules = mast_sandbox.term_secret_rules()
        for p in paths:
            self.assertIn(f"Read(/{p}/**)", rules)
            self.assertIn(f"Edit(/{p}/**)", rules)


class TermSecretDenyRunnerArgs(unittest.TestCase):
    META = {"beacon_python": "/b/py", "beacon_home": "/b", "beacon_run": "/runs/r", "cwd": "/w",
            "permission_mode": "auto", "claude": "claude", "session_id": "s"}

    def setUp(self):
        self.old = os.environ.get("CCBRIDGE_HOME")
        os.environ["CCBRIDGE_HOME"] = os.path.expanduser("~/.ccb-test-not-created")
        self.addCleanup(self._restore)

    def _restore(self):
        if self.old is None:
            os.environ.pop("CCBRIDGE_HOME", None)
        else:
            os.environ["CCBRIDGE_HOME"] = self.old

    def test_term_secret_deny_rules_cover_read_and_edit_in_home_form(self):
        rules = mast_sandbox.term_secret_rules()
        for rule in ("Read(~/.ccb-test-not-created/term/**)", "Edit(~/.ccb-test-not-created/term/**)",
                     "Read(~/.ccb-test-not-created/term)", "Edit(~/.ccb-test-not-created/term)"):
            self.assertIn(rule, rules)
        self.assertTrue(all(r.startswith(("Read(", "Edit(")) for r in rules))

    def test_term_secret_deny_single_job_settings(self):
        cmd = runner.claude_command(self.META, {}, "brief")
        st = _settings_of(cmd)
        _assert_deny_only(self, st)
        deny = st["permissions"]["deny"]
        self.assertEqual(deny[:len(mast_sandbox.term_secret_rules())], mast_sandbox.term_secret_rules())
        for rule in mast_protect.term_bash_rules() + mast_protect.worker_mcp_rules():
            self.assertIn(rule, deny)

    def test_term_secret_deny_bash_rules_name_the_dir(self):
        """R2 A03: every worker's settings deny Bash command lines naming the Terminal dir (best effort)."""
        rules = mast_protect.term_bash_rules()
        for rule in ("Bash(*~/.ccb-test-not-created/term*)", "Bash(*$HOME/.ccb-test-not-created/term*)",
                     "Bash(*${HOME}/.ccb-test-not-created/term*)",
                     f"Bash(*{os.path.expanduser('~/.ccb-test-not-created/term')}*)",
                     "Bash(*.ccbridge/term*)", "Bash(*board.secret*)"):
            self.assertIn(rule, rules)
        self.assertTrue(all(r.startswith("Bash(*") and r.endswith("*)") for r in rules))
        deny = _settings_of(runner.claude_command(self.META, {}, "brief"))["permissions"]["deny"]
        self.assertTrue(set(rules) <= set(deny))

    def test_worker_mcp_deny_desktop_commander_every_job(self):
        """R2 N1: desktop-commander's tools (user scope and plugin-provided, as this Mac names them) are denied
        to every worker (single and beacon jobs); a job holding mac-desktop (`--allow-mac`) keeps them."""
        want = ("mcp__desktop-commander", "mcp__desktop-commander__*",
                "mcp__plugin_desktop-commander_desktop-commander",
                "mcp__plugin_desktop-commander_desktop-commander__*")
        single = _settings_of(runner.claude_command(self.META, {}, "brief"))["permissions"]["deny"]
        cmd = runner.beacon_command(self.META)
        beacon = _settings_of(cmd[cmd.index("--extra") + 1:])["permissions"]["deny"]
        for deny in (single, beacon):
            for rule in want:
                self.assertIn(rule, deny)
        for opted in (dict(self.META, allow_mac=True), dict(self.META, holds=["mac-desktop"])):
            deny = _settings_of(runner.claude_command(opted, {}, "brief"))["permissions"]["deny"]
            self.assertFalse([r for r in deny if r.startswith("mcp__")])
            self.assertIn("Bash(*board.secret*)", deny)                      # the term denies stay

    def test_worker_mcp_deny_config_list_and_allow(self):
        rules = mast_protect.worker_mcp_rules({"worker_mcp_deny": ["x-files", "bad name;"],
                                               "worker_mcp_allow": []})
        self.assertEqual(rules, ["mcp__x-files", "mcp__x-files__*"])
        rules = mast_protect.worker_mcp_rules({"worker_mcp_allow": ["desktop-commander"]})
        self.assertNotIn("mcp__desktop-commander", rules)
        self.assertIn("mcp__plugin_desktop-commander_desktop-commander__*", rules)
        self.assertEqual(mast_protect.worker_mcp_rules({"worker_mcp_deny": "oops"}),
                         mast_protect.worker_mcp_rules({}))                   # a malformed value: the default

    def test_term_secret_deny_beacon_job_settings_after_extra(self):
        cmd = runner.beacon_command(self.META, "APPENDED")
        extra = cmd[cmd.index("--extra") + 1:]
        self.assertEqual(extra[0], "--settings")
        _assert_deny_only(self, _settings_of(extra))
        self.assertEqual(extra[-2:], ["--append-system-prompt", "APPENDED"])
        cmd = runner.beacon_command(self.META)              # no appended prompt: the denies still go to claude
        self.assertIn("--settings", cmd[cmd.index("--extra") + 1:])


class TermSecretDenyEndToEnd(Base):
    def test_term_secret_deny_single_job_claude_gets_it(self):
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "x")
        argv = json.loads(self.args_log.read_text().splitlines()[0])
        deny = _settings_of(argv)["permissions"]["deny"]
        self.assertIn(f"Read(/{self.home}/term/**)", deny)

    def test_term_secret_deny_beacon_job_gets_it(self):
        run = self.tmp / "runs" / "existing"
        run.mkdir(parents=True)
        (run / "ledger.db").write_text(json.dumps({"problems": [{"id": "P1", "title": "x", "status": "todo"}],
                                                   "questions": [], "events": [], "nodes": []}))
        self.cc_done("beacon", "--cwd", str(self.project), "--run", str(run), "--no-setup")
        watch = [json.loads(x) for x in self.beacon_log.read_text().splitlines()][-1]
        extra = watch[watch.index("--extra") + 1:]
        self.assertIn(f"Edit(/{self.home}/term/**)", _settings_of(extra)["permissions"]["deny"])


if __name__ == "__main__":
    unittest.main()
