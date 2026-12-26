# -*- coding: utf-8 -*-
"""G-11 C: REQ-16's automations. The automatic round (`orch_auto`: a settled review applied, an implementer whose only
next step is continue continued), the merge queue's 3-way step, the verify lint at `task new` (`orch_vlint`), the
worker contract against needless proposals, the logged continue with its trigger (`orch_trigger`), the pre-review
snapshot (`review_snap`). Against the fake beacon. Every test name contains `g11c` and its item's keyword."""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase, finding, write_review  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import config, contract, mergeq_patch, orch_auto, orch_trigger, review_check, tasks  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12

AUTO_ON = 'auto_round={"repo": true}'
ASK = {"FAKE_BEACON_SCENARIO": "ask"}


def continues(t):
    """The decisions.md `continue` entries' body lines."""
    text = tasks.resolve(t.id).read("decisions.md")
    return re.findall(r"(?m)^## \S+ · continue \S+\n(.*)$", text)


class G11CBase(ReviewBase):
    def auto_on(self, grace=0):
        self.cc("config", AUTO_ON, f"auto_round_grace={grace}")

    def answered(self, extra=None):
        """A task whose first job asked question #1 (P1 blocked), the question answered: only `continue` is left."""
        env = dict(ASK, **(extra or {}))
        t, _ = self.new_task(None, env)
        self.tick(extra_env=env)
        t = self.settle(t)
        self.cc("answer", t.id, "1", "Ada", "--why", "spec: Ve answered name = Ada", extra_env=env)
        return tasks.resolve(t.id)

    def jobs_of(self, t):
        return len(tasks.resolve(t.id).data.get("jobs") or [])

    def inproc(self):
        return mock.patch.dict(os.environ, self.env)


def leave_special(folder):
    """A test board's `run/board.sock`, a FIFO and, beside them, a file and a link to the socket."""
    (folder / "run").mkdir(parents=True)
    old = os.getcwd()
    os.chdir(folder / "run")                     # a socket's path has at most 107 bytes
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.bind("board.sock")
        os.mkfifo("pipe")
        os.symlink("board.sock", "link")
        Path("board.json").write_text("{}")
    finally:
        os.chdir(old)


