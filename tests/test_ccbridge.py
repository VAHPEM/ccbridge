# -*- coding: utf-8 -*-
"""ccbridge end to end against a fake `claude` and a fake `beacon` (no model, no network; the whole suite: CLAUDE.md "Test", details in docs/ARCHITECTURE.md)."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import tmp_owner  # noqa: E402
from model_args import named  # noqa: E402
from ccbridge import (bootinfo, config, digest, jobs, ledgerio, orch_base, orch_finish, orch_plans, runner,  # noqa: E402
                      stream, termlaunch)
from ccbridge.runner import last_json_object  # noqa: E402
from board_http import stop_board  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccbridge-test-"))
        self.home = self.tmp / "home"
        self.project = self.tmp / "project"
        self.project.mkdir()
        self.fake = self.tmp / "claude"
        shutil.copy(TESTS / "fake_claude.py", self.fake)
        self.fake.chmod(0o755)
        self.args_log = self.tmp / "claude-args.jsonl"
        self.beacon_log = self.tmp / "beacon-args.jsonl"
        self.env = dict(os.environ, CCBRIDGE_HOME=str(self.home), CCBRIDGE_CLAUDE=str(self.fake),
                        CCBRIDGE_NO_WINDOW="1", CCBRIDGE_NO_NOTIFY="1", FAKE_CLAUDE_ARGS=str(self.args_log),
                        CCBRIDGE_BEACON_HOME=str(TESTS / "fake_beacon"), CCBRIDGE_BEACON_PYTHON=sys.executable,
                        CCBRIDGE_BEACON_RUNS=str(self.tmp / "runs"), FAKE_BEACON_LOG=str(self.beacon_log),
                        PYTHONPATH=str(ROOT))
        # the tests play the orchestrator, even when they run inside a Claude Code session
        for var in ("CCBRIDGE_PERMISSION_MODE", "CLAUDECODE", "BEACON_RUN", "BEACON_WATCHDOG",
                    "CCBRIDGE_MAX_PARALLEL", "CCBRIDGE_WORKTREES_DIR"):
            self.env.pop(var, None)
        os.environ["CCBRIDGE_HOME"] = str(self.home)   # for in-process jobs.* calls

    def tearDown(self):
        for j in jobs.all_jobs():
            if j.status() in jobs.ACTIVE:
                jobs.stop(j, grace_int=2, grace_term=2)
        stop_board(self.home)          # of a test that asked for one (`allow_board`): its record goes with the home
        tmp_owner.remove(self.tmp)

    def cc(self, *args, check=True, extra_env=None):
        env = dict(self.env, **(extra_env or {}))
        p = subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", *named(args)], capture_output=True, text=True, env=env,
                           cwd=str(self.tmp), timeout=300)
        if check and p.returncode not in (0,):
            raise AssertionError(f"ccbridge {args} -> {p.returncode}\n{p.stdout}\n{p.stderr}")
        return p

    def configure(self, *pairs):
        """`ccbridge config KEY=VALUE ...` as set-up: the same `config.save` in this process, without a program's start. A test of the
        command itself takes `self.cc("config", ...)`."""
        updates = {}
        for kv in pairs:
            k, sep, v = kv.partition("=")
            assert sep and k in config.DEFAULTS, kv
            try:
                updates[k] = json.loads(v)
            except ValueError:
                updates[k] = v
        with mock.patch.dict(os.environ, CCBRIDGE_HOME=self.env["CCBRIDGE_HOME"]):
            config.save(updates)
            bootinfo.clock_shift()          # as any command: this boot is noted in the home (a later one would, in the middle of a test)

    def cc_done(self, *args, check=True, extra_env=None):
        """`ccbridge run|resume|beacon ...`, then wait for that job to end, polled every 0.1 s (`run --wait` polls
        every 3 s; test_beacon_new_run keeps covering `--wait` itself)."""
        p = self.cc(*args, check=check, extra_env=extra_env)
        if p.returncode == 0:
            self.cc("wait", jobs.resolve().id, "--timeout", "120", "--interval", "0.1", check=False)
        return p

    def wait_text(self, path, text, within=60):
        """Poll `path` until it contains `text` (the event a test waits for, instead of a fixed sleep)."""
        end = time.time() + within
        while time.time() < end:
            if path.exists() and text in path.read_text(errors="replace"):
                return
            time.sleep(0.05)
        self.fail(f"{path} never contained {text!r}")

    def claude_calls(self):
        return [json.loads(x) for x in self.args_log.read_text().splitlines()] if self.args_log.exists() else []


class TestRun(Base):
    def test_run_wait_digest(self):
        out = self.cc("run", "--cwd", str(self.project), "--prompt", "# Fix a.py\nmake it work").stdout
        self.assertIn("started", out)
        job = jobs.resolve()
        w = self.cc("wait", job.id, "--timeout", "120", "--interval", "0.2")
        self.assertIn("· done ·", w.stdout)
        self.assertEqual(job.status(), "done")
        r = job.result
        self.assertEqual(r["report"]["STATUS"], "done")
        self.assertEqual(r["report"]["SUMMARY"], "Changed a.py.\nIt works.")
        self.assertEqual(r["report"]["NEXT"], "test on ARM64 Kali")
        self.assertAlmostEqual(r["cost_usd"], 0.1234)
        self.assertEqual(r["session_id"], job.meta["session_id"])
        self.assertEqual(len(r["errors"]), 1)          # the failed Edit
        argv = self.claude_calls()[0]
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertIn("--permission-prompts", argv)
        self.assertEqual(argv[argv.index("--session-id") + 1], job.meta["session_id"])
        self.assertIn("--append-system-prompt", argv)
        self.assertIn("CCBRIDGE REPORT", argv[argv.index("--append-system-prompt") + 1])
        self.assertEqual(job.meta["title"], "Fix a.py")
        self.assertIn("<brief.md>", job.meta["command"])
        d = self.cc("digest", job.id).stdout
        for needle in ("JOB ", "Bash 1", "Edit 1", "files edited with Edit/Write:", "tool errors: 1", "FINAL MESSAGE:",
                       "STATUS: done", "⚙ Bash: ls -la"):
            self.assertIn(needle, d)
        v = self.cc("view", job.id).stdout
        self.assertIn("■ job", v)
        self.assertIn("NEXT: test on ARM64 Kali", v)

    def test_resume_uses_parent_session(self):
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "first")
        parent = jobs.resolve()
        self.cc_done("resume", parent.id, "--prompt", "second")
        child = jobs.resolve()
        self.assertNotEqual(child.id, parent.id)
        self.assertEqual(child.meta["parent"], parent.id)
        argv = self.claude_calls()[-1]
        self.assertEqual(argv[argv.index("--resume") + 1], parent.meta["session_id"])
        self.assertNotIn("--session-id", argv)
        self.assertEqual(child.status(), "done")

    def test_resume_refused_while_running(self):
        self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP30")
        job = jobs.resolve()
        p = self.cc("resume", job.id, "--prompt", "again", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("still", p.stderr)

    def test_stop_interrupts(self):
        self._stop_interrupts()

    def test_load_robust_stop_interrupts_a_slow_starting_claude(self):
        # a loaded machine: claude needs 1.5 s before its SIGINT handler exists (the old fixed 0.5 s was too short)
        self._stop_interrupts(extra_env={"FAKE_CLAUDE_START_DELAY": "1.5"})

    def _stop_interrupts(self, extra_env=None):
        self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP60", extra_env=extra_env)
        job = jobs.resolve()
        deadline = time.time() + 60
        while not job.child_pid and time.time() < deadline:
            time.sleep(0.1)
        # the fake claude emits its init event only after its SIGINT handler is installed (not a fixed 0.5 s)
        self.wait_text(job.p("stream.jsonl"), '"subtype": "init"')
        child = job.child_pid
        out = self.cc("stop", job.id).stdout
        self.assertIn("SIGINT", out)
        self.assertEqual(job.status(), "stopped")
        self.assertFalse(jobs.pid_alive(child))
        self.assertEqual(job.result["subtype"], "error_during_execution")

    def test_failure_is_recorded(self):
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "FAIL please", check=False)
        job = jobs.resolve()
        self.assertEqual(job.status(), "failed")
        self.assertIn("something broke", job.result["stderr_tail"])

    def test_lost_runner(self):
        self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP60")
        job = jobs.resolve()
        deadline = time.time() + 60
        while not job.child_pid and time.time() < deadline:
            time.sleep(0.1)
        child = job.child_pid
        os.kill(job.runner_pid, signal.SIGKILL)
        os.kill(child, signal.SIGKILL)
        deadline = time.time() + 30
        while jobs.pid_alive(job.runner_pid) and time.time() < deadline:
            time.sleep(0.1)
        self.assertEqual(job.status(), "lost")

    def test_usage_errors(self):
        p = self.cc("run", "--cwd", str(self.tmp / "nope"), "--prompt", "x", check=False)
        self.assertEqual(p.returncode, 2)
        p = self.cc("run", "--cwd", str(self.project), check=False)
        self.assertEqual(p.returncode, 2)
        p = self.cc("run", "--cwd", str(self.project), "--prompt", "x", "--permission-mode", "yolo", check=False)
        self.assertEqual(p.returncode, 2)
        p = self.cc("status", "nothing-like-this", check=False)
        self.assertEqual(p.returncode, 2)       # an unknown id is a refusal (C8 review F4)

    def test_child_env_drops_ccbridge_from_pythonpath(self):
        env_log = self.tmp / "env.jsonl"
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "x",
                     extra_env={"FAKE_CLAUDE_ENV": str(env_log), "PYTHONPATH": f"{ROOT}{os.pathsep}/opt/keep"})
        seen = json.loads(env_log.read_text().splitlines()[-1])["PYTHONPATH"]
        self.assertEqual(seen, "/opt/keep")

    def test_child_env_strips_session_markers(self):
        """A parent Claude Code session's variables (an orchestrator pane's) reach no job and no beacon step."""
        names = """CLAUDECODE CLAUDE_CODE_ENTRYPOINT CLAUDE_CODE_SESSION_ID CLAUDE_CODE_CHILD_SESSION
            CLAUDE_CODE_SESSION_ATTENDED CLAUDE_CODE_MESSAGING_SOCKET CLAUDE_CODE_MESSAGING_TOKEN CLAUDE_CODE_EXECPATH
            CLAUDE_CODE_CHILD_NOTES_DIR CLAUDE_PID CLAUDE_PLUGIN_ROOT CLAUDE_PLUGIN_LIST_FILE CLAUDE_EFFORT
            CLAUDE_ENV_FILE CLAUDE_PROJECT_DIR AI_AGENT CLAUDE_CODE_STARTER_MAY_HOLD_CONNECTOR_FILE
            CLAUDE_CODE_INVOKED_SKILLS""".split()                              # literal: a dropped name fails here
        self.assertEqual(sorted(termlaunch.SESSION_MARKERS), sorted(names))
        self.assertLessEqual(set(names), set(termlaunch.MARKERS))           # one list: a pane drops them too
        pane_only = ("CCBRIDGE_TERM_TOKEN", "CCBRIDGE_TERM_PANE", "CCBRIDGE_TERM_HOST_TAG", "CCBRIDGE_TERM_DIR")
        self.assertEqual(sorted(ledgerio.PANE_VARS), sorted(pane_only))
        markers = dict.fromkeys(names + list(pane_only), "parent")
        # beacon's / ccbridge's job markers (what refuse_inside_worker and the kill tag rely on) stay, and so do
        # the login and the user's own Claude Code settings
        kept = dict.fromkeys([k for k in termlaunch.MARKERS if k not in markers], "job")
        kept.update(CLAUDE_CODE_OAUTH_TOKEN="login", CLAUDE_CONFIG_DIR="/cfg")
        other = {"ANTHROPIC_API_KEY": "sk-x", "PYTHONPATH": f"{ROOT}{os.pathsep}/opt/keep"}
        with mock.patch.dict(os.environ, dict(markers, **kept, **other)):
            child, steps = runner.child_env(), runner.beacon_env({"beacon_home": "/bh"})
        for env, pythonpath in ((child, "/opt/keep"), (steps, f"/bh{os.pathsep}/opt/keep")):
            self.assertEqual(sorted(set(markers) & set(env)), [])
            self.assertEqual({k: env.get(k) for k in kept}, kept)
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            self.assertEqual(env["PYTHONPATH"], pythonpath)

    def test_child_env_strips_session_markers_helper_env(self):
        """The ledger helper, so a plan's verify, sees none either; the rest of its environment is unchanged."""
        markers = dict.fromkeys(termlaunch.SESSION_MARKERS, "parent")
        base = dict(markers, CLAUDE_CONFIG_DIR="/cfg", PYTHONPATH="/other")
        with mock.patch.dict(os.environ, base):
            inherited = ledgerio.helper_env("/bh")
        for env in (inherited, ledgerio.helper_env("/bh", base)):
            self.assertEqual(sorted(set(markers) & set(env)), [])
            self.assertEqual((env["CLAUDE_CONFIG_DIR"], env["PYTHONPATH"]), ("/cfg", "/bh"))

    def test_child_env_strips_session_markers_from_a_job(self):
        env_log = self.tmp / "env.jsonl"
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "x",       # CLAUDECODE would be refused here
                     extra_env={"FAKE_CLAUDE_ENV": str(env_log), "CLAUDE_CODE_MESSAGING_TOKEN": "pane",
                                "CLAUDE_CODE_SESSION_ID": "pane"})
        seen = json.loads(env_log.read_text().splitlines()[-1])["names"]
        self.assertEqual(sorted(set(seen) & set(termlaunch.SESSION_MARKERS)), [])

    def test_child_env_strips_session_markers_guard_without_claudecode(self):
        """A plan's verify has no CLAUDECODE (`helper_env`); its kill tag still refuses the orchestrator's commands."""
        probe = self.tmp / "probe.py"
        probe.write_text("from ccbridge import orch_base\n"
                         "try:\n    orch_base.refuse_inside_worker(); print('ALLOWED')\n"
                         "except orch_base.OrchestratorError:\n    print('REFUSED')\n")
        env = ledgerio.helper_env("/bh", dict(os.environ, CCBRIDGE_HOME=str(self.home), CLAUDECODE="1"))
        env["PYTHONPATH"] = str(ROOT)
        self.assertNotIn("CLAUDECODE", env)
        out = ledgerio.run_check(f"'{sys.executable}' -B '{probe}'", str(self.tmp), 60, env=env)["tail"]
        self.assertEqual(out, "REFUSED")

    def test_child_env_strips_session_markers_from_the_runner(self):
        """The runner is the worker's parent: `ps -E` there must not show the pane's token."""
        names = termlaunch.SESSION_MARKERS + ledgerio.PANE_VARS
        job = mock.Mock(dir=self.tmp, p=lambda name: self.tmp / name, runner_pid=1)
        with mock.patch.dict(os.environ, dict.fromkeys(names, "pane")), \
                mock.patch.object(jobs.subprocess, "Popen", return_value=mock.Mock(returncode=0)) as popen:
            jobs.spawn_runner(job)
        env = popen.call_args.kwargs["env"]
        self.assertEqual(sorted(set(names) & set(env)), [])
        self.assertIn("PATH", env)

    def test_child_env_strips_session_markers_api_keys(self):
        """No API key in the ledger helper (a plan's verify runs repo code) or the runner (`ps -E` from the worker)."""
        keys = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "BEACON_API_KEY", "BEACON_API_KEY_FILE")
        self.assertEqual(runner.API_KEYS, keys)
        job = mock.Mock(dir=self.tmp, p=lambda name: self.tmp / name, runner_pid=1)
        with mock.patch.dict(os.environ, dict.fromkeys(keys, "sk-x")), \
                mock.patch.object(jobs.subprocess, "Popen", return_value=mock.Mock(returncode=0)) as popen:
            jobs.spawn_runner(job)
            envs = [popen.call_args.kwargs["env"], ledgerio.helper_env("/bh"),
                    ledgerio.helper_env("/bh", dict(os.environ))]
        for env in envs:
            self.assertEqual(sorted(set(keys) & set(env)), [])
            self.assertIn("PATH", env)

    def test_child_env_strips_session_markers_from_beacon_steps(self):
        """The beacon steps outside `run_steps`: teardown, plan init, graph, digest's status."""
        class Seen(Exception):
            pass

        real, envs = subprocess.run, []

        def run(cmd, *args, **kw):
            if "beacon" not in " ".join(map(str, cmd[1:3])):
                return real(cmd, *args, **kw)
            envs.append(kw["env"])
            raise Seen

        bhome = str(TESTS / "fake_beacon")
        cfg = {"beacon_home": bhome, "beacon_python": sys.executable, "beacon_runs": str(self.tmp / "runs")}
        run_dir = self.tmp / "run"
        run_dir.mkdir()
        task = mock.Mock(data={"wired": True, "workdir": str(self.tmp), "beacon_run": str(run_dir)})
        job = mock.Mock(meta=dict(cfg, beacon_run=str(run_dir)), result={}, id="j", status=lambda: "done",
                        elapsed=lambda: 1)
        job.p = lambda name: self.tmp / name
        calls = {
            "teardown": lambda: orch_finish.teardown(cfg, task),
            "plan init": lambda: orch_plans.create_plan(cfg, "t", "- [ ] x", str(self.tmp)),
            "graph": lambda: orch_base.write_graph(cfg, task),
            "digest": lambda: digest.digest_beacon(job),
        }
        pane = dict.fromkeys(termlaunch.SESSION_MARKERS + ledgerio.PANE_VARS + runner.API_KEYS, "pane")
        for name, call in calls.items():
            with self.subTest(name), mock.patch.dict(os.environ, dict(pane, CCBRIDGE_HOME=str(self.home))), \
                    mock.patch.object(orch_plans, "refuse_inside_worker"), \
                    mock.patch.object(orch_finish, "strip_mast", lambda t: []), \
                    mock.patch("subprocess.run", run):
                envs.clear()
                self.assertRaises(Seen, call)
                self.assertEqual(sorted(set(pane) & set(envs[0])), [])
                self.assertEqual(envs[0]["PYTHONPATH"].split(os.pathsep)[0], bhome)

    def test_pid_alive_expect(self):
        self.assertTrue(jobs.pid_alive(os.getpid()))
        self.assertFalse(jobs.pid_alive(os.getpid(), expect="no-such-text-in-my-command-line"))
        self.assertFalse(jobs.pid_alive(None))

    def test_wait_exit_code_running(self):
        self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP30")
        # the event: the runner has started claude (else a loaded machine shows it still "starting" after 1 s)
        self.wait_text(jobs.resolve().p("stream.jsonl"), '"subtype": "init"')
        p = self.cc("wait", "--timeout", "1", "--interval", "0.2", check=False)
        self.assertEqual(p.returncode, 3)
        self.assertIn("running", p.stdout)


