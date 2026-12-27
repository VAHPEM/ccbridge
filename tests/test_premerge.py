# -*- coding: utf-8 -*-
"""`tests/premerge.py` (the check before the merge queue), run as a program in small temp repos with a scratch
CCBRIDGE_HOME and a TMPDIR of its own; the one list of guards; `merge enqueue` that refuses a sure conflict
(`enqueue_conflict`, on the fakes of test_merge_queue)."""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402
import tmp_owner  # noqa: E402

from ccbridge import mergeq, mergeq_guards, mergeq_patch, mergetry, tasks, worktree  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402

PREMERGE = str(Path(__file__).resolve().parent / "premerge.py")
RULES = "\n<!-- beacon:worker-rules:begin -->\nrules\n<!-- beacon:worker-rules:end -->\n"
GUARD = '''import os, time
def test_no_bad():
    assert not os.path.exists("bad.txt")
def test_no_wiring():
    assert not os.path.exists(".mcp.json") and "beacon" not in open("CLAUDE.md").read()
def test_slow():
    if os.path.exists("slow.txt"):
        open(os.environ["PREMERGE_TEST_MARK"], "w").write("x")
        time.sleep(60)
'''
FLAKY = ('def test_flaky():\n    m = os.environ["PREMERGE_TEST_MARK"]\n    seen = os.path.exists(m)\n'
         '    open(m, "w").close()\n    assert seen\n')      # red on its first run only


def git(*args, cwd):
    return mq.git(*args, cwd=cwd)


