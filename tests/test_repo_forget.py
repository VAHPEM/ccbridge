# -*- coding: utf-8 -*-
"""`repo forget` (`ccbridge.termforget`) and the history `repo delete` takes: dossiers, beacon run dirs, job dirs and
leftover worktrees of a repo path move to ONE Trash folder with a manifest; every refusal moves nothing; nothing is
ever removed (rm / rmtree / unlink patched to fail). Hermetic: the temporary home of tests/test_termrepos.py."""
import contextlib
import io
import json
import os
import shutil
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import cli, jobs, termdelete, termforget, termrepos  # noqa: E402
from test_termrepos import Base  # noqa: E402


def no_rm():
    def boom(*a, **k):
        raise AssertionError("something was removed")
    return [mock.patch.object(shutil, "rmtree", boom), mock.patch.object(os, "remove", boom),
            mock.patch.object(os, "unlink", boom)]


class ForgetBase(Base):
    def setUp(self):
        super().setUp()
        self.gone = str(self.t / "w" / "gone-repo")                # a folder that does not exist
        self.runs = self.t / "beacon-runs"
        self.wts = self.t / ".ccbridge" / "worktrees"
        self.runs.mkdir()
        self.wts.mkdir(parents=True)
        (self.t / "jobs").mkdir(exist_ok=True)

    def dossier(self, tid, repo=None, status="done", with_job=True):
        d = self.home / "tasks" / tid
        d.mkdir(parents=True)
        data = {"id": tid, "title": tid, "status": status, "repo": repo or self.gone, "jobs": [],
                "created_ts": 1_700_000_000, "beacon_run": str(self.runs / tid)}
        (self.runs / tid).mkdir()
        (self.runs / tid / "graph.json").write_text("{}")
        (self.wts / tid).mkdir()
        (self.wts / tid / "f.txt").write_text("wt")
        if with_job:
            j = self.home / "jobs" / f"j-{tid}"
            j.mkdir(parents=True, exist_ok=True)
            (j / "meta.json").write_text(json.dumps({"status": "done", "task": tid}))
            data["jobs"] = [j.name]
        (d / "task.json").write_text(json.dumps(data))
        return d

    def snapshot(self):
        out = []
        for root in (self.home / "tasks", self.home / "jobs", self.runs, self.wts, self.t / ".local/share/Trash/files"):
            for dp, dn, fn in os.walk(root):
                out += [os.path.join(dp, x) for x in dn + fn]
        return sorted(out)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()


