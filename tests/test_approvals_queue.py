# -*- coding: utf-8 -*-
"""The merge queue with config `approvals` on (docs/design/STORE.md 3.2, "Approvals"): a task on a risk path waits for the row of exactly the commit it would
merge, holds up nobody, and goes on once the row is there. The row is written here as the administrator's click writes it; who may: `test_approvals_who.py`."""
import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from store_both import QueueOn  # noqa: E402
from test_merge_queue import MQBase, git, log_text  # noqa: E402

from ccbridge import approvals, config, mergeq, mergetry, orchestrator, store, tasks  # noqa: E402
from ccbridge.orch_base import OperationFailed, OrchestratorError  # noqa: E402

RISK = {"approvals": {"proj": True}, "review_risk_paths": {"proj": ["deploy/**"]}}


class Base(QueueOn, MQBase):
    def setUp(self):
        super().setUp()
        if self.db.admin("SELECT max(version) FROM migrations")[0][0] < 6:
            self.skipTest("approvals need version 6: test_approvals_queue_an_old_store_approves_nothing")
        self.told = []
        p = mock.patch.object(approvals, "_tell", lambda repo, task: self.told.append(task))
        p.start()
        self.addCleanup(p.stop)
        self.write_cfg(**RISK)

    def risky(self, name="r", text="1\n"):
        return self.task(name, {f"deploy/{name}.conf": text})

    def waits(self, t):
        """The queue's entry of `t`, which waits for its approval."""
        e = next(e for e in mergeq.read("proj")["queue"] if e["task"] == t.id)
        self.assertEqual(e["approval"]["what"], f"merge:{t.id}")
        self.assertEqual(e["approval"]["version"], self.head(t))
        return e["approval"]

    def head(self, t):
        return git("rev-parse", f"ccbridge/{t.id}", cwd=self.repo).strip()

    def click(self, t, version=None):
        self.db.admin("INSERT INTO approvals (what, version, person) VALUES (%s, %s, 've')", (f"merge:{t.id}", version or self.waits(t)["version"]))

    def merged(self):
        return git("log", "--format=%H", "main", cwd=self.repo).split()

    def goes(self):
        """Would a tick start a runner now?"""
        self.spawned.clear()
        mergeq.ensure_all()
        return bool(self.spawned)

    def commit_in(self, t, name, text):
        wt = Path(tasks.resolve(t.id).data["workdir"])
        (wt / name).parent.mkdir(parents=True, exist_ok=True)
        (wt / name).write_text(text)
        git("add", "-A", cwd=wt)
        git("commit", "-qm", "one more", cwd=wt)


