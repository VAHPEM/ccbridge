# -*- coding: utf-8 -*-
"""A bare `ccbridge watch` of a factory pane (`watch_own`) prints, and with `--once` ends on, only what that pane can
act on; `--all`, app chats, unknown callers and `--task` / `--plan` / `--req` watches see what they saw. Hermetic:
scratch CCBRIDGE_HOME, real task.json files, scripted tick rounds, no pane, no `ps`."""
import contextlib
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import tmp_owner  # noqa: E402
from ccbridge import (askq_wait, cli_parser, cli_watch, config, eureka_pane, eureka_store, jobs, orch_ident, orch_owner,  # noqa: E402
                      orchestrator, repoid, repoid_now, stopall, tasks, termnext, termsess, watch_cursor as wc, webterm)

A, B, A2 = "shop/p1", "blog/p1", "shop/p2"


def ask(tid):
    return {"id": tid, "status": "running", "attention": "1 open question(s)", "signals": ["q:Q1"],
            "waits_for_finish": False}


def question(tid):
    return f"{tid}: open question Q1: `ccbridge questions {tid}`"


def system(iid, line, kind="req", **more):
    sig = f"{kind}:x:{iid}"
    return dict({"id": iid, "kind": kind, "status": kind, "attention": line, "signals": [sig], "lines": {sig: line},
                 "waits_for_finish": False}, **more)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmp_owner.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(os.path.realpath(self.tmp.name))
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(root / "ccb")})
        env.start()
        self.addCleanup(env.stop)
        for var in ("CLAUDECODE", "BEACON_WATCHDOG", "CCBRIDGE_ORCH"):
            os.environ.pop(var, None)
        # one folder name, two repositories: a comparison by name would take them for one
        self.shop, self.blog = root / "a" / "site", root / "b" / "site"
        self.shop.mkdir(parents=True), self.blog.mkdir(parents=True)
        self.repos = {A: str(self.shop), A2: str(self.shop), B: str(self.blog)}
        self.alive = {A: True, A2: True, B: True}

    def task(self, tid, owner, repo=None, **more):
        d = dict({"id": tid, "mode": "task", "title": tid, "status": "running",
                  "repo": str(repo or self.shop)}, **more)
        if owner:
            d["owner"] = owner
        (config.tasks_dir() / tid).mkdir(parents=True, exist_ok=True)
        jobs.write_json(config.tasks_dir() / tid / "task.json", d)
        return tid

    def watch(self, me, rounds_items, *, role="factory", once=True, rounds=None, cursor=None, reqs_items=(),
              free=None, real_hosts=False, **kw):
        """A watch of `me` over scripted tick rounds -> (lines, rounds run). `rounds_items`: one list per round; the last
        one stays on the board. An entry may be a callable, run at the start of its round."""
        out, script, calls = [], list(rounds_items), []

        def tick(cfg, window=True, only=None):
            calls.append(1)
            got = script[min(len(calls), len(script)) - 1] if script else []
            return "board", got() if callable(got) else list(got)
        repo = self.repos.get(me)
        hosts = contextlib.nullcontext() if real_hosts else \
            mock.patch.object(orch_owner, "pane_hosts", side_effect=lambda: dict(self.alive))
        with mock.patch.object(orchestrator, "tick_items", side_effect=tick), \
                mock.patch.object(orchestrator, "eureka_caller", return_value=(role, None)), \
                mock.patch.object(orchestrator, "eureka_items", return_value=list(reqs_items)), \
                mock.patch.object(orchestrator, "orch_identity", return_value=me), \
                mock.patch.object(orch_ident, "whoami", return_value=(me, repo, "pane")), \
                mock.patch.object(orchestrator, "orch_reader", return_value=object()), \
                mock.patch.object(orchestrator, "orch_follow", return_value=([], "mark")), \
                mock.patch.object(orchestrator, "orch_pending", return_value=[]), \
                mock.patch.object(termnext, "event", return_value=free), hosts:
            rc = cli_watch.watch({}, interval=0, rounds=rounds or max(3, len(rounds_items) + 1), out=out.append,
                                 sleep=lambda s: None, once=once, cursor=cursor, **kw)
        self.assertEqual(rc, 0)
        return out, len(calls)

    def seen(self, me, item, **kw):
        """Does `item` wake the bare watch of `me`?"""
        return bool(self.watch(me, [[item]], **kw)[0])


