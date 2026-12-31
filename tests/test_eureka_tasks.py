# -*- coding: utf-8 -*-
"""REQs in the task lifecycle (docs/design/EUREKA.md "orch_reqtasks.py", "State machine" Task): `task new --after`
(waiting_req, never started while the REQ is open nor before the Factory's `req ack`, released by the ack on any
terminal state), `task new --req` (refusals,
forced worktree, experiment-mode beacon sets, budget usage, finish only --no-commit), `task new --base`, and the start
lock order. The commands run in-process through `cli.main` against the fake beacon (real runner, real git);
`orch_reqs._open_pane` is the only patched seam. Hermetic: scratch CCBRIDGE_HOME (`test_ccbridge.Base`)."""
import contextlib
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eureka_put import drop_req, put_req  # noqa: E402
from model_args import named  # noqa: E402
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import (  # noqa: E402
    cli, config, eureka_store as store, jobs, orch_base, orch_reqs, orch_reqtasks, orchestrator, resources, tasks
)
from ccbridge import orch_board  # noqa: E402

RULE = {"primary": {"metric": "wall_s", "direction": "lower", "min_effect": "10%"},
        "guardrails": [{"metric": "fail_rate", "direction": "lower", "max_regression": 0.05}],
        "min_runs_per_arm": 3, "arms": ["base", "new"], "baseline_arm": "base", "confidence": 0.95, "seed": 7,
        "task_set": "smoke",
        "hypotheses": [{"id": "H1", "text": "new is faster", "kept": True, "why": "the profile shows it"}]}


class EurekaBase(TaskBase):
    """TaskBase whose commands run in-process (`cli.main`) with the test's environment; REQ helpers."""

    def setUp(self):
        super().setUp()
        self.env.update(CCBRIDGE_MAX_PARALLEL="4")
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.panes = []
        p2 = mock.patch.object(orch_reqs, "_open_pane",
                               lambda cfg, r, owner=None: self.panes.append(r) or "Eureka pane of repo: running")
        p2.start()
        self.addCleanup(p2.stop)
        from ccbridge import eureka_pane          # tick's scheduler round opens through it: no real hosts either
        self.opened = []
        self.ensure_open = mock.patch.object(eureka_pane, "ensure_open",
                                             lambda cfg, r, pid=7: self.opened.append((r, pid)) or "running")
        self.ensure_open.start()
        self.addCleanup(self.ensure_open.stop)
        self.files = self.tmp / "files"
        self.files.mkdir()

    fill = staticmethod(named)          # the model and reason a test does not name itself

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(self.fill([str(a) for a in argv]))
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual(code, 0, f"{argv} -> {code}\n{out}\n{err}")
        return out

    def tick_out(self):
        code, out, err = self.run_cli("tick", "--no-window")
        self.assertIn(code, (0, 3), err)                # 3: a job runs
        return out

    def file(self, name, text):
        p = self.files / name
        p.write_text(text if isinstance(text, str) else json.dumps(text))
        return p

    def anchor(self):
        """A finished Factory task the experiment REQs come from."""
        t = tasks.new_task("factory work", repo=os.path.realpath(self.repo))
        t.update(status="done")
        return t.id

    def experiment(self, question="Is new faster?", rule=True, **kw):
        more = [x for k, v in kw.items() for x in (f"--{k.replace('_', '-')}", v)]
        out = self.ok("req", "new", "--repo", self.repo, "--title", "t", "--kind", "experiment", "--question", question,
                      "--decision", "switch?", "--from-task", self.anchor(), "--default", "keep current", *more)
        rid = out.split()[0] if out.startswith("REQ-") else out.split()[1]
        if rule:
            self.lock_rule(rid, RULE)
        return rid

    def lock_rule(self, rid, rule):
        self.ok("req", "rule", rid, "--file", self.file(f"rule-{rid}.json", rule))

    def new(self, *more, check=True):
        before = {t.id for t in tasks.all_tasks()}
        code, out, err = self.run_cli("task", "new", "--repo", self.repo, "--spec", self.spec, "--checklist", self.ck,
                                      "--no-window", *more)
        if check:
            self.assertEqual(code, 0, f"{more} -> {code}\n{out}\n{err}")
        made = [t for t in tasks.all_tasks() if t.id not in before]
        self._newest = made[-1] if made else None
        return code, out, err

    def newest(self):
        return self._newest

    def wait_ended(self, t, within=60):
        end = time.time() + within
        while time.time() < end:
            if t.status() not in ("running",) and (not t.last_job or t.last_job.status() not in jobs.ACTIVE):
                return
            time.sleep(0.05)
        self.fail(f"task {t.id} still runs")

    def init_sets(self, run):
        for ln in self.beacon_log.read_text().splitlines():
            argv = json.loads(ln)
            if argv[0] == "init" and argv[1] == run:
                return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--set"]
        return None