def files_of(root):
    """Every file under `root` with its content's hash, git's index and objects included."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


class Premerge(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccb-pm-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo, self.home, self.scratch = (self.tmp / n for n in ("proj", "home", "scratch"))
        for d in (self.repo, self.home, self.scratch):
            d.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CCBRIDGE_MAST", "CCBRIDGE_TOK"))}
        self.env.update(CCBRIDGE_HOME=str(self.home), TMPDIR=str(self.scratch), CCBRIDGE_SUITE_JOBS="2",
                        PREMERGE_TEST_MARK=str(self.tmp / "mark"))
        self.shortlist("tests/test_guard.py", "tests/test_absent.py")
        git("init", "-q", "-b", "main", cwd=self.repo)
        self.write({"README.md": "one\n", "CLAUDE.md": "# rules\n", "tests/test_guard.py": GUARD}, commit=True)
        git("checkout", "-q", "-b", "work", cwd=self.repo)

    def shortlist(self, *entries):
        (self.home / "config.json").write_text(json.dumps({"merge_shortlist": list(entries)}))

    def write(self, files, commit=False):
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        if commit:
            git("add", "-A", cwd=self.repo)
            git("commit", "-q", "-m", "more", cwd=self.repo)

    def on_main(self, files):
        """A commit on main, made in another worktree: the caller's tree stays as it is."""
        wt = self.tmp / "other"
        git("worktree", "add", "-q", str(wt), "main", cwd=self.repo)
        for rel, text in files.items():
            (wt / rel).write_text(text)
        git("add", "-A", cwd=wt)
        git("commit", "-q", "-m", "main moved", cwd=wt)

    def run_it(self, *args, cwd=None):
        p = subprocess.run([sys.executable, PREMERGE, *args], cwd=str(cwd or self.repo), env=self.env, timeout=120,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(os.listdir(self.scratch), [], "the temporary folder is left")
        return p.returncode, p.stdout

    def test_premerge_green_says_how_many_seconds_and_mains_commit(self):
        self.write({"a.txt": "a\n"}, commit=True)
        self.on_main({"b.txt": "b\n"})
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"green: merges, 3 guard tests passed in \d+ s")
        self.assertIn("main " + git("rev-parse", "main", cwd=self.repo)[:10], out)

    def test_premerge_conflict_names_the_files_and_the_next_step(self):
        self.write({"README.md": "mine\n"})                       # uncommitted
        self.on_main({"README.md": "theirs\n"})
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("README.md", out)
        self.assertIn("git merge --no-commit --no-ff main", out)

    def test_premerge_red_guard_only_on_the_merge_result(self):
        self.write({"a.txt": "a\n"})
        self.on_main({"bad.txt": "x\n"})                          # the worker's own tree is green
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("tests/test_guard.py::test_no_bad", out)
        self.assertNotIn("test_no_wiring", out)

    def test_premerge_flake_passes_alone(self):
        self.write({"tests/test_guard.py": GUARD + FLAKY})
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        self.assertIn("4 guard tests passed", out)
        self.assertIn("1 red under load passed alone: tests/test_guard.py::test_flaky", out)

    def test_premerge_flake_red_twice_stays_red(self):
        self.write({"tests/test_guard.py": GUARD + FLAKY, "bad.txt": "x\n"})
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("tests/test_guard.py::test_no_bad", out)
        self.assertNotIn("test_flaky", out)

    def test_premerge_sees_a_new_and_a_changed_uncommitted_file(self):
        self.write({"bad.txt": "x\n"})
        self.assertEqual(self.run_it()[0], 1)
        os.unlink(self.repo / "bad.txt")
        self.assertEqual(self.run_it()[0], 0)
        self.write({"tests/test_guard.py": GUARD + "def test_more():\n    assert 0\n"})
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("test_more", out)

    def test_premerge_leaves_the_wiring_out(self):
        self.write({".mcp.json": '{"mcpServers": {"beacon": {}}}', ".claude/beacon": "x\n", "CLAUDE.md": "# rules\n" + RULES})
        code, out = self.run_it()
        self.assertEqual(code, 0, out)

    def test_premerge_leaves_staged_wiring_out(self):
        self.write({".mcp.json": '{"mcpServers": {"beacon": {}}}', ".claude/beacon": "x\n", "CLAUDE.md": "# rules\n" + RULES})
        git("add", "-A", cwd=self.repo)
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        self.write({"bad.txt": "x\n"})                            # what is not wiring still counts when it is staged
        git("add", "-A", cwd=self.repo)
        self.assertEqual(self.run_it()[0], 1)

    def test_premerge_staged_wiring_in_a_merge_keeps_mains_own_file(self):
        self.on_main({".mcp.json": "{}\n", "tests/test_guard.py":
                      "def test_mains():\n    assert open('.mcp.json').read().strip() == '{}'\n"})
        self.write({"a.txt": "a\n"}, commit=True)
        git("merge", "-q", "--no-commit", "--no-ff", "main", cwd=self.repo)
        self.write({".mcp.json": '{"mcpServers": {"beacon": {}}}', ".claude/beacon": "x\n"})
        git("add", "-A", cwd=self.repo)
        code, out = self.run_it()
        self.assertEqual(code, 0, out)

    def test_premerge_conflict_markers_staged_as_if_resolved(self):
        old, new = "<" * 7 + " sample\n", "<" * 7 + " HEAD\nmine\n" + "=" * 7 + "\ntheirs\n" + ">" * 7 + " main\n"
        self.on_main({"sample.txt": old, "README.md": "theirs\n"})
        self.write({"a.txt": "a\n"})
        code, out = self.run_it()                                 # main's own line does not count
        self.assertEqual(code, 0, out)
        self.write({"README.md": "mine\n"}, commit=True)
        with self.assertRaises(subprocess.CalledProcessError):
            git("merge", "-q", "--no-commit", "--no-ff", "main", cwd=self.repo)
        self.write({"sample.txt": "more\n" + old, "README.md": new})
        git("add", "-A", cwd=self.repo)
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("conflict markers are left in README.md:", out)
        self.write({"README.md": "both\n", "new file.txt": new})  # a new file of the task
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("conflict markers are left in new file.txt:", out)

    def test_premerge_takes_the_list_of_the_merge_result(self):
        lst = "GUARDS = ['tests/test_guard.py'%s]\n"
        (self.home / "config.json").unlink()
        self.write({"ccbridge/__init__.py": "", "ccbridge/mergeq_guards.py": lst % ""}, commit=True)
        git("branch", "-f", "main", "work", cwd=self.repo)
        self.on_main({"ccbridge/mergeq_guards.py": lst % ", 'tests/test_table.py'",
                      "tests/test_table.py": "import os\ndef test_table():\n    assert not os.path.exists('unlisted.txt')\n"})
        self.write({"unlisted.txt": "x\n"})
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("tests/test_table.py::test_table", out)
        self.shortlist("tests/test_guard.py")                     # a list set in the config file wins
        self.assertEqual(self.run_it()[0], 0)
        (self.home / "config.json").unlink()
        self.write({"ccbridge/__init__.py": "raise ValueError('broken')\n"})
        code, out = self.run_it()
        self.assertEqual(code, 2, out)
        self.assertIn("broken", out)

    def test_premerge_understands_a_staged_merge_of_main(self):
        self.write({"README.md": "mine\n"}, commit=True)
        self.on_main({"README.md": "theirs\n"})
        with self.assertRaises(subprocess.CalledProcessError):
            git("merge", "-q", "--no-commit", "--no-ff", "main", cwd=self.repo)
        code, out = self.run_it()                                 # the markers are still in the file
        self.assertEqual(code, 1, out)
        self.assertIn("conflict markers", out)
        self.write({"README.md": "both\n"})
        git("add", "-A", cwd=self.repo)
        code, out = self.run_it()
        self.assertEqual(code, 0, out)

    def test_premerge_changes_nothing_in_the_callers_repository(self):
        self.write({"a.txt": "a\n"}, commit=True)
        self.write({"a.txt": "changed\n", "new.txt": "n\n", "staged.txt": "s\n"})
        git("add", "staged.txt", cwd=self.repo)
        for extra, want in (({}, 0), ({"bad.txt": "x\n"}, 1)):
            self.write(extra)
            before = files_of(self.repo)                          # .git with index, HEAD, refs and objects is in it
            code, out = self.run_it()
            self.assertEqual(code, want, out)
            self.assertEqual(files_of(self.repo), before)

    def test_premerge_commit_onto_for_replays(self):
        self.write({"bad.txt": "x\n"}, commit=True)
        bad = git("rev-parse", "HEAD", cwd=self.repo).strip()
        git("rm", "-q", "bad.txt", cwd=self.repo)
        git("commit", "-q", "-m", "good", cwd=self.repo)
        self.assertEqual(self.run_it("--commit", bad, "--onto", "main")[0], 1)
        self.assertEqual(self.run_it("--commit", "work", "--onto", "main")[0], 0)

    def test_premerge_interrupt_leaves_no_folder_and_no_process(self):
        self.write({"slow.txt": "x\n"})
        p = subprocess.Popen([sys.executable, PREMERGE], cwd=str(self.repo), env=self.env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True)
        try:
            until = time.time() + 60
            while not (self.tmp / "mark").exists() and time.time() < until and p.poll() is None:
                time.sleep(0.05)
            self.assertTrue((self.tmp / "mark").exists(), "the slow guard did not start")
            os.kill(p.pid, signal.SIGINT)
            out = p.communicate(timeout=60)[0]
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.communicate()
        self.assertEqual(p.returncode, 130, out)
        self.assertNotIn("green", out)
        self.assertEqual(os.listdir(self.scratch), [])
        ps = subprocess.run(["ps", "-A", "-o", "args="], capture_output=True, text=True).stdout
        self.assertNotIn(str(self.scratch), ps)

    def test_premerge_exit_2_without_a_base_branch(self):
        code, out = self.run_it("--onto", "nowhere")
        self.assertEqual(code, 2, out)
        self.assertIn("nowhere", out)
        self.assertEqual(self.run_it(cwd=self.home)[0], 2)        # no git checkout at all

    def test_premerge_exit_2_when_git_is_too_old(self):
        real, fake = shutil.which("git"), self.tmp / "bin"
        fake.mkdir()
        (fake / "git").write_text(f'#!/bin/sh\n[ "$1" = merge-tree ] && {{ echo "usage: git merge-tree" >&2; exit 129; }}\n'
                                  f'exec "{real}" "$@"\n')
        (fake / "git").chmod(0o755)
        self.env["PATH"] = f"{fake}{os.pathsep}{self.env['PATH']}"
        code, out = self.run_it()
        self.assertEqual(code, 2, out)
        self.assertIn("2.38", out)

    def test_premerge_exit_2_when_no_guard_ran(self):
        for entries, text in (((), None), (("tests/test_absent.py",), None), (("tests/test_guard.py",), "x = 1\n"),
                              (("tests/test_guard.py",), "import pytest\ndef test_a():\n    pytest.skip('no')\n")):
            with self.subTest(entries=entries, text=text):
                self.shortlist(*entries)
                if text:
                    self.write({"tests/test_guard.py": text})
                code, out = self.run_it()
                self.assertEqual(code, 2, out)
                self.assertNotIn("green", out)

    def test_premerge_a_single_test_id_in_the_list(self):
        self.shortlist("tests/test_guard.py::test_no_wiring", "tests/test_guard.py::test_gone")
        self.write({"bad.txt": "x\n"})                            # test_no_bad would be red, and is not listed
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        self.assertIn("1 guard tests passed", out)

    def plugin(self):
        d = self.tmp / "ccbridge-tokaudit"
        for rel, text in {"ccbridge_tokaudit/__init__.py": "", "tests/test_doc.py": "import os\ndef test_doc():\n"
                          "    assert not os.path.exists(os.path.join(os.environ['CCBRIDGE_SRC'], 'long.md'))\n"}.items():
            (d / rel).parent.mkdir(parents=True)
            (d / rel).write_text(text)
        return d

    def test_premerge_a_plugins_test_in_the_list(self):
        self.shortlist("tests/test_guard.py", "ccbridge-tokaudit/tests/test_doc.py::test_doc")
        self.write({"tests/run_suite.sh": "#!/bin/sh\n"}, commit=True)
        self.env["CCBRIDGE_TOKAUDIT_SRC"] = str(self.tmp / "none")
        code, out = self.run_it()                                 # no such checkout: skipped
        self.assertEqual(code, 0, out)
        self.assertIn("3 guard tests", out)
        d = self.plugin()
        self.env["CCBRIDGE_TOKAUDIT_SRC"] = str(d)
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        self.assertIn("4 guard tests", out)
        self.write({"long.md": "x\n"})
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn(f"{d}/tests/test_doc.py::test_doc", out)

    def test_premerge_and_the_queue_read_one_list(self):
        self.write({"tests/run_suite.sh": "#!/bin/sh\n"})
        d = self.plugin()
        cfg = {"merge_shortlist": ["tests/test_guard.py::test_slow", "tests/test_guard.py::test_gone", "tests/no.py",
                                   "ccbridge-tokaudit/tests/test_doc.py", "ccbridge-mast/tests/test_doc.py"]}
        cmd = f"env CCBRIDGE_TOKAUDIT_SRC={d} CCBRIDGE_MAST_SRC={self.tmp}/none tests/run_suite.sh --"
        self.assertEqual(mergeq_patch.shortlist(cfg, self.repo, cmd), ["tests/test_guard.py::test_slow", f"{d}/tests/test_doc.py"])
        self.assertIn("mergeq_patch.shortlist(", Path(PREMERGE).read_text())

    def test_premerge_every_guard_of_the_list_exists_here(self):
        root = Path(PREMERGE).parent.parent
        core = [e for e in mergeq_guards.GUARDS if e.split("/")[0] not in mergeq_guards.PLUGINS]
        self.assertEqual(mergeq_guards.present(core, root), core)
        self.assertEqual(len(set(mergeq_guards.GUARDS)), len(mergeq_guards.GUARDS))


