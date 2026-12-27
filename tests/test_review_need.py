# -*- coding: utf-8 -*-
"""REVIEW-STEP: `review_need` (the threshold), the non-blocking "review needed" / "fix round" lines of tick, watch,
board, task finish and merge enqueue, and `review skip`. Names: `threshold` (the decision), `warn` (the lines),
`skip`, `delta` (the fix round after a review)."""
import json
import os
import subprocess
import sys
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import config, model_table, review_need, tasks  # noqa: E402

CFG = {"review_min_lines": 100, "review_risk_paths": config.DEFAULTS["review_risk_paths"], "finish_exclude": []}


W = 1       # the fake worker's own change: work.txt, one line


def lines(n, tag="x"):
    return "".join(f"{tag} = {i}\n" for i in range(n))


class TestThreshold(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-need-"))
        self.repo = self.tmp / "ccbridge"           # the repo name decides its risk globs
        self.repo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "ccbridge").mkdir()
        (self.repo / "ccbridge" / "worktree.py").write_text(lines(5))
        (self.repo / "ccbridge" / "other.py").write_text(lines(5))
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "init", cwd=self.repo)
        self.base = git("rev-parse", "HEAD", cwd=self.repo).strip()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def m(self):
        return review_need.measure(CFG, str(self.repo), review_need.numstat(
            str(self.repo), self.base, review_need.tree_of(str(self.repo))))

    def test_threshold_globs(self):
        g = review_need.glob_re
        self.assertTrue(g("ccbridge/**/mast*.py").match("ccbridge/mast.py"))
        self.assertTrue(g("ccbridge/**/mast*.py").match("ccbridge/sub/mast_guard.py"))
        self.assertFalse(g("ccbridge/mergeq*.py").match("ccbridge/sub/mergeq.py"))     # `*` never crosses `/`
        self.assertTrue(g("mast/gateway/*").match("mast/gateway/x.py"))
        self.assertFalse(g("mast/gateway/*").match("mast/gateway/a/x.py"))
        rx = [g(x) for x in CFG["review_risk_paths"]["ccbridge"]]
        for p in ("ccbridge/orch_finish.py", "ccbridge/termauth.py", "ccbridge/webterm_eureka.py", "ccbridge/pty_x.py",
                  "ccbridge/mast_policy.py", "ccbridge/orch_mast.py", "x/ccbridge_mast/gateway.py",
                  "ccbridge/untrusted.py", "ccbridge/ext.py"):                     # the moved Mast gates (review F1)
            self.assertTrue(any(r.match(p) for r in rx), p)
        self.assertFalse(any(r.match("ccbridge/cli_watch.py") for r in rx))

    def test_threshold_risk_ccbridge_mast_repo(self):
        """W4-T8: the Mast plugin lives in its own repository `ccbridge-mast`: any change to its package is a risk
        path there (review_need's own matcher, the repo named like `mergeq.name_of`); its tests / docs are not."""
        cfg = config.DEFAULTS
        self.assertNotIn("plugins/mast/**", cfg["review_risk_paths"]["ccbridge"])
        repo = str(Path.home() / "ccbridge-mast")
        self.assertEqual(review_need.risk_globs(cfg, repo), ["ccbridge_mast/**"])
        for p in ("ccbridge_mast/__init__.py", "ccbridge_mast/mast_sandbox.py", "ccbridge_mast/sub/x.py"):
            self.assertEqual(review_need.measure(cfg, repo, [(1, 0, p)])["risk"], p)
        for p in ("tests/test_mast_wiring.py", "README.md", "docs/LESSONS.md"):
            self.assertEqual(review_need.measure(cfg, repo, [(1, 0, p)])["risk"], "")

    def test_threshold_lines_untracked_wiring_md(self):
        (self.repo / "ccbridge" / "other.py").write_text(lines(5) + lines(40, "y"))     # +40 tracked
        (self.repo / "new.py").write_text(lines(59))                                      # +59 untracked
        (self.repo / "NOTES.md").write_text(lines(500))                                   # md: never counted
        (self.repo / ".mcp.json").write_text(lines(300))                                  # wiring: left out
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "x.py").write_text(lines(300))
        idx = (self.repo / ".git" / "index").read_bytes()
        m = self.m()
        self.assertEqual((m["lines"], m["risk"], m["docs_only"]), (99, "", False))
        self.assertFalse(review_need.meets(CFG, m))                       # 99 < 100
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), idx)     # the real index untouched
        self.assertIn("?? new.py", git("status", "--porcelain", cwd=self.repo))
        (self.repo / "new.py").write_text(lines(60))
        self.assertTrue(review_need.meets(CFG, self.m()))                 # 100: needs one
        self.assertTrue(review_need.meets(dict(CFG, review_min_lines=50), self.m()))
        self.assertFalse(review_need.meets(dict(CFG, review_min_lines=101), self.m()))

    def test_threshold_risk_path_and_docs_only(self):
        (self.repo / "ccbridge" / "worktree.py").write_text(lines(6))     # one line, a risk path
        m = self.m()
        self.assertEqual((m["lines"], m["risk"]), (1, "ccbridge/worktree.py"))
        self.assertTrue(review_need.meets(CFG, m))
        other = dict(CFG, review_risk_paths={})                           # another repo: the line threshold only
        self.assertFalse(review_need.meets(other, review_need.measure(other, "/x/other", [(1, 0, "ccbridge/worktree.py")])))
        git("checkout", "--", ".", cwd=self.repo)
        (self.repo / "BIG.md").write_text(lines(900))
        m = self.m()
        self.assertTrue(m["docs_only"])
        self.assertFalse(review_need.meets(CFG, m))
        self.assertFalse(review_need.meets(CFG, review_need.measure(CFG, str(self.repo), [])))   # no change

    def test_threshold_exempt_kinds(self):
        for d in ({"mode": "plan"}, {"review_of": "t1"}, {"req": "REQ-3"}, {"token_audit": "k"}):
            self.assertTrue(review_need.exempt(d), d)
        self.assertEqual(review_need.exempt({"title": "x"}), "")

    def test_threshold_config_defaults_and_merge(self):
        home = self.tmp / "home"
        home.mkdir()
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(home)}):
            cfg = config.load()
            self.assertEqual(cfg["review_min_lines"], 100)
            self.assertIn("ccbridge/orch_finish.py", cfg["review_risk_paths"]["ccbridge"])
            self.assertIn("labhand/safety.py", cfg["review_risk_paths"]["labhand"])
            (home / "config.json").write_text(json.dumps({"review_risk_paths": {"proj": ["src/*.py"]}}))
            cfg = config.load()                    # a repo's own globs: the other repos keep their defaults
            self.assertEqual(cfg["review_risk_paths"]["proj"], ["src/*.py"])
            self.assertIn("mast/policy.py", cfg["review_risk_paths"]["mast"])
            self.assertNotIn("proj", config.DEFAULTS["review_risk_paths"])
            for bad in ({"review_min_lines": 0}, {"review_min_lines": True}, {"review_risk_paths": {"p": "x"}}):
                (home / "config.json").write_text(json.dumps(bad))
                with self.assertRaises(SystemExit):
                    config.load()


