# -*- coding: utf-8 -*-
"""Eureka in `watch` / `tick` (docs/design/EUREKA.md "Watch event lines", "Placement" cli_watch / orch_board): the
event lines and to whom they go (Factory: req_input, req_done until acked, req_budget_exhausted, req_nopane,
goal_locked; Eureka: req_new, req_reply, req_budget_exhausted), once per watch process (a second process prints
req_done again until the ack), the Factory skipping `--req` task items unless their REQ has no pane, the Eureka pane's
watch / tick starting only its repo's `--req` tasks, tick releasing waiting tasks on any terminal REQ and reaping
idle panes (Factory only). Hermetic: scratch CCBRIDGE_HOME, fake beacon; the caller's role is patched."""
import contextlib
import os
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eureka_tasks import EurekaBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import cli_board, cli_watch, config, eureka_store as store, jobs, orch_reqtasks, orchestrator  # noqa: E402
from ccbridge import orch_base, tasks, termsess, webterm  # noqa: E402
from ccbridge import orch_board  # noqa: E402
from test_eureka_store import BRIEF  # noqa: E402


def watch_lines(rounds=1):
    lines = []
    cli_watch.watch(config.load(), rounds=rounds, interval=0, window=False, out=lines.append, sleep=lambda s: None)
    return lines


def eureka(repo):
    return mock.patch.object(orchestrator, "eureka_caller", return_value=("eureka", os.path.realpath(repo)))


class WatchBase(EurekaBase):
    def setUp(self):
        super().setUp()
        from ccbridge import bootinfo           # the scheduler's memory guard: never this Mac's real memory
        p = mock.patch.object(bootinfo, "memory_ok", lambda cfg: (True, "swap free 9000 MB, memory free 50%"))
        p.start()
        self.addCleanup(p.stop)

    def queued(self, *more, repo=None, req=None):
        """A task created while no slot is free (queued, no job)."""
        cfg = dict(config.load(), max_parallel=0)
        t, _lines = orchestrator.create_task(cfg, str(repo or self.repo), "queued work", "spec", "- [ ] P1 work\n",
                                             window=False, req=req)
        self.assertEqual(t.status(), "queued")
        return t

    def other_repo(self):
        repo = self.tmp / "other"
        repo.mkdir()
        git("init", "-q", "-b", "main", cwd=repo)
        (repo / "x").write_text("x\n")
        git("add", "-A", cwd=repo)
        git("commit", "-q", "-m", "init", cwd=repo)
        return repo



class FactoryEvents(WatchBase):
    def test_req_input_and_done_once_per_process_until_ack(self):
        rid = self.experiment()
        self.ok("req", "ask", rid, "--question", "Which task set?")
        first = watch_lines(rounds=2)
        inp = [ln for ln in first if "req_input" in ln]
        self.assertEqual(len(inp), 1, first)
        self.assertIn('Eureka asks: "Which task set?"', inp[0])
        self.assertIn(f"`ccbridge req reply {rid} --answer ...`", inp[0])
        self.ok("req", "reply", rid, "--answer", "smoke")
        self.ok("req", "fail", rid, "--why", "the harness broke down")
        lines = watch_lines(rounds=2)
        done = [ln for ln in lines if "req_done" in ln]
        self.assertEqual(len(done), 1, lines)                  # once per process
        self.assertIn(f"{rid}: req_done: failed verdict None", done[0])
        self.assertIn('default "keep current"', done[0])
        self.assertLessEqual(len(done[0]), cli_watch.LINE_MAX)
        self.assertEqual(len([ln for ln in watch_lines() if "req_done" in ln]), 1)     # a second process: again
        self.ok("req", "ack", rid, "--none", "--why", "keep the current approach")
        self.assertEqual([ln for ln in watch_lines() if "req_done" in ln], [])          # acked: never again

    def test_next_step_by_verdict(self):
        r = {"state": "completed"}
        self.assertIn("ONE implementation task", orch_reqtasks._next_step("REQ-1", dict(r, verdict="adopt")))
        self.assertIn("conditions", orch_reqtasks._next_step("REQ-1", dict(r, verdict="adopt_conditional")))
        rej = orch_reqtasks._next_step("REQ-1", dict(r, verdict="reject"))
        self.assertIn("--none", rej)
        self.assertIn("old approach", rej)
        inc = orch_reqtasks._next_step("REQ-1", dict(r, verdict="inconclusive"))
        self.assertIn("ask Ve", inc)
        self.assertIn("--follow-up REQ-1", inc)

    def test_goal_locked_to_factory_only(self):
        self.ok("goal", "new", "--repo", self.repo, "--title", "Faster builds")
        self.ok("goal", "brief", "G-1", "--file", self.file("brief.md", BRIEF))
        self.ok("goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")
        lines = watch_lines(rounds=2)
        g = [ln for ln in lines if "goal_locked" in ln]
        self.assertEqual(len(g), 1, lines)
        self.assertIn('G-1: goal_locked: "Faster builds"', g[0])
        self.assertIn("discovery REQs may be created", g[0])
        with eureka(self.repo):
            self.assertEqual([ln for ln in watch_lines() if "goal_locked" in ln], [])

    def test_waiting_task_has_no_event(self):
        rid = self.experiment()
        self.new("--after", rid)
        t = self.newest()
        lines = watch_lines()
        self.assertFalse(any(ln.startswith(orch_board.named(t.id)) for ln in lines), lines)
        self.assertIsNone(cli_watch.event_line({"id": t.id, "attention": f"chờ {rid}"},
                                               f"state:waiting_req:None:"))

    def test_factory_skips_req_task_items_unless_nopane(self):
        rid = self.experiment()
        self.new("--req", rid, "--set", "x=1")
        t = self.newest()
        self.wait_ended(t)                       # review: an item with a state signal
        from ccbridge import orch_board
        live = mock.patch.object(orch_board, "_live_eurekas",          # G-13: hidden only while its Eureka lives
                                 return_value={("eureka", os.path.realpath(store.read_req(rid)["repo"]), None)})
        with live:
            lines = watch_lines()
        self.assertFalse(any(ln.startswith(orch_board.named(t.id)) for ln in lines), lines)
        self.assertFalse(any("req_nopane" in ln for ln in lines), lines)
        old = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 400))   # jobs.now_iso format
        store.update_req(rid, lambda d: None)
        doc = store.read_req(rid)
        doc["updated"] = old
        from ccbridge import jobs
        jobs.write_json(store.req_dir(rid) / "req.json", doc)
        lines = watch_lines()
        nopane = [ln for ln in lines if "req_nopane" in ln]
        self.assertEqual(len(nopane), 1, lines)
        self.assertIn(f"`ccbridge eureka open --repo {doc['repo']}`", nopane[0])
        self.assertTrue(any(ln.startswith(orch_board.named(t.id)) for ln in lines), lines)       # no pane: the Factory handles it
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True), live:
            self.assertEqual([ln for ln in watch_lines() if "req_nopane" in ln or ln.startswith(orch_board.named(t.id))], [])


