# -*- coding: utf-8 -*-
"""`repo rename` fixes of review R2: every pane 0..6 (B01), only this repo's Claude Code conversations (B02), the
per-name files of a namesake repo kept (B03), the start lock and the "renaming" mark (B04), and the visible outcome
`termrepos.rename_status` / `repo list` (N2). Hermetic: the temporary home of tests/test_termrepos.py's Base."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import eureka_launch, termlaunch, termrename, termrepos, termsess  # noqa: E402
from term_helpers import key_of, sh, wait_until  # noqa: E402
from test_termrepos import Base  # noqa: E402

SID_A = "aaaaaaaa-2222-4333-8444-555555555555"
SID_B = "bbbbbbbb-2222-4333-8444-555555555555"


class RenameBase(Base):
    def setUp(self):
        super().setUp()
        self.r = termrepos.create(str(self.work))
        self.old = self.r["path"]
        self.new = str(self.work / "p")


class TestRenamePanes(RenameBase):
    def test_termrename_pane_ranges_agree(self):
        self.assertEqual(list(termrepos.PANES), list(termsess.PANES))
        self.assertEqual(list(termrepos.PANES), list(termlaunch.PANES))

    def test_termrename_stops_and_migrates_pane_6(self):
        key = termrepos.pane_keys(self.old)[0]
        for p in (1, 6):
            d = termsess.pane_dir(key, p)
            (d / "state.json").write_text(json.dumps({"state": "exited", "repo": self.old}))
        stopped = []
        with mock.patch.object(termsess, "stop", lambda k, p: stopped.append((k, p)) or "stopped"):
            termrepos.rename(self.old, "p", detach=False)
        self.assertIn((key, 6), stopped)
        nkey = termrepos.pane_keys(self.new)[0]
        for p in (1, 6):
            self.assertTrue(termrepos.pane_dir_path(nkey, p).is_dir(), p)
            self.assertEqual(json.loads((termrepos.pane_dir_path(nkey, p) / "state.json").read_text())["repo"],
                             self.new)

    def test_termrename_moves_notes_of_pane_5(self):
        notes = termlaunch.notes_path("new-repository", 5)
        notes.parent.mkdir(parents=True)
        notes.write_text("n5")
        termrepos.rename(self.old, "p", detach=False)
        self.assertEqual(termlaunch.notes_path("p", 5).read_text(), "n5")
        self.assertFalse(notes.exists())


class TestRenameConversations(Base):
    """Two repos whose paths share Claude Code's slug (`my.app`, `my_app`)."""

    def setUp(self):
        super().setUp()
        self.a, self.b = str(self.work / "my.app"), str(self.work / "my_app")
        os.mkdir(self.a)
        os.mkdir(self.b)
        termrepos._write_registry([{"name": "my.app", "path": self.a}, {"name": "my_app", "path": self.b}])
        (self.home / "term" / "sessions.json").write_text(json.dumps({f"{self.a}#1": SID_A, f"{self.b}#1": SID_B}))
        self.folder = termrepos.claude_projects() / termrepos.project_slug(self.a)
        self.folder.mkdir(parents=True)

    def put(self, name, cwd=None):
        line = json.dumps({"type": "user", "cwd": cwd}) if cwd else "{}"
        (self.folder / f"{name}.jsonl").write_text(line + "\n")

    def test_termrename_moves_only_this_repos_conversations(self):
        self.put(SID_A)
        (self.folder / SID_A).mkdir()                        # its side folder goes along
        self.put(SID_B)
        self.put("c-own", cwd=os.path.join(self.a, "sub"))
        self.put("d-theirs", cwd=self.b)
        self.put("e-unknown")
        termrepos.rename(self.a, "renamed", detach=False)
        dst = termrepos.claude_projects() / termrepos.project_slug(str(self.work / "renamed"))
        self.assertEqual(sorted(x.name for x in dst.iterdir()), sorted([f"{SID_A}.jsonl", SID_A, "c-own.jsonl"]))
        self.assertEqual(sorted(x.name for x in self.folder.iterdir()),
                         sorted([f"{SID_B}.jsonl", "d-theirs.jsonl", "e-unknown.jsonl"]))
        self.assertEqual(termlaunch.session_for(self.b, 1), (SID_B, True))

    def test_termrename_rolls_back_partial_conversation_move(self):
        self.put(SID_A)
        self.put(SID_B)
        with mock.patch.object(termrename, "_per_name_files", side_effect=OSError("boom")):
            with self.assertRaisesRegex(ValueError, "rolled back"):
                termrepos.rename(self.a, "renamed", detach=False)
        self.assertEqual(sorted(x.name for x in self.folder.iterdir()), sorted([f"{SID_A}.jsonl", f"{SID_B}.jsonl"]))
        self.assertTrue(os.path.isdir(self.a))