class AfterTests(EurekaBase):
    def test_after_waits_never_starts_then_released_on_cancel(self):
        rid = self.experiment(rule=False)
        _c, out, _e = self.new("--after", rid)
        t = self.newest()
        self.assertIn("waiting for", out)
        self.assertIn(f"starts after {rid} ends and `req ack`", out)      # release_on_ack: not "when REQ ends"
        self.assertNotIn("tick queues it", out)
        self.assertEqual(t.status(), "waiting_req")
        self.assertEqual(t.data["after_req"], rid)
        self.assertEqual(t.jobs, [])
        self.assertIn(t.id, store.read_req(rid)["blocks"])
        # tick, watch, continue and a direct start never start it while the REQ is open
        self.tick_out()
        from ccbridge import cli_watch
        lines = []
        cli_watch.watch(config.load(), rounds=2, interval=0, window=False, out=lines.append, sleep=lambda s: None)
        started = [ln for ln in lines if t.id in ln and "req_eureka_wait" not in ln]   # its wiring holds the Eureka
        self.assertFalse(started, lines)
        code, _o, err = self.run_cli("task", "continue", t.id, "--no-window")
        self.assertEqual(code, 2, err)
        self.assertIn(f"waits for {rid}", err)
        with self.assertRaises(orchestrator.OrchestratorError):
            orchestrator.start_task(t, config.load(), window=False)
        self.assertEqual(t.status(), "waiting_req")
        self.assertEqual(t.jobs, [])
        # list / show say chờ REQ-<n>
        self.assertIn(f"chờ {rid}", self.ok("task", "list"))
        self.assertIn(f"chờ {rid}", self.ok("task", "show", t.id))
        # any terminal state, once acked, releases it: canceled here (the flows cover completed and rejected)
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        self.assertNotIn(f"released task {t.id}", self.tick_out())
        self.assertEqual(t.status(), "waiting_req")
        self.ok("req", "ack", rid, "--none", "--why", "the waiting task goes on unchanged")
        out = self.tick_out()
        self.assertIn(f"started queued task {t.id}", out)
        self.assertEqual(len(t.jobs), 1)

    def test_release_on_ack_after_terminal_unacked_req_waits(self):
        rid = self.experiment(rule=False)
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        _c, out, _e = self.new("--after", rid)
        t = self.newest()
        self.assertEqual(t.status(), "waiting_req", out)
        self.assertEqual(t.jobs, [])

    def test_after_terminal_acked_req_does_not_wait(self):
        rid = self.experiment(rule=False)
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        self.ok("req", "ack", rid, "--none", "--why", "nothing acts on this request")
        _c, out, _e = self.new("--after", rid)
        t = self.newest()
        self.assertNotEqual(t.status(), "waiting_req")
        self.assertEqual(len(t.jobs), 1, out)

    def test_release_skips_a_task_abandoned_meanwhile(self):
        rid = self.experiment(rule=False)
        self.new("--after", rid)
        t = self.newest()
        t.update(status="abandoned")
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        d = orchestrator.req_ack(rid, why="the Factory abandoned the waiting task before acking")
        self.assertEqual(d["released"], [])
        self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])
        self.assertEqual(t.data["status"], "abandoned")

    def finished_waiting(self):
        """An `--after` task whose REQ was then canceled (terminal), not acked yet."""
        rid = self.experiment(rule=False)
        self.new("--after", rid)
        t = self.newest()
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        return rid, t

    def test_release_on_ack_not_released_while_unacked(self):
        rid, t = self.finished_waiting()
        out = self.tick_out()
        self.assertNotIn(f"released task {t.id}", out)
        self.assertNotIn(f"started queued task {t.id}", out)
        from ccbridge import cli_watch
        lines = []
        cli_watch.watch(config.load(), rounds=2, interval=0, window=False, out=lines.append, sleep=lambda s: None)
        self.assertFalse(any(ln.startswith(orch_board.named(t.id)) for ln in lines), lines)
        self.assertTrue(any("req_done" in ln and "waiting tasks start after `req ack`" in ln for ln in lines), lines)
        code, _o, err = self.run_cli("task", "continue", t.id, "--no-window")
        self.assertEqual(code, 2, err)
        self.assertIn(f"req ack {rid}", err)
        with self.assertRaises(orchestrator.OrchestratorError):
            orchestrator.start_task(t, config.load(), window=False)
        self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])
        self.assertEqual(t.status(), "waiting_req")
        self.assertEqual(t.jobs, [])

    def test_release_on_ack_by_task_naming_the_waiting_task(self):
        rid, t = self.finished_waiting()
        t.append("spec.md", "\n## Round 2\nThe REQ was canceled: keep the current build.\n")     # the Factory writes the decision into the spec first
        out = self.ok("req", "ack", rid, "--task", t.id, "--why", "the waiting task acts on the decision")
        self.assertIn(f"task {t.id}", out)
        self.assertEqual(t.status(), "queued")
        self.assertEqual(store.read_req(rid)["ack"]["task"], t.id)
        out = self.tick_out()
        self.assertIn(f"started queued task {t.id}", out)
        self.assertEqual(len(t.jobs), 1)

    def test_release_on_ack_by_none(self):
        rid, t = self.finished_waiting()
        d = orchestrator.req_ack(rid, why="the waiting task continues on the old approach")
        self.assertEqual(d["released"], [f"released task {t.id}: {rid} canceled, acked (queued)"])
        self.assertEqual(t.status(), "queued")
        self.assertIn(f"started queued task {t.id}", self.tick_out())

    def test_release_on_ack_exactly_once(self):
        rid, t = self.finished_waiting()
        self.ok("req", "ack", rid, "--none", "--why", "the waiting task continues on the old approach")
        queued_ts = t.data["queued_ts"]
        self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])
        code, _o, err = self.run_cli("req", "ack", rid, "--task", t.id, "--why", "a second ack must be refused")
        self.assertEqual(code, 2, err)
        self.assertIn("already acked", err)
        out = self.tick_out()
        self.assertNotIn("released task", out)
        self.assertEqual(out.count(f"started queued task {t.id}"), 1)
        self.wait_ended(t)
        self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])
        self.assertEqual(len(t.jobs), 1)
        self.assertEqual(tasks.resolve(t.id).data["queued_ts"], queued_ts)

    def test_unknown_req_waiting_task_never_released_board_says_abandon(self):
        rid, t = self.finished_waiting()
        drop_req(rid, getattr(self, "db", None))                   # the REQ is deleted while the task waits for it
        for _ in range(2):
            out = self.tick_out()
            self.assertNotIn(f"released task {t.id}", out)
            self.assertNotIn("could not start", out)
        self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])
        self.assertEqual(tasks.resolve(t.id).data["status"], "waiting_req")
        self.assertEqual(t.jobs, [])
        _text, items = orchestrator.board_items(config.load())
        mine = [i for i in items if i["id"] == t.id]
        self.assertEqual(len(mine), 1, items)
        self.assertIn(f"{rid} is gone: `ccbridge task abandon {t.id} --why ...`", mine[0]["attention"])
        self.assertIn("create a new task if the work is still needed", mine[0]["attention"])
        self.ok("task", "abandon", t.id, "--why", "its REQ was deleted, the work is not needed")
        self.assertEqual(tasks.resolve(t.id).status(), "abandoned")

    def test_req_and_after_exclusive(self):
        rid = self.experiment()
        with self.assertRaises(SystemExit) as cm:       # argparse: mutually exclusive
            self.run_cli("task", "new", "--repo", self.repo, "--spec", self.spec, "--checklist", self.ck,
                         "--req", rid, "--after", rid)
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual([t for t in tasks.all_tasks() if t.data.get("req")], [])