class UntakenBusy(WatchBase):
    """No `req_untaken` while Eureka works another REQ of the same repo and its pane has run a turn since it started
    (so it is not stuck at a prompt)."""
    def old_req(self, **kw):
        rid = self.experiment(rule=False, **kw)
        doc = store.read_req(rid)
        doc["created"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 3600))   # now_iso format
        jobs.write_json(store.req_dir(rid) / "req.json", doc)
        return rid

    def pane(self, turn=60):
        """A live Eureka pane of the repo (only its host's identity faked), whose last turn came `turn` s after its
        host started (None: no turn yet, as at a startup prompt)."""
        d = termsess.pane_path(webterm.repo_key(str(self.repo)), termsess.EUREKA_PANE)
        d.mkdir(parents=True, exist_ok=True)
        started = time.time() - 600
        jobs.write_json(d / "state.json", {"repo": os.path.realpath(self.repo), "started": started})
        jobs.write_json(d / "role.json", {"role": "eureka", "repo": os.path.realpath(self.repo)})   # listed
        jobs.write_json(d / "activity.json", {} if turn is None else {"turn": started + turn})
        return mock.patch.object(orch_base, "_known_pane_hosts", return_value={4242: (d, "tag", "start")})

    def untaken(self, turn=60):
        """-> the REQ ids a Factory watch (pane running) prints `req_untaken` for."""
        with self.pane(turn):
            return sorted(ln.split(":")[0] for ln in watch_lines() if ": req_untaken: " in ln)

    def test_untaken_busy_working(self):
        waiting, taken = self.old_req(), self.old_req(question="Is old faster?")
        self.assertEqual(self.untaken(), sorted([waiting, taken]))
        store.transition(taken, "working", "eureka")
        self.assertEqual(self.untaken(), [])

    def test_untaken_busy_input_required_keeps_the_other_lines(self):
        waiting, taken = self.old_req(), self.old_req(question="Is old faster?")
        store.transition(taken, "working", "eureka")
        self.ok("req", "ask", taken, "--question", "Which task set?")
        self.assertEqual(store.read_req(taken)["state"], "input_required")
        with self.pane():
            lines = watch_lines()
        self.assertEqual([ln.split(": ")[:2] for ln in lines if ln.startswith("REQ-")], [[taken, "req_input"]], lines)
        with self.pane(), eureka(self.repo):
            self.assertTrue(any(ln.startswith(f"{waiting}: req_new: ") for ln in watch_lines()))

    def test_untaken_busy_idle_repo_still_warns(self):
        waiting, ended = self.old_req(), self.old_req(question="Is old faster?")
        store.transition(ended, "canceled", "factory", "the question is moot now")
        self.assertEqual(self.untaken(), [waiting])

    def test_untaken_busy_in_another_repo_does_not_silence(self):
        waiting, elsewhere = self.old_req(), self.old_req(question="Is old faster?")
        store.transition(elsewhere, "working", "eureka")
        other = os.path.realpath(self.other_repo())
        store.update_req(elsewhere, lambda d: d.update(repo=other))
        self.assertEqual(self.untaken(), [waiting])

    def test_untaken_fresh_pane_without_a_turn_warns_despite_a_working_req(self):
        waiting, left_over = self.old_req(), self.old_req(question="Is old faster?")
        store.transition(left_over, "working", "eureka")        # by an earlier pane; the new one sits at a prompt
        self.assertEqual(self.untaken(turn=None), [waiting])
        self.assertEqual(self.untaken(), [])                    # it ran a turn: at no prompt

    def test_untaken_fresh_pane_turn_before_its_host_started_does_not_count(self):
        waiting, left_over = self.old_req(), self.old_req(question="Is old faster?")
        store.transition(left_over, "working", "eureka")
        self.assertEqual(self.untaken(turn=-60), [waiting])
        self.assertEqual(self.untaken(turn=0), [])

    def test_untaken_fresh_pane_that_ran_a_turn_still_warns_when_no_req_is_worked(self):
        waiting = self.old_req()
        self.assertEqual(self.untaken(), [waiting])