class TestRenameCaseVariantNamesake(Base):
    """APFS ignores case: `app`'s per-name files ARE `App`'s (override, reports, Claude + Eureka pane notes)."""

    def setUp(self):
        super().setUp()
        (self.work / "CaseProbe").touch()
        if not (self.work / "caseprobe").exists():
            self.skipTest("case-sensitive file system: `App` and `app` have separate per-name files")
        self.app, self.other = str(self.work / "x" / "app"), str(self.work / "y" / "App")
        os.makedirs(self.app)
        os.makedirs(self.other)
        termrepos._write_registry([{"name": "app", "path": self.app}, {"name": "App", "path": self.other}])

    @staticmethod
    def files(name):
        return ([termlaunch.override_path(name), termlaunch.reports_dir(name) / "r.md",
                 eureka_launch.notes_dir(name) / "notes.md"]
                + [termlaunch.notes_path(name, p) for p in termlaunch.CLAUDE_PANES])

    def put(self, name):
        for f in self.files(name):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("App's")

    def test_termrename_rename_case_collision_keeps_the_other_repos_files(self):
        self.put("App")
        out = termrepos.rename(self.app, "bar", detach=False)
        for f in self.files("App") + self.files("bar"):                # App keeps its files, bar gets copies
            self.assertEqual(f.read_text(), "App's", f)
        self.assertEqual(len(out["kept"]), len(self.files("App")), out["kept"])
        self.assertTrue(all("copied (another repo is named 'App')" in k for k in out["kept"]), out["kept"])
        self.assertIn("another repo is named 'App'", termrepos.rename_status(out["path"])["reason"])

    def test_termrename_rename_case_collision_other_spelling_of_itself_is_no_namesake(self):
        """A known path that is the renamed folder in another case (a pane conversation) is the repo itself."""
        os.rmdir(self.other)
        termrepos._write_registry([{"name": "app", "path": self.app}])
        alias = str(self.work / "x" / "APP")
        (self.home / "term" / "sessions.json").write_text(json.dumps({f"{alias}#1": SID_A}))
        self.put("app")
        out = termrepos.rename(self.app, "bar", detach=False)
        self.assertNotIn("kept", out)
        for f in self.files("app"):
            self.assertFalse(f.exists(), f)
        for f in self.files("bar"):
            self.assertTrue(f.exists(), f)


class TestRenameCaseVariantSlug(Base):
    """`my.App` and `my_app`: slugs `...-my-App` / `...-my-app`, one Claude Code folder on APFS."""

    def setUp(self):
        super().setUp()
        (self.work / "CaseProbe").touch()
        if not (self.work / "caseprobe").exists():
            self.skipTest("case-sensitive file system: the two slugs name separate folders")

    def folder(self, path):
        d = termrepos.claude_projects() / termrepos.project_slug(path)
        (d / "memory").mkdir(parents=True)
        (d / "memory" / "m.md").write_text("m")
        (d / "nocwd.jsonl").write_text("{}\n")
        return d

    def test_termrename_rename_case_collision_slug_keeps_the_shared_folder(self):
        a, b = str(self.work / "my.App"), str(self.work / "my_app")
        os.mkdir(a)
        os.mkdir(b)
        termrepos._write_registry([{"name": "my.App", "path": a}, {"name": "my_app", "path": b}])
        shared = self.folder(b)
        (shared / "own.jsonl").write_text(json.dumps({"cwd": b}) + "\n")
        termrepos.rename(b, "bar", detach=False)
        self.assertEqual(sorted(x.name for x in shared.iterdir()), ["memory", "nocwd.jsonl"])
        dst = termrepos.claude_projects() / termrepos.project_slug(str(self.work / "bar"))
        self.assertEqual([x.name for x in dst.iterdir()], ["own.jsonl"])

    def test_termrename_rename_case_collision_slug_other_spelling_of_itself_moves_all(self):
        a = str(self.work / "app")
        os.mkdir(a)
        termrepos._write_registry([{"name": "app", "path": a}])
        (self.home / "term" / "sessions.json").write_text(json.dumps({f"{self.work / 'APP'}#1": SID_A}))
        old = self.folder(a)
        termrepos.rename(a, "bar", detach=False)
        self.assertFalse(old.exists())
        dst = termrepos.claude_projects() / termrepos.project_slug(str(self.work / "bar"))
        self.assertEqual(sorted(x.name for x in dst.iterdir()), ["memory", "nocwd.jsonl"])