class ReqTaskTests(EurekaBase):
    def test_refused_closed_req_no_rule_exhausted(self):
        rid = self.experiment(rule=False)
        code, _o, err = self.new("--req", rid, check=False)
        self.assertEqual(code, 2)
        self.assertIn("without a locked rule", err)
        self.ok("req", "rule", rid, "--file", self.file("rule.json", RULE))
        code, _o, err = self.new("--req", rid, "--worktree", "no", check=False)
        self.assertEqual(code, 2)
        self.assertIn("needs a worktree", err)
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        n = len(tasks.all_tasks())
        code, _o, err = self.new("--req", rid, check=False)
        self.assertEqual(code, 2)
        self.assertIn("needs an open REQ", err)
        rid2 = self.experiment(question="other?", budget_usd="0.4")
        self.new("--req", rid2)
        self.wait_ended(self.newest())
        code, _o, err = self.new("--req", rid2, check=False)
        self.assertEqual(code, 2)
        self.assertIn("budget of", err)
        self.assertEqual(len(tasks.all_tasks()), n + 2)       # the anchor task and the one --req task only

    def test_req_task_sets_worktree_link_and_take(self):
        rid = self.experiment()
        self.assertEqual(store.read_req(rid)["state"], "working")    # req rule takes a submitted REQ
        rid2 = self.experiment(question="second?", rule=False)
        self.new("--req", rid, "--set", "budget_sessions=2", "--set", "lighthouse=0")
        t = self.newest()
        self.assertEqual(t.data["req"], rid)
        self.assertTrue(t.data["worktree"])
        self.assertIn(t.id, store.read_req(rid)["tasks"])
        sets = self.init_sets(t.data["beacon_run"])
        for kv in ("experiment_mode=true", "budget_sessions=2", "budget_usd=20", "budget_tokens=0", "lighthouse=0"):
            self.assertIn(kv, sets)
        self.assertEqual(sum(s.startswith("budget_sessions=") for s in sets), 1)
        self.assertEqual(store.read_req(rid2)["state"], "submitted")
        # the first --req task of a submitted REQ takes it
        store.update_req(rid2, lambda d: d.update(kind="discovery"))
        self.new("--req", rid2)
        self.assertEqual(store.read_req(rid2)["state"], "working")

    def test_req_sets_min_of_given_and_remaining(self):
        r = {"id": "REQ-99", "budget": {"sessions": 3, "usd": 5.0}}
        with mock.patch.object(orch_reqtasks, "usage", return_value={"sessions": 1, "usd": 1.5}):
            self.assertEqual(orch_reqtasks.req_sets(r, ["budget_sessions=9", "budget_usd=2", "x=1"]),
                             ["x=1", "experiment_mode=true", "budget_sessions=2", "budget_usd=2", "budget_tokens=0"])
            self.assertEqual(orch_reqtasks.req_sets(r, ["budget_usd=50", "budget_tokens=7"]),
                             ["experiment_mode=true", "budget_sessions=2", "budget_usd=3.5", "budget_tokens=0"])

    def test_finish_refused_without_no_commit_nothing_changed(self):
        rid = self.experiment()
        self.new("--req", rid)
        t = self.newest()
        self.wait_ended(t)
        before = (json.dumps(t.data), sorted(os.listdir(t.data["workdir"])),
                  git("status", "--porcelain", cwd=t.data["workdir"]), git("log", "--oneline", cwd=self.repo))
        code, _o, err = self.run_cli("task", "finish", t.id)
        self.assertEqual(code, 2)
        self.assertIn("--no-commit", err)
        after = (json.dumps(t.data), sorted(os.listdir(t.data["workdir"])),
                 git("status", "--porcelain", cwd=t.data["workdir"]), git("log", "--oneline", cwd=self.repo))
        self.assertEqual(before, after)
        self.ok("task", "finish", t.id, "--no-commit")
        self.assertEqual(t.status(), "done")
        self.assertEqual(before[3], git("log", "--oneline", cwd=self.repo))

    def test_inconclusive_problem_is_settled_for_finish(self):
        rid = self.experiment()
        self.new("--req", rid)
        t = self.newest()
        self.wait_ended(t)
        sys.path.insert(0, str(Path(__file__).resolve().parent / "fake_beacon"))
        from beacon import ledger
        data = ledger.load(t.data["beacon_run"])
        data["problems"][0]["status"] = "inconclusive"
        ledger.save(t.data["beacon_run"], data)
        self.assertIn("inconclusive", orchestrator.SETTLED_EXTRA)
        self.ok("task", "finish", t.id, "--no-commit")

    def test_usage_budget_exhausted_refuses_new_task_and_continue(self):
        rid = self.experiment(budget_sessions="1")
        self.new("--req", rid)
        t = self.newest()
        self.wait_ended(t)
        self.assertEqual(orch_reqtasks.usage(rid), {"sessions": 1, "usd": 0.5})
        r = store.read_req(rid)
        self.assertTrue(orch_reqtasks.exhausted(r))
        self.assertEqual(orch_reqtasks.remaining(r)["sessions"], 0)
        code, _o, err = self.new("--req", rid, check=False)
        self.assertEqual(code, 2)
        self.assertIn("sessions 1/1", err)
        code, _o, err = self.run_cli("task", "continue", t.id, "--no-window")
        self.assertEqual(code, 2)
        self.assertIn("exhausted", err)
        self.assertEqual(len(t.jobs), 1)