def open_req(repo, rid="REQ-90"):
    """A minimal open REQ of `repo` (read by eureka_pane.open_reqs): a waiting pane is kept only while one exists."""
    import json
    d = config.home() / "eureka" / "reqs" / rid
    d.mkdir(parents=True, exist_ok=True)
    (d / "req.json").write_text(json.dumps({"id": rid, "repo": str(repo), "state": "submitted",
                                            "created": jobs.now_iso(), "updated": jobs.now_iso()}))


class EurekaPaneWaitsForWiring(WatchBase):
    """`req new` / `eureka_pane.ensure_open` while a checkout-mode task is open on the repo: the pane is not opened;
    the Factory gets ONE `req_wiring` line (watch) and tick's NEEDS YOU line; tick opens the pane once the task ended."""

    def setUp(self):
        super().setUp()
        self.ensure_open.stop()                          # the real one: its wiring check is under test

    def test_eureka_pane_waits_for_wiring_watch_line_tick_and_open_after_end(self):
        from ccbridge import eureka_pane
        cfg = dict(config.load(), max_parallel=0)
        t, _lines = orchestrator.create_task(cfg, str(self.repo), "checkout work", "spec", "- [ ] P1 work\n",
                                             window=False)
        self.assertIs(t.data["worktree"], False)
        open_req(self.repo)                                # the REQ whose `req new` opens the pane
        posts = []
        with mock.patch.object(eureka_pane, "_post", lambda c, real, op, keep=None: posts.append(op) or "running"):
            state = eureka_pane.ensure_open(config.load(), str(self.repo))
            self.assertTrue(state.startswith(f"waiting: the checkout holds task {t.id}'s wiring"), state)
            self.assertEqual(posts, [])
            lines = [ln for ln in watch_lines(rounds=2) if "req_wiring" in ln]
            self.assertEqual(lines, [f"repo: req_wiring: the checkout holds task {t.id}'s wiring; the Eureka "
                                     f"pane of repo starts after {t.id} ends or moves to a worktree"])
            self.assertEqual(posts, [])                    # watch's tick rounds: the task is still open
            self.assertIn("req_wiring", self.tick_out().partition("NEEDS YOU")[2])
            self.wait_ended(t)
            orchestrator.abandon_task(t, config.load(), "the pane's turn")     # tears the task's wiring down
            self.assertEqual(eureka_pane.leftover_wiring(str(self.repo)), [])
            out = self.tick_out()
        self.assertEqual(posts, ["open"])
        self.assertIn(f"Eureka pane of repo: running (task {t.id} ended or moved)", out)
        self.assertNotIn("req_wiring", out)


