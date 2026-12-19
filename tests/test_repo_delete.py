# -*- coding: utf-8 -*-
"""`repo delete` (`ccbridge.termdelete`, `cli_repo`): the folder goes to the Trash (a fake mover, or the `~/.Trash`
fallback of the temporary home), every refusal, panes stopped and their state set aside, registry / sessions cleaned,
the "deleting" mark. Hermetic: the temporary home of tests/test_termrepos.py's Base (HOME, CCBRIDGE_HOME,
CLAUDE_CONFIG_DIR under /tmp); Finder (`osascript`) is never reached: every test passes a mover or patches
`finder_trash`."""
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import cli, config, jobs, tasks, termdelete, termlaunch, termrepos, termsess  # noqa: E402
from mac_only import mac_branch  # noqa: E402
from test_termrepos import Base  # noqa: E402


class DeleteBase(Base):
    def setUp(self):
        super().setUp()
        self.r = termrepos.create(str(self.work))
        self.path = self.r["path"]
        self.trash = self.t / "faketrash"
        self.trash.mkdir()
        self.moved, self.n = [], 0

    def mover(self, real):
        dst = self.trash / f"{self.n}-{os.path.basename(real)}"
        self.n += 1
        os.rename(real, dst)
        self.moved.append(real)
        return str(dst)

    def refused(self, path, name, regex, **kw):
        with self.assertRaisesRegex(ValueError, regex):
            termdelete.delete(str(path), confirm_name=name, mover=self.mover, **kw)
        self.assertEqual(self.moved, [])