class BaseTests(EurekaBase):
    def test_base_worktree_at_that_commit(self):
        first = git("rev-parse", "HEAD", cwd=self.repo).strip()
        (self.repo / "README.md").write_text("two\n")
        git("commit", "-qam", "two", cwd=self.repo)
        self.new("--base", first[:8])
        t = self.newest()
        self.assertTrue(t.data["worktree"])
        self.assertEqual(t.data["base_req_commit"], first)
        self.assertEqual(t.data["base_commit"], first)
        self.wait_ended(t)
        log = git("log", "--format=%H", cwd=t.data["workdir"]).split()
        self.assertEqual(log[0], first)
        self.assertEqual(len(log), 1)

    def test_base_refusals(self):
        n = len(tasks.all_tasks())
        code, _o, err = self.new("--base", "nope-not-a-commit", check=False)
        self.assertEqual(code, 2)
        self.assertIn("is not a commit", err)
        code, _o, err = self.new("--base", "HEAD", "--worktree", "no", check=False)
        self.assertEqual(code, 2)
        self.assertEqual(len(tasks.all_tasks()), n)


class LockOrderTests(EurekaBase):
    def test_start_refusal_under_start_lock_without_req_lock(self):
        """`start_refusal` runs inside the start lock (resources.lock) and takes no Eureka lock there; `link_task`'s
        req.lock is never taken while a task.lock or the start lock is held."""
        rid = self.experiment()
        held = {"start": False, "files": []}
        log = []
        real_lock, real_locked, real_refusal = resources.lock, jobs.locked, orch_reqtasks.start_refusal

        @contextlib.contextmanager
        def start_lock():
            with real_lock():
                held["start"] = True
                try:
                    yield
                finally:
                    held["start"] = False

        @contextlib.contextmanager
        def locked(path):
            name = Path(path).name
            log.append((name, held["start"], list(held["files"])))
            held["files"].append(name)
            try:
                with real_locked(path):
                    yield
            finally:
                held["files"].remove(name)

        def refusal(d):
            log.append(("start_refusal", held["start"], list(held["files"])))
            return real_refusal(d)
        with mock.patch.object(resources, "lock", start_lock), mock.patch.object(jobs, "locked", locked), \
                mock.patch.object(orch_reqtasks, "start_refusal", refusal):
            self.new("--req", rid)
        refusals = [e for e in log if e[0] == "start_refusal"]
        self.assertTrue(refusals)
        self.assertTrue(any(e[1] for e in refusals), log)              # the call under the start lock
        for name, start, files in log:
            if name in ("req.lock", "reqs.lock", "ids.lock", "goal.lock"):
                self.assertFalse(start, log)
                self.assertNotIn("task.lock", files, log)
        self.assertTrue(any(n == "req.lock" for n, _s, _f in log))      # link_task did take it (outside)


