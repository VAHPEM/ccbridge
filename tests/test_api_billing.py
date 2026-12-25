# -*- coding: utf-8 -*-
"""API billing (`ccbridge/billing.py`): with a FAKE `security` (CCBRIDGE_TEST_SECURITY; never the real Keychain, never
the real `security`, never a real claude) a worker / Eureka child whose billing is api gets the Keychain read command
as `apiKeyHelper` in its --settings (P59 T2), the key in no env; it is in no file, log, output or board document; a
missing key falls back to the subscription with
the reason recorded; untrusted / Mast / Chrome work and panes 0-6 never get it; the orchestrator's per-task choice.
`test_api_billing_env_*`: P1 (the key's path); `test_api_billing_choice_*`: P2 (choice, refusals, views)."""
import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
sys.path.insert(0, str(TESTS))
from ccbridge import (billing, cli_admin, cli_parser, cli_review, cli_tasks, config, jobs, orch_board,  # noqa: E402
                      orch_tasks, ptyhost, runner, tasks, termlaunch, termsess, webruns)
from mac_only import mac_branch  # noqa: E402
from term_helpers import TermBase, key_of, wait_until  # noqa: E402
from test_ccbridge import Base as RunBase  # noqa: E402
from test_eureka_pane import REAL_PANE_COMMAND, FakeMixin  # noqa: E402

KEY = "sk-ant-api03-FAKE-billing-test-key-7f3a9c"


def fake_security(d, present=True):
    """A stand-in for /usr/bin/security: prints KEY for `find-generic-password -s ccbridge-anthropic-api -w`, or
    fails like a missing item (exit 44)."""
    p = Path(d) / ("security-ok" if present else "security-missing")
    body = (f'[ "$1 $2 $3 $4" = "find-generic-password -s {billing.SERVICE} -w" ] || exit 2\necho "{KEY}"\n'
            if present else 'echo "security: The specified item could not be found in the keychain." >&2\nexit 44\n')
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def files_with_key(*roots):
    """Every file under `roots` whose bytes hold KEY."""
    hits = []
    for root in roots:
        for dp, _dn, fns in os.walk(root):
            for fn in fns:
                try:
                    if KEY.encode() in Path(dp, fn).read_bytes():
                        hits.append(os.path.join(dp, fn))
                except OSError:
                    pass
    return hits


# ---------------------------------------------------------------------------------------------- P1: env (jobs)
class TestApiBillingEnvRun(RunBase):
    """Real `ccbridge run` jobs: detached runner, fake claude recording its env names (FAKE_CLAUDE_ENV)."""

    def run_job(self, *extra, sec=True, env=None):
        log = self.tmp / f"env-{time.time_ns()}.jsonl"
        e = {"FAKE_CLAUDE_ENV": str(log), billing.TEST_SECURITY: fake_security(self.tmp, sec), **(env or {})}
        p = self.cc_done("run", "--cwd", str(self.project), "--prompt", "x", *extra, extra_env=e)
        names = json.loads(log.read_text().splitlines()[-1])["names"]
        return p, jobs.resolve(), names

    def settings(self):
        """The `--settings` JSON the (fake) claude of the last job got."""
        argv = json.loads(self.args_log.read_text().splitlines()[-1])
        return json.loads(argv[argv.index("--settings") + 1])

    def assert_helper(self, names, on):
        """P59 T2: never the key or the scrub in the env (the scrub forced permission mode default: no tool in a -p
        job); billing api with a key: the Keychain read command as `apiKeyHelper` in the settings it got."""
        self.assertNotIn(billing.KEY_VAR, names)
        self.assertNotIn(billing.SCRUB_VAR, names)
        settings = self.settings()
        if on:
            self.assertEqual(settings.get("apiKeyHelper"), billing.key_helper())
            self.assertIn(f"find-generic-password -s {billing.SERVICE} -w", settings["apiKeyHelper"])
            self.assertIn("deny", settings["permissions"])          # the worker settings it always had, kept
        else:
            self.assertNotIn("apiKeyHelper", settings)

    def test_api_billing_bare_job_uses_helper(self):
        with mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.tmp)}):
            p, job, names = self.run_job("--billing", "api", env={"ANTHROPIC_API_KEY": "sk-inherited"})
            self.assert_helper(names, True)
        argv = json.loads(self.args_log.read_text().splitlines()[-1])
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertEqual((job.meta["billing"], job.meta["billing_why"]), ("api", "job"))
        self.assertEqual(job.status(), "done")
        self.assertNotIn(KEY, json.dumps(argv))
        self.assertNotIn("api_key_helper", job.meta)    # the helper is built at the child's start, never stored
        _p, job2, names2 = self.run_job("--billing", "api", sec=False)          # key missing: subscription
        self.assert_helper(names2, False)
        self.assertEqual((job2.meta["billing"], job2.meta["billing_why"]), ("subscription", billing.MISSING))

    def test_api_billing_env_run_gets_the_key_only_when_api(self):
        p, job, names = self.run_job("--billing", "api")
        with mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.tmp)}):
            self.assert_helper(names, True)
        self.assertEqual((job.meta["billing"], job.meta["billing_why"]), ("api", "job"))
        self.assertEqual(job.status(), "done")
        _p, job2, names2 = self.run_job()                # default: config api_billing false
        self.assert_helper(names2, False)
        self.assertEqual((job2.meta["billing"], job2.meta["billing_why"]), ("subscription", "config"))
        _p, job3, names3 = self.run_job("--billing", "subscription", env={"ANTHROPIC_API_KEY": "sk-inherited"})
        self.assert_helper(names3, False)                # an inherited key is stripped as before

    def test_api_billing_env_key_in_no_file_log_output_or_command_line(self):
        p, job, names = self.run_job("--billing", "api")
        self.assertNotIn(billing.KEY_VAR, names)
        self.assertIn("apiKeyHelper", self.settings())
        self.assertEqual(files_with_key(self.home, self.tmp / "runs", self.project), [])
        self.assertNotIn(KEY, (self.tmp / "claude-args.jsonl").read_text())       # argv: never
        self.assertNotIn(KEY, json.dumps(job.meta))
        outs = [p.stdout + p.stderr]
        e = {billing.TEST_SECURITY: fake_security(self.tmp)}
        for args in (("status", job.id), ("result", job.id), ("board",), ("list",)):
            r = self.cc(*args, check=False, extra_env=e)
            outs.append(r.stdout + r.stderr)
        self.assertFalse([o for o in outs if KEY in o])
        self.assertEqual(files_with_key(self.home), [])

    def test_api_billing_env_missing_key_falls_back_to_the_subscription(self):
        p, job, names = self.run_job("--billing", "api", sec=False)
        self.assert_helper(names, False)
        self.assertEqual(job.status(), "done")          # never a crash
        self.assertEqual((job.meta["billing"], job.meta["billing_why"]),
                         ("subscription", "api requested, key missing: subscription"))
        self.assertEqual(billing.MISSING, "api requested, key missing: subscription")

    def test_api_billing_env_config_switch_turns_it_on(self):
        self.cc("config", "api_billing=true")
        self.assertIs(json.loads((self.home / "config.json").read_text())["api_billing"], True)
        _p, job, names = self.run_job()
        with mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.tmp)}):
            self.assert_helper(names, True)
        self.assertEqual((job.meta["billing"], job.meta["billing_why"]), ("api", "config"))
        self.cc("config", "api_billing=false")
        _p, job, names = self.run_job()
        self.assert_helper(names, False)


    def check_stopall_bare_resume_billing(self):
        """Restart all / the recover pass resume a bare job via an internal Namespace (no `billing` attribute
        before the fix: refused). The resumed job keeps the parent's own --billing api choice."""
        from ccbridge import stopall_parts
        sec = fake_security(self.tmp)
        _p, parent, _n = self.run_job("--billing", "api")
        self.assertTrue(parent.meta.get("session_id"))
        log = self.tmp / "env-resume.jsonl"
        with mock.patch.dict(os.environ, dict(self.env, FAKE_CLAUDE_ENV=str(log), **{billing.TEST_SECURITY: sec})):
            self.assertEqual(stopall_parts._resume_bare(parent)[0], "started")
            child = [x for x in jobs.all_jobs() if x.meta.get("parent") == parent.id][-1]
            self.assertTrue(wait_until(lambda: child.status() not in jobs.ACTIVE, 30))
            self.assert_helper(json.loads(log.read_text().splitlines()[-1])["names"], True)
            self.assertEqual((child.meta["billing"], child.meta["billing_why"]), ("api", "job"))
        self.assertEqual(files_with_key(self.home), [])

class TestApiBillingEnvUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": os.path.join(self.d, "h"),
                                         billing.TEST_SECURITY: fake_security(self.d)})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_api_billing_env_reader_calls_security_find_generic_password(self):
        self.assertEqual(billing.SECURITY, "/usr/bin/security")
        self.assertEqual(billing.read_key(), KEY)
        with mock.patch.object(billing.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout=KEY + "\n")
            with mock.patch.dict(os.environ, {billing.TEST_SECURITY: ""}):
                self.assertEqual(billing.read_key(), KEY)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/security", "find-generic-password", "-s",
                                                 "ccbridge-anthropic-api", "-w"])
        for bad in (mock.Mock(returncode=44, stdout=""), mock.Mock(returncode=0, stdout="  \n")):
            with mock.patch.object(billing.subprocess, "run", return_value=bad):
                self.assertIsNone(billing.read_key())
        with mock.patch.object(billing.subprocess, "run", side_effect=OSError("no security")):
            self.assertIsNone(billing.read_key())
        self.assertFalse(hasattr(billing, "child_key"))     # P59 T2: no code path puts the key into an env

    def test_api_billing_env_runner_spawn_child_never_puts_the_key_in_the_child_env(self):
        jd = Path(self.d) / "job"
        jd.mkdir()
        job = jobs.Job(jd)
        for bill in ("api", "subscription", None):
            jobs.write_json(jd / "meta.json", {"billing": bill} if bill else {})
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-inherited"}), \
                    mock.patch.object(runner, "subprocess", mock.Mock(DEVNULL=-3, PIPE=-1)) as sp, \
                    mock.patch.object(runner.jobkill, "Watch"):
                popen = sp.Popen
                popen.return_value = mock.Mock(pid=999999)
                runner.spawn_child(job, ["x"], self.d, None, {"tag": None})
                env = popen.call_args.kwargs["env"]
                self.assertNotIn(KEY, json.dumps(popen.call_args.args))
            self.assertNotIn(billing.KEY_VAR, env, bill)      # nor the inherited one
            self.assertNotIn(billing.SCRUB_VAR, env, bill)
            self.assertNotIn(KEY, (jd / "meta.json").read_text())

    def test_api_billing_env_runner_missing_key_records_the_reason(self):
        jd = Path(self.d) / "job"
        jd.mkdir()
        job = jobs.Job(jd)
        jobs.write_json(jd / "meta.json", {"billing": "api", "billing_why": "task"})
        with mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.d, False)}):
            meta = billing.helper_meta(job, job.meta)
        self.assertNotIn("api_key_helper", meta)
        self.assertEqual(job.meta["billing"], "subscription")
        self.assertEqual(job.meta["billing_why"], billing.MISSING)

    def check_env_beacon_supervisor_never_gets_the_key(self):
        """F1: a beacon-kind job's child is beacon's `watch` supervisor (lighthouse, notify_cmd): it never gets the key;
        Claude Code gets the Keychain read command as `apiKeyHelper` in its --settings (the command, never the key)."""
        out = Path(self.d) / "sup.json"
        bpy = Path(self.d) / "fake-beacon-python"
        bpy.write_text("#!/bin/sh\n/usr/bin/python3 -c 'import os,json,sys; json.dump({\"argv\": sys.argv[1:], "
                       f"\"env\": dict(os.environ)}}, open(\"{out}\", \"w\"))' \"$@\"\n")
        bpy.chmod(0o755)
        for present in (True, False):
            jd = Path(self.d) / f"job-{present}"
            jd.mkdir()
            jobs.write_json(jd / "meta.json", {"kind": "beacon", "billing": "api", "billing_why": "task",
                                               "beacon_python": str(bpy), "beacon_home": self.d,
                                               "beacon_run": str(Path(self.d) / "run"), "cwd": self.d})
            job = jobs.Job(jd)
            with mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.d, present)}):
                meta, want = billing.helper_meta(job, job.meta), billing.key_helper()
                cmd = runner.beacon_command(meta, None, config.load())
                state = {"tag": None}
                with open(Path(self.d) / "err", "w") as err:
                    try:
                        runner.spawn_child(job, cmd, self.d, err, state).communicate(timeout=30)
                    finally:                       # its ps watch thread would outlive the test (P18: extra ps)
                        if state.get("watch"):
                            state["watch"].stop()
            r = json.loads(out.read_text())
            self.assertIn("watch", r["argv"])
            self.assertNotIn("ANTHROPIC_API_KEY", r["env"])
            self.assertNotIn(KEY, json.dumps(r))
            settings = json.loads(r["argv"][r["argv"].index("--settings") + 1])
            if present:
                self.assertEqual(settings["apiKeyHelper"], want)
                self.assertIn("find-generic-password -s ccbridge-anthropic-api -w", settings["apiKeyHelper"])
                self.assertEqual(job.meta["billing"], "api")
            else:
                self.assertNotIn("apiKeyHelper", settings)
                self.assertEqual((job.meta["billing"], job.meta["billing_why"]), ("subscription", billing.MISSING))
            self.assertEqual([f for f in files_with_key(self.d) if "security-" not in f], [])   # but the fake itself

    def test_api_billing_env_pty_host_only_eureka_specs_get_it(self):
        base = ["claude", "--permission-mode", "auto", "--settings", '{"permissions":{"deny":["Edit(x)"]}}', "--x"]
        eu = {"role": "eureka", "billing": "api", "argv": base}
        argv, fields = billing.pane_argv(eu)
        self.assertEqual(fields, {"billing": "api"})
        self.assertEqual(argv[:4] + argv[5:], base[:4] + base[5:])                  # only the settings change
        self.assertEqual(json.loads(argv[4]), {"permissions": {"deny": ["Edit(x)"]}, "apiKeyHelper": billing.key_helper()})
        self.assertNotIn(KEY, json.dumps(argv))
        self.assertEqual(billing.pane_argv({"billing": "api", "argv": base}), (base, {}))   # panes 0-6: no role eureka
        self.assertEqual(billing.pane_argv(dict(eu, billing="subscription")), (base, {"billing": "subscription"}))
        with mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.d, False)}):
            self.assertEqual(billing.pane_argv(eu), (base, {"billing": "subscription", "billing_why": billing.MISSING}))
        argv, _f = billing.pane_argv(dict(eu, argv=["claude"]))                    # no inline settings: one more
        self.assertEqual(argv, ["claude", "--settings", json.dumps({"apiKeyHelper": billing.key_helper()},
                                                                   separators=(",", ":"))])
        for odd in ("/x/settings-file", "[1]"):     # a settings file: never a second --settings that could replace it
            spec = dict(eu, argv=["claude", "--settings", odd])
            self.assertEqual(billing.pane_argv(spec), (spec["argv"], {"billing": "subscription",
                                                                      "billing_why": billing.NO_INLINE}))
        # F1: `--settings=VALUE` and a dangling trailing `--settings` are settings too, never a second one beside them
        for odd in (["claude", "--settings=/x/settings-file"], ["claude", "--settings"], ["claude", "--settings="],
                    ["claude", "--settings", "{}", "--settings=/x/f"]):
            spec = dict(eu, argv=odd)
            self.assertEqual(billing.pane_argv(spec), (odd, {"billing": "subscription",
                                                             "billing_why": billing.NO_INLINE}))
        inline = ["claude", '--settings={"permissions":{"deny":["Edit(x)"]}}', "--x"]
        argv, _f = billing.pane_argv(dict(eu, argv=inline))
        self.assertEqual([argv[0], argv[2]], [inline[0], inline[2]])                    # merged in place, same form
        self.assertTrue(argv[1].startswith("--settings="))
        self.assertEqual(json.loads(argv[1][len("--settings="):]),
                         {"permissions": {"deny": ["Edit(x)"]}, "apiKeyHelper": billing.key_helper()})