class OwnerTest(Base):
    def test_owner_watch_ends_with_the_line_the_other_panes_goes_on(self):
        self.task("t1", A)
        self.assertEqual(self.watch(A, [[ask("t1")]]), ([question("t1")], 1))
        self.assertEqual(self.watch(B, [[ask("t1")]]), ([], 3))

    def test_merge_done_wakes_its_owner_only_also_within_one_repository(self):
        self.task("t1", A)
        sig, line = "merge:done:site:1", "t1: merge_done: merged (seq 1)"
        item = {"id": "t1", "status": "merge", "kind": "merge", "attention": line, "signals": [sig],
                "lines": {sig: line}, "waits_for_finish": False}
        self.assertEqual(self.watch(A, [[item]]), ([line], 1))
        self.assertFalse(self.seen(A2, item))
        self.assertFalse(self.seen(B, item))

    def test_owner_who_is_alive_hides_the_item_in_whatever_repository(self):
        self.task("t1", A, repo=self.blog)
        self.assertTrue(self.seen(A, ask("t1")))
        self.assertFalse(self.seen(B, ask("t1")))

    def test_plan_owner_governs_its_tasks(self):
        self.task("p1", A, mode="plan")
        self.task("t1", B, plan="p1")
        self.assertTrue(self.seen(A, ask("t1")))
        self.assertFalse(self.seen(B, ask("t1")))


