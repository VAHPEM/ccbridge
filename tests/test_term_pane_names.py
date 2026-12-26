# -*- coding: utf-8 -*-
"""Terminal-tab panes named after their plan (P49 · T5): `GET /api/term/panes?repo=K` (termpoll.panes_answer) gives
each Claude pane 1-6 `name` = "<n> · <plan's title>" (`pane_title`), with two or more open plans the one it works on now
("1 · <title> +1"), with none "<n> · free", and `plans` (number and whole title of each: the tooltip);
the shell keeps its own, Eureka's pane its name; the Home page's `pane_name` is as it was; the name follows plan new / rename / finish / abandon on the next poll; a poll with nothing
changed reads no dossier; the markers poll is untouched. Temporary CCBRIDGE_HOME only: no pane is started."""
import builtins
import contextlib
import io
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import tmp_owner
from ccbridge import jobs, names, names_store, orch_ident, tasks, termctx, termidle, termpoll, termscan, termsess, \
    termwait


class Base(unittest.TestCase):
    PANES = (0, 1, 2, 3, 7)

    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccbridge-tpn-"))
        self.addCleanup(tmp_owner.remove, self.tmp)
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
        termpoll._shown.clear()
        self.repo = self.tmp / "ccbridge"
        (self.repo / ".git").mkdir(parents=True)
        self.n = 0
        for target, kw in ((termsess, {"listed": lambda key: list(self.PANES)}),
                           (termctx, {"pane_entry": lambda key, rp, p: {"pane": p, "state": "running", "kind":
                                      "shell" if p == 0 else "eureka" if p == 7 else "claude"}}),
                           (termscan, {"one_table": contextlib.nullcontext}),
                           (termwait, {"all_waiting": lambda: {}}),
                           (termidle, {"states": lambda: {}, "running": lambda listing: {}})):
            for name, fn in kw.items():
                p = mock.patch.object(target, name, fn)
                p.start()
                self.addCleanup(p.stop)

    def plan(self, title, owner, repo=None):
        self.n += 1
        t = tasks.new_task(title, task_id=f"t1211-{200000 + self.n}-{jobs.slug(title, 12)}",
                           repo=str(repo or self.repo), mode="plan", owner=owner)
        names_store.allocate(t)
        return t

    def poll(self):
        status, doc = termpoll.panes_answer("k1", {"k1": str(self.repo)}.get)
        self.assertEqual(status, 200)
        return {e["pane"]: e for e in doc["panes"]}

    def name(self, pane):
        return self.poll()[pane].get("name")


