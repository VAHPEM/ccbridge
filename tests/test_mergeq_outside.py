# -*- coding: utf-8 -*-
"""What the box hides from the merge suite is run after the merge (`mergeq_outside`), on the merged main; `tests/box_hides.py`, the list
`tests/OUTSIDE_BOX` and `tests/run_suite.sh --outside`, which it uses here."""
import json
import os
import re
import signal
import subprocess
import sys
import time
import types
from pathlib import Path
from unittest import mock

import pytest

import box_hides
from store_both import QueueOn
from test_merge_queue import MQBase, git

from ccbridge import config, jobs, jobstop, mergeq, mergeq_outside, orch_board, orch_merge, orch_quiet, stopall, stopall_merge, stopall_parts, tasks

ROOT = Path(__file__).resolve().parents[1]
LIST = "# a comment\ntests/test_a.py code_a*.txt\n\ntests/test_b.py code_b.txt   # more\n../evil.py\n-x.py\n"
COMMAND = r'''
import json, os, subprocess, sys, time
ids = [a for a in sys.argv[1:] if a != "--outside"]
with open(os.environ["OUTSIDE_LOG"], "a") as fh:
    fh.write(json.dumps({"ids": ids, "cwd": os.getcwd(), "files": sorted(os.listdir(".")), "pid": os.getpid(),
                         "head": subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()}) + "\n")
if os.path.exists(os.environ["OUTSIDE_LOG"] + ".sleep"):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
    open(os.environ["OUTSIDE_LOG"] + ".helper", "a").write(f"{p.pid}\n")
    time.sleep(300)
n = len(open(os.environ["OUTSIDE_LOG"]).readlines())
if os.path.exists("red.txt") and (n < 2 or open("red.txt").read() != "once"):
    print("FAILED tests/test_a.py::test_x - boom")
    sys.exit(1)
print("3 passed, 1 skipped in 0.1s")
'''


class Outside(MQBase):
    boxed = True

    def setUp(self):
        super().setUp()
        self.starts = []
        mergeq.spawn.side_effect = lambda *a: self.starts.append(a) or 0
        self.olog = self.tmp / "outside.log"
        prog = self.tmp / "outside_cmd.py"
        prog.write_text(COMMAND)
        self.outside = f"{sys.executable} {prog} --outside"
        for p in (mock.patch.dict(os.environ, {"OUTSIDE_LOG": str(self.olog)}),
                  mock.patch.object(mergeq_outside, "box", types.SimpleNamespace(on=lambda cfg=None: self.boxed)),
                  mock.patch.object(mergeq_outside, "POLL_S", 0.1)):
            p.start()
            self.addCleanup(p.stop)
        self.switch({"proj": self.outside})
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "OUTSIDE_BOX").write_text(LIST)
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "list", cwd=self.repo)

    def switch(self, how):
        c = json.loads((self.home / "config.json").read_text())
        self.write_cfg(**dict({k: v for k, v in c.items() if k != "merge_outside"}, merge_outside=how))

    def merged(self, name, files):
        t = self.task(name, files)
        self.enqueue(t)
        self.run_queue()
        self.assertEqual(self.results()[t.id]["state"], "done")
        return t

    def part(self):
        return mergeq.read("proj").get("outside") or {}

    def ran(self):
        return [json.loads(x) for x in self.olog.read_text().splitlines()] if self.olog.exists() else []

    def head(self):
        return git("rev-parse", "main", cwd=self.repo).strip()


