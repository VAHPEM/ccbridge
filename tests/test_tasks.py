# -*- coding: utf-8 -*-
"""Tasks end to end against the fake beacon: questions answered by the orchestrator, verification,
worktrees for a second task on the same repo, the queue, finish (teardown, commit, merge)."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from board_http import BoardConnection, allow_board  # noqa: E402
from model_args import TASK  # noqa: E402
from test_ccbridge import ROOT, Base  # noqa: E402

from ccbridge import tasks, termlaunch  # noqa: E402
from timing_gate.sitecustomize import mark_env, marks_in, slow_env  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=Setup", "-c", "user.email=setup@example.invalid", *args],
                          cwd=str(cwd), capture_output=True, text=True, check=True).stdout


class TaskBase(Base):
    def setUp(self):
        super().setUp()
        self.env.update(CCBRIDGE_WORKTREES_DIR=str(self.tmp / "wt"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "README.md").write_text("hello\n")
        (self.repo / ".gitignore").write_text(".env\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "init", cwd=self.repo)
        self.configure("git_name=Tester", "git_email=tester@example.invalid",
                       'commit_trailers=["Co-Authored-By: Claude <noreply@anthropic.com>"]')
        self.spec = self.tmp / "spec.md"
        self.spec.write_text("# Make work.txt\nGoal: the worker writes work.txt.\nVe answered: name = Ada.\n")
        self.ck = self.tmp / "ck.md"
        self.ck.write_text("# Make work.txt\n- [ ] P1 write work.txt\n")

    def only_new_task(self, before):
        """The task (or plan) that is not in `before`. Not "the latest": ids of one second sort by their title."""
        new = [t for t in tasks.all_tasks() if t.id not in before]
        self.assertEqual(len(new), 1, [t.id for t in new])
        return new[0]

    def graph(self, tid):
        """The run's graph as the board serves it."""
        c = BoardConnection(timeout=60)                   # the answer ends the wait, however loaded the machine
        try:
            c.request("GET", f"/api/run/{tid}.json")
            return json.loads(c.getresponse().read())
        finally:
            c.close()

    def new_task(self, repo=None, extra_env=None, *more):
        before = {t.id for t in tasks.all_tasks()}
        out = self.cc("task", "new", "--repo", str(repo or self.repo), "--spec", str(self.spec),
                      "--checklist", str(self.ck), *more, extra_env=extra_env).stdout
        return self.only_new_task(before), out

    SETTLING = ("ask", "pending", "propose")     # fake-beacon scenarios whose session ends by itself after its write
    HOLDS = ("FAKE_BEACON_WAIT_FILE", "FAKE_BEACON_PROPOSE_FILE", "FAKE_BEACON_AFTER_SAVE_HOLD", "FAKE_BEACON_SLEEP")

    def tick(self, wait=120, extra_env=None):
        """`tick --wait`; in a scenario whose session ends by itself (no hold seam), then also until no beacon job
        still runs: the tick wakes on the question / candidate / proposed problem, which beacon writes before its
        session ends, and the next command (`continue`, `finish`, `run` in the same checkout) needs the job ended."""
        p = self.cc("tick", "--rows", "--wait", str(wait), "--interval", "0.3", check=False, extra_env=extra_env)
        env = dict(self.env, **(extra_env or {}))
        if env.get("FAKE_BEACON_SCENARIO") in self.SETTLING and not any(env.get(k) for k in self.HOLDS):
            self.settle_all()
        return p

    def settle_all(self, within=120):
        """Until no beacon job of this test's home runs (each fake beacon session ends by itself)."""
        from ccbridge import jobs
        end = time.time() + within
        while time.time() < end:
            if not [j for j in jobs.active_jobs() if j.meta.get("kind") == "beacon"]:
                return
            time.sleep(0.05)
        self.fail(f"a beacon job still runs after {within} s")

    # --- a `tick --wait` in the background, observed through events instead of fixed sleeps ----------------------
    def start_tick(self, wait=120, extra_env=None, interval="0.2"):
        """Start `ccbridge tick --wait` -> the process; .baseline / .rounds: files that get a line when the tick has
        taken its baseline / finished a round (tick_items) without returning yet."""
        stem = self.tmp / f"tick-{time.monotonic_ns()}"
        base, rounds = Path(f"{stem}.baseline"), Path(f"{stem}.rounds")
        env = dict(self.env, **(extra_env or {}))
        env.update(mark_env([("ccbridge.cli_board", "_tick_baseline", base),
                             ("ccbridge.orchestrator", "tick_items", rounds)], str(ROOT)))
        p = subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "tick", "--wait", str(wait), "--interval", interval,
                              "--no-window"], env=env, cwd=str(self.tmp), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        p.baseline, p.rounds = base, rounds
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.communicate()))
        return p

    def wait_marks(self, p, path, n=1, within=120):
        """Until the tick's mark file `path` has n lines; fails if the tick ended first."""
        end = time.time() + within
        while marks_in(path) < n and p.poll() is None and time.time() < end:
            time.sleep(0.02)
        self.assertGreaterEqual(marks_in(path), n, f"tick ended (rc {p.poll()}) before mark {path.name} x{n}")

    def end_tick(self, p, within=200):
        out, err = p.communicate(timeout=within)
        return p.returncode, out + err

    def settle(self, t, within=120):
        """Until the task's job has ended (status no longer `running`) -> the task re-read. `tick --wait` returns as
        soon as the ledger holds a question or a candidate, which beacon writes before its session ends: a
        `continue` / `finish` right after the tick would see `running` on a loaded Mac."""
        end = time.time() + within
        while time.time() < end:
            cur = tasks.resolve(t.id)
            if cur.status() != "running":
                return cur
            time.sleep(0.05)
        self.fail(f"task {t.id} still running after {within} s")

    def ledger(self, t):
        return json.loads((Path(t.data["beacon_run"]) / "ledger.db").read_text())