class TestApi(Base):
    def test_term_names_api_no_plan_eureka_shell(self):
        got = self.poll()
        self.assertEqual(got[1]["name"], "1 · free")
        self.assertEqual(got[3]["name"], "3 · free")
        self.assertEqual(got[7]["name"], "Eureka ccbridge")                 # eureka_names (no REQ yet)
        self.assertEqual(got[1]["plans"], [])
        self.assertNotIn("name", got[0])                         # the shell keeps "Terminal" (the page's own)
        self.assertNotIn("plans", got[0])

    def test_term_names_api_one_open_plan(self):
        self.plan("demo off when idle, token-audit items", "ccbridge/p1")
        got = self.poll()
        self.assertEqual(got[1]["name"], "1 · demo off when idle, token-audit items")
        self.assertEqual(got[2]["name"], "2 · free")    # another pane's plan is not its own

    def test_term_names_api_two_plans_hover_lists_full_labels(self):
        self.plan("first thing", "ccbridge/p2")
        self.plan("someone else's", "ccbridge/p1")
        self.plan("third thing", "ccbridge/p2")
        got = self.poll()[2]
        self.assertEqual(got["name"], "2 · first thing +1")        # no task yet: the first plan
        self.assertEqual(got["plans"], ["P1: first thing", "P3: third thing"])
        self.assertEqual(self.poll()[1]["plans"], ["P2: someone else's"])

    def test_term_names_api_hover_cross_repo(self):
        """A pane may own plans of another repo (`plan new --repo`): each P<n> of the hover resolves in its own repo,
        not the pane's (ccbridge P1 is pane 2's; pane 1 owns ccbridge P2 and beacon P1, and beacon P2 + P3)."""
        other = self.tmp / "beacon"
        (other / ".git").mkdir(parents=True)
        self.plan("ccbridge first plan, not this pane's", "ccbridge/p2")
        self.plan("ccbridge plan of pane one", "ccbridge/p1")
        self.plan("beacon plan of pane one", "ccbridge/p1", other)
        got = self.poll()[1]
        self.assertEqual(got["name"], "1 · beacon plan of pane one +1")
        self.assertEqual(sorted(got["plans"]), ["beacon P1: beacon plan of pane one",
                                                "ccbridge P2: ccbridge plan of pane one"])
        self.plan("beacon second", "ccbridge/p2", other)
        self.plan("beacon third", "ccbridge/p1", other)
        got = self.poll()[1]
        self.assertEqual(got["name"], "1 · beacon plan of pane one +2")
        self.assertEqual(sorted(got["plans"]), ["beacon P1: beacon plan of pane one",
                                                "beacon P3: beacon third", "ccbridge P2: ccbridge plan of pane one"])

    def test_term_names_api_closed_plans_free_until_new(self):
        a = self.plan("first", "ccbridge/p1")
        b = self.plan("second", "ccbridge/p1")
        b.update(status="abandoned", finished="2026-12-11T10:00:00+0700")
        a.update(status="done", finished="2026-12-11T11:00:00+0700")
        self.assertEqual(self.name(1), "1 · free")
        self.assertEqual(termpoll.pane_name(str(self.repo), 1)["name"], "✓ P1: first")      # the Home page
        self.plan("third", "ccbridge/p1")
        self.assertEqual(self.name(1), "1 · third")

    def test_term_names_api_follows_new_rename_finish_abandon_next_poll(self):
        self.assertEqual(self.name(1), "1 · free")
        a = self.plan("draft title", "ccbridge/p1")                       # plan new
        self.assertEqual(self.name(1), "1 · draft title")
        a.update(title="settled title")                                    # what `ccbridge rename` writes
        names_store.retitle(a.id, "settled title")
        self.assertEqual(self.name(1), "1 · settled title")
        b = self.plan("second", "ccbridge/p1")
        got = self.poll()[1]
        self.assertEqual((got["name"], got["plans"]), ("1 · settled title +1", ["P1: settled title", "P2: second"]))
        b.update(status="abandoned", finished="2026-12-11T10:00:00+0700")  # abandon
        self.assertEqual(self.name(1), "1 · settled title")
        a.update(status="done", finished="2026-12-11T11:00:00+0700")       # finish
        self.assertEqual(self.name(1), "1 · free")

    def test_term_names_api_follows_a_plan_taken_over(self):
        a = self.plan("moves", "ccbridge/p1")
        self.assertEqual((self.name(1), self.name(2)), ("1 · moves", "2 · free"))
        a.update(owner="ccbridge/p2")
        self.assertEqual((self.name(1), self.name(2)), ("1 · free", "2 · moves"))

    def test_term_names_api_control_and_direction_characters_removed(self):
        odd = "a\u202eb\u2066c\u200f \x1b[31md\ne\x9b\u061c <b>x</b>"
        self.plan(odd, "ccbridge/p1")
        got = self.poll()[1]
        self.assertEqual((got["name"], got["plans"]), ("1 · abc [31md e <b>x</b>", ["P1: abc [31md e <b>x</b>"]))
        self.plan("\u202e\u200f", "ccbridge/p2")                          # nothing left of it: its number
        self.assertEqual(self.poll()[2]["name"], "2 · P2")

    def test_term_names_api_panes_one_to_six(self):
        with mock.patch.object(type(self), "PANES", (0, 1, 2, 3, 4, 5, 6, 7)):
            self.plan("sixth", "ccbridge/p6")
            got = self.poll()
        self.assertEqual([got[n].get("name") for n in range(7)], [None] + [f"{n} · free" for n in range(1, 6)] + ["6 · sixth"])

    def test_term_names_api_uses_identity_of_the_real_repo_folder(self):
        link = self.tmp / "alias"
        link.symlink_to(self.repo)                                          # orch_ident: basename of the realpath
        self.plan("via link", "ccbridge/p1")
        status, doc = termpoll.panes_answer("k1", {"k1": str(link)}.get)
        self.assertEqual({e["pane"]: e.get("name") for e in doc["panes"]}[1], "1 · via link")

    def test_term_names_api_names_failure_never_breaks_the_poll(self):
        with mock.patch.object(names, "owned_live", side_effect=ValueError("broken store")):
            got = self.poll()
        self.assertEqual(got[1]["state"], "running")
        self.assertNotIn("name", got[1])                                    # the page keeps "Claude Code 1"


    def test_term_names_api_plan_labels_in_plans_order(self):
        ps = [self.plan(f"plan {i}", "ccbridge/p1") for i in range(1, 5)]
        ps[3].update(status="done", finished="2026-12-11T10:00:00+0700")
        ps[1].update(status="abandoned", finished="2026-12-11T10:00:00+0700")
        status, doc = termpoll.panes_answer("k1", {"k1": str(self.repo)}.get)
        self.assertEqual(doc["plan_labels"], [{"id": ps[2].id, "label": "P3: plan 3"},
                                              {"id": ps[0].id, "label": "P1: plan 1"},
                                              {"id": ps[3].id, "label": "P4: plan 4"},
                                              {"id": ps[1].id, "label": "P2: plan 2"}])
        self.assertEqual([x["id"] for x in doc["plan_labels"]], names.plans_order("ccbridge"))


