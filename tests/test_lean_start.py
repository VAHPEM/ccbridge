"""Lean starts (`ccbridge/leanstart.py`): each role starts without what it never uses, no guard gets weaker, and
beacon's setup gets `--supervised` only when it knows it. Hermetic: scratch homes, no session is started."""
import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_worker_mcp import Base as McpBase  # noqa: E402
from ccbridge import cli_admin, config, eureka_launch, leanstart, orch_base, rulepack, runner, termlaunch  # noqa: E402

SYNC = {"syncClaudeAiSkills": False, "syncClaudeAiPlugins": False}
WORKER = dict(SYNC, disableBundledSkills=True)
TOOLS = ("Workflow,NotebookEdit,CronCreate,CronDelete,CronList,ScheduleWakeup,PushNotification,RemoteTrigger,SavePlugin,"
         "ListAgents,EnterWorktree,ExitWorktree,ListMcpResourcesTool,ReadMcpResourceTool,ReadMcpResourceDirTool")
PANE_TOOLS = ("Workflow,NotebookEdit,CronCreate,CronDelete,CronList,ScheduleWakeup,RemoteTrigger,SavePlugin,EnterWorktree,"
              "ExitWorktree,PushNotification")
FAKE = Path(__file__).resolve().parent / "fake_beacon"