class ReqTaskTick(WatchBase):
    """`tick` and a `--req` task's attention items: Eureka's while the REQ's repo has a pane, like `watch`."""

    def setUp(self):
        super().setUp()
        from ccbridge import orch_board                     # G-13: the shared REQs' Eureka (pane 7) lives
        p = mock.patch.object(orch_board, "_live_eurekas", return_value={("eureka", os.path.realpath(self.repo), None)})
        p.start()
        self.addCleanup(p.stop)

    def reviewed_req_task(self):
        rid = self.experiment()
        self.new("--req", rid, "--set", "x=1")
        t = self.newest()
        self.wait_ended(t)                       # review: "all problems settled", an attention item
        return rid, t

    def tick(self):
        """-> (the board's lines about tasks, the NEEDS YOU part, ids of tick_items' items)."""
        board, _, needs = self.ok("tick", "--no-window", "--rows").partition("NEEDS YOU")       # rows: the task lines
        _text, items = orchestrator.tick_items(config.load(), window=False)
        return board, needs, [i["id"] for i in items]

    def test_req_task_hidden_in_tick_while_pane_lives(self):
        rid, t = self.reviewed_req_task()
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True):
            board, needs, ids = self.tick()
        line = [ln for ln in board.splitlines() if t.id in ln]
        self.assertEqual(len(line), 1, board)
        self.assertIn(f" · Eureka {rid}", line[0])
        self.assertNotIn(t.id, needs)
        self.assertNotIn(t.id, ids)
        self.assertIn("Nothing needs the orchestrator right now.", board)

    def test_req_task_hidden_in_tick_until_nopane(self):
        rid, t = self.reviewed_req_task()
        doc = store.read_req(rid)
        doc["created"] = doc["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 400))
        jobs.write_json(store.req_dir(rid) / "req.json", doc)
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=False):
            board, needs, ids = self.tick()
        self.assertIn(f"req_nopane", needs)
        self.assertIn(f"{orch_board.named(t.id)}: all problems settled", needs)
        self.assertIn(t.id, ids)
        self.assertIn(f" · Eureka {rid}", board)

    def test_req_task_hidden_in_tick_wait_does_not_return_for_it(self):
        _rid, t = self.reviewed_req_task()
        self.another_running_job()
        # an empty baseline: every item the tick sees is fresh, as if it appeared during the wait
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True), \
                mock.patch.object(cli_board, "_tick_baseline", return_value={}):
            code, out, err = self.run_cli("tick", "--no-window", "--wait", "1", "--interval", "0.2")
        self.assertEqual(code, 3, out + err)
        self.assertNotIn(f"{t.id}: ", out)

    def another_running_job(self):
        """Another task's job keeps running: only a fresh item ends a `tick --wait`."""
        with mock.patch.dict(os.environ, {"FAKE_BEACON_SLEEP": "60"}):
            self.new("--worktree", "yes")
        other = self.newest()
        self.addCleanup(self.run_cli, "task", "abandon", other.id, "--why", "the test is over")
        self.assertEqual(other.status(), "running")

    def test_req_task_hidden_in_tick_wait_returns_when_its_req_ends_mid_wait(self):
        rid, t = self.reviewed_req_task()
        self.another_running_job()
        rounds = []

        def end_req(_cfg):                      # the REQ ends in the wait's 2nd round, after the baseline
            rounds.append(1)
            if len(rounds) == 2:
                store.transition(rid, "canceled", "eureka", "test")
            return []

        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True), \
                mock.patch.object(orch_reqtasks, "reap_panes", side_effect=end_req):
            code, out, err = self.run_cli("tick", "--no-window", "--wait", "5", "--interval", "0.2")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(rounds), 2, out)
        self.assertIn(f"{orch_board.named(t.id)}: all problems settled", out)

    def test_req_task_visible_to_eureka_in_its_tick_wait_baseline(self):
        _rid, t = self.reviewed_req_task()
        self.another_running_job()
        me = ("eureka", os.path.realpath(self.repo))        # listed before the wait began: not fresh
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True), \
                mock.patch.object(orch_reqtasks, "caller", return_value=me):
            code, out, err = self.run_cli("tick", "--no-window", "--wait", "1", "--interval", "0.2")
        self.assertEqual(code, 3, out + err)
        self.assertIn(f"{orch_board.named(t.id)}: all problems settled", out)

    def test_req_task_hidden_in_tick_start_after_a_resource_wait(self):
        rid = self.experiment()
        t = self.queued(req=rid)
        t.update(waiting_for=["gpu"], queued_reason="gpu is held")     # as a start refused for a resource leaves it
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True):
            text, items = orchestrator.tick_items(config.load(), window=False)
        self.assertIn(f"started queued task {t.id}", text)
        self.assertEqual([i for i in items if i["id"] == t.id], [])
        self.wait_ended(tasks.resolve(t.id))

    def test_req_task_hidden_in_tick_not_after_req_cancel(self):
        rid, t = self.reviewed_req_task()
        orchestrator.req_fail(rid, "Eureka could not answer this experiment")
        for alive in (False, True):             # a terminal REQ is nobody's to handle, pane or not
            with mock.patch.object(orch_reqtasks, "pane_alive", return_value=alive):
                board, needs, ids = self.tick()
            self.assertIn(f"{orch_board.named(t.id)}: all problems settled", needs)
            self.assertIn(t.id, ids)
            self.assertIn(f" · {rid} failed", board)
            self.assertNotIn(f"Eureka {rid}", board)
        # canceled: `req cancel` abandons the REQ's own open tasks, so nothing is left waiting for anyone
        rid, t = self.reviewed_req_task()
        self.ok("req", "cancel", rid, "--why", "the Factory no longer needs this experiment")
        self.assertEqual(tasks.resolve(t.id).status(), "abandoned")
        board, needs, ids = self.tick()
        self.assertNotIn(t.id, needs)
        self.assertNotIn(t.id, ids)

    def test_req_task_hidden_in_tick_not_after_req_cancel_start_after_a_resource_wait(self):
        rid = self.experiment()
        t = self.queued(req=rid)
        t.update(waiting_for=["gpu"], queued_reason="gpu is held")
        def end_req(_cfg):                       # after the start, before the board: a canceled REQ starts nothing
            store.transition(rid, "canceled", "eureka", "test")
            return []

        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True), \
                mock.patch.object(orch_reqtasks, "reap_panes", side_effect=end_req):
            _text, items = orchestrator.tick_items(config.load(), window=False)
        signals = [s for i in items if i["id"] == t.id for s in i["signals"]]
        self.assertTrue(any(s.startswith("started:") for s in signals), items)
        self.wait_ended(tasks.resolve(t.id))

    def test_req_task_visible_to_eureka_in_its_tick(self):
        rid, t = self.reviewed_req_task()
        me = ("eureka", os.path.realpath(self.repo))
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True), \
                mock.patch.object(orch_reqtasks, "caller", return_value=me):
            board, needs, ids = self.tick()
        self.assertIn(f"{orch_board.named(t.id)}: all problems settled", needs)
        self.assertIn(t.id, ids)
        self.assertIn(f" · Eureka {rid}", board)