class TestRepoDelete(DeleteBase):
    def test_repo_delete_moves_to_trash_and_cleans_up(self):
        key = termrepos.pane_keys(self.path)[0]
        for p in (0, 1, 6):
            (termsess.pane_dir(key, p) / "state.json").write_text(json.dumps({"state": "exited", "repo": self.path}))
        termlaunch._write_json(termrepos.term_dir() / "sessions.json",
                               {f"{self.path}#1": "sid-a", "/elsewhere#1": "sid-b"})
        notes = termlaunch.notes_path("new-repository", 2)
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text("old notes")
        stopped = []
        real_stop = termsess.stop
        with mock.patch.object(termsess, "stop", lambda k, p: stopped.append((k, p)) or real_stop(k, p)):
            out = termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertEqual(out, {"name": "new-repository", "path": self.path,
                               "trashed_to": str(self.trash / "0-new-repository"),
                               "history_trashed_to": None, "history_error": None})
        self.assertFalse(os.path.exists(self.path))
        self.assertTrue((self.trash / "0-new-repository" / ".git").is_dir())     # moved whole, nothing removed
        self.assertIn((key, 6), stopped)
        self.assertEqual(termrepos.extra_repos(), [])
        for p in (0, 1, 6):
            self.assertFalse(termrepos.pane_dir_path(key, p).exists(), p)
        self.assertEqual(json.loads((termrepos.term_dir() / "sessions.json").read_text()), {"/elsewhere#1": "sid-b"})
        self.assertFalse(notes.exists())
        kept = list((termrepos.term_dir() / "deleted").iterdir())
        self.assertEqual(len(kept), 1)
        self.assertEqual(json.loads((kept[0] / "sessions.json").read_text()), {f"{self.path}#1": "sid-a"})
        log = (termrepos.term_dir() / "delete.log").read_text()
        self.assertIn(f"ok {self.path} -> {self.trash / '0-new-repository'}", log)
        self.assertIsNone(termrepos.rename_status(self.path))
        again = termrepos.create(str(self.work))                 # a later repo at the same path starts fresh
        self.assertEqual(again["path"], self.path)
        self.assertEqual(termsess.listed(key), [1])
        self.assertFalse(termrepos.pane_dir_path(key, 6).exists())
        self.assertNotIn(f"{self.path}#1", termrepos._sessions())
        self.assertFalse(termrepos.renaming(self.path))

    def test_repo_delete_by_name_dotdot_and_symlink(self):
        termdelete.delete("new-repository", confirm_name="new-repository", mover=self.mover)
        self.assertEqual(self.moved, [self.path])
        self.moved = []
        b = termrepos.create(str(self.work))["path"]
        link = self.t / "link"
        os.symlink(b, link)
        self.refused(link, "link", "type the folder's name 'new-repository'")    # the real folder's name
        termdelete.delete(str(self.work / "x" / ".." / "new-repository"), confirm_name="new-repository",
                          mover=self.mover)
        self.assertEqual(self.moved, [b])

    def test_repo_delete_refuses_wrong_confirm(self):
        for name in ("", None, "new-repositor", "New-Repository", "new-repository "):
            with self.subTest(name=name):
                self.refused(self.path, name, "type the folder's name")
        self.assertTrue(os.path.isdir(self.path))

    def test_repo_delete_refuses_missing_and_unknown(self):
        self.refused(self.work / "nope", "nope", "not an existing directory")
        f = self.work / "file"
        f.write_text("x")
        self.refused(f, "file", "not an existing directory")
        (self.work / "stranger").mkdir()
        self.refused(self.work / "stranger", "stranger", "not a registered or known repo")

    def test_repo_delete_refuses_home_root_and_ancestors(self):
        self.refused(self.t, self.t.name, "home folder")
        self.refused(self.t.parent, self.t.parent.name, "home folder")
        self.refused("/", "", "home folder")

    def test_repo_delete_refuses_protected_paths(self):
        cases = [self.t / "beacon-frozen", self.t / "labhand", self.home, self.home / "tasks",
                 self.home / "worktrees", self.home / "jobs", self.t / ".ccbridge", self.t / ".claude",
                 self.claude_dir, self.home / "worktrees" / "some-task"]
        for p in cases:
            p.mkdir(parents=True, exist_ok=True)
            with self.subTest(p=p):
                self.refused(p, p.name, "is, contains or lies inside")
        holder = self.work / "holder"                           # contains a protected folder
        (holder / "labhand").mkdir(parents=True)
        with mock.patch.object(config, "load", return_value=dict(config.DEFAULTS,
                                                               frozen_source=str(holder / "labhand"))):
            self.refused(holder, "holder", "frozen source")

    def test_repo_delete_refuses_ccbridge_checkout(self):
        inside = Path(self.path) / "sub"
        inside.mkdir()
        with mock.patch.object(config, "repo_root", return_value=inside):
            self.refused(self.path, "new-repository", "ccbridge's own checkout")
        with mock.patch.object(config, "repo_root", return_value=Path(self.path)):
            self.refused(self.path, "new-repository", "ccbridge's own checkout")

    def test_repo_delete_refuses_the_plugin_repos(self):
        """Review F3: the plugin repos the bridge loads (default dirs or configured) are refused like its own checkout."""
        from ccbridge import ext, termguard
        plugs = {}
        for n in ext.NAMES:
            plugs[n] = os.path.realpath(termrepos.create(str(self.work))["path"])
        with mock.patch.object(ext, "plugin_dir", lambda n, cfg=None: (plugs[n], False)):
            for n, p in plugs.items():
                with self.subTest(n=n):
                    self.assertIn(f"ccbridge's {n} plugin", termguard.path_refusal(p) or "")
                    self.refused(p, os.path.basename(p), f"ccbridge's {n} plugin")
                    self.assertIn("holds ccbridge's own code", termrepos.in_use(p) or "")
            self.assertIsNone(termguard.path_refusal(self.path))

    def test_repo_delete_refuses_open_task_and_live_job(self):
        tasks.new_task("x", repo=self.path, workdir=self.path)
        self.refused(self.path, "new-repository", "open ccbridge task")
        job = mock.Mock(id="j1", meta={"cwd": os.path.join(self.path, "sub")})
        with mock.patch.object(tasks, "all_tasks", return_value=[]), \
                mock.patch.object(jobs, "active_jobs", return_value=[job]):
            self.refused(self.path, "new-repository", "live job")
        self.assertTrue(os.path.isdir(self.path))

    def test_repo_delete_refuses_while_renaming_or_deleting(self):
        sleeper = subprocess.Popen(["sleep", "30"])
        try:
            for state in ("renaming", "deleting"):
                termrepos.set_status(self.path, state=state, pid=sleeper.pid, path=self.path)
                self.refused(self.path, "new-repository", f"a {state[:-3]}e .* is running")
        finally:
            sleeper.kill()
            sleeper.wait()
        termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)   # dead pid: no mark

    def test_repo_delete_refuses_from_own_pane(self):
        with mock.patch.object(os, "getcwd", return_value=os.path.join(self.path, "src")):
            self.refused(self.path, "new-repository", "own panes", from_cli=True)
        with mock.patch.dict(os.environ, {"CCBRIDGE_TERM_PANE": "new-repository:2"}):
            self.refused(self.path, "new-repository", "own panes", from_cli=True)
        with mock.patch.dict(os.environ, {"CCBRIDGE_TERM_PANE": "other:1"}):
            termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover, from_cli=True)

    def test_repo_delete_marks_deleting_and_pane_start_refused(self):
        seen = []

        def mover(real):
            seen.append(termrepos.renaming(real))
            with self.assertRaises(termsess.TermError):
                termsess.start(termrepos.pane_keys(real)[0], real, 1, command={"argv": ["true"]})
            return self.mover(real)
        termdelete.delete(self.path, confirm_name="new-repository", mover=mover)
        self.assertEqual(seen, [True])

    def test_repo_delete_failed_move_keeps_folder_and_clears_mark(self):
        def bad(real):
            raise OSError("no trash today")
        with self.assertRaisesRegex(ValueError, "still at"):
            termdelete.delete(self.path, confirm_name="new-repository", mover=bad)
        self.assertTrue(os.path.isdir(self.path))
        self.assertFalse(termrepos.renaming(self.path))
        self.assertEqual(len(termrepos.extra_repos()), 1)
        self.assertIn("FAILED", (termrepos.term_dir() / "delete.log").read_text())

    def test_repo_delete_failure_after_move_clears_mark(self):
        with mock.patch.object(termdelete, "_drop_rows", side_effect=OSError("disk")):   # after the move
            with self.assertRaisesRegex(ValueError, "check the Trash"):
                termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertFalse(termrepos.renaming(self.path))
        self.assertNotIn(self.path, termrepos._read_status())