class TestAfterTheMerge(Outside):
    def test_the_list_is_run_on_the_merged_main_in_a_process_of_its_own(self):
        self.merged("a", {"a.txt": "a\n"})
        self.assertIn(("proj", "mergeq_outside", "outside"), self.starts)
        self.assertEqual(self.ran(), [])                        # the queue's runner ran none of it
        self.assertIsNone(mergeq.read("proj")["running"])
        mergeq_outside.main("proj")
        run, = self.ran()
        self.assertEqual((run["head"], run["ids"]), (self.head(), ["tests/test_a.py", "tests/test_b.py"]))
        self.assertIn("a.txt", run["files"])
        self.assertNotEqual(run["cwd"], str(self.repo))
        self.assertFalse(os.path.exists(run["cwd"]))
        self.assertTrue(self.part()["last"]["ok"])
        self.assertNotIn("want", self.part())
        self.assertIn(f"outside the box: passed on {self.head()[:10]}", orch_merge.merge_status())
        self.assertIn("1 test(s) skipped", orch_merge.merge_status())

    def test_nothing_without_a_command_and_nothing_when_the_suite_ran_without_a_box(self):
        self.switch({})
        self.merged("a", {"a.txt": "a\n"})
        self.assertNotIn("want", self.part())
        self.switch({"proj": self.outside})
        self.boxed = False
        self.merged("b", {"b.txt": "b\n"})
        self.assertNotIn("want", self.part())
        self.assertFalse([s for s in self.starts if len(s) > 1])

    def test_only_what_the_batch_changed_and_all_once_a_day(self):
        self.merged("a", {"a.txt": "a\n"})
        mergeq_outside.main("proj")
        self.merged("b", {"b.txt": "b\n"})
        self.assertNotIn("want", self.part())
        self.merged("c", {"code_a1.txt": "c\n"})
        self.assertEqual(self.part()["want"]["files"], ["tests/test_a.py"])
        self.merged("d", {"code_b.txt": "d\n"})                 # not run yet: both, on the newest main
        self.assertEqual((self.part()["want"]["files"], self.part()["want"]["head"]), (["tests/test_a.py", "tests/test_b.py"], self.head()))
        self.assertEqual(len(self.part()["want"]["tasks"]), 2)
        mergeq_outside.main("proj")
        self.assertEqual(len(self.ran()), 2)
        mergeq.update("proj", lambda st: st["outside"].update(all_ts=time.time() - mergeq_outside.DAY - 1))
        self.merged("e", {"e.txt": "e\n"})
        self.assertTrue(self.part()["want"]["all"])

    def test_a_failure_that_does_not_come_again_is_none(self):
        self.merged("a", {"red.txt": "once"})
        mergeq_outside.main("proj")
        self.assertEqual([r["ids"] for r in self.ran()], [["tests/test_a.py", "tests/test_b.py"], ["tests/test_a.py::test_x"]])
        self.assertTrue(self.part()["last"]["ok"])

    def test_red_is_told_to_the_owners_and_reverts_nothing(self):
        a = self.merged("a", {"red.txt": "always"})
        was = self.head()
        mergeq_outside.main("proj")
        self.assertEqual((len(self.ran()), self.head()), (2, was))
        self.assertEqual(tasks.resolve(a.id).status(), "done")
        self.assertIn("main is red outside the box: tests/test_a.py::test_x", orch_merge.merge_status())
        item, = mergeq.items()
        self.assertEqual(item["id"], a.id)
        told = [ln for s, ln in item["lines"].items() if s == "merge:outside:proj:1"]
        self.assertIn("main is red outside the box: tests/test_a.py::test_x", told[0])
        b = self.merged("b", {"red.txt": "once"})               # what is red is run again after every merge
        self.assertEqual(self.part()["want"]["files"], ["tests/test_a.py"])
        mergeq_outside.main("proj")
        self.assertNotIn("is red", orch_merge.merge_status())
        self.assertEqual(self.part()["last"]["tasks"], [b.id])

    def test_a_tree_that_is_not_merged_is_never_run(self):
        a = self.task("a", {"evil.txt": "x"})
        wt = tasks.resolve(a.id).data["workdir"]
        git("add", "-A", cwd=wt)
        git("commit", "-q", "-m", "not merged", cwd=wt)
        head = git("rev-parse", "HEAD", cwd=wt).strip()
        want = {"repo": str(self.repo), "branch": "main", "head": head, "batch": "b1", "files": ["tests/test_a.py"], "all": False, "tasks": [a.id],
                "tries": 0}
        mergeq.update("proj", lambda st: st.update(repo=str(self.repo), outside={"want": want}))
        mergeq_outside.main("proj")
        self.assertEqual(self.ran(), [])
        self.assertIn("is not on main: not run", self.part()["last"]["error"])
        self.assertEqual(self.part()["owed"], ["tests/test_a.py"])
        self.assertIn("not tested outside the box", orch_merge.merge_status())

    def test_its_worktree_is_made_without_filters_but_the_trusted_ones(self):
        mark = self.tmp / "smudged"
        git("config", "filter.up.clean", "tr A-Z a-z", cwd=self.repo)
        git("config", "filter.up.smudge", f"echo x >>{mark}; tr a-z A-Z", cwd=self.repo)
        (self.repo / ".gitattributes").write_text("*.bin filter=up\n")
        (self.repo / "f.bin").write_text("low\n")
        git("add", ".gitattributes", "f.bin", cwd=self.repo)
        git("commit", "-q", "-m", "filter", cwd=self.repo)
        for n, (more, ran) in enumerate((({}, False), ({"trusted_filters": ["up"]}, True))):
            self.merged(f"a{n}", {f"a{n}.txt": "a\n"})
            mark.unlink(missing_ok=True)
            c = json.loads((self.home / "config.json").read_text())
            self.write_cfg(**dict(c, box="on", **more))
            with self.subTest(more):
                mergeq.update("proj", lambda st: st["outside"].setdefault("want", dict(     # the second merge owes no file by itself
                    repo=str(self.repo), branch="main", head=self.head(), batch="b", files=["tests/test_a.py"], tasks=[], tries=0)))
                mergeq_outside.main("proj")
                self.assertTrue(self.part()["last"]["ok"], self.part()["last"])
                self.assertEqual((len(self.ran()), mark.exists()), (n + 1, ran))
            self.write_cfg(**c)

    def test_the_time_limit_and_a_pause_end_it(self):
        Path(str(self.olog) + ".sleep").touch()
        self.merged("a", {"a.txt": "a\n"})
        with mock.patch.object(stopall, "cutting", side_effect=lambda: bool(self.ran())):
            mergeq_outside.main("proj")                         # a pause while it runs: `want` stays, and is not counted
        self.assertFalse(jobs.pid_alive(self.ran()[0]["pid"], fresh=True))
        self.assertEqual((self.part()["want"]["tries"], "running" in self.part()), (0, False))
        with mock.patch.object(mergeq_outside, "LIMIT_S", 1):
            mergeq_outside.main("proj")
        self.assertIn("time limit", self.part()["last"]["error"])
        self.assertFalse(jobs.pid_alive(self.ran()[1]["pid"], fresh=True))
        helpers = Path(str(self.olog) + ".helper").read_text().split()
        self.assertEqual([jobs.pid_alive(int(p), fresh=True) for p in helpers], [False, False])      # each in a session of its own

    def test_the_number_the_box_hid_is_shown(self):
        self.suite.write_text("print('1 passed')\nprint()\nprint('skipped because of the box: 64')\nprint('skipped because of the box: 3')\n")
        self.merged("a", {"a.txt": "a\n"})
        self.merged("b", {"b.txt": "b\n"})
        self.assertIn("skipped because of the box: 67 test(s) of the last suite (the ones before: 67)", orch_merge.merge_status())

    def test_a_suite_that_skips_none_is_shown_as_none(self):
        self.suite.write_text("print('skipped because of the box: 67')\n")
        self.merged("a", {"a.txt": "a\n"})
        self.suite.write_text("print('skipped because of the box: 0')\n")
        self.merged("b", {"b.txt": "b\n"})
        self.assertIn("skipped because of the box: 0 test(s) of the last suite (the ones before: 67)", orch_merge.merge_status())
        self.suite.write_text("print('68 passed')\n")           # it does not say: no older number in its place
        self.merged("c", {"c.txt": "c\n"})
        self.assertNotIn("skipped because of the box", orch_merge.merge_status())

    def board(self):
        with orch_quiet.view(quiet=True, rows=False):
            return orch_board.board_items(self.cfg, factory=True)[0]

    def test_red_is_in_the_quiet_board(self):
        a = self.merged("a", {"red.txt": "always"})
        self.assertNotIn(a.id, self.board())                    # merged: nothing to do
        mergeq_outside.main("proj")
        self.assertIn(f"{a.id}: merge_outside: main is red outside the box: tests/test_a.py::test_x", self.board())

    def red_then(self, name, files):
        self.merged("a", {"red.txt": "always"})
        mergeq_outside.main("proj")
        self.assertIn("main is red outside the box", orch_merge.merge_status())
        self.merged(name, files)

    def test_red_ends_when_its_file_leaves_the_list(self):
        self.red_then("b", {"tests/OUTSIDE_BOX": "tests/test_b.py code_b.txt\n"})
        self.assertNotIn("is red", orch_merge.merge_status())
        self.assertNotIn("is red", self.board())
        self.assertNotIn("want", self.part())

    NO_A = {"tests/OUTSIDE_BOX": "tests/test_b.py code_b.txt\n"}

    def not_red(self):
        self.assertNotIn("is red", orch_merge.merge_status())
        self.assertNotIn("is red", self.board())
        self.assertEqual((self.part()["red"], "want" in self.part(), "running" in self.part()), ({}, False, False))

    def test_red_does_not_come_from_a_run_whose_file_left_the_list(self):
        self.merged("z", {"z.txt": "z\n"})
        mergeq_outside.main("proj")
        self.merged("a", {"red.txt": "always", "code_a1.txt": "a\n"})
        self.merged("b", self.NO_A)                             # before the run: it is not wanted any more
        self.not_red()
        mergeq_outside.main("proj")
        self.assertEqual(len(self.ran()), 1)
        self.merged("c", {"tests/OUTSIDE_BOX": LIST, "code_a1.txt": "c\n"})
        real, during = mergeq_outside._tests, []

        def tests(*a):
            ids = real(*a)
            self.merged("d", self.NO_A)                         # while it runs: `want` stays, Stop all finds the run by it
            during.append(self.part().get("want"))
            return ids
        with mock.patch.object(mergeq_outside, "_tests", tests):
            mergeq_outside.main("proj")
        self.assertEqual((len(self.ran()), during[0]["files"]), (3, ["tests/test_a.py"]))
        self.not_red()

    def test_a_cut_run_whose_file_left_the_list_is_not_taken_up_again(self):
        self.merged("z", {"z.txt": "z\n"})
        mergeq_outside.main("proj")
        self.merged("a", {"code_a1.txt": "a\n"})

        def tests(*_a):
            self.merged("b", self.NO_A)
            raise stopall.Halt()
        with mock.patch.object(mergeq_outside, "_tests", tests):
            mergeq_outside.main("proj")
        self.not_red()

    def test_what_is_dropped_right_before_it_starts_is_not_run(self):
        self.merged("a", {"a.txt": "a\n"})
        want = self.part()["want"]
        mergeq.update("proj", lambda st: st["outside"].pop("want"))
        self.assertTrue(mergeq_outside._one("proj", want))
        self.assertEqual((self.ran(), "running" in self.part()), ([], False))

    def command_says(self, *ids):
        p = self.tmp / "outside_cmd.py"
        p.write_text(COMMAND.replace("FAILED tests/test_a.py::test_x - boom", "\\n".join(f"FAILED {i} - boom" for i in ids)))

    def test_the_event_names_only_what_is_still_on_the_list(self):
        self.command_says("tests/test_a.py::test_x", "tests/test_b.py::test_y")
        self.red_then("b", self.NO_A)
        line, = [ln for i in mergeq.items() for s, ln in i["lines"].items() if s.startswith("merge:outside")]
        self.assertIn("main is red outside the box: tests/test_b.py::test_y;", line)

    def test_red_is_told_when_the_command_names_its_tests_otherwise(self):
        for n, (said, told) in enumerate((("test_a.py::test_x", "tests/test_a.py::test_x"), ("/some/where/tests/test_a.py::test_x", "tests/test_a.py::test_x"),
                                          ("SomeTest.test_x", "tests/test_a.py, tests/test_b.py"))):
            self.command_says(said)
            mergeq.update("proj", lambda st: st.pop("outside", None))
            t = self.merged(f"a{n}", {"red.txt": "always", f"{n}.txt": "x\n"})
            mergeq_outside.main("proj")
            self.assertIn(f"main is red outside the box: {told}; since", orch_merge.merge_status())
            self.assertIn(f"{t.id}: merge_outside: main is red outside the box: {told};", self.board())
        self.merged("b", {"red.txt": "once"})                   # and it is run again, and cleared
        mergeq_outside.main("proj")
        self.assertNotIn("is red", orch_merge.merge_status())

    def test_a_file_put_on_the_list_during_a_whole_run_was_not_run(self):
        o = {"listed": ["tests/test_a.py", "tests/test_b.py"]}
        want = {"files": ["tests/test_a.py"], "all": True, "batch": "b1", "head": "h", "tasks": []}
        mergeq_outside._result(o, want, [], "", self.olog, 5.0)
        self.assertNotIn("all_ts", o)
        mergeq_outside._result(o, dict(want, files=o["listed"]), [], "", self.olog, 5.0)
        self.assertEqual(o["all_ts"], 5.0)

    def test_red_ends_when_this_is_switched_off_or_the_suite_runs_without_a_box(self):
        self.red_then("b", {"b.txt": "b\n"})
        self.assertIn("main is red outside the box", orch_merge.merge_status())      # still on the list: it stays
        self.switch({})
        mergeq_outside.main("proj")                             # what waited is not run
        self.assertNotIn("is red", orch_merge.merge_status())
        mergeq.update("proj", lambda st: st["outside"].update(red={"tests/test_a.py::test_x": "b1"}, owed=["tests/test_b.py"]))
        self.switch({"proj": self.outside})
        self.boxed = False
        self.merged("c", {"c.txt": "c\n"})
        self.assertEqual((self.part()["red"], self.part()["owed"]), ({}, []))

    def test_a_git_that_fails_is_not_an_empty_list(self):
        self.red_then("b", {"b.txt": "b\n"})
        with self.assertRaises(mergeq_outside.mp.worktree.GitError):
            mergeq_outside._list_at(self.repo, "0" * 40)
        with mock.patch.object(mergeq_outside, "_list_at", side_effect=mergeq_outside.mp.worktree.GitError("away")):
            self.merged("c", {"c.txt": "c\n"})
        self.assertIn("main is red outside the box", orch_merge.merge_status())


