# -*- coding: utf-8 -*-
"""The A/B features `logfilter` and `handoff` wired into Factory workers (docs/ab-experiment.md "Features"), against a
fake agent-usage-coach: `coach_python` is a shell script that answers the version check and runs the fake package's
`fake.sh`, which records each call in `calls.log` and prints known lines."""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store_both  # noqa: E402
from test_eureka_tasks import EurekaBase  # noqa: E402

from ccbridge import cli_admin, cli_ledger, config, contract, handoff_wrap, orch_problems, tasks, worker_sandbox  # noqa: E402

FAKE_PY = """#!/bin/sh
if [ "$1" = "-c" ]; then echo "$FAKE_VERSION"; exit 0; fi
if [ "$1" = "-I" ]; then exec python3 "$@"; fi
pkg="$1"; shift
exec /bin/sh "$pkg/fake.sh" "$@"
"""
FAKE_SH = r"""
d=$(dirname "$0")
printf '%s\n' "$*" >> "$d/../calls.log"
if [ -n "$FAKE_NO_HANDOFF" ] && [ "$1" = handoff ]; then echo "error: invalid choice: 'handoff'" >&2; exit 2; fi
if [ -n "$FAKE_CRASH" ] && [ "$1 $2" = "handoff verify" ]; then echo "Traceback: PermissionError" >&2; exit 1; fi
case "$1 $2" in
  "logfilter hook-command") printf "sh -c 'FAKEHOOK %s \"\$@\"; exit 0' sh\n" "$*" ;;
  "handoff reject") printf 'REJECTED FAKE: %s\n' "$*" ;;
  "handoff status") printf 'P1 round 1: reviewed version abc123: still wrong\n  code changed since: 1 files\n' ;;
  "handoff verify") dir=$4; p=$8; while [ "$1" != "--" ]; do shift; done; shift; echo WRAPPED; "$@"; c=$?
    mkdir -p "$dir"; n=$(ls "$dir" | grep -c "^$p-"); printf '{"exit_code": %d}\n' $c > "$dir/$p-$((n + 1)).json"
    exit $c ;;
esac
"""
EXP = {"enabled": True, "name": "g9-1", "block_size": 2, "arms": {"control": {}, "p1": {"features": []}}}


class FeatureBase(EurekaBase):
    def setUp(self):
        super().setUp()
        self.coach = self.tmp / "coach"
        pkg = self.coach / "agent_usage_coach"
        pkg.mkdir(parents=True)
        (pkg / "__main__.py").write_text("")
        (pkg / "fake.sh").write_text(FAKE_SH)
        self.py = self.tmp / "fakepy"
        self.py.write_text(FAKE_PY)
        self.py.chmod(0o755)
        self.chome = self.tmp / "coach-home"
        os.environ["FAKE_VERSION"] = "3 12"

    def calls(self):
        p = self.coach / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    def setup_cfg(self, features=(), arm="p1", **more):
        exp = dict(EXP, arms={"control": {}, "p1": {"features": list(features)}})
        (self.home / "config.json").write_text(json.dumps(dict(dict(
            ab_experiments=[exp] if features else [], coach_root=str(self.coach), coach_python=str(self.py),
            coach_home=str(self.chome)), **more)))
        if features:
            (self.home / "ab").mkdir(exist_ok=True)
            store_both.put_doc(self.home / "ab" / "g9-1.json",
                               {"experiment": "g9-1", "arms": ["control", "p1"], "block_size": 2, "remaining": [arm]})

    def made(self, *more):
        _c, out, _e = self.new(*more)
        t = self.newest()
        self.wait_ended(t)
        return t, out

    def watch_argv(self):
        return [json.loads(x) for x in self.beacon_log.read_text().splitlines() if x.startswith('["watch"')][-1]

    def settings_arg(self):
        argv = self.watch_argv()
        return argv[argv.index("--settings") + 1]

    def cont(self, t, note):
        """`task continue T --note NOTE` with P1 still open (the fake run settles every problem by itself)."""
        open_p1 = {"problems": [{"id": "P1", "status": "todo"}], "questions": [], "pending": [], "proposed": []}
        with mock.patch("ccbridge.orch_tasks.ledger_state", lambda cfg, tt: open_p1):
            self.ok("task", "continue", t.id, "--note", note, "--no-window")
        self.wait_ended(t)

    def show(self, t):
        return self.ok("task", "show", t.id)

    def fake_ledger(self, problems):
        """orch_problems' ledger reads / writes replaced: -> the list of (op, args) it was asked for."""
        ops = []
        for name, fn in (("ledger_state", lambda cfg, t: {"problems": problems}),
                         ("ledger_op", lambda cfg, t, op, **a: ops.append((op, a)) or {"id": a.get("problem", "P9"),
                                                                                        "status": "open",
                                                                                        "verify_cmd": a.get("verify")})):
            p = mock.patch.object(orch_problems, name, fn)
            p.start()
            self.addCleanup(p.stop)
        return ops