class TestRenameAliasSpelling(RenameBase):
    """APFS ignores case: sessions.json may record this folder as `.../APP`. It is this repo, not another one."""

    def setUp(self):
        super().setUp()
        (self.work / "CaseProbe").touch()
        if not (self.work / "caseprobe").exists():
            self.skipTest("case-sensitive file system: another case spelling is another folder")
        self.alias = str(self.work / "NEW-REPOSITORY")
        self.sessions = self.home / "term" / "sessions.json"

    def test_termrename_rename_alias_conversation_moves_with_the_repo(self):
        self.sessions.write_text(json.dumps({f"{self.old}#1": SID_A, f"{self.alias}#2": SID_B}))
        src = termrepos.claude_projects() / termrepos.project_slug(self.alias)
        src.mkdir(parents=True)
        (src / f"{SID_B}.jsonl").write_text(json.dumps({"cwd": self.alias}) + "\n")
        key = termrepos.pane_keys(self.alias)[0]
        (termsess.pane_dir(key, 2) / "state.json").write_text(json.dumps({"state": "exited", "repo": self.alias}))
        termrepos.rename(self.old, "p", detach=False)
        dst = termrepos.claude_projects() / termrepos.project_slug(self.new)
        self.assertTrue((dst / f"{SID_B}.jsonl").exists())
        self.assertEqual(json.loads(self.sessions.read_text()), {f"{self.new}#1": SID_A, f"{self.new}#2": SID_B})
        moved = termrepos.pane_dir_path(termrepos.pane_keys(self.new)[0], 2) / "state.json"
        self.assertEqual(json.loads(moved.read_text())["repo"], self.new)
        self.assertEqual(termrepos.known_paths() & {self.old, self.alias}, set())

    def test_termrename_rename_alias_conversation_of_a_taken_pane_is_kept_and_reported(self):
        self.sessions.write_text(json.dumps({f"{self.alias}#1": SID_B, f"{self.old}#1": SID_A}))
        out = termrepos.rename(self.old, "p", detach=False)
        self.assertEqual(json.loads(self.sessions.read_text()),
                         {f"{self.new}#1": SID_A, f"{self.alias}#1": SID_B})    # the folder's own spelling wins
        self.assertIn(f"{self.alias}#1", "; ".join(out["kept"]))


class TestRenameSessionsUndo(RenameBase):
    def test_termrename_sessions_undo_restores_the_exact_mapping(self):
        sessions = self.home / "term" / "sessions.json"
        before = {f"{self.old}#1": SID_A, f"{self.new}#1": "stale-1", f"{self.new}#2": "stale-2"}
        sessions.write_text(json.dumps(before))

        def fail(*a, **k):                                     # another repo's pane records a session meanwhile
            sessions.write_text(json.dumps(dict(json.loads(sessions.read_text()), **{"/elsewhere#1": "new"})))
            raise OSError("boom")
        with mock.patch.object(termrename, "_per_name_files", fail):
            with self.assertRaisesRegex(ValueError, "rename failed, rolled back"):
                termrepos.rename(self.old, "p", detach=False)
        self.assertEqual(json.loads(sessions.read_text()), dict(before, **{"/elsewhere#1": "new"}))