class TestAfterTheMergeInTheStore(QueueOn, Outside):
    test_red = TestAfterTheMerge.test_red_is_told_to_the_owners_and_reverts_nothing
    test_run = TestAfterTheMerge.test_the_list_is_run_on_the_merged_main_in_a_process_of_its_own


class TestStopAll(Outside):
    def test_the_next_batch_does_not_wait_and_stop_all_ends_it(self):
        Path(str(self.olog) + ".sleep").touch()
        self.spawn_patch.stop()
        self.spawn_patch.is_local = None
        self.merged("a", {"a.txt": "a\n"})
        end = time.monotonic() + 60
        while not self.ran() and time.monotonic() < end:
            time.sleep(0.1)
        r = stopall_merge.runner("proj", mergeq_outside.LOCK)
        self.addCleanup(stopall_merge._send, r["pid"], signal.SIGKILL)
        below = jobstop.descendants(r["pid"])
        for p in below:
            self.addCleanup(stopall_merge._send, p, signal.SIGKILL)
        self.assertTrue(below)
        self.merged("b", {"b.txt": "b\n"})                      # merged while the tests outside the box still run
        self.assertEqual(stopall_merge.runner("proj", mergeq_outside.LOCK), r)
        x, = stopall_parts.live_merge()
        self.assertEqual((x["batch"], x["name"]), ("outside", "proj"))
        stopall_parts.stop_merge(x)
        self.assertTrue(mergeq.runner_free("proj", mergeq_outside.LOCK))
        for p in [r["pid"], *below]:
            self.assertFalse(jobs.pid_alive(p, fresh=True))
        self.assertEqual((self.part()["want"]["tries"], "running" in self.part()), (0, False))
        os.unlink(str(self.olog) + ".sleep")
        self.assertEqual(stopall_parts.start_merge({"name": "proj"}, self.cfg, "me", "now")[0], "started")      # after Restart all
        end = time.monotonic() + 60
        while "want" in self.part() and time.monotonic() < end:
            time.sleep(0.1)
        self.assertTrue(self.part()["last"]["ok"])