class TestRepoDeleteAlias(DeleteBase):
    def test_repo_delete_alias_is_not_namesake(self):
        """APFS ignores case: `.../NEW-REPOSITORY` in sessions.json is the deleted folder, not another repo."""
        (self.work / "CaseProbe").touch()
        if not (self.work / "caseprobe").exists():
            self.skipTest("case-sensitive file system: another case spelling is another folder")
        termlaunch._write_json(termrepos.term_dir() / "sessions.json",
                               {f"{self.work / 'NEW-REPOSITORY'}#1": "sid-a"})
        ov = termlaunch.override_path("new-repository")
        ov.parent.mkdir(parents=True, exist_ok=True)
        ov.write_text("this repo's")
        termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertFalse(ov.exists())


class TestRepoDeleteAliasState(DeleteBase):
    """P10: sessions keys, registry rows and pane dirs under another spelling of the deleted folder are its own."""
    def setUp(self):
        super().setUp()
        (self.work / "CaseProbe").touch()
        if not (self.work / "caseprobe").exists():
            self.skipTest("case-sensitive file system: another case spelling is another folder")
        self.alias = str(self.work / "NEW-REPOSITORY")
        self.sessions = termrepos.term_dir() / "sessions.json"
        self.before = {f"{self.alias}#1": "sid-a", "/elsewhere#1": "sid-b"}
        termlaunch._write_json(self.sessions, self.before)
        termrepos._write_registry(termrepos._read_registry() + [{"name": "NEW-REPOSITORY", "path": self.alias}])
        self.key = termrepos.pane_keys(self.alias)[0]
        (termsess.pane_dir(self.key, 1) / "state.json").write_text(
            json.dumps({"state": "exited", "repo": self.alias}))
        self.pane = termrepos.pane_dir_path(self.key, 1)

    def assert_gone(self):
        self.assertEqual(json.loads(self.sessions.read_text()), {"/elsewhere#1": "sid-b"})
        self.assertFalse(self.pane.exists())
        self.assertEqual(termrepos.extra_repos(), [])
        self.assertNotIn(self.alias, termrepos.known_paths())

    def test_repo_delete_alias_state_is_set_aside(self):
        stopped, real_stop = [], termsess.stop
        with mock.patch.object(termsess, "stop", lambda k, p: stopped.append((k, p)) or real_stop(k, p)):
            termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertIn((self.key, 1), stopped)
        self.assert_gone()

    def test_repo_delete_alias_state_restored_when_the_move_fails(self):
        def fail(real):
            raise OSError("disk")
        with self.assertRaisesRegex(ValueError, "delete failed"):
            termdelete.delete(self.path, confirm_name="new-repository", mover=fail)
        self.assertEqual(json.loads(self.sessions.read_text()), self.before)
        self.assertTrue((self.pane / "state.json").exists())

    def test_repo_delete_alias_state_cleaned_when_a_dead_delete_is_finished(self):
        """The folder is gone then, so identity says nothing: the delete's record names the spellings."""
        def die(real):                                         # killed right after the move: nothing cleaned up
            self.mover(real)
            raise KeyboardInterrupt
        own = termdelete._own

        def keep_record(real, token, **changes):               # a dead process never drops its record
            return bool(changes) and own(real, token, **changes)
        with mock.patch.object(termdelete, "_drop_rows"), mock.patch.object(termdelete, "_own", keep_record), \
                mock.patch.object(termdelete, "_set_aside", return_value=self.t / "none"):
            with self.assertRaises(KeyboardInterrupt):
                termdelete.delete(self.path, confirm_name="new-repository", mover=die)
        doc = termrepos._read_status()
        doc[self.path].update(pid=999999)
        termdelete._write_status(doc)
        ov = termlaunch.override_path("new-repository")
        ov.parent.mkdir(parents=True, exist_ok=True)
        ov.write_text("this repo's")
        self.assertEqual(termdelete.finish_stale(), [self.path])
        self.assert_gone()
        self.assertFalse(ov.exists())


