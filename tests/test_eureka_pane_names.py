# -*- coding: utf-8 -*-
"""Eureka panes named by owner and REQ (Ve, 11 Dec 2026: "các eureka chưa được đặt tên"): `eureka_names.name` is the
one function ("Eureka <owner> · REQ-<n>: <title>", "· ✓ REQ-<n>: <title>" once it finished one, "Eureka <owner>"),
the name follows req take / result / fail and the owner's plans on the next poll at no file read when nothing
changed, and every site carries it: the Terminal pane API (`termpoll`), the Log tab (`logwho.orch_display`, the who
table), Stop all / Restart all (`stopall_parts.public` / `stopall.status`), the Eureka tab rows (`webterm_eurekas`).
Temporary CCBRIDGE_HOME only: no pane is started."""
import builtins
import contextlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ccbridge import eureka_names, eureka_store, jobs, logwho, names, names_store, orch_ident, stopall, \
    stopall_parts, tasks, termctx, termidle, termpoll, termscan, termsess, termwait, webterm_eurekas

Q = ("Re-filing of REQ-22 (canceled 10 Dec 07:39 only because its budget ran out before the second run), "
     "same question")


class Base(unittest.TestCase):
    PANES = (0, 1, 2, 7, "e:ccbridge/p1", "e:app:ai-engineering")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-epn-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CCBRIDGE_ORCH", None)
        orch_ident.forget()
        self.addCleanup(orch_ident.forget)
        names._cache.update(key=None, ix=None)
        names._dossiers.clear()
        names_store._roots.clear()
        eureka_names.forget()
        self.addCleanup(eureka_names.forget)
        logwho.forget()
        self.addCleanup(logwho.forget)
        self.repo = self.tmp / "ccbridge"
        (self.repo / ".git").mkdir(parents=True)
        self.other = self.tmp / "mast"
        (self.other / ".git").mkdir(parents=True)
        self.n = self.r = 0
        for target, kw in ((termsess, {"listed": lambda key: list(self.PANES)}),
                           (termctx, {"pane_entry": lambda key, rp, p: {"pane": p, "state": "running"}}),
                           (termscan, {"one_table": contextlib.nullcontext}),
                           (termwait, {"all_waiting": lambda: {}}),
                           (termidle, {"states": lambda: {}, "running": lambda listing: {}})):
            for name, fn in kw.items():
                p = mock.patch.object(target, name, fn)
                p.start()
                self.addCleanup(p.stop)

    def plan(self, title, owner, repo=None):
        self.n += 1
        t = tasks.new_task(title, task_id=f"t1211-{210000 + self.n}-{jobs.slug(title, 12)}",
                           repo=str(repo or self.repo), mode="plan", owner=owner)
        names_store.allocate(t)
        return t

    def req(self, owner=None, state="submitted", title=None, question="Is B faster than A?", repo=None, taken=None,
            ended=None):
        """A REQ written through the store (`create_req`); `taken`: its history has the move to working."""
        self.r += 1
        rid = f"REQ-{self.r}"
        hist = [{"at": "2026-12-11T10:00:00+0700", "from": None, "to": "submitted"}]
        if taken if taken is not None else state in ("working", "input_required", "completed", "failed"):
            hist.append({"at": "2026-12-11T10:05:00+0700", "from": "submitted", "to": "working"})
        if state in eureka_store.TERMINAL:
            hist.append({"at": ended or f"2026-12-11T11:{self.r:02d}:00+0700", "from": "working", "to": state})
        doc = {"id": rid, "kind": "experiment", "repo": os.path.realpath(repo or self.repo), "question": question,
               "state": state, "created_ts": 1_700_000_000 + self.r, "history": hist}
        if owner:
            doc["owner"] = owner
        if title:
            doc["title"] = title
        with eureka_store.reqs_lock():
            eureka_store.create_req(doc)
        return rid

    def name(self, owner=None, repo=None):
        return eureka_names.name(str(repo or self.repo), owner)

    def poll(self):
        status, doc = termpoll.panes_answer("k1", {"k1": str(self.repo)}.get)
        self.assertEqual(status, 200)
        return {e["pane"]: e for e in doc["panes"]}