# --- (a)(ii) auto continue ----------------------------------------------------------------------------------------
class TestAutoContinue(G11CBase):
    def test_g11c_auto_continue_after_the_grace_once_and_logged(self):
        t = self.answered()
        self.auto_on(grace=3600)
        out = self.cc("tick", extra_env=ASK).stdout
        self.assertNotIn("auto: continued", out)                 # inside the grace: untouched
        self.assertEqual(self.jobs_of(t), 1)
        self.cc("config", "auto_round_grace=0")
        out = self.cc("tick", extra_env=ASK).stdout
        self.assertIn(f"auto: continued {t.id} (trigger answer #1", out)
        self.assertEqual(self.jobs_of(t), 2)
        self.settle(t)
        self.cc("tick", extra_env=ASK)                          # the job end handled once: never again
        self.assertEqual(self.jobs_of(t), 2)
        (line,) = continues(t)
        self.assertRegex(line, r"^trigger=answer #1; mode=auto; job_end_s=\d+; trigger_s=\d+; pane=-$")
        self.assertEqual(tasks.resolve(t.id).data[orch_auto.CONTINUE_CLAIM]["job"],
                         tasks.resolve(t.id).data["jobs"][0])

    def test_g11c_auto_continue_off_by_default_and_per_repo(self):
        t = self.answered()
        self.cc("config", "auto_round_grace=0")
        self.assertNotIn("auto:", self.cc("tick", extra_env=ASK).stdout)       # no auto_round at all
        self.cc("config", 'auto_round={"other-repo": true}')
        self.assertNotIn("auto:", self.cc("tick", extra_env=ASK).stdout)       # on for another repo only
        self.assertEqual(self.jobs_of(t), 1)
        self.assertEqual(continues(t), [])

    def test_g11c_auto_continue_untouched_with_candidate_proposal_or_needs_ve(self):
        self.auto_on()
        # a pending candidate (and a workable problem the orchestrator added since): never accepted, never continued
        env = {"FAKE_BEACON_SCENARIO": "pending"}
        a, _ = self.new_task(None, env)
        self.tick(extra_env=env)
        a = self.settle(a)
        self.add(a, "a second check of the output", "--verify", "false", extra_env=env)
        # a proposed problem waits for the orchestrator
        env_p = {"FAKE_BEACON_SCENARIO": "propose"}
        b, _ = self.new_task(None, env_p, "--worktree", "yes")
        self.tick(extra_env=env_p)
        b = self.settle(b)
        self.add(b, "a third check of the output", "--verify", "false", extra_env=env_p)
        # needs_ve
        c = self.answered()
        self.cc("task", "ask-ve", c.id, "Which licence do we ship?")
        out = self.cc("tick", extra_env=env).stdout
        self.assertNotIn("auto: continued", out)
        for t in (a, b, c):
            self.assertEqual(self.jobs_of(t), 1, t.id)
            self.assertEqual(continues(t), [])
        self.assertEqual(self.prob(a, "P1")["status"], "pending_verification")     # C4: verify stays the orchestrator's

    def test_g11c_auto_continue_untouched_after_usage_limit_stall_or_failure(self):
        self.auto_on()
        env = {"FAKE_BEACON_SCENARIO": "usage_limit"}
        t, _ = self.new_task(None, env)
        self.tick(extra_env=env)
        t = self.settle(t)
        self.add(t, "a second check of the output", "--verify", "false", extra_env=env)
        self.assertNotIn("auto: continued", self.cc("tick", extra_env=env).stdout)
        self.assertEqual(self.jobs_of(t), 1)
        with self.inproc():                     # a stall, a failure, a held / plan / Eureka task: the same refusal
            cfg = config.load()
            u = self.answered()
            self.assertIsNotNone(orch_auto.continue_ready(cfg, tasks.resolve(u.id)))
            for change in ({"req": "REQ-1"}, {"status": tasks.HELD}, {"needs_ve": {"question": "x"}},
                           {"error": "boom"}, {"race_lost_to": "x"}):
                tasks.resolve(u.id).update(**change)
                self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(u.id)), change)
                tasks.resolve(u.id).update(lambda d, c=change: [d.pop(k, None) for k in c])
            self.assertIsNotNone(orch_auto.continue_ready(cfg, tasks.resolve(u.id)))
            j = tasks.resolve(u.id).last_job
            for why in ("gate_soft_budget", "gate_lighthouse_exhausted", "usage_limit"):
                with mock.patch.object(type(j), "result", new_callable=mock.PropertyMock, return_value={"why": why}):
                    self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(u.id)), why)
            for st in ("failed", "stopped", "lost"):
                with mock.patch.object(type(j), "status", return_value=st):
                    self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(u.id)), st)
            # inside the grace measured from the LAST decision (the orchestrator between two ops)
            cfg["auto_round_grace"] = 60
            tasks.resolve(u.id).log_decision("hold", u.id, "holds: (none)", "between two ops")
            self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(u.id)))
            self.assertIsNotNone(orch_auto.continue_ready(cfg, tasks.resolve(u.id), now=time.time() + 61))

    def test_g11c_auto_continue_none_during_a_usage_limit_wait(self):
        t = self.answered()
        self.auto_on()
        wall = [{"id": "other-task", "usage": {"until": time.time() + 3600, "when": "4pm"}}]
        with self.inproc(), mock.patch("ccbridge.orch_board.usage_waits", return_value=wall):
            cfg = config.load()
            self.assertIsNotNone(orch_auto.continue_ready(cfg, tasks.resolve(t.id)))     # ready, but the wall holds it
            self.assertEqual(orch_auto.auto_round(cfg, window=False), ([], []))
        self.assertEqual(self.jobs_of(t), 1)
        self.assertNotIn(orch_auto.CONTINUE_CLAIM, tasks.resolve(t.id).data)
        self.assertIn(f"auto: continued {t.id}", self.cc("tick", extra_env=ASK).stdout)    # the wall gone: continued

    def test_g11c_auto_continue_two_concurrent_ticks_continue_once(self):
        t = self.answered()
        self.auto_on()
        env = dict(self.env, **ASK)
        ps = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "tick", "--no-window"], env=env, cwd=str(self.tmp),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(3)]
        outs = [p.communicate(timeout=120)[0] for p in ps]
        self.assertEqual(sum(o.count(f"auto: continued {t.id}") for o in outs), 1, outs)
        self.assertEqual(self.jobs_of(t), 2)
        self.settle(t)
        self.assertEqual(len(continues(t)), 1)
        # a manual continue meanwhile: the claim names the job end, so the auto round never continues it again
        p = self.cc("task", "continue", t.id, check=False, extra_env=ASK)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)     # nothing left for the worker: refused, no log
        self.assertEqual(len(continues(t)), 1)

    def test_g11c_auto_continue_a_manual_continue_claims_the_job_end(self):
        t = self.answered()
        self.auto_on()
        with self.inproc():
            cfg = config.load()
            self.assertIsNotNone(orch_auto.continue_ready(cfg, tasks.resolve(t.id), now=time.time() + 5))
            orch_trigger.capture(tasks.resolve(t.id))            # what `task continue` does before it starts
            d = tasks.resolve(t.id).data
            self.assertEqual(d[orch_auto.CONTINUE_CLAIM]["job"], d["jobs"][-1])
            self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(t.id), now=time.time() + 5))

    def test_g11c_auto_continue_a_manual_continue_waits_for_an_automatic_one_in_flight(self):
        t = self.answered()
        jid = tasks.resolve(t.id).data["jobs"][-1]
        claim = {"job": jid, "pid": os.getpid(), "ts": time.time()}
        tasks.resolve(t.id).update(lambda d: d.__setitem__(orch_auto.CONTINUE_CLAIM, claim))
        with self.inproc():
            from ccbridge.orch_base import OrchestratorError
            with self.assertRaisesRegex(OrchestratorError, "automatic round is continuing it"):
                orch_trigger.capture(tasks.resolve(t.id))
            for done in (dict(claim, result="auto: continued"), dict(claim, pid=2 ** 22 + 7),
                         dict(claim, ts=time.time() - orch_trigger.IN_FLIGHT - 1)):
                tasks.resolve(t.id).update(lambda d: d.__setitem__(orch_auto.CONTINUE_CLAIM, done))
                orch_trigger.capture(tasks.resolve(t.id))     # finished, dead or stale: no longer holds it off

    def test_g11c_auto_continue_a_crash_after_the_claim_is_recorded_in_it(self):
        t = self.answered()
        self.auto_on()
        with self.inproc(), mock.patch("ccbridge.orchestrator.continue_task", side_effect=OSError("disk full")):
            cfg = config.load()
            with mock.patch.object(orch_auto.time, "time", return_value=time.time() + 600):
                lines, items = orch_auto.auto_round(cfg, window=False)
        self.assertIn(f"auto: skipped {t.id}: disk full", [i["attention"] for i in items])
        claim = tasks.resolve(t.id).data[orch_auto.CONTINUE_CLAIM]
        self.assertEqual(claim["result"], "auto: continue failed: disk full")

    def test_g11c_auto_continue_a_refused_manual_continue_frees_the_job_end(self):
        t = self.answered()
        self.auto_on()
        with self.inproc():
            cfg, now = config.load(), time.time() + 5
            orch_trigger.capture(tasks.resolve(t.id))            # a manual continue claims, then is refused
            self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(t.id), now=now))   # still running
            tasks.resolve(t.id).update(lambda d: d[orch_auto.CONTINUE_CLAIM].__setitem__("pid", 2 ** 22 + 7))
            self.assertIsNotNone(orch_auto.continue_ready(cfg, tasks.resolve(t.id), now=now))   # its process exited
            self.assertTrue(orch_auto._claim(tasks.resolve(t.id), orch_auto.CONTINUE_CLAIM,
                                             {"job": tasks.resolve(t.id).data["jobs"][-1]}))

    def test_g11c_auto_continue_one_bad_task_never_breaks_the_round(self):
        t = self.answered()
        self.auto_on()
        with self.inproc(), mock.patch.object(orch_auto, "continue_ready", side_effect=ValueError("bad state")):
            lines, items = orch_auto.auto_round(config.load(), window=False)
        self.assertEqual(lines, [])
        self.assertIn(f"auto: skipped {t.id}: bad state", [i["attention"] for i in items])

    def test_g11c_auto_continue_a_not_ready_ledger_is_asked_again_only_after_recheck(self):
        t = self.answered()
        self.auto_on()
        calls = []
        busy = {"questions": [], "pending": [{"id": "P2", "status": "pending_verification"}], "proposed": [],
                "problems": [{"id": "P1", "status": "todo"}, {"id": "P2", "status": "pending_verification"}]}
        with self.inproc(), mock.patch.object(orch_auto, "ledger_state",
                                              side_effect=lambda c, x: calls.append(x.id) or busy):
            cfg, now = config.load(), time.time() + 5
            for dt in (0, 1, 30):
                self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(t.id), now=now + dt))
            self.assertEqual(calls, [t.id])                      # a candidate still pending: one ledger read
            self.assertIsNone(orch_auto.continue_ready(cfg, tasks.resolve(t.id), now=now + orch_auto.RECHECK + 1))
            self.assertEqual(calls, [t.id, t.id])