class TestBeacon(Base):
    def test_beacon_new_run(self):
        ck = self.tmp / "ck.md"
        ck.write_text("# Toy run\n- [ ] P1: solve it\n  verify: true\n")
        out = self.cc("beacon", "--cwd", str(self.project), "--checklist", str(ck), "--wait", "120").stdout
        self.assertIn("beacon init", out)
        job = jobs.resolve()
        self.assertEqual(job.meta["kind"], "beacon")
        self.assertEqual(job.status(), "done")
        r = job.result
        self.assertEqual(r["why"], "gate_no_open_problems")
        self.assertTrue(r["report_path"].endswith("REPORT.md"))
        calls = [json.loads(x) for x in self.beacon_log.read_text().splitlines()]
        init, setup, watch = calls[0], calls[1], calls[2]
        self.assertEqual(init[0], "init")
        self.assertIn("permission_mode=auto", init)
        self.assertEqual(init[init.index("--workdir") + 1], str(self.project))
        self.assertEqual(setup[0], "setup-project")
        self.assertEqual(watch[0], "watch")
        self.assertEqual(watch[watch.index("--permission-mode") + 1], "auto")
        self.assertIn("--no-prompts", watch)
        d = self.cc("digest", job.id).stdout
        for needle in ("BEACON JOB", "LEDGER (beacon status)", "P1 [done]", "REPORT.md", "LATEST SESSION",
                       "mcp__beacon__ledger_view"):
            self.assertIn(needle, d)

    def test_beacon_existing_run_skips_init(self):
        run = self.tmp / "runs" / "existing"
        run.mkdir(parents=True)
        (run / "ledger.db").write_text(json.dumps({"problems": [{"id": "P1", "title": "x", "status": "todo"}],
                                                   "questions": [], "events": [], "nodes": []}))
        self.cc_done("beacon", "--cwd", str(self.project), "--run", str(run), "--no-setup")
        calls = [json.loads(x) for x in self.beacon_log.read_text().splitlines()]
        self.assertEqual([c[0] for c in calls], ["watch"])

    def test_beacon_setup_failure_marks_job_failed(self):
        ck = self.tmp / "ck.md"
        ck.write_text("- [ ] P1\n")
        p = self.cc("beacon", "--cwd", str(self.project), "--checklist", str(ck), check=False,
                    extra_env={"FAKE_BEACON_SETUP_FAIL": "1"})
        self.assertEqual(p.returncode, 1)          # a beacon step failed: OperationFailed
        job = jobs.resolve()
        self.assertEqual(job.status(), "failed")
        self.assertIn("setup-project", job.result["error"])

    def test_beacon_refuses_project_containing_its_supervisor(self):
        ck = self.tmp / "ck.md"
        ck.write_text("- [ ] P1\n")
        p = self.cc("beacon", "--cwd", str(TESTS), "--checklist", str(ck), check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("frozen", p.stderr)

    def test_beacon_stop(self):
        ck = self.tmp / "ck.md"
        ck.write_text("- [ ] P1\n")
        self.cc("beacon", "--cwd", str(self.project), "--checklist", str(ck), extra_env={"FAKE_BEACON_SLEEP": "60"})
        job = jobs.resolve()
        deadline = time.time() + 60
        while not job.child_pid and time.time() < deadline:
            time.sleep(0.1)
        self.wait_text(job.p("watch.out"), "session 1")   # printed after the fake's SIGINT handler is installed
        self.cc("stop", job.id)
        self.assertEqual(job.status(), "stopped")
        self.assertEqual(job.result["why"], "interrupted")


class TestUnits(unittest.TestCase):
    def test_parse_report_variants(self):
        txt = ("blah\n## CCBRIDGE REPORT\n**STATUS:** partial\nSUMMARY: two\nlines\n- CHANGES: a.py\n  b.py\n"
               "VERIFICATION: x\nDECISIONS: none\nOPEN: P2 needs a key\nNEXT: do P2\n\n## Unrelated\nignored")
        r = stream.parse_report(txt)
        self.assertEqual(r["STATUS"], "partial")
        self.assertEqual(r["SUMMARY"], "two\nlines")
        self.assertEqual(r["CHANGES"], "a.py\n  b.py")
        self.assertEqual(r["NEXT"], "do P2")
        self.assertEqual(stream.parse_report("no report here"), {})

    def test_render_and_summarize(self):
        evs = [{"type": "system", "subtype": "init", "session_id": "s", "model": "m", "permissionMode": "auto"},
               {"type": "assistant", "parent_tool_use_id": "p", "message": {"content": [
                   {"type": "tool_use", "id": "a", "name": "Grep", "input": {"pattern": "foo", "path": "src"}}]}},
               {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a",
                                                         "content": [{"type": "text", "text": "x\ny"}]}]}}]
        lines = stream.timeline(evs)
        self.assertTrue(lines[0].startswith("▶ session s"))
        self.assertEqual(lines[1], "  │ ⚙ Grep: foo  in src")
        self.assertIn("ok (2 lines)", lines[2])
        s = stream.summarize(evs)
        self.assertEqual(s["tools"], {"Grep": 1})
        self.assertEqual(s["subagent_events"], 1)

    def test_last_json_object(self):
        text = "[beacon watch] session 1\n{not json\n{\n  \"why\": \"x\",\n  \"sessions\": 2\n}\n"
        self.assertEqual(last_json_object(text), {"why": "x", "sessions": 2})
        self.assertIsNone(last_json_object("nothing"))


if __name__ == "__main__":
    unittest.main()