class Label(Base):
    def test_eureka_names_label_pane_one_plan_working(self):
        self.plan("eureka tab", "ccbridge/p1")
        self.req("ccbridge/p1", "working", title="Follow-up of REQ-42")
        self.assertEqual(self.name("ccbridge/p1"), "Eureka P1 · REQ-1: Follow-up of REQ-42")

    def test_eureka_names_label_pane_two_plans(self):
        self.plan("first", "ccbridge/p2")
        self.plan("second", "ccbridge/p2")
        self.req("ccbridge/p2", "input_required", title="Short title")
        self.assertEqual(self.name("ccbridge/p2"), "Eureka P1 + P2 · REQ-1: Short title")

    def test_eureka_names_label_pane_no_open_plan_is_its_slot(self):
        t = self.plan("finished plan", "ccbridge/p3")
        t.update(status="done", finished="2026-12-11T11:00:00+0700")
        self.assertEqual(self.name("ccbridge/p3"), "Eureka pane 3")
        self.assertEqual(self.name("ccbridge/p4"), "Eureka pane 4")

    def test_eureka_names_label_app_chat_and_shared(self):
        self.req("app:ai-engineering", "working", title="Which model")
        self.req(None, "working", title="Shared work")
        self.assertEqual(self.name("app:ai-engineering"), "Eureka ai-engineering · REQ-1: Which model")
        self.assertEqual(self.name(None), "Eureka ccbridge · REQ-2: Shared work")
        self.assertEqual(eureka_names.name("ccbridge", None), "Eureka ccbridge · REQ-2: Shared work")   # by name too

    def test_eureka_names_label_finished_keeps_last_with_check(self):
        self.req(None, "completed", title="older", ended="2026-12-11T09:00:00+0700")
        self.req(None, "failed", title="newest", ended="2026-12-11T12:00:00+0700")
        self.req(None, "completed", title="middle", ended="2026-12-11T10:30:00+0700")
        self.req(None, "canceled", title="never taken", taken=False, ended="2026-12-11T13:00:00+0700")
        self.req(None, "submitted", title="queued, not taken")
        self.assertEqual(self.name(), "Eureka ccbridge · ✓ REQ-2: newest")
        self.req(None, "working", title="now")                     # a new REQ taken: the ✓ goes
        self.assertEqual(self.name(), "Eureka ccbridge · REQ-6: now")

    def test_eureka_names_label_never_had_one(self):
        self.plan("p", "ccbridge/p1")
        self.req("ccbridge/p1", "submitted", title="waits")         # submitted: not in hand yet
        self.assertEqual(self.name("ccbridge/p1"), "Eureka P1")
        self.assertEqual(self.name(None), "Eureka ccbridge")
        self.assertEqual(self.name("app:x"), "Eureka x")

    def test_eureka_names_label_other_repo_and_owner_ignored(self):
        self.req("ccbridge/p1", "working", title="p1's")
        self.req(None, "working", title="mast's", repo=self.other)
        self.assertEqual(self.name(None), "Eureka ccbridge")
        self.assertEqual(self.name(None, repo=self.other), "Eureka mast · REQ-2: mast's")
        self.assertEqual(self.name("ccbridge/p2"), "Eureka pane 2")

    def test_eureka_names_label_cross_repo_slot_keeps_its_repo(self):
        """Review F1: pane 1 of mast and pane 1 of ccbridge both own REQs of ccbridge: two names, not one."""
        self.req("mast/p1", "submitted", title="from mast")
        self.req("ccbridge/p1", "submitted", title="from here")
        self.assertEqual(self.name("mast/p1"), "Eureka mast · pane 1")
        self.assertEqual(self.name("ccbridge/p1"), "Eureka pane 1")
        self.plan("mast plan", "mast/p1", repo=self.other)           # an open plan: its short name, as before
        self.assertEqual(self.name("mast/p1"), "Eureka P1")

    def test_eureka_names_label_app_named_like_repo(self):
        """Review F2: an app chat named like the repo is not named like the repo's shared Eureka."""
        self.assertEqual(self.name("app:ccbridge"), "Eureka ccbridge (app)")
        self.assertEqual(self.name(None), "Eureka ccbridge")
        self.assertEqual(self.name("app:ccbridge", repo=self.other), "Eureka ccbridge")

    def test_eureka_names_label_title_fallback(self):
        """No stored title: T1's `req_titles` derives one from the question (the contract; no local fallback)."""
        from ccbridge import req_titles
        self.assertIs(eureka_names.req_label, req_titles.req_label)
        self.req(None, "working", question=Q)
        title = self.name().split("REQ-1: ", 1)[1]
        self.assertEqual(title, req_titles.derive_title(Q))
        self.assertTrue(0 < len(title) <= 60)
        self.req("app:chat", "working", question="x" * 80)
        self.assertEqual(self.name("app:chat"), "Eureka chat · REQ-2: " + req_titles.derive_title("x" * 80))
        self.assertEqual(eureka_names.req_label({"id": "REQ-7", "title": "  T  "}), "REQ-7: T")
        self.assertEqual(eureka_names.req_label({"id": "REQ-8", "question": ""}), "REQ-8: untitled")

    def test_eureka_names_label_unicode_and_long(self):
        vi = "Vì sao các eureka chưa được đặt tên, và đặt tên theo chủ sở hữu cùng REQ đang làm thế nào cho đúng"
        self.req(None, "working", question=vi)
        title = self.name().split("REQ-1: ", 1)[1]
        self.assertEqual(title, "Vì sao các eureka chưa được đặt tên, và đặt tên theo chủ sở…")
        self.assertLessEqual(len(title), 60)
        self.req("app:chat", "working", title="Đặt tên ✓ 名前")
        self.assertEqual(self.name("app:chat"), "Eureka chat · REQ-2: Đặt tên ✓ 名前")

    def test_eureka_names_label_broken_req_files_skipped(self):
        self.req(None, "working", title="good")
        bad = self.home / "eureka" / "reqs" / "REQ-9"
        bad.mkdir()
        (bad / "req.json").write_text("{not json")
        (self.home / "eureka" / "reqs" / ".DS_Store").write_text("x")
        self.assertEqual(self.name(), "Eureka ccbridge · REQ-1: good")