# --- (a)(i) auto review apply -------------------------------------------------------------------------------------
class TestAutoReview(G11CBase):
    def test_g11c_auto_review_applied_by_tick_once(self):
        impl, rev = self.reviewed([finding("F1")])
        self.auto_on()
        out = self.cc("tick").stdout
        self.assertIn(f"auto: applied review {rev.id} to {impl.id}", out)
        self.assertEqual(self.prob(impl, "P2")["title"], "F1 (medium): the parser drops the last line")
        self.assertIn(f"## Round 2 (independent review {rev.id})", tasks.resolve(impl.id).read("spec.md"))
        self.assertEqual(tasks.resolve(rev.id).status(), "done")
        self.assertEqual(self.jobs_of(impl), 2)
        (line,) = continues(impl)
        self.assertTrue(line.startswith("trigger=review apply; mode=auto;"), line)
        self.settle(impl)
        self.cc("tick")
        self.assertEqual(len(self.ledger(impl)["problems"]), 2)
        self.assertEqual(tasks.resolve(impl.id).read("spec.md").count("## Round 2"), 1)

    def test_g11c_auto_review_concurrent_ticks_and_manual_apply_one_result(self):
        impl, rev = self.reviewed([finding("F1"), finding("F2", "low", "a second thing")])
        self.auto_on()
        env = dict(self.env)
        cmds = [["tick", "--no-window"]] * 2 + [["review", "apply", impl.id, "--review", rev.id, "--no-window"]]
        ps = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", *c], env=env, cwd=str(self.tmp),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for c in cmds]
        outs = [p.communicate(timeout=180)[0] for p in ps]
        self.assertEqual([p["id"] for p in self.ledger(impl)["problems"]], ["P1", "P2", "P3"], outs)
        spec = tasks.resolve(impl.id).read("spec.md")
        self.assertEqual(spec.count("## Round 2"), 1)
        self.assertNotIn("## Round 3", spec)
        self.assertEqual(tasks.resolve(impl.id).read("decisions.md").count("· review apply "), 1)
        self.assertEqual(self.jobs_of(impl), 2, outs)
        self.assertEqual(len(continues(impl)), 1)
        self.assertEqual(tasks.resolve(rev.id).status(), "done")

    def test_g11c_auto_review_leaves_an_implementer_continue_ready_refuses(self):
        impl, rev = self.reviewed([finding("F1")])
        self.auto_on()
        self.cc("task", "ask-ve", impl.id, "Which licence do we ship?")          # waits for Ve
        self.assertNotIn("auto: applied", self.cc("tick").stdout)
        self.assertEqual(self.jobs_of(impl), 1)
        self.assertNotIn(orch_auto.REVIEW_CLAIM, tasks.resolve(rev.id).data)    # not claimed: retried later
        tasks.resolve(impl.id).update(lambda d: d.pop("needs_ve", None))
        real = orch_auto.ledger_state

        def pending(cfg, t):        # the implementer's candidate waits for the orchestrator's verify
            s = real(cfg, t)
            return dict(s, pending=[{"id": "P1"}]) if t.id == impl.id else s
        with self.inproc(), mock.patch.object(orch_auto, "ledger_state", pending):
            orch_auto._LATER.clear()
            self.assertEqual(orch_auto.auto_round(config.load(), window=False), ([], []))
        self.assertEqual(self.jobs_of(impl), 1)
        self.assertEqual(tasks.resolve(rev.id).status(), "review")
        self.assertNotIn(orch_auto.REVIEW_CLAIM, tasks.resolve(rev.id).data)
        with self.inproc():
            orch_auto._LATER.clear()
            lines, _ = orch_auto.auto_round(config.load(), window=False)     # nothing waits now: applied
        self.assertIn(f"auto: applied review {rev.id} to {impl.id}", "\n".join(lines))
        self.assertEqual(self.jobs_of(impl), 2)

    def test_g11c_auto_review_off_unless_on_for_the_repo(self):
        impl, rev = self.reviewed([finding("F1")])
        self.cc("config", 'auto_round={"other": true}')
        self.assertNotIn("auto:", self.cc("tick").stdout)
        self.assertEqual(tasks.resolve(rev.id).status(), "review")
        self.assertFalse((impl.p("reviews") / rev.id / "findings.json").exists())
        self.assertEqual(len(self.ledger(impl)["problems"]), 1)
        self.assertNotIn(orch_auto.REVIEW_CLAIM, tasks.resolve(rev.id).data)