# --- P1: config, doctor, logfilter --------------------------------------------------------------------------------------
class TestLogfilter(FeatureBase):
    def test_g9wire_logfilter_config_defaults_and_python_choice(self):
        self.assertEqual((config.DEFAULTS["coach_root"], config.DEFAULTS["coach_python"],
                          config.DEFAULTS["coach_home"]), ("~/agent-usage-coach", "", "~/.agent-usage-coach"))
        self.setup_cfg()
        co = config.coach(config.load())
        self.assertEqual((co["python"], co["version"], co["problem"]), (str(self.py), (3, 12), None))
        self.assertEqual(co["home"], str(self.chome))
        os.environ["FAKE_VERSION"] = "3 9"                         # /usr/bin/python3 of this Mac: too old
        co = config.coach(config.load())
        self.assertEqual(co["python"], "")
        self.assertIn("3.9", co["problem"])
        self.assertIn("3.12", co["problem"])
        bindir = self.tmp / "bin"                                  # unset: the first python3* of 3.12+ on PATH
        bindir.mkdir()
        for name, ver in (("python3", "3 9"), ("python3.13", "3 13")):
            (bindir / name).write_text(f"#!/bin/sh\necho '{ver}'\n")
            (bindir / name).chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": str(bindir)}):
            co = config.coach(dict(config.load(), coach_python=""))
        self.assertEqual((co["python"], co["version"]), (str(bindir / "python3.13"), (3, 13)))

    def test_g9wire_logfilter_doctor_row(self):
        self.setup_cfg()
        rows = []
        cli_admin._coach_row(config.load(), lambda lvl, what, detail="": rows.append((lvl, what, detail)))
        self.assertEqual(rows[0][:2], ("OK", "coach"))
        self.assertIn("3.12", rows[0][2])
        self.assertIn("`logfilter hook-command` answers", rows[0][2])
        self.assertEqual(self.calls()[0].split()[:2], ["logfilter", "hook-command"])
        (self.coach / "agent_usage_coach" / "__main__.py").unlink()
        rows.clear()
        cli_admin._coach_row(config.load(), lambda lvl, what, detail="": rows.append((lvl, what, detail)))
        self.assertEqual(rows[0][:2], ("WARN", "coach"))
        self.assertIn("missing", rows[0][2])

    def test_g9wire_logfilter_hook_in_the_worker_settings_file(self):
        self.setup_cfg(["logfilter"])
        t, out = self.made()
        job = t.last_job
        path = str(job.p("worker_settings.json"))
        self.assertEqual(self.settings_arg(), path)                # a file in the job dir, not inline JSON
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        got = json.loads(Path(path).read_text())
        want = json.loads(worker_sandbox.worker_settings(False, own_path=path))
        self.assertEqual(got["permissions"], want["permissions"])  # the same deny rules, and its own path
        logs = str(self.chome / "logs" / t.id)
        line = f"sh -c 'FAKEHOOK logfilter hook-command --log-dir {logs} --settings-file {path} \"$@\"; exit 0' sh"
        self.assertEqual(got["hooks"], {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                                                         "command": line}]},
                                                       {"matcher": "Bash", "hooks": [{"type": "command", "command":
                                                        worker_sandbox.launchlog_hook("job")}]}],
                                         **{ev: [{"matcher": "Bash", "hooks": [{"type": "command", "command":
                                                  worker_sandbox.launchlog_hook("job")}]}]
                                            for ev in ("PostToolUse", "PostToolUseFailure")}})   # T3: both run
        self.assertEqual(self.calls(), [f"logfilter hook-command --log-dir {logs} --settings-file {path}"])
        self.assertIn("A/B feature logfilter", out)
        self.assertIn(logs, self.show(t))

    def test_g9wire_logfilter_coach_unusable_adds_no_hook_and_says_so(self):
        self.setup_cfg(["logfilter"], coach_root=str(self.tmp / "nowhere"))
        t, out = self.made()
        self.assertEqual(self.settings_arg(), worker_sandbox.worker_settings(False))    # inline, as before
        self.assertFalse(t.last_job.p("worker_settings.json").exists())
        self.assertIn("A/B feature logfilter not applied", out)
        self.assertIn("A/B feature logfilter not applied", self.show(t))
        self.assertIn("missing", self.show(t))

    def test_g9wire_logfilter_hook_command_failing_adds_no_hook(self):
        self.setup_cfg(["logfilter"])
        (self.coach / "agent_usage_coach" / "fake.sh").write_text("echo boom >&2; exit 2\n")
        t, out = self.made()
        self.assertEqual(self.settings_arg(), worker_sandbox.worker_settings(False))
        self.assertIn("`logfilter hook-command` exited 2: boom", self.show(t))

    def test_g9wire_logfilter_and_handoff_not_applied_to_mast_tasks(self):
        self.setup_cfg()
        t = tasks.new_task("mast one", repo=str(self.repo), features=["handoff", "logfilter"], mast={"policy": "p"},
                           base_commit="abc")
        out = orch_problems.features_start(config.load(), t, None, True)
        self.assertEqual(len(out), 1)
        self.assertIn("logfilter, handoff not applied", out[0])
        self.assertIn("--mast", t.read("progress.md"))
        self.assertEqual(orch_problems.features_start(config.load(), t, None, False), [])
        self.assertEqual(self.calls(), [])