class FreeAndSystemTest(Base):
    def only_shop(self, item, **kw):
        self.assertTrue(self.seen(A, item, **kw))
        self.assertTrue(self.seen(A2, item, **kw))
        self.assertFalse(self.seen(B, item, **kw))

    def test_no_owner_reaches_the_panes_of_the_tasks_repository(self):
        self.only_shop(ask(self.task("t1", None)))

    def test_owner_gone_reaches_the_panes_of_the_tasks_repository(self):
        self.task("t1", "shop/p5")
        self.only_shop(ask("t1"))

    def test_owner_eureka_is_no_other_orchestrator(self):
        self.task("t1", "shop/eureka")
        self.only_shop(ask("t1"))

    def pane_dir(self, repo, n):
        d = termsess.pane_path(webterm.repo_key(str(repo)), n)
        d.mkdir(parents=True, exist_ok=True)
        jobs.write_json(d / "state.json", {"repo": str(repo), "pane": n, "state": "running"})
        return d

    def test_a_namesake_pane_of_another_repository_is_not_the_live_owner(self):
        self.task("t1", "site/p1")                              # pane 1 of shop, gone; blog's folder is `site` too
        namesake = self.pane_dir(self.blog, 1)
        self.repos.update({"site/p1": str(self.blog), "site/p2": str(self.shop)})
        alive = {namesake, self.pane_dir(self.shop, 2)}
        with mock.patch.object(termsess, "host_alive", side_effect=lambda st, d: d in alive):
            self.assertTrue(self.seen("site/p2", ask("t1"), real_hosts=True))
            self.assertFalse(self.seen("site/p1", ask("t1"), real_hosts=True))
            alive.add(self.pane_dir(self.shop, 1))              # the real owner is back
            self.assertFalse(self.seen("site/p2", ask("t1"), real_hosts=True))

    def test_an_owner_of_a_task_in_another_repository_of_its_folder_name_is_woken(self):
        self.task("t1", "site/p1", repo=self.blog)              # pane 1 of shop, open, owns a task of blog
        self.repos["site/p1"] = str(self.shop)
        alive = {self.pane_dir(self.shop, 1)}
        with mock.patch.object(termsess, "host_alive", side_effect=lambda st, d: d in alive):
            self.assertTrue(self.seen("site/p1", ask("t1"), real_hosts=True))

    def test_a_namesake_is_told_apart_for_a_task_of_a_further_clone(self):
        clone, other = self.shop.parent.parent / "y" / "app", self.shop.parent.parent / "z" / "app"
        clone.mkdir(parents=True), other.mkdir(parents=True)
        self.task("t1", "app/p1")                               # pane 1 of shop's clone `app`, gone
        self.repos.update({"app/p1": str(other), "app/p2": str(clone)})
        alive = {self.pane_dir(other, 1), self.pane_dir(clone, 2)}
        with mock.patch.object(termsess, "host_alive", side_effect=lambda st, d: d in alive), \
                mock.patch.object(repoid, "key", side_effect=lambda r: "shop-id" if r == str(self.shop) else "x"), \
                mock.patch.object(repoid, "folder_names",
                                  side_effect=lambda rid: {"site", "app"} if rid == "shop-id" else set()), \
                mock.patch.object(repoid, "main",
                                  side_effect=lambda p: str(self.shop) if str(p) == str(clone) else os.path.realpath(p)):
            self.assertTrue(self.seen("app/p2", ask("t1"), real_hosts=True))
            self.assertFalse(self.seen("app/p1", ask("t1"), real_hosts=True))

    def test_a_goal_also_wakes_the_pane_that_opened_it(self):
        rec = {"id": "G-1", "state": "locked", "locked_at": jobs.now_iso(), "repo": str(self.blog), "owner": A,
               "title": "g"}
        with mock.patch.object(eureka_store, "here", return_value=True), \
                mock.patch.object(eureka_store, "all_reqs", return_value=[]), \
                mock.patch.object(eureka_store, "all_goals", return_value=[rec]), \
                mock.patch.object(eureka_pane, "wiring_items", return_value=[]):
            item, = [i for i in orchestrator.eureka_items({}, "factory") if i["id"] == "G-1"]
        self.assertTrue(self.seen(A, item))
        self.assertTrue(self.seen(B, item))
        self.assertFalse(self.seen(A2, item))

    def test_a_request_naming_no_task_also_wakes_the_pane_that_opened_it(self):
        item = system("REQ-1", "REQ-1: req_input", repo=str(self.blog), owner=A)
        self.assertTrue(self.seen(A, item))
        self.assertTrue(self.seen(B, item))
        self.assertFalse(self.seen(A2, item))
        self.task("t1", B, repo=self.blog)                      # one that names a task follows the task
        self.assertFalse(self.seen(A, dict(item, from_task="t1")))

    def test_the_request_item_carries_its_owner(self):
        rec = {"id": "REQ-1", "state": "input_required", "repo": str(self.blog), "owner": A,
               "input": [{"question": "which?", "answer": None}]}
        with mock.patch.object(eureka_store, "here", return_value=True), \
                mock.patch.object(eureka_store, "all_reqs", return_value=[rec]), \
                mock.patch.object(eureka_store, "all_goals", return_value=[]), \
                mock.patch.object(eureka_pane, "wiring_items", return_value=[]):
            got = orchestrator.eureka_items({}, "factory")
        self.assertEqual([i.get("owner") for i in got if i["id"] == "REQ-1"], [A])

    def test_item_naming_a_task_follows_its_owner(self):
        self.task("t1", B, repo=self.blog)
        for field, value in (("from_task", "t1"), ("blocks", ["t1"]), ("task", "t1"), ("task", "t1:desktop")):
            item = system("REQ-1", "REQ-1: req_done", repo=str(self.shop), **{field: value})
            self.assertTrue(self.seen(B, item), field)
            self.assertFalse(self.seen(A, item), field)

    def test_item_naming_a_free_task_goes_to_that_tasks_repository(self):
        self.task("t1", None)
        self.only_shop(system("recover:capped:t1", "t1: lost again", kind="recover", task="t1"))

    def test_item_with_a_repository_only_goes_to_its_panes(self):
        for kind, iid in (("req", "REQ-1"), ("goal", "G-1"), ("pane", "pane:k:1"),
                          (None, "audit-followup:x")):
            self.only_shop(system(iid, f"{iid}: news", kind=kind, repo=str(self.shop)))

    def test_request_items_of_the_eureka_list_are_filtered_too(self):
        item = system("REQ-1", "REQ-1: req_input", repo=str(self.shop))
        self.assertTrue(self.watch(A, [[]], reqs_items=[item])[0])
        self.assertFalse(self.watch(B, [[]], reqs_items=[item])[0])