class TestRepoForget(ForgetBase):
    def other_job(self, jid="j-other", task="t-other"):
        j = self.home / "jobs" / jid
        j.mkdir(parents=True, exist_ok=True)
        (j / "meta.json").write_text(json.dumps({"status": "running", "task": task}))
        return j

    def set_jobs(self, tid, jobs):
        f = self.home / "tasks" / tid / "task.json"
        d = json.loads(f.read_text())
        d["jobs"] = jobs
        f.write_text(json.dumps(d))

    def test_forget_job_entry_not_a_plain_name_moves_no_other_dir(self):
        """F1: a jobs entry '.', '..', a path or a string never moves the jobs root or anything outside the job."""
        j = self.other_job()
        for bad in (["."], [".."], ["../jobs"], ["a/b"], [""], [None, 5], "a.b", "."):
            tid = "t-bad"
            shutil.rmtree(self.home / "tasks" / tid, True)
            shutil.rmtree(self.runs / tid, True)
            shutil.rmtree(self.wts / tid, True)
            self.dossier(tid, with_job=False)
            self.set_jobs(tid, bad)
            with self.subTest(jobs=bad):
                r = termforget.forget(self.gone, confirm_name="gone-repo")
                self.assertTrue(j.is_dir() and (j / "meta.json").is_file())
                self.assertTrue((self.home / "jobs").is_dir())
                self.assertEqual(r["moved"], 3)                # dossier, run, worktree only
                shutil.rmtree(r["trashed_to"], True)

    def test_forget_job_of_another_task_is_skipped_and_reported(self):
        """F2: a jobs entry whose meta names another task, or has no readable meta, is never moved."""
        j = self.other_job()
        nometa = self.home / "jobs" / "j-nometa"
        nometa.mkdir()
        self.dossier("t-1", with_job=False)
        self.set_jobs("t-1", ["j-other", "j-nometa"])
        r = termforget.forget(self.gone, confirm_name="gone-repo")
        self.assertTrue((j / "meta.json").is_file() and nometa.is_dir())
        self.assertEqual(r["moved"], 3)
        man = json.loads((Path(r["trashed_to"]) / "manifest.json").read_text())
        self.assertEqual(len(man["skipped"]), 2)

    def test_forget_moves_history_into_one_trash_folder_with_manifest(self):
        self.dossier("t-1")
        self.dossier("t-2", status="abandoned")
        other = self.dossier("t-3", repo=str(self.t / "w" / "other"))
        termrepos._write_registry([{"name": "gone-repo", "path": self.gone, "created_ts": 1},
                                   {"name": "keep", "path": str(self.t / "w" / "keep")}])
        for p in no_rm():
            p.start()
            self.addCleanup(p.stop)
        r = termforget.forget(self.gone, confirm_name="gone-repo")
        self.assertEqual((r["name"], r["path"], r["moved"]), ("gone-repo", self.gone, 8))   # 2 x (dossier, run, job, wt)
        dest = Path(r["trashed_to"])
        self.assertEqual(dest.parent, self.t / ".local/share/Trash/files")
        self.assertRegex(dest.name, r"^ccbridge history gone-repo \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d(-\d+)?$")
        for tid in ("t-1", "t-2"):
            self.assertTrue((dest / "tasks" / tid / "task.json").is_file())
            self.assertTrue((dest / "runs" / tid / "graph.json").is_file())
            self.assertTrue((dest / "jobs" / f"j-{tid}" / "meta.json").is_file())
            self.assertTrue((dest / "worktrees" / tid / "f.txt").is_file())
            self.assertFalse((self.home / "tasks" / tid).exists())
            self.assertFalse((self.runs / tid).exists())
            self.assertFalse((self.wts / tid).exists())
        self.assertTrue(other.is_dir() and (self.runs.parent / "beacon-runs").is_dir())
        man = json.loads((dest / "manifest.json").read_text())
        self.assertEqual(man["repo"], self.gone)
        self.assertEqual(len(man["moved"]), 8)
        self.assertEqual(man["failed"], [])
        for m in man["moved"]:                                       # a restore is a move back
            self.assertTrue(os.path.exists(m["to"]) and not os.path.exists(m["from"]))
        self.assertEqual([x["path"] for x in termrepos._read_registry()], [str(self.t / "w" / "keep")])
        self.assertIn("history:", (termrepos.term_dir() / "delete.log").read_text())

    def test_forget_second_time_same_second_uses_a_new_folder(self):
        self.dossier("t-1")
        a = termforget.forget(self.gone, confirm_name="gone-repo")["trashed_to"]
        self.dossier("t-1")
        with mock.patch("time.strftime", lambda f, *x: "2026-12-06 10.00.00" if "%Y" in f else "x"):
            Path(a).rename(Path(a).parent / "ccbridge history gone-repo 2026-12-06 10.00.00")
            (Path(a).parent.parent / "info" / f"{Path(a).name}.trashinfo").rename(
                Path(a).parent.parent / "info" / "ccbridge history gone-repo 2026-12-06 10.00.00.trashinfo")
            b = termforget.forget(self.gone, confirm_name="gone-repo")["trashed_to"]
        self.assertNotEqual(b, str(Path(a).parent / "ccbridge history gone-repo 2026-12-06 10.00.00"))
        self.assertTrue(Path(b).is_dir(), b)

    def test_forget_refusals_move_nothing(self):
        self.dossier("t-1")
        before = self.snapshot()
        cases = [(self.gone, "wrong", "type the folder's name"), ("relative/x", "x", "absolute"),
                 (str(self.t / "w" / "never"), "never", "nothing to remove")]
        for path, name, rx in cases:
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, rx):
                    termforget.forget(path, confirm_name=name)
                self.assertEqual(self.snapshot(), before)
        self.dossier("t-open", status="running")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "open task"):
            termforget.forget(self.gone, confirm_name="gone-repo")
        self.assertEqual(self.snapshot(), before)
        (self.home / "tasks" / "t-open" / "task.json").write_text(json.dumps(
            {"id": "t-open", "status": "done", "repo": self.gone, "jobs": ["j-t-1"]}))
        fake = mock.Mock(id="j-t-1", meta={})
        with mock.patch.object(jobs, "active_jobs", return_value=[fake]):
            with self.assertRaisesRegex(ValueError, "live job"):
                termforget.forget(self.gone, confirm_name="gone-repo")
        self.assertEqual(self.snapshot(), before)
        existing = self.t / "w" / "alive"                            # a listable folder: delete it instead
        existing.mkdir()
        self.dossier("t-alive", repo=str(existing))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "still exists: delete the repo instead"):
            termforget.forget(str(existing), confirm_name="alive")
        self.assertEqual(self.snapshot(), before)

    def test_forget_home_folder_history_can_move(self):
        self.dossier("t-1", repo=str(self.t))                       # HOME: never listed, but its history may go
        pv = termforget.preview(str(self.t))
        self.assertEqual((pv["unlisted"], pv["refusal"], pv["history"]), ("home", None, {"tasks": 1, "open": 0}))
        r = termforget.forget(str(self.t), confirm_name=self.t.name)
        self.assertEqual(r["moved"], 4)
        self.assertTrue(self.t.is_dir())

    def test_forget_unrenameable_item_is_reported_not_copied(self):
        self.dossier("t-1")
        real = termdelete._rename_excl

        def pick(src, dst):
            if "/jobs/" in src:
                raise OSError(18, "Invalid cross-device link", dst)
            return real(src, dst)
        with mock.patch.object(termdelete, "_rename_excl", pick), mock.patch.object(shutil, "copytree",
                                                                                   side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "partly failed"):
                termforget.forget(self.gone, confirm_name="gone-repo")
        self.assertTrue((self.home / "jobs" / "j-t-1" / "meta.json").is_file())    # still in place
        dest = next((self.t / ".local/share/Trash/files").iterdir())
        man = json.loads((dest / "manifest.json").read_text())
        self.assertEqual((len(man["moved"]), len(man["failed"])), (3, 1))

    def test_forget_preview_writes_nothing(self):
        self.dossier("t-1")
        before = self.snapshot()
        pv = termforget.preview(self.gone)
        self.assertEqual((pv["name"], pv["unlisted"], pv["refusal"], pv["history"]),
                         ("gone-repo", "missing", None, {"tasks": 1, "open": 0}))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.t / ".local/share/Trash/files").exists())

    def test_forget_cli_preview_and_confirm(self):
        self.dossier("t-1")
        rc, out, err = self.run_cli("repo", "forget", self.gone)
        self.assertEqual(rc, 0, err)
        self.assertIn("1 dossier", out)
        self.assertTrue((self.home / "tasks" / "t-1").is_dir())
        with mock.patch.dict(os.environ, {"BEACON_WATCHDOG": "1"}):
            rc, _, _ = self.run_cli("repo", "forget", self.gone, "--confirm", "gone-repo")
        self.assertEqual(rc, 2)
        self.assertTrue((self.home / "tasks" / "t-1").is_dir())
        rc, _, err = self.run_cli("repo", "forget", self.gone, "--confirm", "nope")
        self.assertEqual(rc, 2)
        rc, out, err = self.run_cli("repo", "forget", self.gone, "--confirm", "gone-repo")
        self.assertEqual(rc, 0, err)
        self.assertIn("forgot gone-repo", out)
        self.assertFalse((self.home / "tasks" / "t-1").exists())


