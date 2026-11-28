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
from ccbridge import termlaunch, termrename, termrepos, termsess  # noqa: E402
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