class EnqueueConflict(mq.MQBase):
    def main_moves(self, files):
        for rel, text in files.items():
            (self.repo / rel).write_text(text)
        git("add", "-A", "-f", cwd=self.repo)
        git("commit", "-q", "-m", "main moved", cwd=self.repo)

    def all_state(self, t):
        return (files_of(t.data["workdir"]), files_of(self.home / "tasks"), mergeq.read("proj"), self.spawned[:],
                git("for-each-ref", cwd=self.repo), git("worktree", "list", cwd=self.repo))

    def queued(self):
        return [e["task"] for e in mergeq.read("proj")["queue"]]

    def wire(self, t):
        wd = Path(t.data["workdir"])
        (wd / ".claude").mkdir(exist_ok=True)
        (wd / ".claude" / "beacon").write_text("x\n")
        (wd / ".mcp.json").write_text('{"mcpServers": {"beacon": {}}}')
        t.update(wired=True)
        return tasks.resolve(t.id)

    def test_enqueue_conflict_is_refused_and_nothing_changed(self):
        t = self.wire(self.task("a", {"README.md": "hello\nmine\n", "new.txt": "n\n"}))
        self.main_moves({"README.md": "hello\ntheirs\n"})
        before = self.all_state(t)
        with self.assertRaises(OrchestratorError) as e:
            self.enqueue(t)
        for part in ("README.md", "git merge --no-commit --no-ff main", f"merge enqueue {t.id}", "Nothing was changed"):
            self.assertIn(part, str(e.exception))
        self.assertEqual(self.all_state(t), before)

    def test_enqueue_conflict_clean_task_is_queued(self):
        t = self.task("a", {"a.txt": "a\n"})
        self.main_moves({"README.md": "hello\ntheirs\n"})
        self.enqueue(t)
        self.assertEqual(self.queued(), [t.id])

    def test_enqueue_conflict_a_try_that_fails_queues(self):
        a, b = (self.task(n, {"README.md": f"hello\n{n}\n"}) for n in "ab")
        self.main_moves({"README.md": "hello\ntheirs\n"})
        for t, err in ((a, mergetry.Unable("old git")), (b, OSError("no git"))):
            with mock.patch.object(mergetry, "attempt", side_effect=err) as tried:
                self.enqueue(t)
            self.assertTrue(tried.called)
        self.assertEqual(self.queued(), [a.id, b.id])

    def test_enqueue_conflict_only_in_files_finish_leaves_out_is_queued(self):
        dropping = self.task("a", {"a.txt": "a\n", "AGENTS.md": "dropping\n"})
        wired = self.wire(self.task("b", {"b.txt": "b\n"}))
        self.main_moves({"AGENTS.md": "main's own\n", ".mcp.json": "{}\n"})
        self.enqueue(dropping, wired)
        self.assertEqual(self.queued(), [dropping.id, wired.id])

    def test_enqueue_conflict_only_in_staged_files_finish_leaves_out_is_queued(self):
        t = self.task("a", {"a.txt": "a\n"})
        wd = t.data["workdir"]
        (self.repo / ".venv").write_text("local\n")
        t.update(linked=worktree.link(str(self.repo), wd, [".venv"]))
        git("add", "-A", "-f", cwd=wd)
        self.assertIn(".venv", git("ls-files", cwd=wd))
        self.main_moves({".venv": "main's own\n"})
        self.enqueue(tasks.resolve(t.id))
        self.assertEqual(self.queued(), [t.id])

    def test_enqueue_conflict_link_in_the_tasks_commits_is_queued(self):
        t = self.task("a", {"a.txt": "a\n"})
        wd = t.data["workdir"]
        (self.repo / ".venv").write_text("local\n")
        t.update(linked=worktree.link(str(self.repo), wd, [".venv"]))
        git("add", "-A", "-f", cwd=wd)
        git("commit", "-q", "-m", "work", cwd=wd)
        t = tasks.resolve(t.id)
        tried = mergetry.commit_of(wd, t.data, self.cfg)
        self.assertNotIn(".venv", git("ls-tree", "--name-only", tried, cwd=wd).split())
        guess = mergetry.commit_of(wd, {}, dict(self.cfg, worktree_links=[".venv"]))   # no task.json: maybe the repo's own
        self.assertIn(".venv", git("ls-tree", "--name-only", guess, cwd=wd).split())
        self.main_moves({".venv": "main's own\n"})
        self.enqueue(t)
        self.assertEqual(self.queued(), [t.id])

    def test_enqueue_conflict_in_a_file_a_queued_task_changes_too_is_queued(self):
        first = self.task("a", {"README.md": "hello\nboth\n"})
        t = self.task("b", {"README.md": "hello\nmine\n"})
        self.enqueue(first)
        self.main_moves({"README.md": "hello\ntheirs\n"})
        self.enqueue(t)
        self.assertEqual(self.queued(), [first.id, t.id])


if __name__ == "__main__":
    unittest.main()