class TestRepoDeleteHistory(ForgetBase):
    def setUp(self):
        super().setUp()
        self.r = termrepos.create(str(self.work))
        self.path = self.r["path"]
        self.trash = self.t / "faketrash"
        self.trash.mkdir()

    def mover(self, real):
        dst = self.trash / os.path.basename(real)
        os.rename(real, dst)
        return str(dst)

    def test_delete_history_moves_after_the_folder(self):
        self.dossier("t-1", repo=self.path)
        pv = termdelete.preview(self.path)
        self.assertEqual(pv["history"], {"tasks": 1, "open": 0})
        order = []
        real = termforget.move_history
        with mock.patch.object(termforget, "move_history",
                               lambda *a, **k: order.append(os.path.exists(self.path)) or real(*a, **k)):
            out = termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertEqual(order, [False])                             # the folder had moved already
        self.assertIsNone(out["history_error"])
        self.assertTrue((Path(out["history_trashed_to"]) / "tasks" / "t-1" / "task.json").is_file())
        self.assertFalse((self.home / "tasks" / "t-1").exists())

    def test_delete_history_failure_keeps_folder_moved_and_reports(self):
        self.dossier("t-1", repo=self.path)
        with mock.patch.object(termforget, "move_history", side_effect=OSError("disk full")):
            out = termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertFalse(os.path.exists(self.path))
        self.assertIsNone(out["history_trashed_to"])
        self.assertIn("disk full", out["history_error"])
        self.assertTrue((self.home / "tasks" / "t-1").is_dir())

    def test_delete_history_open_task_still_refuses_everything(self):
        self.dossier("t-1", repo=self.path, status="running")
        with self.assertRaisesRegex(ValueError, "open ccbridge task"):
            termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertTrue(os.path.isdir(self.path))
        self.assertTrue((self.home / "tasks" / "t-1").is_dir())

    def test_delete_history_cli_prints_it(self):
        self.dossier("t-1", repo=self.path)
        rc, out, err = self.run_cli("repo", "delete", self.path, "--confirm", "new-repository")
        self.assertEqual(rc, 0, err)
        self.assertIn("task history moved to", out)