class StillWakesTest(Base):
    """What is the pane's own, or everybody's, wakes it as before."""

    def test_message_and_answer_of_ve(self):
        with mock.patch.object(askq_wait, "entries", return_value=[("k", "msg", "answer Q1 is here")]):
            self.assertEqual(self.watch(B, [[]])[0], ["answer Q1 is here"])
        with mock.patch.object(cli_watch, "_messages", side_effect=lambda state, out: out("msg a -> you: hi")):
            self.assertEqual(self.watch(B, [[]])[0], ["msg a -> you: hi"])

    def test_next_plan_orphan_plan_halt_and_error(self):
        self.assertEqual(self.watch(B, [[]], free=("plan-9", "next plan to take: plan-9"))[0],
                         ["next plan to take: plan-9"])
        orphan = {"id": "plan:orphan:p9", "kind": "orphan", "plan": "p9", "status": "orphan", "attention": "orphan plan p9",
                  "signals": ["plan:orphan:p9:x:0"], "lines": {"plan:orphan:p9:x:0": "orphan plan p9"}}
        self.assertEqual(self.watch(B, [[orphan]])[0], ["orphan plan p9"])
        with mock.patch.object(stopall, "line", return_value="Stop all is on"):
            self.assertEqual(self.watch(B, [[]])[0], ["Stop all is on"])

        def boom():
            raise OSError("disk")
        self.assertEqual(self.watch(B, [boom])[0], ["watch: error: OSError: disk"])

    def test_an_owner_that_cannot_be_read_shows_the_item(self):
        self.task("t1", A)
        with mock.patch.object(orch_owner, "effective_owner", side_effect=OSError("x")):
            self.assertTrue(self.seen(B, ask("t1")))

    def test_pane_hosts_that_cannot_be_read_show_the_item(self):
        self.task("t1", A)
        self.alive = None                   # dict(None) raises
        self.assertTrue(self.seen(B, ask("t1")))

    def test_a_repository_that_cannot_be_read_shows_the_item(self):
        self.task("t1", None)
        with mock.patch.object(repoid_now, "of", side_effect=OSError("x")):
            self.assertTrue(self.seen(B, ask("t1")))
        self.repos[B] = None                # the caller's own repository unknown
        self.assertTrue(self.seen(B, ask("t1")))

    def test_an_item_that_names_no_task_and_no_repository_is_shown(self):
        self.assertTrue(self.seen(B, system("recover:held:1", "starts held", kind="recover", task="1")))


class HiddenNotToldTest(Base):
    def test_line_comes_when_the_task_moves_to_the_caller(self):
        self.task("t1", A)
        cursor = wc.Memory()
        self.assertEqual(self.watch(B, [[ask("t1")]], cursor=cursor)[0], [])
        self.task("t1", B)                                              # `plan take` / `plan adopt`
        self.assertEqual(self.watch(B, [[ask("t1")]], cursor=cursor)[0], [question("t1")])

    def test_line_comes_in_the_same_watch_once_the_owner_is_gone(self):
        self.task("t1", A)

        def gone():
            self.alive.pop(A)
            return [ask("t1")]
        self.assertEqual(self.watch(A2, [[ask("t1")], gone])[0], [question("t1")])


class AsBeforeTest(Base):
    def test_all_prints_everything(self):
        self.task("t1", A)
        item = system("REQ-1", "REQ-1: req_done", repo=str(self.shop))
        self.assertEqual(self.watch(B, [[ask("t1"), item]], every=True)[0], [question("t1"), "REQ-1: req_done"])
        self.assertTrue(cli_parser.build_parser().parse_args(["watch", "--all"]).all)
        self.assertFalse(cli_parser.build_parser().parse_args(["watch"]).all)

    def test_callers_that_are_no_factory_pane_see_everything(self):
        self.task("t1", A)
        for me in ("app:chat", "unknown", "overview"):
            self.assertTrue(self.seen(me, ask("t1")), me)

    def test_a_watch_that_hides_still_starts_every_queued_task(self):
        self.task("t1", A)
        with mock.patch.object(orchestrator, "req_task_filter") as only:
            self.assertEqual(self.watch(B, [[ask("t1")]]), ([], 3))       # `tick` takes no filter: see the fake
        only.assert_not_called()

    def test_a_watch_with_ids_sees_what_it_named(self):
        self.task("t1", A)
        self.assertEqual(self.watch(B, [[ask("t1")]], task_ids=["t1"])[0], [question("t1")])


if __name__ == "__main__":
    unittest.main()