class Follow(Base):
    def test_eureka_names_follow_req_take_result_fail(self):
        rid = self.req(None, "submitted", title="first")
        self.assertEqual(self.poll()[7]["name"], "Eureka ccbridge")
        eureka_store.transition(rid, "working", "eureka", "req take")
        self.assertEqual(self.poll()[7]["name"], "Eureka ccbridge · REQ-1: first")
        eureka_store.transition(rid, "completed", "eureka", "req result")
        self.assertEqual(self.poll()[7]["name"], "Eureka ccbridge · ✓ REQ-1: first")
        r2 = self.req(None, "submitted", title="second")
        self.assertEqual(self.poll()[7]["name"], "Eureka ccbridge · ✓ REQ-1: first")   # kept until taken
        eureka_store.transition(r2, "working", "eureka", "req take")
        self.assertEqual(self.poll()[7]["name"], "Eureka ccbridge · REQ-2: second")
        eureka_store.transition(r2, "failed", "eureka", "req fail")
        self.assertEqual(self.poll()[7]["name"], "Eureka ccbridge · ✓ REQ-2: second")

    def test_eureka_names_follow_req_cancel_before_take_keeps_last(self):
        done = self.req(None, "completed", title="done")
        rid = self.req(None, "submitted", title="dropped")
        eureka_store.transition(rid, "canceled", "factory", "req cancel")
        self.assertEqual(self.poll()[7]["name"], f"Eureka ccbridge · ✓ {done}: done")

    def test_eureka_names_follow_owner_plan_new_rename_finish(self):
        pid = "e:ccbridge/p1"
        self.req("ccbridge/p1", "working", title="w")
        self.assertEqual(self.poll()[pid]["name"], "Eureka pane 1 · REQ-1: w")
        t = self.plan("eureka names", "ccbridge/p1")
        self.assertEqual(self.poll()[pid]["name"], "Eureka P1 · REQ-1: w")
        t.update(title="renamed plan")                                     # what `ccbridge rename` writes
        names_store.retitle(t.id, "renamed plan")
        self.assertEqual(self.poll()[pid]["name"], "Eureka P1 · REQ-1: w")       # the short name stays
        t2 = self.plan("second", "ccbridge/p1")
        self.assertEqual(self.poll()[pid]["name"], "Eureka P1 + P2 · REQ-1: w")
        t.update(status="done", finished="2026-12-11T11:00:00+0700")
        t2.update(status="abandoned", finished="2026-12-11T10:00:00+0700")
        self.assertEqual(self.poll()[pid]["name"], "Eureka pane 1 · REQ-1: w")