def _sessions(run, *events):
    """Session files 001.jsonl ... in a beacon run, one result event each."""
    d = Path(run) / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    n = len(list(d.glob("*.jsonl")))
    for i, ev in enumerate(events, n + 1):
        (d / f"{i:03d}.jsonl").write_text(json.dumps({"type": "system", "session_id": ev.get("session_id")}) + "\n"
                                          + json.dumps(dict({"type": "result"}, **ev)) + "\n")


class BudgetCounting(EurekaBase):
    """Review round 2: F01 (usage counted like beacon / the board), F02 (caps recomputed at every job start)."""

    def test_usage_skips_rate_limited_sessions_and_counts_a_resumed_one_once(self):
        rid = self.experiment(budget_sessions="3")
        run = self.tmp / "arm-run"
        tasks.new_task("arm", repo=os.path.realpath(self.repo), req=rid, beacon_run=str(run)).update(status="review")
        _sessions(run, {"session_id": "s1", "is_error": False, "total_cost_usd": 0.5},
                  {"session_id": "s1", "is_error": False, "total_cost_usd": 0.8},       # s1 resumed: running total
                  {"session_id": "s2", "is_error": True, "api_error_status": 429, "result": "rate_limit"},
                  {"session_id": "s3", "is_error": True, "result": "You've hit your usage limit · resets 5pm"})
        self.assertEqual(orch_reqtasks.usage(rid), {"sessions": 2, "usd": 0.8})
        self.assertFalse(orch_reqtasks.exhausted(store.read_req(rid)))
        _sessions(run, {"session_id": "s4", "is_error": False, "total_cost_usd": 0.1})
        self.assertTrue(orch_reqtasks.exhausted(store.read_req(rid)))

    def test_caps_recomputed_at_every_start_of_a_req_task(self):
        rid = self.experiment()                                     # budget 6 sessions / 20 usd
        self.new("--req", rid)
        a = self.newest()
        self.wait_ended(a)                                          # 1 session, 0.5 usd
        b, _ = orchestrator.create_task(dict(config.load(), max_parallel=0), str(self.repo), "arm b", "spec",
                                        "- [ ] P1 work\n", window=False, req=rid)
        self.assertEqual(b.status(), "queued")                      # created while 5 sessions were left
        _sessions(a.data["beacon_run"], *[{"session_id": f"x{i}", "total_cost_usd": 1.0} for i in range(3)])
        self.tick_out()                                             # a used 4 now: b starts with 2 left
        self.wait_ended(b)
        sets = self.init_sets(b.data["beacon_run"])
        self.assertIn("budget_sessions=2", sets)
        self.assertEqual(sum(s.startswith("budget_sessions=") for s in sets), 1)
        self.assertEqual(tasks.resolve(b.id).data["req_caps"]["sessions"], 2)
        # started again (what `task continue` runs): the run exists, so the caps go into its ledger config
        # (b's own session + the 1 left); the fake beacon's set_config knows no budget keys, hence the patch
        calls = []
        x0 = Path(a.data["beacon_run"]) / "sessions" / "002.jsonl"           # x0 went on: +3 usd, no new session
        x0.write_text(x0.read_text() + json.dumps({"type": "result", "session_id": "x0", "total_cost_usd": 4.0}) + "\n")
        with mock.patch.object(orch_base, "ledger_op", lambda cfg, t, op, **a: calls.append((t.id, op, a)) or {}):
            job, _lines = orchestrator.start_task(tasks.resolve(b.id), config.load(), window=False)
        self.assertIsNotNone(job)
        self.wait_ended(b)
        self.assertEqual(calls[0][:2], (b.id, "set_config"))
        # sessions: b's 1 + (6 - 5 used); usd: b's 0.5 + (20 - 0.5 - 0.5 - 3 x 1.0 - 3 more for x0)
        self.assertEqual(dict(calls[0][2]["pairs"]), {"budget_sessions": "2", "budget_usd": "13.5"})
        self.assertIn("budget_sessions=2, budget_usd=13.5", tasks.resolve(b.id).read("decisions.md"))
        self.assertEqual(tasks.resolve(b.id).data["req_caps"], {"sessions": 2, "usd": 13.5})
        code, _o, err = self.run_cli("task", "continue", b.id, "--no-window")   # 6 of 6 used now
        self.assertEqual(code, 2)
        self.assertIn("exhausted", err)

    def test_caps_leave_out_what_running_arms_still_hold(self):
        rid = self.experiment()                                     # budget 6 sessions / 20 usd
        real = os.path.realpath(self.repo)
        tasks.new_task("arm a", repo=real, req=rid, req_caps={"sessions": 4, "usd": 12.0})
        b = tasks.new_task("arm b", repo=real, req=rid, req_given={"budget_sessions": "9"})
        running = mock.Mock(**{"status.return_value": "running"})
        with mock.patch.object(tasks.Task, "last_job", mock.PropertyMock(return_value=running)):
            self.assertEqual(orch_reqtasks.start_caps(b, b.data), (2, "8"))
            tasks.new_task("arm c", repo=real, req=rid, req_caps={"sessions": 2, "usd": 1.0})
            with self.assertRaisesRegex(orchestrator.OrchestratorError, "held by its running tasks"):
                orch_reqtasks.start_caps(b, b.data)
        self.assertEqual(orch_reqtasks.start_caps(b, b.data), (6, "20"))   # nothing runs: the whole budget


