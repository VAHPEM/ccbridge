# -*- coding: utf-8 -*-
"""The token audit worker (test_token_audit_worker_*): started by `tick` through ccbridge's job machinery, the exact
argv and environment the (fake) claude gets, the token cap stop, read-only on the repo, not a job in its tree."""
import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_token_audit import AuditBase  # noqa: E402

from ccbridge import config, contract, jobs, runner  # noqa: E402
from ccbridge_tokaudit import tokaudit_state as state, tokaudit_tick, tokaudit_worker  # noqa: E402


class WorkerBase(AuditBase):
    def setUp(self):
        super().setUp()
        self.repo = os.path.realpath(str(self.project))
        self.key = state.repo_key(self.repo)
        self.env_log = self.tmp / "claude-env.jsonl"
        env = dict(self.env, FAKE_CLAUDE_ENV=str(self.env_log), ANTHROPIC_API_KEY="sk-ant-test",
                   CLAUDE_CODE_OAUTH_TOKEN="oauth-test")
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)

    def pending(self, md_text="# analysis\n"):
        """A repo whose trigger holds, whose analysis is done and has a new signal: the next tick starts the worker."""
        stamp = state.utc_stamp(self.now)
        d = state.root() / self.key / stamp
        d.mkdir(parents=True)
        (d / "analysis.md").write_text(md_text)
        st = state.new_state(self.key, self.repo)
        st.update(alert_since=self.now - 3600, alert_kinds=["burn"], last_check=self.now,
                  last_analysis={"ts": self.now, "stamp": stamp, "signals": ["peak_ctx"], "md": str(d / "analysis.md")},
                  pending_worker={"stamp": stamp, "ts": self.now, "signals": ["peak_ctx"], "new": ["peak_ctx"],
                                  "md": str(d / "analysis.md")})
        state.save(st)
        state.save_global({"last_check": self.now})
        return d

    def tick(self, dt=1, cfg=None):
        return tokaudit_tick.tick_step(cfg or config.load(), now=self.now + dt, alerts=lambda c: {self.repo: ["burn"]})

    def started_job(self):
        (line,) = self.tick()
        self.assertIn("worker job", line)
        jid = state.load(self.key, self.repo)["audits"][0]["job"]
        return jobs.Job(config.jobs_dir() / jid)

    def wait_end(self, job, within=60):
        end = time.time() + within
        while job.status() in jobs.ACTIVE and time.time() < end:
            time.sleep(0.05)
        self.assertNotIn(job.status(), jobs.ACTIVE)