# --- (b) the merge queue's 3-way step -----------------------------------------------------------------------------
class TestThreeWay(G11CBase):
    def two_branches(self, task_line, main_line):
        lines = [f"line {i}\n" for i in range(1, 21)]
        f = self.repo / "f.txt"
        f.write_text("".join(lines))
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "f", cwd=self.repo)
        base = git("rev-parse", "HEAD", cwd=self.repo).strip()
        git("checkout", "-q", "-b", "task", cwd=self.repo)
        f.write_text("".join(lines[:2] + [task_line] + lines[3:]))
        git("commit", "-q", "-am", "task", cwd=self.repo)
        task = git("rev-parse", "HEAD", cwd=self.repo).strip()
        git("checkout", "-q", "main", cwd=self.repo)
        at = 2 if main_line.startswith("TASK-OVERLAP") else 17
        f.write_text("".join(lines[:at] + [main_line.replace("TASK-OVERLAP ", "")] + lines[at + 1:]))
        git("commit", "-q", "-am", "main moved", cwd=self.repo)
        return base, task

    def test_g11c_threeway_different_hunks_merge_and_the_suite_runs_on_that_tree(self):
        _base, task = self.two_branches("task edit\n", "main edit\n")
        # what a plain `git apply` of the task's diff would do on main: fails on context? no: it is the merge that counts
        wt = self.tmp / "mq"
        merged, conflicts, head = mergeq_patch.build(self.repo, wt, "main", [("t1", task, "Merge t1")],
                                                     ident={"name": "T", "email": "t@example.invalid"})
        self.assertEqual((merged, conflicts), (["t1"], {}))
        text = (wt / "f.txt").read_text()
        self.assertIn("task edit", text)
        self.assertIn("main edit", text)
        out = self.tmp / "suite.out"
        ok, _ = mergeq_patch.run_suite("git write-tree", wt, out, 60)
        self.assertTrue(ok)
        self.assertEqual(out.read_text().strip(), git("rev-parse", f"{head}^{{tree}}", cwd=self.repo).strip())
        mergeq_patch.drop_worktree(self.repo, wt)

    def test_g11c_threeway_true_overlap_is_still_a_conflict(self):
        _base, task = self.two_branches("task edit\n", "TASK-OVERLAP main edit of the same line\n")
        wt = self.tmp / "mq"
        main_before = git("rev-parse", "main", cwd=self.repo).strip()
        merged, conflicts, head = mergeq_patch.build(self.repo, wt, "main", [("t1", task, "Merge t1")],
                                                     ident={"name": "T", "email": "t@example.invalid"})
        self.assertEqual(merged, [])
        self.assertIn("t1", conflicts)
        self.assertEqual(head, main_before)                        # nothing half-merged is tested
        self.assertEqual(git("status", "--porcelain", cwd=wt).strip(), "")
        self.assertEqual(git("rev-parse", "main", cwd=self.repo).strip(), main_before)
        mergeq_patch.drop_worktree(self.repo, wt)