class NoStore(WatchBase):
    def test_watch_round_creates_no_eureka_dir(self):
        self.assertEqual(watch_lines(), [])
        self.assertFalse((config.home() / "eureka").exists())

    def test_budget_usd_never_in_exponent_form(self):
        r = {"id": "REQ-9", "budget": {"sessions": 2, "usd": 1234567.0}}
        with mock.patch.object(orch_reqtasks, "usage", return_value={"sessions": 0, "usd": 0.0}):
            self.assertIn("budget_usd=1234567", orch_reqtasks.req_sets(r))


class EurekaEvents(WatchBase):
    def test_req_new_reply_budget_to_eureka_of_its_repo(self):
        rid = self.experiment(rule=False, budget_sessions="1")
        other = self.other_repo()
        with eureka(other):
            self.assertEqual(watch_lines(), [])                        # another repo's REQ: nothing
        with eureka(self.repo):
            lines = watch_lines(rounds=2)
        new = [ln for ln in lines if "req_new" in ln]
        self.assertEqual(len(new), 1, lines)
        self.assertIn(f'{rid}: req_new: experiment on repo: "Is new faster?": `ccbridge req show {rid}`', new[0])
        self.ok("req", "take", rid)
        self.ok("req", "ask", rid, "--question", "Which arms?")
        with eureka(self.repo):
            self.assertFalse(any("req_input" in ln for ln in watch_lines()))   # the Factory's event
        self.ok("req", "reply", rid, "--answer", "base and new")
        with eureka(self.repo):
            lines = watch_lines(rounds=2)
        self.assertEqual([ln for ln in lines if "req_reply" in ln],
                         [f"{rid}: req_reply: answer to question 1: `ccbridge req show {rid}`"])
        self.ok("req", "rule", rid, "--file", self.file("rule.json", __import__("test_eureka_tasks").RULE))
        self.new("--req", rid)
        self.wait_ended(self.newest())
        with eureka(self.repo):
            lines = watch_lines(rounds=3)
        b = [ln for ln in lines if "req_budget_exhausted" in ln]
        self.assertEqual(b, [f"{rid}: req_budget_exhausted: sessions 1/1 usd 0.50/20.00: Eureka returns "
                             "inconclusive or cancels"])
        self.assertEqual(len([ln for ln in watch_lines(rounds=2) if "req_budget_exhausted" in ln]), 1)  # Factory too

    def test_eureka_watch_starts_only_its_repo_req_tasks(self):
        rid = self.experiment()
        other = self.other_repo()
        plain = self.queued()
        mine = self.queued(req=rid)
        tid = tasks.new_task("anchor", repo=os.path.realpath(other)).id
        out = self.ok("req", "new", "--repo", other, "--title", "t", "--kind", "experiment", "--question", "q", "--decision", "d",
                      "--from-task", tid, "--default", "keep")
        rid2 = out.split()[0]
        self.ok("req", "rule", rid2, "--file", self.file("rule2.json", __import__("test_eureka_tasks").RULE))
        foreign = self.queued(repo=other, req=rid2)
        with eureka(self.repo):
            lines = watch_lines()
        self.assertEqual(plain.status(), "queued")
        self.assertEqual(foreign.status(), "queued")
        self.assertEqual(len(mine.jobs), 1)
        self.assertFalse(any(ln.startswith(orch_board.named(plain.id)) or ln.startswith(orch_board.named(foreign.id)) for ln in lines), lines)
        # its tick (cli `tick`, role from orch_reqtasks.caller) starts only those too, and reaps / releases nothing
        reaped = []
        fake = types.ModuleType("ccbridge.eureka_pane")
        fake.reap = lambda cfg: reaped.append(1) or ["closed idle Eureka pane of x"]
        with pane_module(fake), \
                mock.patch.object(orch_reqtasks, "caller", return_value=("eureka", os.path.realpath(self.repo))):
            out = self.tick_out()
        self.assertEqual(reaped, [])
        self.assertEqual(plain.status(), "queued")
        self.assertEqual(foreign.status(), "queued")
        with pane_module(fake):
            out = self.tick_out()
        self.assertEqual(reaped, [1])
        self.assertIn("closed idle Eureka pane of x", out)
        self.assertEqual(len(plain.jobs), 1)