class RefusalChangesNothing(EurekaBase):
    """`task new --req` refused for its budget (exhausted, or held by the REQ's running tasks: what `apply_caps`
    would raise at the start) leaves no task, no worktree and no REQ link behind."""

    def snapshot(self, rid):
        r = store.read_req(rid)
        wts = Path(config.expand(config.load()["worktrees_dir"]))
        return ({t.id for t in tasks.all_tasks()}, sorted(os.listdir(wts)) if wts.is_dir() else [],
                r.get("tasks"), r.get("state"), len(r.get("history") or []))

    def test_req_refusal_changes_nothing_held_budget(self):
        rid = self.experiment()                                     # budget 6 sessions / 20 usd
        a = tasks.new_task("arm a", repo=os.path.realpath(self.repo), req=rid, req_caps={"sessions": 6, "usd": 20.0})
        running = mock.Mock(**{"status.return_value": "running"})
        real_last = tasks.Task.last_job
        with mock.patch.object(tasks.Task, "last_job",
                               property(lambda s: running if s.id == a.id else real_last.fget(s))):
            before = self.snapshot(rid)
            code, _o, err = self.new("--req", rid, check=False)
            self.assertEqual(code, 2, err)
            self.assertIn("held by its running tasks", err)
            self.assertEqual(self.snapshot(rid), before)

    def test_req_refusal_changes_nothing_exhausted_budget(self):
        rid = self.experiment(budget_sessions="1")
        run = self.tmp / "arm-run"
        tasks.new_task("arm", repo=os.path.realpath(self.repo), req=rid, **{"beacon" + "_run": str(run)}).update(
            status="review")
        _sessions(run, {"session_id": "s1", "is_error": False, "total_cost_usd": 0.5})
        before = self.snapshot(rid)
        code, _o, err = self.new("--req", rid, check=False)
        self.assertEqual(code, 2, err)
        self.assertIn("exhausted", err)
        self.assertEqual(self.snapshot(rid), before)

    def test_req_refusal_changes_nothing_at_first_start(self):
        """Another `--req` task of the REQ starts between `on_create`'s check and the new task's first start:
        `apply_caps` refuses under the start lock; the task, its worktree, branch and the REQ link are rolled back."""
        rid = self.experiment()
        before = self.snapshot(rid)
        real = orch_reqtasks.start_caps
        calls = []

        def caps(t, d):
            calls.append(t)
            if t is None:
                return real(t, d)        # on_create's check passes ...
            raise orch_base.OrchestratorError(f"the budget of {rid} is used or held by its running tasks: no job start")
        with mock.patch.object(orch_reqtasks, "start_caps", side_effect=caps):
            code, _o, err = self.new("--req", rid, check=False)
        self.assertEqual(code, 2, err)
        self.assertIn("held by its running tasks", err)
        self.assertEqual(len(calls), 2)         # ... and the start's apply_caps refused
        self.assertEqual(self.snapshot(rid), before)
        self.assertEqual(git("branch", "--list", "ccbridge/*", cwd=self.repo).strip(), "")