# --- (c) verify lint at task new ----------------------------------------------------------------------------------
class TestVerifyLint(G11CBase):
    def checklist(self, *items):
        self.ck.write_text("# Make work.txt\n" + "".join(
            f"- [ ] P{i} {title}\n" + (f"  verify: {v}\n" if v else "") for i, (title, v) in enumerate(items, 1)))

    def nothing_left(self):
        self.assertEqual(list(config.tasks_dir().glob("*")) if config.tasks_dir().exists() else [], [])
        wt = self.tmp / "wt"
        self.assertEqual(list(wt.glob("*")) if wt.exists() else [], [])
        runs = self.tmp / "runs"
        self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])
        self.assertEqual(len(git("worktree", "list", cwd=self.repo).splitlines()), 1)     # the scratch is gone
        self.assertEqual(git("branch", "--list", "ccbridge/*", cwd=self.repo).strip(), "")

    def test_g11c_vlint_passing_verify_refuses_and_leaves_nothing(self):
        self.checklist(("write work.txt", "test -f work.txt"), ("the readme exists", "test -f README.md"))
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--worktree", "yes", check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("P2 (the readme exists) exit 0", p.stderr)
        self.assertNotIn("P1 (", p.stderr)
        self.assertIn("--allow-passing P2", p.stderr)
        self.assertIn("Nothing was created", p.stderr)
        self.nothing_left()

    def test_g11c_vlint_failing_and_missing_verifies_pass_through(self):
        self.checklist(("write work.txt", "test -f work.txt"), ("explain it", ""),
                       ("slow check", "sleep 30"))
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--set", "verify_timeout=1", check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("verify lint: 2 verify(s) run on the base", p.stdout)
        self.assertIn("P3 timed out after 1 s", p.stdout)
        self.assertIn("created", p.stdout)
        self.assertEqual(len(tasks.all_tasks()), 1)

    def test_g11c_vlint_allow_passing_names_the_problem(self):
        self.checklist(("write work.txt", "test -f work.txt"), ("the readme exists", "test -f README.md"))
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--allow-passing", "P1", check=False)
        self.assertEqual(p.returncode, 2)                         # P1 does not pass; P2 does and is not named
        self.assertIn("P2 (", p.stderr)
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--allow-passing", "P7", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--allow-passing P7: no such checklist problem", p.stderr)
        self.nothing_left()
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--allow-passing", "P2", check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("P2 passes (--allow-passing)", p.stdout)

    def test_g11c_vlint_lints_once_at_the_base_with_links(self):
        count = self.tmp / "count"
        (self.repo / ".env").write_text("SECRET=1\n")             # an untracked worktree_links entry
        self.cc("config", 'worktree_links=[".env"]')
        self.checklist(("write work.txt", f"echo run >> {count}; test -f .env && test -f work.txt"))
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(count.read_text().splitlines(), ["run"])
        self.assertIn("verify lint: 1 verify(s) run", p.stdout)
        self.assertEqual(len(tasks.all_tasks()), 1)

    def test_g11c_vlint_reads_the_checklist_like_beacon_and_its_verify_env(self):
        # a [x] item is done for beacon: not linted; an item's LAST verify line is the one beacon runs
        self.ck.write_text("# Make work.txt\n- [x] P1 the readme exists\n  verify: test -f README.md\n"
                           "- [ ] P2 write work.txt\n  verify: test -f README.md\n  verify: test -f work.txt\n")
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("verify lint: 1 verify(s) run", p.stdout)
        for t in tasks.all_tasks():
            self.cc("task", "abandon", t.id, "--why", "test: only the lint counted", check=False)
        # the verify runs in the environment beacon's verify gets (its watch marks the session): passes -> refused
        self.checklist(("write work.txt", 'test "$BEACON_WATCHDOG" = 1'))
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("P1 (write work.txt) exit 0", p.stderr)

    def test_g11c_vlint_a_worker_is_refused_before_any_verify_runs(self):
        mark = self.tmp / "ran"
        self.checklist(("write work.txt", f"touch {mark}; false"))
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--worktree", "yes", extra_env={"CLAUDECODE": "1"}, check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertFalse(mark.exists())
        self.nothing_left()