# ---------------------------------------------------------------------------------------------- P1: env (Eureka)
class TestApiBillingEnvEureka(FakeMixin, TermBase):
    """The real launcher and a real PTY host running a fake claude that records its env."""
    CMD = staticmethod(REAL_PANE_COMMAND)

    def setUp(self):
        super().setUp()
        self.fake_setup()
        p = mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.tmp)})
        p.start()
        self.addCleanup(p.stop)

    def start(self, pane):
        key = key_of(self.repo)
        termsess.start(key, str(self.repo), pane, fresh=True)
        return key, wait_until(lambda: sorted(self.tmp.glob("argv.*")))

    def helper_of(self, rec):
        """The `apiKeyHelper` in the last `--settings` its claude got (None: none)."""
        argv = rec["argv"]
        at = [i for i, a in enumerate(argv[:-1]) if a == "--settings"]
        return json.loads(argv[at[-1] + 1]).get("apiKeyHelper") if at else None

    def test_api_billing_eureka_pane_uses_helper(self):
        """P59 T2: an API-billed Eureka pane's Claude Code gets `apiKeyHelper` via --settings (inline JSON, the read
        command, never the key), no key or scrub var in its env (the scrub forced permission mode default), auto mode
        and the Eureka settings it always had kept."""
        (self.home / "config.json").write_text(json.dumps({"api_billing": True}))
        key, files = self.start(7)
        rec = json.loads(files[-1].read_text())
        self.assertNotIn(billing.KEY_VAR, rec["env"])                    # neither the Keychain's nor the inherited
        self.assertNotIn(billing.SCRUB_VAR, rec["env"])
        self.assertEqual(self.helper_of(rec), billing.key_helper())
        self.assertIn(f"find-generic-password -s {billing.SERVICE} -w", self.helper_of(rec))
        argv = rec["argv"]
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertIn("permissions", json.loads(argv[argv.index("--settings") + 1]))
        self.assertEqual(argv.count("--settings"), 1)
        self.assertNotIn(KEY, json.dumps(rec))
        self.assertEqual(termsess.read_state(termsess.pane_path(key, 7)).get("billing"), "api")
        for f in files:
            f.unlink()
        self.assertEqual(files_with_key(self.home), [])

    def test_api_billing_env_eureka_pane_gets_the_key_when_config_on(self):
        (self.home / "config.json").write_text(json.dumps({"api_billing": True}))
        key, files = self.start(7)
        rec = json.loads(files[-1].read_text())
        self.assertNotIn("ANTHROPIC_API_KEY", rec["env"])               # apiKeyHelper instead (P59 T2)
        self.assertNotIn(billing.SCRUB_VAR, rec["env"])
        self.assertEqual(self.helper_of(rec), billing.key_helper())
        self.assertNotIn(KEY, json.dumps(rec["argv"]))
        for f in files:
            f.unlink()                                  # the fake's own record holds the env: not ccbridge's file
        self.assertEqual(files_with_key(self.home), [])                 # spec.json, state.json, started.json, ...
        st = termsess.read_state(termsess.pane_path(key, 7))
        self.assertEqual(st.get("billing"), "api")

    def test_api_billing_env_eureka_pane_without_config_has_no_key(self):
        key, files = self.start(7)
        rec = json.loads(files[-1].read_text())
        self.assertNotIn("ANTHROPIC_API_KEY", rec["env"])
        self.assertIsNone(self.helper_of(rec))
        self.assertEqual(termsess.read_state(termsess.pane_path(key, 7)).get("billing"), "subscription")

    def check_env_eureka_pane_starts_when_keychain_hangs(self):
        """F2: a Keychain read that never answers (a locked Keychain's dialog) is cut well inside the starter's wait:
        the pane starts on the subscription, its state says why."""
        sec = self.tmp / "security-hangs"
        sec.write_text("#!/bin/sh\nexec sleep 60\n")
        sec.chmod(0o755)
        (self.home / "config.json").write_text(json.dumps({"api_billing": True}))
        t0 = time.time()
        with mock.patch.dict(os.environ, {billing.TEST_SECURITY: str(sec)}):
            key, files = self.start(7)
        self.assertLess(time.time() - t0, termsess.START_WAIT / 2)
        self.assertNotIn("ANTHROPIC_API_KEY", json.loads(files[-1].read_text())["env"])
        self.assertIsNone(self.helper_of(json.loads(files[-1].read_text())))
        st = termsess.read_state(termsess.pane_path(key, 7))
        self.assertEqual((st.get("billing"), st.get("billing_why")), ("subscription", billing.MISSING))


