# -*- coding: utf-8 -*-
"""The merge queue's test runs go first on the CPU (`suite_scope`, config `suite_weight`), with a stand-in for systemd-run and its control
groups (`scope_stand_in`). A real scope: `tests/test_suite_weight_unit.py`, outside the box."""
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import scope_stand_in as si
import test_merge_queue as mq
import test_mergeq_outside as mo
import test_mergeq_short_culprit as sc
from box_world import cfg, real_box, world  # noqa: F401  (world: a fixture)
from ccbridge import (box, config, jobs, jobunit, merge_checks, mergeq, mergeq_outside, mergeq_patch as mp, mergeq_run, orch_finish, pause, stopall_merge,
                      stopall_parts, store, suite_scope)

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
ROOT = Path(__file__).resolve().parents[1]
NOT_USED = "merge queue: suite_weight 300 not used, this run starts without a scope: "
# a child in a session of its own whose parent has ended: no walk down from the suite finds it, nor a kill of its group
DEEP = r'''import os, subprocess, sys, time
child = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(600)"
start = "import subprocess, sys; subprocess.Popen([sys.executable, '-c'] + sys.argv[1:], start_new_session=True)"
subprocess.run([sys.executable, "-c", start, child, sys.argv[1]], check=True,
               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while not (os.path.exists(sys.argv[1]) and open(sys.argv[1]).read()):
    time.sleep(0.02)
print("up", os.getpid(), os.getsid(0), os.getpgid(0), flush=True)
time.sleep(float(sys.argv[2]))
'''


def until(what, seconds=60):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        time.sleep(0.02)
    return what()


def scopes(top, weight=300):
    """The stand-in's starts, each asked for as the queue must ask."""
    got = si.calls(top)
    for c in got:
        assert {"--user", "--scope", "--slice=ccb.slice", f"--property=CPUWeight={weight}"} <= set(c["args"]), c
    units = [a for c in got for a in c["args"] if a.startswith("--unit=")]
    assert len(set(units)) == len(got)
    return got


class Scoped:
    """For the queue's own test classes: the stand-in in place, weight 300."""
    def setUp(self):
        super().setUp()
        self.mp = pytest.MonkeyPatch()
        self.addCleanup(self.mp.undo)
        self.top = self.tmp / "standin"
        si.installed(self.mp, self.top)
        self.set(suite_weight=300)

    def set(self, **more):
        """These keys of the config, the others as they are."""
        self.write_cfg(**dict(json.loads((self.home / "config.json").read_text()), **more))


class TestQueue(Scoped, sc.Base):
    def test_suite_weight_short_and_whole_run_have_it(self):
        self.on_main({sc.SHORT: "s\n"})
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(self.states(a), ["done"])
        self.assertEqual([r["ids"] for r in self.runs()], [[sc.SHORT], []])
        self.assertEqual(len(scopes(self.top)), 2)
        self.assertFalse(list(mergeq.qdir("proj").glob("suite*")))      # nothing stays written down

    def test_suite_weight_rerun_and_culprit_have_it(self):
        self.on_main({"tests/test_x.py": "# fake\n"})
        good, bad = self.task("a", {"a.txt": "x\n"}), self.task("bad", {"fail_bad.txt": "x\n"})
        self.set(merge_batch=2)
        self.enqueue(good, bad)
        self.run_queue()
        self.assertEqual(self.states(good, bad), ["done", "failed"])
        kinds = [bool(r["ids"]) for r in self.runs()]
        self.assertTrue(kinds.count(True) >= 4 and kinds.count(False) == 2, kinds)      # alone, each task, main; the batch, the rest
        self.assertEqual(len(scopes(self.top)), len(kinds))

    def test_suite_weight_zero_is_as_today_in_the_queue(self):
        self.set(suite_weight=0)
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        with mock.patch.object(suite_scope.Scope, "popen", side_effect=AssertionError):
            self.run_queue()
        self.assertEqual((self.states(a), si.calls(self.top)), (["done"], []))

    def test_suite_weight_refusal_outside_the_box_is_not_a_red_suite(self):
        si.say(self.top, "refuse")
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.run_queue()
        self.assertEqual(self.states(a), ["done"])
        self.assertEqual((len(self.runs()), len(scopes(self.top))), (1, 1))
        outs = [f.read_text() for f in (mergeq.qdir("proj") / "runs").iterdir()]
        self.assertEqual([x.count(NOT_USED) for x in outs], [1], outs)