# --- (d) the worker contract --------------------------------------------------------------------------------------
class TestContract(G11CBase):
    def test_g11c_contract_names_needless_proposals_and_keeps_missing_criteria(self):
        text = " ".join(contract.beacon_prompt("t1", "the spec").split())
        self.assertIn("Propose a problem only for a missing done criterion of this task, never for other work, a follow-up "
                      "or a duplicate.", text)


# --- (e) the logged continue --------------------------------------------------------------------------------------
class TestTrigger(G11CBase):
    def test_g11c_trigger_manual_continue_after_an_answer(self):
        t = self.answered()
        time.sleep(1.1)
        self.cc("task", "continue", t.id, extra_env=ASK)
        (line,) = continues(t)
        m = re.fullmatch(r"trigger=answer #1; mode=manual; job_end_s=(\d+); trigger_s=(\d+); pane=-", line)
        self.assertIsNotNone(m, line)
        self.assertGreaterEqual(int(m.group(1)), int(m.group(2)))
        self.assertGreaterEqual(int(m.group(2)), 1)

    def test_g11c_trigger_in_the_second_of_the_job_end_is_not_older_than_it(self):
        """decisions.md has whole seconds: an answer 0.5 s after an end at .4 s is logged at .0 s."""
        line = orch_trigger.Logger(None, False, 1000.4, ("answer #1", 1000.0)).line(now=1001.6)
        self.assertIn("job_end_s=1; trigger_s=1; ", line)
        line = orch_trigger.Logger(None, False, 1000.4, ("answer #1", 1003.0)).line(now=1005.6)
        self.assertIn("job_end_s=5; trigger_s=3; ", line)

    def test_g11c_trigger_none_logged_is_manual_no_logged_trigger(self):
        env = {"FAKE_BEACON_SCENARIO": "usage_limit"}
        t, _ = self.new_task(None, env)
        self.tick(extra_env=env)
        t = self.settle(t)
        self.cc("task", "continue", t.id, extra_env=env)
        (line,) = continues(t)
        self.assertRegex(line, r"^trigger=manual \(no logged trigger\); mode=manual; job_end_s=\d+; trigger_s=-; pane=-$")
        # only ops logged since the job ended count: the old answer of an earlier job is not this continue's trigger
        with self.inproc():
            self.assertEqual(orch_trigger.trigger(tasks.resolve(t.id), since=time.time() + 5), (None, None))

    def test_g11c_trigger_without_a_job_end_none_counts(self):
        t = self.answered()                                       # decisions.md holds `answer #1`
        with self.inproc(), mock.patch.object(orch_trigger, "job_end", return_value=None):
            orch_trigger.capture(tasks.resolve(t.id)).log(None, [])    # e.g. a job lost without an end time
        (line,) = continues(t)
        self.assertRegex(line, r"^trigger=manual \(no logged trigger\); mode=manual; job_end_s=-; trigger_s=-; pane=-$")

    def test_g11c_trigger_auto_mode_and_the_pane_that_did_it(self):
        t = self.answered()
        with self.inproc():
            pane_dir = Path(self.home) / "term" / "abcd1234abcd1234"
            pane_dir.mkdir(parents=True)
            (pane_dir / "state.json").write_text(json.dumps({"pane": 3, "state": "running"}))
            with mock.patch("ccbridge.orch_base.pane_host_ancestor", return_value="tagP"), \
                    mock.patch("ccbridge.orch_base._known_pane_hosts", return_value={99: (pane_dir, "tagP", "x")}):
                self.assertEqual(orch_trigger.pane(), (3, "abcd1234abcd1234"))
                with orch_trigger.auto_mode():
                    lg = orch_trigger.capture(tasks.resolve(t.id))
                lg.log(None, [])
            self.assertEqual(orch_trigger.pane(), (None, None))       # no pane host above: none
        (line,) = continues(t)
        self.assertRegex(line, r"^trigger=answer #1; mode=auto; job_end_s=\d+; trigger_s=\d+; pane=\?:3; "
                               r"pane_id=abcd1234abcd1234$")
        self.assertIn("Why: automatic round (config auto_round)", tasks.resolve(t.id).read("decisions.md"))