class Untaken(EurekaBase):
    def test_req_untaken_item_signal_for_the_factory(self):
        rid = self.experiment(rule=False)
        doc = store.read_req(rid)
        doc["created"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 3600))   # now_iso format
        put_req(doc)
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True):
            items = [i for i in orch_reqtasks.eureka_items(config.load()) if i["id"] == rid]
            self.assertEqual(len(items), 1)
            self.assertIn("req:untaken", items[0]["signals"])
            self.assertIn("folder trust", items[0]["lines"]["req:untaken"])
            self.assertFalse(any("req:untaken" in i["signals"]
                                 for i in orch_reqtasks.eureka_items(config.load(), "eureka", self.repo)))


class AgeNowIso(unittest.TestCase):
    """`_age` reads `jobs.now_iso()`'s +HHMM offset (fromisoformat rejects it before python 3.11) and +HH:MM."""

    def test_age_now_iso_fresh_and_ten_minutes(self):
        self.assertAlmostEqual(orch_reqtasks._age(jobs.now_iso()), 0, delta=5)
        old = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 600))
        self.assertAlmostEqual(orch_reqtasks._age(old), 600, delta=5)
        colon = old[:-2] + ":" + old[-2:]
        self.assertAlmostEqual(orch_reqtasks._age(colon), 600, delta=5)
        self.assertEqual(orch_reqtasks._age(None), 0.0)
        self.assertEqual(orch_reqtasks._age("garbage"), 0.0)