class NeedBase(ReviewBase):
    def setUp(self):
        super().setUp()
        self.cc("config", "review_min_lines=100", "next_step=off")     # the lines themselves; the rule: test_next_step

    def change(self, t, n, name="big.py"):
        """Write `n` lines into the task's tree; the cache key moves like after a job (here: the index's mtime)."""
        Path(t.data["workdir"], name).write_text(lines(n))
        t.p("review_need.json").unlink() if t.p("review_need.json").exists() else None

    def watch_lines(self, rounds=3):
        p = self.cc("watch", "--rounds", str(rounds), "--interval", "0.5", "--no-window", check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.splitlines()


class TestWarn(NeedBase):
    def test_warn_tick_board_watch_once_and_gone_after_review(self):
        t = self.settled_task()
        self.assertNotIn("review needed", self.cc("tick").stdout)        # nothing changed yet
        self.change(t, 120)
        want = f"review needed ({120 + W} changed lines) -> {model_table.review_cmd(config.load(), t)}"
        out = self.cc("tick").stdout
        self.assertEqual(out.count(want), 1, out)
        self.assertIn("all problems settled", out)                         # the task's own attention stays
        self.assertIn(want, self.cc("board").stdout)
        self.assertTrue(review_need._kept(t).get("tree"))                  # cached by tree state
        ws = self.watch_lines()
        self.assertEqual([x for x in ws if "review needed" in x], [f"{t.id}: {want}"])
        rev, _ = self.review_new(t)                                         # a review exists: no more line
        self.assertNotIn("review needed", self.cc("board").stdout)

    def test_warn_edit_after_settle_seen_by_tick(self):
        """Review F2: an edit after the last job (no new job, no `git add`) moves the cache key both ways."""
        t = self.settled_task()
        Path(t.data["workdir"], "small.py").write_text(lines(10))
        self.assertIsNone(review_need.warning(config.load(), tasks.resolve(t.id), reviews=[]))
        big = Path(t.data["workdir"], "big.py")
        big.write_text(lines(300))                                          # same job, cache not removed
        w = review_need.warning(config.load(), tasks.resolve(t.id), reviews=[])
        self.assertIn("review needed", (w or {}).get("line", ""))
        self.assertIn("review needed", self.cc("tick").stdout)
        big.write_text(lines(1))                                            # trimmed below: the line goes away
        self.assertIsNone(review_need.warning(config.load(), tasks.resolve(t.id), reviews=[]))
        self.assertNotIn("review needed", self.cc("tick").stdout)

    def test_warn_small_change_or_docs_only_no_line(self):
        t = self.settled_task()
        self.change(t, 20)
        self.assertNotIn("review needed", self.cc("tick").stdout)
        self.change(t, 400, "DOC.md")
        self.assertNotIn("review needed", self.cc("tick").stdout)

    def test_warn_task_finish_prints_and_finishes(self):
        t = self.settled_task("--worktree", "yes")
        self.change(t, 150)
        p = self.cc("task", "finish", t.id)
        self.assertIn(f"WARNING (not blocking): {t.id}: review needed ({150 + W} changed lines)", p.stdout)
        self.assertEqual(tasks.resolve(t.id).status(), "done")

    def test_warn_merge_enqueue_prints_and_queues(self):
        from ccbridge import mergeq, orch_merge
        t = self.settled_task()
        self.change(t, 130)
        t.update(worktree=True, base_branch="main")
        with mock.patch.object(mergeq, "queue_on", return_value=True), \
                mock.patch.object(mergeq, "suite_command", return_value="true"), \
                mock.patch.object(orch_merge, "merge_refusal", return_value=None), \
                mock.patch.object(mergeq, "update", return_value=1) as upd, \
                mock.patch.object(mergeq, "ensure_runner", return_value=[]):
            out = orch_merge.enqueue(t, config.load())
        upd.assert_called_once()                                            # queued all the same
        self.assertEqual(out[-1], f"WARNING (not blocking): {t.id}: review needed ({130 + W} changed lines) -> "
                                  f"{model_table.review_cmd(config.load(), t)}")


class TestSkip(NeedBase):
    def test_skip_silences_then_warns_again(self):
        t = self.settled_task()
        self.change(t, 120)
        self.assertIn("review needed", self.cc("tick").stdout)
        p = self.cc("review", "skip", t.id, "--why", "short", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("at least 8 characters", p.stderr)
        self.assertNotIn("review_skip", tasks.resolve(t.id).data)
        p = self.cc("review", "skip", t.id, "--why", "a pure rename", check=False, extra_env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("review_skip", tasks.resolve(t.id).data)
        self.cc("review", "skip", t.id, "--why", "generated fixtures only")
        d = tasks.resolve(t.id).data
        self.assertEqual(d["review_skip"]["why"], "generated fixtures only")
        self.assertIn("review skip", t.read("decisions.md"))
        self.assertIn("generated fixtures only", t.read("decisions.md"))
        self.assertNotIn("review needed", self.cc("tick").stdout)
        self.change(t, 140, "more.py")                                      # 140 more lines since the skip
        out = self.cc("tick").stdout
        self.assertIn(f"review needed (140 changed lines since the skip) -> ccbridge review new {t.id}", out)


class TestDelta(NeedBase):
    def test_delta_fix_round_warns_with_since_review(self):
        t = self.settled_task()
        self.change(t, 120)
        rev, _ = self.review_new(t)
        self.settle_all()                             # the review's job too: a `tick` beside it exits 3 (still running)
        tree = t.p("reviews") / rev.id / "pre" / "TREE"
        self.assertTrue(tree.is_file())
        self.change(t, 10, "fix.py")                                         # a small fix round: no line
        self.assertNotIn("fix round", self.cc("board").stdout)
        self.change(t, 110, "fix.py")
        want = f"fix round needs review (110 changed lines since {rev.id}) -> " \
               f"{model_table.review_cmd(config.load(), t, rev.id)}"
        self.assertIn(want, self.cc("tick").stdout)
        self.assertEqual([x for x in self.watch_lines() if "fix round" in x], [f"{t.id}: {want}"])

    def test_delta_snapshot_without_tree_is_rebuilt(self):
        t = self.settled_task()
        self.change(t, 120)
        rev, _ = self.review_new(t)
        tree = t.p("reviews") / rev.id / "pre" / "TREE"
        old = tree.read_text().strip()
        tree.unlink()                                                        # an older snapshot: no TREE
        self.assertEqual(review_need.pre_tree(tasks.resolve(t.id), rev.id), old)
        tree.write_text("0" * 40 + "\n")                                     # its object pruned
        self.assertEqual(review_need.pre_tree(tasks.resolve(t.id), rev.id, check=True), old)


if __name__ == "__main__":
    unittest.main()
