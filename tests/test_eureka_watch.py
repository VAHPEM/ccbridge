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

from ccbridge import cli_watch, config, eureka_store as store, orch_reqtasks, orchestrator, tasks  # noqa: E402
from test_eureka_store import BRIEF  # noqa: E402


def watch_lines(rounds=1):
    lines = []
    cli_watch.watch(config.load(), rounds=rounds, interval=0, window=False, out=lines.append, sleep=lambda s: None)
    return lines


def eureka(repo):
    return mock.patch.object(orchestrator, "eureka_caller", return_value=("eureka", os.path.realpath(repo)))


class WatchBase(EurekaBase):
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
        self.assertFalse(any(ln.startswith(t.id) for ln in lines), lines)
        self.assertIsNone(cli_watch.event_line({"id": t.id, "attention": f"chờ {rid}"},
                                               f"state:waiting_req:None:"))

    def test_factory_skips_req_task_items_unless_nopane(self):
        rid = self.experiment()
        self.new("--req", rid, "--set", "x=1")
        t = self.newest()
        self.wait_ended(t)                       # review: an item with a state signal
        lines = watch_lines()
        self.assertFalse(any(ln.startswith(t.id) for ln in lines), lines)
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
        self.assertTrue(any(ln.startswith(t.id) for ln in lines), lines)       # no pane: the Factory handles it
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=True):
            self.assertEqual([ln for ln in watch_lines() if "req_nopane" in ln or ln.startswith(t.id)], [])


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
        out = self.ok("req", "new", "--repo", other, "--kind", "experiment", "--question", "q", "--decision", "d",
                      "--from-task", tid, "--default", "keep")
        rid2 = out.split()[0]
        self.ok("req", "rule", rid2, "--file", self.file("rule2.json", __import__("test_eureka_tasks").RULE))
        foreign = self.queued(repo=other, req=rid2)
        with eureka(self.repo):
            lines = watch_lines()
        self.assertEqual(plain.status(), "queued")
        self.assertEqual(foreign.status(), "queued")
        self.assertEqual(len(mine.jobs), 1)
        self.assertFalse(any(ln.startswith(plain.id) or ln.startswith(foreign.id) for ln in lines), lines)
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
            self.assertNotIn("req_done", out)          # tick carries only req_untaken / req_nopane
            text, items = orchestrator.tick_items(config.load(), window=False)
            self.assertEqual([i["signals"] for i in items if i["id"] == rid], [["req:untaken"]])
            with mock.patch.object(orch_reqtasks, "caller", return_value=("eureka", os.path.realpath(self.repo))):
                self.assertNotIn("req_untaken", self.ok("tick", "--no-window"))   # Factory only
        with mock.patch.object(orch_reqtasks, "pane_alive", return_value=False):
            out = self.ok("tick", "--no-window")
        self.assertIn(f"{rid}: req_nopane: no Eureka pane", out)
        self.assertNotIn("req_untaken", out)


if __name__ == "__main__":
    unittest.main()