# --- (f) the pre-review snapshot ----------------------------------------------------------------------------------
class TestSnapshot(G11CBase):
    def test_g11c_snapshot_taken_before_the_review_job_starts(self):
        impl = self.settled_task()
        wd = Path(impl.data["workdir"])
        (wd / "README.md").write_text("hello\nchanged by the implementer\n")
        (wd / "notes").mkdir()
        (wd / "notes" / "new.txt").write_text("untracked work\n")
        rev, p = self.review_new(impl)
        pre = impl.p("reviews") / rev.id / "pre"
        self.assertIn("+changed by the implementer", (pre / "diff.patch").read_text())
        self.assertEqual((pre / "untracked" / "notes" / "new.txt").read_text(), "untracked work\n")
        self.assertTrue((pre / "untracked" / "work.txt").exists())          # the worker's untracked output
        for wiring in (".mcp.json", ".claude", "CLAUDE.md.beacon-bak"):
            self.assertFalse((pre / "untracked" / wiring).exists(), wiring)
        self.assertEqual((pre / "spec.md").read_text(), impl.read("spec.md"))
        self.assertEqual((pre / "review-spec.md").read_text(), tasks.resolve(rev.id).read("spec.md"))
        taken = (pre / "TAKEN").read_text()
        base = impl.data["base_commit"]
        self.assertRegex(taken, r"^taken \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ, review job not started; base "
                         + base + "; worktree " + re.escape(str(wd)) + "\n$")
        job = tasks.resolve(rev.id).last_job
        self.assertLessEqual((pre / "TAKEN").stat().st_mtime, float(job.meta["created_ts"]))

    def test_g11c_snapshot_copies_an_untracked_nested_repo_without_its_git(self):
        impl = self.settled_task()
        sub = Path(impl.data["workdir"]) / "sub"
        sub.mkdir()
        subprocess.run(["git", "init", "-q", str(sub)], check=True)
        (sub / "inner.txt").write_text("nested work\n")
        rev, p = self.review_new(impl)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        pre = impl.p("reviews") / rev.id / "pre" / "untracked"
        self.assertEqual((pre / "sub" / "inner.txt").read_text(), "nested work\n")
        self.assertFalse((pre / "sub" / ".git").exists())

    def only_files_and_links(self, run):
        self.assertEqual(sorted(os.listdir(run)), ["board.json", "link"])
        self.assertEqual((run / "board.json").read_text(), "{}")
        self.assertEqual(os.readlink(run / "link"), "board.sock")

    def test_g11c_snapshot_leaves_out_sockets_and_fifos(self):
        impl = self.settled_task()
        wd = Path(impl.data["workdir"])
        leave_special(wd / "home")
        subprocess.run(["git", "init", "-q", str(wd / "sub")], check=True)
        leave_special(wd / "sub" / "home")
        (wd / "sub" / "inner.txt").write_text("nested work\n")
        rev, p = self.review_new(impl)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        pre = impl.p("reviews") / rev.id / "pre" / "untracked"
        self.only_files_and_links(pre / "home" / "run")
        self.only_files_and_links(pre / "sub" / "home" / "run")
        self.assertEqual(sorted(os.listdir(pre / "sub")), ["home", "inner.txt"])

    def test_g11c_snapshot_apply_leaves_out_sockets_and_fifos(self):
        impl, rev = self.reviewed([finding("F1")])
        src = Path(rev.data["workdir"]) / "review"
        leave_special(src / "f1" / "home")
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        dest = impl.p("reviews") / rev.id
        self.only_files_and_links(dest / "f1" / "home" / "run")
        self.assertLessEqual(set(os.listdir(src)) - {"tree"}, set(os.listdir(dest)))

    def test_g11c_snapshot_names_no_copy_can_bring(self):
        from ccbridge import review_snap
        with tempfile.TemporaryDirectory() as d:
            leave_special(Path(d))
            names = os.listdir(os.path.join(d, "run"))
            self.assertEqual(sorted(review_snap.special(os.path.join(d, "run"), names + ["gone"])),
                             ["board.sock", "pipe"])
        self.assertEqual(review_snap.special("/dev", ["null"]), ["null"])

    def test_g11c_snapshot_kept_by_apply_and_dropped_by_a_refused_review(self):
        impl, rev = self.reviewed([finding("F1")])
        pre = impl.p("reviews") / rev.id / "pre"
        self.assertTrue((pre / "TAKEN").exists())
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("review folder copied to", p.stdout)
        dest = impl.p("reviews") / rev.id
        self.assertTrue((dest / "findings.json").exists() and (dest / "F1_demo.sh").exists())
        self.assertTrue((pre / "TAKEN").exists() and (pre / "diff.patch").exists())
        self.assertEqual(review_check.check(str(dest))[1], [])
        self.assertIn("already applied", self.apply(impl, rev).stdout)          # still idempotent
        # a review new refused by create_task leaves no snapshot behind
        before = sorted(os.listdir(impl.p("reviews")))
        with self.inproc(), mock.patch("ccbridge.orch_review.create_task", side_effect=RuntimeError("boom")):
            from ccbridge import orch_review
            with self.assertRaises(RuntimeError):
                orch_review.review_new(config.load(), tasks.resolve(impl.id))
        self.assertEqual(sorted(os.listdir(impl.p("reviews"))), before)

    def test_g11c_snapshot_a_racing_review_new_never_drops_another_snapshot(self):
        impl, rev = self.reviewed([finding("F1")])
        taken = (impl.p("reviews") / rev.id / "pre" / "TAKEN").read_text()
        from ccbridge import orch_review
        from ccbridge.orch_base import OrchestratorError
        with self.inproc(), mock.patch.object(orch_review, "_free_id", return_value=rev.id):   # same id, same second
            with self.assertRaises(OrchestratorError) as cm:
                orch_review.review_new(config.load(), tasks.resolve(impl.id))
        self.assertIn("nothing was created", str(cm.exception))
        self.assertEqual((impl.p("reviews") / rev.id / "pre" / "TAKEN").read_text(), taken)


