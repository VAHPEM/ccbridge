# -*- coding: utf-8 -*-
"""`merge_rule.why_not`: each condition of a merge by rule refuses on its own, in a sentence of its own. Real git worktrees,
review snapshots taken by `review_snap`, a faked ledger; the queue's side is in test_merge_rule_queue.py."""
import itertools
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_queue import MQBase, git  # noqa: E402

from ccbridge import (cli_ledger, config, jobs, merge_checks, merge_own, merge_rule, next_step, orch_board,  # noqa: E402
                      orch_problems, orchestrator, pause, resources, review_need, review_snap, stopall, tasks)
from ccbridge.orch_base import OperationFailed, OrchestratorError  # noqa: E402

LINES = "".join(f"line {i}\n" for i in range(1, 41))


def problem(pid="P1", **more):
    return dict({"id": pid, "title": f"{pid}: a", "status": "done", "verify_cmd": "true", "candidate": "x"}, **more)


class RuleBase(MQBase):
    """`self.ready(name, files)`: a task a rule may merge. `self.states[id]`: its ledger."""
    def setUp(self):
        real = config.load              # `next_step` = `all` is not a value the config takes before the rule has a caller
        load = mock.patch.object(config, "load", side_effect=lambda *a, **k: dict(real(*a, **k), next_step=self.switch))
        load.start()
        self.addCleanup(load.stop)
        super().setUp()
        self.states = {}
        self.limit = 30
        for p in (mock.patch.object(merge_rule, "ledger_state", side_effect=lambda cfg, t: self.states[t.id]),
                  mock.patch.object(merge_checks, "ledger_state", side_effect=lambda cfg, t: self.states[t.id]),
                  mock.patch.object(orch_problems, "_check_where",
                                    side_effect=lambda cfg, t: (t.data["workdir"], self.limit))):
            p.start()
            self.addCleanup(p.stop)

    switch = "all"

    def write_cfg(self, **more):
        (self.home / "beacon").mkdir(exist_ok=True)
        (self.home / "beacon" / "__init__.py").touch()
        super().write_cfg(**dict({"beacon_home": str(self.home), "beacon_python": sys.executable, "auto_round_grace": 0,
                                  "review_risk_paths": {"proj": ["risky/**"]}}, **more))

    def main_commit(self, files, msg="main moved"):
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", msg, cwd=self.repo)

    def put(self, t, rel, text):
        p = Path(t.data["workdir"], rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def merge_main(self, t, commit=False):
        """What a worker does: main merged in and left staged."""
        wd = t.data["workdir"]
        git("add", "-A", cwd=wd)
        git("commit", "-q", "-m", "wip", cwd=wd)
        git("merge", "-q", "--no-commit", "--no-ff", "main", cwd=wd)

    def job(self, t, status="done", why=None):
        j = jobs.new_job("x", "beacon", cwd=t.data["workdir"], task=t.id)
        if why:
            j.end(status, {"why": why})
        else:
            j.update(status=status, ended_ts=time.time())
        t.add_job(j)
        return j

    def ready(self, name, files=None, review=True):
        t = self.task(name, files or {f"{name}.py": "x = 1\n"})
        t.update(status="active")
        self.job(t)
        t.update(allow_passing=[])
        self.states[t.id] = {"questions": [], "problems": [problem()], "pending": [], "proposed": [],
                             "integrity": [True, "ok (1 events)"]}
        if review:
            self.review(t)
        return tasks.resolve(t.id)

    def review(self, t, found=(), became=None, status="done", **more):
        """A review of the work as it is now, its findings and what became of them."""
        t = tasks.resolve(t.id)
        r = tasks.new_task(f"review {t.id}", repo=str(self.repo), mode="beacon")
        r.update(review_of=t.id, status=status, **more)
        pre = review_snap.take(t, r.id, "the review's spec")
        self.stamp = getattr(self, "stamp", time.time() - 10000) + 10       # rounds in order, whatever the clock's grain
        os.utime(pre / "TAKEN", (self.stamp, self.stamp))
        (t.p("reviews") / r.id / "findings.json").write_text(json.dumps(list(found)))
        t.update(lambda d: d.setdefault("reviews", {}).update({r.id: {"findings": dict(became or {})}}))
        return tasks.resolve(r.id)

    def why(self, t, entry=None):
        return merge_rule.why_not(self.cfg, tasks.resolve(t.id), entry)

    def free(self, t, entry=None):
        self.assertIsNone(self.why(t, entry))

    def refused(self, t, rx, entry=None):
        said = self.why(t, entry)
        self.assertIsInstance(said, str)
        self.assertRegex(said, rx)
        self.assertNotIn("could not be checked", said)          # its own sentence, not an error's
        self.assertNotIn("\n", said)


class TestWork(RuleBase):
    """1, 2, 6, 7, 8."""
    def test_merge_rule_a_clean_task_may(self):
        self.free(self.ready("a"))

    def test_merge_rule_switch_other_than_all(self):
        t = self.ready("a")
        for v in ("off", "review", "shadow", None):
            self.cfg["next_step"] = v
            self.refused(t, "next_step is .*not all")

    def test_merge_rule_last_job(self):
        t = self.ready("a")
        for status in ("failed", "stopped", "running"):
            j = self.job(t, status)
            self.refused(t, "did not end by itself")
            j.update(status="done")
        self.free(t)
        self.job(t, "ended", why=next(iter(merge_rule.orch_auto.STOP_WHYS)))
        self.refused(t, "stall or a usage limit")

    def test_merge_rule_abandoned(self):
        t = self.ready("a")
        for status in ("abandoned", "in_progress", "todo", "blocked"):
            self.states[t.id]["problems"] = [problem(), problem("P2", status=status)]
            self.refused(t, f"not every problem is done: P2 is {status}")
        self.states[t.id]["problems"] = []
        self.refused(t, "no problem")

    def test_merge_rule_open_in_the_ledger(self):
        t = self.ready("a")
        for key, rx in (("questions", "question"), ("pending", "waits for a decision"), ("proposed", "waits for a decision")):
            self.states[t.id][key] = [{"id": "P9"}]
            self.refused(t, rx)
            self.states[t.id][key] = []
        self.states[t.id]["integrity"] = [False, "x"]
        self.refused(t, "integrity")
        self.states[t.id]["integrity"] = [True, "ok (1 events)"]
        self.free(t)

    def test_merge_rule_reads_the_ledgers_real_integrity_answer(self):
        t = self.ready("a")
        fake_home = str(Path(__file__).resolve().parent / "fake_beacon")   # the tests' fake beacon
        sys.path.insert(0, fake_home)
        try:
            from beacon import ledger as fake_ledger
        finally:
            sys.path.pop(0)
        run = self.tmp / "runs" / "real-integrity"
        fake_ledger.create(str(run), ["x"], {})
        # the answer as ledgerio's helper takes it: list(L.verify_integrity())
        self.states[t.id]["integrity"] = list(fake_ledger.Ledger.open(str(run)).verify_integrity())
        self.free(t)
        for bad in ([False, "x"], [], None, ["ok"], [1, "x"], "True", {"ok": True}):
            self.states[t.id]["integrity"] = bad
            self.refused(t, "integrity")
        del self.states[t.id]["integrity"]                                 # a missing key is no yes either
        self.refused(t, "integrity")

    def test_merge_rule_waits_for_ve_or_an_error(self):
        t = self.ready("a")
        t.update(needs_ve={"question": "which?"})
        self.refused(t, "decision of Ve")
        t.update(needs_ve=None, finish_error="it broke")
        self.refused(t, "earlier step on it failed: it broke")

    def test_merge_rule_accepted_by_hand(self):
        t = self.ready("a")
        t.log_decision("verify", "P1", "accepted", "looks right")
        self.refused(t, "P1 has a check command but was accepted by hand")

    def test_merge_rule_allow_passing_missing_waits(self):
        t = self.ready("a")
        for bad in (None, "P1", {"P1": True}):
            t.update(allow_passing=bad)
            self.refused(t, "not recorded whether a check was allowed to pass")
        t.update(lambda d: d.pop("allow_passing"))
        self.refused(t, "not recorded whether a check was allowed to pass")

    def test_merge_rule_allow_passing_named(self):
        t = self.ready("a")
        t.update(allow_passing=["P7"])
        self.free(t)
        t.update(allow_passing=["P1"])
        self.refused(t, "check of P1 was allowed to pass")

    def test_merge_rule_hold_merge(self):
        t = self.ready("a")
        t.update(hold_merge="Ve wants to see it first")
        self.refused(t, "marked to wait before its merge: Ve wants to see it first")
        t.update(hold_merge=True)
        self.refused(t, "marked to wait before its merge$")

    def test_merge_rule_kinds_of_work(self):
        t = self.ready("a")
        for change, rx in (({"untrusted": True}, "untrusted"), ({"mast": {"x": 1}}, "untrusted"),
                           ({"mast_auto": {"on": True}}, "untrusted"), ({"allow_labhand": True}, "lab"),
                           ({"had_labhand": True}, "uses the lab"),
                           ({"holds": ["vm"]}, "holds a machine"), ({"token_audit": True}, "token audit"),
                           ({"req": "REQ-1"}, "REQ-1"), ({"no_commit": True}, "without a commit"),
                           ({"mode": "plan"}, "a plan"), ({"review_of": "t1"}, "a review"),
                           ({"worktree": None}, "no worktree")):
            old = {k: t.data.get(k) for k in change}
            t.update(**change)
            self.refused(t, rx)
            t.update(**old)
        self.free(t)
        with mock.patch.object(merge_rule.small_path, "is_small", return_value=True):
            self.refused(t, "short path")

    def test_merge_rule_repository(self):
        t = self.ready("a")
        self.write_cfg(merge_queue={})
        self.refused(t, "no merge queue")
        self.write_cfg(review_risk_paths={"other": ["x"]})
        self.refused(t, "no list of risk paths")

    def test_merge_rule_stopped_paused_usage(self):
        t = self.ready("a")
        with mock.patch.object(stopall, "stopped", return_value=True):
            self.refused(t, "Stop all is on")
        with mock.patch.object(pause, "line", return_value="ccbridge is paused"):
            self.refused(t, "paused")
        with mock.patch.object(orch_board, "usage_waits", return_value=[{"usage": {}}]), \
                mock.patch.object(next_step.digest, "usage_text", return_value="usage limit"):
            self.refused(t, "usage limit")
        t.update(status=tasks.HELD)
        self.refused(t, "it is held")

    def test_merge_rule_command_by_hand(self):
        t = self.ready("a")
        self.cfg["auto_round_grace"] = 600
        t.log_decision("config", t.id, "x=1", "")
        self.refused(t, "only a moment old")
        self.cfg["auto_round_grace"] = 0
        with next_step.by_hand(t, "a command"):
            self.refused(t, "command by hand is running")
        self.free(t)

    def test_merge_rule_error_is_no(self):
        t = self.ready("a")
        self.free(t)
        for obj, name in ((merge_rule, "ledger_state"), (merge_own, "look"), (merge_rule.review_need, "reviews_of"),
                          (merge_rule.next_step, "blocked"), (merge_own, "unseen")):
            for err in (OSError("gone\nfor good"), SystemExit("x"), KeyError("k")):
                with mock.patch.object(obj, name, side_effect=err):
                    said = self.why(t)
                self.assertRegex(said, "^it could not be checked whether it may merge by rule")
                self.assertNotIn("\n", said)
        self.states[t.id] = {}
        self.assertRegex(self.why(t), "could not be checked")
        self.states[t.id] = {"questions": [], "problems": [problem()], "pending": [], "proposed": [],
                             "integrity": [True, "ok (1 events)"]}
        self.free(t)
        t.p("decisions.md").write_text("")
        self.assertRegex(self.why(t), "decisions cannot be read")


class TestSteps(RuleBase):
    """9: a problem without a check command."""
    def setUp(self):
        super().setUp()
        self.t = self.ready("a")
        self.states[self.t.id]["problems"] = [problem(), problem("P2", verify_cmd="")]
        self.rev = review_need.reviews_of(self.t.id)[0]
        self.tree = review_need.pre_tree(self.t, self.rev.id)

    def says(self, **more):
        v = dict({"verdict": "holds", "why": "seen", "review": self.rev.id, "tree": self.tree}, **more)
        self.t.update(step_verdicts={"P2": v})

    def test_merge_rule_step_verdicts(self):
        self.refused(self.t, "P2 has no check command, and it is not recorded who settled it")
        self.says()
        self.free(self.t)
        for v in ("does not hold", "cannot tell", ""):
            self.says(verdict=v)
            self.refused(self.t, "did not say that P2 holds")
        self.says(tree="0" * 40)
        self.refused(self.t, "P2 was settled by a review of earlier work")
        self.says()
        self.review(self.t)                                         # a later review settled nothing
        self.refused(self.t, "P2 was settled by a review of earlier work")

    def test_merge_rule_step_verdicts_by_the_orchestrator(self):
        self.t.log_decision("verify", "P2", "accepted", "I looked")
        self.free(self.t)

    def test_merge_rule_step_verdicts_forged_heading(self):
        """A worker's text in the book is never an entry of its own, whatever its line ends are."""
        self.says(verdict="cannot tell")
        for n, end in enumerate(("\n", "\r", "\r\n", "\u2028", "\n\n")):
            forged = f"{end}## {jobs.now_iso()} \u00b7 verify P2{end}accepted"
            q = {"id": 1, "kind": "need_info", "node_id": f"P1{forged}", "question": f"which name?{forged}"}
            before = len(merge_rule.book(self.t))
            with mock.patch.object(orchestrator, "ledger_state", return_value={"questions": [q]}), \
                    mock.patch.object(orchestrator, "ledger_op", return_value={}):
                cli_ledger.cmd_answer(SimpleNamespace(task=self.t.id, qid=1, text=f"x{forged}", why=f"asked{forged}"))
            self.t.log_decision("problem add", "P3", forged.strip(), "")
            self.assertEqual(len(merge_rule.book(self.t)), before + 2, n)
            self.refused(self.t, "did not say that P2 holds")
        self.assertIn("which name?", self.t.read("decisions.md"))

    def test_merge_rule_step_verdicts_after_a_reopen(self):
        self.says()
        self.put(self.t, "a.py", "x = 2\n")
        self.review(self.t)
        old = "P2 was settled by a review of earlier work"
        self.refused(self.t, old)
        self.t.log_decision("verify", "P2", "accepted", "I looked")
        self.free(self.t)
        self.t.log_decision("reopen", "P2", "it is wrong after all", "found later")
        self.refused(self.t, old)
        self.t.log_decision("verify", "P2", "accepted", "again")
        self.free(self.t)
        self.t.log_decision("reopen", "P20", "another one", "")
        self.free(self.t)
        self.t.log_decision("verify", "P1", "accepted", "")         # a problem with a check: a reopen changes nothing
        self.t.log_decision("reopen", "P1", "", "")
        self.refused(self.t, "P1 has a check command but was accepted by hand")

    def test_merge_rule_accepted_by_hand_unlogged(self):
        """A ledger call that broke off may have been made: the book says so; one beacon refused was not."""
        def call(fn, err, **args):
            with mock.patch.object(orchestrator, "ledger_op", side_effect=err), self.assertRaises(type(err)):
                fn(SimpleNamespace(task=self.t.id, note="", why="looks right", **args))
        self.says()
        call(cli_ledger.cmd_verify, OrchestratorError("verify refused: not pending"), problem="P1", reject=None)
        self.free(self.t)
        self.says(verdict="cannot tell")
        for err in (OperationFailed("ledger op 'verify' timed out after 90 s"), KeyboardInterrupt()):
            call(cli_ledger.cmd_verify, err, problem="P2", reject=None)
            self.refused(self.t, "did not say that P2 holds")       # not known to stand: settles nothing
        self.t.log_decision("verify", "P2", "accepted", "")
        self.free(self.t)
        call(cli_ledger.cmd_reopen, OperationFailed("ledger op 'reopen' timed out"), node="P2")
        self.refused(self.t, "did not say that P2 holds")
        self.says()
        self.free(self.t)
        call(cli_ledger.cmd_verify, OperationFailed("ledger op 'verify' timed out"), problem="P1", reject=None)
        self.refused(self.t, "P1 has a check command but was accepted by hand")


class TestReviews(RuleBase):
    """3 and 4."""
    def test_merge_rule_no_closed_review(self):
        t = self.ready("a", review=False)
        self.refused(t, "no independent review of it is closed")
        t.update(review_skip={"tree": review_need.now_tree(self.cfg, t, fresh=True), "ts": time.time(), "why": "small"})
        self.refused(t, "no independent review of it is closed")    # a skip is no review
        r = self.review(t, status="active")
        self.refused(t, "a review of it is not closed yet")
        r.update(status="abandoned")
        self.refused(t, "no independent review of it is closed")
        r.update(status="done")
        self.free(t)

    def test_merge_rule_doubt_all_rounds(self):
        t = self.ready("a", review=False)
        found = [{"id": "F1", "severity": "medium", "title": "x"}, {"id": "F2", "severity": "low", "title": "y"}]
        first = self.review(t, found)
        self.review(t)                                              # a clean later round settles nothing
        for became in (None, "not reproduced: exit 0", "demo timed out", "skipped: ", "P9"):
            t.update(reviews={first.id: {"findings": {"F1": became} if became else {}}})
            self.refused(t, f"finding F1 .*{first.id} is not settled")
        for became in ("P1", "skipped: not our code"):
            t.update(reviews={first.id: {"findings": {"F1": became}}})
            self.free(t)
        f = t.p("reviews") / first.id / "findings.json"
        f.write_text(json.dumps([{"id": "F3", "severity": None}]))
        self.refused(t, "finding F3")                               # an unknown severity is above low
        f.write_text("{")
        self.assertIsNotNone(self.why(t))

    def test_merge_rule_findings_of_an_abandoned_review(self):
        """`task abandon` keeps the review's folder: what it found there and nobody applied is still open."""
        t = self.ready("a", review=False)
        r = self.review(t, status="abandoned")
        (t.p("reviews") / r.id / "findings.json").unlink()
        t.update(reviews={})
        self.review(t)
        r.update(workdir=None)
        self.free(t)                                                # it never ran
        wd = self.tmp / "rev"
        r.update(workdir=str(wd))
        (wd / "review").mkdir(parents=True)
        self.free(t)                                                # it said nothing
        f = wd / "review" / "findings.json"
        f.write_text(json.dumps([{"id": "F1", "severity": "low", "title": "x"}]))
        self.free(t)
        f.write_text(json.dumps([{"id": "F1", "severity": "high", "title": "data loss"}]))
        self.refused(t, f"finding F1 .high. of review {r.id} is not settled")
        f.write_text("[{")
        self.refused(t, f"findings of review {r.id} cannot be read")
        r.add_job(jobs.new_job("x", "beacon", cwd=str(self.tmp), task=r.id))
        r.update(workdir=str(self.tmp / "gone"), status="abandoned")
        self.refused(t, "abandoned and its folder is gone")

    def fix_round(self, was, now):
        """Review 1 saw LINES + `was`; main merged in, the file is `now` then and g.py changed; review 2 is of the fix round."""
        self.n = getattr(self, "n", 0) + 1
        f, g = f"f{self.n}.py", f"g{self.n}.py"
        self.main_commit({f: LINES}, "the file")
        t = self.ready(f"r{self.n}", {f: LINES + was, g: "g = 1\n"}, review=False)
        first = self.review(t)
        self.main_commit({f: "top\n" + LINES})
        self.merge_main(t)
        self.put(t, f, now)
        self.put(t, g, "g = 2\n")
        self.review(t, review_since=first.id)
        return t, f

    def test_merge_rule_fix_round_reorder_not_shown(self):
        top = "top\n" + LINES
        for was, now in (("check()\nact()\n", top + "act()\ncheck()\n"),                # order alone: not in the patch
                         ("check()\nact()\n", top + "act()\ncheck()\nmore()\n"),        # in it, but only for more()
                         ("check()\nact()\n", "top\ncheck()\nact()\n" + LINES)):       # the same lines at another place
            t, f = self.fix_round(was, now)
            self.refused(t, f"was not shown that the task's own lines changed their order or place since .*: {f}$")
            self.review(t)                                          # a whole review sees it
            self.free(t)

    def test_merge_rule_fix_round_move_beside_a_change(self):
        """An own line moved past main's code keeps the order of the own lines; another own change names the file."""
        for now in ("top\n" + LINES.replace("\n", "\ncheck()\n", 1) + "more()\n",            # more() alone is in the patch
                    "top\n" + LINES.replace("\n", "\ncheck()\n", 1).rsplit("\n", 2)[0] + "\n"):    # a line of main's gone
            t, f = self.fix_round("check()\n", now)
            self.refused(t, f"was not shown that the task's own lines changed their order or place since .*: {f}$")
            self.review(t)                                          # a whole review sees it
            self.free(t)

    def pairs(self, main_too):
        """Each pair of (moved, reordered, added, removed) of own lines in one file, in one fix round after a merge of main."""
        def moved(own, code):
            own.remove("c()")
            code.insert(30, "c()")

        def reordered(own, code):
            i = own.index("a()")
            own[i:i + 2] = "b()", "a()"
        kinds = {"moved": moved, "reordered": reordered, "added": lambda own, code: code.append("new()"),
                 "removed": lambda own, code: own.remove("d()")}
        for pair in itertools.combinations(kinds, 2):
            with self.subTest(pair=pair, main_too=main_too):
                own, code = ["d()", "a()", "b()", "c()"], LINES.splitlines()
                was = code[:20] + own + code[20:]
                for k in pair:
                    kinds[k](own, code)
                now = code[:20] + own + code[20:]
                self.n = getattr(self, "n", 0) + 1
                f, other = f"p{self.n}.py", f"o{self.n}.py"
                self.main_commit({f: LINES}, "the file")
                t = self.ready(f"t{self.n}", {f: "\n".join(was) + "\n"}, review=False)
                first = self.review(t)
                self.main_commit({f if main_too else other: "top\n" + LINES})
                self.merge_main(t)
                self.free(t)
                self.put(t, f, "\n".join(["top"] * main_too + now) + "\n")
                self.refused(t, f"saw: {f}$")
                self.review(t, review_since=first.id)
                if pair == ("added", "removed"):                    # the patch shows it all
                    self.free(t)
                else:
                    self.refused(t, f"was not shown .* order or place since .*: {f}$")
                    self.review(t)                                  # one of its whole own patch
                    self.free(t)

    def test_merge_rule_fix_round_pairs_main_in_the_file(self):
        self.pairs(True)

    def test_merge_rule_fix_round_pairs_main_elsewhere(self):
        self.pairs(False)

    def test_merge_rule_conflict_by_hand_is_not_reviewed(self):
        """Main changed the line beside the own one: git cannot say where that belongs, so the same own line is no proof."""
        code = LINES.splitlines()
        for more in ("", "more()\n"):                               # not named in the fix round's patch, and named
            self.n = getattr(self, "n", 0) + 1
            f = f"c{self.n}.py"
            self.main_commit({f: LINES}, "the file")
            t = self.ready(f"u{self.n}", {f: "\n".join(code[:20] + ["check()"] + code[20:]) + "\n"}, review=False)
            first = self.review(t)
            theirs = code[:19] + ["main()"] + code[20:]
            self.main_commit({f: "\n".join(theirs) + "\n"})
            with self.assertRaises(subprocess.CalledProcessError):
                self.merge_main(t)
            self.put(t, f, "\n".join(theirs[:30] + ["check()"] + theirs[30:]) + "\n" + more)
            git("add", "-A", cwd=t.data["workdir"])
            self.refused(t, f"saw: {f}$")
            self.review(t, review_since=first.id)
            self.refused(t, f"was not shown .* order or place since .*: {f}$")
            self.review(t)
            self.free(t)

    def test_merge_rule_fix_round_binary(self):
        """A binary file is named as a whole; where main changed it too nothing can be redone."""
        for main_too in (False, True):
            self.n = getattr(self, "n", 0) + 1
            f = f"b{self.n}.bin"
            self.main_commit({f: "0\0\n"}, "the file")
            t = self.ready(f"v{self.n}", {f: "1\0\n"}, review=False)
            first = self.review(t)
            self.main_commit({f if main_too else f"w{self.n}.py": "2\0\n"})
            if main_too:
                with self.assertRaises(subprocess.CalledProcessError):
                    self.merge_main(t)
            else:
                self.merge_main(t)
            self.put(t, f, "3\0\n")
            git("add", "-A", cwd=t.data["workdir"])
            self.review(t, review_since=first.id)
            self.refused(t, "was not shown") if main_too else self.free(t)

    def test_merge_rule_fix_round_shown(self):
        """A fix round after a merge of main that the patch shows whole, equal lines among them, is covered."""
        was = "a()\n\nb()\n\nc()\n"
        for now in (was, "a()\n\nb()\n\nnew()\n\nc()\n", "a()\n\nc()\n"):
            self.free(self.fix_round(was, "top\n" + LINES + now)[0])

    def test_merge_rule_rounds_at_most_three(self):
        t = self.ready("a", review=False)
        for n in range(4):
            self.put(t, "a.py", f"x = {n}\n")
            self.review(t)
            self.free(t) if n < 3 else self.refused(t, "4 review rounds, more than 3")

    def test_merge_rule_small_fix_after_review(self):
        t = self.ready("a", {"a.py": LINES, "notes.md": "one\n"})
        self.free(t)
        self.put(t, "a.py", LINES + "one more\n")
        self.refused(t, "not what review .* saw: a.py")
        self.put(t, "a.py", LINES)
        self.put(t, "notes.md", "two\n")
        self.refused(t, "saw: notes.md")
        self.put(t, "notes.md", "one\n")
        self.put(t, "docs/new.md", "new\n")
        self.refused(t, "saw: docs/new.md")
        Path(t.data["workdir"], "docs/new.md").unlink()
        os.chmod(Path(t.data["workdir"], "a.py"), 0o755)
        self.refused(t, "saw: a.py")
        os.chmod(Path(t.data["workdir"], "a.py"), 0o644)
        self.free(t)
        Path(t.data["workdir"], "notes.md").unlink()
        self.refused(t, "saw: notes.md")

    def test_merge_rule_main_merged_in_is_not_its_work(self):
        t = self.ready("a", {"a.py": "x = 1\n"})
        self.main_commit({"risky/main.py": "y = 1\n", "big.py": LINES})
        self.merge_main(t)
        self.free(t)

    def test_merge_rule_side_branch(self):
        t = self.ready("a")
        wd = t.data["workdir"]
        git("add", "-A", cwd=wd)
        git("commit", "-q", "-m", "wip", cwd=wd)
        self.free(t)
        git("checkout", "-q", "-b", "side", "main", cwd=wd)
        Path(wd, "side.py").write_text("z = 1\n")
        git("add", "-A", cwd=wd)
        git("commit", "-q", "-m", "side", cwd=wd)
        git("checkout", "-q", t.data["branch"], cwd=wd)
        git("merge", "-q", "--no-commit", "--no-ff", "side", cwd=wd)
        self.refused(t, "saw: side.py")
        git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "merged", cwd=wd)
        self.refused(t, "saw: side.py")

    def test_merge_rule_own_patch_order(self):
        self.main_commit({"f.py": LINES}, "the file")
        t = self.ready("a", {"f.py": LINES + "one\ntwo\n"})
        self.main_commit({"f.py": "top\n" + LINES})
        self.merge_main(t)
        self.free(t)
        self.put(t, "f.py", "top\n" + LINES + "two\none\n")         # the same lines, another order
        self.refused(t, "saw: f.py")
        self.put(t, "f.py", "top\none\ntwo\n" + LINES)              # the same lines in order, another place
        self.refused(t, "saw: f.py")
        self.put(t, "f.py", "top\n" + LINES + "one\ntwo\n")
        self.free(t)

    def test_merge_rule_edit_in_the_second_of_the_index(self):
        """An edit of the same size in the second of the last `git add`: git sees it by the time of its index alone."""
        t = self.ready("a", {"f.py": "one\n"}, review=False)
        wd, then = t.data["workdir"], int(time.time()) - 100
        git("config", "core.trustctime", "false", cwd=wd)           # the test cannot set a ctime; at work it is the same second
        os.utime(Path(wd, "f.py"), (then, then))
        git("add", "-A", cwd=wd)
        os.utime(review_need.index_path(wd), (then, then))
        self.review(t)
        self.free(t)
        self.put(t, "f.py", "two\n")
        os.utime(Path(wd, "f.py"), (then, then))
        self.refused(t, "saw: f.py")

    def test_merge_rule_partial_review(self):
        """A review whose own base is given (`review new --base`) saw only a part."""
        t = self.ready("a", review=False)
        wd = t.data["workdir"]
        git("add", "-A", cwd=wd)
        git("commit", "-q", "-m", "wip", cwd=wd)
        self.put(t, "b.py", "b\n")
        self.review(t, review_base=git("rev-parse", "HEAD", cwd=wd).strip())
        self.refused(t, "saw only the part")
        t = self.ready("c", review=False)
        self.review(t, review_since="t0-gone")
        self.refused(t, "cannot be found")