# ---------------------------------------------------------------------------------------------- P2: choice
class ChoiceBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "ccb"
        self.home.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home),
                                         billing.TEST_SECURITY: fake_security(self.tmp.name)})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def config(self, **kv):
        (self.home / "config.json").write_text(json.dumps(kv))

    def task(self, **data):
        data.setdefault("beacon_run", str(self.home / "runs" / f"r{time.time_ns()}"))     # its own run: lab is sticky
        return tasks.new_task("t", repo=self.tmp.name, mode="beacon", workdir=self.tmp.name, **data)

    def task_job(self, t):
        d = t.data
        with mock.patch.object(jobs, "active_jobs", return_value=[]):
            job, why = orch_tasks._new_task_job(t, d, self.tmp.name, d["beacon_run"], "bh", "py", config.load())
        self.assertIsNone(why)
        return job

    def parse(self, *argv):
        return cli_parser.build_parser().parse_args(list(argv))

    def refused(self, fn, *a):
        with self.assertRaises(Exception) as cm:
            fn(*a)
        self.assertIn("refused", str(cm.exception))
        self.assertIn("subscription", str(cm.exception))
        return str(cm.exception)


class TestApiBillingChoice(ChoiceBase):
    def test_api_billing_choice_config_default_off_and_validated(self):
        self.assertIs(config.DEFAULTS["api_billing"], False)
        self.config(api_billing="yes")
        with self.assertRaises(SystemExit):
            config.load()
        self.config(api_billing=True)
        self.assertIs(config.load()["api_billing"], True)

    def test_api_billing_choice_task_new_refuses_api_for_untrusted_work(self):
        for extra in (["--mast"], ["--untrusted", "a sample"], ["--allow-labhand"], ["--hold", "kali"], ["--chrome"]):
            args = self.parse("task", "new", "--repo", self.tmp.name, "--spec", "-", "--checklist", "-",
                              "--billing", "api", *extra)
            with mock.patch.object(cli_tasks.untrusted, "auto_decide") as ad, \
                    mock.patch.object(cli_tasks.orchestrator, "create_task") as ct:
                msg = self.refused(cli_tasks.cmd_task_new, args)
            ad.assert_not_called()          # before anything is decided or created
            ct.assert_not_called()
            self.assertNotIn(KEY, msg)

    def check_choice_refused_when_config_gives_chrome(self):
        """F4: config worker_chrome=true gives the task's workers Chrome: `task new` / `task continue` / `run` /
        `resume --billing api` are refused (not stored, then dropped); `--no-chrome` on the task lifts it."""
        self.config(worker_chrome=True, claude="/bin/sh")        # any program: never started, but it must exist
        args = self.parse("task", "new", "--repo", self.tmp.name, "--spec", "-", "--checklist", "-", "--billing", "api")
        with mock.patch.object(cli_tasks.untrusted, "auto_decide") as ad, \
                mock.patch.object(cli_tasks.orchestrator, "create_task") as ct:
            msg = self.refused(cli_tasks.cmd_task_new, args)
        ad.assert_not_called()
        ct.assert_not_called()
        self.assertIn("worker_chrome", msg)
        t = self.task()
        self.refused(billing.task_set, t, "api")
        self.assertNotIn("billing", tasks.Task(t.dir).data)
        self.assertEqual(billing.task_set(self.task(want_chrome=False), "api"), "billing: api for the next jobs")
        from ccbridge import cli_jobs
        for argv in (["run", "--cwd", self.tmp.name, "--prompt", "x"], ["resume", "J1", "--prompt", "x"]):
            with mock.patch.object(cli_jobs, "_new_job") as nj:
                self.refused(cli_jobs.cmd_run if argv[0] == "run" else cli_jobs._billing_check,
                             *([self.parse(*argv, "--billing", "api")] if argv[0] == "run" else
                               [self.parse(*argv, "--billing", "api"), config.load()]))
            nj.assert_not_called()
        self.config()
        cli_jobs._billing_check(self.parse("run", "--cwd", ".", "--prompt", "x", "--billing", "api"), config.load())

    def check_choice_review_new_refused_when_config_gives_chrome(self):
        """Round 3 F1: `review new --billing api` is checked like `task new`: config worker_chrome=true, or a review of
        Mast / lab work, is refused before anything exists; without them it reaches `review_new` as api."""
        def run(impl, *more):
            args = self.parse("review", "new", "T1", "--no-window", *more)
            with mock.patch.object(cli_review.orchestrator, "refuse_inside_worker"), \
                    mock.patch.object(cli_review.tasks, "resolve", return_value=impl), \
                    mock.patch.object(cli_review.orchestrator, "review_new", return_value=(mock.Mock(), [])) as rn, \
                    mock.patch.object(cli_review.orchestrator, "board_url", return_value="u"), \
                    contextlib.redirect_stdout(io.StringIO()):
                cli_review.cmd_review_new(args)
            return rn.call_args.kwargs["billing"]
        self.config(worker_chrome=True)
        with mock.patch.object(cli_review.orchestrator, "review_new") as rn:
            msg = self.refused(run, self.task(), "--billing", "api")
        rn.assert_not_called()
        self.assertIn("worker_chrome", msg)
        self.assertIn("nothing was created", msg)
        self.assertEqual(run(self.task(), "--billing", "subscription"), "subscription")
        self.config()
        self.assertEqual(run(self.task(), "--billing", "api"), "api")
        self.assertIn("--mast", self.refused(run, self.task(mast={"policy": "p"}), "--billing", "api"))
        self.assertIn("lab", self.refused(run, self.task(allow_labhand=True), "--billing", "api"))

    def check_review_of_untrusted_work_never_api(self):
        """Round 4 F1: config api_billing=true, no --billing: a review of Mast / lab work is stored as subscription
        (its jobs bill the subscription, why "task"); a review of plain work keeps the config default (None)."""
        def run(impl, *more):
            args = self.parse("review", "new", "T1", "--no-window", *more)
            with mock.patch.object(cli_review.orchestrator, "refuse_inside_worker"), \
                    mock.patch.object(cli_review.tasks, "resolve", return_value=impl), \
                    mock.patch.object(cli_review.orchestrator, "review_new", return_value=(mock.Mock(), [])) as rn, \
                    mock.patch.object(cli_review.orchestrator, "board_url", return_value="u"), \
                    contextlib.redirect_stdout(io.StringIO()):
                cli_review.cmd_review_new(args)
            return rn.call_args.kwargs["billing"]
        self.config(api_billing=True)
        for extra in ({"mast": {"policy": "p"}}, {"allow_labhand": True}, {"holds": ["kali"]}):
            self.assertEqual(run(self.task(**extra)), "subscription", extra)
            m = self.task_job(self.task(billing="subscription")).meta
            self.assertEqual((m["billing"], m["billing_why"]), ("subscription", "task"))
        self.assertIsNone(run(self.task()))
        self.assertEqual(run(self.task(mast={"policy": "p"}), "--billing", "subscription"), "subscription")

    def check_review_continue_of_untrusted_work_refused(self):
        """Round 5 review F1: `task continue <review of Mast / lab work> --billing api` is refused (task.json
        unchanged, nothing logged); a review of plain work may switch to api; subscription is always allowed."""
        for extra in ({"mast": {"policy": "p"}}, {"allow_labhand": True}, {"holds": ["kali"]}):
            rev = self.task(review_of=self.task(**extra).id, billing="subscription")
            with self.assertRaises(billing.Refused):
                billing.task_set(rev, "api")
            rev = tasks.resolve(rev.id)
            self.assertEqual(rev.data["billing"], "subscription")
            self.assertEqual(self.task_job(rev).meta["billing"], "subscription")
            self.assertEqual(billing.task_set(rev, "subscription"), "billing stays subscription")
        rev = self.task(review_of=self.task().id, billing="subscription")
        billing.task_set(rev, "api")
        self.assertEqual(tasks.resolve(rev.id).data["billing"], "api")
        with self.assertRaises(billing.Refused):                      # reviewed task gone: could not look, no API
            billing.task_set(self.task(review_of="t-no-such-task"), "api")

    def test_api_billing_choice_task_new_stores_the_choice(self):
        args = self.parse("task", "new", "--repo", self.tmp.name, "--spec", "-", "--checklist", "-", "--billing", "api")
        t = self.task()
        with mock.patch.object(cli_tasks.untrusted, "auto_decide", return_value=(None, None, [])), \
                mock.patch.object(cli_tasks, "read_text_arg", return_value="x"), \
                mock.patch.object(cli_tasks.orchestrator, "verify_lint", return_value=[]), \
                mock.patch.object(cli_tasks.orchestrator, "create_task", return_value=(t, [])) as ct, \
                mock.patch.object(cli_tasks.orchestrator, "board_url", return_value="u"), \
                contextlib.redirect_stdout(io.StringIO()):
            cli_tasks.cmd_task_new(args)
        self.assertEqual(ct.call_args.kwargs["extra"], {"billing": "api"})
        t2 = self.task(billing="api")
        m = self.task_job(t2).meta
        self.assertEqual((m["billing"], m["billing_why"]), ("api", "task"))
        m = self.task_job(self.task()).meta               # no choice: config (off)
        self.assertEqual((m["billing"], m["billing_why"]), ("subscription", "config"))
        self.config(api_billing=True)
        m = self.task_job(self.task(billing="subscription")).meta
        self.assertEqual((m["billing"], m["billing_why"]), ("subscription", "task"))

    def test_api_billing_choice_job_time_fallback_for_lab_mast_and_chrome(self):
        self.config(api_billing=True)
        for data, why in (({"mast": {"policy": "p"}}, "untrusted: subscription"),
                          ({"allow_labhand": True}, "untrusted: subscription"),
                          ({"holds": ["utm"]}, "untrusted: subscription"),
                          ({"want_chrome": True}, "chrome: subscription")):
            m = self.task_job(self.task(**data)).meta
            self.assertEqual((m["billing"], m["billing_why"]), ("subscription", why), data)

    def test_api_billing_choice_task_continue_changes_the_next_jobs(self):
        t = self.task()
        args = self.parse("task", "continue", t.id, "--billing", "api")

        def continued(*_a, apply, **_kw):        # the real one writes the change after its refusals
            self.assertNotIn("billing", tasks.Task(t.dir).data)
            apply()
            return None, ["continued"]
        with mock.patch.object(cli_tasks.orchestrator, "continue_task", side_effect=continued) as ct, \
                mock.patch.object(cli_tasks.orchestrator, "refuse_inside_worker") as guard, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cli_tasks.cmd_task_continue(args)
        guard.assert_called()
        ct.assert_called_once()
        self.assertIn("billing: api", out.getvalue())
        self.assertEqual(tasks.Task(t.dir).data["billing"], "api")
        self.assertIn("billing=api", t.read("decisions.md"))
        self.assertEqual(self.task_job(tasks.Task(t.dir)).meta["billing"], "api")
        lab = self.task(mast={"policy": "p"})
        args = self.parse("task", "continue", lab.id, "--billing", "api")
        with mock.patch.object(cli_tasks.orchestrator, "continue_task") as ct, \
                mock.patch.object(cli_tasks.orchestrator, "refuse_inside_worker"):
            self.refused(cli_tasks.cmd_task_continue, args)
        ct.assert_not_called()
        self.assertNotIn("billing", tasks.Task(lab.dir).data)
        for data in ({"want_chrome": True}, {"allow_labhand": True}, {"holds": ["windows-desktop"]}):
            self.refused(billing.task_set, self.task(**data), "api")

    def test_api_billing_choice_review_new_and_run_take_billing(self):
        args = self.parse("review", "new", "T1", "--billing", "subscription")
        with mock.patch.object(cli_review.orchestrator, "refuse_inside_worker"), \
                mock.patch.object(cli_review.tasks, "resolve", return_value=mock.Mock(id="T1")), \
                mock.patch.object(cli_review.orchestrator, "review_new", return_value=(mock.Mock(), [])) as rn, \
                mock.patch.object(cli_review.orchestrator, "board_url", return_value="u"), \
                contextlib.redirect_stdout(io.StringIO()):
            cli_review.cmd_review_new(args)
        self.assertEqual(rn.call_args.kwargs["billing"], "subscription")
        self.assertIsNone(self.parse("review", "new", "T1").billing)          # else: config
        self.assertEqual(self.parse("run", "--cwd", ".", "--prompt", "x", "--billing", "api").billing, "api")
        self.assertEqual(self.parse("eureka", "open", "--repo", ".", "--billing", "config").billing, "config")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.parse("task", "continue", "T1", "--billing", "free")

    def check_choice_refused_eureka_open_stores_nothing(self):
        """F3: `eureka open --billing` refused (no git repository; or the open itself refused) leaves the pane's
        earlier choice as it was; an accepted open stores it."""
        from ccbridge import cli, cli_reqs, orchestrator, worktree
        store = self.home / "eureka_billing.json"
        plain = Path(self.tmp.name) / "not-a-repo"
        plain.mkdir()
        with mock.patch.object(orchestrator, "refuse_inside_worker"), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["eureka", "open", "--repo", str(plain), "--billing", "api"]), 2)
            self.assertFalse(store.exists() and "api" in store.read_text())
            with mock.patch.object(worktree, "is_repo", return_value=True):
                billing.eureka_set(str(plain), 7, "subscription")
                with mock.patch.object(cli_reqs.orchestrator, "eureka_open",
                                       side_effect=orchestrator.OrchestratorError("refused: stop all")):
                    self.assertEqual(cli.main(["eureka", "open", "--repo", str(plain), "--billing", "api"]), 2)
                self.assertEqual(billing.eureka_billing(str(plain), 7, {"api_billing": True}), "subscription")
                billing.eureka_set(str(plain), 7, "config")
                with mock.patch.object(cli_reqs.orchestrator, "eureka_open", side_effect=RuntimeError("boom")), \
                        self.assertRaises(RuntimeError):
                    cli_reqs.cmd_eureka_open(self.parse("eureka", "open", "--repo", str(plain), "--billing", "api"))
                self.assertEqual(billing.eureka_billing(str(plain), 7, {}), "subscription")     # back to config
                with mock.patch.object(cli_reqs.orchestrator, "eureka_open", return_value="running"):
                    self.assertEqual(cli.main(["eureka", "open", "--repo", str(plain), "--billing", "api"]), 0)
                self.assertEqual(billing.eureka_billing(str(plain), 7, {}), "api")

    def test_api_billing_choice_panes_0_to_6_never_get_the_key(self):
        self.config(api_billing=True)
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        fake = Path(self.tmp.name) / "claude"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-inherited", "CCBRIDGE_CLAUDE": str(fake),
                                          "CLAUDE_CONFIG_DIR": str(Path(self.tmp.name) / "cc")}):
            for pane in range(7):
                c = termlaunch.describe(str(repo), pane)["command"]
                self.assertNotIn("ANTHROPIC_API_KEY", c["env"], pane)
                self.assertNotIn("billing", c, pane)
                self.assertNotIn(KEY, json.dumps(c))
            c = termlaunch.describe(str(repo), 7)["command"]
            self.assertEqual(c["billing"], "api")
            self.assertNotIn("ANTHROPIC_API_KEY", c["env"])          # the launcher never holds the key
            self.assertNotIn(KEY, json.dumps(c))
            billing.eureka_set(str(repo), 7, "subscription")         # `eureka open --billing subscription`
            self.assertEqual(termlaunch.describe(str(repo), 7)["command"]["billing"], "subscription")
            billing.eureka_set(str(repo), 7, "config")
            self.assertEqual(termlaunch.describe(str(repo), 7)["command"]["billing"], "api")
        h = ptyhost.Host(self.tmp.name, {"billing": "api", "argv": ["x"], "cwd": self.tmp.name, "env": {}})
        self.assertEqual(billing.pane_argv(h.spec), (["x"], {}))      # a pane 1-6 spec: no role, no helper

    def test_api_billing_choice_task_show_board_and_runs_json_show_it(self):
        self.config(api_billing=True)
        t = self.task()
        job = self.task_job(t)
        t.add_job(job)
        jobs.write_json(job.p("result.json"), {"status": "done", "cost_usd": 0.5})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("ccbridge.orchestrator.questions_text", return_value=""), \
                mock.patch("ccbridge.orchestrator.task_view", return_value={}), \
                mock.patch("ccbridge.orchestrator.attention", return_value=""):
            cli_tasks.cmd_task_show(self.parse("task", "show", t.id))
        text = out.getvalue()
        self.assertIn("billing api (config)", text)
        self.assertIn("billing api (config)", [x for x in text.splitlines() if "job " + job.id in x][0])
        v = orch_board.task_view(config.load(), t)
        self.assertEqual(v["billing"], "api")
        self.assertIn(" · API", orch_board._line(v))
        s = billing.summary(config.load())
        self.assertEqual((s["on"], s["today_jobs"], s["today_usd"]), (True, 1, 0.5))
        self.assertIn("today 1 API job(s) $0.50", billing.line(config.load()))
        self.assertEqual(billing.board(config.load()), {"on": True, "today_jobs": 1, "today_usd": 0.5})
        row = webruns._job({"meta": job.meta, "jid": job.id, "jst": "done", "h": {"finished": None}}, time.time(),
                           True, str(job.dir), str(self.home))
        self.assertEqual(row["billing"], "api (config)")
        self.assertNotIn(KEY, json.dumps([text, v, s, row]))
        meta = (job.dir / "meta.json").read_text()
        self.assertNotIn(KEY, meta)

    @mac_branch(billing)
    def test_api_billing_choice_doctor_row_never_shows_the_key(self):
        self.config(api_billing=True)
        status, name, detail = billing.doctor_row(config.load())
        self.assertEqual((status, name), ("OK", "API billing"))
        self.assertIn("on", detail)
        self.assertIn("key in Keychain (ccbridge-anthropic-api): yes", detail)
        self.assertIn("today 0 API job(s)", detail)
        self.assertNotIn(KEY, detail)
        with mock.patch.dict(os.environ, {billing.TEST_SECURITY: fake_security(self.tmp.name, False)}):
            status, _n, detail = billing.doctor_row(config.load())
        self.assertEqual(status, "WARN")
        self.assertIn("key in Keychain (ccbridge-anthropic-api): no", detail)
        self.assertIn("security add-generic-password -U -a \"$USER\" -s ccbridge-anthropic-api -w", detail)
        rows = []
        with mock.patch.object(cli_admin, "find_claude", return_value="/nonexistent/claude"), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            try:
                cli_admin.cmd_doctor(self.parse("doctor"))
            except SystemExit:
                pass
        rows = [x for x in out.getvalue().splitlines() if "API billing" in x]
        self.assertEqual(len(rows), 1, out.getvalue()[-2000:])
        self.assertNotIn(KEY, out.getvalue())