class TestRenameNamesake(Base):
    def test_termrename_copies_files_of_a_namesake_repo(self):
        a, b = self.work / "a" / "foo", self.work / "b" / "foo"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        termrepos._write_registry([{"name": "foo", "path": str(a)}, {"name": "foo", "path": str(b)}])
        ov = termlaunch.override_path("foo")
        ov.parent.mkdir(parents=True)
        ov.write_text("shared")
        termlaunch.reports_dir("foo").mkdir(parents=True)
        (termlaunch.reports_dir("foo") / "r.md").write_text("r")
        out = termrepos.rename(str(a), "bar", detach=False)
        self.assertEqual(ov.read_text(), "shared")                         # b/foo keeps its files
        self.assertEqual(termlaunch.override_path("bar").read_text(), "shared")
        self.assertEqual((termlaunch.reports_dir("bar") / "r.md").read_text(), "r")
        self.assertTrue((termlaunch.reports_dir("foo") / "r.md").is_file())
        self.assertTrue(any("copied" in k for k in out["kept"]))

    def test_termrename_per_name_move_failing_midway_undoes_the_earlier_ones(self):
        r = termrepos.create(str(self.work))
        ov, reports = termlaunch.override_path("new-repository"), termlaunch.reports_dir("new-repository")
        ov.parent.mkdir(parents=True)
        ov.write_text("o")
        reports.mkdir(parents=True)
        real_rename = os.rename

        def rename(a, b):
            if str(a) == str(reports):
                raise OSError("boom")
            real_rename(a, b)
        with mock.patch.object(termrename.os, "rename", rename):
            with self.assertRaisesRegex(ValueError, "rename failed, rolled back: OSError: boom"):
                termrepos.rename(r["path"], "p", detach=False)
        self.assertEqual(ov.read_text(), "o")
        self.assertFalse(termlaunch.override_path("p").exists())
        self.assertTrue(os.path.isdir(r["path"]))

    def _fail_midway(self, target, name, boom_on):
        """Rename the repo with `target.name` raising on the first call `boom_on` picks (its undo calls work)."""
        real, fired = getattr(target, name), []

        def fn(*a, **kw):
            if not fired and boom_on(*a):
                fired.append(1)
                raise OSError("boom")
            return real(*a, **kw)
        with mock.patch.object(target, name, fn):
            with self.assertRaisesRegex(ValueError, "rename failed, rolled back: OSError: boom"):
                termrepos.rename(self._r["path"], "p", detach=False)
        self.assertTrue(fired)
        self.assertTrue(os.path.isdir(self._r["path"]))

    def _conversations(self, *names):
        self._r = termrepos.create(str(self.work))
        proj = termrepos.claude_projects()
        src = proj / termrepos.project_slug(self._r["path"])
        src.mkdir(parents=True)
        for n in names:
            (src / n).write_text("{}\n")
        return src, proj / termrepos.project_slug(str(self.work / "p"))

    def test_termrename_conversation_merge_failing_midway_undoes_the_earlier_ones(self):
        src, dst = self._conversations("a.jsonl", "b.jsonl")
        dst.mkdir()                                            # the new slug exists: merge file by file
        self._fail_midway(termrename.os, "rename", lambda a, b: str(a).endswith("b.jsonl"))
        self.assertEqual(sorted(os.listdir(src)), ["a.jsonl", "b.jsonl"])
        self.assertEqual(os.listdir(dst), [])

    def test_termrename_conversation_take_failing_midway_undoes_the_earlier_ones(self):
        src, dst = self._conversations("a.jsonl", "b.jsonl")
        (src / "z.jsonl").write_text('{"cwd": "/elsewhere"}\n')    # foreign: only a and b are taken
        self._fail_midway(termrename.os, "rename", lambda a, b: str(a).endswith("b.jsonl"))
        self.assertEqual(sorted(os.listdir(src)), ["a.jsonl", "b.jsonl", "z.jsonl"])
        self.assertFalse(dst.exists())                         # the folder it made is gone too

    def _panes(self):
        self._r = termrepos.create(str(self.work))
        old, new = self._r["path"], str(self.work / "p")
        key, nkey = termrepos.pane_keys(old)[0], termrepos.pane_keys(new)[0]
        dirs = {}
        for pane in (1, 2):
            d = termrepos.pane_dir_path(key, pane)
            d.mkdir(parents=True)
            (d / "state.json").write_text(json.dumps({"repo": old}))
            (d / "spec.json").write_text(json.dumps({"repo": old}))
            dirs[d] = termrepos.pane_dir_path(nkey, pane)
        return dirs

    def _assert_panes_back(self, dirs):
        for d, moved in dirs.items():
            self.assertFalse(moved.exists())
            for f in ("state.json", "spec.json"):
                self.assertEqual(json.loads((d / f).read_text())["repo"], self._r["path"])

    def test_termrename_pane_dir_move_failing_midway_undoes_the_earlier_ones(self):
        dirs = self._panes()
        second = list(dirs)[1]
        self._fail_midway(termrename.os, "rename", lambda a, b: str(a) == str(second))
        self._assert_panes_back(dirs)

    def test_termrename_pane_record_utime_failing_midway_restores_the_record(self):
        dirs = self._panes()
        self._fail_midway(termrename.os, "utime", lambda p, *a: str(p).endswith("spec.json"))
        self._assert_panes_back(dirs)

    def test_termrename_per_name_copy_failing_midway_leaves_no_partial_copy(self):
        a, b = self.work / "a" / "foo", self.work / "b" / "foo"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        termrepos._write_registry([{"name": "foo", "path": str(a)}, {"name": "foo", "path": str(b)}])
        ov = termlaunch.override_path("foo")
        ov.parent.mkdir(parents=True)
        ov.write_text("shared")
        reports = termlaunch.reports_dir("foo")
        reports.mkdir(parents=True)

        def copytree(src, dst):
            os.makedirs(dst)
            (dst / "half").write_text("h")
            raise OSError("disk full")
        with mock.patch.object(termrename.shutil, "copytree", copytree):
            with self.assertRaisesRegex(ValueError, "rename failed, rolled back: OSError: disk full"):
                termrepos.rename(str(a), "bar", detach=False)
        self.assertFalse(termlaunch.override_path("bar").exists())
        self.assertFalse(termlaunch.reports_dir("bar").exists())
        self.assertEqual(ov.read_text(), "shared")
        self.assertTrue(reports.is_dir())

    def test_termrename_keeps_a_dangling_link_at_the_new_name(self):
        r = termrepos.create(str(self.work))
        ov, new = termlaunch.override_path("new-repository"), termlaunch.override_path("p")
        ov.parent.mkdir(parents=True)
        ov.write_text("o")
        new.symlink_to(self.work / "nowhere.md")
        out = termrepos.rename(r["path"], "p", detach=False)
        self.assertTrue(new.is_symlink())
        self.assertEqual(ov.read_text(), "o")
        self.assertTrue(any("exists" in k for k in out["kept"]), out)

    def test_termrename_reports_existing_target_file(self):
        r = termrepos.create(str(self.work))
        termlaunch.override_path("new-repository").parent.mkdir(parents=True)
        termlaunch.override_path("new-repository").write_text("old")
        termlaunch.override_path("p").write_text("already")
        out = termrepos.rename(r["path"], "p", detach=False)
        self.assertEqual(termlaunch.override_path("p").read_text(), "already")
        self.assertTrue(any("exists" in k for k in out["kept"]))
        self.assertIn("exists", termrepos.rename_status(out["path"])["reason"])