class Speed(Base):
    def opens(self, fn):
        real, seen = builtins.open, []

        def counting(f, *a, **k):
            seen.append(str(f))
            return real(f, *a, **k)
        with mock.patch.object(builtins, "open", counting):
            fn()
        return [p for p in seen if p.endswith(("req.json", "task.json", "names.json"))]

    def test_eureka_names_speed_no_read_per_poll_when_nothing_changed(self):
        self.plan("p", "ccbridge/p1")
        for i in range(5):
            self.req(None if i % 2 else "ccbridge/p1", "completed" if i < 4 else "working", title=f"r{i}")
        self.poll()
        self.assertEqual(self.opens(self.poll), [])                  # nothing changed: no file opened
        self.assertEqual(self.opens(lambda: self.name("ccbridge/p1")), [])

    def test_eureka_names_speed_one_read_per_changed_req(self):
        rids = [self.req(None, "submitted", title=f"r{i}") for i in range(4)]
        self.poll()
        eureka_store.transition(rids[2], "working", "eureka", "req take")
        got = self.opens(self.poll)
        self.assertEqual([os.path.basename(os.path.dirname(p)) for p in got], ["REQ-3"])
        self.assertEqual(self.poll()[7]["name"], "Eureka ccbridge · REQ-3: r2")