# ---------------------------------------------------------------------------------------------- review round 2
# Module-level, so the review's verify can name them `tests/test_api_billing.py::<name>`; each runs its class's
# `check_*` case (setUp / cleanups included) once.
def _case(cls, name):
    r = unittest.TestResult()
    cls(name).run(r)
    problems = r.failures + r.errors
    assert r.testsRun == 1 and not problems, "\n".join(tb for _t, tb in problems)


def test_api_billing_env_beacon_supervisor_never_gets_the_key():          # F1
    _case(TestApiBillingEnvUnit, "check_env_beacon_supervisor_never_gets_the_key")
    import threading                      # P18: no job watch thread left running `ps` for later tests
    left = [t for t in threading.enumerate() if isinstance(getattr(getattr(t, "_target", None), "__self__", None),
                                                           runner.jobkill.Watch)]
    assert not left, left


def test_api_billing_env_eureka_pane_starts_when_keychain_hangs():        # F2
    _case(TestApiBillingEnvEureka, "check_env_eureka_pane_starts_when_keychain_hangs")


def test_api_billing_choice_refused_eureka_open_stores_nothing():         # F3
    _case(TestApiBillingChoice, "check_choice_refused_eureka_open_stores_nothing")


def test_api_billing_choice_refused_when_config_gives_chrome():           # F4
    _case(TestApiBillingChoice, "check_choice_refused_when_config_gives_chrome")