class TestOutside(Scoped, mo.Outside):
    def test_suite_weight_outside_run_has_it(self):
        self.merged("a", {"red.txt": "x"})
        n = len(si.calls(self.top))
        mergeq_outside.main("proj")
        self.assertEqual(len(self.ran()), 2)                            # and what was red once more
        self.assertEqual(len(scopes(self.top)) - n, 2)
        self.assertEqual(self.part()["last"]["failing"], ["tests/test_a.py::test_x"])
        self.assertEqual([r["pid"] for r in self.ran()], [c["pid"] for c in si.calls(self.top)[n:]])
        self.assertFalse((mergeq.qdir("proj") / "outside" / suite_scope.REC).exists())

    def test_suite_weight_refusal_outside_the_box_is_not_a_red_suite_after_the_merge(self):
        si.say(self.top, "refuse")
        self.merged("a", {"a.txt": "a"})
        mergeq_outside.main("proj")
        self.assertEqual(len(self.ran()), 1)
        last = self.part()["last"]
        self.assertTrue(last["ok"], last)
        self.assertEqual(Path(last["out"]).read_text().count(NOT_USED), 1)

    def test_suite_weight_next_runner_ends_the_left_scope_of_a_run_outside(self):
        self.merged("a", {"a.txt": "a"})
        left = Left(self, self.outside_wt())
        self.set(suite_weight=0)                                        # also when it was switched off meanwhile
        mergeq_outside.main("proj")
        self.assertTrue(left.gone())
        self.assertTrue(self.part()["last"]["ok"])

    def test_suite_weight_stop_all_ends_the_whole_group_outside(self):
        """`stopall_merge.end` kills the runner's process and its tree; what lost its parent is in the scope alone."""
        left = Left(self, self.outside_wt())
        holder = subprocess.Popen([sys.executable, "-c", "import time\nfrom ccbridge import mergeq, mergeq_store\n"
                                   "fd = mergeq.hold_runner_lock('proj', 'outside.lock'); mergeq_store.sign(fd, True)\n"
                                   "print('held', flush=True); time.sleep(600)"], stdout=subprocess.PIPE,
                                  env=dict(os.environ, PYTHONPATH=str(ROOT)), start_new_session=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), b"held\n")
        reaper = threading.Thread(target=holder.wait)
        reaper.start()
        stopall_merge.end({"name": "proj", "batch": mergeq_outside.BATCH})
        reaper.join(30)
        self.assertTrue(left.gone())

    def test_suite_weight_stop_all_ends_the_left_scope_of_a_dead_process_outside(self):
        self.merged("a", {"a.txt": "a"})
        self.assertEqual(stopall_parts.live_merge(), [])
        left = Left(self, self.outside_wt())
        found, _ = stopall_parts.find(config.load(), only="merge")      # as Stop all and `pause`
        x, = found["merge"]
        self.assertEqual((x["batch"], x["name"]), (mergeq_outside.BATCH, "proj"))
        stopall_parts.stop_merge(x)
        self.assertTrue(left.gone())
        self.assertEqual((stopall_parts.live_merge(), self.part()["want"]["tries"]), ([], 0))      # its files wait for the next run

    def test_suite_weight_look_of_stop_all_makes_no_lock_and_survives_one_that_cannot_be_opened(self):
        running = {"id": 7, "entries": [{"task": "a", "repo": str(self.repo)}]}
        mergeq.update("proj", lambda st: st.update(running=running))
        lock = mergeq.qdir("proj") / mergeq_outside.LOCK
        self.assertEqual([x["batch"] for x in stopall_merge.stored()], [7])
        self.assertFalse(lock.exists())                                 # nothing to run outside the box: not asked for
        lock.mkdir()                                                    # cannot be opened, for root neither
        mergeq.update("proj", lambda st: st.update(outside={"want": {"repo": str(self.repo), "tasks": ["a"], "tries": 0}}))
        self.assertEqual([x["batch"] for x in stopall_merge.stored()], [7, mergeq_outside.BATCH])

    def test_suite_weight_stop_all_ends_the_left_scopes_while_the_store_is_away(self):
        def away():
            raise store.StoreError("away")
        lefts = [Left(self, self.outside_wt()), Left(self, mergeq.qdir("proj") / "wt")]
        for lock in ("runner.lock", mergeq_outside.LOCK):
            self.assertTrue(mergeq.runner_free("proj", lock))           # makes the file, as every runner has
        found = stopall_merge.live(away)
        self.assertEqual({x["batch"] for x in found}, {None, mergeq_outside.BATCH})
        for x in found:
            stopall_merge.end(x)
        self.assertTrue(all(left.gone() for left in lefts))
        self.assertEqual(stopall_merge.live(away), [])

    def outside_wt(self):
        wt = mergeq.qdir("proj") / "outside" / "wt"
        wt.parent.mkdir(parents=True, exist_ok=True)
        return wt