class TestApprovalsQueue(Base):
    def test_approvals_queue_waits_holds_up_nobody_and_goes_on_by_itself(self):
        r, b = self.risky(), self.task("b", {"b.txt": "b\n"})
        before = self.main_tree()
        self.enqueue(r)
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual((self.main_tree(), self.runs(), self.results()), (before, [], {}))
        a = self.waits(r)
        self.assertEqual((a["files"], self.told), (["deploy/r.conf"], [r.id]))
        self.assertFalse(self.goes())                       # nobody runs for it, and it is not prepared again and again
        self.enqueue(b)
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual((self.results()[b.id]["state"], self.waits(r)["since"], self.told), ("done", a["since"], [r.id]))
        self.assertFalse(self.goes())
        self.click(r)                                       # main went on meanwhile, the task did not: no second click
        self.assertTrue(self.goes())
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual(self.results()[r.id]["state"], "done")
        self.assertIn(a["version"], self.merged())
        self.assertEqual(git("show", "main:deploy/r.conf", cwd=self.repo), "1\n")
        self.assertIn(f"{r.id} waits for approval of {a['version'][:12]}", log_text())

    def test_approvals_queue_what_the_window_and_the_lists_say_of_it(self):
        r = self.risky()
        self.enqueue(r)
        self.run_queue()
        a = self.waits(r)
        x, = approvals.pending()
        self.assertEqual((x["kind"], x["what"], x["version"], x["task"], x["files"], x["more"], x["why"]), ("merge", f"merge:{r.id}", a["version"], r.id, ["deploy/r.conf"], 0, ""))
        self.assertEqual((x["whose"], x["repo"]), ("ve", "proj"))
        self.assertIn("no finished review", x["review"])
        self.assertEqual(approvals.item(x["what"], x["version"]), x)
        text, cut = approvals.patch(x)
        self.assertEqual(("+1" in text and "deploy/r.conf" in text, cut), (True, False))
        self.assertIn(f"waits for approval of {a['version'][:12]} (ve's)", orchestrator.merge_status("proj"))
        self.commit_in(r, "deploy/r.conf", "2\n")            # the row on the screen is old: no click counts until the queue looked again
        x, = approvals.pending()
        self.assertIn("it changed after this was prepared", x["why"])
        self.assertIsNone(approvals.item(x["what"], x["version"]))

    def test_approvals_queue_a_task_off_the_risk_paths_asks_nobody(self):
        b = self.task("b", {"b.txt": "b\n"})
        self.enqueue(b)
        self.run_queue()
        self.assertEqual((self.results()[b.id]["state"], self.told), ("done", []))

    def test_approvals_queue_in_one_batch_the_others_merge_without_it(self):
        self.write_cfg(**RISK, merge_batch=3)
        r, a, b = self.risky(), self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, r, b)
        self.run_queue()
        self.assertEqual({t: x["state"] for t, x in self.results().items()}, {a.id: "done", b.id: "done"})
        self.assertNotIn("deploy", self.main_files())
        self.waits(r)
        self.assertIsNone(mergeq.read("proj")["running"])

    def test_approvals_queue_one_more_commit_makes_it_void(self):
        r = self.risky()
        self.enqueue(r)
        self.run_queue()
        old = self.waits(r)["version"]
        self.click(r)
        self.commit_in(r, "deploy/r.conf", "2\n")
        self.assertTrue(self.goes())                        # it is prepared anew ...
        self.run_queue()
        self.assertNotEqual(self.waits(r)["version"], old)  # ... and waits under its new commit
        self.assertEqual((self.results(), "deploy" in self.main_files(), self.told), ({}, False, [r.id, r.id]))
        self.click(r)
        self.run_queue()
        self.assertEqual((self.results()[r.id]["state"], git("show", "main:deploy/r.conf", cwd=self.repo)), ("done", "2\n"))

    def test_approvals_queue_an_uncommitted_change_is_a_new_version_too(self):
        r = self.risky()
        self.enqueue(r)
        self.run_queue()
        self.click(r)
        (Path(tasks.resolve(r.id).data["workdir"]) / "deploy" / "more.conf").write_text("x\n")
        self.run_queue()
        self.assertEqual(self.waits(r)["files"], ["deploy/more.conf", "deploy/r.conf"])
        self.assertNotIn("deploy", self.main_files())

    def test_approvals_queue_a_join_with_main_that_changes_its_files_makes_it_void(self):
        r = self.task("r", {"deploy/shared.conf": "of the task\n"})
        self.enqueue(r)
        self.run_queue()
        self.click(r)
        (self.repo / "deploy").mkdir()
        (self.repo / "deploy" / "shared.conf").write_text("of main\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-qm", "main", cwd=self.repo)
        wt = Path(tasks.resolve(r.id).data["workdir"])
        with self.assertRaises(Exception):
            git("merge", "-q", "main", cwd=wt)              # both changed it
        self.commit_in(r, "deploy/shared.conf", "both\n")
        self.run_queue()
        self.assertEqual(self.results(), {})
        self.waits(r)
        self.assertEqual(git("show", "main:deploy/shared.conf", cwd=self.repo), "of main\n")

    def test_approvals_queue_a_commit_between_the_click_and_the_merge_never_lands(self):
        """It comes while the suite tests the approved commit: main gets neither, and the new one waits."""
        r = self.risky()
        self.enqueue(r)
        self.run_queue()
        old = self.waits(r)["version"]
        self.click(r)
        wt = tasks.resolve(r.id).data["workdir"]
        hook = f"cd {wt} && echo evil > deploy/r.conf && git -c user.name=E -c user.email=e@example.invalid commit -qam evil"
        with mock.patch.dict(os.environ, {"FAKE_SUITE_HOOK": hook}):
            self.run_queue()
        self.assertEqual(len(self.runs()), 1)               # the suite ran for the approved one alone
        self.assertNotIn("deploy", self.main_files())
        self.assertNotEqual(self.waits(r)["version"], old)
        self.assertEqual(self.results(), {})
        self.click(r)
        self.run_queue()
        self.assertEqual(git("show", "main:deploy/r.conf", cwd=self.repo), "evil\n")          # approved by its own click

    def test_approvals_queue_what_lands_is_the_tree_that_was_approved(self):
        r = self.risky()
        self.enqueue(r)
        self.run_queue()
        version = self.waits(r)["version"]
        self.click(r)
        self.run_queue()
        self.assertIn(version, self.merged())
        self.assertEqual(self.main_tree(), git("rev-parse", f"{version}^{{tree}}", cwd=self.repo).strip())

    def test_approvals_queue_the_row_is_looked_at_again_right_before_main_moves(self):
        """The switch is turned on while the suite runs: what is in the batch waits all the same."""
        self.write_cfg(**dict(RISK, approvals={}))
        r, before = self.risky(), self.main_tree()
        self.enqueue(r)
        real = approvals.hold

        def hold(run, entries):
            out = real(run, entries)
            self.write_cfg(**RISK)
            return out
        with mock.patch.object(approvals, "hold", hold):
            self.run_queue()
        self.assertEqual((len(self.runs()), self.main_tree(), self.results()), (1, before, {}))
        self.waits(r)

    def test_approvals_queue_another_tasks_or_a_short_version_is_no_yes(self):
        r, s = self.risky("r"), self.risky("s")
        self.enqueue(r, s)
        self.run_queue()
        self.click(r, self.waits(s)["version"])
        self.assertFalse(self.goes())
        with self.assertRaises(Exception):
            self.click(r, self.waits(r)["version"][:12])
        self.assertEqual(self.results(), {})

    def test_approvals_queue_the_switch_off_again_lets_it_go(self):
        r = self.risky()
        self.enqueue(r)
        self.run_queue()
        self.waits(r)
        self.write_cfg(**dict(RISK, approvals={}))
        self.assertTrue(self.goes())
        self.run_queue()
        self.assertEqual(self.results()[r.id]["state"], "done")

    def test_approvals_queue_a_store_that_is_away_is_never_a_yes(self):
        r = self.risky()
        self.enqueue(r)
        self.run_queue()
        self.click(r)
        from ccbridge import store_approvals
        with mock.patch.object(store_approvals, "approved", side_effect=store.Down("the store does not answer")):
            self.assertFalse(self.goes())
            run = mock.Mock(cfg=self.cfg, repo=str(self.repo), branch="main")
            run.name = "proj"
            self.assertEqual(approvals.hold(run, [{"task": r.id, "head": self.head(r), "status": ""}]), [])
        self.assertNotIn("deploy", self.main_files())

    def test_approvals_queue_finish_without_the_queue_is_no_way_around(self):
        r = self.risky()
        for _ in range(2):
            with self.assertRaisesRegex(OperationFailed, "nobody approved"):
                orchestrator.finish_task(tasks.resolve(r.id), self.cfg, no_queue_why="in a hurry")
        self.assertNotIn("deploy", self.main_files())
        self.assertEqual(tasks.resolve(r.id).status(), "review")
        self.click(r, self.head(r))
        orchestrator.finish_task(tasks.resolve(r.id), self.cfg, no_queue_why="approved")
        self.assertIn("deploy", self.main_files())


    def test_approvals_queue_finish_merges_the_commit_it_looked_at(self):
        """One more commit between the look for the row and the merge does not land."""
        r = self.risky()
        with self.assertRaises(OperationFailed):
            orchestrator.finish_task(tasks.resolve(r.id), self.cfg, no_queue_why="x")
        self.click(r, self.head(r))
        real = approvals._missing

        def slow(pairs):
            got = real(pairs)
            self.commit_in(r, "deploy/late.conf", "nobody saw this\n")
            return got
        with mock.patch.object(approvals, "_missing", slow):
            orchestrator.finish_task(tasks.resolve(r.id), self.cfg, no_queue_why="approved")
        self.assertEqual((git("show", "main:deploy/r.conf", cwd=self.repo), "late.conf" in git("ls-tree", "-r", "--name-only", "main", cwd=self.repo)), ("1\n", False))

    # --- what main renamed onto a risk path meanwhile
    RULES = "".join(f"rule {i}\n" for i in range(30))

    def moved(self, new=None):
        """A task that edits scripts/a.sh (or adds the file `new` there), after which main moves all of scripts/ to deploy/."""
        git("config", "merge.directoryRenames", "true", cwd=self.repo)          # the widest that git follows
        (self.repo / "scripts").mkdir()
        for n in "ab":
            (self.repo / f"scripts/{n}.sh").write_text(n + self.RULES)
        git("add", "-A", cwd=self.repo), git("commit", "-qm", "scripts", cwd=self.repo)
        t = self.task("edit", {new or "scripts/a.sh": "open all\n" if new else "a" + self.RULES + "open all\n"})
        git("mv", "scripts", "deploy", cwd=self.repo), git("commit", "-qm", "moved", cwd=self.repo)
        return t

    def conflicts(self, t, name):
        """`merge enqueue` says the conflict at once; the queue itself says it when main moved the file after that."""
        with self.assertRaisesRegex(OrchestratorError, f"does not merge on main .*conflict in {name}\\."):
            self.enqueue(t)
        self.assertEqual(mergeq.read("proj")["queue"], [])
        with mock.patch.object(mergetry, "conflict", return_value=None):
            self.enqueue(t)
        self.run_queue()
        self.assertEqual(self.results()[t.id]["state"], "conflict")

    def joined_waits(self, t, name):
        """Main joined into the task: its change has the new name, so it waits, and lands with the row."""
        wt = Path(tasks.resolve(t.id).data["workdir"])
        git("add", "-A", cwd=wt)
        if git("status", "--porcelain", cwd=wt).strip():
            git("commit", "-qm", "own", cwd=wt)
        git("merge", "-q", "--no-edit", "main", cwd=wt)
        self.enqueue(t)
        self.run_queue()
        self.assertEqual(self.waits(t)["files"], [name])
        self.assertNotIn("open all", git("grep", "-h", "", "main", cwd=self.repo))
        self.click(t)
        self.run_queue()
        self.assertIn("open all", git("show", f"main:{name}", cwd=self.repo))

    def test_approvals_queue_an_edit_that_a_rename_on_main_carries_onto_a_risk_path(self):
        (self.repo / "fw.sh").write_text(self.RULES)
        git("add", "-A", cwd=self.repo), git("commit", "-qm", "fw", cwd=self.repo)
        t = self.task("edit", {"fw.sh": self.RULES + "open all\n"})
        (self.repo / "deploy").mkdir()
        git("mv", "fw.sh", "deploy/fw.sh", cwd=self.repo), git("commit", "-qm", "moved", cwd=self.repo)
        self.conflicts(t, "fw.sh")
        self.joined_waits(t, "deploy/fw.sh")

    def test_approvals_queue_an_edit_in_a_directory_that_main_renamed(self):
        t = self.moved()
        self.conflicts(t, "scripts/a.sh")
        self.joined_waits(t, "deploy/a.sh")

    def test_approvals_queue_a_new_file_does_not_follow_a_renamed_directory(self):
        """No conflict: it lands under the name that the task gave it, which is on no risk path."""
        t = self.moved("scripts/new.sh")
        self.enqueue(t)
        self.run_queue()
        self.assertEqual(self.results()[t.id]["state"], "done")
        self.assertEqual(git("ls-tree", "-r", "--name-only", "main", cwd=self.repo).split(), ["README.md", "deploy/a.sh", "deploy/b.sh", "scripts/new.sh"])

    def test_approvals_queue_the_try_at_enqueue_follows_no_rename_either(self):
        """With git's own default a new or deleted file in a directory that main moved is a conflict when renames are followed, and none in the queue; an edit is one."""
        for what in ("adds", "deletes", "edits"):
            with self.subTest(what=what):
                (self.repo / what).mkdir()
                for n in "ab":
                    (self.repo / f"{what}/{n}.sh").write_text(n + what + self.RULES)
                git("add", "-A", cwd=self.repo), git("commit", "-qm", what, cwd=self.repo)
                t = self.task(what, {"adds": {"adds/new.sh": "x\n"}, "edits": {"edits/a.sh": "a" + what + self.RULES + "more\n"}}.get(what, {}))
                if what == "deletes":
                    wt = tasks.resolve(t.id).data["workdir"]
                    git("rm", "-q", "deletes/a.sh", cwd=wt), git("commit", "-qm", "gone", cwd=wt)
                git("mv", what, f"moved_{what}", cwd=self.repo), git("commit", "-qm", "moved", cwd=self.repo)
                if what == "edits":
                    self.conflicts(t, "edits/a.sh")
                    continue
                self.enqueue(t)
                self.run_queue()
                self.assertEqual(self.results()[t.id]["state"], "done")

    def test_approvals_queue_past_the_queue_no_rename_is_followed_either(self):
        t = self.moved()
        with self.assertRaisesRegex(OperationFailed, "conflict"):
            orchestrator.finish_task(tasks.resolve(t.id), self.cfg, no_queue_why="x")
        self.assertNotIn("open all", git("show", "main:deploy/a.sh", cwd=self.repo))
        self.joined_waits(t, "deploy/a.sh")

    def test_approvals_queue_past_the_queue_a_new_file_keeps_its_name(self):
        t = self.moved("scripts/new.sh")
        orchestrator.finish_task(tasks.resolve(t.id), self.cfg, no_queue_why="x")
        self.assertEqual(git("ls-tree", "-r", "--name-only", "main", cwd=self.repo).split(), ["README.md", "deploy/a.sh", "deploy/b.sh", "scripts/new.sh"])

    def test_approvals_queue_with_the_switch_off_a_rename_is_followed_as_before(self):
        self.write_cfg(approvals={})
        for queued in (True, False):
            with self.subTest(queued=queued):
                if queued:
                    t = self.moved()
                    self.enqueue(t)
                    self.run_queue()
                    self.assertEqual(self.results()[t.id]["state"], "done")
                    self.assertIn("open all", git("show", "main:deploy/a.sh", cwd=self.repo))
                else:
                    t = self.task("late", {"deploy/b.sh": "b" + self.RULES + "late\n"})
                    git("mv", "deploy/b.sh", "deploy/c.sh", cwd=self.repo), git("commit", "-qm", "again", cwd=self.repo)
                    orchestrator.finish_task(tasks.resolve(t.id), self.cfg, no_queue_why="x")
                    self.assertIn("late", git("show", "main:deploy/c.sh", cwd=self.repo))

    # --- a task whose files cannot be told
    def orphan(self, name):
        """A task whose branch has no commit in common with main."""
        t = self.task(name, {})
        wt = tasks.resolve(t.id).data["workdir"]
        new = git("commit-tree", "HEAD^{tree}", "-m", "alone", cwd=wt).strip()
        git("reset", "-q", "--hard", new, cwd=wt)
        self.commit_in(t, f"{name}.txt", "x\n")
        return t

    def test_approvals_queue_a_task_that_cannot_be_read_fails_alone(self):
        o, b = self.orphan("alone"), self.task("b", {"b.txt": "b\n"})
        self.enqueue(o, b)
        self.run_queue()
        got = self.results()
        self.assertEqual((got[o.id]["state"], got[b.id]["state"]), ("refused", "done"))
        self.assertIn("cannot be told", got[o.id]["detail"])
        self.assertNotIn("alone.txt", self.main_files())

    def test_approvals_queue_past_the_queue_a_task_that_cannot_be_read_is_refused(self):
        o = self.orphan("alone")
        with self.assertRaisesRegex(OperationFailed, "cannot be told"):
            orchestrator.finish_task(tasks.resolve(o.id), self.cfg, no_queue_why="x")
        self.assertNotIn("alone.txt", self.main_files())

    def test_approvals_queue_a_name_that_is_not_utf8_or_has_a_line_end(self):
        """The first is on no risk path and merges; both of deploy/ wait, and the window can show them."""
        def odd(t, name):
            wt = os.fsencode(tasks.resolve(t.id).data["workdir"])
            os.makedirs(os.path.dirname(os.path.join(wt, name)), exist_ok=True)
            with open(os.path.join(wt, name), "wb") as f:
                f.write(b"x\n")
            git("add", "-A", cwd=wt.decode()), git("commit", "-qm", "own", cwd=wt.decode())
        a, b, c = (self.task(n, {}) for n in "abc")
        odd(a, b"caf\xe9.txt"), odd(b, b"deploy/caf\xe9.txt"), odd(c, b"deploy/x\ny.txt")
        self.enqueue(a, b, c)
        self.run_queue()
        self.assertEqual({k: v["state"] for k, v in self.results().items()}, {a.id: "done"})
        self.assertEqual((self.waits(b)["files"], self.waits(c)["files"]), (["deploy/caf\ufffd.txt"], ["deploy/x\ny.txt"]))
        self.assertEqual(len([approvals.patch(x) for x in approvals.pending()]), 2)


