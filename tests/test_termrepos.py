# -*- coding: utf-8 -*-
"""Contract C (`ccbridge.termrepos`): create `new-repository[-N]` (numbering, concurrency, git init + Ve's empty
commit), the registry (atomic, 0600), rename (refusals, folder move, pane state + sessions.json + Claude Code
conversation folder migrated, rollback, the detached helper when called from a pane). Hermetic: a short temporary
home under /tmp (CCBRIDGE_HOME, CLAUDE_CONFIG_DIR, HOME); never the real ~/.ccbridge, ~/.claude or ~."""
import json
import os
import stat
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import (config, jobs, ptyhost, tasks, termdelete, termlaunch, termproject, termrename, termrepos,  # noqa: E402
                      termalias, termsess, webparts, webread, webruns, webterm)
import tmp_owner  # noqa: E402
from term_helpers import key_of, sh, wait_until  # noqa: E402


def plain(rows):
    """extra_repos() rows without the created_ts / rename status fields."""
    return [{k: v for k, v in r.items() if k in ("name", "path")} for r in rows]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmp_owner.folder("trp", dir="/tmp")          # a killed run's goes with a later run's sweep
        self.addCleanup(tmp_owner.remove, self.tmp)             # cleanups: a skip in a subclass's setUp runs no tearDown
        t = Path(os.path.realpath(self.tmp))
        self.t = t
        self.home, self.claude_dir, self.work = t / "h", t / "cl", t / "w"
        for d in (self.home, self.claude_dir, self.work):
            d.mkdir()
        self.envp = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "HOME": str(t),
                                                 "CLAUDE_CONFIG_DIR": str(self.claude_dir)})
        self.envp.start()
        self.addCleanup(self.envp.stop)
        os.environ.pop("CCBRIDGE_TERM_PANE", None)

    def git(self, path, *args):
        return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout


class TestTermreposCreate(Base):
    def test_termrepos_create_numbering_and_git(self):
        a = termrepos.create(str(self.work))
        self.assertEqual(a, {"name": "new-repository", "path": str(self.work / "new-repository")})
        (self.work / "new-repository-2").mkdir()            # taken by something else: skipped
        b = termrepos.create(str(self.work))
        self.assertEqual(b["name"], "new-repository-3")
        log = self.git(a["path"], "log", "--format=%an <%ae>|%cn <%ce>|%s")
        self.assertEqual(log.strip(), "Ve (VAHPEM) <ve0912084386@gmail.com>|Ve (VAHPEM) <ve0912084386@gmail.com>|"
                         "Initial commit")
        self.assertEqual(self.git(a["path"], "status", "--porcelain"), "")
        self.assertEqual(plain(termrepos.extra_repos()), [b, a])                 # newest first

    def test_termrepos_create_default_parent_is_home(self):
        r = termrepos.create()
        self.assertEqual(r["path"], str(self.t / "new-repository"))

    def test_termrepos_create_concurrent(self):
        out, errs = [], []

        def go():
            try:
                out.append(termrepos.create(str(self.work)))
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        ths = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(errs, [])
        self.assertEqual(len({r["path"] for r in out}), 6)
        self.assertEqual(sorted(r["name"] for r in termrepos.extra_repos()),
                         sorted(["new-repository"] + [f"new-repository-{i}" for i in range(2, 7)]))

    def test_termrepos_create_concurrent_processes(self):
        code = "from ccbridge import termrepos; import sys; print(termrepos.create(sys.argv[1])['name'])"
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        ps = [subprocess.Popen([sys.executable, "-c", code, str(self.work)], env=env, stdout=subprocess.PIPE,
                               text=True) for _ in range(4)]
        names = sorted(p.communicate()[0].strip() for p in ps)
        self.assertEqual(names, sorted(["new-repository", "new-repository-2", "new-repository-3",
                                        "new-repository-4"]))
        self.assertEqual(len(termrepos.extra_repos()), 4)

    def test_termrepos_create_bad_parent_and_git_failure_rolls_back(self):
        with self.assertRaises(ValueError):
            termrepos.create(str(self.work / "missing"))
        with mock.patch.object(termrepos, "_git", side_effect=ValueError("git init failed")):
            with self.assertRaises(ValueError):
                termrepos.create(str(self.work))
        self.assertFalse((self.work / "new-repository").exists())
        self.assertEqual(termrepos.extra_repos(), [])

    def test_termrepos_registry_atomic_and_modes(self):
        termrepos.create(str(self.work))
        reg = self.home / "term" / "repos.json"
        self.assertEqual(stat.S_IMODE(reg.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.home / "term").stat().st_mode), 0o700)
        self.assertEqual([p.name for p in reg.parent.iterdir() if ".tmp" in p.name], [])
        with mock.patch("os.replace", side_effect=OSError("disk full")):   # a failed write keeps the old file
            with self.assertRaises(OSError):
                termrepos.create(str(self.work))
        self.assertEqual(len(json.loads(reg.read_text())["repos"]), 1)
        self.assertFalse((self.work / "new-repository-2").exists())

    def test_termrepos_extra_repos_skips_missing_and_bad_rows(self):
        a = termrepos.create(str(self.work))
        termrepos.create(str(self.work))
        subprocess.run(["rm", "-rf", str(self.work / "new-repository-2")])
        self.assertEqual(plain(termrepos.extra_repos()), [a])
        (self.home / "term" / "repos.json").write_text("not json")
        self.assertEqual(termrepos.extra_repos(), [])