class Left:
    """A test run in a scope whose starter is gone: started by `Scope.popen` in a process of its own that is then killed."""
    CODE = ("import subprocess, sys, time\nimport scope_stand_in\nscope_stand_in.install()\nfrom ccbridge import suite_scope\n"
            "p = suite_scope.Scope(300, sys.argv[1]).popen(sys.argv[2:], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True)\n"
            "print(p.pid, flush=True)\ntime.sleep(600)\n")

    def __init__(self, case, wt):
        self.path = None
        self.deep = Path(wt).parent / f"deep-{time.monotonic_ns()}"
        case.addCleanup(self.clean)
        p = subprocess.Popen([sys.executable, "-c", self.CODE, str(wt), sys.executable, "-c", DEEP, str(self.deep), "600"], stdout=subprocess.PIPE,
                             env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "tests")])))
        self.pid = int(p.stdout.readline())
        self.path = json.loads((Path(wt).parent / suite_scope.REC).read_text())["group"][0]
        assert until(lambda: self.deep.exists() and self.deep.read_text())
        self.child = int(self.deep.read_text())
        p.kill()
        p.wait()
        p.stdout.close()
        assert {self.pid, self.child} <= self.alive()

    def alive(self):
        return si.members(self.path)

    def gone(self):
        return not self.alive()

    def clean(self):
        for pid in self.alive() if self.path else ():
            os.kill(pid, signal.SIGKILL)


# --- one run, with the box and without -----------------------------------------------------------------------------------
class Case:
    def __init__(self, w, monkeypatch, tmp_path, request, mode):
        self.w, self.wt, self.out, self.top, self.boxed = w, w.wt, tmp_path / "suite.log", tmp_path / "standin", mode == "box"
        self.addCleanup = request.addfinalizer
        si.installed(monkeypatch, self.top)
        self.weight(300)

    def weight(self, n):
        self.w.set(box="on" if self.boxed else "off", suite_weight=n)

    def script(self, code, *args):
        (self.wt / "stand_in.py").write_text(code)
        return shlex.join([box.PYTHON, "stand_in.py", *map(str, args)])

    def run(self, code, *args, timeout=60):
        got = mp.run_suite(self.script(code, *args), str(self.wt), self.out, timeout)
        return got, self.out.read_text()

    def deep(self, timeout=600):
        """A run in the background, once its deep child is there. -> its thread"""
        t = threading.Thread(target=lambda: setattr(self, "got", self.run(DEEP, "deep", 600, timeout=timeout)), daemon=True)
        t.start()
        assert until(lambda: self.out.exists() and b"up " in self.out.read_bytes() and mp.suite_record(self.wt).exists()), self.out.read_text()
        self.path = json.loads((self.wt.parent / suite_scope.REC).read_text())["group"][0]
        assert len(si.members(self.path)) >= 2
        return t