class EurekaPaneForcesWorktree(EurekaBase):
    """A repo whose Eureka pane is listed (running, or opened and exited) never gets a checkout-mode task: the pane's
    cwd is the checkout and must never see a worker's wiring (`eureka_pane.decide_worktree`)."""

    def pane_listed(self, repo=None):
        from ccbridge import termsess, webterm
        d = termsess.pane_path(webterm.repo_key(os.path.realpath(repo or self.repo)), termsess.EUREKA_PANE)
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text('{"state": "exited"}')

    def test_eureka_pane_forces_worktree_auto(self):
        from ccbridge import orch_finish
        self.pane_listed()
        _c, out, _e = self.new()
        t = self.newest()
        self.assertTrue(t.data["worktree"])
        self.assertIn("Eureka pane of repo runs: worktree", out)
        self.assertEqual(t.data["worktree_reason"], "Eureka pane of repo runs: worktree")
        self.assertNotEqual(os.path.realpath(t.data["workdir"]), os.path.realpath(self.repo))
        self.wait_ended(t)
        self.assertTrue(orch_finish.is_wired(t.data["workdir"]))          # the worker's wiring went to the worktree
        self.assertFalse(orch_finish.is_wired(str(self.repo)))            # the checkout was never wired
        self.assertFalse((self.repo / ".claude").exists())

    def test_eureka_pane_forces_worktree_no_is_refused_and_changes_nothing(self):
        self.pane_listed()
        before = sorted(os.listdir(config.tasks_dir())) if config.tasks_dir().is_dir() else []
        code, out, err = self.new("--worktree", "no", check=False)
        self.assertEqual(code, 2, out + err)
        self.assertIn("Eureka pane of repo runs in the checkout", err)
        self.assertIsNone(self.newest())
        self.assertEqual(sorted(os.listdir(config.tasks_dir())) if config.tasks_dir().is_dir() else [], before)
        self.assertEqual(git("status", "--porcelain", cwd=self.repo).strip(), "")

    def test_eureka_pane_forces_worktree_refused_without_a_worktree(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.pane_listed(plain)
        code, out, err = self.run_cli("task", "new", "--repo", plain, "--spec", self.spec, "--checklist", self.ck,
                                      "--no-window")
        self.assertEqual(code, 2, out + err)
        self.assertIn("a worktree is needed", err)
        self.assertEqual(tasks.all_tasks(), [])
        self.assertEqual(os.listdir(plain), [])

    def test_eureka_pane_forces_worktree_not_without_pane(self):
        _c, out, _e = self.new()
        self.assertFalse(self.newest().data["worktree"])
        self.assertIn("works in the checkout", out)
        self.assertFalse((config.home() / "term").exists())                # the check created nothing
        self.wait_ended(self.newest())

    def test_eureka_pane_forces_worktree_decision_holds_the_guard_lock(self):
        """The decision and task.json's `worktree` are written under `eureka_pane.guard_lock()` (ensure_open's lock)."""
        import fcntl
        from ccbridge import eureka_pane
        seen, real_decide = [], eureka_pane.decide_worktree

        def decide(*a, **kw):
            fd = os.open(str(config.home() / "eureka_guard.lock"), os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("free")
            except OSError:
                seen.append("held")
            finally:
                os.close(fd)
            return real_decide(*a, **kw)
        with mock.patch.object(eureka_pane, "decide_worktree", decide):
            self.new("--worktree", "yes")
        self.assertEqual(seen, ["held"])
        self.assertTrue(self.newest().data["worktree"])
        self.wait_ended(self.newest())

    def bare(self, cwd):
        return self.run_cli("beacon", "--cwd", cwd, "--checklist", self.ck, "--no-window")

    def test_bare_beacon_refused_with_eureka_pane(self):
        """A bare job wires its --cwd, so it is refused (before any job or wiring exists) on the pane's checkout,
        also from a subdirectory of it."""
        self.pane_listed()
        inner = self.repo / "inner"
        inner.mkdir()
        before = git("status", "--porcelain", cwd=self.repo)
        for cwd in (self.repo, inner):
            code, out, err = self.bare(cwd)
            self.assertEqual(code, 2, out + err)
            self.assertIn("the Eureka pane of repo runs in the checkout", err)
            self.assertIn("ccbridge task new", err)
            self.assertIn("ccbridge eureka close", err)
        self.assertEqual(jobs.all_jobs(), [])
        self.assertFalse((self.repo / ".claude").exists())
        self.assertFalse((inner / ".claude").exists())
        self.assertEqual(git("status", "--porcelain", cwd=self.repo), before)

    def test_bare_beacon_refused_with_eureka_pane_opened_meanwhile(self):
        """The pane is listed after the first check: the check under the wiring's lock refuses and fails the job."""
        from ccbridge import eureka_guard
        with mock.patch.object(eureka_guard, "pane_listed", side_effect=[False, True]):
            code, out, err = self.bare(self.repo)
        self.assertEqual(code, 2, out + err)
        self.assertIn("Eureka pane", err)
        self.assertEqual([j.status() for j in jobs.all_jobs()], ["failed"])
        self.assertFalse((self.repo / ".claude").exists())

    def test_bare_beacon_refused_with_eureka_pane_lock_covers_the_wiring(self):
        """The wiring step runs while the guard lock that `ensure_open` takes is held."""
        import fcntl
        seen, real_run = [], orchestrator.run_steps

        def run_steps(job, steps, env, cwd):
            fd = os.open(str(config.home() / "eureka_guard.lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = "free"
            except OSError:
                held = "held"
            finally:
                os.close(fd)
            seen.extend((c[3], held) for c in steps)
            return real_run(job, steps, env, cwd)
        with mock.patch.object(orchestrator, "run_steps", run_steps):
            code, out, err = self.bare(self.repo)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(seen, [("init", "free"), ("setup-project", "held")])
        for job in jobs.all_jobs():
            self.run_cli("wait", job.id)


class KindTests(EurekaBase):
    """`task new --kind`, in the command (`ccbridge/task_kinds.py`)."""

    @staticmethod
    def fill(argv):
        return argv                 # as typed: `named` would add a kind

    def new(self, *more, check=True):
        return super().new("--model", "opus", "--model-why", "a test that needs a job", "--opus-for", "design", *more, check=check)

    def everything(self):
        """Every file a refusal could leave behind: folders, worktrees, plan links, the queue."""
        return sorted((str(p), p.stat().st_size) for p in self.home.rglob("*") if p.is_file() and p.suffix != ".lock"
                      and p.name != "config.json")

    def test_refused_leaves_nothing(self):
        rid = self.ok("req", "new", "--fast", "--repo", self.repo, "--title", "t", "--question", "How fast?", "--decision", "d").split()[0]
        before, trees = self.everything(), git("worktree", "list", cwd=self.repo)
        for more, says in (((), "--kind is missing"), (("--kind", "nonsense"), "there is no such kind"), (("--kind", "measure"), "--no-req"),
                           (("--kind", "compare", "--after", rid), "--no-req"), (("--kind", "measure", "--no-req", "short"), "--no-req"),
                           (("--kind", "build", "--no-req", "Ve chose the value already"), "--no-req")):
            code, _out, err = self.new(*more, check=False)
            self.assertEqual((code, self.newest()), (2, None), more)
            self.assertIn(says, err)
        self.assertEqual((self.everything(), git("worktree", "list", cwd=self.repo)), (before, trees))
        self.assertEqual(store.read_req(rid)["blocks"], [])

    def test_kind_is_stored_shown_and_only_hinted_at(self):
        why = "Ve chose the value, this only confirms it"
        _c, out, _e = self.new("--kind", "measure", "--no-req", why)
        t = self.newest()
        self.assertEqual((t.data["kind"], t.data["no_req"]), ("measure", why))
        self.assertNotIn("note: kind", out)
        self.assertIn(f"kind measure · no REQ: {why}", self.ok("task", "show", t.id))
        self.assertIn(" · measure", self.ok("board"))
        _c, out, _e = self.new("--kind", "build", "--title", "Compare two caches")
        self.assertIn("note: kind build, but its title or checklist says compare", out)
        self.assertEqual(self.newest().data["kind"], "build")

    def test_a_fast_req_runs_a_task_without_a_rule(self):
        rid = self.ok("req", "new", "--fast", "--repo", self.repo, "--title", "t", "--question", "How fast?", "--decision", "d").split()[0]
        self.ok("req", "take", rid)
        self.new("--req", rid)
        t = self.newest()
        self.assertEqual((t.data["req"], t.data["kind"], store.read_req(rid)["tasks"]), (rid, "measure", [t.id]))


if __name__ == "__main__":
    unittest.main()