# --- the suite's side ----------------------------------------------------------------------------------------------------------
def report(path, reason):
    return types.SimpleNamespace(outcome="skipped", nodeid=f"{path}::test_x", longrepr=(path, 3, f"Skipped: {reason}"))


@pytest.mark.parametrize("reason", ["no Docker", "no private systemd --user here", f"gone {box_hides.MARK}"])
def test_a_file_that_skips_for_the_box_has_to_be_on_the_list(reason):
    r = report("tests/test_new.py", reason)
    box_hides.check(r, files={"tests/test_old.py"}, boxed=True)
    assert r.outcome == "failed" and "not in tests/OUTSIDE_BOX" in r.longrepr
    r = report("tests/test_old.py", reason)
    box_hides.check(r, files={"tests/test_old.py"}, boxed=True)
    assert r.outcome == "skipped" and r.longrepr[2].count(box_hides.MARK) == 1


MODULES = {"test_skip.py": "import pytest\npytest.skip('no Docker here', allow_module_level=True)\n",
           "test_import.py": "import pytest\npytest.importorskip('docker.gone', reason='no Docker here')\n"}


@pytest.mark.parametrize("name", sorted(MODULES))
def test_a_file_that_skips_as_a_whole_has_to_be_on_the_list(tmp_path, name):
    """The suite's own runner and hooks, in a tree of its own that takes itself for one in a box; a listed file is counted."""
    tests = tmp_path / "tests"
    tests.mkdir()
    for f in ("run_parallel.py", "box_hides.py"):
        (tests / f).write_bytes((ROOT / "tests" / f).read_bytes())
    hooks = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    hook = hooks[hooks.index("@pytest.hookimpl(hookwrapper=True)\ndef pytest_make_collect_report"):].split("\n\n\n")[0]
    (tests / "conftest.py").write_text(f"import pytest\nimport box_hides\nbox_hides.inside = lambda: True\n{hook}\n"
                                       "def pytest_terminal_summary(terminalreporter):\n    box_hides.summary(terminalreporter)\n")
    (tests / name).write_text(MODULES[name] + "def test_x(): pass\n")
    (tests / "test_ok.py").write_text("def test_ok(): pass\n")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tests), str(ROOT)]), TMPDIR=str(tmp_path))

    def run(listed, *files):
        (tests / "OUTSIDE_BOX").write_text(listed)
        p = subprocess.run([sys.executable, "tests/run_parallel.py", "--files", "-j", "1", "--times", str(tmp_path / "times"), *files],
                           cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout + p.stderr
    code, out = run("# none\n", f"tests/{name}", "tests/test_ok.py")
    assert code == 1 and f"tests/{name} skips because of the box" in out and "not in tests/OUTSIDE_BOX" in out
    code, out = run(f"tests/{name}\n", f"tests/{name}", "tests/test_ok.py")
    assert code == 0 and "\n1 passed in" in out and mergeq_outside.SKIPS.findall(out) == ["1"], out
    code, out = run("# none\n", "tests/test_ok.py")
    assert code == 0 and mergeq_outside.SKIPS.findall(out) == ["0"], out


def test_other_skips_and_skips_outside_a_box_stay_as_they_are():
    for reason, boxed in (("node not installed", True), ("no Docker", False)):
        r = report("tests/test_new.py", reason)
        box_hides.check(r, files={}, boxed=boxed)
        assert (r.outcome, r.longrepr[2]) == ("skipped", f"Skipped: {reason}")


def test_the_list_names_files_and_patterns_that_are_there():
    files = box_hides.listed()
    assert files and all((ROOT / f).is_file() for f in files)
    assert not [p for pats in files.values() for p in pats if not list(ROOT.glob(p))]
    asks = re.compile(r"box_hides\.why\(|^from test_\w+ import .*\bsd\b|^\s*import store_docker\b", re.M)      # itself, by another file's private systemd (`sd`), or the store's real containers
    uses = {f"tests/{p.name}" for p in (ROOT / "tests").glob("test_*.py") if asks.search(p.read_text(encoding="utf-8"))}
    assert uses - {"tests/test_mergeq_outside.py"} == set(files)


def test_the_suite_counts_them_and_runs_the_list_outside(tmp_path):
    (tmp_path / "tests").mkdir()
    for f in ("run_suite.sh", "sibling.sh", "run_parallel.py"):
        (tmp_path / "tests" / f).write_bytes((ROOT / "tests" / f).read_bytes())
    (tmp_path / "tests" / "test_a.py").write_text(f"import pytest\ndef test_x(): pytest.skip('no Docker {box_hides.MARK}')\ndef test_y(): pass\n")
    (tmp_path / "tests" / "test_b.py").write_text("def test_z(): assert 0\n")
    (tmp_path / "tests" / "OUTSIDE_BOX").write_text("# why\ntests/test_a.py ccbridge/*.py\n")
    env = dict(os.environ, TMPDIR=str(tmp_path))

    def run(*ids):
        p = subprocess.run(["bash", "tests/run_suite.sh", "--outside", *ids], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout
    code, out = run()
    assert code == 0 and "1 passed, 1 skipped" in out and mergeq_outside.SKIPS.findall(out) == ["1"]
    code, out = run("tests/test_a.py::test_y")
    assert code == 0 and "\n1 passed in" in out
    code, out = run("tests/test_a.py", "tests/test_b.py")
    assert code == 1 and "\nFAILED tests/test_b.py::test_z" in out


def test_config_refuses_a_command_that_is_none(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"merge_outside": ["x"]}))
    with pytest.raises(SystemExit, match="merge_outside"):
        config.load()