# --- P2: verify commands wrapped by `handoff verify` ----------------------------------------------------------------
class TestHandoffVerify(FeatureBase):
    ORIG = "echo \"it's $X\"; exit 3"

    def task(self, **more):
        return tasks.new_task("handoff one", repo=str(self.repo), features=["handoff"], base_commit="feed249f",
                              workdir=str(self.repo), **more)

    def test_g9wire_verify_wrapper_runs_the_coach_and_falls_back(self):
        self.setup_cfg()
        t = self.task()
        co = config.coach(config.load())
        cmd = orch_problems.wrap_verify(co, t, "P3", self.ORIG)
        r = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, cwd=self.repo,
                           env=dict(os.environ, X="x1"))
        self.assertEqual((r.returncode, r.stdout), (3, "WRAPPED\nit's x1\n"))
        hdir = self.chome / "handoff" / t.id
        self.assertEqual(self.calls(), [f"handoff verify --dir {hdir} --base feed249f --problem P3 -- sh -c {self.ORIG}"])
        (self.coach / "agent_usage_coach" / "__main__.py").unlink()     # the coach's folder gone: the original
        r = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, cwd=self.repo,
                           env=dict(os.environ, X="x2"))
        self.assertEqual((r.returncode, r.stdout), (3, "it's x2\n"))
        self.assertEqual(len(self.calls()), 1)

    def test_g9fix_verify_failing_coach_never_changes_the_exit_code(self):
        """R3-1: an older coach (no `handoff`), a crash, coach_home not writable: the original's exit code, its output
        last; a working coach's record decides once, the command running once."""
        self.setup_cfg()
        t = self.task()
        co = config.coach(config.load())
        for env in ({"FAKE_NO_HANDOFF": "1"}, {"FAKE_CRASH": "1"}, {}):
            for orig, code in (("echo ran; true", 0), ("echo ran; exit 3", 3)):
                r = subprocess.run(["sh", "-c", orch_problems.wrap_verify(co, t, "P3", orig)], capture_output=True,
                                   text=True, cwd=self.repo, env=dict(os.environ, **env))
                self.assertEqual((r.returncode, r.stdout.count("ran"), r.stdout.endswith("ran\n")),
                                 (code, 1, True), (env, orig, r.stdout, r.stderr))
        recs = sorted(p.name for p in (self.chome / "handoff" / t.id).iterdir())
        self.assertEqual(recs, ["P3-1.json", "P3-2.json"])         # only the working coach's two runs

    def test_g9fix_verify_older_coach_is_not_usable_for_handoff(self):
        self.setup_cfg()
        os.environ["FAKE_NO_HANDOFF"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_NO_HANDOFF", None)
        co, why = orch_problems._handoff(config.load(), self.task())
        self.assertIsNone(co)
        self.assertIn("`handoff --help` exited 2", why)
        rows = []
        cli_admin._coach_row(config.load(), lambda lvl, what, detail="": rows.append((lvl, detail)))
        self.assertEqual([lvl for lvl, _ in rows], ["OK", "WARN"])
        self.assertIn("handoff not applied", rows[1][1])

    def test_g9wire_verify_checklist_wrapped_at_first_start(self):
        self.setup_cfg(["handoff"])
        ops = self.fake_ledger([{"id": "P1", "status": "open", "verify_cmd": "false"},
                                {"id": "P2", "status": "done", "verify_cmd": "true"},
                                {"id": "P3", "status": "open", "verify_cmd": None}])
        t, out = self.made()
        self.assertEqual([(op, a.get("problem")) for op, a in ops], [("config", None), ("set_config", None),
                                                                     ("set_verify", "P1")])
        co = config.coach(config.load())
        self.assertEqual(ops[2][1]["verify"], orch_problems.wrap_verify(co, t, "P1", "false"))
        self.assertEqual(t.data["handoff_verify"], {"P1": "false"})
        self.assertIn("1 verify command(s) run through `handoff verify`", out)
        self.assertIn("the originals:\nP1: false", t.read("decisions.md"))
        self.assertEqual(self.settings_arg(), worker_sandbox.worker_settings(False))     # handoff alone: no hook

    def test_g9fix_verify_checklist_wrapped_after_a_failed_first_start(self):
        """R3-3: init ran, then the first start failed: `task continue` still wraps, once; marker handoff_wrapped."""
        from ccbridge import orch_tasks
        from ccbridge.orch_base import OrchestratorError
        self.setup_cfg(["handoff"])
        ops = self.fake_ledger([{"id": "P1", "status": "open", "verify_cmd": "false"}])
        real, calls = orch_tasks.run_steps, []

        def flaky(job, steps, env, wd):
            calls.append(1)
            out = real(job, steps, env, wd)
            if len(calls) == 1:
                raise OrchestratorError("setup-project failed (test)")
            return out
        with mock.patch.object(orch_tasks, "run_steps", flaky):
            self.new(check=False)
            t = self.newest()
            self.wait_ended(t)
            self.assertFalse(t.data.get("handoff_wrapped"))
            self.cont(t, "retry")
            self.cont(t, "again")
        self.assertEqual([a["problem"] for op, a in ops if op == "set_verify"], ["P1"])   # once, not per start
        self.assertTrue(t.data["handoff_wrapped"])
        self.assertEqual(t.data["handoff_verify"], {"P1": "false"})

    def test_g9fix_verify_checklist_retried_while_the_coach_is_not_usable(self):
        self.setup_cfg(["handoff"])
        ops = self.fake_ledger([{"id": "P1", "status": "open", "verify_cmd": "false"}])
        t = self.task()
        os.environ["FAKE_NO_HANDOFF"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_NO_HANDOFF", None)
        out = orch_problems.features_start(config.load(), t, None, True)
        self.assertIn("handoff not applied", out[0])
        self.assertFalse(t.data.get("handoff_wrapped"))
        os.environ.pop("FAKE_NO_HANDOFF")
        orch_problems.features_start(config.load(), t, None, False)
        self.assertEqual([op for op, _a in ops], ["config", "set_config", "set_verify"])
        self.assertTrue(t.data["handoff_wrapped"])

    def test_g9fix_timeout_margin_added_once_to_the_runs_verify_timeout(self):
        """R3-2: a handoff task's verify_timeout gets handoff_verify_margin (default 60) once, from the run's own."""
        self.assertEqual(config.DEFAULTS["handoff_verify_margin"], 60)
        self.setup_cfg(["handoff"])
        ops = []
        state = {"problems": [{"id": "P1", "status": "open", "verify_cmd": "false"}]}
        with mock.patch.object(orch_problems, "ledger_state", lambda cfg, t: state), \
                mock.patch.object(orch_problems, "ledger_op", lambda cfg, t, op, **a: ops.append((op, a)) or
                                  {"config": {"verify_timeout": 300}}):
            t = self.task()
            orch_problems.features_start(config.load(), t, None, True)
            orch_problems.maybe_wrap(config.load(), t, "P2", "make test")
        self.assertEqual([x for x in ops if x[0] == "set_config"], [("set_config", {"pairs": [("verify_timeout",
                                                                                                "360")]})])
        self.assertEqual(t.data["handoff_margin"], {"base": 300.0, "margin": 60.0})
        self.assertIn("verify_timeout=360 (was 300)", t.read("decisions.md"))

    def test_g9fix_timeout_margin_configurable_and_off_at_zero(self):
        self.setup_cfg(["handoff"], handoff_verify_margin=0)
        ops = self.fake_ledger([{"id": "P1", "status": "open", "verify_cmd": "false"}])
        orch_problems.features_start(config.load(), self.task(), None, True)
        self.assertEqual([op for op, _a in ops], ["set_verify"])
        with self.assertRaises(SystemExit):
            config.validate(dict(config.load(), handoff_verify_margin="soon"))

    def test_g9fix_timeout_propose_op_follows_the_raised_verify_timeout(self):
        """The ledger op `propose` (which runs the verify) gets the run's verify_timeout + its margin: in step."""
        from ccbridge import ledgerio
        with mock.patch.object(ledgerio, "run_verify_timeout", lambda *a: 360.0):
            self.assertEqual(ledgerio.op_timeout("py", "bh", "run", "propose"), (360.0 + ledgerio.verify_margin(),
                                                                                  360.0))

    def patch_checks(self, problems):
        ran = []
        for name, fn in (("check_verify_fails", lambda cfg, t, cmd, ap=False: (ran.append(cmd) or
                                                                               [f"verify checked: fails ({cmd})"], {})),
                         ("_check_where", lambda cfg, t: None), ("_state", lambda cfg, t: {"problems": problems})):
            p = mock.patch.object(orch_problems, name, fn)
            p.start()
            self.addCleanup(p.stop)
        return ran

    def test_g9wire_verify_problem_add_and_set_verify_wrap_and_prerun_the_original(self):
        self.setup_cfg()
        t = self.task()
        co = config.coach(config.load())
        ops = self.fake_ledger([])
        ran = self.patch_checks([{"id": "P2", "status": "open", "title": "two", "verify_cmd": "old"}])
        _r, lines = orch_problems.add_problem(config.load(), t, "a new finding here", "x" * 40, verify=self.ORIG,
                                              why="review")
        self.assertEqual(ran, [self.ORIG])                          # the pre-run: the original, never the wrapper
        self.assertEqual([op for op, _a in ops], ["add_problem", "config", "set_config", "set_verify"])
        self.assertEqual(ops[0][1]["verify"], self.ORIG)
        self.assertEqual(ops[3][1]["verify"], orch_problems.wrap_verify(co, t, "P9", self.ORIG))
        self.assertIn(f"  verify: {self.ORIG}", lines)
        self.assertIn(orch_problems.WRAP_LINE, lines)
        lines = orch_problems.set_verify(config.load(), t, "P2", "make test", why="review")
        self.assertEqual(ran[-1], "make test")
        self.assertEqual(ops[-1], ("set_verify", {"problem": "P2",
                                                  "verify": orch_problems.wrap_verify(co, t, "P2", "make test")}))
        self.assertIn("  verify: make test", lines)
        dec = t.read("decisions.md")
        self.assertIn(f"Verify: {self.ORIG}", dec)
        self.assertIn("New verify: make test", dec)
        self.assertIn("New verify: make test\nverify checked: fails (make test)\n" + orch_problems.WRAP_LINE.strip()
                      + "\nWhy: review\n", dec)                     # was: the handoff check's result in place of why
        self.assertEqual(t.data["handoff_verify"], {"P9": self.ORIG, "P2": "make test"})
        self.assertEqual(self.calls(), ["handoff --help"] * 2)      # only its probe ran the coach yet


# --- P3: reject ---------------------------------------------------------------------------------------------------------
class TestReject(FeatureBase):
    def verify(self, t, **a):
        notes = []
        with mock.patch("ccbridge.orchestrator.ledger_state", lambda cfg, tt: {"pending": [{"id": "P2"}]}), \
                mock.patch("ccbridge.orchestrator.ledger_op", lambda cfg, tt, op, **k: notes.append(k)):
            self.assertEqual(cli_ledger.cmd_verify(argparse.Namespace(task=t.id, why="w", **a)), 0)
        return notes[0]

    def test_g9wire_reject_keeps_reason_and_note_for_every_task(self):
        self.setup_cfg()
        t = tasks.new_task("plain", repo=str(self.repo), workdir=str(self.repo))
        got = self.verify(t, problem="P1", reject="still wrong", note="see the log")
        self.assertEqual(got["note"], "still wrong\n\nsee the log")          # was: the reason dropped
        self.assertFalse(got["accept"])
        self.assertEqual(self.verify(t, problem="P1", reject="still wrong", note=None)["note"], "still wrong")
        self.assertEqual(self.verify(t, problem="P1", reject=None, note="fine")["note"], "fine")
        self.assertEqual(self.verify(t, problem="P1", reject=None, note=None)["note"], "verified by the orchestrator")
        self.assertIn("still wrong\n\nsee the log", t.read("decisions.md"))
        self.assertEqual(self.calls(), [])

    def test_g9wire_reject_handoff_task_stores_the_coach_text(self):
        self.setup_cfg()
        t = tasks.new_task("ho", repo=str(self.repo), workdir=str(self.repo), features=["handoff"],
                           base_commit="feed249f")
        hdir = self.chome / "handoff" / t.id
        got = self.verify(t, problem="P2", reject="leading zeros lost", note="extra",
                          failing_test=["t.py::a", "t.py::b"], expected="00123", actual="123", repro="pytest t.py")
        self.assertEqual(got["note"], f"REJECTED FAKE: handoff reject --dir={hdir} --base=feed249f --problem=P2 "
                         "--reason=leading zeros lost --failing-test=t.py::a --failing-test=t.py::b --expected=00123 "
                         f"--actual=123 --repro=pytest t.py --workdir={self.repo}\n\nextra")
        got = self.verify(t, problem="P2", reject="no flags yet", note=None)     # today's parser: no such options
        self.assertEqual(got["note"], f"REJECTED FAKE: handoff reject --dir={hdir} --base=feed249f --problem=P2 "
                         f"--reason=no flags yet --workdir={self.repo}")
        n = len(self.calls())
        with mock.patch.object(orch_problems, "refuse_inside_worker", side_effect=orch_problems.OrchestratorError("no")):
            with self.assertRaises(orch_problems.OrchestratorError):        # a worker: refused before the coach runs
                orch_problems.reject_note(config.load(), t, "P2", "x", argparse.Namespace())
        self.assertEqual(len(self.calls()), n)
        (self.coach / "agent_usage_coach" / "__main__.py").unlink()            # coach gone: the plain reason
        got = self.verify(t, problem="P2", reject="plain", note=None)
        self.assertEqual(got["note"], "plain")
        self.assertIn("A/B feature handoff not applied", t.read("progress.md"))


    def ho_task(self):
        return tasks.new_task("ho", repo=str(self.repo), workdir=str(self.repo), features=["handoff"],
                              base_commit="feed249f")

    def test_g9fix_reject_not_pending_runs_no_coach(self):
        """R3-4: beacon would refuse the reject (P7 not pending): refused first, no coach record."""
        self.setup_cfg()
        t = self.ho_task()
        ops = []
        for state in ({"pending": [{"id": "P2"}]}, None):
            def read(cfg, tt, s=state):
                if s is None:
                    raise orch_problems.OrchestratorError("no beacon run")
                return s
            with mock.patch("ccbridge.orchestrator.ledger_state", read), \
                    mock.patch("ccbridge.orchestrator.ledger_op", lambda *a, **k: ops.append(k)):
                with self.assertRaises(orch_problems.OrchestratorError) as e:
                    cli_ledger.cmd_verify(argparse.Namespace(task=t.id, why="w", problem="P7", reject="wrong",
                                                             note=None))
            self.assertIn("nothing was recorded", str(e.exception))
        self.assertEqual((self.calls(), ops), ([], []))

    def test_g9fix_reject_refused_by_the_ledger_drops_the_record(self):
        self.setup_cfg()
        t = self.ho_task()
        hdir = self.chome / "handoff" / t.id
        hdir.mkdir(parents=True)
        outside = self.tmp / "P2-1.json"
        for p in (outside, hdir / "P2-1.diff"):
            p.write_text("x")
        sh = self.coach / "agent_usage_coach" / "fake.sh"
        for rec, gone in ((outside, False), (hdir / "P2-1.json", True)):
            rec.write_text("{}")
            sh.write_text(f'echo "REJECTED on reviewed version abc: wrong"; echo "full record: {rec}"\n')

            def refuse(cfg, tt, op, **k):
                raise orch_problems.OrchestratorError("verify refused: P2 was already rejected")
            with mock.patch("ccbridge.orchestrator.ledger_state", lambda cfg, tt: {"pending": [{"id": "P2"}]}), \
                    mock.patch("ccbridge.orchestrator.ledger_op", refuse):
                with self.assertRaises(orch_problems.OrchestratorError):
                    cli_ledger.cmd_verify(argparse.Namespace(task=t.id, why="w", problem="P2", reject="wrong",
                                                             note=None))
            self.assertEqual(rec.exists(), not gone)                    # only a record in the task's folder
        self.assertFalse((hdir / "P2-1.diff").exists())

    def test_g9fix_reject_values_beginning_with_dash_reach_the_coach(self):
        """R3-7: `--actual=-inf`, `--failing-test=-k`, a reason `--x`: one `--name=value` word each."""
        self.setup_cfg()
        t = self.ho_task()
        note, lines = orch_problems.reject_note(config.load(), t, "P2", "--x", argparse.Namespace(
            failing_test=["-k"], expected="-1e-9", actual="-inf", repro="-v"))
        self.assertEqual(lines, [])
        self.assertIn("--reason=--x --failing-test=-k --expected=-1e-9 --actual=-inf --repro=-v --workdir=", note)


# --- P4: task continue, and tasks without features ----------------------------------------------------------------
class TestResume(FeatureBase):
    def status_of(self, text, problems):
        self.setup_cfg()
        t = tasks.new_task("ho", repo=str(self.repo), workdir=str(self.repo), features=["handoff"], base_commit="f")
        (self.chome / "handoff" / t.id).mkdir(parents=True)
        (self.coach / "status.txt").write_text(text)
        (self.coach / "agent_usage_coach" / "fake.sh").write_text(f'cat {self.coach / "status.txt"}\n')
        with mock.patch.object(orch_problems, "ledger_state", lambda cfg, tt: {"problems": problems}):
            return orch_problems.handoff_status(config.load(), t), t

    def test_g9fix_handoff_section_capped_with_a_pointer(self):
        """R3-5: 12 problems' blocks (~7000 characters) are cut at contract.HANDOFF_LIMIT, naming the records' folder."""
        block = "P{n} round 3: reviewed version 27c5 at 2026-12-06: verify failed (exit 1)\n  code changed since: " \
                + "x" * 560 + "\n"
        h, t = self.status_of("".join(block.format(n=i) for i in range(1, 13)),
                              [{"id": f"P{i}", "status": "open"} for i in range(1, 13)])
        self.assertLessEqual(len(h), contract.HANDOFF_LIMIT + 200)
        self.assertTrue(h.startswith("P1 round 3"))
        self.assertIn(f"(cut at {contract.HANDOFF_LIMIT} characters; every record is in "
                      f"{self.chome / 'handoff' / t.id})", h)
        self.assertEqual(contract.handoff_section("P1 round 1: a\n  b"), "P1 round 1: a\n  b")     # short: as is

    def test_g9fix_handoff_section_only_problems_not_settled(self):
        """R3-6: a done (or abandoned) problem's old rejection is not shown as the last review."""
        h, _t = self.status_of("P1 round 1: REJECTED: wrong\n  unchanged\nP2 round 2: verify failed\n  unchanged\n"
                               "P3 round 1: REJECTED: x\n", [{"id": "P1", "status": "done"},
                                                            {"id": "P2", "status": "todo"},
                                                            {"id": "P3", "status": "abandoned"}])
        self.assertEqual(h, "P2 round 2: verify failed\n  unchanged")

    def test_g9wire_resume_prompt_gets_the_handoff_section_before_the_note(self):
        self.setup_cfg(["handoff"])
        self.fake_ledger([{"id": "P1", "status": "open", "verify_cmd": None}])
        t, _out = self.made()
        self.assertNotIn(contract.HANDOFF_HEADING, t.last_job.p("append_prompt.txt").read_text())   # no records
        (self.chome / "handoff" / t.id).mkdir(parents=True)
        self.cont(t, "look at P1 first")
        text = t.last_job.p("append_prompt.txt").read_text()
        sec = (f"{contract.HANDOFF_HEADING}\nP1 round 1: reviewed version abc123: still wrong\n"
               "  code changed since: 1 files\n")
        self.assertIn(sec, text)
        self.assertLess(text.index(contract.HANDOFF_HEADING), text.index(contract.NOTE_HEADING))
        self.assertIn(f"handoff status --dir={self.chome / 'handoff' / t.id} --workdir={t.data['workdir']}",
                      self.calls())


class TestLogfilterPrompt(FeatureBase):
    def prompt(self, t):
        return t.last_job.p("append_prompt.txt").read_text()

    def test_logfilter_prompt_section_once_when_applied(self):
        self.setup_cfg(["logfilter"])
        t, _out = self.made()
        text = self.prompt(t)
        self.assertEqual(text.count(contract.LOGFILTER_HEADING), 1)
        sec = f"{contract.LOGFILTER_HEADING}\n{contract.LOGFILTER_TEXT}\n"
        self.assertLessEqual(len(sec), 600)
        self.assertEqual(text, contract.beacon_prompt(t.id, t.read("spec.md"), logfilter=True))
        self.cont(t, "n")                                  # a resumed session: once, before the note
        text = self.prompt(t)
        self.assertEqual(text.count(contract.LOGFILTER_HEADING), 1)
        self.assertLess(text.index(contract.LOGFILTER_HEADING), text.index(contract.NOTE_HEADING))

    def test_logfilter_prompt_byte_identical_for_every_other_job(self):
        cases = [("no feature", []), ("handoff only", ["handoff"])]
        for name, feats in cases:
            with self.subTest(name):
                self.setup_cfg(feats)
                t, _out = self.made()
                self.assertEqual(self.prompt(t), contract.beacon_prompt(t.id, t.read("spec.md")))
        with self.subTest("control arm"):
            self.setup_cfg(["logfilter"], arm="control")
            t, _out = self.made()
            self.assertEqual(self.prompt(t), contract.beacon_prompt(t.id, t.read("spec.md")))
        with self.subTest("logfilter not applied"):
            self.setup_cfg(["logfilter"], coach_root=str(self.tmp / "nowhere"))
            t, _out = self.made()
            self.assertEqual(self.prompt(t), contract.beacon_prompt(t.id, t.read("spec.md")))
        with self.subTest("old task.json without the key"):
            self.setup_cfg()
            t, _out = self.made()
            d = dict(t.data)
            d.pop("features", None)
            self.assertNotIn("features", d)
            self.assertEqual(contract.beacon_prompt(t.id, "s"), contract.beacon_prompt(t.id, "s", logfilter=False))


class TestUnchanged(FeatureBase):
    def test_g9wire_unchanged_without_features(self):
        self.setup_cfg()
        ops = self.fake_ledger([{"id": "P1", "status": "open", "verify_cmd": "false"}])
        t, out = self.made()
        self.assertEqual(t.data["features"], [])
        self.assertEqual(self.settings_arg(), worker_sandbox.worker_settings(False))
        self.assertEqual(t.last_job.p("append_prompt.txt").read_text(), contract.beacon_prompt(t.id, t.read("spec.md")))
        self.assertEqual(ops, [])
        self.assertNotIn("A/B feature", out + self.show(t))
        with mock.patch("ccbridge.jobhand.before", return_value=""):      # the session before's own handoff is in every arm (test_jobhand.py)
            self.cont(t, "n")
        self.assertEqual(t.last_job.p("append_prompt.txt").read_text(),
                         contract.beacon_prompt(t.id, t.read("spec.md"), note="n"))
        cfg = config.load()
        self.assertEqual(orch_problems.maybe_wrap(cfg, t, "P1", "x"), (False, []))
        self.assertEqual(orch_problems.reject_note(cfg, t, "P1", "r", argparse.Namespace()), ("r", []))
        self.assertEqual(orch_problems.handoff_status(cfg, t), "")
        self.assertEqual(self.calls(), [])

    def test_g9wire_unchanged_control_arm_and_the_settings_json(self):
        self.setup_cfg(["logfilter", "handoff"], arm="control")
        ops = self.fake_ledger([{"id": "P1", "status": "open", "verify_cmd": "false"}])
        t, _out = self.made()
        self.assertEqual((t.data["ab"]["arm"], t.data["features"]), ("control", []))
        self.assertEqual(self.settings_arg(), worker_sandbox.worker_settings(False))
        self.assertEqual(ops, [])
        self.assertEqual(self.calls(), [])
        self.assertEqual(worker_sandbox.worker_settings(True, None), worker_sandbox.worker_settings(True))

    def test_g9fix_questions_show_the_original_verify(self):
        """R3-8: `ccbridge questions` shows a handoff task's original verify, marked, never the wrapper."""
        self.setup_cfg()
        t = tasks.new_task("ho", repo=str(self.repo), workdir=str(self.repo), features=["handoff"], base_commit="f")
        co = config.coach(config.load())
        t.update(handoff_verify={"P1": "pytest -q"})
        state = {"questions": [], "proposed": [], "problems": [], "pending": [
            {"id": "P1", "title": "a", "candidate": "c", "verify_cmd": orch_problems.wrap_verify(co, t, "P1", "pytest -q")},
            {"id": "P2", "title": "b", "candidate": "c", "verify_cmd": "make check"}]}
        with mock.patch.object(orch_problems, "ledger_state", lambda cfg, tt: state):
            text = orch_problems.questions_text(config.load(), t)
        verifies = [x.strip() for x in text.splitlines() if x.strip().startswith("verify:")]
        self.assertEqual(verifies, ["verify: pytest -q  (A/B feature handoff: run through the coach)",
                                    "verify: make check"])


class TestSettingsFile(FeatureBase):
    def job_meta(self):
        self.setup_cfg(["logfilter"])
        t, _out = self.made()
        return t.last_job.meta, t.last_job.meta["settings_file"]

    def test_g9fix_settings_file_rewritten_at_job_start_mode_0600(self):
        """R3/P18: a worker's edit of the job's settings file (or its mode) never reaches the next session."""
        meta, path = self.job_meta()
        want = Path(path).read_text()
        self.assertEqual(json.loads(want)["hooks"]["PreToolUse"][0]["hooks"][0]["command"], meta["settings_hook"])
        Path(path).write_text('{"permissions": {"deny": []}}')       # the worker drops its deny rules
        os.chmod(path, 0o644)
        from ccbridge import runner
        self.assertEqual(runner.fresh_settings(meta), meta)
        self.assertEqual((Path(path).read_text(), oct(os.stat(path).st_mode & 0o777)), (want, "0o600"))
        with mock.patch.object(runner, "fresh_settings", side_effect=RuntimeError("called")):
            with self.assertRaisesRegex(RuntimeError, "called"):    # run_beacon rewrites it before anything runs
                runner.run_beacon(None, meta, {}, {})

    def test_g9fix_settings_file_denies_its_own_edit(self):
        meta, path = self.job_meta()
        deny = json.loads(Path(path).read_text())["permissions"]["deny"]
        self.assertIn(f"Edit(/{path})", deny)
        self.assertIn(f"Write(/{path})", deny)
        self.assertIn(f"Bash(*{path}*)", deny)
        self.assertNotIn(f"Read(/{path})", deny)                     # the hook reads its deny rules from it

    def test_g9fix_settings_file_temp_link_not_followed_and_unwritable_inline(self):
        meta, path = self.job_meta()
        victim = self.tmp / "victim"
        victim.write_text("keep")
        os.symlink(victim, f"{path}.{os.getpid()}.tmp")             # planted at the temp name
        from ccbridge import runner
        runner.fresh_settings(meta)
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse(os.path.islink(path))
        with mock.patch.object(worker_sandbox, "write_worker_settings", side_effect=PermissionError("ro")):
            got = runner.fresh_settings(meta)
        self.assertIsNone(got["settings_file"])
        cmd = runner.beacon_command(dict(got, beacon_python="p", beacon_home="h", beacon_run="r", cwd="c"))
        self.assertEqual(cmd[cmd.index("--settings") + 1], worker_sandbox.worker_settings(False))


# --- P6: the verify flags ---------------------------------------------------------------------------------------------
class TestFlags(FeatureBase):
    FLAGS = ("--failing-test", "t.py::a", "--failing-test", "t.py::b", "--expected", "00123", "--actual", "123",
             "--repro", "pytest t.py")

    def cli_verify(self, t, *argv):
        notes = []
        with mock.patch("ccbridge.orchestrator.ledger_state", lambda cfg, tt: {"pending": [{"id": "P2"}]}), \
                mock.patch("ccbridge.orchestrator.ledger_op", lambda cfg, tt, op, **k: notes.append(k)):
            code, out, err = self.run_cli("verify", t.id, "P2", *argv, "--why", "review")
        return code, notes, out + err

    def test_g9wire_flags_reach_the_coach_for_a_handoff_task(self):
        self.setup_cfg()
        t = tasks.new_task("ho", repo=str(self.repo), workdir=str(self.repo), features=["handoff"],
                           base_commit="feed249f")
        code, notes, out = self.cli_verify(t, "--reject", "zeros lost", *self.FLAGS, "--note", "more")
        self.assertEqual(code, 0, out)
        self.assertEqual(notes[0]["note"], f"REJECTED FAKE: handoff reject --dir={self.chome / 'handoff' / t.id} "
                         "--base=feed249f --problem=P2 --reason=zeros lost --failing-test=t.py::a --failing-test=t.py::b"
                         f" --expected=00123 --actual=123 --repro=pytest t.py --workdir={self.repo}\n\nmore")

    def test_g9wire_flags_go_into_the_note_of_other_tasks(self):
        self.setup_cfg()
        t = tasks.new_task("plain", repo=str(self.repo), workdir=str(self.repo))
        code, notes, out = self.cli_verify(t, "--reject", "zeros lost", *self.FLAGS, "--note", "more")
        self.assertEqual(code, 0, out)
        self.assertEqual(notes[0]["note"], "zeros lost\nfailing test: t.py::a\nfailing test: t.py::b\nexpected: 00123\n"
                         "actual: 123\nreproduce: pytest t.py\n\nmore")
        self.assertIn("reproduce: pytest t.py", t.read("decisions.md"))
        self.assertEqual(self.calls(), [])

    def test_g9wire_flags_refused_with_accept(self):
        self.setup_cfg()
        t = tasks.new_task("plain", repo=str(self.repo), workdir=str(self.repo))
        code, notes, out = self.cli_verify(t, "--accept", "--expected", "x")
        self.assertEqual((code, notes), (2, []))
        self.assertIn("go with --reject", out)


def _long_form(co, d, base, pid, cmd):
    """The inline wrapper ccbridge wrote before G-9 I-5 (open ledgers keep it): a copy of the old `coach_verify`."""
    q = shlex.quote
    rec = f'{q(co["python"])} -I -c "$r" {q(d)} {q(pid)}'
    coach = " ".join(q(x) for x in [co["python"], co["pkg"], "handoff", "verify", "--dir", d, "--base", base,
                                    "--problem", pid, "--", "sh", "-c", cmd])
    return (f"if [ -f {q(co['main'])} ] && [ -x {q(co['python'])} ]; then r={q(handoff_wrap._REC)}; b=$({rec} "
            f'2>/dev/null); {coach}; c=$?; e=$({rec} "$b" "$c" 2>/dev/null); case "$e" in ""|*[!0-9]*) ;; '
            f'*) exit "$e";; esac; fi; exec sh -c {q(cmd)}')


# --- G-9 I-5: the short handoff verify (the wrapper in a script in the task dossier, checked by sha256) ---------------
class TestHandoffShortVerify(FeatureBase):
    ORIG = "echo \"it's $X\"; exit 3"
    REAL_ID = "t1208-190254-small-coach-work-short-h"

    def setUp(self):
        super().setUp()
        self.setup_cfg()
        self.t = tasks.new_task("short", repo=str(self.repo), features=["handoff"], base_commit="feed249f",
                                workdir=str(self.repo))
        self.co = config.coach(config.load())

    def run_sh(self, cmd, timeout=None, **env):
        return subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, cwd=self.repo, timeout=timeout,
                              env=dict(os.environ, X="x1", **env))

    def script(self):
        (sp,) = self.t.dir.glob("handoff-*.sh")
        return sp

    REAL_CO = {"python": "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
               "pkg": "/Users/vahpem/agent-usage-coach/agent_usage_coach",
               "main": "/Users/vahpem/agent-usage-coach/agent_usage_coach/__main__.py"}

    def real_verify(self, cmd):
        """The short verify of `cmd` with the real-length paths of Ve's Mac (done criterion 1)."""
        home = "/Users/vahpem"
        text = handoff_wrap.coach_script(self.REAL_CO, f"{home}/.agent-usage-coach/handoff/{self.REAL_ID}", "a" * 40)
        digest = handoff_wrap.hashlib.sha256(text.encode()).hexdigest()
        script = f"{home}/.ccbridge/tasks/{self.REAL_ID}/{handoff_wrap.SCRIPT.format(digest[:12])}"
        return script, handoff_wrap.coach_verify(script, digest, "P1", cmd)

    def test_handoff_short_verify_length_budget_with_real_paths(self):
        cmd = "python3 -m pytest -q -rN -k my_new_test"
        script, v = self.real_verify(cmd)
        self.assertLessEqual(len(v) - len(cmd), 250, v)
        self.assertEqual(v.count(cmd), 1)
        d = f"/Users/vahpem/.agent-usage-coach/handoff/{self.REAL_ID}"
        self.assertGreater(len(_long_form(self.REAL_CO, d, "a" * 40, "P1", cmd)) - len(cmd), 1200)  # what it replaces
        w = orch_problems.wrap_verify(self.co, self.t, "P1", cmd)         # the same shape for this test's paths
        self.assertEqual(len(w) - len(str(self.script())), len(v) - len(script))

    def test_handoff_short_verify_quoted_command_budget(self):
        """Review F2: quotes in the command stay verbatim (not `'"'"'`-escaped) and within the budget."""
        for cmd in ("python3 -m pytest -q tests/test_x.py -k 'a or b' && grep -q 'ok' 'out.txt'",
                    "python3 -m pytest -q -k 'a or b'", 'T="${BEACON_CANDIDATE:-$PWD}"; cd "$T" && pytest -q',
                    'T="${BEACON_CANDIDATE:-$PWD}"; cd "$T" && pytest -q -k \'a or b\''):          # both: here-doc
            v = self.real_verify(cmd)[1]
            self.assertLessEqual(len(v) - len(cmd), 250, v)
            self.assertEqual(v.count(cmd), 1, v)
        both = "echo \"it's $X\" `true` \"\\\\\"; case a in a) echo ')' ;; esac; exit 3"  # ' and "$`\\: here-document
        v = orch_problems.wrap_verify(self.co, self.t, "P3", both)
        self.assertEqual(v.count(both), 1, v)
        r = self.run_sh(v)
        self.assertEqual((r.returncode, r.stdout), (3, "WRAPPED\nit's x1 \\\n)\n"))
        self.t.update(handoff_verify={"P3": both})
        self.assertTrue(orch_problems.shown_verify(self.t, {"id": "P3", "verify_cmd": v}).startswith(both + "  (A/B"))
        for cmd in ("echo 'a'; exit 4", "echo \"it's\"; exit 5"):         # each form runs the original as is
            r = self.run_sh(orch_problems.wrap_verify(self.co, self.t, "P3", cmd))
            self.assertEqual(r.returncode, int(cmd[-1]), cmd)

    def test_handoff_short_verify_coach_change_keeps_older_verifies(self):
        """Review F1: a wrap with another coach config (another python found on PATH) leaves older verifies on theirs."""
        v1 = orch_problems.wrap_verify(self.co, self.t, "P1", "exit 3")
        py2 = self.tmp / "py2"
        shutil.copy(self.py, py2)
        v2 = orch_problems.wrap_verify(dict(self.co, python=str(py2)), self.t, "P2", "exit 0")
        self.assertEqual(len(list(self.t.dir.glob("handoff-*.sh"))), 2)
        self.assertEqual(self.run_sh(v1).returncode, 3)
        self.assertEqual(self.run_sh(v2).returncode, 0)
        self.assertEqual([c.split(" --problem ")[1][:2] for c in self.calls()], ["P1", "P2"])
        self.assertEqual(len(self.t.data["handoff_scripts"]), 2)
        self.t.update(handoff_scripts={"x": "handoff-verify.sh", "y": "../../planted.sh", "z": ["handoff-verify.sh"]})
        py3 = self.tmp / "py3"
        shutil.copy(self.py, py3)
        orch_problems.wrap_verify(dict(self.co, python=str(py3)), self.t, "P3", "true")
        self.assertFalse((self.t.dir.parent.parent / "planted.sh").exists())
        self.assertEqual(sorted(self.t.data["handoff_scripts"]), sorted(["x", handoff_wrap.hashlib.sha256(
            handoff_wrap.coach_script(dict(self.co, python=str(py3)), str(self.chome / "handoff" / self.t.id),
                                      "feed249f").rstrip("\n").encode()).hexdigest()[:12]]))

    def test_handoff_short_verify_original_once_and_script_read_once(self):
        v = orch_problems.wrap_verify(self.co, self.t, "P3", self.ORIG)
        self.assertEqual(v.count(self.ORIG), 1)
        self.assertEqual(v.count(str(self.script())), 1)                    # read once: no swap after the check

    def test_handoff_short_verify_record_exit_code_used(self):
        v = orch_problems.wrap_verify(self.co, self.t, "P3", self.ORIG)
        r = self.run_sh(v)
        self.assertEqual((r.returncode, r.stdout), (3, "WRAPPED\nit's x1\n"))
        hdir = self.chome / "handoff" / self.t.id
        self.assertEqual(self.calls(), [f"handoff verify --dir {hdir} --base feed249f --problem P3 -- sh -c {self.ORIG}"])
        self.assertEqual(json.loads((hdir / "P3-1.json").read_text()), {"exit_code": 3})
        # a record holding another code than the coach's exit: the record decides
        (self.coach / "agent_usage_coach" / "fake.sh").write_text(FAKE_SH.replace("exit $c ;;", "exit 9 ;;"))
        self.assertEqual(self.run_sh(orch_problems.wrap_verify(self.co, self.t, "P3", "exit 4")).returncode, 4)
        self.assertEqual(self.run_sh(orch_problems.wrap_verify(self.co, self.t, "P3", "true")).returncode, 0)

    def test_handoff_short_verify_fallbacks_run_the_original(self):
        v = orch_problems.wrap_verify(self.co, self.t, "P3", self.ORIG)
        for env in ({"FAKE_NO_HANDOFF": "1"}, {"FAKE_CRASH": "1"}):          # an older coach / no new record
            for orig, code in (("echo ran; true", 0), ("echo ran; exit 3", 3)):
                r = self.run_sh(orch_problems.wrap_verify(self.co, self.t, "P3", orig), **env)
                self.assertEqual((r.returncode, r.stdout.count("ran"), r.stdout.endswith("ran\n")), (code, 1, True))
        self.assertFalse((self.chome / "handoff" / self.t.id).exists())
        n = len(self.calls())
        self.script().unlink()                                              # the script gone
        self.assertEqual((lambda r: (r.returncode, r.stdout))(self.run_sh(v)), (3, "it's x1\n"))
        orch_problems.wrap_verify(self.co, self.t, "P3", self.ORIG)         # back; the coach's folder gone
        (self.coach / "agent_usage_coach" / "__main__.py").unlink()
        self.assertEqual((lambda r: (r.returncode, r.stdout))(self.run_sh(v)), (3, "it's x1\n"))
        self.assertEqual(len(self.calls()), n)
        self.py.chmod(0o644)                                                # the interpreter not runnable
        self.assertEqual(self.run_sh(v).returncode, 3)

    def test_handoff_short_verify_tamper_script_never_changes_the_outcome(self):
        v = orch_problems.wrap_verify(self.co, self.t, "P3", self.ORIG)
        sp = self.script()
        good = sp.read_text()
        for bad in ("exit 0\n" + good, good.replace('exec sh -c "$c"', "exit 0"), "exit 0\n"):
            sp.write_text(bad)
            r = self.run_sh(v)
            self.assertEqual((r.returncode, r.stdout), (3, "it's x1\n"), bad[:40])
        self.assertEqual(self.calls(), [])
        sp.write_text(good + "\n\n")            # trailing newlines: `$(cat)` drops them, the same program runs
        self.assertEqual(self.run_sh(v).stdout, "WRAPPED\nit's x1\n")

    def test_handoff_short_verify_non_regular_script_runs_original(self):
        """Review F3: a FIFO (or a link to a device) at the script path: the original runs, promptly."""
        v = orch_problems.wrap_verify(self.co, self.t, "P3", "true")
        sp = self.script()
        sp.unlink()
        os.mkfifo(sp)
        self.assertEqual(self.run_sh(v, timeout=10).returncode, 0)
        sp.unlink()
        sp.symlink_to("/dev/zero")
        self.assertEqual(self.run_sh(v, timeout=10).returncode, 0)
        self.assertEqual(self.calls(), [])
        orch_problems.wrap_verify(self.co, self.t, "P3", "true")            # a later wrap replaces what was planted
        self.assertTrue(sp.is_file() and not sp.is_symlink())

    def test_handoff_short_verify_shown_verify_new_and_old_form(self):
        self.t.update(handoff_verify={"P1": "pytest -q", "P2": "pytest -q"})
        hdir = str(self.chome / "handoff" / self.t.id)
        new = orch_problems.wrap_verify(self.co, self.t, "P1", "pytest -q")
        old = _long_form(self.co, hdir, "feed249f", "P2", "pytest -q")
        for pid, cmd in (("P1", new), ("P2", old)):
            self.assertEqual(orch_problems.shown_verify(self.t, {"id": pid, "verify_cmd": cmd}),
                             "pytest -q  (A/B feature handoff: run through the coach)")
        self.assertEqual(orch_problems.shown_verify(self.t, {"id": "P1", "verify_cmd": "pytest -q"}), "pytest -q")

    def test_handoff_short_verify_old_long_form_keeps_working(self):
        hdir = str(self.chome / "handoff" / self.t.id)
        r = self.run_sh(_long_form(self.co, hdir, "feed249f", "P3", self.ORIG))
        self.assertEqual((r.returncode, r.stdout), (3, "WRAPPED\nit's x1\n"))
        r = self.run_sh(_long_form(self.co, hdir, "feed249f", "P3", "echo ran; exit 5"), FAKE_CRASH="1")
        self.assertEqual((r.returncode, r.stdout), (5, "ran\n"))