HOLD = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
from ccbridge import resources
with resources.lock():
    print("held", flush=True)
    sys.stdin.readline()
'''


class TestRenameStartLock(RenameBase):
    def test_termrename_waits_for_the_start_lock(self):
        h = subprocess.Popen([sys.executable, "-c", HOLD, str(ROOT)], stdout=subprocess.PIPE, stdin=subprocess.PIPE,
                             text=True)
        try:
            self.assertEqual(h.stdout.readline().strip(), "held")
            done = []
            t = threading.Thread(target=lambda: done.append(termrepos.rename(self.old, "p", detach=False)))
            t.start()
            t.join(1.0)
            self.assertEqual(done, [])                       # blocked while another process holds the lock
            self.assertTrue(os.path.isdir(self.old))
            h.stdin.write("\n")
            h.stdin.flush()
            t.join(20)
            self.assertEqual(done[0]["path"], self.new)
        finally:
            h.kill()
            h.wait()

    def test_termrename_rechecks_after_stopping_panes(self):
        calls = []

        def refusal(real, name):
            calls.append(real)
            return None if len(calls) < 3 else "open ccbridge task(s) use it: t-x"   # a task started meanwhile
        with mock.patch.object(termrepos, "_refusal", refusal):
            with self.assertRaisesRegex(ValueError, "after stopping the panes.*t-x"):
                termrepos.rename(self.old, "p", detach=False)
        self.assertTrue(os.path.isdir(self.old))
        self.assertFalse(os.path.exists(self.new))
        st = termrepos.rename_status(self.old)
        self.assertEqual(st["state"], "failed")
        self.assertFalse(termrepos.renaming(self.old))        # its panes are startable again

    def test_termrename_pane_start_refused_while_renaming(self):
        termrepos.set_status(self.old, state="renaming", pid=os.getpid(), old_path=self.old, path=self.new)
        with self.assertRaisesRegex(termsess.TermError, "being renamed"):
            termsess.start(key_of(self.old), self.old, 0, command=sh("exec /bin/sleep 60"))
        with self.assertRaisesRegex(ValueError, "another rename"):
            with mock.patch.object(termrename.os, "getpid", return_value=1):
                termrename._do_rename(self.old, "p")


class TestRenameStatus(RenameBase):
    def row(self):
        return termrepos.extra_repos()[0]

    def test_termrepos_rename_status_renamed_shown_on_repo(self):
        created = self.row()["created_ts"]
        termrepos.rename(self.old, "p", detach=False)
        st = self.row()["rename"]
        self.assertEqual((st["state"], st["old_path"], st["path"]), ("renamed", self.old, self.new))
        self.assertIsNone(termrepos.rename_status(self.old))
        self.assertEqual(self.row()["created_ts"], created)          # kept by the rename (listed first still)
        with mock.patch.object(termrepos.time, "time", return_value=time.time() + termrepos.STATUS_KEEP + 5):
            self.assertIsNone(termrepos.rename_status(self.new))

    def test_termrepos_rename_status_failed_rolled_back(self):
        with mock.patch.object(termrename, "_migrate_pane_dirs", side_effect=OSError("boom")):
            with self.assertRaisesRegex(ValueError, "rolled back: OSError: boom"):
                termrepos.rename(self.old, "p", detach=False)
        st = self.row()["rename"]
        self.assertEqual(st["state"], "failed")
        self.assertIn("rolled back", st["reason"])
        self.assertNotIn("partially", st["reason"])
        key = key_of(self.old)
        try:                                                  # startable again
            self.assertEqual(termsess.start(key, self.old, 0, command=sh("exec /bin/sleep 60")), "running")
        finally:
            termsess.stop(key, 0)

    def test_termrepos_rename_status_partial_when_an_undo_fails(self):
        real_write = termrepos._write_registry
        n = []

        def write(rows):
            n.append(1)
            if len(n) > 1:
                raise OSError("disk full")                    # the undo's registry write
            real_write(rows)
        with mock.patch.object(termrename, "_migrate_pane_dirs", side_effect=OSError("boom")), \
                mock.patch.object(termrepos, "_write_registry", write):
            with self.assertRaisesRegex(ValueError, "partially rolled back.*disk full"):
                termrepos.rename(self.old, "p", detach=False)
        self.assertEqual(termrepos.rename_status(self.old)["state"], "partial")

    def test_termrepos_rename_status_dead_renamer_reads_failed(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        termrepos.set_status(self.old, state="renaming", pid=p.pid, old_path=self.old, path=self.new)
        st = termrepos.rename_status(self.old)
        self.assertEqual(st["state"], "failed")
        self.assertIn("died mid-rename", st["reason"])
        self.assertFalse(termrepos.renaming(self.old))

    def test_termrepos_rename_status_helper_refusal(self):
        (self.work / "p").mkdir()
        self.assertEqual(termrepos.helper_main(0, self.old, "p", wait=0, grace=0), 1)
        st = termrepos.rename_status(self.old)
        self.assertEqual(st["state"], "failed")
        self.assertIn("destination exists", st["reason"])

    def test_termrepos_rename_status_detached_shows_renaming_then_renamed(self):
        with mock.patch.dict(os.environ, {"CCBRIDGE_TERM_PANE": "1", "CCBRIDGE_RENAME_GRACE": "0",
                                          "CCBRIDGE_RENAME_WAIT": "1"}):
            termrepos.rename(self.old, "p")
        self.assertIn(termrepos.rename_status(self.old)["state"], ("renaming",))
        self.assertTrue(wait_until(lambda: (termrepos.rename_status(self.new) or {}).get("state") == "renamed",
                                   timeout=45))

    def test_termrepos_rename_status_in_repo_list(self):
        from ccbridge import cli_repo
        termrepos.set_status(self.old, state="failed", reason="rename refused: x", old_path=self.old, path=self.new)
        args = mock.Mock(op="list", json=False)
        with mock.patch("sys.stdout") as out:
            cli_repo.cmd_repo(args)
        text = "".join(c.args[0] for c in out.write.call_args_list)
        self.assertIn(f"new-repository\t{self.old}\tfailed: rename refused: x", text)