class TestTaskFlow(TaskBase):
    def test_question_answer_continue_finish_in_checkout(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, out = self.new_task(extra_env=env)
        self.assertIn("works in the checkout", out)
        p = self.tick(extra_env=env)
        self.assertEqual(p.returncode, 0)
        self.assertIn("NEEDS YOU", p.stdout)
        self.assertIn("1 open question", p.stdout)
        self.assertIn("ctx 42k", p.stdout)
        self.settle(t)
        q = self.cc("questions", t.id).stdout
        self.assertIn("#1 [need_info] on P1: Which name?", q)
        self.cc("answer", t.id, "1", "Ada", "--why", "spec: Ve answered name = Ada")
        led = self.ledger(t)
        self.assertEqual(led["events"][-1]["actor"], "orchestrator")
        dec = t.read("decisions.md")
        self.assertIn("Q (need_info): Which name?", dec)
        self.assertIn("A: Ada", dec)
        self.assertIn("Why: spec: Ve answered name = Ada", dec)
        self.cc("task", "continue", t.id, extra_env=env)
        p = self.tick(extra_env=env)
        self.assertIn("all problems settled", p.stdout)
        self.assertEqual(t.status(), "review")
        self.assertTrue((self.repo / ".mcp.json").exists())          # beacon wired the checkout
        out = self.cc("task", "finish", t.id).stdout
        self.assertIn("committed", out)
        self.assertEqual(t.status(), "done")
        self.assertFalse((self.repo / ".mcp.json").exists())         # wiring removed
        self.assertFalse(list(self.repo.glob("*.beacon-bak")))       # and beacon's backups
        self.assertNotIn("beacon worker rules", (self.repo / "CLAUDE.md").read_text()
                         if (self.repo / "CLAUDE.md").exists() else "")
        log = git("log", "-1", "--format=%an <%ae>%n%B", cwd=self.repo)
        self.assertIn("Tester <tester@example.invalid>", log)
        self.assertIn("Make work.txt", log)
        self.assertIn("P1 write work.txt: done", log)
        self.assertIn("Co-Authored-By: Claude <noreply@anthropic.com>", log)
        self.assertIn("with Ada", git("show", "HEAD:work.txt", cwd=self.repo))
        self.assertEqual(git("status", "--porcelain", cwd=self.repo).strip(), "")

    def test_append_prompt_carries_the_spec(self):
        extra = self.tmp / "extra.txt"
        t, _ = self.new_task(extra_env={"FAKE_BEACON_EXTRA_LOG": str(extra)})
        self.tick()
        text = extra.read_text()
        self.assertIn(f"Task {t.id}", text)
        self.assertIn("# Task specification", text)
        self.assertIn("Ve answered: name = Ada.", text)

    def test_verification_reject_then_accept(self):
        env = {"FAKE_BEACON_SCENARIO": "pending"}
        t, _ = self.new_task(extra_env=env)
        p = self.tick(extra_env=env)
        self.assertIn("1 candidate(s) to verify", p.stdout)
        self.assertIn("candidate: the answer is 42", self.cc("questions", t.id).stdout)
        self.settle(t)
        self.cc("verify", t.id, "P1", "--reject", "wrong format", "--why", "spec wants a sentence")
        self.assertEqual(self.ledger(t)["problems"][0]["status"], "in_progress")
        self.cc("task", "continue", t.id, extra_env=env)
        self.tick(extra_env=env)
        self.settle(t)
        self.cc("verify", t.id, "P1", "--accept", "--why", "checked it myself")
        self.assertEqual(self.ledger(t)["problems"][0]["status"], "done")
        self.assertIn("reject P1", t.read("decisions.md"))
        p = self.cc("task", "continue", t.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("nothing left for the worker", p.stderr)
        self.cc("task", "finish", t.id)
        self.assertEqual(t.status(), "done")

    def test_continue_refused_until_the_question_is_answered(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        self.settle(t)
        p = self.cc("task", "continue", t.id, check=False, extra_env=env)
        self.assertEqual(p.returncode, 2)
        self.assertIn("answer #1 first", p.stderr)

    def test_continue_refused_when_every_open_problem_is_blocked(self):
        env = {"FAKE_BEACON_SCENARIO": "blocked"}
        t, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        self.settle(t)
        p = self.cc("task", "continue", t.id, "--note", "go", check=False, extra_env=env)
        self.assertEqual(p.returncode, 2)
        self.assertIn(f"`ccbridge reopen {t.id} P1 ", p.stderr)
        self.assertEqual((len(t.data["jobs"]), t.data.get("pending_note")), (1, None))
        t.update(status="queued", queued_reason="waits")        # blocked while it waited: it leaves the queue, tried once
        said = [self.cc("tick", "--no-window", extra_env=env).stdout for _ in range(2)]
        self.assertEqual([f"could not start {t.id}" in x for x in said], [True, False], said)
        self.assertEqual((len(t.data["jobs"]), t.data["status"]), (1, "active"))
        self.cc("reopen", t.id, "P1", "--note", "try again", "--why", "it can go on")
        self.cc("task", "continue", t.id, extra_env=env)
        self.assertEqual(len(t.data["jobs"]), 2)

    def test_dirty_checkout_changes_are_never_committed_with_the_task(self):
        (self.repo / "mine.txt").write_text("Ve's own work in progress\n")
        t, out = self.new_task(None, None, "--worktree", "no")
        self.assertIn("works in the checkout", out)
        self.tick()
        out = self.cc("task", "finish", t.id).stdout
        self.assertIn("left uncommitted", out)
        self.assertEqual(git("rev-list", "--count", "HEAD", cwd=self.repo).strip(), "1")
        self.assertTrue((self.repo / "mine.txt").exists())

    def test_finish_refuses_open_problems(self):
        t, _ = self.new_task(extra_env={"FAKE_BEACON_SCENARIO": "ask"})
        self.tick(extra_env={"FAKE_BEACON_SCENARIO": "ask"})
        self.settle(t)
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("problems not done: P1 blocked", p.stderr)


class TestUnderLoad(TaskBase):
    """The loaded-Mac window made deterministic: beacon has written the question / candidate to the ledger, so
    `tick --wait` returns, but its session has not ended yet (FAKE_BEACON_AFTER_SAVE_HOLD keeps it there until the
    test releases it). Without `settle` the `continue` / `finish` meets `running`."""

    def held(self, scenario):
        """The tick takes its baseline before beacon writes the question / candidate (a loaded Mac: the job's start
        is slow), so that write is what wakes the tick, while the job still runs after it."""
        go, hold = self.tmp / f"go-{scenario}", self.tmp / f"after-save-{scenario}"
        env = {"FAKE_BEACON_SCENARIO": scenario, "FAKE_BEACON_WAIT_FILE": str(go),
               "FAKE_BEACON_AFTER_SAVE_HOLD": str(hold)}
        t, _ = self.new_task(extra_env=env)
        p = self.start_tick(wait=60, extra_env=env)
        self.wait_marks(p, p.baseline)                                # the event: the tick's baseline is taken
        go.write_text("go\n")                                        # now beacon writes the ledger
        rc, out = self.end_tick(p)
        self.assertEqual(rc, 0, out)
        self.assertIn("NEEDS YOU", out)
        self.wait_text(Path(str(hold) + ".waiting"), "")              # the job sits after the write
        self.assertEqual(tasks.resolve(t.id).status(), "running")     # the window the race lived in
        return t, hold, {"FAKE_BEACON_SCENARIO": scenario}

    def test_under_load_continue_refused_until_the_question_is_answered(self):
        t, hold, env = self.held("ask")
        early = self.cc("task", "continue", t.id, check=False, extra_env=env)
        self.assertIn(f"task {t.id} is running", early.stderr)          # what the old test saw under load
        hold.write_text("go\n")
        self.settle(t)
        p = self.cc("task", "continue", t.id, check=False, extra_env=env)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("answer #1 first", p.stderr)

    def test_under_load_finish_refuses_open_problems(self):
        t, hold, _ = self.held("ask")
        hold.write_text("go\n")
        self.settle(t)
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("problems not done: P1 blocked", p.stderr)

    def test_under_load_verify_then_continue_after_a_candidate(self):
        t, hold, env = self.held("pending")
        hold.write_text("go\n")
        self.settle(t)
        self.cc("verify", t.id, "P1", "--reject", "wrong format", "--why", "spec wants a sentence")
        self.cc("task", "continue", t.id, extra_env=env)
        self.assertEqual(self.settle(t).status(), "needs_orchestrator")


class TestParallel(TaskBase):
    def test_second_task_on_same_repo_gets_a_worktree_and_merges(self):
        (self.repo / ".env").write_text("SECRET=1\n")
        a, _ = self.new_task()
        self.tick()
        self.assertEqual(a.status(), "review")
        b, out = self.new_task(extra_env={"FAKE_BEACON_FILE": "b.txt"})
        self.assertIn("worktree", out)
        self.assertIn(f"task {a.id} is open on the same repo", out)
        wt = Path(b.data["workdir"])
        self.assertTrue(wt.is_dir() and wt != self.repo)
        self.assertTrue((wt / ".env").is_symlink())
        self.assertEqual(b.data["branch"], f"ccbridge/{b.id}")
        self.tick()
        self.assertTrue((wt / "b.txt").exists())
        self.assertFalse((self.repo / "b.txt").exists())          # isolated until the merge
        self.cc("task", "finish", a.id)
        out = self.cc("task", "finish", b.id).stdout
        self.assertIn("merged", out)
        self.assertTrue((self.repo / "b.txt").exists())
        self.assertFalse(wt.exists())
        files = git("ls-tree", "-r", "--name-only", "HEAD", cwd=self.repo).split()
        self.assertIn("b.txt", files)
        self.assertIn("work.txt", files)
        self.assertNotIn(".env", files)
        self.assertNotIn(".mcp.json", files)
        self.assertNotIn(f"ccbridge/{b.id}", git("branch", cwd=self.repo))

    def test_merge_refused_on_dirty_checkout_keeps_branch(self):
        a, _ = self.new_task()
        self.tick()
        b, _ = self.new_task(extra_env={"FAKE_BEACON_FILE": "b.txt"})
        self.tick()
        (self.repo / "README.md").write_text("Ve is editing\n")
        wt = Path(b.data["workdir"])
        p = self.cc("task", "finish", b.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("uncommitted change", p.stderr)
        self.assertIn("Nothing was changed", p.stderr)
        self.assertIn(f"ccbridge/{b.id}", git("branch", cwd=self.repo))
        self.assertNotEqual(b.status(), "done")
        self.assertTrue((wt / ".mcp.json").exists())                      # untouched: still wired
        self.assertEqual(git("rev-list", "--count", f"ccbridge/{b.id}", cwd=self.repo).strip(), "1")  # no commit
        (self.repo / "README.md").write_text("hello\n")                  # Ve's edit undone
        out = self.cc("task", "finish", b.id).stdout
        self.assertIn("fast-forwarded main", out)
        self.assertTrue((self.repo / "b.txt").exists())

    def test_continue_relinks_untracked_essentials(self):
        (self.repo / ".env").write_text("SECRET=1\n")
        a, _ = self.new_task()
        self.tick()
        env = {"FAKE_BEACON_SCENARIO": "ask", "FAKE_BEACON_FILE": "b.txt"}
        b, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        wt = Path(b.data["workdir"])
        os.unlink(wt / ".env")
        self.cc("answer", b.id, "1", "Ada", "--why", "spec")
        self.cc("task", "continue", b.id, extra_env=env)
        self.assertTrue((wt / ".env").is_symlink())
        self.tick(extra_env=env)

    def test_queue_when_slots_are_full(self):
        self._queue_when_slots_are_full()

    def test_load_robust_queue_slow_second_start(self):
        # a loaded machine: b's `task new` takes 3.5 s to start, longer than a's old fixed 3 s run
        self._queue_when_slots_are_full(b_env=slow_env(3.5, str(ROOT)))

    def _queue_when_slots_are_full(self, b_env=None):
        other = self.tmp / "other"
        other.mkdir()
        env = {"CCBRIDGE_MAX_PARALLEL": "1"}
        go = self.tmp / "a-may-end"          # a holds the only slot until the test lets it end (not a 3 s sleep)
        a, _ = self.new_task(extra_env=dict(env, FAKE_BEACON_WAIT_FILE=str(go)))
        b, out = self.new_task(repo=other, extra_env=dict(env, **(b_env or {})))
        self.assertIn("queued", out)
        self.assertEqual(b.status(), "queued")
        self.cc("tick", check=False, extra_env=env)                  # a still runs: b stays queued
        self.assertEqual(b.status(), "queued")
        go.write_text("go\n")
        b_go = self.tmp / "b-may-end"        # b, once started, runs until released: seen running however slow
        deadline = time.time() + 120
        while b.status() == "queued" and time.time() < deadline:
            self.cc("tick", check=False, extra_env=dict(env, FAKE_BEACON_WAIT_FILE=str(b_go)))
            time.sleep(0.1)
        self.assertEqual(b.status(), "running")
        b_go.write_text("go\n")
        self.cc("wait", b.last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        self.tick(extra_env=env)
        self.assertEqual(a.status(), "review")
        self.assertEqual(b.status(), "review")


class TestPlans(TaskBase):
    def test_plan_tracks_the_orchestrators_own_work_and_serves_the_graph(self):
        allow_board(self.addCleanup, self.home, self.env)
        ck = self.tmp / "plan.md"
        ck.write_text("# My plan\n- [ ] P1 check the VMs\n- [ ] P2 write the report\n")
        out = self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo)).stdout
        t = tasks.resolve()
        self.assertEqual(t.status(), "plan")
        url = t.data["graph_url"]            # the command that shows the plan
        self.assertIn(f"run board: {url}", out)
        self.assertEqual(url, f"ccbridge app open {t.id}")
        end = time.time() + 60               # the graph server `plan new` started may still be coming up (loaded Mac)
        while True:
            try:
                graph = self.graph(t.id)
                break
            except OSError:
                if time.time() > end:
                    raise
                time.sleep(0.1)
        self.assertIn({"id": "P1", "kind": "problem", "status": "todo", "title": "P1 check the VMs"}, graph["nodes"])
        nid = self.cc("plan", "add", t.id, "P1", "ssh run_cmd on both hosts").stdout.split()[-1]
        self.cc("plan", "start", t.id, nid)
        self.assertIn("evidence #1", self.cc("plan", "evidence", t.id, nid, "both answered",
                                             "--content", "kali ok / windows ok").stdout)
        self.cc("plan", "close", t.id, nid, "done", "--evidence", "1")
        p = self.cc("plan", "propose", t.id, "P1", "both VMs answer", "--evidence", "1",
                    extra_env={"FAKE_VERIFY": "pass"})
        self.assertIn("P1: done", p.stdout)
        p = self.cc("plan", "propose", t.id, "P2", "report written", "--evidence", "1")
        self.assertIn("P2: pending_verification", p.stdout)
        self.assertIn("1 candidate(s) to verify", self.cc("board").stdout)
        self.cc("verify", t.id, "P2", "--accept", "--why", "read the report")
        self.assertIn("plan complete", self.cc("board").stdout)
        graph = self.graph(t.id)
        self.assertIn({"id": "P2", "kind": "problem", "status": "done", "title": "P2 write the report"},
                      graph["nodes"])                      # the graph was rewritten after each write
        led = self.ledger(t)
        self.assertTrue(all(ev["actor"] == "orchestrator" for ev in led["events"]))
        out = self.cc("task", "finish", t.id).stdout
        self.assertIn("plan: nothing to commit", out)
        self.assertEqual(git("rev-list", "--count", "HEAD", cwd=self.repo).strip(), "1")

    def test_runs_get_no_model_budgets_and_no_api_keys(self):
        self.new_task(extra_env={"BEACON_API_KEY": "sk-should-vanish", "ANTHROPIC_API_KEY": "sk-also"})
        self.tick()
        init = [json.loads(x) for x in self.beacon_log.read_text().splitlines() if '"init"' in x][0]
        for key in ("max_lighthouse_calls=0", "max_decider_calls=0", "max_classifier_calls=0", "max_followup_calls=0"):
            self.assertIn(key, init)
        from ccbridge.runner import child_env
        os.environ["BEACON_API_KEY"] = "x"
        try:
            self.assertNotIn("BEACON_API_KEY", child_env())
        finally:
            del os.environ["BEACON_API_KEY"]


    def test_watch_does_not_hand_beacon_home_to_claude_and_its_mcp_servers(self):
        env_log = self.tmp / "watch-env.json"
        env = {"FAKE_BEACON_ENV": str(env_log), "PYTHONPATH": f"{ROOT}{os.pathsep}/opt/keep"}
        self.new_task(extra_env=env)
        self.tick(extra_env=env)
        seen = json.loads(env_log.read_text())
        self.assertEqual(seen["PYTHONPATH"], "/opt/keep")          # Ve's own entries stay, beacon_home does not
        self.assertEqual(seen["argv"][0], "watch")                  # the bootstrap hands beacon its arguments
        meta = json.loads(next(self.home.glob("jobs/*/meta.json")).read_text())
        self.assertIn("<beacon bootstrap>", meta["command"])

    def test_child_env_strips_session_markers_of_a_pane_from_task_new(self):
        """`task new` from an orchestrator pane (CLAUDECODE set): the `beacon watch` job sees no marker of the pane's
        session. The pane's ancestry check is stubbed in the CLI process only (the real one: test_term_pane_exemption)."""
        env_log = self.tmp / "watch-env.json"
        pane = dict.fromkeys(termlaunch.SESSION_MARKERS, "pane")
        env = dict(self.env, FAKE_BEACON_ENV=str(env_log), **pane)
        env["CLAUDE_CONFIG_DIR"] = str(self.tmp / "cfg")
        boot = ("import sys; from ccbridge import cli, orch_base; orch_base._orchestrator_pane = lambda: True; "
                "sys.exit(cli.main(sys.argv[1:]))")
        p = subprocess.run([*DETACH, sys.executable, "-c", boot, "task", "new", *TASK, "--repo", str(self.repo), "--spec",
                            str(self.spec), "--checklist", str(self.ck)], capture_output=True, text=True, env=env,
                           cwd=str(self.tmp), timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.tick()
        seen = json.loads(env_log.read_text())["names"]
        self.assertEqual(sorted(set(seen) & set(pane)), [])
        self.assertIn("CLAUDE_CONFIG_DIR", seen)


class TestLifecycleFixes(TaskBase):
    def test_abandon_removes_beacon_wiring_from_the_checkout(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, out = self.new_task(extra_env=env)
        self.assertIn("works in the checkout", out)
        self.tick(extra_env=env)
        self.assertTrue((self.repo / ".mcp.json").exists())
        out = self.cc("task", "abandon", t.id, "--why", "Ve changed his mind").stdout
        self.assertIn("beacon wiring removed", out)
        self.assertFalse((self.repo / ".mcp.json").exists())
        self.assertFalse(list(self.repo.glob("*.beacon-bak")))
        self.assertEqual(t.status(), "abandoned")

    def _lose_workdir(self, worktree_mode):
        """A wired task whose working folder is then deleted (as when it was a test's temporary folder)."""
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, _ = self.new_task(None, env, "--worktree", worktree_mode)
        self.tick(extra_env=env)
        self.assertTrue(t.data["wired"])
        shutil.rmtree(t.data["workdir"])
        return t

    def _end_without_workdir(self, t, *argv):
        p = self.cc("task", *argv, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn(f"working folder {t.data['workdir']} is gone: nothing was removed there", p.stdout)
        self.assertNotIn("beacon wiring removed", p.stdout)
        self.assertNotIn("work kept in worktree", p.stdout)
        self.assertFalse(os.path.exists(t.data["workdir"]))
        return p.stdout

    def test_abandon_missing_workdir_of_a_worktree_task(self):
        t = self._lose_workdir("yes")
        before = git("for-each-ref", cwd=self.repo), git("status", "--porcelain", cwd=self.repo)
        out = self._end_without_workdir(t, "abandon", t.id, "--why", "its folder was deleted")
        self.assertIn(f"work on branch {t.data['branch']} not touched", out)
        self.assertEqual((git("for-each-ref", cwd=self.repo), git("status", "--porcelain", cwd=self.repo)), before)
        self.assertEqual(t.status(), "abandoned")
        self.assertIn(f"task abandon {t.id}", t.read("decisions.md"))

    def test_abandon_missing_workdir_of_a_checkout_task(self):
        t = self._lose_workdir("no")
        self._end_without_workdir(t, "abandon", t.id, "--why", "its folder was deleted")
        self.assertEqual(t.status(), "abandoned")

    def test_abandon_missing_workdir_finish_no_commit_of_a_worktree_task(self):
        t = self._lose_workdir("yes")
        self._end_without_workdir(t, "finish", t.id, "--no-commit", "--force")
        self.assertEqual(t.status(), "done")

    def test_abandon_missing_workdir_finish_no_commit_of_a_checkout_task(self):
        t = self._lose_workdir("no")
        self._end_without_workdir(t, "finish", t.id, "--no-commit", "--force")
        self.assertEqual(t.status(), "done")

    def test_abandon_finished_task_refused(self):
        """A finished task is merged: abandoning it would rewrite a merged task's record."""
        t, _ = self.new_task(None, None, "--worktree", "no")
        self.tick()
        self.cc("task", "finish", t.id)
        self.assertEqual(t.status(), "done")
        p = self.cc("task", "abandon", t.id, "--why", "too late to change my mind", check=False)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("a finished task cannot be abandoned", p.stderr)
        self.assertEqual(tasks.resolve(t.id).status(), "done")
        self.assertNotIn("abandoned_why", tasks.resolve(t.id).data)

    def test_an_open_plan_does_not_push_a_task_into_a_worktree(self):
        ck = self.tmp / "plan.md"
        ck.write_text("# plan\n- [ ] P1 something\n")
        self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo))
        _, out = self.new_task()
        self.assertIn("works in the checkout", out)


class TestGuards(TaskBase):
    def test_orchestrator_commands_refused_inside_a_worker(self):
        t, _ = self.new_task(extra_env={"FAKE_BEACON_SCENARIO": "ask"})
        self.tick(extra_env={"FAKE_BEACON_SCENARIO": "ask"})
        for var in ("BEACON_RUN", "CLAUDECODE"):
            p = self.cc("answer", t.id, "1", "x", "--why", "y", check=False, extra_env={var: "1"})
            self.assertEqual(p.returncode, 2)
            self.assertIn("refused", p.stderr)

    def test_config_init_and_set(self):
        cfgp = self.home / "config.json"
        cfgp.unlink()                             # setUp's `configure` wrote it; here the command itself does
        self.cc("config", "git_name=Tester")
        self.assertTrue(cfgp.exists())
        data = json.loads(cfgp.read_text())
        self.assertEqual(data["git_name"], "Tester")
        self.assertEqual(data["max_parallel"], 3)
        self.cc("config", "max_parallel=2")
        self.assertEqual(json.loads(cfgp.read_text())["max_parallel"], 2)
        p = self.cc("config", "nope=1", check=False)
        self.assertEqual(p.returncode, 2)

    def test_one_job_per_working_tree(self):
        self.cc("run", "--cwd", str(self.repo), "--prompt", "long SLEEP30")
        p = self.cc("run", "--cwd", str(self.repo), "--prompt", "again", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("one job per working tree", p.stderr)
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--worktree", "no", check=False)
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
