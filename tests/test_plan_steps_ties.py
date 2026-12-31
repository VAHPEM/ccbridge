# -*- coding: utf-8 -*-
"""A plan's steps and its tasks by hand: `task new --step`, `plan link` with several tasks, `plan done`; and every reader of `links`."""
import unittest
from unittest import mock

from plan_steps_world import World

from ccbridge import boardfacts, cli, cli_next, jobtokens, orch_nextplan, plan_links, plan_notice, plan_rule, plan_ties, tasks, watch_round, webapi, webparts, \
    webplans, webread
from ccbridge.orch_base import OrchestratorError


class TestPlanStepsHandOut(World):
    def new(self, *more, check=True):
        return self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck), "--worktree", "no", *more,
                       check=check)

    def refused(self, p, *more):
        n = len(tasks.all_tasks())
        r = self.new("--plan", p.id, *more, check=False)
        self.assertEqual((r.returncode, len(tasks.all_tasks())), (2, n), r.stderr)
        self.assertNotIn("links", p.data)
        return r.stderr

    def test_plan_step_hand_out_ties_the_task(self):
        p = self.plan(3)
        before = {t.id for t in tasks.all_tasks()}
        out = self.new("--plan", p.id, "--step", "P1,P3").stdout
        t = self.only_new_task(before)
        self.assertIn(f"P1, P3 -> {t.id}", out)
        self.assertEqual(p.data["links"], {"P1": t.id, "P3": t.id})
        self.assertEqual(t.data["plan"], p.id)
        self.assertNotIn("step_wanted", t.data)
        self.assertIn(f"plan {p.id} · P1, P3", self.cc("task", "show", t.id).stdout)

    def test_a_decided_step_takes_a_measuring_task(self):
        p = self.plan(3)
        said = self.refused(p, "--step", "P1", "--kind", "measure")
        self.assertIn("Eureka's work", said)
        self.cc("plan", "decide", p.id, "P1", "--no-req", "Ve chose the value, this only confirms it", "--why", "Ve said so")
        self.new("--plan", p.id, "--step", "P1", "--kind", "measure")
        self.assertIn("P1", p.data["links"])

    def test_plan_step_missing_step_is_refused_and_lists_the_open_ones(self):
        p = self.plan(3)
        self.cc("plan", "done", p.id, "P2", "--why", "it was measured")
        said = self.refused(p)
        for text in ("--step P<n>", "P1: step 1", "P3: step 3", "--step none --step-why"):
            self.assertIn(text, said)
        self.assertNotIn("P2: step 2", said)

    def test_plan_step_unknown_step_writes_nothing(self):
        p = self.plan()
        for step, why in (("P9", "no step P9"), ("P1,P9", "no step P9"), ("1", "not a plan step"), ("P1,,P2", "not a plan step"),
                          ("", "not a plan step")):
            self.assertIn(why, self.refused(p, "--step", step), step)
        self.assertIn("--step none only", self.refused(p, "--step", "P1", "--step-why", "because of this"))
        r = self.new("--step", "P1", check=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("go with --plan", r.stderr)
        rows = [dict(r, status="abandoned") for r in plan_ties.rows(self.cfg, p)]
        with mock.patch.object(plan_ties, "rows", return_value=rows), self.assertRaisesRegex(OrchestratorError, "P1 of .* is abandoned"):
            plan_ties.asked(self.cfg, p.id, "P1")

    def test_plan_step_none_needs_a_reason(self):
        p = self.plan()
        for more in ((), ("--step-why", ""), ("--step-why", "short")):
            self.assertIn("--step none needs --step-why", self.refused(p, "--step", "none", *more))

    def test_plan_step_none_is_kept_and_shown(self):
        p = self.plan()
        before = {t.id for t in tasks.all_tasks()}
        self.new("--plan", p.id, "--step", "none", "--step-why", "a repair on the side")
        t = self.only_new_task(before)
        self.assertEqual((t.data["plan"], t.data["step_none"]), (p.id, "a repair on the side"))
        self.assertIn("no step of it: a repair on the side", self.cc("task", "show", t.id).stdout)
        plan_ties.link_plan(p.id, "P1", t.id)
        self.assertNotIn("step_none", t.data)

    def test_plan_step_a_plan_without_steps_asks_for_none(self):
        p = self.plan()
        with mock.patch.object(plan_ties, "rows", return_value=[]):
            self.assertEqual(plan_ties.asked(self.cfg, p.id), {})
        self.assertEqual(plan_ties.asked(self.cfg, p.id, free=True), {})

    def test_plan_step_a_tie_cut_off_is_written_at_the_tick(self):
        p = self.plan()
        t = self.task(plan=p.id, step_wanted=["P2"])
        t.update(created_ts=1)
        self.sweep()
        self.assertEqual(p.data["links"], {"P2": t.id})
        self.assertNotIn("step_wanted", t.data)

    def test_plan_step_worker_cannot(self):
        p = self.plan()
        for args in (("done", p.id, "P1", "--why", "it was measured"), ("link", p.id, "P1", p.id)):
            r = self.cc("plan", *args, check=False, extra_env={"CLAUDECODE": "1"})
            self.assertEqual(r.returncode, 2)
            self.assertIn("refused", r.stderr)
        self.assertEqual(self.evidence(p), [])


class TestPlanStepsSeveral(World):
    def test_plan_step_has_several_tasks(self):
        p = self.plan()
        a, b = self.task(p, "P1", "P2"), self.task(p, "P1")
        self.assertEqual(p.data["links"], {"P1": [a.id, b.id], "P2": a.id})
        plan_ties.link_plan(p.id, "P1", b.id)                       # twice is once
        self.assertEqual(plan_links.of(p.data["links"], "P1"), [a.id, b.id])
        self.assertIn(f"P1 -> {a.id} + {b.id}, P2 -> {a.id}", self.cc("task", "show", p.id).stdout)

    def test_plan_step_clear_removes_one_task(self):
        p = self.plan()
        a, b = self.task(p, "P1", "P2"), self.task(p, "P1")
        self.assertIn(f"still linked: {b.id}", plan_ties.link_plan(p.id, "P1", a.id, clear=True))
        self.assertEqual(p.data["links"], {"P1": b.id, "P2": a.id})
        self.assertEqual(a.data["plan"], p.id)                      # P2 has it
        plan_ties.link_plan(p.id, "P1", a.id)
        plan_ties.link_plan(p.id, "P1", clear=True)
        self.assertEqual(p.data["links"], {"P2": a.id})
        self.assertNotIn("plan", b.data)

    def test_plan_step_old_link_form_is_read(self):
        old, new = {"P1": "a", "P2": "b"}, {"P1": ["a", "b", "a", 7], "P2": "b", "P3": None, "P4": []}
        self.assertEqual([plan_links.of(old, "P1"), plan_links.of(new, "P1"), plan_links.of(new, "P3"), plan_links.of(None, "P1")],
                         [["a"], ["a", "b"], [], []])
        self.assertEqual((plan_links.ids(old), plan_links.ids(new)), (["a", "b"], ["a", "b"]))
        self.assertEqual((plan_links.clean(old), plan_links.clean(new)), (old, {"P1": ["a", "b"], "P2": "b"}))
        self.assertEqual(plan_links.steps_of(new, "b"), ["P1", "P2"])
        self.assertEqual(plan_links.changed(old, "P1", []), {"P2": "b"})
        self.assertEqual(plan_links.changed(old, "P1", ["a"]), old)

    def test_plan_step_every_reader_knows_several_tasks(self):
        p = self.plan()
        a, b, free = self.task(p, "P1"), self.task(p, "P1"), self.task(plan=p.id)
        root = str(self.tmp / "runs")
        run, _ = webparts._static(p.data, p.id, root)
        self.assertEqual(run["links"], {"P1": [a.id, b.id]})
        plan = {"id": p.id, "links": run["links"], "steps": {}, "graph": "", "title": "x", "project": "repo"}
        rows = {t.id: {"id": t.id, "status": "running", "kind": "task", "plan": p.id, "created": "", "title": t.id} for t in (a, b, free)}

        def look(mod, method):
            c = next(c for c in vars(mod).values() if isinstance(c, type) and c.__module__ == mod.__name__ and method in vars(c))
            o = c.__new__(c)
            o.root, o.of_task, o.runs, o.reviews, o.data, o.children = root, rows, {}, {}, {t: {} for t in rows}, {p.id: list(rows.values())}
            return o
        self.assertEqual([(t and t["id"], steps) for t, steps, _n in look(webplans, "members").members(plan)],
                         [(a.id, ["P1"]), (b.id, ["P1"]), (None, ["P2"]), (free.id, [])])
        f = look(boardfacts, "median")
        with mock.patch.object(type(f), "task", lambda _s, tid, _t: tid):
            self.assertEqual([x if isinstance(x, str) else x["ref"] for x in f.tasks(plan)], [a.id, b.id, "P2", free.id])
        b.update(needs_ve={"text": "x"})
        eyes = mock.Mock(by_id={t.id: t for t in (a, b, free)}, parts={})
        eyes.graph.return_value = {"nodes": [{"id": "P1", "status": "todo"}, {"id": "P2", "status": "todo"}], "questions": []}
        steps = next(f for f in vars(orch_nextplan).values() if "open steps, None when" in (getattr(f, "__doc__", "") or ""))
        self.assertEqual(steps(eyes, p), [("P1", True), ("P2", False)])
        with mock.patch.object(jobtokens, "of_task", side_effect=lambda t: {"id": t.id}), \
                mock.patch.object(jobtokens, "add", side_effect=lambda total, u: (total or []) + [u["id"]]):
            self.assertEqual(jobtokens.of_plan(p), sorted([a.id, b.id]))
        b.update(plan=None, needs_ve={"question": "x"})        # the notice knows it by its step alone
        with watch_round.anew():
            found = {tid: asks for tid, _run, asks, _done in plan_notice.look(self.tmp / "none")}
        self.assertEqual([i.split(":")[2] for i in found[p.id]], [b.id])


class TestPlanStepsDone(World):
    def test_plan_step_done_by_one_command(self):
        p = self.plan()
        out = self.cc("plan", "done", p.id, "P2", "--why", "measured: 41 ms on both").stdout
        self.assertIn("P2 done", out)
        self.assertEqual((self.status(p, "P1"), self.status(p, "P2")), ("todo", "done"))
        self.assertIn("measured: 41 ms on both", self.evidence(p)[-1]["content"])
        self.assertEqual({e["actor"] for e in self.ledger(p)["events"]}, {"orchestrator"})
        self.assertIn("measured: 41 ms on both", self.decisions(p))
        r = self.cc("plan", "done", p.id, "P2", "--why", "measured again now", check=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("is done already", r.stderr)

    def test_plan_step_done_is_refused_with_an_open_task(self):
        p = self.plan()
        t = self.task(p, "P1")
        r = self.cc("plan", "done", p.id, "P1", "--why", "looks good to me", check=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn(t.id, r.stderr)
        for step, why in (("P9", "it was measured"), ("x", "it was measured"), ("P2", "ok")):
            self.assertEqual(self.cc("plan", "done", p.id, step, "--why", why, check=False).returncode, 2)
        self.assertEqual(self.evidence(p), [])

    def test_plan_step_done_is_refused_with_a_task_that_cannot_be_read(self):
        p = self.plan()
        t = self.task(p, "P1")
        with mock.patch.object(type(t), "data", property(lambda s, real=type(t).data: {} if s.id == t.id else real.__get__(s))):
            with self.assertRaisesRegex(Exception, f"open work: {t.id}.*cannot be read"):
                plan_ties.plan_done(self.cfg, p.id, "P1", "looked at everything")
        self.assertEqual((self.status(p, "P1"), self.evidence(p)), ("todo", []))

    def test_plan_step_done_with_a_red_check_stays_open(self):
        p = self.plan()
        self.check(p, "P1", "echo not yet; false")
        r = self.cc("plan", "done", p.id, "P1", "--why", "it was measured", check=False, extra_env={"FAKE_VERIFY": "run"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("not yet", r.stdout)
        self.assertNotEqual(self.status(p, "P1"), "done")

    def test_plan_step_board_and_command_line_count_the_same(self):
        p = self.plan(3)
        self.end(self.task(p, "P1"))
        self.end(self.task(p, "P2"))
        self.sweep()
        n = webread.graph_counts(webread.read_graph(p.data["beacon_run"] + "/graph.json"))
        self.assertEqual((n["done"], n["total"]), (2, 3))
        self.assertIn("2/3", self.cc("board").stdout)
        run = next(r for r in webapi.runs_doc(str(self.tmp / "runs"))["runs"] if r["id"] == p.id)
        self.assertEqual((run["done"], run["total"]), (2, 3))

    def test_plan_step_rules_stand_back_from_the_command(self):
        self.assertTrue({("plan", "done"), ("plan", "propose")} <= cli_next.BY_HAND)
        args = cli.build_parser().parse_args(["plan", "done", self.plan().id, "P1", "--why", "it was measured"])
        with mock.patch.object(cli_next.next_step, "by_hand") as held:
            cli_next.hand(args)
        self.assertEqual(held.call_count, 1)
        self.assertFalse(plan_rule.items([]))


if __name__ == "__main__":
    unittest.main()