def at(n):
    return f"2026-12-12T10:00:{n:02d}+0700"


class TestWorksOn(Base):
    """A pane with two or more open plans is named after the one it works on now."""

    def work(self, plan, updated, started=None, pid=None, ended=None, status="active", review_of=None, req=None):
        """A task (or a review) of `plan`, last changed at `updated`; `started`: with a job of that start that runs
        (its runner: this process, or `pid`); `ended`: with a job that ended then."""
        self.n += 1
        more = {"review_of": review_of.id} if review_of else {}
        if req:
            more["req"] = req
        t = tasks.new_task(f"work {self.n}", task_id=f"t1212-{200000 + self.n}-work", repo=str(self.repo),
                           plan=plan.id, owner="ccbridge/p1", **more)
        names_store.allocate(t)
        d = dict(t.data, status=status, updated=updated, created=updated)
        if started or ended:
            job = jobs.new_job("work", "beacon", task=t.id)
            job.update(status="done" if ended else "running", runner_pid=pid or os.getpid(), started_ts=started or 1,
                       **({"ended_ts": ended} if ended else {}))
            d["jobs"] = [job.id]
        jobs.write_json(t.p("task.json"), d)
        return t

    def change(self, task, updated):
        jobs.write_json(task.p("task.json"), dict(task.data, updated=updated))

    def three(self):
        return [self.plan(title, "ccbridge/p1") for title in ("first", "second", "third")]

    def test_pane_name_works_on_latest_started_running_job(self):
        a, b, c = self.three()
        self.work(a, at(50))                                                # changed last, but nothing runs there
        self.work(b, at(1), started=2000.0)
        t = self.work(c, at(2), started=1000.0)
        got = self.poll()[1]
        self.assertEqual(got["name"], "1 · second +2")
        self.assertEqual(got["plans"], ["P1: first", "P2: second", "P3: third"])
        self.work(c, at(3), started=3000.0, review_of=t)                    # a review's job counts
        self.assertEqual(self.name(1), "1 · third +2")

    def test_pane_name_works_on_req_task_of_the_plan(self):
        a, b, _c = self.three()
        self.work(a, at(1), started=1000.0)
        t = self.work(b, at(2), started=2000.0, req="REQ-7")              # numbered under its REQ, not the plan
        self.assertEqual(self.name(1), "1 · second +2")
        jobs.write_json(t.p("task.json"), dict(t.data, status="done"))
        self.work(b, at(3), started=3000.0, review_of=t)                   # its review's job counts too
        self.assertEqual(self.name(1), "1 · second +2")

    def test_pane_name_works_on_released_task_does_not_count(self):
        a, b, _c = self.three()
        self.work(a, at(1), started=1000.0)
        t = self.work(b, at(2), started=2000.0)
        self.work(b, at(3), started=3000.0, review_of=t)
        self.assertEqual(self.name(1), "1 · second +2")
        jobs.write_json(t.p("task.json"), {k: v for k, v in t.data.items() if k != "plan"})   # `plan link --clear`
        self.assertEqual(self.name(1), "1 · first +2")

    def test_pane_name_works_on_long_title_keeps_the_count(self):
        for title in ("word " * 45, "\U0001F600" * 150):                    # an emoji is two units to the page
            pane = 1 if title[0] == "w" else 2
            self.plan(title, f"ccbridge/p{pane}")
            self.plan("other", f"ccbridge/p{pane}")
            name = self.name(pane)
            self.assertTrue(name.endswith("… +1"), name)
            self.assertLessEqual(len(name.encode("utf-16-le")) // 2, 200)

    def test_pane_name_works_on_dead_runner_does_not_run(self):
        a, b, _c = self.three()
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        self.work(a, at(9))
        self.work(b, at(1), started=2000.0, pid=dead.pid)
        self.assertEqual(self.name(1), "1 · first +2")

    def test_pane_name_works_on_last_change_when_none_runs(self):
        a, b, c = self.three()
        self.work(a, at(1))
        self.work(b, at(5), status="done")
        t = self.work(c, at(3))
        self.assertEqual(self.name(1), "1 · second +2")
        self.work(c, at(7), review_of=t)                                    # a review counts for its task's plan
        self.assertEqual(self.name(1), "1 · third +2")
        self.work(a, at(2), ended=time.time() + 10 ** 6)                    # a job's end is a change of its task
        self.assertEqual(self.name(1), "1 · first +2")

    def test_pane_name_works_on_nothing_known_is_the_first_plan(self):
        self.three()
        self.assertEqual(self.name(1), "1 · first +2")

    def test_pane_name_works_on_stays_until_another_is_ahead(self):
        a, b, _c = self.three()
        one = self.work(a, at(1))
        two = self.work(b, at(5))
        self.assertEqual(self.name(1), "1 · second +2")
        self.change(one, at(5))                                             # level with it: not ahead
        self.assertEqual(self.name(1), "1 · second +2")
        self.change(one, at(6))
        self.assertEqual(self.name(1), "1 · first +2")
        self.change(two, at(6))
        self.assertEqual(self.name(1), "1 · first +2")

    def test_pane_name_works_on_other_repo_and_whole_title(self):
        other = self.tmp / "beacon"
        (other / ".git").mkdir(parents=True)
        long = "one database, a quieter harness and the new board, step by step, with a way back"
        self.plan("home", "ccbridge/p1")
        far = self.plan(long, "ccbridge/p1", other)
        self.assertEqual(self.name(1), "1 · home +1")                       # equal numbers, nothing known
        self.work(far, at(1))
        got = self.poll()[1]
        self.assertEqual(got["name"], f"1 · {long} +1")
        self.assertEqual(got["plans"], ["ccbridge P1: home", "beacon P1: " + long])
        self.assertEqual(termpoll.pane_name(str(self.repo), 1), {"name": f"beacon P1: {long} +1", "plans": ["ccbridge P1: home", "beacon P1: " + names.cut(long)]})

    def test_pane_name_works_on_done_plan_leaves_the_count(self):
        a, b, c = self.three()
        self.work(c, at(5))
        self.assertEqual(self.name(1), "1 · third +2")
        c.update(status="done", finished="2026-12-12T11:00:00+0700")
        self.assertEqual(self.name(1), "1 · first +1")
        b.update(status="done", finished="2026-12-12T11:00:00+0700")
        self.assertEqual(self.poll()[1]["name"], "1 · first")

    def test_pane_name_works_on_reads_nothing_unchanged_and_starts_no_process(self):
        a, b, _c = self.three()
        self.work(a, at(1), started=1000.0)
        self.work(b, at(2))
        rows, slots = [{"key": "k1", "path": str(self.repo)}], {"k1": {"1": "idle"}}
        first = termpoll.names_of(rows, slots)
        self.assertEqual(first["k1"]["1"]["name"], "1 · first +2")
        reads = []
        with mock.patch.object(jobs, "read_json", side_effect=lambda p, *a_, **k: reads.append(p)), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("a process")), \
                mock.patch.object(builtins, "open", side_effect=AssertionError("a file opened")), \
                mock.patch.object(io, "open", side_effect=AssertionError("a file opened")):
            self.assertEqual(termpoll.names_of(rows, slots), first)
        self.assertEqual(reads, [])