class TestReposCache(Base):
    """GET /api/term/repos (`webterm.repos`) is made from kept parts: the same JSON, and a changed input at once."""
    def setUp(self):
        super().setUp()
        self.runs = self.t / "runs"
        self.runs.mkdir()
        self.n = 0

    def repo(self, name):
        (self.work / name).mkdir()
        return str(self.work / name)

    def task(self, tid, repo, **kw):
        self.n += 1
        d = self.home / "tasks" / tid
        d.mkdir(parents=True, exist_ok=True)
        new = d / "task.json.tmp"                 # a new file each time, as `jobs.write_json` does: written in place,
        new.write_text(json.dumps(dict(           # the same size within one tick of Linux's file clock is no change
            {"id": tid, "title": tid, "status": "done", "jobs": [], "repo": repo,
             "created_ts": 1_700_000_000 + self.n}, **kw)))
        os.replace(new, d / "task.json")

    def repos(self):
        """The list, checked against one made with nothing kept."""
        got = webterm.repos(str(self.runs))
        with mock.patch.object(webread, "_cache", {}), mock.patch.object(webparts, "_boards", {}), \
                mock.patch.object(termrepos, "_docs", {}):
            self.assertEqual(json.dumps(webterm.repos(str(self.runs))), json.dumps(got))
        return got

    def paths(self):
        return [r["path"] for r in self.repos()]

    def test_repos_cache_unchanged_reads_no_task_file_and_builds_no_runs_json(self):
        a = self.repo("a")
        for i in range(100):
            self.task(f"t-{i}", a)
        reg = termrepos.create(str(self.work))["path"]
        first = self.repos()
        self.assertEqual([r["path"] for r in first], [a, reg])
        real, opened = open, []
        with mock.patch("builtins.open", lambda f, *x, **k: opened.append(str(f)) or real(f, *x, **k)), \
                mock.patch.object(webruns, "_runs_doc", side_effect=AssertionError("a whole runs.json")):
            self.assertEqual(webterm.repos(str(self.runs)), first)
        self.assertEqual([f for f in opened if f.endswith(("task.json", "repos.json", "rename_status.json"))], [])

    def test_repos_cache_changed_input_shows_at_the_next_request(self):
        a, b, c = self.repo("a"), self.repo("b"), self.repo("c")
        self.task("t-1", a)
        self.assertEqual(self.paths(), [a])
        self.task("t-2", b)                                               # a new task
        self.assertEqual(self.paths(), [b, a])
        self.task("t-1", c)                                               # rewritten, the same size
        self.assertEqual(self.paths(), [c, b])
        reg = termrepos.create(str(self.work))["path"]                    # the registry
        self.assertEqual(self.paths(), [c, b, reg])
        (self.home / "tasks" / "t-2" / "task.json").unlink()              # a task gone
        self.assertEqual(self.paths(), [c, reg])
        os.rmdir(c)                                                       # a repo folder gone, and back
        self.assertEqual(self.paths(), [reg])
        os.mkdir(c)
        self.assertEqual(self.paths(), [c, reg])
        termrepos.set_status(c, state="failed", reason="no")              # a rename's status
        self.assertEqual(self.repos()[0]["rename"]["reason"], "no")
        self.task("t-1", c, created_ts=time.time())                       # a run of the folder that is there now
        self.assertEqual(self.paths(), [c, reg])
        new = str(self.work / "new")
        os.rename(c, new)
        self.assertIsNone(termalias.record(c, new, ts=time.time() + 10))  # a renamed repo
        self.assertEqual(self.paths(), [new, reg])

    def test_repos_cache_registry_rows_are_the_callers(self):
        termrepos.create(str(self.work))
        rows = termrepos._read_registry()
        rows[0]["name"] = "spoiled"
        rows.clear()
        self.assertEqual([r["name"] for r in termrepos._read_registry()], ["new-repository"])