class TestWorker(WorkerBase):
    def test_token_audit_worker_rules_live_form(self):
        """The rule strings real Claude Code honours (live check 2.1.334): the report file through `Edit(//abs)`
        (a `Write(//file)` allow is denied under dontAsk), every path `//` + absolute, no single-`/` rule, and
        `--setting-sources ""` so user / project / local settings cannot widen the worker."""
        allow = tokaudit_worker._allow("/a/dir", "/the/repo")
        self.assertEqual(allow, ["Read(//the/repo/**)", "Read(//a/dir/**)", "Grep", "Glob", "Edit(//a/dir/audit.md)"])
        self.assertFalse([r for r in allow if r.startswith("Write(")])
        deny = tokaudit_worker._deny("/the/repo/")
        for r in allow + deny:
            if "(" in r:
                self.assertTrue(r.split("(", 1)[1].startswith("//"), r)
                self.assertFalse(r.split("(", 1)[1].startswith("///"), r)
        cmd = runner.claude_command({"claude": "claude", "session_id": "s", "setting_sources": "",
                                     "allowed_tools": allow, "disallowed_tools": deny}, {}, "THE PROMPT")
        i = cmd.index("--setting-sources")
        self.assertEqual(cmd[i + 1], "")
        self.assertEqual(cmd[cmd.index("-p") + 1], "THE PROMPT")       # never right after a variadic tools flag
        self.assertNotIn("--setting-sources", runner.claude_command({"claude": "c", "session_id": "s"}, {}, "x"))

    def test_token_audit_edit_denied(self):
        """Every edit tool is denied on the repo explicitly; the audit dir's audit.md (outside the repo) stays allowed."""
        deny = tokaudit_worker._deny("/the/repo")
        for t in ("Edit", "Write", "MultiEdit"):
            self.assertIn(f"{t}(//the/repo/**)", deny)
        self.assertIn("Bash", deny)
        self.assertFalse([d for d in deny if "{repo}" in d])
        self.assertNotIn("Edit", deny)                                    # no unscoped deny: audit.md stays writable

    def test_token_audit_worker_exact_argv(self):
        d = self.pending()
        job = self.started_job()
        self.wait_end(job)
        (argv,) = [json.loads(ln) for ln in self.args_log.read_text().splitlines()]
        prompt, sid = argv[1], job.meta["session_id"]
        settings = argv[argv.index("--settings") + 1]
        self.assertEqual(argv, [
            "-p", prompt, "--output-format", "stream-json", "--verbose", "--permission-prompts", "none",
            "--permission-mode", "dontAsk", "--session-id", sid, "--model", "sonnet", "--add-dir", self.repo,
            "--max-turns", "12", "--strict-mcp-config", "--setting-sources", "",
            "--allowedTools", f"Read(/{self.repo}/**),Read(/{d}/**),Grep,Glob,Edit(/{d}/audit.md)",
            "--disallowedTools", "Bash,NotebookEdit,WebFetch,WebSearch,Agent,Task,"
            f"Edit(/{self.repo}/**),Write(/{self.repo}/**),MultiEdit(/{self.repo}/**)",
            "--no-chrome", "--settings", settings, "--append-system-prompt", contract.CONTRACT])
        for bad in ("--bare", "bypassPermissions", "--mcp-config", "--dangerously-skip-permissions"):
            self.assertNotIn(bad, argv)
        self.assertIn("## Safe changes", prompt)
        self.assertIn(str(d / "audit.md"), prompt)
        self.assertIn("| file | role |", prompt)                 # the repo's CLAUDE.md is in the brief
        self.assertEqual(job.meta["cwd"], str(d))

    def test_token_audit_worker_environment_has_no_api_key(self):
        self.pending()
        job = self.started_job()
        self.wait_end(job)
        (env,) = [json.loads(ln) for ln in self.env_log.read_text().splitlines()]
        for key in runner.API_KEYS:
            self.assertNotIn(key, env["names"])
        self.assertNotIn("ANTHROPIC_API_KEY", env["names"])
        self.assertIsNone(env["PYTHONPATH"])

    def test_token_audit_worker_not_a_job_in_the_repo_tree(self):
        d = self.pending("# analysis SLEEP30\n")
        job = self.started_job()
        try:
            self.assertIn(job.status(), jobs.ACTIVE)
            self.assertIsNone(jobs.active_job_in(self.repo))      # a task can still start in the repo
            self.assertEqual(jobs.active_job_in(str(d)).id, job.id)
            self.assertFalse(os.path.realpath(job.meta["cwd"]).startswith(self.repo + os.sep))
            self.assertEqual(job.meta["add_dirs"], [self.repo])
            self.assertTrue(job.meta["token_audit"])
        finally:
            jobs.stop(job, grace_int=2, grace_term=2)

    def test_token_audit_worker_read_only_rules(self):
        d = self.pending()
        rules = tokaudit_worker._allow(str(d), self.repo)
        writes = [r for r in rules if r.startswith(("Write", "Edit"))]
        self.assertEqual(writes, [f"Edit(/{d}/audit.md)"])        # the one output file
        self.assertEqual([r for r in rules if self.repo in r], [f"Read(/{self.repo}/**)"])   # the repo: read only
        self.assertIn("Bash", tokaudit_worker.DENY)

    def test_token_audit_worker_stopped_past_the_token_cap(self):
        self.pending("# analysis SLEEP30\n")
        job = self.started_job()
        self.assertIsNone(tokaudit_tick.tick_step(config.load(), now=self.now + 2,
                                                  alerts=lambda c: {}) or None)     # under the cap: nothing
        with mock.patch.object(tokaudit_worker.jobtokens, "of_job", return_value={"total": 2_000_001}):
            (line,) = self.tick(3)
        self.assertIn("tokens 2000001 over 2000000", line)
        self.wait_end(job, 30)
        self.assertEqual(job.status(), "stopped")
        a = state.load(self.key, self.repo)["audits"][0]
        self.assertEqual(a["status"], "no_report")
        self.assertEqual(a["stopped"], "tokens 2000001 over 2000000")

    def test_token_audit_worker_takes_the_start_lock_and_a_slot(self):
        self.pending()
        (self.home / "config.json").write_text(json.dumps({"max_parallel": 1}))
        busy = jobs.new_job("other", "claude", cwd=str(self.tmp), starter_pid=os.getpid(),
                            starter_start=jobs.proc_start(os.getpid()))
        self.assertEqual(self.tick(), [])                         # no free slot: it waits
        self.assertEqual(state.load(self.key, self.repo)["waiting"], "no free job slot")
        busy.update(status="failed", ended_ts=time.time())
        with mock.patch.object(tokaudit_worker.resources, "lock", wraps=tokaudit_worker.resources.lock) as lk:
            job = self.started_job()
        lk.assert_called_once()
        self.wait_end(job)