def value(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None


def lean_keys(argv):
    got = json.loads(value(argv, "--settings"))
    return {k: got[k] for k in WORKER if k in got}


class Base(McpBase):
    def lean(self, on):
        (self.ccb / "config.json").write_text(json.dumps({"lean_starts": on, "claude": "/bin/echo"}), encoding="utf-8")
        return config.load()

    def workers(self, **kv):
        """argv of both worker commands: the single job's and beacon's."""
        m, cfg = self.meta(**kv), config.load()
        return [runner.claude_command(m, cfg, "do it"), runner.beacon_command(m, cfg=cfg)]

    def panes(self):
        """{role: argv} of the panes, with fixed session ids."""
        cfg, repo = config.load(), str(self.proj)
        with mock.patch.object(termlaunch, "session_for", return_value=("0" * 36, False)):
            return {"orchestrator": termlaunch.pane_command(repo, 1)["argv"],
                    "eureka": eureka_launch.command(repo, cfg)}


class LeanStart(Base):
    def test_lean_start_default_is_on_and_only_a_bool(self):
        self.assertIs(config.DEFAULTS["lean_starts"], True)
        for bad in ("no", 0, None):
            with self.assertRaises(SystemExit):
                config.validate(dict(config.load(), lean_starts=bad))

    def test_lean_start_every_worker_role_gets_the_worker_set(self):
        for node in (None, "builder", "small", "reviewer"):
            for argv in self.workers(node=node):
                self.assertEqual(lean_keys(argv), WORKER, node)
                self.assertEqual(value(argv, "--disallowedTools"), TOOLS, node)
                self.assertEqual(argv.count("--disallowedTools"), 1)
                self.assertTrue(argv[argv.index("--disallowedTools") + 2].startswith("--"))    # the flag takes many
        for kept in ("SendMessage", "Monitor", "Agent", "WebSearch", "TaskStop"):
            self.assertNotIn(kept, TOOLS.split(","))

    def test_lean_start_panes_get_the_pane_set(self):
        cfg, repo = config.load(), str(self.proj)
        with mock.patch.object(termlaunch, "session_for", return_value=("0" * 36, False)):
            panes = {n: termlaunch.pane_command(repo, n)["argv"] for n in range(1, 7)}
            panes["eureka"] = eureka_launch.command(repo, cfg)
        for pane, argv in panes.items():
            self.assertEqual(lean_keys(argv), WORKER, pane)
            own = "AskUserQuestion," if pane == "eureka" else ""
            self.assertEqual(value(argv, "--disallowedTools"), own + PANE_TOOLS, pane)
            self.assertEqual(argv.count("--disallowedTools"), 1, pane)
            self.assertTrue(argv[argv.index("--disallowedTools") + 2].startswith("--"), pane)    # the flag takes many
            self.assertIn("--chrome" if pane != "eureka" else "--append-system-prompt", argv, pane)
        for kept in ("SendMessage", "Monitor", "Agent", "WebSearch", "WebFetch", "TaskStop", "AskUserQuestion"):
            self.assertNotIn(kept, PANE_TOOLS.split(","))

    def test_lean_start_off_adds_nothing(self):
        self.lean(False)
        for argv in self.workers(node="builder"):
            self.assertEqual(lean_keys(argv), {})
            self.assertNotIn("--disallowedTools", argv)
        for role, argv in self.panes().items():
            self.assertEqual(lean_keys(argv), {}, role)
            self.assertEqual(value(argv, "--disallowedTools"), None if role == "orchestrator" else "AskUserQuestion", role)

    def test_lean_start_no_guard_is_weaker_per_role(self):
        def starts():
            out = {f"{node} {i}": argv for node in ("builder", "small", "reviewer")
                   for i, argv in enumerate(self.workers(node=node))}
            return dict(out, **self.panes())
        self.lean(True)
        lean = starts()
        self.lean(False)
        today = starts()
        self.assertEqual(set(lean), set(today))
        for role, argv in lean.items():
            argv, old = list(argv), list(today[role])
            new_s, old_s = (json.loads(value(a, "--settings")) for a in (argv, old))
            for key in ("permissions", "hooks"):
                self.assertTrue(old_s[key], role)
                self.assertEqual(new_s[key], old_s[key], role)
            self.assertEqual({k: v for k, v in new_s.items() if k not in WORKER}, old_s, role)
            self.assertEqual(value(argv, "--permission-mode"), "auto", role)
            # nothing else of the command differs: only the settings' text and the denied tools
            for a in (argv, old):
                if "--disallowedTools" in a:
                    i = a.index("--disallowedTools")
                    del a[i:i + 2]
                a[a.index("--settings") + 1] = "S"
            self.assertEqual(argv, old, role)

    def test_lean_start_lab_untrusted_and_desktop_work_keeps_the_plugins(self):
        want = {k: v for k, v in WORKER.items() if k != "syncClaudeAiPlugins"}
        for kv in ({"allow_labhand": True}, {"untrusted": True}, {"mast": {"policy": "p"}}, {"holds": ["kali"]},
                   {"mast_auto": {"on": False, "reasons": ["--untrusted: a sample"]}}, {"allow_mac": True},
                   {"holds": ["mac-desktop"]}):
            for argv in self.workers(**kv):
                self.assertEqual(lean_keys(argv), want, kv)
                self.assertEqual(value(argv, "--disallowedTools"), TOOLS, kv)
        for argv in self.workers(mast_auto={"on": False, "reasons": [], "opt_out": "not needed"}, holds=["gpu"]):
            self.assertEqual(lean_keys(argv), WORKER)

    def test_lean_start_task_json_reaches_the_job_meta(self):
        self.assertEqual(leanstart.task_meta({"review_of": "t1"}), {"node": "reviewer", "untrusted": False})
        self.assertEqual(leanstart.task_meta({"node": "small", "mast_auto": {"reasons": ["--untrusted: x"]}}),
                         {"node": "small", "untrusted": True})

    def test_lean_start_explicit_wishes_stay(self):
        for argv in self.workers(chrome=True):
            self.assertIn("--chrome", argv)
            self.assertNotIn("--no-chrome", argv)
        cmd = self.workers(allowed_tools=["Workflow", "CronList(x)"], disallowed_tools=["Bash", "NotebookEdit"])[0]
        denied = value(cmd, "--disallowedTools").split(",")
        self.assertEqual(denied[:2], ["Bash", "NotebookEdit"])
        self.assertEqual(len(denied), len(set(denied)))
        self.assertFalse({"Workflow", "CronList"} & set(denied))
        self.assertEqual(lean_keys(cmd), SYNC)          # bundled skills off costs tokens while Workflow is there

    def test_lean_start_token_audit_worker_as_before(self):
        cmd = self.workers(strict_mcp=True, disallowed_tools=["Bash"])[0]
        self.assertEqual((lean_keys(cmd), value(cmd, "--disallowedTools")), ({}, "Bash"))

    def test_lean_start_logfilter_settings_file_has_the_set(self):
        path = str(self.ccb / "s.json")
        meta = self.meta(settings_file=path, settings_hook="HOOK", allow_labhand=True)
        self.assertEqual(runner.fresh_settings(meta), meta)
        got = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual([got.get(k) for k in WORKER], [False, None, True])
        self.assertIn("HOOK", json.dumps(got["hooks"]))

    def test_lean_start_doctor_row_says_it(self):
        self.assertIn("lean starts on", rulepack.doctor_row()[2])
        cfg = self.lean(False)
        self.assertIn("lean starts off", rulepack.doctor_row(cfg)[2])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(cli_admin, "_beacon_row"):
            cli_admin.cmd_doctor(None)
        self.assertRegex(out.getvalue(), r"rules: .*lean starts off")


class SupervisedSetup(Base):
    """`run_steps` against the fake beacon, which refuses `--supervised` unless FAKE_BEACON_SUPERVISED is set."""

    def setup_argv(self, known, pack="THE PACK", node="builder"):
        log = self.ccb / "beacon.log"
        log.write_text("")

        class Job:
            meta = {"node": node} if node else {}

            @staticmethod
            def p(name, d=self.ccb):
                return d / name
        env = dict(os.environ, PYTHONPATH=str(FAKE), FAKE_BEACON_LOG=str(log), PYTHONDONTWRITEBYTECODE="1")
        env.pop("FAKE_BEACON_SUPERVISED", None)
        if known:
            env["FAKE_BEACON_SUPERVISED"] = "1"
        cmd = orch_base.setup_step(sys.executable, str(self.proj), True)
        with mock.patch.object(rulepack, "rules", return_value=(pack or "FALLBACK", bool(pack))):
            orch_base.run_steps(Job, [cmd], env, str(self.proj))
        calls = [json.loads(x) for x in log.read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        return calls[0]

    def test_supervised_setup_known_option_is_passed(self):
        argv = self.setup_argv(True)
        self.assertEqual((argv[0], argv.count("--supervised")), ("setup-project", 1))
        self.assertIn("--allow-labhand", argv)
        self.assertIn("--supervised", (self.ccb / "setup.log").read_text())

    def test_supervised_setup_older_copy_as_today(self):
        self.assertNotIn("--supervised", self.setup_argv(False))

    def test_supervised_setup_not_without_the_roles_pack_or_with_lean_off(self):
        self.assertNotIn("--supervised", self.setup_argv(True, pack=""))
        self.assertNotIn("--supervised", self.setup_argv(True, node=None))      # a bare beacon job has no pack
        self.lean(False)
        self.assertNotIn("--supervised", self.setup_argv(True))

    def test_supervised_setup_not_on_the_fallback(self):
        """A pack that lost a file is a remainder: the session starts on the fallback, so beacon writes its rules in full."""
        rules = self.ccb / "rules"
        shutil.copytree(termlaunch.RULES_DIR, rules)
        cmd = orch_base.setup_step(sys.executable, "/p", False)
        knows = mock.Mock(returncode=0, stdout="usage: [--supervised]")
        with mock.patch.object(termlaunch, "RULES_DIR", rules), \
                mock.patch.object(leanstart.subprocess, "run", return_value=knows):
            for node in ("builder", "small", "reviewer"):
                self.assertEqual(leanstart.supervised_args({"node": node}, cmd, {}), ["--supervised"], node)
            (rules / "src" / "60-worker.md").unlink()
            self.assertTrue(rulepack.pack("reviewer"))
            for node in ("builder", "small", "reviewer", "reader", "nobody"):
                self.assertEqual(leanstart.supervised_args({"node": node}, cmd, {}), [], node)

    def test_supervised_setup_help_that_fails_or_only_looks_alike(self):
        cmd = orch_base.setup_step(sys.executable, "/p", False)
        for rc, text in ((2, "--supervised"), (0, "--supervised-by NAME"), (0, "--no--supervised")):
            with mock.patch.object(rulepack, "rules", return_value=("P", True)), \
                    mock.patch.object(leanstart.subprocess, "run", return_value=mock.Mock(returncode=rc, stdout=text)):
                self.assertEqual(leanstart.supervised_args({"node": "builder"}, cmd, {}), [], text)
        with mock.patch.object(rulepack, "rules", return_value=("P", True)), \
                mock.patch.object(leanstart.subprocess, "run", side_effect=OSError("gone")):
            self.assertEqual(leanstart.supervised_args({"node": "builder"}, cmd, {}), [])


if __name__ == "__main__":
    unittest.main()