class TestTermreposRename(Base):
    def setUp(self):
        super().setUp()
        self.r = termrepos.create(str(self.work))
        self.old = self.r["path"]

    def test_termrepos_rename_moves_folder_and_registry(self):
        out = termrepos.rename(self.old, "my-product", detach=False)
        new = str(self.work / "my-product")
        self.assertEqual(out, {"name": "my-product", "path": new, "old_path": self.old})
        self.assertFalse(os.path.exists(self.old))
        self.assertEqual(self.git(new, "log", "--format=%s").strip(), "Initial commit")
        self.assertEqual(plain(termrepos.extra_repos()), [{"name": "my-product", "path": new}])
        self.assertIn(f"ok {self.old} -> {new}", (self.home / "term" / "rename.log").read_text())

    def test_termrepos_rename_by_registered_name(self):
        out = termrepos.rename("new-repository", "by-name", detach=False)
        self.assertEqual(out["old_path"], self.old)

    def test_termrepos_rename_refusals(self):
        bad = ["", "My-Product", "my_product", "a--b", "-a", "a-", "../x", "a/b", ".", "..", "x" * 65, "a b", None]
        for name in bad:
            with self.subTest(name=name), self.assertRaises(ValueError):
                termrepos.rename(self.old, name, detach=False)
        (self.work / "taken").mkdir()
        with self.assertRaisesRegex(ValueError, "destination exists"):
            termrepos.rename(self.old, "taken", detach=False)
        stranger = self.work / "stranger"
        stranger.mkdir()
        with self.assertRaisesRegex(ValueError, "not a registered or known repo"):
            termrepos.rename(str(stranger), "other", detach=False)
        with self.assertRaisesRegex(ValueError, "not a directory"):
            termrepos.rename(str(self.work / "nope"), "other", detach=False)
        with self.assertRaisesRegex(ValueError, "already named"):
            termrepos.rename(self.old, "new-repository", detach=False)
        self.assertTrue(os.path.isdir(self.old))

    def test_termrepos_rename_refuses_open_task_and_live_job(self):
        t = tasks.new_task("x", repo=self.old, workdir=self.old)
        with self.assertRaisesRegex(ValueError, "open ccbridge task"):
            termrepos.rename(self.old, "p", detach=False)
        self.assertTrue(t.id)
        job = mock.Mock(id="j1", meta={"cwd": os.path.join(self.old, "sub")})
        with mock.patch.object(tasks, "all_tasks", return_value=[]), \
                mock.patch.object(jobs, "active_jobs", return_value=[job]):
            with self.assertRaisesRegex(ValueError, "live job"):
                termrepos.rename(self.old, "p", detach=False)
        self.assertTrue(os.path.isdir(self.old))

    def test_termrepos_rename_refuses_ccbridge_checkout(self):
        fake_root = Path(self.old) / "sub"
        fake_root.mkdir()
        with mock.patch.object(config, "repo_root", return_value=fake_root):
            with self.assertRaisesRegex(ValueError, "ccbridge's own code"):
                termrepos.rename(self.old, "p", detach=False)
        self.assertTrue(os.path.isdir(self.old))

    def test_termrepos_rename_refuses_other_worktree(self):
        self.git(self.old, "worktree", "add", "-q", "-b", "wt", str(self.work / "wt"))
        with self.assertRaisesRegex(ValueError, "worktree"):
            termrepos.rename(self.old, "p", detach=False)

    def test_termrepos_pane_dir_path_matches_termsess(self):
        for key in termrepos.pane_keys(self.old):
            for pane in range(4):
                self.assertEqual(termrepos.pane_dir_path(key, pane), termsess.pane_dir(key, pane))

    def test_termrepos_rename_migrates_sessions_panes_and_conversation(self):
        sid, _ = termlaunch.session_for(self.old, 1)
        other, _ = termlaunch.session_for(str(self.work), 2)      # another repo's entry stays
        proj = self.claude_dir / "projects"
        conv = proj / termproject.key(self.old)
        conv.mkdir(parents=True)
        (conv / f"{sid}.jsonl").write_text("{}\n")
        self.assertTrue(termlaunch.conversation_exists(sid))
        for key in termrepos.pane_keys(self.old):                  # stopped panes under both key forms
            d = termsess.pane_dir(key, 0)
            (d / "state.json").write_text(json.dumps({"state": "stopped", "repo": self.old}))
            (d / "replay.bin").write_bytes(b"hello")
        ov = self.home / "term" / "overrides"
        ov.mkdir(parents=True)
        (ov / "new-repository.md").write_text("override")
        termrepos.rename(self.old, "my-product", detach=False)
        new = str(self.work / "my-product")
        sessions = json.loads((self.home / "term" / "sessions.json").read_text())
        self.assertEqual(sessions[f"{new}#1"], sid)
        self.assertNotIn(f"{self.old}#1", sessions)
        self.assertEqual(sessions[f"{self.work}#2"], other)
        self.assertEqual(termlaunch.session_for(new, 1), (sid, True))   # the pane resumes the same conversation
        self.assertTrue((proj / termproject.key(new) / f"{sid}.jsonl").is_file())
        self.assertFalse(conv.exists())
        for key in termrepos.pane_keys(new):
            d = termrepos.pane_dir_path(key, 0)
            self.assertEqual((d / "replay.bin").read_bytes(), b"hello")
            self.assertEqual(json.loads((d / "state.json").read_text())["repo"], new)
        self.assertEqual(termrepos.pane_keys(self.old)[0], termrepos.pane_keys(new)[0])     # the repo's id stays
        self.assertFalse(termrepos.pane_dir_path(self.old, 0).exists())
        self.assertEqual((ov / "my-product.md").read_text(), "override")

    def test_termrepos_rename_merges_into_existing_conversation_folder(self):
        proj = self.claude_dir / "projects"
        (proj / termproject.key(self.old)).mkdir(parents=True)
        (proj / termproject.key(self.old) / "a.jsonl").write_text("a")
        dst = proj / termproject.key(str(self.work / "p"))
        dst.mkdir()
        (dst / "b.jsonl").write_text("b")
        with mock.patch.object(termdelete, "finder_trash", side_effect=termdelete.FinderRefused("test: no Finder")):
            termrepos.rename(self.old, "p", detach=False)      # the old folder goes to the temporary HOME's ~/.Trash
        self.assertEqual(sorted(x.name for x in dst.iterdir()), ["a.jsonl", "b.jsonl"])

    def test_termrepos_rename_moves_conversation_of_registered_symlink_path(self):
        link = self.t / "lnk"
        link.symlink_to(self.work)
        alias = str(link / "new-repository")
        (self.home / "term" / "repos.json").write_text(json.dumps({"repos": [{"name": "new-repository",
                                                                              "path": alias}]}))
        conv = self.claude_dir / "projects" / termproject.key(alias)   # the pane ran in the symlink path
        conv.mkdir(parents=True)
        (conv / "c.jsonl").write_text("c")
        termrepos.rename(alias, "p", detach=False)
        self.assertTrue((self.claude_dir / "projects" / termproject.key(str(self.work / "p")) / "c.jsonl")
                        .is_file())

    def test_termrepos_rename_rolls_back_on_failure(self):
        sid, _ = termlaunch.session_for(self.old, 1)
        with mock.patch.object(termrename, "_migrate_pane_dirs", side_effect=OSError("boom")):
            with self.assertRaisesRegex(ValueError, "rolled back"):
                termrepos.rename(self.old, "p", detach=False)
        self.assertTrue(os.path.isdir(self.old))
        self.assertFalse((self.work / "p").exists())
        self.assertEqual(plain(termrepos.extra_repos()), [self.r])
        self.assertEqual(json.loads((self.home / "term" / "sessions.json").read_text()), {f"{self.old}#1": sid})
        self.assertIn("FAILED", (self.home / "term" / "rename.log").read_text())

    @staticmethod
    def _screen(key, pane):
        """What a fresh client of the running pane sees (its replay ring)."""
        s, rd, out = termsess.attach(key, pane), ptyhost.MsgReader(), b""
        if s is None:
            return out
        s.settimeout(0.3)
        try:
            while True:
                data = s.recv(65536)
                if not data:
                    break
                out += b"".join(p for k, p in rd.feed(data) if k == b"o")
        except OSError:
            pass
        s.close()
        return out

    def test_termrepos_rename_restarts_panes_in_new_path(self):
        """P4 (live case 2 Dec): the panes a rename stopped start again in the new path, their conversation resumed
        and their earlier output shown first; a pane that was not running stays stopped."""
        key, new = key_of(self.old), str(self.work / "p")
        nkey = key                                         # the repo's id stays
        sid, _ = termlaunch.session_for(self.old, 1)
        calls = []

        def cmd(repo_path, pane, *, fresh=False, **choice):
            calls.append((repo_path, pane, fresh))
            n = len(calls)
            return {"argv": ["/bin/sh", "-c", f"printf 'OUT-{n}\\n'; exec /bin/cat"], "cwd": repo_path,
                    "env": {"PATH": "/usr/bin:/bin", "TERM": "xterm"}}
        with mock.patch.object(termsess, "pane_command", cmd):
            for pane in (0, 1):
                self.assertEqual(termsess.start(key, self.old, pane), "running")
            self.assertTrue(wait_until(lambda: b"OUT-2" in self._screen(key, 1)))
            try:
                out = termrepos.rename(self.old, "p", detach=False)
                self.assertEqual(key_of(new), key)
                self.assertEqual(sorted((p, r) for _, p, r in out["restarted"]), [(0, "running"), (1, "running")])
                for pane in (0, 1):
                    self.assertEqual(termsess.status(nkey, pane)["state"], "running")
                self.assertEqual(termsess.status(nkey, 2)["state"], "stopped")
                self.assertEqual(calls[2:], [(new, 0, False), (new, 1, False)])    # not fresh: resumed
                self.assertEqual(termlaunch.session_for(new, 1)[0], sid, "the same conversation, in the new path")
                self.assertTrue(wait_until(lambda: b"OUT-4" in self._screen(nkey, 1)))
            finally:
                for k in (key, nkey):
                    for pane in (0, 1):
                        termsess.stop(k, pane)
        old_out = termsess.replay(nkey, 1)
        self.assertIn(b"OUT-2", old_out, "the earlier output is shown again")
        self.assertIn(b"repo renamed", old_out)
        self.assertLess(old_out.index(b"OUT-2"), old_out.index(b"repo renamed"))
        self.assertLess(old_out.index(b"repo renamed"), old_out.index(b"OUT-4"))

    def test_termrepos_from_pane_detection(self):
        self.assertTrue(termrepos.from_pane(self.old, {"CCBRIDGE_TERM_PANE": "1"}, "/"))
        self.assertTrue(termrepos.from_pane(self.old, {}, os.path.join(self.old, "x")))
        self.assertFalse(termrepos.from_pane(self.old, {}, str(self.work)))
        self.assertFalse(termrepos.from_pane(self.old, {}, self.old + "-2"))

    def test_termrepos_helper_env_drops_pane_tag(self):
        from ccbridge import proctree, ptyhost
        with mock.patch.dict(os.environ, {proctree.TAG_VAR: "ab", ptyhost.HOST_TAG_VAR: "ab",
                                          "CCBRIDGE_TERM_PANE": "1", termlaunch.TOKEN_VAR: "t"}):
            env = termrepos.helper_env()
        for var in (proctree.TAG_VAR, ptyhost.HOST_TAG_VAR, "CCBRIDGE_TERM_PANE", termlaunch.TOKEN_VAR):
            self.assertNotIn(var, env)

    def test_termrepos_rename_detached_from_pane(self):
        sid, _ = termlaunch.session_for(self.old, 1)
        new = str(self.work / "p")
        with mock.patch.dict(os.environ, {"CCBRIDGE_TERM_PANE": "1", "CCBRIDGE_RENAME_GRACE": "0",
                                          "CCBRIDGE_RENAME_WAIT": "1"}):
            out = termrepos.rename(self.old, "p")
            self.assertEqual(out, {"name": "p", "path": new, "old_path": self.old, "detached": True})
            self.assertTrue(os.path.isdir(self.old))               # nothing moved before the command returned
        log = self.home / "term" / "rename.log"
        self.assertTrue(wait_until(lambda: f"ok {self.old} -> {new}" in log.read_text(), timeout=45),
                        log.read_text())
        self.assertTrue(os.path.isdir(new))
        self.assertEqual(json.loads((self.home / "term" / "sessions.json").read_text()), {f"{new}#1": sid})

    def test_termrepos_helper_waits_for_caller(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.6)"])
        reaper = threading.Thread(target=p.wait)              # reaped at once: no zombie keeps the pid alive
        reaper.start()
        t0 = time.time()
        rc = termrepos.helper_main(p.pid, self.old, "p", wait=10, grace=0)
        reaper.join()
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(time.time() - t0, 0.4)
        self.assertTrue((self.work / "p").is_dir())

    def test_termrepos_helper_logs_refusal(self):
        (self.work / "p").mkdir()
        self.assertEqual(termrepos.helper_main(0, self.old, "p", wait=0, grace=0), 1)
        self.assertIn("destination exists", (self.home / "term" / "rename.log").read_text())


if __name__ == "__main__":
    unittest.main()