@contextlib.contextmanager
def pane_module(mod):
    """`ccbridge.eureka_pane` as `mod` (None: not importable). `from . import eureka_pane` returns the package's
    attribute once the real module was imported by an earlier test, so both the attribute and sys.modules change."""
    import ccbridge
    missing = object()
    old = vars(ccbridge).get("eureka_pane", missing)
    with mock.patch.dict(sys.modules, {"ccbridge.eureka_pane": mod}):
        if mod is None:
            vars(ccbridge).pop("eureka_pane", None)
        else:
            ccbridge.eureka_pane = mod
        try:
            yield
        finally:
            vars(ccbridge).pop("eureka_pane", None)
            if old is not missing:
                ccbridge.eureka_pane = old


class TickTests(WatchBase):
    def test_release_on_ack_every_terminal_state(self):
        for end in ("completed", "failed", "canceled", "rejected"):
            rid = self.experiment(question=f"q {end}?", rule=False)
            self.new("--after", rid)
            t = self.newest()
            fields = {"verdict": "reject"} if end == "completed" else {}
            store.transition(rid, end, "eureka", "test", **fields)
            self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])          # terminal, not acked
            self.assertEqual(t.status(), "waiting_req")
            store.update_req(rid, lambda d: d.update(ack={"task": None, "none": True, "at": "x", "why": "w"}))
            self.assertEqual(orch_reqtasks.release_waiting(config.load()),
                             [f"released task {t.id}: {rid} {end}, acked (queued)"])
            self.assertEqual(t.status(), "queued")
        self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])

    def test_release_on_ack_not_released_by_watch_while_unacked(self):
        rid = self.experiment(rule=False)
        self.new("--after", rid)
        t = self.newest()
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        lines = watch_lines(rounds=3)
        self.assertEqual(t.status(), "waiting_req")
        self.assertEqual(t.jobs, [])
        done = [ln for ln in lines if "req_done" in ln]
        self.assertEqual(len(done), 1, lines)
        self.assertIn(f"waiting tasks start after `req ack`: {t.id}", done[0])
        self.ok("req", "ack", rid, "--none", "--why", "the waiting task goes on unchanged")
        lines = watch_lines(rounds=2)
        self.assertEqual(len(t.jobs), 1)
        self.assertFalse(any("req_done" in ln for ln in lines), lines)

    def test_open_states_keep_waiting(self):
        rid = self.experiment(rule=False)
        self.new("--after", rid)
        t = self.newest()
        for _ in ("submitted", "working", "input_required"):
            self.assertEqual(orch_reqtasks.release_waiting(config.load()), [])
            st = store.read_req(rid)["state"]
            nxt = {"submitted": "working", "working": "input_required"}.get(st)
            if nxt:
                store.transition(rid, nxt, "eureka", "test")
        self.assertEqual(t.status(), "waiting_req")

    def test_reap_error_is_one_line_and_missing_module_nothing(self):
        with pane_module(None):
            self.assertEqual(orch_reqtasks.reap_panes(config.load()), [])
        fake = types.ModuleType("ccbridge.eureka_pane")
        fake.reap = mock.Mock(side_effect=OSError("board down"))
        with pane_module(fake):
            self.assertEqual(orch_reqtasks.reap_panes(config.load()), ["eureka: reap failed: OSError: board down"])


