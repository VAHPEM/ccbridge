# -*- coding: utf-8 -*-
"""The short path (`task new --small`, `ccbridge/small_path.py`): a fake model server on loopback, the fake beacon and a
fake claude; never the real ones."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_model import AWAY, LocalBase  # noqa: E402

from ccbridge import (cli_watch, config, harness, jobs, next_step, orch_auto, orch_base, orch_board, orch_tasks, orch_trigger,  # noqa: E402
                      orchestrator, review_need, small_path, stopall, tasks, termlaunch, webparts)

ASK = {"FAKE_BEACON_SCENARIO": "ask"}            # the session ends blocked on a question
CRASH = {"FAKE_BEACON_CRASH": "1"}               # the job ends `failed`
PENDING = {"FAKE_BEACON_SCENARIO": "pending"}    # ... with a candidate that waits for a verdict
CHECK = "grep -q hallo README.md"


class SmallBase(LocalBase):
    def setUp(self):
        super().setUp()
        self.mp = mock.patch.dict(os.environ, self.env)
        self.mp.start()
        self.addCleanup(self.mp.stop)

    def small(self, *more, check=True, extra_env=None, verify=CHECK):
        p = self.cc("task", "new", "--small", "--repo", str(self.repo), "--title", "Fix the greeting", "--do",
                    "README.md says hello; it must say hallo.", "--verify", verify, "--no-window", *more, check=check,
                    extra_env=extra_env)
        made = re.search(r"^  dossier (.+)$", p.stdout, re.M)       # by its name: tasks of one second sort by title
        return tasks.resolve(os.path.basename(made.group(1))) if made else None, p.stdout + p.stderr

    def ended(self, *more, extra_env=ASK):
        t, _ = self.small(*more, extra_env=extra_env)
        return self.settle(t)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], check=True,
                              cwd=str(cwd or self.repo), capture_output=True, text=True).stdout.strip()

    def wd(self, t):
        return Path(t.data["workdir"])

    def decisions(self, t):
        return t.read("decisions.md")

    def models(self, t):
        return [j.meta.get("model") for j in tasks.resolve(t.id).jobs]


class TestSmallStart(SmallBase):
    """P1: the dossier, the worktree, the rules; what is refused leaves nothing behind."""

    def test_small_start_makes_the_dossier_and_starts_it(self):
        t, out = self.small()
        d = t.data
        self.assertEqual((d["node"], d["title"], d["worktree"], d["want_chrome"]), ("small", "Fix the greeting", True, False))
        self.assertNotEqual(os.path.realpath(d["workdir"]), os.path.realpath(self.repo))
        self.assertEqual(t.read("checklist.md"), f"# Fix the greeting\n- [ ] P1: Fix the greeting\n  verify: {CHECK}\n")
        spec = t.read("spec.md")
        for want in ("it must say hallo", CHECK, "At most 40 changed lines in at most 3 files"):
            self.assertIn(want, spec)
        self.assertIn("verify lint: 1 verify(s) run", out)
        self.assertEqual(len(d["jobs"]), 1)
        self.assertEqual(self.settle(t).status(), "review")

    def test_small_start_worker_gets_the_small_pack_not_the_builders(self):
        src = self.tmp / "rules" / "src"
        src.mkdir(parents=True)
        (src / "10-a.md").write_text("## a\nnodes: small\nstep: always\nSMALL RULES\n\n## b\nnodes: builder\nstep: always\nBUILDER RULES\n")
        real = orchestrator.create_task
        args = ["task", "new", "--small", "--repo", str(self.repo), "--title", "x", "--do", "y", "--verify", CHECK, "--no-window"]
        from ccbridge import cli, orch_base, orch_tasks, orch_vlint
        with mock.patch.object(termlaunch, "RULES_DIR", self.tmp / "rules"), \
                mock.patch.object(orch_base, "refuse_inside_worker"), mock.patch.object(orch_tasks, "refuse_inside_worker"), \
                mock.patch.object(orch_vlint, "refuse_inside_worker"), mock.patch.object(jobs, "spawn_runner", return_value=1):
            self.assertIs(orchestrator.create_task, real)
            self.assertEqual(cli.main(args), 0)
        prompt = tasks.resolve().last_job.p("append_prompt.txt").read_text()
        self.assertIn("SMALL RULES", prompt)
        self.assertNotIn("BUILDER RULES", prompt)
        self.assertNotIn("This beacon run was started by ccbridge", prompt)      # the old text of a missing pack

    def test_small_start_wrong_combinations_are_refused_before_anything_exists(self):
        for more, name in ((["--spec", str(self.spec)], "--spec"), (["--checklist", str(self.ck)], "--checklist"),
                           (["--allow-labhand"], "--allow-labhand"), (["--untrusted", "a sample"], "--untrusted"),
                           (["--chrome"], "--chrome"), (["--req", "REQ-1"], "--req"), (["--allow-mac"], "--allow-mac"),
                           (["--mast"], "--mast"), (["--worktree", "no"], "--worktree no"),
                           (["--allow-passing", "P1"], "--allow-passing"), (["--review-focus", "x"], "--review-focus"),
                           (["--review-focus-file", "x"], "--review-focus-file"), (["--do", " "], "--do"),
                           (["--verify", "a\nb"], "one line")):
            with self.subTest(name):
                t, out = self.small(*more, check=False)
                self.assertIsNone(t)
                self.assertIn(name, out)
        self.assertFalse((self.tmp / "wt").exists())
        for args, name in ((["--small", "--title", "x", "--do", "y"], "--verify"), (["--small", "--do", "y", "--verify", "z"], "--title"),
                           ([], "--spec, --checklist"), (["--spec", str(self.spec)], "--checklist"),
                           (["--spec", str(self.spec), "--checklist", str(self.ck), "--do", "y"], "only with --small")):
            p = self.cc("task", "new", "--repo", str(self.repo), *args, check=False)
            self.assertEqual(p.returncode, 2, name)
            self.assertIn(name, p.stderr)
        self.assertEqual(tasks.all_tasks(), [])

    def test_small_start_a_verify_that_passes_already_is_refused(self):
        t, out = self.small(check=False, verify="grep -q hello README.md")
        self.assertIsNone(t)
        self.assertIn("already pass", out)

    def test_small_start_no_ab_arm_and_a_plan(self):
        ab = {"enabled": True, "name": "x", "arms": {"a": {"model": "opus"}, "b": {"model": "opus"}}}
        self.configure("ab_experiment=" + json.dumps(ab))
        self.cc("plan", "new", "--title", "p", "--checklist", str(self.ck), "--workdir", str(self.repo))
        d = self.small("--plan", "repo:P1", "--step", "P1")[0].data
        self.assertNotIn("ab", d)
        self.assertEqual((d["ab_all"], d["model"], bool(d["plan"])), ([], "local", True))

    def test_small_start_board_and_show_mark_it_and_name_the_model(self):
        t = self.ended(extra_env=None)
        self.assertRegex(self.cc("board").stdout, rf"{t.id}.* · model local \(the local model server answers\) · small")
        self.assertIn("small: one check, model local (the local model server answers)", self.cc("task", "show", t.id).stdout)
        self.assertEqual(webparts.labels(t.data, "task"), ["worktree", "fix", "small"])       # model and reason are fields of their own
        self.assertEqual(webparts.labels({"worktree": True, "model": "opus"}, "task"), ["worktree"])


class TestSmallModel(SmallBase):
    """P2: which model, and the one second try."""

    def test_small_model_local_when_its_server_answers(self):
        t, out = self.small()
        self.assertEqual((t.data["model"], self.models(t)), ("local", ["local"]))
        self.assertIn("small: model local", out)

    def test_small_model_sonnet_when_the_server_is_away_asleep_or_not_set_up(self):
        self.server.asleep = True
        t, out = self.small()
        self.assertEqual(self.models(t), ["sonnet"])
        self.assertIn("asleep", out)
        self.away()
        t, out = self.small()
        self.assertEqual(self.models(t), ["sonnet"])
        self.assertIn(AWAY, out)
        self.setup_model(url="")
        t, out = self.small()
        self.assertEqual(self.models(t), ["sonnet"])
        self.assertIn("not set up", out)

    def test_small_model_given_decides(self):
        t, _ = self.small("--model", "opus", "--opus-for", "design")
        self.assertEqual(self.models(t), ["opus"])
        self.settle(t)

    def test_small_model_failed_local_try_goes_once_to_sonnet_from_the_base(self):
        t = self.ended()
        wd, base = self.wd(t), t.data["base_commit"]
        (wd / "README.md").write_text("half done\n")
        self.git("commit", "-qam", "the worker must not, but did", cwd=wd)
        (wd / "new.txt").write_text("new\n")
        (wd / "blob.bin").write_bytes(b"\0\1\2")
        (wd / ".env").write_text("ignored: could make the check pass\n")
        out = self.cc("tick", "--no-window").stdout                 # no auto_round configured: it needs none
        self.assertIn(f"{t.id}: auto: the local attempt did not pass", out)
        t = self.settle(t)
        self.assertEqual(self.models(t), ["local", "sonnet"])
        self.assertEqual((t.status(), t.data["model"]), ("review", "sonnet"))
        self.assertEqual((wd / "README.md").read_text(), "hello\n")
        self.assertFalse((wd / "new.txt").exists() or (wd / ".env").exists() or (wd / "blob.bin").exists())
        self.assertEqual((self.git("rev-parse", "HEAD", cwd=wd), self.git("branch", "--show-current", cwd=wd)),
                         (base, t.data["branch"]))
        patch = t.p("local-attempt.patch").read_text()
        for want in ("+half done", "b/new.txt", "GIT binary patch"):
            self.assertIn(want, patch)
        self.assertNotIn("beacon worker rules", patch)
        self.git("apply", "--check", str(t.p("local-attempt.patch")))           # it applies to the base
        log = self.decisions(t)
        for want in ("small path", "ended without passing the check", "local-attempt.patch", "decide from", "answer #1"):
            self.assertIn(want, log)
        self.assertIn("mode=auto", log)
        self.assertIn("A first attempt by the local model", t.last_job.p("append_prompt.txt").read_text())
        show = self.cc("task", "show", t.id).stdout
        self.assertIn("small: one check, model sonnet (the local attempt ended without passing", show)
        self.assertRegex(self.cc("board").stdout, rf"{t.id}.* · model sonnet \(the short path: the local attempt failed\) · small \(the local attempt did not pass\)")

    def test_small_model_second_failure_is_the_orchestrators(self):
        t = self.ended(extra_env=CRASH)
        self.cc("tick", "--no-window", extra_env=CRASH)
        self.settle(t)
        self.assertEqual(self.models(t), ["local", "sonnet"])
        out = self.cc("tick", "--no-window").stdout
        self.assertEqual(self.models(t), ["local", "sonnet"])
        self.assertIn("job ended (", out)
        self.cc("task", "continue", t.id, "--model", "local", "--no-window", extra_env=CRASH)     # by hand: no second fallback
        self.settle(t)
        self.cc("tick", "--no-window")
        self.assertEqual(self.models(t), ["local", "sonnet", "local"])

    def test_small_model_server_gone_at_the_start(self):
        self.small(extra_env=dict(FAKE_BEACON_WAIT_FILE=str(self.tmp / "go")))       # fills the one slot
        self.configure("max_parallel=1")
        t, out = self.small()
        self.assertEqual((t.status(), t.data["model"]), ("queued", "local"))
        self.wait_text(self.tmp / "go.waiting", "", within=120)  # first job held: it has asked the server
        self.away()
        (self.tmp / "go").write_text("")
        self.settle(tasks.all_tasks()[0])
        said = self.cc("tick", "--no-window").stdout
        self.assertIn(AWAY, tasks.resolve(t.id).data["model_why"], said)
        self.assertEqual(self.settle(t).status(), "review")
        self.assertEqual((self.models(t), t.p("local-attempt.patch").exists()), (["sonnet"], False))

    def test_small_model_what_is_not_a_failed_local_try_is_left_alone(self):
        done = self.ended(extra_env=None)
        waits = self.ended(extra_env=PENDING)
        normal, _ = self.new_task(None, ASK, "--model", "local", "--worktree", "yes", "--no-window")
        ve = self.ended()
        self.cc("task", "ask-ve", ve.id, "Which one?")
        opus = self.ended("--model", "opus", "--opus-for", "design")
        self.settle(normal)
        self.assertEqual(small_path.fallback(config.load(), False), ([], []))
        for t, n in ((done, 1), (waits, 1), (normal, 1), (ve, 1), (opus, 1)):
            self.assertEqual(len(self.models(t)), n)

    def test_small_model_claim_is_taken_once_and_kept_from_a_manual_continue(self):
        t = self.ended()
        j = t.last_job
        self.assertTrue(small_path._claim(t, j, "x"))
        self.assertFalse(small_path._claim(t, j, "x"))
        with self.assertRaises(orchestrator.OrchestratorError):
            orch_trigger.capture(t)
        other = self.ended()
        other.update(auto_continue={"job": other.last_job.id, "manual": True, "pid": os.getpid(), "ts": 0})
        self.assertIsNone(small_path._ended(other))                # a manual continue is at work

    def test_small_model_nothing_is_claimed_while_nothing_may_start(self):
        t = self.ended()
        with mock.patch.object(orch_board, "usage_waits", return_value=[{"id": "x"}]):
            self.assertEqual(small_path.fallback(config.load(), False), ([], []))
        self.assertIs(small_path._ended(tasks.resolve(t.id)) is not None, True)

    def test_small_model_refused_second_try_is_recorded_and_watch_says_it(self):
        t = self.ended()
        orch_auto._LATER.clear()
        with mock.patch.object(small_path, "_second_try", side_effect=OSError("disk full")):
            lines, items = small_path.fallback(config.load(), False)
        self.assertIn("did not start: disk full", lines[0])
        self.assertIn("disk full", cli_watch.event_line(items[0], items[0]["signals"][0]))
        self.assertIn("disk full", tasks.resolve(t.id).data["auto_continue"]["result"])
        self.assertEqual(small_path.fallback(config.load(), False), ([], []))

    def test_small_model_no_second_try_once_a_problem_is_done(self):
        t = self.ended(extra_env=None)
        self.assertEqual(t.status(), "review")
        (self.wd(t) / "README.md").write_text("hallo\n")             # the accepted change
        self.cc("problem", "add", t.id, "a second point from the review", "--rationale",
                "the review found one more thing to do in this change", "--why", "review finding")
        self.cc("task", "continue", t.id, "--no-window", extra_env=CRASH)
        t = self.settle(t)
        s = orch_base.ledger_state(config.load(), t)
        self.assertEqual([p["status"] for p in s["problems"]], ["done", "todo"])
        self.assertFalse(small_path._open(s))
        self.assertIsNone(small_path._ended(t))                     # the earlier job ended done
        self.assertIn("job ended (", self.cc("tick", "--no-window").stdout)         # the orchestrator is told
        self.assertEqual((self.models(t), (self.wd(t) / "README.md").read_text()), (["local", "local"], "hallo\n"))
        self.assertNotIn("fallback", tasks.resolve(t.id).data["small"])

    def stop_when(self, t, name):
        """One round in which Stop all arrives at the call of small_path.`name`; then Restart all and one more tick."""
        real = getattr(small_path, name)

        def hook(*a):
            out = real(*a)
            stopall._update(lambda d: d.update(state="stopped"))
            return out
        orch_auto._LATER.clear()
        with mock.patch.object(orch_tasks, "refuse_inside_worker"), mock.patch.object(small_path, name, hook):
            self.assertEqual(small_path.fallback(config.load(), False), ([], []))
        d = tasks.resolve(t.id).data
        self.assertEqual((d["model"], "fallback" in d["small"], "auto_continue" in d), ("local", False, False))
        text = (self.wd(t) / "README.md").read_text()
        stopall._update(lambda d: d.update(state="running"))
        self.cc("tick", "--no-window")
        t = self.settle(t)
        self.assertEqual((self.models(t), t.status()), (["local", "sonnet"], "review"))
        self.assertIn("+half done", t.p("local-attempt.patch").read_text())
        self.assertEqual(t.data["small"]["fallback"]["patch"], "local-attempt.patch")
        return text

    def test_small_model_stop_all_during_the_round_keeps_the_retry(self):
        for name, left in (("_ledger", "half done\n"), ("_claim", "half done\n"),
                                   ("keep_and_reset", "hello\n")):
            with self.subTest(name):
                t = self.ended()
                (self.wd(t) / "README.md").write_text("half done\n")
                self.assertEqual(self.stop_when(t, name), left)

    def test_small_model_a_question_for_ve_during_the_round_keeps_the_retry(self):
        for name in ("_ledger", "_claim"):
            with self.subTest(name):
                t = self.ended()
                (self.wd(t) / "README.md").write_text("half done\n")
                real = getattr(small_path, name)

                def hook(*a):
                    out = real(*a)
                    t.update(needs_ve={"question": "Which one?"})
                    return out
                orch_auto._LATER.clear()
                with mock.patch.object(small_path, name, hook):
                    self.assertEqual(small_path.fallback(config.load(), False), ([], []))
                self.assertNotIn("fallback", t.data["small"])
                self.assertEqual((self.wd(t) / "README.md").read_text(), "half done\n")

    def nested(self, folder):
        folder.mkdir(parents=True)
        (folder / "hallo.py").write_text("x = 1\n")
        self.git("init", "-q", cwd=folder)

    def test_small_model_reset_removes_a_nested_repository(self):
        t = self.ended()
        wd = self.wd(t)
        self.nested(wd / "vendor")
        self.git("add", "-A", cwd=wd / "vendor")
        self.git("commit", "-qm", "x", cwd=wd / "vendor")
        self.git("add", "vendor", cwd=wd)                           # recorded as a bare commit id
        self.git("commit", "-qm", "the worker must not, but did", cwd=wd)
        self.nested(wd / "deep" / "empty")                          # no commit: `git add` refuses such a folder
        self.cc("tick", "--no-window")
        t = self.settle(t)
        self.assertEqual((self.models(t), t.status()), (["local", "sonnet"], "review"))
        self.assertFalse((wd / "vendor").exists() or (wd / "deep").exists())
        patch = t.p("local-attempt.patch").read_text()
        self.assertEqual(patch.count("+x = 1"), 2)
        self.assertNotIn("Subproject", patch)
        self.assertRegex(self.decisions(t), "removed with their history: .*vendor")

    def test_small_model_reset_keeps_a_force_added_ignored_file(self):
        (self.repo / ".gitignore").write_text("build/\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "ignore")
        t = self.ended()
        wd = self.wd(t)
        self.nested(wd / "build" / "repo")
        self.git("add", "-A", cwd=wd / "build" / "repo")
        self.git("commit", "-qm", "x", cwd=wd / "build" / "repo")
        (wd / "build" / "committed.txt").write_text("committed work\n")
        self.git("add", "-f", "build/committed.txt", "build/repo", cwd=wd)
        self.git("commit", "-qm", "the worker must not, but did", cwd=wd)
        (wd / "build" / "staged.txt").write_text("staged work\n")
        self.git("add", "-f", "build/staged.txt", cwd=wd)
        (wd / "build" / "junk.txt").write_text("nobody added it\n")
        self.cc("tick", "--no-window")
        t = self.settle(t)
        self.assertEqual((self.models(t), (wd / "build").exists()), (["local", "sonnet"], False))
        patch = t.p("local-attempt.patch").read_text()
        for line in ("+committed work", "+staged work", "+x = 1"):
            self.assertIn(line, patch)
        self.assertNotIn("Subproject", patch)
        self.assertNotIn("nobody added it", patch)

    def test_small_model_reset_nested_repository_with_a_name_that_is_not_utf8(self):
        t = self.ended()
        for name in (b"caf\xe9", b"line\nbreak"):
            folder = os.path.join(os.fsencode(str(self.wd(t))), name)
            try:
                os.mkdir(folder)
            except OSError:
                self.skipTest("this file system takes UTF-8 names only")
            with open(os.path.join(folder, b"f"), "w") as f:
                f.write("x\n")
            subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
        self.cc("tick", "--no-window")
        t = self.settle(t)
        self.assertEqual((self.models(t), t.status()), (["local", "sonnet"], "review"))
        text = self.decisions(t)
        self.assertIn("caf\\udce9", text)
        self.assertIn("line\\nbreak", text)

    def test_small_model_reset_empties_a_submodule_but_never_through_a_link(self):
        head = self.git("rev-parse", "HEAD")
        for name in ("sub", "a/sub"):
            self.git("update-index", "--add", "--cacheinfo", f"160000,{head},{name}")
        self.git("commit", "-qm", "submodules")
        t = self.ended()
        wd, out = self.wd(t), self.tmp / "outside"
        (wd / "sub").mkdir(exist_ok=True)
        (wd / "sub" / "f").write_text("x\n")
        (out / "sub").mkdir(parents=True)
        (out / "sub" / "f").write_text("not the task's\n")
        if (wd / "a").exists():
            (wd / "a" / "sub").rmdir()
            (wd / "a").rmdir()
        (wd / "a").symlink_to(out)
        self.assertIn("sub (a submodule", small_path.keep_and_reset(config.load(), t)[1][0])
        self.assertEqual((list((wd / "sub").iterdir()), (out / "sub" / "f").read_text()), ([], "not the task's\n"))

    def test_small_model_reset_needs_a_worktree_of_its_own(self):
        t = self.ended()
        t.update(workdir=str(self.repo))
        with self.assertRaises(RuntimeError):
            small_path.keep_and_reset(config.load(), t)
        self.assertEqual((self.repo / "README.md").read_text(), "hello\n")


class TestSmallLimit(SmallBase):
    """P3: when the finished change needs the normal path's review."""

    def finished(self, change):
        t = self.ended(extra_env=dict(FAKE_BEACON_FILE=""))
        self.assertEqual(t.status(), "review")
        (self.wd(t) / "CLAUDE.md").unlink()     # the fake beacon's block has other markers than beacon's (its own test is below)
        change(self.wd(t))
        return t

    def warn(self, t, **more):
        return review_need.warning(dict(config.load(), **more), t, fresh=True)

    def test_small_limit_below_it_no_review_is_asked_for(self):
        t = self.finished(lambda wd: (wd / "a.py").write_text("x\n" * 40))
        self.assertIsNone(self.warn(t))
        self.assertIsNone(self.warn(t, review_min_lines=5))         # its own limits, not the normal path's
        self.assertNotIn("review needed", self.cc("tick", "--no-window").stdout)

    def test_small_limit_too_many_lines_asks_for_the_normal_review(self):
        t = self.finished(lambda wd: (wd / "notes.md").write_text("x\n" * 41))      # *.md counts here
        rn = self.warn(t)
        self.assertIn("41 changed lines, the limit is 40", rn["line"])
        self.assertIn(f"the normal path's review) -> ccbridge review new {t.id}", rn["line"])
        self.assertIn("review needed (small path: 41 changed lines", self.cc("tick", "--no-window").stdout)
        self.assertIsNone(self.warn(t, small_max_lines=41))

    def test_small_limit_no_review_starts_by_itself(self):
        self.configure("next_step=review", "auto_round_grace=0")
        t = self.finished(lambda wd: (wd / "a.py").write_text("x\n" * 300))
        cfg = config.load()
        self.assertEqual(review_need.check(cfg, t, fresh=True)["kind"], "need")
        self.assertIsNone(next_step.next_of(cfg, t, tasks.all_tasks()))
        out = self.cc("tick", "--no-window").stdout
        self.assertIn("review needed (small path: 300 changed lines", out)
        self.assertNotIn("by rule", out)
        self.assertEqual([x.id for x in tasks.all_tasks()], [t.id])         # no review task
        t.update(node="builder")                                            # the same change on the normal path gets one
        self.assertEqual(next_step.next_of(cfg, t, tasks.all_tasks()).key.split(":")[0], "review")

    def test_small_limit_too_many_files(self):
        t = self.finished(lambda wd: [(wd / f"{i}.py").write_text("x\n") for i in range(4)])
        self.assertIn("files, the limit is 3", self.warn(t)["line"])

    def test_small_limit_binary_file(self):
        t = self.finished(lambda wd: (wd / "tool.bin").write_bytes(bytes(range(256)) * 4096))
        self.assertIn("small path: a binary file: tool.bin: the normal path's review", self.warn(t)["line"])
        (self.wd(t) / "tool.bin").unlink()
        self.assertEqual(small_path.printable("caf\udce9/\u1ec7\n"), "caf\\udce9/\u1ec7\\n")
        (self.wd(t) / "empty.txt").write_text("")                   # 0 lines, and no binary file
        self.assertIsNone(self.warn(t))

    def test_small_limit_risk_path(self):
        t = self.finished(lambda wd: (wd / "a.py").write_text("x\n"))
        name = os.path.basename(self.repo)
        self.assertIn("risk: a.py", self.warn(t, review_risk_paths={name: ["*.py"]})["line"])
        self.assertIsNone(self.warn(t, review_risk_paths={name: ["b.py"]}))

    def test_small_limit_finish_and_enqueue_print_it(self):
        t = self.finished(lambda wd: (wd / "a.py").write_text("x\n" * 41))
        cfg = config.load()
        from ccbridge import orch_merge
        repo = {os.path.basename(self.repo): True}
        with mock.patch.object(orch_merge, "refuse_inside_worker"), mock.patch.object(orch_merge.mergeq, "queue_on", return_value=True), \
                mock.patch.object(orch_merge.mergeq, "suite_command", return_value="true"), \
                mock.patch.object(orch_merge, "merge_refusal", return_value=None), \
                mock.patch.object(orch_merge.mergeq, "ensure_runner", return_value=[]):
            out = "\n".join(orch_merge.enqueue(t, dict(cfg, merge_queue=repo)))
        self.assertIn("WARNING (not blocking)", out)
        self.assertIn("small path: 41 changed lines", out)
        out = self.cc("task", "finish", t.id).stdout
        self.assertIn("small path: 41 changed lines", out)
        self.assertTrue((self.repo / "a.py").exists())

    def test_small_limit_after_a_skip_the_normal_rules_count(self):
        t = self.finished(lambda wd: (wd / "a.py").write_text("x\n" * 60))
        self.assertIsNotNone(self.warn(t))
        review_need.skip(config.load(), t, "read by the orchestrator")
        self.assertIsNone(self.warn(t))
        (self.wd(t) / "a.py").write_text("y\n" * 60)
        self.assertIn("since the skip", self.warn(t)["line"])

    def test_small_limit_beacons_block_in_claude_md_is_not_the_tasks(self):
        block = harness.BEGIN.decode() + "\n" + "rule\n" * 60 + harness.END.decode() + "\n"
        (self.repo / "CLAUDE.md").write_text("# map\none\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "map")
        t = self.finished(lambda wd: (wd / "CLAUDE.md").write_text("# map\none\n\n" + block))
        self.assertIsNone(self.warn(t))
        wd, base = str(self.wd(t)), t.data["base_commit"]
        self.assertEqual(small_path.own_rows(wd, base, review_need.tree_of(wd), [(62, 0, "CLAUDE.md"), (1, 0, "a")]), [(1, 0, "a")])
        (self.wd(t) / "CLAUDE.md").write_text("# map\ntwo\n\n" + block)
        self.assertEqual(small_path.own_rows(wd, base, review_need.tree_of(wd), [(63, 1, "CLAUDE.md")]), [(1, 1, "CLAUDE.md")])

    def test_small_limit_config(self):
        for bad in (0, "40", True):
            with self.assertRaises(SystemExit):
                small_path.check_config({"small_max_lines": bad, "small_max_files": 3})
        self.assertEqual((config.DEFAULTS["small_max_lines"], config.DEFAULTS["small_max_files"]), (40, 3))


if __name__ == "__main__":
    unittest.main()