@mac_branch(termdelete)
class TestRepoDeleteTrash(DeleteBase):
    def refuse_finder(self):
        return mock.patch.object(termdelete, "finder_trash", side_effect=termdelete.FinderRefused("not allowed"))

    def test_repo_delete_home_trash_fallback_and_collisions(self):
        trash = self.t / ".Trash"
        trash.mkdir()
        (trash / "new-repository").mkdir()                      # an empty folder of that name: never replaced
        with self.refuse_finder():
            out = termdelete.delete(self.path, confirm_name="new-repository")
        self.assertNotEqual(out["trashed_to"], str(trash / "new-repository"))
        self.assertTrue(out["trashed_to"].startswith(str(trash / "new-repository ")))
        self.assertTrue(os.path.isdir(os.path.join(out["trashed_to"], ".git")))
        self.assertEqual(os.listdir(trash / "new-repository"), [])
        b = termrepos.create(str(self.work))["path"]
        with self.refuse_finder():
            out2 = termdelete.delete(b, confirm_name="new-repository")
        self.assertNotIn(out2["trashed_to"], (out["trashed_to"], str(trash / "new-repository")))
        self.assertEqual(len(os.listdir(trash)), 3)
        self.assertIn("Finder refused", (termrepos.term_dir() / "delete.log").read_text())

    def test_repo_delete_finder_gets_path_as_argument(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            dst = self.trash / "x"
            os.rename(argv[-1], dst)
            return subprocess.CompletedProcess(argv, 0, f"{dst}/\n", "")
        odd = self.work / 'we"ird name'
        os.rename(self.path, odd)
        with mock.patch.object(subprocess, "run", run):
            self.assertEqual(termdelete.finder_trash(str(odd)), str(self.trash / "x"))
        self.assertEqual(calls[0][:2], ["osascript", "-e"])
        self.assertEqual(calls[0][-1], str(odd))                # passed as argv: no quoting in the script
        self.assertNotIn(str(odd), calls[0][2])

    def test_repo_delete_finder_failure_detected(self):
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "-1743")):
            with self.assertRaises(termdelete.FinderRefused):
                termdelete.finder_trash(self.path)
        self.assertTrue(os.path.isdir(self.path))


@mac_branch(termdelete)
class TestRepoDeleteCli(DeleteBase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_repo_delete_cli(self):
        rc, _, err = self.run_cli("repo", "delete", "new-repository", "--confirm", "nope")
        self.assertEqual(rc, 2)
        self.assertIn("type the folder's name", err)
        with mock.patch.dict(os.environ, {"BEACON_WATCHDOG": "1"}):
            rc, _, err = self.run_cli("repo", "delete", "new-repository", "--confirm", "new-repository")
        self.assertEqual(rc, 2)
        self.assertTrue(os.path.isdir(self.path))
        rc, _, _ = self.run_cli("repo", "delete", "new-repository")              # --confirm required
        self.assertEqual(rc, 2)
        with mock.patch.object(termdelete, "finder_trash", side_effect=termdelete.FinderRefused("no")):
            rc, out, err = self.run_cli("repo", "delete", "new-repository", "--confirm", "new-repository")
        self.assertEqual(rc, 0, err)
        self.assertIn("moved to the Trash", out)
        self.assertTrue((self.t / ".Trash" / "new-repository" / ".git").is_dir())

    def test_repo_delete_cli_refused_in_own_pane(self):
        with mock.patch.dict(os.environ, {"CCBRIDGE_TERM_PANE": "new-repository:1"}):
            rc, _, err = self.run_cli("repo", "delete", self.path, "--confirm", "new-repository")
        self.assertEqual(rc, 2)
        self.assertIn("own panes", err)
        self.assertTrue(os.path.isdir(self.path))