class FilteredWatch(WatchBase):
    """Review round 2 F03: `watch --task / --plan` still prints the REQ / goal events of the watched tasks."""

    def lines(self, task_ids=(), plan_ids=()):
        out = []
        cli_watch.watch(config.load(), task_ids, plan_ids, rounds=1, interval=0, window=False, out=out.append,
                        sleep=lambda s: None)
        return out

    def test_task_and_plan_filters_keep_their_req_and_goal_events(self):
        rid = self.experiment()
        self.new("--after", rid)
        waiting = self.newest()
        other = self.other_repo()
        with store.reqs_lock():                       # a REQ of another repo asking a question
            store.create_req({"id": "REQ-9", "key": "k9", "kind": "discovery", "repo": os.path.realpath(other),
                              "state": "input_required", "budget": {"sessions": 6, "usd": 20.0}, "tasks": [],
                              "blocks": [], "history": [], "input": [{"question": "Which corpus?", "answer": None}]})
        stranger = tasks.new_task("elsewhere", repo=os.path.realpath(other))
        stranger.update(status="review")
        self.ok("goal", "new", "--repo", self.repo, "--title", "Faster builds")
        self.ok("goal", "brief", "G-1", "--file", self.file("brief.md", BRIEF))
        self.ok("goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")
        self.ok("req", "fail", rid, "--why", "the harness broke down")
        mine = self.lines({waiting.id})
        self.assertTrue(any(ln.startswith(f"{rid}: req_done") for ln in mine), mine)
        self.assertTrue(any(ln.startswith("G-1: goal_locked") for ln in mine), mine)
        self.assertFalse(any("REQ-9" in ln for ln in mine), mine)        # another repo's REQ
        theirs = self.lines({stranger.id})
        self.assertTrue(any(ln.startswith("REQ-9: req_input") for ln in theirs), theirs)
        self.assertFalse(any(rid in ln or "G-1" in ln for ln in theirs), theirs)
        # a plan whose task waits for the REQ; and a REQ that blocks a watched task, whatever its repo
        plan = tasks.new_task("plan", mode="plan", workdir=str(self.tmp))
        tasks.resolve(waiting.id).update(plan=plan.id)
        self.assertTrue(any(ln.startswith(f"{rid}: req_done") for ln in self.lines((), {plan.id})))
        store.update_req("REQ-9", lambda d: d.update(blocks=[waiting.id]))
        self.assertTrue(any(ln.startswith("REQ-9: req_input") for ln in self.lines({waiting.id})))


class Untaken(WatchBase):
    """A REQ still `submitted` `UNTAKEN_AFTER` s after `req new` while its repo's Eureka pane runs (it may sit at Claude
    Code's folder-trust prompt, which ccbridge never answers): one req_untaken line, Factory only."""

    def age(self, rid, seconds):
        old = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - seconds))   # jobs.now_iso format
        doc = store.read_req(rid)
        doc["created"] = doc["updated"] = old
        from ccbridge import jobs
        jobs.write_json(store.req_dir(rid) / "req.json", doc)

    def test_req_untaken_once_to_factory_only_while_pane_runs(self):
        rid = self.experiment(rule=False)
        self.assertEqual(orch_reqtasks.UNTAKEN_AFTER, 300)
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True):
            self.assertFalse(any("req_untaken" in ln for ln in watch_lines()))        # fresh: not yet
            self.age(rid, 301)
            lines = watch_lines(rounds=3)
            self.assertEqual([ln for ln in lines if "req_untaken" in ln],
                             [f"{rid}: req_untaken: not taken by Eureka for 5 min; the pane may wait on a prompt "
                              "(folder trust): ask Ve to answer it in the board's Terminal tab"])
            with eureka(self.repo):
                self.assertFalse(any("req_untaken" in ln for ln in watch_lines()))    # Factory only
            self.ok("req", "take", rid)
            self.assertFalse(any("req_untaken" in ln for ln in watch_lines()))        # taken: gone
        rid2 = self.experiment("Second?", rule=False)
        self.age(rid2, 400)
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=False):      # no pane: req_nopane instead
            lines = watch_lines()
        self.assertFalse(any("req_untaken" in ln for ln in lines), lines)
        self.assertTrue(any(ln.startswith(f"{rid2}: req_nopane") for ln in lines), lines)

    def test_req_untaken_and_nopane_in_tick_factory_only(self):
        rid = self.experiment(rule=False)
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True):
            self.assertNotIn("req_untaken", self.ok("tick", "--no-window"))       # fresh: not yet
            self.age(rid, 301)
            out = self.ok("tick", "--no-window")
            self.assertIn(f"{rid}: req_untaken: not taken by Eureka for 5 min", out)
            text, items = orchestrator.tick_items(config.load(), window=False)
            self.assertEqual([i["signals"] for i in items if i["id"] == rid], [["req:untaken"]])
            with mock.patch.object(orch_reqtasks, "caller", return_value=("eureka", os.path.realpath(self.repo))):
                self.assertNotIn("req_untaken", self.ok("tick", "--no-window"))   # Factory only
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=False):
            out = self.ok("tick", "--no-window")
        self.assertIn(f"{rid}: req_nopane: no Eureka pane", out)
        self.assertNotIn("req_untaken", out)