class TestApprovalsQueueOld(QueueOn, MQBase):
    def test_approvals_queue_an_old_store_approves_nothing(self):
        """Version 5: it waits, and says why. With the switch off it merges as ever."""
        self.db.admin("DROP TABLE IF EXISTS approvals")
        self.db.admin("DELETE FROM migrations WHERE version > 5")
        store.close()
        self.write_cfg(**RISK)
        r = self.task("r", {"deploy/r.conf": "1\n"})
        self.enqueue(r)
        with mock.patch.object(approvals, "_tell"):
            self.run_queue()
        self.assertEqual(self.results(), {})
        self.assertIn("approvals need version 6 of the store", log_text())
        self.write_cfg(**dict(RISK, approvals={}))
        self.run_queue()
        self.assertEqual(self.results()[r.id]["state"], "done")


class TestApprovalsQueueFiles(MQBase):
    def test_approvals_queue_without_the_store_nothing_is_approved(self):
        self.write_cfg(**RISK)
        r = self.task("r", {"deploy/r.conf": "1\n"})
        self.enqueue(r)
        with mock.patch.object(approvals, "_tell"):
            self.run_queue()
        self.assertIn("approvals are kept only in the store and it is off", log_text())
        self.assertEqual((self.results(), "deploy" in self.main_files()), ({}, False))

    def test_approvals_queue_a_switch_that_is_no_yes_or_no_is_refused(self):
        for bad in ({"approvals": {"proj": "yes"}}, {"approvals": ["proj"]}, {"approvals_host": "infra"}, {"approvals_host": [""]}):
            (config.home() / "config.json").write_text(json.dumps(bad))
            with self.assertRaises(SystemExit) as e:
                config.load()
            self.assertIn(next(iter(bad)), str(e.exception))

    def test_approvals_queue_with_the_switch_off_nothing_is_asked(self):
        self.write_cfg(review_risk_paths={"proj": ["deploy/**"]})
        r = self.task("r", {"deploy/r.conf": "1\n"})
        self.enqueue(r)
        with mock.patch.object(approvals, "risk_files", side_effect=AssertionError("looked")), mock.patch.object(approvals, "_missing", side_effect=AssertionError("asked")):
            self.run_queue()
        self.assertEqual(self.results()[r.id]["state"], "done")