class TestRisk(RuleBase):
    """5."""
    def test_merge_rule_risk_path(self):
        self.refused(self.ready("a", {"risky/x.py": "x\n"}), "risk path: risky/x.py")
        self.write_cfg(review_risk_paths={"proj": ["nothing"]})     # the config cannot shorten the code's own list
        for n, path in enumerate(("ccbridge/next_merge.py", "ccbridge/cli_next.py", "ccbridge/review_need.py",
                                  "ccbridge/orch_auto.py", "ccbridge/orch_review.py", "ccbridge/merge_rule.py",
                                  "ccbridge/mergeq_run.py", "ccbridge/config.py", "ccbridge/orchestrator_rules/a/b.md",
                                  "tests/run_suite.sh", "tests/suite_tmp.py", "tests/premerge.py", "tests/run_parallel.py",
                                  "tests/conftest.py")):
            self.assertEqual(merge_rule.risky(self.cfg, str(self.repo), [path, "ccbridge/x.py"]), [path])
            if n < 2:
                self.refused(self.ready(f"n{n}", {path: "x\n"}), f"risk path: {path}")

    def test_merge_rule_risk_deleted_file(self):
        self.main_commit({"risky/old.py": "x\n"})
        t = self.ready("a", review=False)
        Path(t.data["workdir"], "risky/old.py").unlink()
        self.review(t)
        self.refused(t, "risk path: risky/old.py")

    def test_merge_rule_risk_all_rounds(self):
        """The risk file came in the first round, the last review saw only the fix round."""
        t = self.ready("a", {"risky/x.py": "x\n"}, review=False)
        first = self.review(t)
        self.put(t, "b.py", "b\n")
        self.review(t, review_since=first.id)
        self.refused(t, "risk path: risky/x.py")

    def test_merge_rule_risk_md_and_claude(self):
        for n, path in enumerate(("CLAUDE.md", "sub/CLAUDE.md", ".claude/rules/x.md", "risky/readme.md")):
            t = self.ready(f"m{n}", {path: "text\n"}, review=False)
            self.review(t)
            self.refused(t, f"risk path: {path}")

    def test_merge_rule_changes_nothing(self):
        t = self.ready("a", review=False)
        Path(t.data["workdir"], "a.py").unlink()
        self.review(t)
        self.refused(t, "changes nothing")