class Sites(Base):
    def test_eureka_names_sites_terminal_pane_api(self):
        self.plan("eureka names", "ccbridge/p1")
        self.req(None, "working", title="shared work")
        self.req("ccbridge/p1", "completed", title="p1 work")
        got = self.poll()
        self.assertEqual(got[7], {"pane": 7, "state": "running", "name": "Eureka ccbridge · REQ-1: shared work",
                                  "plans": []})
        self.assertEqual(got["e:ccbridge/p1"]["name"], "Eureka P1 · ✓ REQ-2: p1 work")
        self.assertEqual(got["e:app:ai-engineering"]["name"], "Eureka ai-engineering")
        self.assertEqual(got[1]["name"], "P1: eureka names")              # plan pane: unchanged
        self.assertEqual(got[2]["name"], "ccbridge · pane 2")
        self.assertNotIn("name", got[0])                                   # the shell keeps its own

    def test_eureka_names_sites_terminal_repo_list_waiting_marker(self):
        self.req(None, "working", title="shared work")
        w = {"k1": [{"pane": 1, "kind": "question", "at": 1}, {"pane": 7, "kind": "permission", "at": 2}],
             "k2": [{"pane": 7, "kind": "question", "at": 3}], "gone": [{"pane": 7, "kind": "question", "at": 4}]}
        with mock.patch.object(termwait, "all_waiting", lambda: json.loads(json.dumps(w))):
            _, doc = termpoll.markers_answer([{"key": "k1", "path": str(self.repo)}, {"key": "k2", "path": str(self.other)}])
            _, panes = termpoll.panes_answer("k1", {"k1": str(self.repo)}.get)
        got = doc["waiting"]
        self.assertNotIn("label", got["k1"][0])                            # a Claude pane: its number, as before
        self.assertEqual(got["k1"][1]["label"], "Eureka ccbridge · REQ-1: shared work")
        self.assertEqual(got["k2"][0]["label"], "Eureka mast")
        self.assertNotIn("label", got["gone"][0])                          # no path known: "pane 7"
        self.assertEqual(panes["waiting"]["k1"][1]["label"], "Eureka ccbridge · REQ-1: shared work")

    def test_eureka_names_sites_log_who_table_and_threads(self):
        self.req(None, "working", title="shared work")
        self.plan("plan of p1", "ccbridge/p1")
        self.assertEqual(logwho.orch_display("ccbridge/eureka"), "Eureka ccbridge · REQ-1: shared work")
        self.assertEqual(logwho.orch_display("ccbridge/eureka", repo=True), "Eureka ccbridge · REQ-1: shared work")
        self.assertEqual(logwho.orch_display("ccbridge/p1"), "P1: plan of p1")          # plan pane: unchanged
        self.assertEqual(logwho.orch_display("ccbridge/p2"), "ccbridge · pane 2")
        rows = [{"identity": "ccbridge/eureka", "repo": str(self.repo), "repos": [], "alive": True, "last_seen": 0,
                 "status": "", "plans": [], "waits": []}]
        from ccbridge import orch_aware
        with mock.patch.object(orch_aware, "who", lambda now=None: rows):
            table = logwho.who_table(now=100)
        self.assertEqual(table[0]["name"], "Eureka · ccbridge")
        from ccbridge import logorch
        self.assertIs(logorch.logwho.orch_display, logwho.orch_display)   # threads name people through this seam

    def test_eureka_names_sites_stop_all_restart_all_lists(self):
        self.plan("plan of p1", "ccbridge/p1")
        self.req("ccbridge/p1", "working", title="p1 work")
        self.req(None, "completed", title="shared done", repo=self.other)
        items = [{"repo": str(self.repo), "pane": "e:ccbridge/p1", "key": "k", "mid": None, "armed": False},
                 {"repo": str(self.other), "pane": 7, "key": "k2", "mid": None, "armed": False},
                 {"repo": str(self.repo), "pane": 2, "key": "k", "mid": None, "armed": False}]
        pub = [stopall_parts.public("panes", x) for x in items]
        self.assertEqual(pub[0], {"repo": str(self.repo), "pane": "e:ccbridge/p1",
                                  "display": "Eureka P1 · REQ-1: p1 work"})
        self.assertEqual(pub[1]["display"], "Eureka mast · ✓ REQ-2: shared done")
        self.assertEqual(pub[2], {"repo": str(self.repo), "pane": 2})          # a Claude pane: as before
        kept = stopall_parts.public("panes", items[0], keep=True)
        self.assertNotIn("display", kept)                                     # never in the state file
        self.assertEqual(stopall._ident(kept), ("k", "e:ccbridge/p1"))
        self.assertEqual(stopall_parts.label("panes", items[1]), "Eureka mast · ✓ REQ-2: shared done")
        self.assertEqual(stopall_parts.label("panes", items[2]), f"{self.repo} pane 2")
        wait = [dict(items[1], why="stopped by Stop all", watch=None, boot=False)]
        with mock.patch.object(stopall_parts, "waiting", lambda d: wait):
            st = stopall.status()
        self.assertEqual(st["waiting"], [{"repo": str(self.other), "pane": 7, "why": "stopped by Stop all",
                                          "display": "Eureka mast · ✓ REQ-2: shared done"}])

    def test_eureka_names_sites_eureka_tab_rows(self):
        self.plan("plan of p1", "ccbridge/p1")
        self.req("ccbridge/p1", "working", title="p1 work", question=Q)
        self.req("ccbridge/p1", "submitted", title="next")
        self.req(None, "completed", title="shared done")
        self.req(None, "submitted", title="shared next")
        with mock.patch.object(webterm_eurekas.eureka_ids, "live", lambda key, rp=None: []), \
                mock.patch.object(webterm_eurekas, "why", lambda cfg, rp, owner: None):
            rows = webterm_eurekas.rows({}, "k1", str(self.repo), webterm_eurekas.open_reqs())
        by = {r["pid"]: r for r in rows}
        self.assertEqual(by[7]["name"], "Eureka ccbridge · ✓ REQ-3: shared done")
        self.assertIsNone(by[7]["current_label"])
        self.assertEqual(by["e:ccbridge/p1"]["name"], "Eureka P1 · REQ-1: p1 work")
        self.assertEqual(by["e:ccbridge/p1"]["current_label"], "REQ-1: p1 work")
        self.assertEqual(by["e:ccbridge/p1"]["label"], "pane 1")              # the old field stays


if __name__ == "__main__":
    unittest.main()


class ReqPlan(Base):
    def test_eureka_names_req_plan_in_front_of_the_req(self):
        t = self.plan("eureka", "ccbridge/p2")
        self.req("ccbridge/p1", "working", title="w")
        eureka_store.update_req("REQ-1", lambda d: d.update(plan=t.id))
        self.assertEqual(self.name("ccbridge/p1"), "Eureka P1: REQ-1: w")      # its plan, not its owner's
        self.req("ccbridge/p1", "completed", title="old")
        eureka_store.update_req("REQ-1", lambda d: d.update(state="completed"))
        eureka_store.update_req("REQ-2", lambda d: d.update(plan=t.id))
        self.assertIn("✓ REQ-", self.name("ccbridge/p1"))
        self.assertTrue(self.name("ccbridge/p1").startswith("Eureka P1: "))
