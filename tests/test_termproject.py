# -*- coding: utf-8 -*-
"""Claude Code's project data (transcripts, auto memory) follows a renamed repo to its new path's key
(`ccbridge/termproject.py`). Hermetic: a fake `~/.claude` under the temporary HOME of tests/test_termrepos.py's Base."""
import json
import os
import signal
import stat
import sys
import unicodedata
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import termlaunch, termproject, termrename, termrepos, termrestart  # noqa: E402
from test_termrepos import Base  # noqa: E402

SID = "aaaaaaaa-2222-4333-8444-555555555555"


def tree(d):
    """{relative path: text} of every file under `d`."""
    return {str(p.relative_to(d)): p.read_text() for p in sorted(Path(d).rglob("*")) if p.is_file()}


class ProjectBase(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("CLAUDE_CONFIG_DIR")                  # Base's patch restores it: the fake HOME's ~/.claude counts
        self.proj = self.t / ".claude" / "projects"
        self.old, self.new = self.repo("app"), str(self.work / "product")

    def repo(self, name):
        path = str(self.work / name)
        os.makedirs(path)
        termrepos._write_registry(termrepos._read_registry() + [{"name": name, "path": path}])
        return path

    def put(self, path, **files):
        """Write files into `path`'s key folder; `__` in a name is a folder separator. -> the folder"""
        d = self.proj / termproject.key(path)
        for name, text in files.items():
            f = d / name.replace("__", "/")
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        return d

    def data(self, path, cwd=None):
        return self.put(path, **{f"{SID}.jsonl": json.dumps({"cwd": cwd or path}) + "\n",
                                 f"{SID}__subagents__s.jsonl": "sub", "memory__MEMORY.md": "index",
                                 "memory__topic.md": "topic"})

    def asides(self, path):
        """The folders `path`'s key folder was renamed aside to."""
        return sorted(self.proj.glob(termproject.key(path) + ".renamed-*"))

    def log(self):
        return (self.home / "term" / "rename.log").read_text()


class TestMoves(ProjectBase):
    def test_rename_moves_claude_project(self):
        (self.home / "term").mkdir(exist_ok=True)
        (self.home / "term" / "sessions.json").write_text(json.dumps({f"{self.old}#1": SID}))
        src, dst = self.data(self.old), self.proj / termproject.key(self.new)
        before, ino = tree(src), src.stat().st_ino
        out = termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(tree(dst), before)
        self.assertEqual(dst.stat().st_ino, ino)                          # one rename, not a copy
        self.assertFalse(src.exists())
        self.assertNotIn("kept", out)
        self.assertIn(f"claude project data: moved {src} -> {dst}", self.log())
        self.assertEqual(termlaunch.session_for(self.new, 1), (SID, True))

    def test_rename_moves_claude_project_before_the_panes_start(self):
        src, dst = self.data(self.old), self.proj / termproject.key(self.new)
        seen = []
        with mock.patch.object(termrestart, "after_rename",
                               lambda *a: seen.append((src.exists(), (dst / "memory" / "MEMORY.md").exists())) or []):
            termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(seen, [(False, True)])

    def test_rename_moves_claude_project_while_panes_cannot_start(self):
        """`follow` runs while the repo is still marked "renaming" (termsess.start refuses its panes)."""
        self.data(self.old)
        seen, real = [], termproject.follow

        def follow(*a):
            seen.append((termrepos.rename_status(self.old) or {}).get("state"))
            return real(*a)
        with mock.patch.object(termproject, "follow", follow):
            termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(seen, ["renaming"])

    def test_rename_moves_claude_project_again_after_an_earlier_rename(self):
        """The transcripts of a repo renamed before still record the older path: memory follows all the same."""
        self.data(self.old)
        termrepos.rename(self.old, "product", detach=False)
        termrepos.rename(self.new, "final", detach=False)
        dst = self.proj / termproject.key(str(self.work / "final"))
        self.assertEqual(len(tree(dst)), 4)
        self.assertEqual([d.name for d in self.proj.iterdir()], [dst.name])

    def test_rename_moves_claude_project_only_its_own_key(self):
        others = [self.repo("app-2"), self.repo("app2"), os.path.join(self.old, ".claude", "worktrees", "x"),
                  str(self.home / "worktrees" / "t1-app")]
        dirs = [self.data(p) for p in others]
        before = [tree(d) for d in dirs]
        self.data(self.old)
        termrepos.rename(self.old, "product", detach=False)
        self.assertEqual([tree(d) for d in dirs], before)
        self.assertEqual(sorted(d.name for d in self.proj.iterdir()),
                         sorted([d.name for d in dirs] + [termproject.key(self.new)]))

    def test_rename_moves_claude_project_failure_never_fails_the_rename(self):
        src, real = self.data(self.old), os.rename

        def boom(a, b):
            if str(a) == str(src):
                raise PermissionError("no")
            real(a, b)
        with mock.patch.object(termproject.os, "rename", boom):
            out = termrepos.rename(self.old, "product", detach=False)
        self.assertTrue(os.path.isdir(self.new))
        self.assertFalse(os.path.exists(self.old))
        self.assertEqual(len(tree(src)), 4)
        self.assertEqual(termrepos.rename_status(self.new)["state"], "renamed")
        self.assertIn("FAILED", "; ".join(out["kept"]))
        self.assertIn("PermissionError: no", self.log())

    def test_rename_moves_claude_project_unexpected_error_never_fails_the_rename(self):
        self.data(self.old)
        with mock.patch.object(termproject, "_key_pairs", side_effect=RuntimeError("bug")):
            termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(termrepos.rename_status(self.new)["state"], "renamed")
        self.assertIn("claude project data: FAILED: RuntimeError: bug", self.log())

    def test_rename_moves_claude_project_not_when_the_rename_rolls_back(self):
        src = self.data(self.old)
        before = tree(src)
        with mock.patch.object(termrename, "_per_name_files", side_effect=OSError("boom")):
            with self.assertRaisesRegex(ValueError, "rolled back"):
                termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(tree(src), before)
        self.assertFalse((self.proj / termproject.key(self.new)).exists())

    def test_rename_moves_claude_project_none_is_logged(self):
        termrepos.rename(self.old, "product", detach=False)
        self.assertIn("claude project data: none under", self.log())
        self.assertFalse(self.proj.exists())

    def test_rename_moves_claude_project_same_key_stays(self):
        a = self.repo("my.app")                                # my.app -> my-app: the key does not change
        src = self.data(a)
        before = tree(src)
        termrepos.rename(a, "my-app", detach=False)
        self.assertEqual(tree(src), before)
        self.assertIn("same key", self.log())

    def test_rename_moves_claude_project_shared_with_an_unknown_repo(self):
        """`my_app` is no repo ccbridge knows, but it exists and uses `my.app`'s key folder too."""
        a, b = self.repo("my.app"), str(self.work / "my_app")
        os.mkdir(b)
        src = self.data(a)
        self.put(a, theirs=" ", **{"b.jsonl": json.dumps({"cwd": b}) + "\n"})
        out = termrepos.rename(a, "product", detach=False)
        self.assertEqual(sorted(tree(self.proj / termproject.key(self.new))),
                         sorted([f"{SID}.jsonl", f"{SID}/subagents/s.jsonl"]))
        self.assertEqual(sorted(tree(src)), ["b.jsonl", "memory/MEMORY.md", "memory/topic.md", "theirs"])
        self.assertIn("another repo has the same key", "; ".join(out["kept"]))

    def test_rename_moves_claude_project_key_encoding(self):
        for path, want in (("/Users/x/agent-usage-coach", "-Users-x-agent-usage-coach"),
                           ("/Users/x/.ccbridge/scratch", "-Users-x--ccbridge-scratch"),
                           ("/tmp/a_b c", "-tmp-a-b-c"), ("/t/é", "-t--"), ("/t/\U0001F600", "-t---")):
            self.assertEqual(termproject.key(path), want)

    def test_rename_moves_claude_project_accented_parent_in_either_form(self):
        for form in ("NFC", "NFD"):
            with self.subTest(form=form):
                parent = self.work / unicodedata.normalize("NFC", f"dự án {form}")
                parent.mkdir()
                old, new = str(parent / "app"), str(parent / "product")
                os.mkdir(old)
                termrepos._write_registry([{"name": "app", "path": old}])
                self.data(unicodedata.normalize(form, old))
                termrepos.rename(old, "product", detach=False)
                self.assertEqual(len(tree(self.proj / termproject.key(unicodedata.normalize(form, new)))), 4)

    def test_rename_moves_claude_project_too_long_key_is_reported(self):
        parent = self.work / ("d" * 190)
        parent.mkdir()
        old = str(parent / "app")
        os.mkdir(old)
        termrepos._write_registry([{"name": "app", "path": old}])
        out = termrepos.rename(old, "product", detach=False)
        self.assertIn("longer than 200", "; ".join(out["kept"]))


class TestMerge(ProjectBase):
    def test_rename_claude_project_merge(self):
        src = self.data(self.old)
        self.put(self.old, **{"both.jsonl": "old", "memory__sub__deep.md": "deep"})
        dst = self.put(self.new, **{"both.jsonl": "new", "n.jsonl": "n", "memory__MEMORY.md": "new index"})
        before, had = tree(src), tree(dst)
        out = termrepos.rename(self.old, "product", detach=False)
        self.assertFalse(src.exists())
        aside, = self.asides(self.old)
        self.assertEqual(tree(aside), before)                              # nothing is deleted
        self.assertEqual(tree(dst), dict(before, **had))                   # all that was missing, nothing overwritten
        self.assertEqual(*[(d / "memory" / "topic.md").stat().st_mtime_ns for d in (aside, dst)])
        line = next(ln for ln in self.log().splitlines() if "claude project data: copied" in ln)
        self.assertIn("copied 4 item(s)", line)
        self.assertIn("not overwritten: memory/MEMORY.md, both.jsonl", line)
        self.assertIn(f"the old folder is now {aside}", line)
        self.assertIn("not overwritten", "; ".join(out["kept"]))

    def test_rename_claude_project_merge_one_failing_file_does_not_stop_the_others(self):
        src = self.data(self.old)
        dst = self.put(self.new, **{"n.jsonl": "n"})
        real = termproject.shutil.copy2

        def copy2(a, b, **kw):
            if str(a).endswith("MEMORY.md"):
                Path(b).write_text("ha")                                   # half written, then the disk is full
                raise OSError("disk full")
            return real(a, b, **kw)
        with mock.patch.object(termproject.shutil, "copy2", copy2):
            termrepos.rename(self.old, "product", detach=False)
        want = dict(tree(src), **{"n.jsonl": "n"})
        del want["memory/MEMORY.md"]                                       # no half file, no temp file left
        self.assertEqual(tree(dst), want)
        self.assertIn("FAILED: memory/MEMORY.md: OSError: disk full", self.log())
        self.assertEqual(len(tree(src)), 4)                                # incomplete: the old folder stays
        self.assertEqual(self.asides(self.old), [])
        self.assertEqual(termrepos.rename_status(self.new)["state"], "renamed")

    def test_rename_claude_project_merge_never_overwrites_a_file_made_meanwhile(self):
        self.data(self.old)
        dst = self.put(self.new, **{"memory__x.md": "x"})
        real = termproject.shutil.copy2

        def copy2(a, b, **kw):
            if str(a).endswith("topic.md"):
                (dst / "memory" / "topic.md").write_text("made meanwhile")
            return real(a, b, **kw)
        with mock.patch.object(termproject.shutil, "copy2", copy2):
            termrepos.rename(self.old, "product", detach=False)
        self.assertEqual((dst / "memory" / "topic.md").read_text(), "made meanwhile")
        self.assertEqual([f for f in tree(dst) if ".ccbridge-" in f], [])

    def test_rename_claude_project_merge_keeps_links(self):
        src = self.data(self.old)
        dst = self.put(self.new, **{"n.jsonl": "n"})
        (src / "memory" / "ln").symlink_to("topic.md")
        (src / "dangling").symlink_to("/nowhere")
        (dst / "dangling").symlink_to("/elsewhere")                        # taken, though it points nowhere
        termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(os.readlink(dst / "memory" / "ln"), "topic.md")
        self.assertEqual(os.readlink(dst / "dangling"), "/elsewhere")

    def test_rename_claude_project_merge_file_where_a_folder_is_needed(self):
        src = self.data(self.old)
        dst = self.put(self.new, memory="a file")
        before = tree(src)
        termrepos.rename(self.old, "product", detach=False)
        self.assertEqual((dst / "memory").read_text(), "a file")
        self.assertTrue((dst / f"{SID}.jsonl").is_file())
        self.assertEqual(tree(src), before)


class TestReviewFindings(ProjectBase):
    def test_rename_project_dead_task_path(self):
        """F01: a finished task keeps the repo's own older name, whose key is the same: no other repo."""
        a = self.repo("my_app")
        self.data(a)
        td = self.home / "tasks" / "t1201-000000-x"
        td.mkdir(parents=True)
        (td / "task.json").write_text(json.dumps({"id": td.name, "title": "x", "status": "done", "repo": a,
                                                  "workdir": a, "mode": "checkout", "jobs": [], "created_ts": 1}))
        termrepos.rename(a, "my-app", detach=False)
        self.assertIn(a, termrepos.known_paths())
        termrepos.rename(str(self.work / "my-app"), "product", detach=False)
        self.assertEqual(len(tree(self.proj / termproject.key(self.new))), 4)
        self.assertFalse((self.proj / termproject.key(a)).exists())

    def test_rename_project_dead_task_path_but_a_living_repo_still_shares(self):
        a, b = self.repo("my_app"), self.repo("my-app")
        src = self.data(a)
        termrepos.rename(a, "product", detach=False)
        self.assertTrue((src / "memory" / "MEMORY.md").exists())
        self.assertIn("another repo has the same key", self.log())
        self.assertTrue(os.path.isdir(b))

    def test_rename_project_interrupt(self):
        """F02: a real SIGINT while a file is copied."""
        src = self.data(self.old)
        dst = self.put(self.new, **{"n.jsonl": "n"})
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        before, panes = tree(src), []

        def copy2(a, b, **kw):
            Path(b).write_text("ha")
            signal.raise_signal(signal.SIGINT)
        with mock.patch.object(termproject.shutil, "copy2", copy2), \
                mock.patch.object(termrestart, "after_rename", lambda *a: panes.append(a) or []):
            try:
                out = termrepos.rename(self.old, "product", detach=False)
            except KeyboardInterrupt:                                      # else it would end the whole pytest run
                self.fail("the interrupt escaped the rename")
        self.assertEqual(termrepos.rename_status(self.new)["state"], "renamed")
        self.assertIsNone(termrepos.rename_status(self.old))
        self.assertIn("INTERRUPTED (KeyboardInterrupt)", "; ".join(out["kept"]))
        self.assertIn(f"ok {self.old} -> {self.new}", self.log())
        self.assertEqual(len(panes), 1)                                    # the stopped panes start again
        self.assertEqual((tree(src), tree(dst)), (before, {"n.jsonl": "n"}))   # no half file, no temp file

    def test_rename_project_interrupt_that_escapes_is_still_recorded_as_renamed(self):
        """A second Ctrl-C, inside `follow`'s own handler."""
        with mock.patch.object(termproject, "follow", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(termrepos.rename_status(self.new)["state"], "renamed")
        self.assertIsNone(termrepos.rename_status(self.old))

    def test_rename_project_rename_back(self):
        """F03: app -> product (merge) -> app finds the current conversation and memory, not the first copies."""
        (self.home / "term").mkdir(exist_ok=True)
        (self.home / "term" / "sessions.json").write_text(json.dumps({f"{self.old}#1": SID}))
        src = self.data(self.old)
        first = tree(src)
        dst = self.put(self.new, **{"older.jsonl": "an earlier use of the name"})
        termrepos.rename(self.old, "product", detach=False)
        with open(dst / f"{SID}.jsonl", "a") as f:
            f.write("turn 2\n")
        (dst / "memory" / "MEMORY.md").write_text("v2")
        termrepos.rename(self.new, "app", detach=False)
        self.assertIn("turn 2", (src / f"{SID}.jsonl").read_text())
        self.assertEqual((src / "memory" / "MEMORY.md").read_text(), "v2")
        self.assertEqual(termlaunch.session_for(self.old, 1), (SID, True))
        self.assertEqual([tree(d) for d in self.asides(self.old)], [first])

    def test_rename_project_rename_back_aside_name_taken(self):
        self.data(self.old)
        self.put(self.new, **{"n.jsonl": "n"})
        key = termproject.key(self.old)
        with mock.patch.object(termproject.time, "strftime", return_value="S"):
            (self.proj / f"{key}.renamed-S").mkdir()
            termrepos.rename(self.old, "product", detach=False)
        self.assertEqual([d.name for d in self.asides(self.old)], [f"{key}.renamed-S", f"{key}.renamed-S-2"])
        self.assertEqual(tree(self.proj / f"{key}.renamed-S"), {})

    def test_rename_project_rename_back_aside_fails(self):
        src = self.data(self.old)
        self.put(self.new, **{"n.jsonl": "n"})
        real = os.rename

        def boom(a, b):
            if ".renamed-" in str(b):
                raise PermissionError("no")
            real(a, b)
        with mock.patch.object(termproject.os, "rename", boom):
            termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(len(tree(src)), 4)
        self.assertIn("renaming it aside FAILED: PermissionError: no", self.log())
        self.assertEqual(termrepos.rename_status(self.new)["state"], "renamed")

    def test_rename_project_rename_back_shared_folder_is_never_set_aside(self):
        a, b = self.repo("my.app"), self.repo("my_app")
        src = self.data(a)
        self.put(self.new, **{"n.jsonl": "n"})
        termrepos.rename(a, "product", detach=False)
        self.assertEqual(len(tree(src)), 4)
        self.assertEqual(self.asides(b), [])
        self.assertTrue((self.proj / termproject.key(self.new) / f"{SID}.jsonl").exists())

    def test_rename_project_symlink(self):
        """F04: a linked folder under the new key is taken; the old folder stays, as its memory did not follow."""
        src, out = self.data(self.old), self.t / "shared-notes"
        dst = self.put(self.new, **{"n.jsonl": "n"})
        out.mkdir()
        (dst / "memory").symlink_to(out)
        before = tree(src)
        termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(os.listdir(out), [])
        self.assertTrue((dst / f"{SID}.jsonl").is_file())
        self.assertEqual(tree(src), before)
        self.assertIn("in its place: memory", self.log())

    def test_rename_project_symlink_is_the_new_key_folder_itself(self):
        src, out = self.data(self.old), self.t / "elsewhere"
        out.mkdir()
        (self.proj / termproject.key(self.new)).symlink_to(out)
        before = tree(src)
        termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(os.listdir(out), [])
        self.assertEqual(tree(src), before)
        self.assertIn("never written through", self.log())

    def test_rename_project_symlink_dangling_is_no_present_file(self):
        src = self.data(self.old)
        dst = self.put(self.new, **{"memory__x.md": "x"})
        (dst / "memory" / "topic.md").symlink_to(self.t / "nowhere")
        termrepos.rename(self.old, "product", detach=False)
        self.assertFalse((self.t / "nowhere").exists())
        self.assertTrue((src / "memory" / "topic.md").exists())
        self.assertIn("in its place: memory/topic.md", self.log())

    def test_rename_project_locked_file(self):
        """F05: Finder's "Locked" (uchg): the copy follows, locked as well, reported, and no temp copy stays."""
        src = self.data(self.old)
        dst = self.put(self.new, **{"n.jsonl": "n"})
        self.addCleanup(lambda: [os.chflags(p, 0) for p in self.proj.rglob("*") if not p.is_symlink()])
        os.chflags(src / "memory" / "topic.md", stat.UF_IMMUTABLE)
        before = tree(src)
        termrepos.rename(self.old, "product", detach=False)
        self.assertEqual(tree(dst), dict(before, **{"n.jsonl": "n"}))      # all of it, no .ccbridge-*
        self.assertTrue((dst / "memory" / "topic.md").stat().st_flags & stat.UF_IMMUTABLE)
        self.assertIn("locked, the copy too: memory/topic.md", self.log())