@pytest.fixture(params=["plain", pytest.param("box", marks=real_box)])
def case(world, monkeypatch, tmp_path, request):  # noqa: F811
    return Case(world, monkeypatch, tmp_path, request, request.param)


@pytest.fixture
def plain(world, monkeypatch, tmp_path, request):  # noqa: F811
    return Case(world, monkeypatch, tmp_path, request, "plain")


@pytest.fixture
def boxed(world, monkeypatch, tmp_path, request):  # noqa: F811
    return Case(world, monkeypatch, tmp_path, request, "box")


SHOW = r'''import json, os
print(json.dumps({"env": dict(os.environ), "cwd": os.getcwd(), "leads": os.getsid(0) == os.getpgid(0) == os.getpid(),
                  "umask": os.umask(0), "fds": sorted(os.readlink("/proc/self/fd/" + f).split(":")[0] for f in "012"),
                  "more": [f for f in os.listdir("/proc/self/fd") if int(f) > 2 and os.path.exists("/proc/self/fd/" + f)],
                  "ignored": [ln for ln in open("/proc/self/status") if ln.startswith("SigIgn")]}, sort_keys=True), flush=True)
os.write(2, b"to stderr\n")
'''


def test_suite_weight_zero_is_as_today_and_a_scope_changes_nothing_else(case, monkeypatch):
    """The program finds the same environment, folder, session, open files and signals, with a scope and without."""
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    (ok, _), with_scope = case.run(SHOW)
    assert ok and len(scopes(case.top)) == 1, with_scope
    case.weight(0)
    with mock.patch.object(suite_scope.Scope, "popen", side_effect=AssertionError):
        (ok, _), without = case.run(SHOW)
    assert ok and len(si.calls(case.top)) == 1
    assert with_scope.endswith("to stderr\n") and with_scope == without


def test_suite_weight_zero_is_as_today_for_every_other_box(world, monkeypatch):  # noqa: F811
    """`box.popen` also starts workers and the lab side: without `start` it is `subprocess.Popen`, with the same arguments."""
    seen = []

    def popen(argv, **kw):
        seen.append((argv, kw))
        raise OSError("stop")
    b = box.Box(cfg())
    box._can("--size")                      # asked once, by a process of its own
    monkeypatch.setattr(box.subprocess, "Popen", popen)
    with pytest.raises(box.BoxError, match="stop"):
        box.popen(b, ["true"], "/", stdin=subprocess.DEVNULL)
    (argv, kw), = seen
    assert argv[0] == box.BWRAP and set(kw) == {"cwd", "pass_fds", "stdin"}


@pytest.mark.parametrize("bad", [-1, 10001, 1.5, "300", True, None, [300]])
def test_suite_weight_bad_value_is_refused(world, bad):  # noqa: F811
    world.set(suite_weight=bad)
    with pytest.raises(SystemExit, match="suite_weight must be 0"):
        config.load()


def test_suite_weight_bad_value_is_refused_and_a_good_one_is_not(world):  # noqa: F811
    assert config.DEFAULTS["suite_weight"] == 0
    for good in (0, 1, 10000):
        world.set(suite_weight=good)
        assert config.load()["suite_weight"] == good


def test_suite_weight_other_weights_stay(case):
    """The one unit that is asked for is a scope of the run's own; no slice gets a property, no quota is set."""
    case.run("print('x')")
    call, = scopes(case.top)
    assert [a for a in call["args"] if a.startswith("--property")] == ["--property=CPUWeight=300", "--property=OOMPolicy=continue"]
    assert sum(a.startswith("--unit=ccb-suite-") for a in call["args"]) == 1
    text = (ROOT / "ccbridge" / "suite_scope.py").read_text()
    assert not any(x in text for x in ("systemctl(", "set-property", "CPUQuota", "cpu.weight"))