class TickReqSignals(WatchBase):
    """The Factory's tick lists every REQ / goal signal `watch` delivers; an Eureka caller's tick and the board none."""

    def needs(self):
        return self.ok("tick", "--no-window").partition("NEEDS YOU")[2]

    def signals(self):
        _text, items = orchestrator.tick_items(config.load(), window=False)
        return {(i["id"], s) for i in items for s in i["signals"]}

    def every_signal(self):
        """req_done (REQ a, with a waiting task), req_input (REQ b), req_budget_exhausted (REQ b), goal_locked."""
        done = self.experiment(rule=False)
        self.new("--after", done)
        waiting = self.newest()
        self.ok("req", "fail", done, "--why", "the harness broke down")
        asks = self.experiment("Second?", rule=False)
        self.ok("req", "take", asks)
        self.ok("req", "ask", asks, "--question", "Which task set?")
        store.update_req(asks, lambda d: d.update(tasks=["t-used"], budget={"sessions": 0, "usd": 0.0}))
        self.lock_goal()
        return done, asks, waiting

    def test_tick_shows_factory_req_signals_with_actions_done_until_ack(self):
        done, asks, waiting = self.every_signal()
        items = orch_reqtasks.eureka_items(config.load(), "factory")
        lines = [ln for i in items for ln in i["lines"].values()]
        needs = self.needs()
        for ln in lines:
            self.assertIn(f"\n  {ln}", needs)
        for name in (f"{done}: req_done", f"{asks}: req_input", f"{asks}: req_budget_exhausted", "G-1: goal_locked"):
            self.assertEqual(needs.count(name), 1, needs)
        self.assertIn(f"`ccbridge req reply {asks} --answer ...`", needs)
        line = [ln for ln in needs.splitlines() if "req_done" in ln][0]
        self.assertIn(waiting.id, line)
        self.assertIn("read result.md, put the decision in the waiting tasks' specs, `req ack` once", line)
        # watch reads tick's items first: its line stays the capped one, once
        watched = [ln for ln in watch_lines(rounds=2) if "req_done" in ln]
        self.assertEqual(watched, [ln for ln in lines if "req_done" in ln])
        self.ok("req", "ack", done, "--none", "--why", "keep the current approach")
        needs = self.needs()
        self.assertNotIn("req_done", needs)
        self.assertIn("req_input", needs)

    def wait_with_event(self, event):
        """`tick --wait` beside a running job; `event` happens in its 2nd round. -> (code, out, rounds)."""
        rounds = []

        def reap(_cfg):
            rounds.append(1)
            if len(rounds) == 2 and event:
                event()
            return []

        with mock.patch.object(orch_reqtasks, "reap_panes", side_effect=reap):
            code, out, err = self.run_cli("tick", "--no-window", "--wait", "2", "--interval", "0.2")
        return code, out + err, len(rounds)

    def another_running_job(self):
        ReqTaskTick.another_running_job(self)

    def test_tick_shows_factory_req_signals_wait_returns_for_a_new_one_only(self):
        asks = self.experiment(rule=False)
        done = self.experiment("Second?", rule=False)
        self.ok("req", "take", asks)
        self.another_running_job()
        events = {
            "req_input": lambda: self.ok("req", "ask", asks, "--question", "Which task set?"),
            "req_budget_exhausted": lambda: store.update_req(
                asks, lambda d: d.update(tasks=["t-used"], budget={"sessions": 0, "usd": 0.0})),
            "req_done": lambda: store.transition(done, "failed", "eureka", "test"),
            "goal_locked": self.lock_goal,
        }
        for name, event in events.items():
            code, out, rounds = self.wait_with_event(event)
            self.assertEqual((code, rounds), (0, 2), f"{name}: {out}")
            self.assertIn(name, out)
        code, out, _rounds = self.wait_with_event(None)        # all seen before this wait: it runs out
        self.assertEqual(code, 3, out)
        for name in events:
            self.assertIn(name, out)

    def lock_goal(self):
        self.ok("goal", "new", "--repo", self.repo, "--title", "Faster builds")
        self.ok("goal", "brief", "G-1", "--file", self.file("brief.md", BRIEF))
        self.ok("goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")

    def test_tick_req_signals_not_for_eureka(self):
        self.every_signal()
        names = ("req_done", "req_input", "req_budget_exhausted", "goal_locked")
        me = ("eureka", os.path.realpath(self.repo))
        with mock.patch.object(orch_reqtasks, "caller", return_value=me):
            out = self.ok("tick", "--no-window")
            self.assertEqual(self.signals(), set())
        board = self.ok("board")
        for name in names:
            self.assertNotIn(name, out)
            self.assertNotIn(name, board)


if __name__ == "__main__":
    unittest.main()