class TestSpeed(Base):
    def test_term_names_speed_no_dossier_read_when_nothing_changed(self):
        for i in range(30):
            self.plan(f"plan {i}", f"ccbridge/p{1 + i % 3}")
        from ccbridge import termalias
        termalias.record_path().parent.mkdir(parents=True, exist_ok=True)
        termalias.record_path().write_text("[]")          # a rename record exists: a path lookup would read it
        first = self.poll()
        names._cache.update(key=None, ix=None)
        self.poll()                                         # the index rebuilt once with the record in its key
        reads, builds, opens = [], [], []
        real_read, real_build, real_open, real_io = jobs.read_json, names._build, builtins.open, io.open
        with mock.patch.object(jobs, "read_json", side_effect=lambda p, *a, **k: reads.append(str(p)) or
                               real_read(p, *a, **k)), \
                mock.patch.object(names, "_build", side_effect=lambda d: builds.append(1) or real_build(d)), \
                mock.patch.object(builtins, "open", side_effect=lambda *a, **k: opens.append(str(a[0])) or
                                  real_open(*a, **k)), \
                mock.patch.object(io, "open", side_effect=lambda *a, **k: opens.append(str(a[0])) or
                                  real_io(*a, **k)):
            again = self.poll()
        self.assertEqual(again, first)
        self.assertEqual((reads, builds, opens), ([], [], []))
        tasks.Task(self.home / "tasks" / sorted(os.listdir(self.home / "tasks"))[0]).update(status="done")
        with mock.patch.object(jobs, "read_json", side_effect=lambda p, *a, **k: reads.append(str(p)) or
                               real_read(p, *a, **k)):
            self.poll()
        self.assertEqual(len(reads), 1)                    # only the dossier that changed is read again
        self.assertTrue(reads[0].endswith("task.json"))

    def test_term_names_speed_markers_path_unchanged(self):
        """No pane, no name looked up; the panes there are carry theirs (test_web_term_plan_names.py)."""
        self.plan("a plan", "ccbridge/p1")
        with mock.patch.object(names, "owner_label", side_effect=AssertionError("names on the markers path")), \
                mock.patch.object(names, "owned_live", side_effect=AssertionError("names on the markers path")), \
                mock.patch.object(names, "index", side_effect=AssertionError("names on the markers path")):
            status, doc = termpoll.markers_answer([{"key": "k1", "path": str(self.repo)}])
        self.assertEqual(status, 200)
        self.assertEqual(sorted(doc), ["names", "quiet", "repos_version", "running", "slots", "waiting"])


if __name__ == "__main__":
    unittest.main()