class TestRunAgain(RuleBase):
    def again(self, t):
        return merge_checks.run_again(self.cfg, tasks.resolve(t.id))

    def test_merge_rule_verify_again(self):
        t = self.ready("a")
        self.states[t.id]["problems"] = [problem(verify_cmd=f'echo "$BEACON_CANDIDATE" >> {self.tmp}/ran', candidate="it's $x"),
                                         problem("P2", verify_cmd=f"pwd >> {self.tmp}/ran")]
        rule, why = self.again(t)
        self.assertEqual(why, "")
        self.assertEqual((self.tmp / "ran").read_text(), f"it's $x\n{t.data['workdir']}\n")
        self.assertEqual(sorted(rule), ["patch", "review", "since", "tree"])
        self.free(t, {"task": t.id, "rule": rule, "enqueued_ts": time.time()})

    def test_merge_rule_verify_again_fails_or_hangs(self):
        t = self.ready("a")
        self.states[t.id]["problems"] = [problem(), problem("P2", verify_cmd="echo no such luck; exit 3")]
        self.assertEqual(self.again(t), (None, "the check of P2 fails when it runs again (exit 3: no such luck)"))
        self.limit = 0.3
        self.states[t.id]["problems"] = [problem(verify_cmd="sleep 60")]
        self.assertEqual(self.again(t), (None, "the check of P1 did not end within 0.3 s when it ran again"))
        self.states[t.id] = {}
        self.assertRegex(self.again(t)[1], "^its checks could not run again")

    def test_merge_rule_verify_again_changes_the_tree(self):
        t = self.ready("a")
        self.states[t.id]["problems"] = [problem(verify_cmd="echo more >> a.py")]
        self.assertEqual(self.again(t), (None, "its work changed while its checks ran again"))

    def test_merge_rule_verify_again_holds_no_lock(self):
        """While a check runs, a command by hand, the queue's state and the start lock are free."""
        t = self.ready("a")

        def check(*_a, **_k):
            with next_step.by_hand(t, "x"), resources.lock():
                merge_checks.mergeq.update("proj", lambda st: None)
                t.update(note_seen=True)
            return {"exit": 0, "timed_out": False, "tail": "", "seconds": 0}
        with mock.patch.object(merge_checks.ledgerio, "run_check", side_effect=check) as ran:
            _rule, why = self.again(t)
        self.assertEqual((why, ran.call_count), ("", 1))
