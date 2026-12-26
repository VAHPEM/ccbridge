# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 5, step 5a): plans, links, priority, decisions, reviews and their findings, with the results the
files give. Most of it is the files' own tests run once more on the tables (`store_both.StoreOn`); test_adopt_plan, test_orphan_plan,
test_plan_handoff and test_handoff_mine (adopt, orphans, give) have both settings in their fixture."""
import json
import os
from unittest import mock

import store_both
import store_cluster
import test_names_cli
import test_plan_decisions
import test_plan_link
import test_plan_priority
import test_review_loop
import test_review_need
import test_tasks

from ccbridge import config, next_step, orch_comm, orch_decisions, orch_give, req_plan, store, store_plans, tasks
from test_store_tasks_core import on  # noqa: F401  (`on` is a fixture)


class TestStoreTasksPlansLink(store_both.StoreOn, test_plan_link.TestPlanLink):
    test_plan_link_runs_json_lists_tasks_under_plan = None                      # the board's reader: step 4


class TestStoreTasksPlansNew(store_both.StoreOn, test_plan_link.TestTaskNewPlan):
    pass


class TestStoreTasksPlansPriority(store_both.StoreOn, test_plan_priority.PlanPriorityTest):
    # `resources._data_of` reads the plan's task.json: step 6
    test_task_and_review_take_the_plans_priority_at_scheduling_time = test_board_shows_prio_only_when_not_normal = None


class TestStoreTasksPlansDecisions(store_both.StoreOn, test_plan_decisions.TestChecklist):
    pass


class TestStoreTasksPlansOwnWork(store_both.StoreOn, test_tasks.TestPlans):
    test_watch_does_not_hand_beacon_home_to_claude_and_its_mcp_servers = None   # its child has a PYTHONPATH of its own: no client

    def test_plan_tracks_the_orchestrators_own_work_and_serves_the_graph(self):
        """The board server that `plan new` starts gets this repository as its whole PYTHONPATH: it finds the client where
        `ccbridge store setup` puts it."""
        client = self.tmp / "h" / ".local" / "share" / "ccbridge" / os.path.basename(store.client_dir())
        client.parent.mkdir(parents=True)
        client.symlink_to(store_cluster.client())
        self.env["HOME"] = str(self.tmp / "h")
        super().test_plan_tracks_the_orchestrators_own_work_and_serves_the_graph()


class TestStoreTasksPlansNames(store_both.StoreOn, test_names_cli.TestNamesCmd):
    pass


class TestStoreTasksPlansSkip(store_both.StoreOn, test_review_need.TestSkip):
    pass


class TestStoreTasksPlansReview(store_both.StoreOn, test_review_loop.ReviewBase):
    def rows(self, sql):
        return self.db.admin(sql)

    test_partial = test_review_loop.TestReviewRound2.test_rl_partial_add_then_retry_records_it
    test_defect = test_review_loop.TestReviewApply.test_rl_apply_defect_becomes_problem_round_continue_finish
    test_idempotent = test_review_loop.TestReviewEdges.test_rl_idempotent_second_apply_adds_nothing
    test_skip = test_review_loop.TestReviewEdges.test_rl_skip_recorded_in_round
    test_malformed = test_review_loop.TestReviewEdges.test_rl_malformed_findings_refused_change_nothing


class TestStoreTasksPlansRows(store_both.StoreOn, test_plan_link.PlanLinkBase):
    """What the tables say after it."""

    def test_decided_again_is_a_new_row(self):
        p, _ = self.plan()
        self.cc("plan", "decide", p.id, "P1", "--no-req", "a plain bug, nothing to measure", "--why", "first")
        self.cc("plan", "decide", p.id, "P1", "--build", "--why", "second")
        self.assertEqual(self.db.admin("SELECT step, kind, reason FROM decisions ORDER BY rev"),
                         [("P1", "no_req", "a plain bug, nothing to measure"), ("P1", "build", None)])
        self.assertEqual({s: e["kind"] for s, e in orch_decisions.read(p).items()}, {"P1": "build"})
        self.assertIn("(was ", p.read("decisions.md"))
        self.assertEqual(self.db.admin("SELECT count(*) FROM events WHERE plan_id = %s AND kind = 'decision'", (p.id,)), [(2,)])

    def test_a_finding_is_one_row_and_one_event(self):
        t = tasks.new_task("work")
        r = tasks.new_task("review", review_of=t.id)
        f = {"id": "F1", "severity": "high", "title": "it loses\na line"}
        t.finding(r, f, "problem P4 not added: busy")
        t.finding(r, f, "P4")
        self.assertEqual(self.db.admin("SELECT review_id, id, task_id, severity, state, title, doc ->> 'result' FROM findings"),
                         [(r.id, "F1", t.id, "high", "problem", "it loses a line", "P4")])
        self.assertEqual(self.db.admin("SELECT task_id, text, person FROM events WHERE kind = 'finding'"), [(t.id, "F1 (high): it loses a line", "ve")])

    def test_the_earliest_marker_names_the_plan_and_a_poll_reads_none(self):
        a, b = tasks.new_task("a", mode="plan"), tasks.new_task("b", mode="plan")
        ids, req = [a.id, b.id], {"kind": "req", "req": "REQ-1", "reason": None, "by": "x", "why": ""}
        store_plans.mark(a, {"P1": dict(req, at="2026-12-10T09:00:00+0700")})
        store_plans.mark(b, {"P1": dict(req, at="2026-12-12T09:00:00+0700")})
        req_plan.forget()
        self.assertEqual(req_plan._earliest(ids), {"REQ-1": a.id})
        real, seen = store_plans.marks, []
        store_plans.marks = lambda t: seen.append(t.id) or real(t)
        self.addCleanup(setattr, store_plans, "marks", real)
        self.assertEqual((req_plan._earliest(ids), seen), ({"REQ-1": a.id}, []))          # nothing changed: no plan is read
        store_plans.marks = real
        store_plans.mark(b, {"P1": dict(req, at="2026-12-01T09:00:00+0700")})
        store_plans.marks = lambda t: seen.append(t.id) or real(t)
        self.assertEqual((req_plan._earliest(ids), seen), ({"REQ-1": b.id}, [b.id]))      # only the one that changed

    def test_the_rule_notices_a_change(self):
        t = tasks.new_task("work")
        was = next_step._stamp(t, "m")
        self.assertEqual(next_step._stamp(t, "m"), was)
        t.update(x=1)
        now = next_step._stamp(t, "m")
        t.log_decision("hold", t.id, "x", "")
        self.assertEqual(len({was, now, next_step._stamp(t, "m")}), 3)

    def test_the_dossiers_folder_is_empty(self):
        p, _ = self.plan()
        t, _ = self.new_task(None, None, "--plan", p.id)
        self.assertEqual(sorted(f.name for f in (config.tasks_dir() / p.id).iterdir()), [])
        self.assertEqual(json.loads(json.dumps(t.data))["plan"], p.id)


def test_store_tasks_plans_a_handoff_stands_when_only_its_log_line_fails(on, tmp_path, monkeypatch):  # noqa: F811
    """The pane runs and the plan carries the offer: the command says so, whatever becomes of the line in the decisions book."""
    p, repo = tasks.new_task("plan", repo=str(tmp_path), mode="plan", status="active"), str(tmp_path)
    for name, fn in dict(_caller=lambda: "r/p1", finish=lambda *a: None, _plans=lambda refs, who: ([p], repo), _waits=lambda p: False,
                         first_message=lambda *a: "m", _host=lambda *a: None).items():
        monkeypatch.setattr(orch_give, name, fn)
    for name, fn in dict(stopped_why=lambda: "", terminal_repos=lambda: {repo: "k"}, new_pane=lambda rows, givers: rows[1], start_pane=lambda *a: "running",
                         started_ours=lambda *a: True, _log=lambda *a: None).items():
        monkeypatch.setattr(orch_give.orch_handoff, name, fn)
    monkeypatch.setattr(orch_comm, "_dir", lambda: tmp_path)
    for error in (OSError("disk full"), store.Down("the store does not answer (nothing was changed)")):
        failed = mock.Mock(side_effect=error)
        monkeypatch.setattr(tasks.Task, "log_decision", failed)
        assert orch_give.mine([p.id])[0].startswith("started ") and failed.called
        assert p.data["handoff"]["to"].endswith("/p2")