def test_api_billing_choice_review_new_refused_when_config_gives_chrome():   # round 3 F1
    _case(TestApiBillingChoice, "check_choice_review_new_refused_when_config_gives_chrome")


def test_api_billing_review_of_untrusted_work_never_api():                   # round 4 F1
    _case(TestApiBillingChoice, "check_review_of_untrusted_work_never_api")


def test_api_billing_review_continue_of_untrusted_work_refused():           # round 5 review F1
    _case(TestApiBillingChoice, "check_review_continue_of_untrusted_work_refused")


def test_api_billing_env_worker_bash_denies_keychain_read():                 # round 3 F2
    """Every worker's settings deny the Bash spellings of the Keychain read of the key (command text, `*` anywhere,
    as Claude Code matches); `apiKeyHelper` is run by Claude Code itself, so an API job's helper stays."""
    import re
    from ccbridge import worker_sandbox

    def denied(cmd, deny):
        return any(re.fullmatch(".*".join(re.escape(x) for x in m.group(1).split("*")), cmd, re.S)
                   for m in (re.fullmatch(r"Bash\((.*)\)", r) for r in deny) if m)
    for opt_in in (False, True):
        out = json.loads(worker_sandbox.worker_settings(opt_in, repo=None, api_helper="h"))
        deny = out["permissions"]["deny"]
        for cmd in (f"/usr/bin/security find-generic-password -s {billing.SERVICE} -w",
                    f"security find-generic-password -w -s {billing.SERVICE}", "security dump-keychain -d",
                    f"s=ccbridge-anthropic-api; security find-generic-password -s $s -w"):
            assert denied(cmd, deny), cmd
        assert not denied("git status", deny)
        assert out["apiKeyHelper"] == "h"


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------------- round 5: Overview pane
def _overview_real_host(self):
    """The Overview pane (kind "overview", pane id "ov") on a real PTY host, config api_billing on and a key in the
    (fake) Keychain and in the server's env: its claude never gets ANTHROPIC_API_KEY, its state names no billing."""
    (self.home / "config.json").write_text(json.dumps({"api_billing": True}))
    with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-inherited"}):
        key, files = self.start("ov")
    rec = json.loads(files[-1].read_text())
    self.assertNotIn("ANTHROPIC_API_KEY", rec["env"])
    self.assertNotIn(billing.SCRUB_VAR, rec["env"])
    self.assertIsNone(self.helper_of(rec))
    self.assertNotIn(KEY, json.dumps(rec))
    self.assertNotIn("billing", termsess.read_state(termsess.pane_path(key, "ov")))