# --- no scope to be had ---------------------------------------------------------------------------------------------------
def test_suite_weight_no_systemd_starts_as_today_and_says_so(case, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_SYSTEMD_RUN", "/nonexistent/systemd-run")
    (ok, _), out = case.run("print('ran')")
    assert ok and out.count(NOT_USED) == 1 and out.count("ran\n") == 1 and "/nonexistent/systemd-run" in out


def test_suite_weight_no_systemd_starts_as_today_and_says_so_on_another_system(plain, monkeypatch):
    monkeypatch.setattr(suite_scope, "sys", mock.Mock(platform="darwin"))
    (ok, _), out = plain.run("print('ran')")
    assert ok and out == NOT_USED + "this system has no systemd\nran\n" and not si.calls(plain.top)


@real_box
def test_suite_weight_refusal_in_the_box_is_not_a_box_error(boxed):
    si.say(boxed.top, "refuse")
    (ok, ids), out = boxed.run("open('n', 'a').write('x'); print('ran')")
    assert (ok, ids, len(scopes(boxed.top)), (boxed.wt / "n").read_text()) == (True, [], 1, "x"), out
    assert out.splitlines() == [NOT_USED + "systemd-run: Failed to connect to user scope bus via local transport: "
                                "FAILED tests/none.py::test_none - No medium found", "ran"]
    si.say(boxed.top, "other")                      # it answers, but the program is not where it should be
    (ok, _), out = boxed.run("print('ran')")
    assert ok and "systemd-run made no ccb-suite-" in out and out.count("ran\n") == 1


def test_suite_weight_hanging_bus_ends_after_its_limit(case, monkeypatch):
    assert suite_scope.SCOPE_S == 10
    si.say(case.top, "hang")
    monkeypatch.setattr(suite_scope, "SCOPE_S", 1.0)
    (ok, _), out = case.run("print('ran')")
    assert ok and out == NOT_USED + "systemd-run: no answer in 1 s\nran\n"
    assert all(not os.path.exists(f"/proc/{c['pid']}") for c in si.calls(case.top))


def test_suite_weight_refusal_outside_the_box_is_not_a_red_suite_when_the_record_fails(case, monkeypatch):
    """A scope nobody could find again is none: nothing was started in it."""
    monkeypatch.setattr(suite_scope.Scope, "_write", mock.Mock(side_effect=OSError(28, "No space left on device")))
    (ok, _), out = case.run("open('n', 'a').write('x'); print('ran')")
    assert ok and (case.wt / "n").read_text() == "x" and out.count(NOT_USED) == 1 and "No space left" in out
    assert not os.path.exists(f"/proc/{si.calls(case.top)[0]['pid']}")


@pytest.mark.parametrize("code", [1, 127])
def test_suite_weight_red_suite_stays_red(case, code):
    (ok, ids), out = case.run(f"import sys; print('FAILED tests/test_a.py::test_x - boom'); sys.exit({code})")
    assert (ok, ids) == (False, ["tests/test_a.py::test_x"]) and NOT_USED not in out
    assert out.count("boom") == 1 and len(scopes(case.top)) == 1        # not started a second time


def test_suite_weight_red_suite_stays_red_without_the_program(plain):
    assert mp.run_suite("/nonexistent/suite", str(plain.wt), plain.out, 60) == (False, [])
    assert plain.out.read_text() == "suite did not start: [Errno 2] No such file or directory: '/nonexistent/suite'\n"
    assert not (plain.wt.parent / suite_scope.REC).exists() and len(scopes(plain.top)) == 1


# --- the end ---------------------------------------------------------------------------------------------------------------
def test_suite_weight_timeout_ends_the_whole_group(case):
    t = case.deep(timeout=10)
    t.join(60)
    assert not t.is_alive() and not si.members(case.path)
    (ok, _), out = case.got
    assert not ok and "suite killed after 10 s" in out
    assert not (case.wt.parent / suite_scope.REC).exists()


def test_suite_weight_stop_all_ends_the_whole_group(case):
    t = case.deep()
    assert mp.kill_suite(case.wt)
    assert not si.members(case.path)                # at once, not only when the runner looks
    t.join(60)
    assert not t.is_alive() and not case.got[0][0]


def queue_wt():
    wt = mergeq.qdir("q") / "wt"
    wt.parent.mkdir(parents=True, exist_ok=True)
    return wt


def test_suite_weight_stop_all_ends_the_whole_group_of_a_dead_runner(plain, monkeypatch):
    left = Left(plain, queue_wt())
    state = {"running": {"id": "b1", "entries": []}, "runner": dict(mq.DEAD), "queue": []}
    monkeypatch.setattr(mergeq, "read", lambda n: state)
    monkeypatch.setattr(mergeq, "update", lambda n, fn: None)
    assert stopall_parts.stop_merge({"name": "q", "batch": "b1", "repo": "/r"}) and left.gone()


def test_suite_weight_stop_all_ends_the_left_scope_of_a_runner_that_dies_meanwhile(plain, monkeypatch):
    """`end` found a runner, and it is dead at the next look."""
    left = Left(plain, queue_wt())
    monkeypatch.setattr(stopall_merge, "runner", lambda name, lock: {"pid": left.pid, "start": "of another process"})
    x = {"name": "q", "batch": None}
    assert stopall_merge.end(x) is x and left.gone()


def test_suite_weight_scratch_of_a_dead_check_ends_its_scope(plain, tmp_path):
    """`whose_red` runs in a folder named after its process: no later run comes there, so the next check of the task ends it."""
    dead = subprocess.Popen(["true"])
    dead.wait()
    old = config.home() / "vlint" / f"red-t1-{dead.pid}"
    old.mkdir(parents=True)
    left = Left(plain, old / "wt")
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    top = merge_checks._scratch(SimpleNamespace(id="t1", data={"repo": str(tmp_path / "repo")}))
    assert left.gone() and not old.exists() and top.is_dir()


def test_suite_weight_next_runner_ends_the_left_scope(plain, monkeypatch):
    """The runner ends it as its first step, and any run in that worktree before it starts, also with the weight 0 by now."""
    wt = queue_wt()
    left = Left(plain, wt)
    monkeypatch.setattr(pause, "no_merge", lambda: True)
    mergeq_run._work("q")
    assert left.gone() and not (wt.parent / suite_scope.REC).exists()
    left = Left(plain, wt)
    assert suite_scope.of({"suite_weight": 0}, wt) is None and left.gone()


def test_suite_weight_next_runner_ends_the_left_scope_and_keeps_its_own(plain):
    """A runner that was replaced goes on for a moment: its end takes neither the new one's scope nor its record."""
    old = suite_scope.Scope(300, plain.wt)
    p = old.popen(["sleep", "600"], stdout=subprocess.DEVNULL, start_new_session=True)
    new = suite_scope.of({"suite_weight": 300}, plain.wt)
    assert p.wait(30) == -signal.SIGKILL
    q = new.popen(["sleep", "600"], stdout=subprocess.DEVNULL, start_new_session=True)
    old.end()
    assert q.poll() is None and json.loads(new.file.read_text()) == new.rec
    new.end()
    assert q.wait(30) == -signal.SIGKILL and not new.file.exists()


def test_suite_weight_another_run_is_not_touched(case):
    """Neither a run of another queue, nor a later group of the same path (its inode is another), nor a name that is no scope of ours."""
    (case.top / "q").mkdir()
    other = suite_scope.Scope(300, case.top / "q" / "wt")
    p = other.popen(["sleep", "600"], stdout=subprocess.DEVNULL, start_new_session=True)
    case.addCleanup(lambda: (p.kill(), p.wait()))
    t = case.deep()
    assert mp.kill_suite(case.wt)
    t.join(60)
    unit, (path, inode) = other.rec["unit"], other.rec["group"]
    for rec in ({"unit": unit, "group": [path, inode + 1]}, {"unit": "ccb-jobs.slice", "group": ["/ccb.slice/ccb-jobs.slice", inode]},
                {"unit": unit, "group": ["/ccb.slice", inode]}, {}, [], {"unit": unit, "group": None}):
        jobs.write_json(case.wt.parent / suite_scope.REC, rec)
        suite_scope.end_left(case.wt)
    assert p.poll() is None and si.members(path) == {p.pid} and other.file.exists()


def test_suite_weight_another_run_is_not_touched_by_the_kernels_kill(plain, monkeypatch):
    """With `cgroup.kill` the kernel is told, in the folder of exactly this scope."""
    ps, scopes_ = [], []
    for x in "ab":
        (plain.top / x).mkdir()
        s = suite_scope.Scope(300, plain.top / x / "wt")
        ps.append(s.popen(["sleep", "600"], stdout=subprocess.DEVNULL, start_new_session=True))
        Path(jobunit.CGROUP + s.rec["group"][0], "cgroup.kill").touch()
        scopes_.append(s)
    plain.addCleanup(lambda: [(p.kill(), p.wait()) for p in ps])
    monkeypatch.setattr(suite_scope, "END_S", 0.2)
    a, b = (s.rec["group"] for s in scopes_)
    assert suite_scope._kill(a) is False                        # the stand-in's kernel kills nobody, and that is said
    assert set(Path(jobunit.CGROUP + a[0], "cgroup.kill").read_text()) == {"1"}
    assert Path(jobunit.CGROUP + b[0], "cgroup.kill").read_text() == "" and all(p.poll() is None for p in ps)


def test_suite_weight_recorded_pid_is_the_suites(case):
    t = case.deep()
    rec = json.loads(mp.suite_record(case.wt).read_text())
    call, = scopes(case.top)
    assert rec["pid"] == call["pid"] and rec["start"] == jobs.proc_start(rec["pid"]) and os.getpgid(rec["pid"]) == rec["pid"]
    if not case.boxed:
        assert f"up {rec['pid']} {rec['pid']} {rec['pid']}\n" in case.out.read_text()
    assert mp.kill_suite(case.wt)
    t.join(60)


def test_suite_weight_board_restart_ends_nothing(case, monkeypatch):
    """The runner restarts the board after each merge, and a board that starts looks after the queues: a running suite goes on."""
    t = case.deep()
    before = si.members(case.path)
    monkeypatch.setattr(orch_finish.boardserver, "running", lambda: {"code": "older"})
    monkeypatch.setattr(orch_finish.ledgerio, "ensure_server", lambda c: "replaced")
    assert orch_finish.restart_board(cfg(), str(ROOT)) == ["run board: replaced"]
    mergeq.ensure_all()
    assert before <= si.members(case.path) and t.is_alive()
    assert mp.kill_suite(case.wt)
    t.join(60)


def test_suite_weight_killed_starter_starts_nothing(plain):
    """The runner dies after the scope stands and before the program may begin: nothing runs, nothing is left."""
    code = ("import os, signal, sys\nimport scope_stand_in\nscope_stand_in.install()\nfrom ccbridge import suite_scope\n"
            "suite_scope.Scope._write = lambda self: (print(self.rec['group'][0], flush=True), os.kill(os.getpid(), signal.SIGKILL))\n"
            "suite_scope.Scope(300, sys.argv[1]).popen(['touch', sys.argv[2]], start_new_session=True)\n")
    ran = plain.top / "ran"
    p = subprocess.run([sys.executable, "-c", code, str(plain.wt), str(ran)], stdout=subprocess.PIPE, text=True, timeout=60,
                       env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "tests")])))
    path = p.stdout.strip()
    assert p.returncode == -signal.SIGKILL and path.startswith("/ccb.slice/ccb-suite-")
    assert until(lambda: not si.members(path)) and not ran.exists()