# --- P9: a merge_failed line names the failed run's suite output --------------------------------------------------
from test_merge_queue import MQBase  # noqa: E402

from ccbridge import mergeq, orchestrator  # noqa: E402


class TestSuiteOutput(MQBase):
    def check_out(self, r):
        self.assertEqual(r["state"], "failed")
        out = r.get("out") or ""
        self.assertTrue(out.endswith(".out") and os.path.exists(out), r)
        self.assertIn(r["failing"][0], Path(out).read_text())           # the output of the run that failed with it
        line = mergeq.event_line(r)
        self.assertIn(f"suite output: {out}", line)
        self.assertIn(f"suite output: {out}", orchestrator.merge_status())
        return out

    def test_g11c_suite_output_single_task_failure_names_its_output(self):
        a = self.task("a", {"fail_alpha.txt": "x\n"})
        self.enqueue(a)
        self.run_queue()
        self.check_out(self.results()[a.id])

    def test_g11c_suite_output_bisected_failures_name_their_own_output(self):
        a, b, c = (self.task("a", {"fail_a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"}),
                   self.task("c", {"fail_c.txt": "c\n"}))
        self.enqueue(a, b, c)
        self.run_queue()
        res = self.results()
        self.assertEqual(res[b.id]["state"], "done")
        self.assertNotIn("suite output", mergeq.event_line(res[b.id]))
        outs = [self.check_out(res[t.id]) for t in (a, c)]
        self.assertNotIn("test_c", Path(outs[0]).read_text())            # a's own run, not the whole batch's


# --- P10: a candidate beacon is still verifying is not the orchestrator's move yet ----------------------------------
class TestVerifyWindow(G11CBase):
    def pending_task(self):
        env = {"FAKE_BEACON_SCENARIO": "pending"}
        t, _ = self.new_task(None, env)
        self.tick(extra_env=env)
        return self.settle(t)

    def views(self, t, verify_cmd, age):
        """tick's text and items, the board line and one watch round, with P1 given `verify_cmd` and proposed
        `age` seconds ago (None: the ledger's own time)."""
        from ccbridge import cli_watch, orch_board
        real = orch_board.ledger_state

        def state(cfg, task):
            s = real(cfg, task)
            for p in s["pending"]:
                self.assertIsInstance(p.get("pending_ts"), float)          # the helper says when it was proposed
                self.assertLess(time.time() - p["pending_ts"], 300)
                p["verify_cmd"] = verify_cmd
                if age is not None:
                    p["pending_ts"] = time.time() - age
            self.assertIn("verify_timeout", s)
            return s
        lines = []
        with self.inproc(), mock.patch.object(orch_board, "ledger_state", side_effect=state), \
                mock.patch.object(orchestrator, "eureka_caller", return_value=("factory", None)):
            cfg = config.load()
            text, items = orchestrator.tick_items(cfg, window=False)
            board_text, _ = orchestrator.board(cfg)
            cli_watch.watch(cfg, {t.id}, rounds=1, window=False, out=lines.append)
        sigs = [s for i in items if i["id"] == t.id for s in i.get("signals") or ()]
        return text, sigs, board_text, "\n".join(lines)

    def test_g11c_verify_window_candidate_hidden_while_beacon_verifies_then_reported(self):
        t = self.pending_task()
        self.assertEqual(self.prob(t, "P1")["status"], "pending_verification")
        text, sigs, board_text, watch = self.views(t, "test -f out.txt", None)
        for out in (text, watch):
            self.assertNotIn("candidate", out)
        self.assertNotIn("v:P1", sigs)
        self.assertIn("verifying P1", board_text)
        self.assertIn(" v0 ", board_text)
        # still pending after verify_timeout + margin: beacon's verify is over (or gone): the orchestrator's move
        from ccbridge import ledgerio
        late = ledgerio.BEACON_VERIFY_TIMEOUT + ledgerio.verify_margin() + 5
        text, sigs, board_text, watch = self.views(t, "test -f out.txt", late)
        self.assertIn("candidate(s) to verify", text)
        self.assertIn("v:P1", sigs)
        self.assertIn(f"candidate P1 to verify: `ccbridge verify {t.id} P1", watch)
        self.assertNotIn("verifying P1", board_text)

    def test_g11c_verify_window_candidate_without_verify_reported_at_once(self):
        t = self.pending_task()
        text, sigs, board_text, watch = self.views(t, None, None)
        self.assertIn("candidate(s) to verify", text)
        self.assertIn("v:P1", sigs)
        self.assertIn("candidate P1 to verify", watch)
        self.assertNotIn("verifying", board_text)