TestApiBillingEnvEureka.check_overview_real_host = _overview_real_host


def _overview_by_kind(self):
    """The launcher's Eureka-only billing goes by pane KIND == "eureka": the Overview pane ("ov", a string id like an
    owned Eureka's "e:<owner>") gets no billing and no key; the owned Eureka pane does get a billing."""
    from ccbridge import eureka_ids
    self.config(api_billing=True)
    repo = Path(self.tmp.name) / "repo"
    repo.mkdir()
    fake = Path(self.tmp.name) / "claude"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    self.assertEqual(eureka_ids.kind("ov"), "overview")
    with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-inherited", "CCBRIDGE_CLAUDE": str(fake),
                                      "CLAUDE_CONFIG_DIR": str(Path(self.tmp.name) / "cc")}):
        c = termlaunch.describe(str(repo), "ov")["command"]
        self.assertNotIn("billing", c)
        self.assertNotIn("ANTHROPIC_API_KEY", c["env"])
        self.assertNotIn(KEY, json.dumps(c))
        self.assertEqual(eureka_ids.kind(eureka_ids.of_owner("app:ve")), "eureka")
        self.assertEqual(termlaunch.describe(str(repo), eureka_ids.of_owner("app:ve"))["command"].get("billing"), "api")
    self.assertEqual(billing.pane_argv({"billing": "api", "role": "overview", "argv": ["x"]}), (["x"], {}))


TestApiBillingChoice.check_overview_by_kind = _overview_by_kind


def test_api_billing_overview_pane_never_gets_the_key():
    _case(TestApiBillingEnvEureka, "check_overview_real_host")


def test_api_billing_overview_eureka_check_by_kind():
    _case(TestApiBillingChoice, "check_overview_by_kind")


def test_stopall_bare_resume_billing():                                        # round 10: resume Namespace
    _case(TestApiBillingEnvRun, "check_stopall_bare_resume_billing")
